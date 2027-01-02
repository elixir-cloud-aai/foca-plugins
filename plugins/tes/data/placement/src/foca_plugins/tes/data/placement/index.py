"""Logical work dir and location index, for gateways of any API.

The API-independent part of the plugin (an abstract plugin plus
service-specific ones): settings, the mapping of a logical storage prefix
to the physical storage of each Node, the location index in FOCA's plugin
store, and the abstract plugin `LocationIndexPlugin`, whose subclasses say
where the input and output URLs of their API's requests are (e.g.,
`inputs[].url` and `outputs[].url` of TES tasks).

The index records, per owner and logical URL, the Node whose storage holds
the object, and when it was written: no credentials, no physical URLs (they
follow from the settings), no request data. An output is noted when a backend
accepts its task, and recorded as written once the gateway says that the task
completed (the hook `on_task_finished` of gateways such as proTES).

By default, each owner's objects are kept below a sub-prefix of its own at
each Node (`owner_segment()`): every URL in the logical work dir or at a
Node's storage is mapped into the caller's sub-prefix, so that the tasks of
one owner never name the objects of another, and tasks without an owner
that use the work dir are refused. With `owner_qualified_urls`, URLs may
name the caller's own sub-prefix (not another's), which engines then can
use as their work dir. `shared_work_dir` keeps one shared layout for all
owners (single-tenant deployments only).
"""

from collections.abc import Iterable, Mapping, MutableMapping
import contextlib
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
import hashlib
import ipaddress
import json
import logging
import re
import socket
import time
from types import MappingProxyType
from typing import Any, ClassVar
import unicodedata
from urllib.parse import unquote, urlsplit

