#!/usr/bin/env python3
"""Hash step of `tes.cache.tasks`: hash the inputs of a TES task.

Runs in the hash step image (`image/Dockerfile`), as the first executor of
a task, after the TES service downloaded the task's inputs and before the
user's command runs; never in the gateway. The image copies this file
alone, so it uses the standard library only. Gateway-neutral: it gets a
request file and prints one line.

Usage::

    tes-cache-hash [REQUEST]

`REQUEST` (default `/.tes-cache/request.json`, an inline input that the
gateway adds) is a JSON object::

    {"version": 1, "nonce": "<1 to 64 of A-Z a-z 0-9 _ ->",
     "max_bytes": <total size limit>,
     "max_entries": <limit of files and directories; default 100000>,
     "inputs": [{"path": "<absolute container path>",
                 "type": "FILE" | "DIRECTORY"}, ...]}

The script hashes every listed input as the user's command would see it:
a file by its content (symbolic links followed), a directory by every
file and directory below it, by path. Inside a directory, a symbolic link
to a file in the same directory is hashed as that file; a link to a
directory, or to anything outside the directory, is refused, as is
anything that is neither a file nor a directory (e.g., a named pipe,
which reading could block). Sizes and entries are counted before
anything is read; each file is opened without following a link at its
path and without blocking, checked to be a regular file, and read up to
the size seen when it was listed, so that a file that changes meanwhile
is refused rather than read without limit.

It prints exactly one line, of fewer than 300 bytes, to standard output:

- `TESCACHE1 <nonce> in=<hash> stop=0`: the combined hash of all inputs
  (`combine()`), 64 lowercase hexadecimal digits;
- `TESCACHE1 <nonce> skip=<reason>`: the inputs can't be hashed safely,
  with a reason of `REASONS` (the nonce is `-` if the request has no valid
  one).

The exit status is always 0, also on errors, so that the step never fails
the task: the user's command runs as usual. The step never stops a task
(`stop=0`); the field is there so that the line keeps its form if a later
version may.

Run it in isolated mode (`python3 -I -S`), as the plugin does, so that no
environment variable or file outside the interpreter changes its imports.
"""

from collections.abc import Iterable, Sequence
import contextlib
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import stat
import sys
from typing import Any, TextIO, TypeGuard

DEFAULT_REQUEST = "/.tes-cache/request.json"
"""Path of the request file in the task's containers."""

PREFIX = "TESCACHE1"
"""First field of the line, with the version of its form and of the hash."""

VERSION = 1
"""Version of the request that the script understands."""

NONCE = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""Form of the gateway's nonce."""

MAX_REQUEST_BYTES = 16 * 1024 * 1024
"""Largest request file that the script reads."""

DEFAULT_MAX_ENTRIES = 100_000
"""Most files and directories hashed, unless the request sets another limit
(each takes some memory while the inputs are listed)."""

CHUNK = 1024 * 1024
"""Bytes read at a time."""

REASONS = {
    "request": "the request file is missing, too large or invalid",
    "missing": "an input doesn't exist",
    "type": "an input is not of its declared type, or holds something that "
    "is neither a file nor a directory",
    "link": "an input directory holds a link to a directory or out of it",
    "size": "the inputs together are larger than `max_bytes`",
    "count": "the inputs hold more than `max_entries` files and directories",
    "changed": "a file changed between listing and reading",
    "unreadable": "an input can't be read",
    "error": "an unexpected error",
}
"""Reasons of a `skip` line, with their meaning."""

FILE = b"F"
DIRECTORY = b"D"


class Skip(Exception):
    """The inputs can't be hashed safely."""

    def __init__(self, reason: str) -> None:
        """Create the error.

        Args:
            reason: Reason, a key of `REASONS`.
        """
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Request:
    """What the gateway asks the step to hash.

    Attributes:
        nonce: Value that the line repeats, so that the gateway knows the
            line is of this task.
        max_bytes: Largest total size of the inputs.
        max_entries: Most files and directories to hash.
        inputs: Container paths and types (`FILE` or `DIRECTORY`).
    """

    nonce: str
    max_bytes: int
    max_entries: int
    inputs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Entry:
    """A file or directory that the combined hash covers.

    Attributes:
        path: Container path.
        kind: `FILE` or `DIRECTORY`.
        source: Path to read a file's content from (the resolved target if
            `path` is a link, else `path`); `None` for directories.
        size: Size of a file in bytes; 0 for directories.
    """

    path: str
    kind: bytes
    source: str | None = None
    size: int = 0


