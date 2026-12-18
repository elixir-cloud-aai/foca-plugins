"""Plugin `tes.cache.tasks`: reuse the outputs of an owner's earlier tasks.

A job cache at the gateway, scoped to the task's owner. The `request` step
computes a key of the task (executors, content identities of inputs,
output paths; cf. `key`) and looks it up in FOCA's plugin store
(`ctx.store`), under the caller's identity. If an earlier task with that
key is `COMPLETE` (checked with the gateway's own task endpoint and the
caller's token) and its outputs still hold what it wrote (lineage), the
task is rewritten into a copy task (cf. `copy`): the backend copies the
earlier outputs to the new output URLs instead of running the task. The
`route` step pins the copy task to the backend that holds these outputs;
the `forward` step notes the backend of each attempt, and that the task may
now write its output URLs; the `response` step
records accepted tasks under their key, with the backend that accepted
them, and the identities of their output URLs (lineage), so that tasks
that read them can be cached, too, and hits can be checked.

Design and limits: `DESIGN.md` of the plugin. The plugin API is documented
in FOCA's `docs/plugins.md` (https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
from ipaddress import ip_address
import re
import time
from typing import Annotated, Any
from urllib.parse import quote, unquote
import uuid

from foca.plugins import (
    Backend,
    BackendResponse,
    Context,
    InboundRequest,
    OutboundRequest,
    Plugin,
    Principal,
    Store,
    StoreError,
)
from foca.utils.http import GuardedClient, HttpError
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from foca_plugins.tes.cache.tasks.copy import OutputsMismatch, copy_task, core_seconds
from foca_plugins.tes.cache.tasks.key import (
    NotCacheable,
    content_identity,
    parse_outputs,
    task_key,
)

ENTRY_KEY = "task"
"""First part of the keys of cache entries (cf. `Store.key_for()`)."""

LINEAGE_KEY = "lineage"
"""First part of the keys of the last writers of output URLs (all owners)."""

PREFIX_KEY = "prefix"
"""First part of the keys of URLs that directory or wildcard outputs wrote."""

READ_KEY = "read"
"""First part of the keys of what tasks read by lineage (one entry each)."""

GENERATION_KEY = "generation"
"""Key of the lineage generation, which revokes all lineage when it changes."""

OWNER_KEY = "owner"
"""First part of the hashes of owners in lineage records."""

NO_HASH = "0" * 64
"""Hash field of lineage records without a value (e.g., no key)."""

TASK_ID = re.compile(r"[A-Za-z0-9._:~-]{1,64}")
"""Task identifiers that lineage records keep (others: none)."""

RECORD_LENGTH = 32 + 4 * 64 + 16 + 1
"""Length of lineage records, the same for all, so replacing one never
grows the store."""

MAX_MARKERS = 1024
"""Most directories that a writer with too many outputs marks."""

MAX_READS = 1024
"""Most URLs that a task reads by lineage (the most inputs or outputs)."""

MAX_URL_DEPTH = 32
"""Most parts of a URL that has lineage (one store read per part)."""

ENDED_STATES = frozenset({"EXECUTOR_ERROR", "SYSTEM_ERROR", "CANCELED", "PREEMPTED"})
"""Final states of earlier tasks other than `COMPLETE`; in all others
(e.g., `CANCELING`), a task may still write."""

GONE_STATUSES = frozenset({401, 403, 404})
"""Statuses of the gateway for earlier tasks that the caller can't get."""


class CopyResources(BaseModel):
    """Resources of copy tasks.

    Attributes:
        cpu_cores: CPU cores.
        ram_gb: Memory, in GB.
    """

    model_config = ConfigDict(extra="forbid")

    cpu_cores: int = Field(default=1, ge=1)
    ram_gb: float = Field(default=0.5, gt=0)


class TasksConfig(BaseModel):
    """Admin settings (`plugins.available."tes.cache.tasks".config`).

    Attributes:
        gateway_url: Public base URL of the gateway's TES API (e.g.,
            `https://tes-gateway.example.org/ga4gh/tes/v1`), whose
            `GET /tasks/{id}` the plugin calls with the caller's token.
        copy_image: Image of the executor of copy tasks; it needs
            `copy_command`, e.g., a pinned small base image.
        copy_command: Command of the executor of copy tasks.
        copy_resources: Resources of copy tasks.
        cache_ttl: Seconds that entries and lineage records are kept; set
            it below the retention of the storage of outputs, and above
            the longest run time of tasks.
        entry_tasks: Most tasks kept per key, newest first; each lookup
            reads up to this many tasks from the gateway.
        max_outputs: Most outputs of a task that is cached.
        max_inputs: Most inputs of a task that is cached.
        immutable_urls: Regular expressions (whole match) of input URLs
            whose content never changes, as the operator vouches; the URL
            is their identity. URLs with dot segments in their path, user
            information, backslashes, percent-encoded dots, slashes,
            backslashes or percent signs, or a wrong number of slashes
            before the host never match.
        probe_etags: Whether to identify `https` file inputs by a strong
            `ETag` of a `HEAD` request (to the input's host).
        lineage_locations: URL prefixes (whole path segments) below which
            nothing but tasks through the gateway writes: no uploads, no
            tasks sent to backends directly. The operator vouches for it,
            as the plugin can't verify it. Only files there are reused, and
            identify the inputs that read them, unless they were rewritten
            since. None by default: the plugin then only records tasks.
            Changing them revokes all lineage.
        max_lineage_checks: Most earlier tasks read from the gateway per
            phase to check lineage (that the writer of an input completed,
            or that the earlier writer of an output finished); beyond, an
            input has no lineage identity, and an output's lineage is
            contested.
        mutable_image_tags: Image tags that move; images with them (or
            without tag) are not cached.
        require_image_digest: Whether only images pinned by digest are
            cached. On by default: tags can move; turn it off only if the
            images' tags other than `mutable_image_tags` never move.
        tag_prefix: Prefix of the tags of copy tasks (`source_task`,
            `source_backend`, `avoided_core_seconds`); the caller's own
            tags under it are removed from every task. Empty: no tags, and
            none are removed.
        cache_unattributed_clients: Whether service clients that name no
            user they act for are cached, as one owner per client. Off by
            default, as the users behind such a client would share its
            outputs (e.g., a gateway that doesn't pass the user it reads
            from its own header on to plugins).
    """

    model_config = ConfigDict(extra="forbid")

    gateway_url: HttpUrl
    copy_image: str = Field(min_length=1, max_length=512)
    copy_command: list[Annotated[str, Field(min_length=1)]] = Field(
        default=["true"], min_length=1
    )
    copy_resources: CopyResources = CopyResources()
    cache_ttl: float = Field(default=7 * 86400, gt=0)
    entry_tasks: int = Field(default=2, ge=1, le=8)
    max_outputs: int = Field(default=64, ge=1, le=1024)
    max_inputs: int = Field(default=64, ge=1, le=1024)
    immutable_urls: list[str] = []
    probe_etags: bool = False
    lineage_locations: list[str] = []
    max_lineage_checks: int = Field(default=4, ge=0, le=64)
    mutable_image_tags: list[str] = ["latest"]
    require_image_digest: bool = True
    tag_prefix: str = Field(default="cache.", max_length=64)
    cache_unattributed_clients: bool = False

    @field_validator("gateway_url")
    @classmethod
    def _https_only(cls, value: HttpUrl) -> HttpUrl:
        """Refuse gateway URLs that aren't `https`.

        Args:
            value: URL.

        Returns:
            The URL.

        Raises:
            ValueError: The scheme is not `https`, or the URL has a query or
                fragment.
        """
        if value.scheme != "https":
            raise ValueError("gateway_url must be an https URL")
        if value.query or value.fragment:
            raise ValueError("gateway_url must have no query or fragment")
        return value

    @field_validator("immutable_urls")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        """Refuse invalid regular expressions.

        Args:
            value: Patterns.

        Returns:
            The patterns.

        Raises:
            ValueError: A pattern is invalid (named by its position).
        """
        for position, pattern in enumerate(value):
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError(
                    f"immutable_urls.{position} is no regular expression"
                ) from None
        return value

    @field_validator("lineage_locations")
    @classmethod
    def _plain_locations(cls, value: list[str]) -> list[str]:
        """Normalize locations; refuse those that aren't plain URLs.

        Args:
            value: URL prefixes.

        Returns:
            The locations (cf. `_location()`).

        Raises:
            ValueError: A URL prefix is no location, or has too many parts
                to match any file (named by its position).
        """
        locations = []
        for position, prefix in enumerate(value):
            location = _location(prefix.removesuffix("/"))
            if location is None or _prefixes(location) is None:
                raise ValueError(
                    f"lineage_locations.{position} must be a plain URL (cf."
                    " README, 'Lineage locations') with at most"
                    f" {MAX_URL_DEPTH} parts"
                )
            locations.append(location)
        return locations