from foca.plugins import (
    BackendResponse,
    Context,
    OutboundRequest,
    Plugin,
    PluginError,
    Principal,
    Rejected,
    Store,
    StoreError,
    StoreFullError,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

LOCATION_KEY = "location"
"""First part of the keys of index entries (cf. `Store.key_for()`)."""

WRITES_KEY = "writes"
"""First part of the keys of the owners' write budgets."""

PENDING_KEY = "pending"
"""First part of the keys of the outputs of tasks that haven't finished."""

DIRECTORY_KEY = "directory"
"""Field of index entries of directories (`True`)."""

TASK_KEY = "task"
"""Field of index entries noted at acceptance: a hash naming the task."""

ENDED_KEY = "ended"
"""Field of index entries of finished writes: when the task ended (seconds
since the epoch)."""

COMPLETE = "COMPLETE"
"""Final state of tasks that succeeded (GA4GH TES and WES)."""

PENDING_CHUNK = 20
"""Most outputs per store entry of pending outputs: with the longest Node
names, they take less than 3 KiB (FOCA's default `max_entry_size`: 4 KiB).
Fewer if the operator's limit is lower."""

RETRY_DELAYS = (0.1, 0.5)
"""Seconds to wait before each further try to finish a task after a store
error: gateways don't repeat a call that failed."""

RETRY_WINDOW = 3.0
"""Seconds after the start of a call within which further tries must start.
Below the time that gateways give the call (proTES' default: 5 seconds), as the
store doesn't tell its deadline: while a call that timed out still runs, proTES
skips the plugin for other tasks."""

MAX_URL_DEPTH = 32
"""Most store reads per URL for finished writes, and up to two times as many
again if there is none (cf. `LocationIndex.node()`): the URL and its nearest
enclosing directories, up to the logical prefix (directory outputs are
recorded once, by their URL)."""

OWNER_SEGMENT_LENGTH = 32
"""Hex digits of the owners' sub-prefixes (128 bits of SHA-256)."""

NODE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
"""Names of Nodes (they appear in annotations)."""

_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
"""Schemes of URLs (RFC 3986), lowercase."""


def unsafe_path(path: str) -> bool:
    """Check whether a path below a prefix could leave it.

    A path is unsafe if it has percent-encoding (`%`: encoded and plain
    spellings of one path would get different index entries, and encoded
    dots or slashes could leave the prefix), a dot segment (`.` or `..`,
    also with path parameters such as `..;`), a backslash, `?`, `#`,
    whitespace or a control character.

    Args:
        path: Path below a prefix, as in the URL.

    Returns:
        Whether the path is unsafe.
    """
    if any(char in path for char in "%?#\\"):
        return True
    if any(char.isspace() or char < " " or char == "\x7f" for char in path):
        return True
    return any(part.split(";")[0] in (".", "..") for part in path.split("/"))


class NodeStorage(BaseModel):
    """Storage of a Node.

    Attributes:
        prefix: Physical prefix that the logical prefix maps to at the
            Node, e.g., `s3://node-a-work/` or `https://storage.example.org/w/`;
            no user information, query or fragment (the index never holds
            or passes credentials).
    """

    model_config = ConfigDict(extra="forbid")

    prefix: str = Field(min_length=1, max_length=1024)

    @field_validator("prefix")
    @classmethod
    def _valid_prefix(cls, value: str) -> str:
        """Check and normalize the prefix.

        Args:
            value: Prefix.

        Returns:
            Normalized prefix, ending with `/`.
        """
        return check_prefix(value)


class LocationIndexConfig(BaseModel):
    """Admin settings of location index plugins.

    Attributes:
        prefix: Logical prefix of the work dir that engines use, e.g.,
            `s3://work/`; URLs below it are logical. It may equal the
            prefix of one Node (e.g., a central storage). With owner
            directories (the default), that Node maps the logical prefix
            into each owner's directory below the same prefix
            (`s3://work/<owner>/...`), not to itself: tools and engines
            that write or read its storage outside the gateway (e.g.,
            staged inputs, an engine's own reads of its work dir) must use
            the owner's directory, or `shared_work_dir` (single tenant
            only).
        nodes: Storage of each Node, by Node name (e.g., `node-a`).
        node_label: Label of backends whose value names their Node (cf.
            the backends' `labels`); only for annotations.
        default_node: Node whose storage holds the logical objects that the
            index doesn't know (e.g., objects whose entries expired, or
            inputs staged in the owner's directory at that Node); without,
            tasks that read such objects are rejected.
        ttl: Seconds that index entries are kept; at most the operator's
            `max_ttl` of the plugin store, which is also the default (FOCA
            caps it).
        max_urls: Most logical inputs, and most outputs at Nodes, per
            request; requests with more are rejected.
        max_task_urls: Most input and output URLs per request in total,
            wherever they point; requests with more are rejected before
            any other check, which bounds the cost of the spelling check
            (cf. `StorageMap.check_spelling()`) that every URL gets.
        max_lookups: Most store reads per request (per attempt) for
            logical inputs by finished writes; requests that need more are
            rejected. Paths without one take up to twice as many reads
            again, not counted (cf. the README).
        max_writes_per_owner: Most index entries that one owner writes per
            `budget_window` (overwrites count too); tasks beyond are
            rejected until the window ends (tasks that passed the check
            together run, but their outputs beyond the budget aren't
            recorded), so that no owner can fill the store for all.
        budget_window: Seconds of the windows of the write budgets, fixed
            from an owner's first write in a window; at most the store's
            `max_ttl`, which caps the budgets' lifetime (checked per call:
            with a longer window, `forward` fails).
        index_unattributed_clients: Whether service clients that name no
            user they act for get an index (and, unless `shared_work_dir`,
            a sub-prefix); all users behind such a client would share it,
            and could redirect each other's reads and read each other's
            objects.
        shared_work_dir: Whether all owners share one layout below each
            Node's prefix, as in version 0.1.0 (single-tenant deployments
            only: where backends can access a Node's storage, any owner's
            tasks can then read, overwrite or delete the objects of
            others); by default, each owner gets a sub-prefix of its own,
            and tasks without an owner that use the work dir are refused.
        owner_qualified_urls: Whether input URLs in the work dir or at a
            Node, and output URLs at a Node (outputs in the work dir but no
            Node's storage are rejected anyway), may name the caller's own
            directory (`<prefix><owner>/...`):
            such URLs keep it, rather than being mapped into it again
            (`<prefix><owner>/<owner>/...`), so that engines whose work dir
            is the owner's directory can stage files and read outputs
            there themselves. Outputs are recorded under their paths
            without the directory (one index entry); at a Node whose
            prefix is the logical prefix, logical inputs with the
            directory are read at that Node, without index lookup.
            Another owner's directory is still mapped into the caller's.
            Needs owner directories (not `shared_work_dir`).
    """

    model_config = ConfigDict(extra="forbid")

    prefix: str = Field(min_length=1, max_length=1024)
    nodes: dict[str, NodeStorage] = Field(min_length=1, max_length=64)
    node_label: str = Field(default="node", min_length=1, max_length=63)
    default_node: str | None = None
    ttl: float | None = Field(default=None, ge=1, allow_inf_nan=False)
    max_urls: int = Field(default=100, ge=1, le=10_000)
    max_task_urls: int = Field(default=1000, ge=1, le=100_000)
    max_lookups: int = Field(default=1000, ge=1, le=100_000)
    max_writes_per_owner: int = Field(default=1000, ge=1, le=10_000_000)
    budget_window: float = Field(default=86_400, ge=1, allow_inf_nan=False)
    index_unattributed_clients: bool = False
    shared_work_dir: bool = False
    owner_qualified_urls: bool = False

    @field_validator("prefix")
    @classmethod
    def _valid_prefix(cls, value: str) -> str:
        """Check and normalize the logical prefix.

        Args:
            value: Prefix.

        Returns:
            Normalized prefix, ending with `/`.
        """
        return check_prefix(value)

    @field_validator("nodes")
    @classmethod
    def _valid_names(cls, value: dict[str, NodeStorage]) -> dict[str, NodeStorage]:
        """Check the names of the Nodes.

        Args:
            value: Storage by Node name.

        Returns:
            The same.

        Raises:
            ValueError: A name is invalid.
        """
        for name in value:
            if not NODE_NAME.fullmatch(name):
                raise ValueError(
                    f"Invalid Node name {name!r}: lowercase letters, digits,"
                    " '.', '_' and '-', at most 64 characters"
                )
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "LocationIndexConfig":
        """Check that prefixes don't overlap, and the default Node exists.

        Returns:
            The settings.

        Raises:
            ValueError: Prefixes overlap (other than a Node's prefix equal
                to the logical one), the default Node isn't configured, or
                `owner_qualified_urls` is on with `shared_work_dir`.
        """
        if self.owner_qualified_urls and self.shared_work_dir:
            raise ValueError(
                "owner_qualified_urls needs owner directories: turn off"
                " shared_work_dir, or owner_qualified_urls"
            )
        if self.default_node is not None and self.default_node not in self.nodes:
            raise ValueError(f"default_node {self.default_node!r} is not in nodes")
        identity = [n for n, s in self.nodes.items() if s.prefix == self.prefix]
        if identity and self.default_node not in (None, identity[0]):
            raise ValueError(
                f"default_node must be {identity[0]!r}, whose prefix is the"
                " logical prefix: it holds the objects that the index doesn't"
                " know, for example staged inputs"
            )
        named = [(f"node {name!r}", n.prefix) for name, n in self.nodes.items()]
        for index, (first, one) in enumerate(named):
            for second, other in named[index + 1 :]:
                if one.startswith(other) or other.startswith(one):
                    raise ValueError(f"Prefixes of {first} and {second} overlap")
            logical = self.prefix
            if one != logical and (one.startswith(logical) or logical.startswith(one)):
                raise ValueError(
                    f"Prefix of {first} overlaps the logical prefix; it may"
                    " only equal it"
                )
        return self


def check_prefix(value: str) -> str:
    """Check and normalize a storage prefix.

    Args:
        value: Prefix, e.g., `S3://Work`.

    Returns:
        Normalized prefix (lowercase scheme and host), ending with `/`.

    Raises:
        ValueError: The prefix has no scheme or host, has user information,
            a percent-encoded host, a query, a fragment, dot segments or
            whitespace.
    """
    scheme, separator, rest = value.partition("://")
    if not separator or not _SCHEME.fullmatch(scheme.lower()):
        raise ValueError("Prefixes need a scheme, e.g., 's3://bucket/'")
    authority = rest.partition("/")[0]
    if not authority:
        raise ValueError("Prefixes need a host or bucket")
    if "@" in authority:
        raise ValueError("Prefixes must not hold user information (credentials)")
    if "%" in authority:
        # encoded and plain spellings of a host would map differently
        raise ValueError("Prefixes must not have a percent-encoded host")
    if any(char in value for char in "?#") or any(c.isspace() for c in value):
        raise ValueError("Prefixes must not have a query, fragment or whitespace")
    if unsafe_path(rest.partition("/")[2]):
        raise ValueError(
            "Prefixes must not have dot segments ('.', '..'), backslashes or"
            " percent-encoding"
        )
    normal = normalize(value)
    return normal if normal.endswith("/") else f"{normal}/"


def normalize(url: str) -> str:
    """Normalize a URL for matching and keys.

    Args:
        url: URL.

    Returns:
        The URL with lowercase scheme and authority (host, port, user
        information), percent-encoded unreserved characters of the
        authority decoded (RFC 3986, 6.2.2.2), and without the default port
        of HTTP(S); path and other parts keep their case.
    """
    scheme, separator, rest = url.partition("://")
    if not separator:
        return url
    authority, slash, path = rest.partition("/")
    authority = _ENCODED.sub(_decode_unreserved, authority)
    scheme, authority = scheme.lower(), authority.lower()
    default_port = _DEFAULT_PORTS.get(scheme)
    if default_port and authority.endswith(default_port):
        authority = authority.removesuffix(default_port)
    return f"{scheme}://{authority}{slash}{path}"


_DEFAULT_PORTS = {"http": ":80", "https": ":443"}

_ENCODED = re.compile(r"%([0-9A-Fa-f]{2})")
"""Percent-encoded octets."""

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
"""Unreserved characters of URLs (RFC 3986), equal to their encodings."""


def _decode_unreserved(match: re.Match[str]) -> str:
    """Decode a percent-encoded octet if it is an unreserved character.

    Args:
        match: Match of `_ENCODED`.

    Returns:
        The character, or the encoding as it was.
    """
    char = chr(int(match.group(1), 16))
    return char if char in _UNRESERVED else match.group(0)


def _below(normal: str, prefix: str) -> str | None:
    """Get the path of a normalized URL below a prefix.

    Args:
        normal: Normalized URL.
        prefix: Normalized prefix with trailing `/`.

    Returns:
        Path below the prefix (empty for the prefix itself, with or
        without trailing `/`), or `None` if the URL isn't below it.

    Raises:
        InvalidUrl: The URL is below the prefix, but its path is unsafe,
            or it is the prefix's root with a query or fragment.
    """
    root = prefix.rstrip("/")
    if normal == root:
        return ""
    if normal.startswith(root) and normal[len(root)] in "?#":
        raise InvalidUrl(UNSAFE_MESSAGE)
    if not normal.startswith(prefix):
        return None
    path = normal[len(prefix) :]
    if unsafe_path(path):
        raise InvalidUrl(UNSAFE_MESSAGE)
    return path


def redact(url: str) -> str:
    """Shorten a URL to what a message may show.

    Rejection messages end up in failure records, so they must not hold
    credentials, for example the signature in a presigned URL's query.

    Args:
        url: URL from a client.

    Returns:
        The URL with `://` after a special scheme as clients may read it
        (cf. `_whatwg_scheme()`), without user information, and cut before
        its first `?`, `#`, `%`, backslash, whitespace or control character
        (a query, a fragment, or one that is percent-encoded or follows
        whitespace): scheme, host, port and the path up to there; empty if
        the URL starts with whitespace or a control character (cf.
        `shown()`).
    """
    url = _whatwg_scheme(url, _SPECIAL_SCHEMES)
    scheme, separator, rest = url.partition("://")
    if separator:
        authority, slash, path = rest.partition("/")
        url = f"{scheme}://{authority.rpartition('@')[2]}{slash}{path}"
    else:  # e.g., `file:u:p@host/x`
        url = _OPAQUE_USER.sub(r"\1", url, count=1)
    return _REDACTED.split(url, maxsplit=1)[0]


_REDACTED = re.compile(r"[?#%\\\s\x00-\x1f\x7f]")
"""Characters of a URL from which messages leave it out."""


def shown(url: str) -> str:
    """Name a URL in a rejection message.

    Args:
        url: URL from a client.

    Returns:
        The redacted URL (cf. `redact()`), quoted, or a description if
        nothing of it may be shown.
    """
    redacted = redact(url)
    if redacted:
        return repr(redacted)
    return "(it starts with whitespace or a control character)"


_OPAQUE_USER = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*:)[^/]*@")
"""User information after a scheme without `//`."""