def read_request(path: str) -> Any:
    """Read and decode the request file.

    Args:
        path: Path of the request file.

    Returns:
        The decoded JSON, not checked yet (cf. `parse_request()`).

    Raises:
        Skip: The file is missing, too large or no JSON (`request`), also
            for errors other than `OSError` and `ValueError` (e.g.,
            `RecursionError` of deeply nested JSON).
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise Skip("request")
        return json.loads(raw)
    except Skip:
        raise
    except Exception as error:
        raise Skip("request") from error


def parse_request(data: Any) -> Request:
    """Check a decoded request.

    Args:
        data: Decoded JSON of the request file.

    Returns:
        The request.

    Raises:
        Skip: The request is invalid (`request`).
    """
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise Skip("request")
    nonce = data.get("nonce")
    max_bytes = data.get("max_bytes")
    max_entries = data.get("max_entries", DEFAULT_MAX_ENTRIES)
    inputs = data.get("inputs")
    if (
        not isinstance(nonce, str)
        or not NONCE.fullmatch(nonce)
        or not _count(max_bytes)
        or not _count(max_entries)
        or not isinstance(inputs, list)
    ):
        raise Skip("request")
    checked = []
    for item in inputs:
        if not isinstance(item, dict):
            raise Skip("request")
        path, kind = item.get("path"), item.get("type")
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or "\0" in path
            or kind not in ("FILE", "DIRECTORY")
        ):
            raise Skip("request")
        checked.append((path, kind))
    return Request(
        nonce=nonce,
        max_bytes=max_bytes,
        max_entries=max_entries,
        inputs=tuple(checked),
    )


def _count(value: Any) -> TypeGuard[int]:
    """Check whether a value of a request is a count.

    Args:
        value: Value.

    Returns:
        Whether it is an integer of at least 0 (not a Boolean).
    """
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def nonce_of(data: Any) -> str:
    """Get the nonce of a decoded request, even if the request is invalid.

    Args:
        data: Decoded JSON of the request file.

    Returns:
        The nonce if `data` is an object with a valid one, else `-`.
    """
    nonce = data.get("nonce") if isinstance(data, dict) else None
    return nonce if isinstance(nonce, str) and NONCE.fullmatch(nonce) else "-"


def _normal(path: str) -> str:
    """Get a container path without trailing or repeated slashes.

    Args:
        path: Absolute container path.

    Returns:
        The path, e.g., `/data/in` for `/data//in/`.
    """
    return str(PurePosixPath(path))


def _stat(path: str, *, follow: bool) -> os.stat_result:
    """Get the status of a path.

    Args:
        path: Path.
        follow: Whether to follow a symbolic link at the path.

    Returns:
        The status.

    Raises:
        Skip: The path doesn't exist (`missing`) or can't be read
            (`unreadable`).
    """
    try:
        return os.stat(path, follow_symlinks=follow)
    except FileNotFoundError as error:
        raise Skip("missing") from error
    except OSError as error:
        raise Skip("unreadable") from error


def _inside(root: str, path: str) -> bool:
    """Check whether a resolved path lies in a resolved directory.

    Args:
        root: Resolved directory.
        path: Resolved path.

    Returns:
        Whether `path` is `root` or below it.
    """
    return path == root or path.startswith(root.rstrip("/") + "/")


def _walk(path: str, limit: int) -> list[Entry]:
    """List a directory input and everything below it.

    Args:
        path: Container path of the directory (normalized).
        limit: Most entries to list (what is left of `max_entries`).

    Returns:
        Entries of the directory itself, its directories and files.

    Raises:
        Skip: The directory holds more than `limit` entries (`count`), a
            link to a directory or out of it (`link`), something that is
            neither a file nor a directory (`type`), or can't be read
            (`unreadable`).
    """
    root = os.path.realpath(path)
    entries = [Entry(path=path, kind=DIRECTORY)]
    pending = [path]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as listing:
                names: list[str] = []
                for child in listing:
                    if len(entries) + len(names) >= limit:
                        raise Skip("count")
                    names.append(child.name)
        except OSError as error:
            raise Skip("unreadable") from error
        for name in names:
            child_path = f"{directory}/{name}"
            status = _stat(child_path, follow=False)
            if stat.S_ISLNK(status.st_mode):
                target = os.path.realpath(child_path)
                if not _inside(root, target):
                    raise Skip("link")
                status = _stat(child_path, follow=True)
                if not stat.S_ISREG(status.st_mode):
                    raise Skip("link")
                entries.append(Entry(child_path, FILE, target, status.st_size))
            elif stat.S_ISDIR(status.st_mode):
                entries.append(Entry(path=child_path, kind=DIRECTORY))
                pending.append(child_path)
            elif stat.S_ISREG(status.st_mode):
                entries.append(Entry(child_path, FILE, child_path, status.st_size))
            else:
                raise Skip("type")
    return entries


def collect(
    inputs: Iterable[tuple[str, str]], limit: int = DEFAULT_MAX_ENTRIES
) -> list[Entry]:
    """List what the combined hash covers, without reading any file.

    Args:
        inputs: Container paths and declared types of the inputs.
        limit: Most entries to list.

    Returns:
        The entries, without duplicates (an input inside a directory input,
        or listed twice, counts once).

    Raises:
        Skip: An input doesn't exist (`missing`), isn't of its declared type
            (`type`), the inputs hold more than `limit` entries (`count`),
            or can't be hashed safely (cf. `_walk()`).
    """
    entries: dict[tuple[str, bytes], Entry] = {}
    # everything listed, also what several inputs list again, counts
    listed = 0
    for raw_path, kind in inputs:
        path = _normal(raw_path)
        status = _stat(path, follow=True)
        if kind == "FILE":
            if not stat.S_ISREG(status.st_mode):
                raise Skip("type")
            found = [Entry(path, FILE, os.path.realpath(path), status.st_size)]
        else:
            if not stat.S_ISDIR(status.st_mode):
                raise Skip("type")
            found = _walk(path, limit - listed)
        listed += len(found)
        if listed > limit:
            raise Skip("count")
        for entry in found:
            entries[entry.path, entry.kind] = entry
    return list(entries.values())


def digest(path: str, size: int) -> bytes:
    """Hash the content of a file, as it was listed.

    The file is opened without following a link at its path and without
    blocking (e.g., on a named pipe put there since it was listed), must be
    a regular file, and is read up to its listed size, so that a file that
    changed meanwhile is refused rather than read without limit.

    Args:
        path: Path of the file (resolved, if it was a link).
        size: Size of the file when it was listed, in bytes.

    Returns:
        Its SHA-256 digest (32 bytes).

    Raises:
        Skip: The file is gone (`missing`), changed since it was listed
            (`changed`: another size, no longer a regular file, or a link
            now), or can't be read (`unreadable`).
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as error:
        raise Skip("missing") from error
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise Skip("changed") from error
        raise Skip("unreadable") from error
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_size != size:
            raise Skip("changed")
        content = hashlib.sha256()
        left = size
        while left:
            chunk = os.read(descriptor, min(CHUNK, left))
            if not chunk:
                raise Skip("changed")
            content.update(chunk)
            left -= len(chunk)
        if os.read(descriptor, 1):
            raise Skip("changed")
        return content.digest()
    except OSError as error:
        raise Skip("unreadable") from error
    finally:
        os.close(descriptor)