class TasksParams(BaseModel):
    """Parameters of the plugin in a pipeline step.

    Attributes:
        reuse: Whether to reuse earlier tasks; `false` only records tasks
            (e.g., to fill the cache, or to compare runs without it).
    """

    model_config = ConfigDict(extra="forbid")

    reuse: bool = True


class Uncovered(Exception):
    """An earlier output lies outside `lineage_locations`."""


class MisroutedCopy(Exception):
    """A copy task was about to go to another backend than its pin."""


class Tasks(Plugin[TasksConfig, TasksParams]):
    """Reuse the outputs of the owner's identical earlier tasks.

    Attributes:
        settings: Validated admin settings.
        base_url: `gateway_url` without trailing slash.
        patterns: Compiled `immutable_urls`.
        lineage: Whether `lineage_locations` lists any location.
        scope: First half of lineage generations: a hash of
            `lineage_locations`, so that changing them revokes all lineage.
        suspended: Whether revoking lineage failed (cf. `_revoke()`).
    """

    Config = TasksConfig
    Params = TasksParams
    apis = frozenset({"tes"})
    capabilities = frozenset({"task-result-caching"})
    maturity = "experimental"
    description = (
        "Reuses the outputs of an identical earlier task of the same owner:"
        " the task is rewritten into a copy task that copies the earlier"
        " outputs to the requested output URLs. Tasks are identical if their"
        " executors, inputs (by content identity) and output paths are; only"
        " the caller's own tasks are reused."
    )
    data_transfers = (
        "Hosts of task inputs: HEAD requests to the input URLs; only if the"
        " admin enables 'probe_etags'",
    )
    data_stored = (
        "Identifiers of the caller's tasks at the gateway and of the backends"
        " that accepted them, with the URLs that each read by lineage and"
        " their writers' identifiers, by a hash of the caller's identity and"
        " of the task's cache key, for up to 'cache_ttl'",
        "Per output URL of every accepted task (of all callers), by a hash of"
        " the URL: the last writer's task identifier, cache key, and hashes"
        " of its owner and output path; markers of URLs that directory"
        " outputs wrote; a lineage generation; for up to 'cache_ttl'; only"
        " with 'lineage_locations'",
    )

    settings: TasksConfig
    base_url: str
    patterns: tuple[re.Pattern[str], ...]
    lineage: bool
    scope: str
    suspended: bool

    def setup(self, config: TasksConfig) -> None:
        """Keep the settings; idempotent.

        Args:
            config: Validated admin settings.
        """
        self.settings = config
        self.base_url = str(config.gateway_url).rstrip("/")
        self.patterns = tuple(re.compile(pattern) for pattern in config.immutable_urls)
        self.lineage = bool(config.lineage_locations)
        self.scope = _sha("\n".join(sorted(set(config.lineage_locations))))[:16]
        self.suspended = False

    def on_request(self, request: InboundRequest, ctx: Context) -> None:
        """Look up the task; rewrite it into a copy task on a hit.

        Never fails a request for the cache: tasks that can't be cached, and
        lookups that fail, run as they are (annotation `cache`: `skipped`
        or `miss`). Tags under `tag_prefix` are the plugin's: those of
        the caller are removed from every task.

        Args:
            request: Inbound request with the task (a copy).
            ctx: Context of the call.
        """
        task = request.payload
        if isinstance(task, dict):
            _strip_tags(task, self.settings.tag_prefix)
        owner = _owner(ctx.principal)
        reason = None
        if owner is None:
            reason = "no_owner"
        elif (
            ctx.principal.subject_type == "client"
            and not ctx.principal.acting_for
            and not self.settings.cache_unattributed_clients
        ):
            reason = "unattributed_client"
        elif not isinstance(task, dict):
            reason = "invalid_task"
        if owner is None or reason is not None:
            ctx.record("cache", "skipped")
            ctx.record("reason", reason)
            return
        ctx.state["owner"] = list(owner)
        ctx.state["outputs"] = _written(task)
        try:
            key = task_key(
                task,
                self._identify,
                (lambda item: self._probe(item, owner, ctx))
                if self.settings.probe_etags or self.lineage
                else None,
                mutable_tags=self.settings.mutable_image_tags,
                require_digest=self.settings.require_image_digest,
                max_outputs=self.settings.max_outputs,
                max_inputs=self.settings.max_inputs,
            )
        except NotCacheable as exc:
            ctx.record("cache", "skipped")
            ctx.record("reason", exc.reason)
            return
        ctx.state["key"] = key
        if not _params(ctx).reuse:
            ctx.record("cache", "miss")
            ctx.record("reason", "reuse_off")
            return
        found = self._lookup(task, key, owner, ctx)
        if found is None:
            ctx.record("cache", "miss")
            return
        earlier, item, copy = found
        pin = item.get("backend")
        if not isinstance(pin, str) or not pin:
            # the outputs to copy live at the storage of an unknown backend
            ctx.record("cache", "miss")
            ctx.record("reason", "unknown_backend")
            return
        source = item.get("source", item["id"])
        backend = item.get("source_backend") or pin
        avoided = item.get("core_seconds", core_seconds(earlier))
        prefix = self.settings.tag_prefix
        if prefix:
            copy["tags"][f"{prefix}source_task"] = source
            copy["tags"][f"{prefix}source_backend"] = backend
            if avoided is not None:
                copy["tags"][f"{prefix}avoided_core_seconds"] = str(round(avoided))
        task.clear()
        task.update(copy)
        ctx.state["source"] = source
        ctx.state["copied"] = item["id"]
        ctx.state["pin"] = pin
        ctx.state["reads"] = ctx.state.pop("copy_reads")
        ctx.record("cache", "hit")
        ctx.state["source_backend"] = backend
        ctx.record("source_backend", backend)
        if avoided is not None:
            ctx.state["core_seconds"] = avoided
            ctx.record("avoided_core_seconds", round(avoided, 3))

    def on_route(self, candidates: Sequence[Backend], ctx: Context) -> list[Backend]:
        """Pin a copy task to the backend that holds the outputs it copies.

        The earlier outputs live at the storage of the backend that wrote
        them, which other backends can't read (or, for URLs relative to a
        backend's own storage, read as other objects). If that backend is
        no candidate, no backend gets the copy.

        The entry is flagged until a backend accepts the copy, or until the
        next lookup, which runs the task instead of copying again: usually
        a retry, as no backend took the copy (no hook runs then).

        Args:
            candidates: Candidate backends, in order.
            ctx: Context of the call.

        Returns:
            The candidates, unchanged if the task is no copy; else only the
            pinned backend, or none.
        """
        pin = ctx.state.get("pin")
        if pin is None:
            return list(candidates)
        store = ctx.store
        if store is not None:
            entry_key = store.key_for(ENTRY_KEY, *ctx.state["owner"], ctx.state["key"])
            try:
                self._store_entry(store, entry_key, _items(store.get(entry_key)), True)
            except (StoreError, ValueError):
                # a full store refuses the flag, but not to delete the entry
                ctx.record("store_error", True)
                self._remove(store, entry_key, None, ctx)
        kept = [backend for backend in candidates if backend.id == pin]
        if not kept:
            ctx.record("reason", "backend_unavailable")
        return kept

    def on_forward(self, outbound: OutboundRequest, ctx: Context) -> None:
        """Note the backend and time of the attempt.

        The `response` phase runs for the attempt whose backend accepted
        the task, so the backend noted last is that one (for the entry of
        the task); the time orders writers of lineage (cf. `_contested()`).
        Copy tasks go to their pinned backend only (cf. `on_route()`).
        What the task may write is noted before it is sent, as the gateway
        may not learn that the backend accepted it (cf.
        `_announce_writes()`).

        Args:
            outbound: Outbound request to a backend (left unchanged).
            ctx: Context of the call.

        Raises:
            MisroutedCopy: The task is a copy, and the backend is not the
                one it is pinned to (the attempt fails).
        """
        pin = ctx.state.get("pin")
        if pin is not None and outbound.backend.id != pin:
            raise MisroutedCopy(f"copy task pinned to another backend: {pin}")
        ctx.state["forwarded"] = _now()
        if "owner" in ctx.state:
            ctx.state["backend"] = outbound.backend.id
        if ctx.store is not None:
            self._announce_writes(ctx.store, ctx)

    def on_response(self, response: BackendResponse, ctx: Context) -> None:
        """Record the accepted task under its key, and its output URLs.

        The output URLs of every accepted task are recorded, also of tasks
        that the plugin skipped, or whose `request` step failed (from the
        original request), so that their writes revoke earlier lineage.
        Store errors are recorded (annotation `store_error`), not raised:
        the backend has accepted the task.

        Args:
            response: Response to the client, with the gateway's task
                identifier (`client_payload.id`).
            ctx: Context of the call.
        """
        # read again: they may have changed since the `request` phase
        ctx.state.pop("generation", None)
        ctx.state.pop("checked", None)
        store = ctx.store
        if store is None:
            return
        payload = response.client_payload
        task_id = payload.get("id") if isinstance(payload, Mapping) else None
        owner = ctx.state.get("owner")
        key = ctx.state.get("key") if owner is not None else None
        if key is not None and self._misplaced(ctx):
            # outputs computed from, or copied from, data of another backend
            ctx.record("backend_mismatch", True)
            key = None
        if self.lineage:
            writer = tuple(owner) if owner is not None else _owner(ctx.principal)
            self._record_writes(store, writer, key, task_id, _outputs(ctx), ctx)
        if owner is None or key is None or not isinstance(task_id, str) or not task_id:
            return
        try:
            self._record_task(store, owner, key, task_id, ctx)
            ctx.record("cache_stored", True)
        except (StoreError, ValueError):
            # `ValueError`: the entry is larger than the store allows
            ctx.record("store_error", True)

    def _misplaced(self, ctx: Context) -> bool:
        """Tell whether the accepted task read data of another backend.

        Args:
            ctx: Context of the call (state: the accepting `backend`, the
                `pin` of a copy, the `lineage_backends` of the writers of
                inputs with lineage).

        Returns:
            Whether a copy went to another backend than its pin, or a task
            with lineage inputs to another backend than their writers.
        """
        backend = ctx.state.get("backend")
        pin = ctx.state.get("pin")
        if pin is not None:
            return bool(backend != pin)
        return any(other != backend for other in ctx.state.get("lineage_backends", []))

    def _identify(self, item: Mapping[str, Any]) -> str | None:
        """Get the cheap content identity of an input.

        Args:
            item: Input of the task.

        Returns:
            Identity: of inline content, or of an immutable URL; `None` if
            it has none of these, but may have another (cf. `_probe()`).

        Raises:
            NotCacheable: The input can have no identity.
        """
        content = item.get("content")
        if isinstance(content, str):
            return content_identity(content)
        url = item.get("url")
        if not isinstance(url, str) or not url:
            raise NotCacheable("input_without_identity")
        if not _ambiguous(url) and any(
            pattern.fullmatch(url) for pattern in self.patterns
        ):
            return f"url:{url}"
        return None

    def _probe(
        self, item: Mapping[str, Any], owner: tuple[str, ...], ctx: Context
    ) -> str:
        """Get the costly content identity of an input: lineage or `ETag`.

        Args:
            item: Input of the task, with a URL (cf. `_identify()`).
            owner: Owner of the task.
            ctx: Context of the call.

        Returns:
            Identity: of an output of an earlier task of the owner whose
            writer completed (lineage; files only), or of the `ETag` of an
            `https` URL (with `probe_etags`).

        Raises:
            NotCacheable: The input has none.
        """
        url = str(item["url"])
        store = ctx.store
        is_file = (item.get("type") or "FILE") == "FILE"
        if self.lineage and store is not None and is_file:
            try:
                keys = _url_keys(store, url)
                writer = self._writer(store, owner, keys, ctx)
            except StoreError:
                writer = None
            if writer is not None:
                record, backend = writer
                ctx.state.setdefault("reads", []).append(_read(keys, record.task))
                backends = ctx.state.setdefault("lineage_backends", [])
                if backend not in backends:
                    backends.append(backend)
                return f"lineage:{record.key}:{record.path}"
        # the `ETag` of a directory URL says nothing about the files below
        if self.settings.probe_etags and is_file and url.startswith("https://"):
            etag = _etag(url, ctx)
            if etag is not None:
                return f"etag:{etag}:{url}"
        raise NotCacheable("input_without_identity")

    def _writer(
        self,
        store: Store,
        owner: tuple[str, ...],
        keys: list[str] | None,
        ctx: Context,
    ) -> "tuple[Lineage, str] | None":
        """Get the complete last writer of a file URL, if its output holds.

        Args:
            store: Plugin store.
            owner: Owner of the task that reads the URL.
            keys: Store keys of the URL (cf. `_url_keys()`).
            ctx: Context of the call (state: the backends of the writers
                found to hold, kept for the rest of the phase).

        Returns:
            The URL's lineage record and the backend that ran its writer,
            if that completed, is still in its entry with its backend, and
            what it read by lineage is unchanged; otherwise `None`.

        Raises:
            StoreError: The store failed.
        """
        own = self._owner_hash(store, owner)
        record = self._lineage(store, own, keys, ctx)
        if record is None or self._task_state(record.task, ctx) != "complete":
            return None
        # read again: until it completed, the writer may have read a
        # rewritten input, and the URL may have been rewritten as well
        ctx.state.pop("generation", None)
        again = self._lineage(store, own, keys, ctx)
        if again is None or again.task != record.task:
            return None
        held = ctx.state.setdefault("held", {})
        if record.task not in held:
            item = self._writer_item(store, owner, record) or {}
            backend = item.get("backend")
            known = isinstance(backend, str) and backend
            holds = known and self._holds(store, owner, item, ctx)
            held[record.task] = backend if holds else None
        backend = held[record.task]
        return None if backend is None else (record, backend)

    def _owner_hash(self, store: Store, owner: tuple[str, ...] | None) -> str:
        """Get the hash of an owner, as lineage records keep it.

        Args:
            store: Plugin store.
            owner: Owner; `None` for callers without identity.

        Returns:
            Hexadecimal hash (an HMAC with the operator's key secret);
            `NO_HASH` for `None`.
        """
        if owner is None:
            return NO_HASH
        return store.key_for(OWNER_KEY, *owner).partition(":")[2]

    def _covered(self, store: Store, keys: list[str] | None) -> bool:
        """Tell whether a file lies in a location that the operator listed.

        By the keys of the URL's prefixes, so that it also works for files
        that earlier tasks read (cf. `_read()`), of which only the keys are
        stored.

        Args:
            store: Plugin store.
            keys: Store keys of the file's URL (cf. `_url_keys()`).

        Returns:
            Whether the URL or one of its prefixes is one of
            `lineage_locations`.
        """
        return keys is not None and any(
            store.key_for(PREFIX_KEY, location) in keys[1:]
            for location in self.settings.lineage_locations
        )

    def _lineage(
        self, store: Store, owner: str, keys: list[str] | None, ctx: Context
    ) -> "Lineage | None":
        """Get the lineage of a file URL, if it holds for the owner.

        Args:
            store: Plugin store.
            owner: Hash of the owner (cf. `_owner_hash()`).
            keys: Store keys of the URL (cf. `_url_keys()`); `None` for
                URLs that have no lineage.
            ctx: Context of the call (state: the lineage generation, once
                read).

        Returns:
            The record of the URL's last writer, if that is a task of the
            owner with a key, of the current generation, uncontested (no
            other writer may have written the URL after it), and no
            directory or wildcard output wrote the URL or a prefix of it, and
            it lies in one of `lineage_locations`; otherwise `None`.
            Whether the writer completed is up to the caller.

        Raises:
            StoreError: The store failed.
        """
        if keys is None or not self._covered(store, keys):
            return None
        record = _decode(store.get(keys[0]))
        if (
            record is None
            or record.owner != owner
            or record.key == NO_HASH
            or not record.task
            or record.contested
            or record.generation != self._generation(store, ctx)
        ):
            return None
        if any(store.get(marker) is not None for marker in keys[1:]):
            return None
        return record

    def _generation(self, store: Store, ctx: Context) -> str:
        """Get the lineage generation; create it if there is none.

        It always exists, so that a reset replaces it with a value of the
        same size, which a full store doesn't refuse. One that was made with
        other `lineage_locations` is replaced: in a location that wasn't
        listed, others may have written.

        Args:
            store: Plugin store.
            ctx: Context of the call; keeps the generation in its state for
                the rest of the phase.

        Returns:
            Generation: 32 hexadecimal digits.

        Raises:
            StoreError: The store failed (e.g., it is full and has no
                generation yet), or lineage is suspended in this process
                and the reset that ends it failed (cf. `_revoke()`).
        """
        if self.suspended:
            self._reset(store, ctx)
            self.suspended = False
        if "generation" not in ctx.state:
            key = store.key_for(GENERATION_KEY)
            value = store.get(key)
            exists = isinstance(value, str) and len(value) == 32
            if exists and value.startswith(self.scope):
                ctx.state["generation"] = value
            else:
                fresh = self._new_generation()
                store.set(key, fresh)
                ctx.state["generation"] = fresh
                if exists:
                    ctx.record("lineage_reset", True)
        return str(ctx.state["generation"])

    def _new_generation(self) -> str:
        """Make a lineage generation.

        Returns:
            `scope` and 16 random hexadecimal digits.
        """
        return self.scope + uuid.uuid4().hex[16:]

    def _reset(self, store: Store, ctx: Context) -> None:
        """Start a new lineage generation, which revokes all lineage.

        Args:
            store: Plugin store.
            ctx: Context of the call.

        Raises:
            StoreError: The store failed.
        """
        value = self._new_generation()
        store.set(store.key_for(GENERATION_KEY), value)
        ctx.state["generation"] = value
        ctx.record("lineage_reset", True)

    def _task_state(self, task_id: str, ctx: Context) -> str:
        """Get the state of an earlier task of the caller, for lineage.

        At most `max_lineage_checks` tasks are read per phase; answers are
        kept for the rest of the phase.

        Args:
            task_id: Identifier of the task at the gateway.
            ctx: Context of the call.

        Returns:
            `complete`, `running` (it may still write), `ended` (it failed
            or was canceled) or `unknown` (not read, or no usable answer).
        """
        checked = ctx.state.setdefault("checked", {})
        if task_id in checked:
            return str(checked[task_id])
        http, token = ctx.http, ctx.principal.token
        if (
            http is None
            or not token
            or len(checked) >= self.settings.max_lineage_checks
        ):
            return "unknown"
        verdict = self._check(task_id, http, token)
        if isinstance(verdict, dict):
            state = "complete"
        else:
            state = {"next": "running", "ended": "ended"}.get(verdict, "unknown")
        checked[task_id] = state
        return state

    def _lookup(
        self,
        task: Mapping[str, Any],
        key: str,
        owner: tuple[str, ...],
        ctx: Context,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
        """Find a complete earlier task with the key, whose outputs hold.

        The tasks of the entry are read from the gateway, newest first,
        until the first that is complete, with all outputs in
        `lineage_locations`: that one decides. Failed or
        vanished tasks, and complete ones whose outputs were rewritten
        since (cf. `_verify()`), are removed from the entry.

        Args:
            task: The new task.
            key: Cache key.
            owner: Owner of the task.
            ctx: Context of the call.

        Returns:
            The earlier task (view `BASIC`), its item of the entry and the
            copy task (without the plugin's tags), or `None` on a miss.
        """
        store, http, token = ctx.store, ctx.http, ctx.principal.token
        if store is None or http is None or not token:
            ctx.record("reason", "no_lookup")
            return None
        if not self.lineage:
            ctx.record("reason", "unverifiable")
            return None
        entry_key = store.key_for(ENTRY_KEY, *owner, key)
        dropped: set[str] = set()
        for item in self._candidates(store, entry_key, ctx):
            if item["id"] in dropped:
                continue
            verdict = self._check(item["id"], http, token)
            if verdict == "next":
                continue
            if verdict == "failed":
                ctx.record("reason", "lookup_failed")
                return None
            if isinstance(verdict, dict):
                try:
                    return self._reuse(
                        task, key, owner, verdict, item, store, entry_key, ctx
                    )
                except Uncovered:
                    ctx.record("reason", "unverifiable")
                    continue
            # `gone` or `ended`
            ctx.record("reason", "invalidated")
            dropped.add(item["id"])
            if verdict == "ended" and "copied" in item:
                # the copy couldn't read what it copied: don't copy it again
                dropped.add(item["copied"])
            self._remove(store, entry_key, dropped, ctx)
        return None

    def _candidates(
        self, store: Store, entry_key: str, ctx: Context
    ) -> list[dict[str, Any]]:
        """Get the tasks of an entry that a lookup may reuse.

        Args:
            store: Plugin store.
            entry_key: Key of the entry.
            ctx: Context of the call.

        Returns:
            Tasks, newest first; none if the store failed, or if no backend
            has accepted the last copy of one of them (yet): the task then
            runs, and the next lookup may reuse them again.
        """
        try:
            entry = store.get(entry_key)
            items = _items(entry)
            if not isinstance(entry, dict) or not entry.get("copying"):
                return items
            self._store_entry(store, entry_key, items)
        except (StoreError, ValueError):
            ctx.record("reason", "store_error")
            return []
        ctx.record("reason", "copy_not_accepted")
        return []

    def _reuse(
        self,
        task: Mapping[str, Any],
        key: str,
        owner: tuple[str, ...],
        earlier: dict[str, Any],
        item: dict[str, Any],
        store: Store,
        entry_key: str,
        ctx: Context,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
        """Build the copy task of a complete earlier task, if it holds.

        Args:
            task: The new task.
            key: Cache key.
            owner: Owner of the task.
            earlier: The complete earlier task.
            item: Its item of the entry.
            store: Plugin store.
            entry_key: Key of the entry.
            ctx: Context of the call (state, set here: `copy_reads`, what
                the copy task reads, cf. `_read()`).

        Returns:
            The earlier task, its item and the copy task; `None` if the
            earlier task lacks an output, or its outputs were rewritten.

        Raises:
            Uncovered: One of its outputs is outside the locations that the
                operator listed; an older task's may not be.
        """
        try:
            copy = copy_task(
                task,
                earlier,
                image=self.settings.copy_image,
                command=self.settings.copy_command,
                cpu_cores=self.settings.copy_resources.cpu_cores,
                ram_gb=self.settings.copy_resources.ram_gb,
            )
        except OutputsMismatch:
            ctx.record("reason", "outputs_mismatch")
            return None
        sources = [
            (_url_keys(store, source["url"]), _sha(source["path"]))
            for source in copy["inputs"]
        ]
        if not all(self._covered(store, keys) for keys, _ in sources):
            raise Uncovered
        # a reset since the request read the generation revokes the hit
        ctx.state.pop("generation", None)
        try:
            own = self._owner_hash(store, owner)
            holds = True
            for keys, path in sources:
                record = self._lineage(store, own, keys, ctx)
                if (
                    record is None
                    or record.key != key
                    or record.path != path
                    or record.task != item["id"]
                ):
                    holds = False
                    break
            if holds:
                holds = self._holds(store, owner, item, ctx)
        except StoreError:
            ctx.record("reason", "store_error")
            return None
        if not holds:
            ctx.record("reason", "stale_outputs")
            self._remove(store, entry_key, {item["id"]}, ctx)
            return None
        ctx.state["copy_reads"] = [_read(keys, item["id"]) for keys, _ in sources]
        return earlier, item, copy

    def _holds(
        self,
        store: Store,
        owner: tuple[str, ...],
        item: Mapping[str, Any],
        ctx: Context,
    ) -> bool:
        """Tell whether what a task read by lineage is still unchanged.

        A task's item keeps the number of URLs that it read by lineage
        (`reads`; for a copy task, the outputs it copied), and the store
        one entry for each (cf. `_read()`). Each URL must still have the
        lineage of the writer that the task read it from: a rewrite since,
        also one while the task waited to read, makes its outputs unknown.
        Only the task itself may have rewritten it: its record is
        contested if it didn't replace that writer's (cf.
        `_record_writes()`).

        Args:
            store: Plugin store.
            owner: Owner of the task.
            item: The task's item of its entry.
            ctx: Context of the call.

        Returns:
            Whether every URL still has the lineage of its writer; `False`
            for copy tasks without `reads`, and for missing or invalid
            entries.

        Raises:
            StoreError: The store failed.
        """
        reads = item.get("reads")
        if reads is None and "source" not in item:
            return True
        if not isinstance(reads, int) or not 1 <= reads <= MAX_READS:
            return False
        own = self._owner_hash(store, owner)
        for number in range(reads):
            read = store.get(store.key_for(READ_KEY, *owner, item["id"], str(number)))
            if not isinstance(read, dict):
                return False
            record = self._lineage(store, own, read.get("keys"), ctx)
            if record is None or record.task not in (read.get("writer"), item["id"]):
                return False
        return True

    def _writer_item(
        self, store: Store, owner: tuple[str, ...], record: "Lineage"
    ) -> dict[str, Any] | None:
        """Get the item of the writer of a lineage record in its entry.

        Args:
            store: Plugin store.
            owner: Owner of the writer (the caller).
            record: Lineage record.

        Returns:
            The writer's item; `None` if it is gone (e.g., expired).

        Raises:
            StoreError: The store failed.
        """
        entry = store.get(store.key_for(ENTRY_KEY, *owner, record.key))
        for item in _items(entry):
            if item["id"] == record.task:
                return item
        return None

    def _check(
        self, task_id: str, http: GuardedClient, token: str
    ) -> dict[str, Any] | str:
        """Get an earlier task from the gateway, with the caller's token.

        Args:
            task_id: Identifier of the task at the gateway.
            http: HTTP client of the call.
            token: Caller's access token.

        Returns:
            The task if it is `COMPLETE`, or else a verdict: `next` (it may
            still complete or write, e.g., `CANCELING`, or its state is
            unknown), `ended` (it failed or was canceled), `gone`
            (it isn't the caller's, or vanished) or `failed` (the gateway's
            answer is unusable).
        """
        url = f"{self.base_url}/tasks/{quote(task_id, safe='')}"
        try:
            answer = http.get(
                url,
                params={"view": "BASIC"},
                headers={"Authorization": f"Bearer {token}"},
            )
        except HttpError:
            return "failed"
        if answer.status in GONE_STATUSES:
            return "gone"
        try:
            earlier = answer.json() if answer.status == 200 else None
        except ValueError:
            earlier = None
        if not isinstance(earlier, dict):
            return "failed"
        state = earlier.get("state")
        if state == "COMPLETE":
            return earlier
        if state in ENDED_STATES:
            return "ended"
        return "next"

    def _store_entry(
        self,
        store: Store,
        entry_key: str,
        items: list[dict[str, Any]],
        copying: bool = False,
    ) -> None:
        """Store the tasks of an entry; delete the entry if there are none.

        Args:
            store: Plugin store.
            entry_key: Key of the entry.
            items: Tasks.
            copying: Whether to flag that a copy of one of them was sent to
                its backend, and not accepted yet.

        Raises:
            StoreError: The store failed.
            ValueError: The entry is larger than the store allows.
        """
        if not items:
            store.delete(entry_key)
            return
        entry: dict[str, Any] = {"tasks": items}
        if copying:
            entry["copying"] = True
        store.set(entry_key, entry, ttl=self.settings.cache_ttl)

    def _remove(
        self, store: Store, entry_key: str, task_ids: set[str] | None, ctx: Context
    ) -> None:
        """Remove tasks from an entry.

        Args:
            store: Plugin store.
            entry_key: Key of the entry.
            task_ids: Identifiers of the tasks at the gateway; `None` for
                all.
            ctx: Context of the call.
        """
        try:
            items = [
                item
                for item in _items(store.get(entry_key))
                if task_ids is not None and item["id"] not in task_ids
            ]
            self._store_entry(store, entry_key, items)
        except StoreError:
            ctx.record("store_error", True)

    def _record_task(
        self, store: Store, owner: list[str], key: str, task_id: str, ctx: Context
    ) -> None:
        """Add an accepted task to the entry of its key, newest first.

        What it read by lineage is stored first, one entry per URL, so that
        entries stay within the store's size limit.

        Args:
            store: Plugin store.
            owner: Owner of the task.
            key: Cache key.
            task_id: Identifier of the task at the gateway.
            ctx: Context of the call (state: `backend` that accepted the
                task; of a hit: `source`, `source_backend`,
                `core_seconds`; `reads`).

        Raises:
            StoreError: The store failed.
            ValueError: An entry is larger than the store allows.
        """
        entry_key = store.key_for(ENTRY_KEY, *owner, key)
        item: dict[str, Any] = {"id": task_id}
        for name in (
            "backend",
            "source",
            "copied",
            "source_backend",
            "core_seconds",
        ):
            if name in ctx.state:
                item[name] = ctx.state[name]
        reads = ctx.state.get("reads", [])
        for number, read in enumerate(reads):
            store.set(
                store.key_for(READ_KEY, *owner, task_id, str(number)),
                read,
                ttl=self.settings.cache_ttl,
            )
        if reads:
            item["reads"] = len(reads)
        items = [item] + [
            other for other in _items(store.get(entry_key)) if other["id"] != task_id
        ]
        self._store_entry(store, entry_key, items[: self.settings.entry_tasks])

    def _announce_writes(self, store: Store, ctx: Context) -> None:
        """Note what a task may write, before it is sent to a backend.

        - The lineage records that its file outputs already have become
          contested, until `_record_writes()` replaces them. If no backend
          accepts the task, or the gateway doesn't learn that one did, they
          stay so: whether the files changed is unknown.
        - Directory and wildcard outputs mark their URLs as written (for all
          owners): files at or below them have no lineage.
        - Tasks with more than `max_outputs` outputs mark the directories
          that hold them instead (cf. `_mark_parents()`).
        - While `lineage` is off, the generation is deleted: lineage
          recorded before can't hold once it is on again.

        Never raises; errors are recorded (`store_error`) and revoke all
        lineage.

        Args:
            store: Plugin store.
            ctx: Context of the call (state, set here: `announced`, per key
                of a record what it was before, and the contested one).
        """
        ttl = self.settings.cache_ttl
        outputs = _outputs(ctx)
        if not outputs:
            return
        try:
            if not self.lineage:
                store.delete(store.key_for(GENERATION_KEY))
                return
            if len(outputs) > self.settings.max_outputs:
                self._mark_parents(store, outputs, ctx)
                return
            announced = ctx.state.setdefault("announced", {})
            for output in outputs:
                if output["prefix"]:
                    marker = store.key_for(PREFIX_KEY, output["url"])
                    store.set(marker, 1, ttl=ttl)
                    continue
                key = store.key_for(LINEAGE_KEY, output["url"])
                value = store.get(key)
                if _decode(value) is None or value == announced.get(key, [None])[-1]:
                    # no earlier writer, or an earlier attempt of this task
                    continue
                # unique, so that other tasks' announcements are noticed
                contested = f"{value[:224]}{uuid.uuid4().hex:<64}{value[288:304]}1"
                store.set(key, contested, ttl=ttl)
                announced[key] = [value, contested]
        except Exception as exc:
            self._unrecorded(store, exc, ctx)

    def _unrecorded(self, store: Store, exc: Exception, ctx: Context) -> None:
        """Revoke all lineage, as a task may write unnoticed.

        Args:
            store: Plugin store.
            exc: Why its writes couldn't be recorded (only the type is
                logged: messages may hold URLs).
            ctx: Context of the call.
        """
        ctx.log.warning("Writes not recorded, lineage revoked: %s", type(exc).__name__)
        ctx.record("store_error", True)
        if self.lineage:
            self._revoke(store, ctx)

    def _record_writes(
        self,
        store: Store,
        owner: tuple[str, ...] | None,
        key: str | None,
        task_id: Any,
        outputs: list[dict[str, Any]],
        ctx: Context,
    ) -> None:
        """Record an accepted task as the last writer of its output URLs.

        - Each file output gets a record of the writer (of any owner): the
          lineage generation, the owner's hash, the key (if any), the
          output's path (hashed) and the task identifier; and whether it
          is contested, i.e., whether the URL's earlier writer may still
          write after it: it is another owner's or an unidentified task, it
          was not finished (cf. `max_lineage_checks`), or its record was
          contested itself, or it isn't the writer that this task read the
          URL from by lineage (a task that rewrites its own input, e.g., a
          copy onto the same URL). Records are of one size, and those of URLs
          with an earlier record are written first, so these replacements
          never grow the store.
        - Directory and wildcard outputs, and tasks with more than
          `max_outputs` outputs, get no records (cf. `_announce_writes()`).
        - If any write fails (e.g., the store is full), the generation is
          reset as well (a replacement of the same size).

        Never raises; errors are recorded (`store_error`).

        Args:
            store: Plugin store.
            owner: Owner of the task; `None` for callers without identity.
            key: Cache key of the task; `None` if it has none.
            task_id: Identifier of the task at the gateway, if any.
            outputs: What the task's outputs write (cf. `_written()`).
            ctx: Context of the call.
        """
        ttl = self.settings.cache_ttl
        if not outputs or len(outputs) > self.settings.max_outputs:
            return
        announced = ctx.state.get("announced", {})
        try:
            generation = self._generation(store, ctx)
            own = self._owner_hash(store, owner)
            task = (
                task_id
                if isinstance(task_id, str) and TASK_ID.fullmatch(task_id)
                else ""
            )
            read_from = {
                read["keys"][0]: read["writer"] for read in ctx.state.get("reads", [])
            }
            files = []
            for output in outputs:
                if output["prefix"]:
                    continue
                normal = output["url"]
                record_key = store.key_for(LINEAGE_KEY, normal)
                value = store.get(record_key)
                before, contested_value = announced.get(record_key, (None, None))
                previous = _decode(before if value == contested_value else value)
                below = self._marked(store, normal)
                if record_key in read_from and (
                    previous is None or previous.task != read_from[record_key]
                ):
                    # rewritten since this task's lookup, maybe before it read
                    below = True
                files.append((normal, output["path"], previous, below))
            # replacements first: they never grow the store
            files.sort(key=lambda file: file[2] is None)
            forwarded = ctx.state.get("forwarded")
            now = _now()
            for normal, path, previous, below in files:
                contested = below or self._contested(
                    previous, owner, own, task, forwarded, ctx
                )
                record = _encode(
                    generation,
                    own,
                    key or NO_HASH,
                    NO_HASH if path is None else _sha(path),
                    task,
                    now,
                    contested,
                )
                store.set(store.key_for(LINEAGE_KEY, normal), record, ttl=ttl)
        except Exception as exc:
            self._unrecorded(store, exc, ctx)

    def _mark_parents(
        self, store: Store, outputs: list[dict[str, Any]], ctx: Context
    ) -> None:
        """Mark the directories of a writer with too many outputs.

        At most `max_outputs` directories (or, if its outputs lie in more
        top-level locations, `MAX_MARKERS`), so that files that later
        writers write below them are contested (cf. `_marked()`).

        Args:
            store: Plugin store.
            outputs: What the writer's outputs write (cf. `_written()`).
            ctx: Context of the call.

        Raises:
            StoreError: The store failed.
        """
        urls = [output["url"] for output in outputs]
        directories = _parents(urls, self.settings.max_outputs) or _parents(
            urls, MAX_MARKERS
        )
        if directories is None:
            ctx.record("lineage_unmarked", True)
            self._reset(store, ctx)
            return
        for directory in directories:
            store.set(
                store.key_for(PREFIX_KEY, directory), 1, ttl=self.settings.cache_ttl
            )

    def _marked(self, store: Store, normal: str) -> bool:
        """Tell whether a directory output may have written a file URL.

        Args:
            store: Plugin store.
            normal: Normalized URL (cf. `_location()`).

        Returns:
            Whether the URL or one of its prefixes is marked, or it is too
            deep to check.

        Raises:
            StoreError: The store failed.
        """
        prefixes = _prefixes(normal)
        if prefixes is None:
            return True
        return any(
            store.get(store.key_for(PREFIX_KEY, prefix)) is not None
            for prefix in prefixes
        )

    def _revoke(self, store: Store, ctx: Context) -> None:
        """Revoke all lineage after a failed write, failing closed.

        Starts a new generation (a replacement of the same size); if the
        store refuses that, deletes the generation (a new one is made when
        it is next read); if that fails as well, suspends lineage in this
        process until a reset succeeds (cf. `_generation()`).

        Never raises.

        Args:
            store: Plugin store.
            ctx: Context of the call.
        """
        try:
            self._reset(store, ctx)
            return
        except StoreError:
            pass
        ctx.state.pop("generation", None)
        try:
            if store.delete(store.key_for(GENERATION_KEY)):
                ctx.record("lineage_reset", True)
        except StoreError:
            self.suspended = True
            ctx.record("lineage_suspended", True)

    def _contested(
        self,
        previous: "Lineage | None",
        owner: tuple[str, ...] | None,
        own: str,
        task: str,
        forwarded: Any,
        ctx: Context,
    ) -> bool:
        """Tell whether a URL's earlier writer may still write after a task.

        Contested if the earlier writer is another owner's or unknown, its
        record is contested, it may still write (cf. `_task_state()`), or
        its record was written after the new writer was forwarded (a
        delayed `response` step of an older writer, whose data a newer
        writer may have replaced).

        Args:
            previous: Record of the URL's earlier writer, if any.
            owner: Owner of the new writer; `None` if unidentified.
            own: Hash of that owner.
            task: Identifier of the new writer (empty if unknown).
            forwarded: Time at which the new writer was forwarded, in
                microseconds (cf. `on_forward()`); `None` if unknown.
            ctx: Context of the call.

        Returns:
            Whether the new writer's record is contested.
        """
        if previous is None:
            return False
        if task and previous.task == task:
            return previous.contested
        if (
            previous.contested
            or owner is None
            or previous.owner != own
            or not previous.task
            or not isinstance(forwarded, int)
            or previous.written > forwarded
        ):
            return True
        return self._task_state(previous.task, ctx) not in ("complete", "ended")


def _owner(principal: Principal) -> tuple[str, ...] | None:
    """Get the owner of a request, as parts of store keys.

    Args:
        principal: Caller.

    Returns:
        Issuer, subject type, subject and the user acted for (empty strings
        for none), or `None` for unidentified callers.
    """
    if not principal.subject or principal.subject_type is None:
        return None
    return (
        principal.issuer or "",
        principal.subject_type,
        principal.subject,
        principal.acting_for or "",
    )


def _outputs(ctx: Context) -> list[dict[str, Any]]:
    """Get what the outputs of the task of a request write.

    Args:
        ctx: Context of the call (state: `outputs`, unless the `request`
            step failed).

    Returns:
        Outputs (cf. `_written()`), if need be those of the original request.
    """
    outputs: list[dict[str, Any]] | None = ctx.state.get("outputs")
    if outputs is None:
        original = ctx.original
        outputs = _written(original) if isinstance(original, Mapping) else []
    return outputs


def _strip_tags(task: dict[str, Any], prefix: str) -> None:
    """Remove the caller's tags under the plugin's prefix from a task.

    Args:
        task: TES task, changed in place.
        prefix: Prefix of the plugin's tags; empty: nothing is removed.
    """
    tags = task.get("tags")
    if prefix and isinstance(tags, Mapping):
        task["tags"] = {
            name: value
            for name, value in tags.items()
            if not str(name).startswith(prefix)
        }


def _written(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Get what a task's outputs write.

    Args:
        task: TES task.

    Returns:
        For each output with a URL: `url` (normalized), `path` and
        `prefix`: whether it may write anything below that URL, as
        directory and wildcard outputs do (cf. `Output.writes_prefix`), and
        outputs whose URL is no plain one (cf. `_location()`, `_mark()`).
    """
    written = []
    outputs = parse_outputs(task.get("outputs")) or []
    for output, url in [(o, o.url) for o in outputs if o.url is not None]:
        location = None if output.writes_prefix else _location(url)
        written.append(
            {
                "url": _mark(url) if location is None else location,
                "path": output.path,
                "prefix": location is None,
            }
        )
    return written


@dataclass(frozen=True)
class Lineage:
    """Record of the last writer of a URL.

    Attributes:
        generation: Lineage generation when it was written.
        owner: Hash of the writer's owner (`NO_HASH`: unidentified).
        key: Cache key of the writer (`NO_HASH`: none).
        path: Hash of the output's path (`NO_HASH`: none).
        task: Identifier of the writer at the gateway (empty: unknown).
        written: Time at which it was written, in microseconds.
        contested: Whether an earlier writer may have written after it.
    """

    generation: str
    owner: str
    key: str
    path: str
    task: str
    written: int
    contested: bool


def _encode(
    generation: str,
    owner: str,
    key: str,
    path: str,
    task: str,
    written: int,
    contested: bool,
) -> str:
    """Encode a lineage record, always `RECORD_LENGTH` characters long.

    Args:
        generation: Lineage generation (32 characters).
        owner: Hash of the owner (64).
        key: Cache key (64).
        path: Hash of the path (64).
        task: Task identifier (up to 64, cf. `TASK_ID`).
        written: Time of writing, in microseconds (16 digits).
        contested: Whether the record is contested.

    Returns:
        Record.
    """
    return (
        generation
        + owner
        + key
        + path
        + task.ljust(64)
        + f"{written:016d}"
        + ("1" if contested else "0")
    )


def _decode(value: Any) -> Lineage | None:
    """Decode a lineage record.

    Args:
        value: Stored value, or `None`.

    Returns:
        Record; `None` if the value is none.
    """
    if (
        not isinstance(value, str)
        or len(value) != RECORD_LENGTH
        or not value[288:304].isdigit()
    ):
        return None
    return Lineage(
        generation=value[:32],
        owner=value[32:96],
        key=value[96:160],
        path=value[160:224],
        task=value[224:288].rstrip(" "),
        written=int(value[288:304]),
        contested=value[304] == "1",
    )


def _now() -> int:
    """Get the time, for ordering writers.

    Returns:
        Microseconds since the epoch.
    """
    return time.time_ns() // 1000


def _sha(text: str) -> str:
    """Hash a text.

    Args:
        text: Text.

    Returns:
        Hexadecimal SHA-256 of the text (UTF-8; lone surrogates, which
        JSON allows, are kept).
    """
    return hashlib.sha256(text.encode(errors="surrogatepass")).hexdigest()


PORTS = {"ftp": "21", "http": "80", "https": "443"}
"""Default ports of URL schemes."""


SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://([^/?#\\]*)(.*)", re.DOTALL)
"""URL with a scheme: scheme, authority, and the rest."""


SLASHES = re.compile(r"(?!file:)([A-Za-z][A-Za-z0-9+.-]*):(?:/|///+)(?=[^/])", re.I)
"""Start of a URL with a wrong number of slashes, which some clients mend."""


HOST = re.compile(r"([A-Za-z0-9._-]*[A-Za-z0-9_-]|\[[0-9A-Fa-f:.]+\])\.?(?::([0-9]*))?")
"""Authority without user information: host and port."""


MAX_DECODINGS = 8
"""Most times that a path is decoded to see what it may name."""


UNPLAIN = re.compile(r"[^!-~]|[?#%;\\]")
"""Characters of URLs that may have other spellings, or end their path."""


NUMERIC = re.compile(r"(?:^|\.)(?:[0-9]+|0x[0-9a-f]*)$")
"""End of hosts (in lowercase) that clients read as an IPv4 address."""


def _root(scheme: str, authority: str) -> str | None:
    """Normalize scheme and host of a URL.

    Args:
        scheme: Scheme.
        authority: Authority of the URL, without user information.

    Returns:
        URL without path: scheme and host in lowercase, with the port unless
        it is the scheme's default, or `file://` for that scheme, whose host
        clients ignore; `None` if the host isn't one that all clients read
        alike (e.g., with characters that some map to others, or an IPv4
        address in an unusual form).
    """
    scheme = scheme.lower()
    if scheme == "file":
        return "file://"
    match = HOST.fullmatch(authority)
    if match is None:
        return None
    host, port = match[1].lower(), (match[2] or "").lstrip("0")
    if host.startswith("[") or (scheme in PORTS and NUMERIC.search(host)):
        try:
            address = ip_address(host.strip("[]"))
        except ValueError:
            return None
        address = getattr(address, "ipv4_mapped", None) or address
        host = f"[{address}]" if address.version == 6 else str(address)
    suffix = "" if port in ("", PORTS.get(scheme)) else f":{port}"
    return f"{scheme}://{host}{suffix}"


def _location(url: str) -> str | None:
    """Get the location that a URL names, if it is a plain URL.

    A plain URL has one spelling but for the case of scheme and host and
    the default port, so that it can be compared with others by its path
    segments.

    Args:
        url: URL.

    Returns:
        The URL with scheme and host normalized (cf. `_root()`); `None` if
        it has no scheme, an unusual host, an IPv4 address written as an
        IPv6 one, or port 0 (the default port to some clients), or has user
        information, a
        query, a fragment, percent-encoded characters, path parameters,
        backslashes, characters other than printable ASCII, or empty or dot
        segments in its path (which a trailing slash makes, too).
    """
    match = None if UNPLAIN.search(url) else SCHEME.fullmatch(url)
    if match is None:
        return None
    scheme, authority, path = match.groups()
    root = _root(scheme, authority)
    if root is None or (root == "file://" and authority):
        return None
    if re.search(r":0+$", authority) or ("[" in authority and "[" not in root):
        return None
    if any(segment in ("", ".", "..") for segment in path.split("/")[1:]):
        return None
    return root + path


def _mark(url: str) -> str:
    """Get the directory below which a write of a URL may change files.

    For directory and wildcard outputs, and for URLs that may be other
    spellings of plain ones (cf. `_location()`).

    Args:
        url: URL.

    Returns:
        The location it names, as lenient clients read it: without
        surrounding whitespace, line breaks, query, fragment, path
        parameters and empty segments, and decoded; only the host if its
        path may lead elsewhere on it (dot segments, backslashes, control
        characters), or the URL has too few or many slashes before the host;
        the empty string if it may name any file, as its
        scheme or host are unusual. Paths without scheme are files.
    """
    url = re.sub(r"[\t\r\n]", "", url).strip()
    if SLASHES.match(url):
        mended = _mark(SLASHES.sub(r"\1://", url, count=1))
        return "/".join(mended.split("/")[:3])
    match = SCHEME.fullmatch(url)
    root: str | None
    if match is not None:
        scheme, authority, path = match.groups()
        root = _root(scheme, unquote(authority.rpartition("@")[2]))
        if path.startswith("\\") or (path[:1] in ("?", "#") and "@" in path):
            # clients disagree on where the host ends
            root = None
    else:
        path = re.sub(r"^file:", "", url, flags=re.IGNORECASE)
        local = not path.startswith(("//", "\\"))
        root = "file://" if local and ":" not in path.split("/")[0] else None
        if root is not None and not path.startswith("/"):
            # relative to an unknown directory
            return root
    if root is None:
        return ""
    # clients may decode more than once
    for _ in range(MAX_DECODINGS):
        path = re.split(r"[?#]", path, maxsplit=1)[0]
        segments = [part.partition(";")[0] for part in path.split("/")]
        if re.search(r"[\\\x00-\x1f\x7f]", path) or {".", ".."} & set(segments):
            return root
        decoded = unquote(path)
        if decoded == path:
            return "/".join([root, *(segment for segment in segments if segment)])
        path = decoded
    return root


AMBIGUOUS = re.compile(r"%2e|%2f|%3b|%5c|%25|\\|[\x00-\x20\x7f]", re.IGNORECASE)
"""Parts of URLs that clients may resolve to other paths than they read."""


def _ambiguous(url: str) -> bool:
    """Tell whether a URL may name another location than it reads as.

    Args:
        url: URL.

    Returns:
        Whether it has user information (also with a percent-encoded `@`), a
        wrong number of slashes before the host, or dot segments (also with
        path parameters) in its path, or, anywhere (also in its query),
        backslashes, control characters, whitespace, or percent-encoded
        dots, slashes, semicolons, backslashes or percent signs (double
        encoding).
    """
    if AMBIGUOUS.search(url) or SLASHES.match(url):
        return True
    # `//host/path` (without scheme) has an authority, too
    scheme, separator, rest = url.partition("//")
    has_authority = separator and (not scheme or scheme.endswith(":"))
    path = re.split(r"[?#]", rest if has_authority else url, maxsplit=1)[0]
    if has_authority:
        authority, _, path = path.partition("/")
        if "@" in unquote(authority):
            return True
    # `..;x` is `..` to some servers (path parameters)
    return any(segment.partition(";")[0] in (".", "..") for segment in path.split("/"))


def _parents(urls: list[str], limit: int) -> list[str] | None:
    """Get at most `limit` directories that hold all of some URLs.

    The URLs' parent directories, shortened while there are more than
    `limit` of them. Directories with more than `MAX_URL_DEPTH` parts are
    cut to that many first: it bounds the work, and files with more parts
    have no lineage anyway.

    Args:
        urls: URLs (normalized, cf. `_written()`).
        limit: Most directories.

    Returns:
        Directories, sorted; `None` if the URLs lie in more than `limit`
        top-level locations.
    """
    paths = set()
    for url in urls:
        scheme, separator, rest = url.partition("://")
        if not separator:
            scheme, rest = "", url
        parts = tuple(rest.split("/"))
        directory = parts[:-1] or parts
        paths.add((f"{scheme}{separator}", directory[:MAX_URL_DEPTH]))
    while len(paths) > limit:
        shorter = {(head, parts[:-1] or parts) for head, parts in paths}
        if shorter == paths:
            return None
        paths = shorter
    return sorted(f"{head}{'/'.join(parts)}" for head, parts in paths)


def _prefixes(url: str) -> list[str] | None:
    """Get a URL and its prefixes, as directory outputs may have written.

    E.g., `s3://bucket/run/b` has `s3://bucket/run/b`, `s3://bucket/run`
    and `s3://bucket`. Trailing slashes are ignored.

    Args:
        url: URL.

    Returns:
        The URL and its prefixes, longest first, and the empty string (for
        writes that may go anywhere, cf. `_mark()`); `None` if it has more
        than `MAX_URL_DEPTH` parts.
    """
    scheme, separator, rest = url.partition("://")
    if not separator:
        scheme, rest = "", url
    parts = rest.rstrip("/").split("/")
    if len(parts) > MAX_URL_DEPTH:
        return None
    return [
        *(
            f"{scheme}{separator}{'/'.join(parts[:end])}"
            for end in range(len(parts), 0, -1)
        ),
        "",
    ]


def _url_keys(store: Store, url: str) -> list[str] | None:
    """Get the store keys that tell the lineage of a file URL.

    Args:
        store: Plugin store.
        url: URL of a file.

    Returns:
        Key of the URL's lineage record, and those of the marks of the URL
        and its prefixes (hashes, so that they can be stored: URLs may hold
        credentials); `None` if the URL has no lineage: it is no plain one
        (cf. `_location()`), or has too many parts.
    """
    normal = _location(url)
    prefixes = None if normal is None else _prefixes(normal)
    if normal is None or prefixes is None:
        return None
    return [
        store.key_for(LINEAGE_KEY, normal),
        *(store.key_for(PREFIX_KEY, prefix) for prefix in prefixes),
    ]


def _read(keys: list[str] | None, writer: str) -> dict[str, Any]:
    """Describe a URL that a task read by lineage.

    Args:
        keys: Store keys of the URL, which has lineage (cf. `_url_keys()`).
        writer: Identifier of the task that wrote it last.

    Returns:
        JSON object for the store.
    """
    return {"keys": keys, "writer": writer}


def _items(value: Any) -> list[dict[str, Any]]:
    """Get the valid tasks of a stored entry.

    Args:
        value: Stored entry, or `None`.

    Returns:
        Items with a string `id`, newest first.
    """
    tasks = value.get("tasks") if isinstance(value, dict) else None
    return [
        item
        for item in (tasks if isinstance(tasks, list) else [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]


def _etag(url: str, ctx: Context) -> str | None:
    """Get the strong `ETag` of a URL.

    Args:
        url: `https` URL of an input.
        ctx: Context of the call, with `ctx.http`.

    Returns:
        The `ETag`, or `None` if there is none, it is weak, or the request
        failed.
    """
    if ctx.http is None:
        return None
    try:
        answer = ctx.http.request("HEAD", url)
    except HttpError:
        return None
    etag = answer.headers.get("etag")
    if answer.status != 200 or not etag or etag.startswith("W/"):
        return None
    return etag


def _params(ctx: Context) -> TasksParams:
    """Get the parameters of the call, with their type.

    Args:
        ctx: Context of the call; the engine has validated its parameters
            with `TasksParams`.

    Returns:
        Parameters.

    Raises:
        TypeError: The parameters are of another model.
    """
    if not isinstance(ctx.params, TasksParams):
        raise TypeError(f"Unexpected parameters: {type(ctx.params).__name__}")
    return ctx.params