_QUERY_OR_FRAGMENT = re.compile(r"[?#]")
"""Start of the query or fragment of a URL."""

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
"""Control characters, which URL parsers remove or strip (e.g., tab)."""

_SCHEME_SLASHES = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):[/\\]*")
"""A scheme and the slashes or backslashes after it, in any number."""


_SPECIAL_SCHEMES = frozenset({"ftp", "http", "https", "ws", "wss"})
"""Schemes whose URLs WHATWG URL parsers always read with a host."""


def _whatwg_scheme(url: str, schemes: frozenset[str]) -> str:
    """Read a scheme followed by any number of slashes as `<scheme>://`.

    WHATWG URL parsers read `https:host`, `https:/host` and
    `https:///host` as `https://host`, and curl reads `http:/host` so,
    too. Only for hierarchical schemes (the special ones, and those of
    storage prefixes); never for `file`, where `file:///path` has no
    host, nor for opaque URLs such as `urn:` or `mailto:`.

    Args:
        url: URL.
        schemes: Lowercase schemes to read so.

    Returns:
        The URL with `://` after its scheme, or as it is.
    """
    match = _SCHEME_SLASHES.match(url)
    if match is None:
        return url
    scheme = match.group(1).lower()
    if scheme == "file" or scheme not in schemes:
        return url
    return f"{match.group(1)}://{url[match.end() :]}"


_LEGACY_IPV4 = re.compile(r"[0-9a-fx.]+")
"""Hosts that may be IPv4 addresses in a form that `inet_aton` accepts."""

_MAX_DECODINGS = 4
"""Most rounds of percent-decoding of paths at storage hosts."""


def _client_host(url: str) -> str | None:
    """Get the host of a URL as clients may read it.

    Parsed as Python's `urllib.parse.urlsplit` does, with percent-encoded
    unreserved characters decoded, NFKC-normalized, case-folded,
    IDNA-encoded (as clients resolve internationalized names), without
    trailing dots, and IP addresses in their canonical form (also IPv4
    addresses in the forms that `inet_aton` accepts, e.g., `3221225985`).
    Scheme and port don't count: a storage may be reachable at one host
    through several of them.

    Args:
        url: URL.

    Returns:
        Host, or `None` if the URL has no scheme or host, or can't be
        parsed.
    """
    try:
        parts = urlsplit(url)
    except ValueError:  # e.g., unbalanced brackets: clients refuse it, too
        return None
    if not parts.scheme or not parts.hostname:
        return None
    host = parts.hostname
    if ":" in host:
        # an IPv6 address: its zone ID goes before any decoding, so that a
        # bare `%` (`[2001:db8::1%32]`) isn't decoded into the address
        host = host.partition("%")[0]
    host = _ENCODED.sub(_decode_unreserved, host)
    host = unicodedata.normalize("NFKC", host).casefold()
    if not host.isascii():
        # kept as it is if it can't be encoded: compared as such
        with contextlib.suppress(UnicodeError):
            host = host.encode("idna").decode("ascii")
    return _canonical_ip(host.rstrip("."))