def combine(items: Iterable[tuple[str, bytes, bytes]]) -> str:
    """Combine the hashes of files and directories into one.

    The SHA-256 of `PREFIX` and a null byte, followed by, for each item
    sorted by the bytes of its path: its kind (`F` or `D`), the length of
    its path in bytes (8 bytes, big-endian), the path (UTF-8, as the file
    system names it), and, for files, the SHA-256 digest of the content
    (32 bytes). Each part has a fixed length or a length before it, so
    different sets of items can't give the same bytes.

    Args:
        items: Container path, kind (`FILE` or `DIRECTORY`) and digest
            (empty for directories) of each item.

    Returns:
        The combined hash, 64 lowercase hexadecimal digits.
    """
    combined = hashlib.sha256(PREFIX.encode() + b"\0")
    encoded = sorted(
        (os.fsencode(path), kind, item_digest) for path, kind, item_digest in items
    )
    for path, kind, item_digest in encoded:
        combined.update(kind + len(path).to_bytes(8, "big") + path + item_digest)
    return combined.hexdigest()


def hash_inputs(request: Request) -> str:
    """Hash the inputs of a request.

    Args:
        request: The request.

    Returns:
        The combined hash of all inputs (cf. `combine()`).

    Raises:
        Skip: The inputs can't be hashed safely (a reason of `REASONS`).
    """
    entries = collect(request.inputs, request.max_entries)
    if sum(entry.size for entry in entries) > request.max_bytes:
        raise Skip("size")
    return combine(
        (
            entry.path,
            entry.kind,
            digest(entry.source, entry.size) if entry.source is not None else b"",
        )
        for entry in entries
    )


def line(nonce: str, *, combined: str | None = None, reason: str | None = None) -> str:
    """Format the line of the step.

    Args:
        nonce: Nonce of the request, or `-`.
        combined: Combined hash, for a hash line.
        reason: Reason, for a skip line.

    Returns:
        The line, without line break.
    """
    if combined is not None:
        return f"{PREFIX} {nonce} in={combined} stop=0"
    return f"{PREFIX} {nonce} skip={reason}"


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    """Run the step.

    Args:
        argv: Arguments (the request path, if any); defaults to those of the
            command line.
        out: Stream of the line; defaults to standard output.

    Returns:
        Exit status: always 0.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    stream = sys.stdout if out is None else out
    path = args[0] if args else DEFAULT_REQUEST
    nonce = "-"
    # The step must never fail the task: every error gives a skip line
    try:
        if len(args) > 1:
            raise Skip("request")
        data = read_request(path)
        nonce = nonce_of(data)
        request = parse_request(data)
        text = line(nonce, combined=hash_inputs(request))
    except Skip as skip:
        text = line(nonce, reason=skip.reason)
    except Exception:
        text = line(nonce, reason="error")
    try:
        print(text, file=stream, flush=True)
    except Exception:
        # e.g., a full device or a closed pipe: nothing else can be done;
        # standard output is replaced, so that the interpreter's flush at
        # exit can't fail again and change the exit status
        if stream is sys.stdout:
            with contextlib.suppress(Exception):
                sys.stdout = open(os.devnull, "w")  # noqa: SIM115
    return 0


if __name__ == "__main__":
    sys.exit(main())