def _canonical_ip(host: str) -> str:
    """Get the canonical form of a host that is an IP address.

    Args:
        host: Host, lowercase, without brackets.

    Returns:
        The IP address in its canonical form (IPv6 addresses without a
        zone ID, e.g., `%25eth0`, which clients may accept; IPv4-mapped
        IPv6 addresses, e.g., `::ffff:10.0.0.5`, as the IPv4 address), or
        the host as it is.
    """
    with contextlib.suppress(ValueError):
        address = ipaddress.ip_address(host.partition("%")[0] if ":" in host else host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(address)
    if _LEGACY_IPV4.fullmatch(host):
        with contextlib.suppress(OSError):
            return str(ipaddress.IPv4Address(socket.inet_aton(host)))
    return host


def _split_origin(url: str) -> tuple[str, str]:
    """Split a URL into its origin and path, without query or fragment.

    Args:
        url: URL with a scheme.

    Returns:
        `<scheme>://<authority>` as spelled, and the path after its first
        `/`.
    """
    scheme, _, rest = url.partition("://")
    authority, _, path = _QUERY_OR_FRAGMENT.split(rest, maxsplit=1)[0].partition("/")
    return f"{scheme}://{authority}", path


def _segments(path: str) -> list[str]:
    """Get the segments of a path as servers may resolve it.

    Percent-decoded up to `_MAX_DECODINGS` times, backslashes read as
    slashes, segments cut at `;` (path parameters), empty and `.` segments
    dropped and `..` segments resolved.

    Args:
        path: Path, without query or fragment.

    Returns:
        Segments.
    """
    for _ in range(_MAX_DECODINGS):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    resolved: list[str] = []
    for segment in path.replace("\\", "/").split("/"):
        name = segment.split(";")[0]
        if name == "..":
            if resolved:
                resolved.pop()
        elif name not in ("", "."):
            resolved.append(name)
    return resolved


class InvalidUrl(ValueError):
    """A URL can't be mapped safely (e.g., it has dot segments)."""


SPELLING_MESSAGE = (
    "URLs must have no control characters or leading or trailing spaces, and"
    " URLs at the host of a Node's storage or of the logical work dir must be"
    " spelled as its prefix (scheme, host and port as in the prefix, no user"
    " information) if their path could resolve to the prefix or below"
)
"""Message of `InvalidUrl` for other spellings of URLs at storage hosts."""

UNSAFE_MESSAGE = (
    "paths in the logical work dir or at a Node's storage must not have dot"
    " segments, backslashes, percent-encoding ('%'), '?', '#', whitespace or"
    " control characters"
)
"""Message of `InvalidUrl` for unsafe paths."""


class LookupBudgetExceeded(Exception):
    """A request needs more store reads than `max_lookups`."""


@dataclass(frozen=True)
class StorageMap:
    """Mapping of the logical prefix to the physical storage of each Node.

    Attributes:
        prefix: Logical prefix (normalized, ending with `/`).
        nodes: Physical prefix by Node name (normalized, ending with `/`).
    """

    prefix: str
    nodes: Mapping[str, str] = field(hash=False)

    def __post_init__(self) -> None:
        """Keep a read-only copy of the Nodes' prefixes.

        The spelling check caches the prefixes' hosts (`_prefix_hosts`),
        so the mapping must not change afterwards.
        """
        object.__setattr__(self, "nodes", MappingProxyType(dict(self.nodes)))

    @classmethod
    def from_config(cls, config: LocationIndexConfig) -> "StorageMap":
        """Build the mapping from the admin settings.

        Args:
            config: Admin settings.

        Returns:
            Mapping.
        """
        return cls(
            prefix=config.prefix,
            nodes={name: node.prefix for name, node in config.nodes.items()},
        )

    def relative(self, url: str) -> str | None:
        """Get the path of a logical URL below the logical prefix.

        Args:
            url: URL.

        Returns:
            Path below the prefix (empty for the prefix itself, with or
            without trailing `/`), or `None` if the URL isn't logical.

        Raises:
            InvalidUrl: The URL is logical, but its path is unsafe (cf.
                `unsafe_path()`): its physical URL could leave the Node's
                prefix.
        """
        return _below(normalize(url), self.prefix)

    def physical(self, path: str, node: str, segment: str | None = None) -> str:
        """Get the physical URL of a logical path at a Node.

        Args:
            path: Path below the logical prefix (cf. `relative()`).
            node: Name of a configured Node.
            segment: Sub-prefix of the owner (cf. `owner_segment()`), if
                the work dir isn't shared.

        Returns:
            Physical URL.
        """
        if segment is None:
            return f"{self.nodes[node]}{path}"
        return f"{self.nodes[node]}{segment}/{path}"

    def check_spelling(self, url: str) -> None:
        """Check a URL that is neither logical nor at a Node.

        Storage clients may read other spellings of a URL (e.g., with user
        information, another scheme or port, a trailing dot of the host, a
        tab, `//` or `/./` in the path) as a URL below a prefix, which would
        bypass the mapping. A URL at the host of a prefix, as clients may
        read it (cf. `_client_host()`), must not have a path that resolves
        to the prefix or below it (cf. `_segments()`): only `relative()` and
        `locate()` may match those.

        Args:
            url: URL that neither `relative()` nor `locate()` matched.

        Raises:
            InvalidUrl: The URL has control characters or leading or trailing
                spaces, or is at the host of the logical prefix or of a
                Node's prefix with a path that resolves to the prefix or
                below.
        """
        if _CONTROL.search(url) or url != url.strip(" "):
            raise InvalidUrl(SPELLING_MESSAGE)
        # as Python reads it, and as WHATWG URL parsers do (backslashes as
        # slashes; a scheme followed by any number of slashes as `://`)
        slashes = url.replace("\\", "/")
        whatwg = _whatwg_scheme(slashes, self._hierarchical)
        for reading in dict.fromkeys((url, slashes, whatwg)):
            self._check_reading(reading)

    def _check_reading(self, url: str) -> None:
        """Check one reading of a URL that is neither logical nor at a Node.

        Args:
            url: URL as a client may read it.

        Raises:
            InvalidUrl: The URL is at the host of the logical prefix or of a
                Node's prefix, with a path that resolves to the prefix or
                below.
        """
        host = _client_host(url)
        if host is None:
            return
        below = self._prefix_hosts.get(host)
        if not below:
            return
        segments = _segments(_split_origin(url)[1])
        if any(segments[: len(prefix)] == prefix for prefix in below):
            raise InvalidUrl(SPELLING_MESSAGE)

    @cached_property
    def _hierarchical(self) -> frozenset[str]:
        """Get the schemes that the spelling check reads with a host.

        Returns:
            The special schemes of WHATWG URL parsers and the schemes of
            the prefixes (e.g., `s3`), lowercase.
        """
        prefixes = (self.prefix, *self.nodes.values())
        return _SPECIAL_SCHEMES | {p.partition(":")[0] for p in prefixes}

    @cached_property
    def _prefix_hosts(self) -> dict[str | None, list[list[str]]]:
        """Get the hosts of the prefixes, as clients may read them.

        Computed once per mapping (frozen, so it can't go stale), so that
        the spelling check of each URL costs one parse of the URL, not one
        per prefix.

        Returns:
            The segments of the paths of the prefixes (cf. `_segments()`),
            by their host (cf. `_client_host()`; `None` for prefixes
            without one, which no URL's host matches).
        """
        hosts: dict[str | None, list[list[str]]] = {}
        for prefix in dict.fromkeys((self.prefix, *self.nodes.values())):
            segments = _segments(_split_origin(prefix)[1])
            hosts.setdefault(_client_host(prefix), []).append(segments)
        return hosts

    @cached_property
    def identity_node(self) -> str | None:
        """Get the Node whose prefix is the logical prefix, if any.

        Returns:
            Name of the Node (e.g., a central storage), or `None`.
        """
        for name, prefix in self.nodes.items():
            if prefix == self.prefix:
                return name
        return None

    def locate(self, url: str) -> tuple[str, str] | None:
        """Get the Node and logical path of a physical URL.

        Args:
            url: URL, e.g., of an output.

        Returns:
            Node name and path below the prefixes, or `None` if the URL is
            below no Node's prefix.

        Raises:
            InvalidUrl: The URL is below a Node's prefix, but its path is
                unsafe (cf. `unsafe_path()`).
        """
        normal = normalize(url)
        for name, prefix in self.nodes.items():
            path = _below(normal, prefix)
            if path is not None:
                return name, path
        return None


def enclosing(path: str) -> list[str]:
    """Get a logical path and the directories that enclose it.

    E.g., `run/a/b.txt` has `run/a/b.txt`, `run/a`, `run` and `` (the
    logical prefix). Trailing slashes are ignored.

    Args:
        path: Path below the logical prefix.

    Returns:
        The path and its enclosing directories, longest first, at most
        `MAX_URL_DEPTH`.
    """
    parts = path.rstrip("/").split("/") if path else []
    paths = ["/".join(parts[:end]) for end in range(len(parts), -1, -1)]
    return paths[:MAX_URL_DEPTH]


def owner(
    principal: Principal, *, unattributed_clients: bool = False
) -> tuple[str, ...] | None:
    """Get the owner of a request, as parts of store keys.

    Args:
        principal: Caller.
        unattributed_clients: Whether service clients that name no user
            they act for are owners.

    Returns:
        Issuer, subject type, subject and the user acted for (empty strings
        for none), or `None` for unidentified callers, and for service
        clients without a user unless `unattributed_clients`.
    """
    if not principal.subject or principal.subject_type is None:
        return None
    if (
        principal.subject_type == "client"
        and not principal.acting_for
        and not unattributed_clients
    ):
        return None
    return (
        principal.issuer or "",
        principal.subject_type,
        principal.subject,
        principal.acting_for or "",
    )


def owner_segment(owner: tuple[str, ...]) -> str:
    """Get the sub-prefix of an owner's objects at each Node.

    A fixed function of the owner (no secret), so that tools that stage
    inputs for an owner can compute it, and so that it survives changes of
    the store's key: the first `OWNER_SEGMENT_LENGTH` hex digits of the
    SHA-256 of the owner as a compact JSON array (UTF-8, no spaces), e.g.,
    `["https://issuer.example.org","user","alice",""]`. Isolation doesn't
    depend on it being secret: every URL in the work dir or at a Node is
    mapped into the caller's own sub-prefix.

    Args:
        owner: Owner (cf. `owner()`).

    Returns:
        Lowercase hex digits; no subject appears in object paths.
    """
    encoded = json.dumps(list(owner), separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return digest[:OWNER_SEGMENT_LENGTH]


def unqualified(path: str, segment: str) -> str | None:
    """Get a path without the owner's directory that it starts with.

    The directory must be the first segment, spelled exactly as
    `owner_segment()` gives it (paths below a prefix are compared as
    spelled, and have no percent-encoding or dot segments, cf.
    `unsafe_path()`); only one is removed.

    Args:
        path: Path below the logical prefix or a Node's prefix.
        segment: Sub-prefix of the caller (cf. `owner_segment()`).

    Returns:
        The path below the owner's directory (empty for the directory
        itself), or `None` if the path doesn't start with it.
    """
    if path == segment:
        return ""
    if path.startswith(f"{segment}/"):
        return path[len(segment) + 1 :]
    return None


class LocationIndex:
    """Location index of one owner, in the plugin store.

    Entries are `{"node": <name>}`, by a hash of the owner and the logical
    path (`Store.key_for()`); readers ignore other fields, so that later
    versions may add some (e.g., whether an object may leave its Node). A
    path has up to two entries: one noted when a backend accepts a task that
    writes it (`record()`), and one of the last finished write (cf.
    `PendingOutputs.finish()`), which readers prefer. The entries hold no
    more than that takes: a noted one names its task (hashed), so that the
    end of a task removes its own entry only, not one of a task accepted
    later; a finished one holds the end of its task, as the events don't
    come in that order.

    Attributes:
        store: Plugin store.
        owner: Owner (cf. `owner()`).
        nodes: Names of the configured Nodes; entries of others are stale.
        ttl: Seconds that entries are kept, if not the store's maximum.
        max_reads: Most store reads of this index object for finished
            writes, if limited; if there is none, those for entries noted at
            acceptance, and for finished writes once more, come on top.
        reads: Store reads for finished writes so far.
    """

    def __init__(
        self,
        store: Store,
        owner: tuple[str, ...],
        nodes: Iterable[str],
        ttl: float | None = None,
        max_reads: int | None = None,
    ) -> None:
        """Create the index of an owner.

        Args:
            store: Plugin store.
            owner: Owner.
            nodes: Names of the configured Nodes.
            ttl: Seconds that entries are kept.
            max_reads: Most store reads, if limited.
        """
        self.store = store
        self.owner = owner
        self.nodes = frozenset(nodes)
        self.ttl = ttl
        self.max_reads = max_reads
        self.reads = 0
        self._cache: dict[str, tuple[str, bool] | None] = {}
        self._stale: set[str] = set()

    @property
    def stale(self) -> int:
        """Number of entries read that were ignored, each counted once.

        They are of a Node that isn't configured, or of another shape.
        """
        return len(self._stale)

    def within_budget(self, writes: int, limit: int) -> bool:
        """Check, without taking them, whether the owner's budget allows writes.

        Args:
            writes: Number of entries to be written.
            limit: Most entries per window.

        Returns:
            Whether the budget of the current window has room for them.

        Raises:
            StoreError: The store failed.
        """
        taken = self.store.get(self.store.key_for(WRITES_KEY, *self.owner), 0)
        return bool(taken + writes <= limit)

    def reserve(self, writes: int, limit: int, window: float) -> bool:
        """Take writes from the owner's budget of the current window.

        Args:
            writes: Number of entries to be written.
            limit: Most entries per window.
            window: Seconds of the window (fixed, from the first write).

        Returns:
            Whether the budget allows them (then they are taken).

        Raises:
            StoreError: The store failed.
        """
        key = self.store.key_for(WRITES_KEY, *self.owner)
        return self.store.increment(key, writes, ttl=window, limit=limit) is not None

    def key(self, path: str) -> str:
        """Get the store key of a logical path.

        Args:
            path: Path below the logical prefix (without trailing `/`).

        Returns:
            Key.
        """
        return self.store.key_for(LOCATION_KEY, *self.owner, path)

    def node(self, path: str) -> str | None:
        """Get the Node of a logical object.

        The entry of the path itself, else of the nearest enclosing
        directory output (entries of file outputs don't cover paths below
        them): of finished writes, and only if there is none, of accepted
        tasks. Those tasks may still run; but their entries are all there
        is between the end of a task and the gateway's call of
        `on_task_finished`, and on gateways that never call it. Before one
        of a directory (or none) counts, the finished writes nearer to the
        path are read again: the hook may have replaced a noted entry
        between the two lookups.

        Args:
            path: Path below the logical prefix.

        Returns:
            Node name, or `None` if neither the path nor an enclosing
            directory has an entry of a configured Node.

        Raises:
            StoreError: The store failed.
            LookupBudgetExceeded: More than `max_reads` reads would be
                needed.
        """
        keys = [self.key(candidate) for candidate in enclosing(path)]
        _, node = self._nearest(keys, "finished")
        if node is None:
            level, node = self._nearest(keys, "noted")
            # the hook may have replaced a nearer entry since the first lookup
            _, finished = self._nearest(keys[:level], "again")
            node = finished or node
        return node

    def _nearest(self, keys: list[str], lookup: str) -> tuple[int, str | None]:
        """Get the Node of the nearest entry that covers a path.

        Args:
            keys: Keys of the path and its enclosing directories, longest
                first.
            lookup: `finished` for finished writes, `noted` for entries
                noted at acceptance, or `again` for finished writes once
                more; the answers of each are kept.

        Returns:
            Level of the entry (0: the path itself) and Node name; the
            number of keys and `None` if there's no such entry.

        Raises:
            StoreError: The store failed.
            LookupBudgetExceeded: More than `max_reads` reads of finished
                writes would be needed.
        """
        for level, key in enumerate(keys):
            cached = f"{lookup}:{key}"
            if cached not in self._cache:
                # the other lookups read only paths that the first did
                if lookup == "finished":
                    if self.max_reads is not None and self.reads >= self.max_reads:
                        raise LookupBudgetExceeded(self.max_reads)
                    self.reads += 1
                self._cache[cached] = self._read(
                    key if lookup == "noted" else finished_key(key)
                )
            found = self._cache[cached]
            if found is not None and (level == 0 or found[1]):
                return level, found[0]
        return len(keys), None

    def _read(self, key: str) -> tuple[str, bool] | None:
        """Read an entry.

        Args:
            key: Key of the entry.

        Returns:
            Node name and whether the entry is of a directory, or `None` if
            there's no valid entry of a configured Node (counted in `stale`
            otherwise).
        """
        value = self.store.get(key)
        if value is None:
            return None
        node = value.get("node") if isinstance(value, dict) else None
        if not isinstance(node, str) or node not in self.nodes:
            self._stale.add(key)
            return None
        return node, value.get(DIRECTORY_KEY) is True

    def record(
        self, path: str, node: str, directory: bool = False, task: str | None = None
    ) -> None:
        """Note the Node that an accepted task writes to (the latest note wins).

        Args:
            path: Path below the logical prefix; a trailing `/` marks a
                directory.
            node: Node name.
            directory: Whether the object is a directory, whose entry
                covers the paths below it.
            task: Hash naming the task (cf. `PendingOutputs.task`), if the
                gateway may say when it finishes.

        Raises:
            StoreError: The store failed (e.g., its namespace is full).
        """
        directory = directory or path.endswith("/")
        key = self.key(path.rstrip("/"))
        entry = _entry(node, directory)
        if task is not None:
            entry[TASK_KEY] = task
        self.store.set(key, entry, ttl=self.ttl)
        self._cache[f"noted:{key}"] = (node, directory)


def finished_key(key: str) -> str:
    """Get the store key of the last finished write of a path.

    Args:
        key: Key of the path (cf. `LocationIndex.key()`).

    Returns:
        Key.
    """
    return f"finished:{key}"


def _entry(node: str, directory: bool) -> dict[str, Any]:
    """Build an index entry.

    Args:
        node: Node name.
        directory: Whether the object is a directory.

    Returns:
        Entry, to which fields can be added.
    """
    return {"node": node, DIRECTORY_KEY: True} if directory else {"node": node}


def _ended(end_time: Any) -> float:
    """Get when a task ended, for comparing finished writes.

    Args:
        end_time: End as the gateway reports it; taken as UTC without time
            zone.

    Returns:
        Seconds since the epoch; now if the end is unknown or in the future
        (a backend's clock that is ahead must not keep later writes out).
    """
    now = time.time()
    if not isinstance(end_time, datetime):
        return now
    if end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=UTC)
    return min(end_time.timestamp(), now)


class PendingOutputs:
    """Outputs of an accepted task, kept until the gateway says how it ended.

    Kept by a hash of the task's identifier, without owner or paths: the
    event of a finished task names both only in part. In entries of at most
    `PENDING_CHUNK` outputs, as the store limits their size.

    Attributes:
        store: Plugin store.
        task: Hash of the task's identifier; names the task in index
            entries.
        ttl: Seconds that entries are kept, if not the store's maximum.
    """

    def __init__(self, store: Store, task_id: str, ttl: float | None = None) -> None:
        """Get the pending outputs of a task.

        Args:
            store: Plugin store.
            task_id: Identifier of the task at the gateway.
            ttl: Seconds that entries are kept.
        """
        self.store = store
        self.task = store.key_for(PENDING_KEY, task_id)
        self.ttl = ttl

    def save(self, outputs: list[tuple[str, str, bool]]) -> int:
        """Keep the outputs of the task, as far as the store takes them.

        Args:
            outputs: Key of the path (cf. `LocationIndex.key()`), Node name
                and whether it is a directory, of each output.

        Returns:
            Number of outputs kept, the first ones: fewer than given if the
            store failed (e.g., its namespace is full), or if its
            `max_entry_size` is too small for a single output.
        """
        kept = number = 0
        size = PENDING_CHUNK
        while kept < len(outputs):
            chunk = [list(output) for output in outputs[kept : kept + size]]
            try:
                self.store.set(self._key(number), chunk, ttl=self.ttl)
            except StoreError:
                break
            except ValueError:  # larger than `max_entry_size`
                if size == 1:
                    break
                size //= 2
                continue
            kept += len(chunk)
            number += 1
        return kept

    def finish(self, complete: bool, end_time: Any) -> None:
        """Record the outputs as written, or drop them; then forget the task.

        Once the task is forgotten, nothing happens. Of finished writes of
        one path, the one that ended last stays: gateways learn of the ends
        later, not always in their order.

        After a store error, the other outputs are still handled, and what
        failed is tried again (cf. `RETRY_DELAYS`, `RETRY_WINDOW`). If it
        fails for good, the same call later does the rest; but without a
        usable end time, it takes the time of that call.

        Args:
            complete: Whether the task succeeded: only then are its outputs
                recorded.
            end_time: End of the task as the gateway reports it, if known.

        Raises:
            StoreError: The store failed, also when tried again.
        """
        ended = _ended(end_time) if complete else None
        until = time.monotonic() + RETRY_WINDOW
        delays = iter(RETRY_DELAYS)
        chunks: list[list[tuple[str, str, bool]]] | None = None
        while True:
            try:
                if chunks is None:
                    chunks = self._chunks()
                    outputs = [output for chunk in chunks for output in chunk]
                self._finish(outputs, ended)
                # the last one first, so that the others are found if this fails
                for number in reversed(range(len(chunks))):
                    self.store.delete(self._key(number))
                return
            except StoreError:
                delay = next(delays, None)
                if delay is None or time.monotonic() + delay > until:
                    raise
            time.sleep(delay)

    def _chunks(self) -> list[list[tuple[str, str, bool]]]:
        """Read the pending outputs.

        Returns:
            Outputs (cf. `save()`), by store entry.

        Raises:
            StoreError: The store failed.
        """
        chunks: list[list[tuple[str, str, bool]]] = []
        while (chunk := self.store.get(self._key(len(chunks)))) is not None:
            chunks.append(chunk)
        return chunks

    def _finish(
        self, outputs: list[tuple[str, str, bool]], ended: float | None
    ) -> None:
        """Try once to record or drop outputs.

        Args:
            outputs: Outputs (cf. `save()`); those that are done are removed.
            ended: End of the task (seconds since the epoch), if it
                succeeded.

        Raises:
            StoreError: The store failed for the outputs that are left.
        """
        failed = []
        error: StoreError | None = None
        for key, node, directory in outputs:
            try:
                if ended is not None:
                    self._write(key, _entry(node, directory) | {ENDED_KEY: ended})
                self._drop_note(key)
            except StoreError as exc:
                failed.append((key, node, directory))
                error = exc
        outputs[:] = failed
        if error is not None:
            raise error

    def _write(self, key: str, entry: dict[str, Any]) -> None:
        """Record a finished write, unless one that ended later is known.

        Args:
            key: Key of the path.
            entry: Entry, with the end of the task.

        Raises:
            StoreError: The store failed.
        """
        last = self.store.get(finished_key(key))
        if last is not None and last[ENDED_KEY] > entry[ENDED_KEY]:
            return
        try:
            self._set(finished_key(key), entry)
        except StoreFullError:
            # the entry noted at acceptance is larger, and makes room
            noted = self._drop_note(key)
            try:
                self._set(finished_key(key), entry)
            except StoreError:
                # others took the room: keep the output found, if possible
                if noted is not None:
                    with suppress(StoreError):
                        self._set(key, noted)
                raise

    def _set(self, key: str, entry: dict[str, Any]) -> None:
        """Write an index entry.

        Args:
            key: Key of the entry.
            entry: Entry.

        Raises:
            StoreError: The store failed, or the entry is larger than its
                `max_entry_size` (which the gateway's processes may set
                differently).
        """
        try:
            self.store.set(key, entry, ttl=self.ttl)
        except ValueError as exc:
            raise StoreError(str(exc)) from exc

    def _drop_note(self, key: str) -> dict[str, Any] | None:
        """Delete the entry noted at acceptance, unless another task's.

        Args:
            key: Key of the path.

        Returns:
            The deleted entry, if any.

        Raises:
            StoreError: The store failed.
        """
        noted: dict[str, Any] | None = self.store.get(key)
        # not the entry of a task accepted later
        if noted is None or noted.get(TASK_KEY) != self.task:
            return None
        self.store.delete(key)
        return noted

    def _key(self, number: int) -> str:
        """Get the store key of some of the outputs.

        Args:
            number: Number of the entry, from 0.

        Returns:
            Key.
        """
        return f"{self.task}:{number}"


class LocationIndexPlugin(Plugin[LocationIndexConfig, BaseModel]):
    """Resolve logical input URLs, and record where outputs are written.

    Abstract: subclasses implement `inputs()` and `outputs()` for their
    API.

    `forward` (per attempt): rewrites the URL of each logical input to the
    physical URL at the Node that the index names for it (or the default
    Node); records the outputs below a Node's prefix for the `response`
    phase. Unless `shared_work_dir`, every URL in the work dir or at a Node
    is mapped into the caller's directory (`owner_segment()`), and tasks
    without an owner that use them are refused (403); URLs elsewhere get
    the spelling check (`StorageMap.check_spelling()`, 400). Later stages of
    a task (FOCA 0.25) read the inputs that the task's own outputs replace
    where the first stage did, as the index names the outputs' Nodes by then.

    `response` (the accepted attempt): notes those outputs in the index, and
    keeps them as pending.

    `on_task_finished` (a hook of the gateway, e.g., proTES, not of FOCA's
    plugin engine): records the pending outputs of a task that completed as
    written, and drops those of others. Of two tasks that write one path at
    different Nodes, the index names the Node of the one that ended last.
    Gateways that don't call the hook, or don't give tasks an identifier,
    keep the entries noted at acceptance: there, the task accepted last wins.

    Attributes:
        settings: Validated admin settings.
        storage: Mapping of the logical prefix.
    """

    Config: ClassVar[type[BaseModel]] = LocationIndexConfig
    capabilities = frozenset({"logical-work-dir", "data-location-index"})
    data_stored = (
        "Per owner (a hash of the caller's identity) and logical output"
        " URL (hashed): the name of the Node whose storage holds the"
        " object, and when the task that wrote it ended; for up to 'ttl'",
        "Per accepted task (hashed identifier): its outputs at Nodes (hashed"
        " as above, with their Nodes), until the gateway says that the task"
        " finished; for up to 'ttl'",
        "Per owner (hashed): the number of index entries written in the"
        " current 'budget_window' (the owner's write budget)",
    )

    settings: LocationIndexConfig
    storage: StorageMap

    def setup(self, config: LocationIndexConfig) -> None:
        """Keep the settings; idempotent.

        Warns if the work dir is shared by all owners.

        Args:
            config: Validated admin settings.
        """
        self.settings = config
        self.storage = StorageMap.from_config(config)
        if config.shared_work_dir:
            logger.warning(
                "%r: shared_work_dir is on: all owners share one layout below"
                " each Node's prefix, so where backends can access a Node's"
                " storage, any owner's tasks can read, overwrite or delete the"
                " objects of others; use it for single-tenant deployments only",
                self.id,
            )

    def inputs(self, payload: Any) -> list[MutableMapping[str, Any]]:
        """Get the inputs of a request that have URLs.

        Args:
            payload: Payload of the outbound request (changeable).

        Returns:
            Inputs, each a mapping whose `url` is a string; changes to them
            change the payload.

        Raises:
            NotImplementedError: Always; subclasses implement it.
        """
        raise NotImplementedError

    def outputs(self, payload: Any) -> list[MutableMapping[str, Any]]:
        """Get the outputs of a request that have URLs.

        Args:
            payload: Payload of the outbound request (changeable).

        Returns:
            Outputs, each a mapping whose `url` is a string; changes to
            them change the payload (outputs at Nodes are mapped into the
            owner's sub-prefix).

        Raises:
            NotImplementedError: Always; subclasses implement it.
        """
        raise NotImplementedError

    def on_forward(self, outbound: OutboundRequest, ctx: Context) -> None:
        """Resolve the logical inputs; note the outputs at Nodes.

        Args:
            outbound: Outbound request to a backend (changed in place).
            ctx: Context of the call.

        Raises:
            Rejected: The request has more than `max_task_urls` input and
                output URLs in total (422, before any other check); an
                input or output URL in the work dir or at a Node is unsafe,
                or another spelling of one (400); the request uses the work
                dir or a Node's storage, but has no owner, and the work dir
                isn't shared (403); an output is in the logical work dir,
                but no Node's storage; an input's location is unknown and
                there's no default Node; the request has more than
                `max_urls` logical inputs or outputs at Nodes, needs more
                than `max_lookups` store reads, or exceeds the owner's
                `max_writes_per_owner` (422; not checked for later stages,
                which record nothing).
            StoreError: The store failed (the step fails: logical URLs are
                never forwarded unresolved).
            PluginError: `budget_window` is longer than the store's
                `max_ttl` (the step fails for every task).
        """
        ctx.state.pop("written", None)
        # FOCA 0.24 has no `ctx.stage`
        later = getattr(ctx, "stage", None) is not None
        # where the accepted first stage read inputs that it was to replace
        kept = ctx.state.get("located", {}) if later else {}
        if not later:
            ctx.state.pop("located", None)
        inputs = self.inputs(outbound.payload)
        total = len(inputs) + len(self.outputs(outbound.payload))
        if total > self.settings.max_task_urls:
            raise Rejected(
                f"At most {self.settings.max_task_urls} input and output URLs"
                " per request",
                status=422,
            )
        self._check_window(ctx)
        logical: list[tuple[MutableMapping[str, Any], str]] = []
        at_nodes: list[tuple[MutableMapping[str, Any], str, str]] = []
        for item in inputs:
            try:
                path = self.storage.relative(item["url"])
                located = self.storage.locate(item["url"]) if path is None else None
                if path is None and located is None:
                    self.storage.check_spelling(item["url"])
            except InvalidUrl as exc:
                raise Rejected(f"Input URL {shown(item['url'])}: {exc}") from exc
            if path is not None:
                logical.append((item, path))
            elif located is not None:
                at_nodes.append((item, *located))
        outputs = self._outputs_at_nodes(outbound.payload)
        segment = self._segment(ctx, bool(logical or at_nodes or outputs))
        moved = 0
        if segment is not None and self.settings.owner_qualified_urls:
            before = len(logical)
            qualified = self._unqualify(logical, at_nodes, outputs, segment)
            # logical inputs read in place at the central Node
            moved = before - len(logical)
            if qualified:
                ctx.record("owner_qualified_urls", qualified)
        written = self._written(outputs)
        if (
            len(logical) > self.settings.max_urls
            or len(written) > self.settings.max_urls
        ):
            raise Rejected(
                f"At most {self.settings.max_urls} logical inputs and outputs at"
                " Nodes per request",
                status=422,
            )
        index = self._index(ctx)
        here = outbound.backend.labels.get(self.settings.node_label)
        counts = {"index": 0, "default": 0, "remote": 0}
        replaced: dict[str, list[tuple[str, bool]]] = {}
        for output_node, output_path, directory in written:
            replaced.setdefault(output_path, []).append((output_node, directory))
        read_at: dict[str, list[str]] = {}
        for item, path in logical:
            source = "index"
            try:
                if path in kept and kept[path][0] in self.settings.nodes:
                    node, source = kept[path]
                else:
                    node = index.node(path) if index is not None else None
            except LookupBudgetExceeded as exc:
                raise Rejected(
                    f"Locating the inputs needs more than {exc} index reads",
                    status=422,
                ) from exc
            if node is None:
                node = self.settings.default_node
                if node is None:
                    raise Rejected(
                        f"Input URL {shown(item['url'])} is in the logical work dir,"
                        " but its location is unknown",
                        status=422,
                    )
                source = "default"
            counts[source] += 1
            if not later and any(
                output_node != node and (level == 0 or directory)
                for level, covering in enumerate(enclosing(path))
                for output_node, directory in replaced.get(covering, ())
            ):
                # `response` records an output at another Node there, so that
                # the index names that Node, also if the task fails without
                # writing it (file outputs don't cover paths below them, cf.
                # `LocationIndex.node()`). Only these: the state's size is
                # limited
                read_at[path] = [node, source]
            if here is not None and node != here:
                counts["remote"] += 1
            item["url"] = self.storage.physical(path, node, segment)
        if segment is not None:
            self._isolate([*at_nodes, *outputs], segment)
        if moved and here is not None and here != self.storage.identity_node:
            counts["remote"] += moved
        if logical or moved:
            ctx.record("inputs_from_index", counts["index"])
            ctx.record("inputs_at_default_node", counts["default"])
            if here is not None:
                ctx.record("inputs_at_other_nodes", counts["remote"])
        if index is not None and index.stale:
            ctx.record("stale_entries", index.stale)
        # only checked here: the budget is taken in `response`, by the
        # accepted attempt, so that tasks that a later step rejects, or that
        # no backend accepts, take none of it; not for later stages, whose
        # outputs aren't recorded
        if (
            written
            and index is not None
            and not later
            and not index.within_budget(
                len(written), self.settings.max_writes_per_owner
            )
        ):
            raise Rejected(
                "The caller's budget of location index entries is used up"
                f" ({self.settings.max_writes_per_owner} per"
                f" {self.settings.budget_window:g} seconds)",
                status=422,
            )
        if written:
            ctx.state["written"] = [list(entry) for entry in written]
        if read_at:
            ctx.state["located"] = read_at

    def on_response(self, response: BackendResponse, ctx: Context) -> None:
        """Take the outputs from the owner's budget, and note them.

        They are also kept as pending, if the task has an identifier, for
        `on_task_finished()`. Store errors are recorded (annotation
        `store_error`), not raised: the backend has accepted the request.
        Outputs beyond the budget (of tasks that passed the check in
        `forward` together) aren't recorded (annotation `budget_exceeded`).

        Args:
            response: Response to the client (left unchanged).
            ctx: Context of the call.
        """
        written = ctx.state.get("written") or []
        index = self._index(ctx)
        if not written or index is None:
            if written:
                ctx.record("outputs_unrecorded", len(written))
            return
        recorded = 0
        try:
            # taken here, by the accepted attempt only (checked in `forward`;
            # tasks of one owner that passed the check together may exceed it)
            if not index.reserve(
                len(written),
                self.settings.max_writes_per_owner,
                self.settings.budget_window,
            ):
                ctx.record("budget_exceeded", True)
                ctx.record("outputs_unrecorded", len(written))
                return
            task, kept = None, 0
            if ctx.task_id:
                pending = PendingOutputs(index.store, ctx.task_id, self.settings.ttl)
                # first, so that what is noted below for the task can be dropped
                kept = pending.save(
                    [(index.key(path), node, isdir) for node, path, isdir in written]
                )
                task = pending.task
                if kept < len(written):
                    ctx.record("store_error", True)
            for node, path, directory in written:
                # those that aren't pending are noted as without the hook
                index.record(path, node, directory, task if recorded < kept else None)
                recorded += 1
        except (StoreError, ValueError):  # the latter: above `max_entry_size`
            ctx.record("store_error", True)
        ctx.record("outputs_recorded", recorded)
        if recorded < len(written):
            ctx.record("outputs_unrecorded", len(written) - recorded)

    def on_task_finished(self, event: Any, store: Store | None) -> None:
        """Record the outputs of a completed task as written; drop others.

        A hook of the gateway (e.g., proTES 0.11.0 or later), called at
        least once per task that finished at its backend, whether or not the
        plugin ran for it; other tasks' events change nothing.

        Args:
            event: Finished task, as the gateway passes it (e.g., proTES'
                `TaskFinished`), with `task_id`, `state` and `end_time`.
            store: The plugin's store; `None` if the gateway passes none.

        Raises:
            StoreError: The store failed, also when tried again; if the
                gateway repeats the event, the rest is done then.
        """
        task_id = getattr(event, "task_id", None)
        if store is None or not isinstance(task_id, str) or not task_id:
            return
        PendingOutputs(store, task_id, self.settings.ttl).finish(
            complete=getattr(event, "state", None) == COMPLETE,
            end_time=getattr(event, "end_time", None),
        )

    def is_directory(self, item: Mapping[str, Any]) -> bool:
        """Check whether an output is a directory.

        Outputs whose URL ends with `/` are directories anyway.

        Args:
            item: Output (cf. `outputs()`).

        Returns:
            `False`; subclasses whose API types outputs override it.
        """
        return False

    def _outputs_at_nodes(
        self, payload: Any
    ) -> list[tuple[MutableMapping[str, Any], str, str]]:
        """Get the outputs that are written to a Node's storage.

        Args:
            payload: Payload of the outbound request.

        Returns:
            Each output below a Node's prefix, with the Node's name and the
            output's path below the prefix (its logical path), in order.

        Raises:
            Rejected: An output's path at a Node, or in the logical work
                dir, is unsafe (400); an output is in the logical work dir,
                but no Node's storage (422): it would be written where the
                index can't find it.
        """
        found: list[tuple[MutableMapping[str, Any], str, str]] = []
        for item in self.outputs(payload):
            url = item["url"]
            try:
                located = self.storage.locate(url)
                logical = self.storage.relative(url) if located is None else None
                if located is None and logical is None:
                    self.storage.check_spelling(url)
            except InvalidUrl as exc:
                raise Rejected(f"Output URL {shown(url)}: {exc}") from exc
            if logical is not None:
                raise Rejected(
                    f"Output URL {shown(url)} is in the logical work dir; outputs"
                    " must be written to a Node's storage",
                    status=422,
                )
            if located is not None:
                found.append((item, *located))
        return found

    def _written(
        self, outputs: list[tuple[MutableMapping[str, Any], str, str]]
    ) -> list[tuple[str, str, bool]]:
        """Get the index entries of the outputs at Nodes.

        Args:
            outputs: Outputs at Nodes, each with its Node and path (cf.
                `_outputs_at_nodes()`).

        Returns:
            Node name, logical path and whether it's a directory, of each
            output, without duplicates, in order.
        """
        found: dict[tuple[str, str], bool] = {}
        for item, node, path in outputs:
            directory = (
                path.endswith("/")
                or item["url"].endswith("/")
                or self.is_directory(item)
            )
            key = (node, path.rstrip("/"))
            found[key] = found.get(key, False) or directory
        return [(node, path, directory) for (node, path), directory in found.items()]

    def _segment(self, ctx: Context, used: bool) -> str | None:
        """Get the sub-prefix of the caller's objects.

        Args:
            ctx: Context of the call.
            used: Whether the request has URLs in the work dir or at a
                Node's storage.

        Returns:
            Sub-prefix (cf. `owner_segment()`), or `None` if the work dir is
            shared or the request doesn't use it.

        Raises:
            Rejected: The request uses the work dir, which isn't shared,
                but has no owner (403): its objects would belong to nobody.
        """
        if self.settings.shared_work_dir or not used:
            return None
        parts = owner(
            ctx.principal,
            unattributed_clients=self.settings.index_unattributed_clients,
        )
        if parts is None:
            raise Rejected(
                "Tasks that use the logical work dir or a Node's storage need"
                " an owner: an identified user, or a service client that names"
                " the user it acts for",
                status=403,
            )
        return owner_segment(parts)

    def _unqualify(
        self,
        logical: list[tuple[MutableMapping[str, Any], str]],
        at_nodes: list[tuple[MutableMapping[str, Any], str, str]],
        outputs: list[tuple[MutableMapping[str, Any], str, str]],
        segment: str,
    ) -> int:
        """Remove the caller's own directory from the paths of URLs.

        For `owner_qualified_urls`: a URL that names the caller's directory
        (`<prefix><owner>/...`) has the same path as the URL without it, so
        that it is mapped into the directory once, and outputs share their
        index entries with the plain URLs. A logical input that names the
        directory, where a Node's prefix is the logical prefix (a central
        Node), names that Node's object: it moves to the inputs at Nodes,
        without index lookup, so that files that an engine staged there
        itself are read there. Other owners' directories stay in the paths
        (cf. `unqualified()`).

        Args:
            logical: Logical inputs, each with its path (changed in place).
            at_nodes: Inputs at Nodes, each with its Node and path (changed
                in place).
            outputs: Outputs at Nodes, each with its Node and path (changed
                in place).
            segment: Sub-prefix of the caller.

        Returns:
            Number of URLs that named the caller's directory.
        """
        count = 0
        for entries in (at_nodes, outputs):
            for position, (item, node, path) in enumerate(entries):
                plain = unqualified(path, segment)
                if plain is not None:
                    entries[position] = (item, node, plain)
                    count += 1
        central = self.storage.identity_node
        plain_logical: list[tuple[MutableMapping[str, Any], str]] = []
        for item, path in logical:
            plain = unqualified(path, segment)
            if plain is None:
                plain_logical.append((item, path))
                continue
            count += 1
            if central is None:
                plain_logical.append((item, plain))
            else:
                at_nodes.append((item, central, plain))
        logical[:] = plain_logical
        return count

    def _isolate(
        self,
        items: list[tuple[MutableMapping[str, Any], str, str]],
        segment: str,
    ) -> None:
        """Map inputs and outputs at Nodes into the owner's sub-prefix.

        Args:
            items: Inputs and outputs at Nodes (changed in place), each with
                its Node and path below the Node's prefix.
            segment: Sub-prefix of the owner.
        """
        for item, node, path in items:
            item["url"] = self.storage.physical(path, node, segment)

    def _check_window(self, ctx: Context) -> None:
        """Check that the store keeps the write budgets for their window.

        The store caps the lifetime of the budget counters at its `max_ttl`
        (the operator's, for this plugin); with a longer `budget_window`,
        owners would get a new budget every `max_ttl`. FOCA exposes the cap
        to plugins only through the store of a call, so the check runs per
        call rather than at startup.

        Args:
            ctx: Context of the call.

        Raises:
            PluginError: `budget_window` is longer than the store's
                `max_ttl`.
        """
        if ctx.store is None:
            return
        max_ttl = ctx.store.max_ttl
        if self.settings.budget_window > max_ttl:
            raise PluginError(
                f"budget_window ({self.settings.budget_window:g} s) of"
                f" {self.id!r} is longer than the max_ttl ({max_ttl:g} s) of"
                " its plugin store, which caps the write budgets' lifetime:"
                " lower budget_window, or raise"
                f' plugins.available."{self.id}".store.max_ttl'
            )

    def _index(self, ctx: Context) -> LocationIndex | None:
        """Get the index of the caller.

        Args:
            ctx: Context of the call.

        Returns:
            Index, or `None` without store or identified caller (then
            nothing is looked up or recorded).
        """
        parts = owner(
            ctx.principal,
            unattributed_clients=self.settings.index_unattributed_clients,
        )
        if ctx.store is None or parts is None:
            return None
        return LocationIndex(
            ctx.store,
            parts,
            self.storage.nodes,
            self.settings.ttl,
            max_reads=self.settings.max_lookups,
        )
