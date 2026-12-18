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
     "inputs": [{"path": "<absolute container path>",
                 "type": "FILE" | "DIRECTORY"}, ...]}

The script hashes every listed input as the user's command would see it:
a file by its content (symbolic links followed), a directory by every
file and directory below it, by path. Inside a directory, a symbolic link
to a file in the same directory is hashed as that file; a link to a
directory, or to anything outside the directory, is refused, as is
anything that is neither a file nor a directory (e.g., a named pipe,
which reading could block). Sizes are added up before anything is read.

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
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import stat
import sys
from typing import Any, TextIO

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

REASONS = {
    "request": "the request file is missing, too large or invalid",
    "missing": "an input doesn't exist",
    "type": "an input is not of its declared type, or holds something that "
    "is neither a file nor a directory",
    "link": "an input directory holds a link to a directory or out of it",
    "size": "the inputs together are larger than `max_bytes`",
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
        inputs: Container paths and types (`FILE` or `DIRECTORY`).
    """

    nonce: str
    max_bytes: int
    inputs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Entry:
    """A file or directory that the combined hash covers.

    Attributes:
        path: Container path.
        kind: `FILE` or `DIRECTORY`.
        source: Path to read a file's content from (the target of a link
            inside an input directory, else `path`); `None` for directories.
        size: Size of a file in bytes; 0 for directories.
    """

    path: str
    kind: bytes
    source: str | None = None
    size: int = 0


def read_request(path: str) -> Request:
    """Read and check the request file.

    Args:
        path: Path of the request file.

    Returns:
        The request.

    Raises:
        Skip: The file is missing, too large or invalid (`request`).
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise Skip("request")
        data = json.loads(raw)
    except (OSError, ValueError) as error:
        raise Skip("request") from error
    return parse_request(data)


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
    inputs = data.get("inputs")
    if (
        not isinstance(nonce, str)
        or not NONCE.fullmatch(nonce)
        or not isinstance(max_bytes, int)
        or isinstance(max_bytes, bool)
        or max_bytes < 0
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
    return Request(nonce=nonce, max_bytes=max_bytes, inputs=tuple(checked))


def nonce_of(path: str) -> str:
    """Get the nonce of a request file, even if the request is invalid.

    Args:
        path: Path of the request file.

    Returns:
        The nonce if the file is a JSON object with a valid one, else `-`.
    """
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read(MAX_REQUEST_BYTES + 1))
    except (OSError, ValueError):
        return "-"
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


def _walk(path: str) -> list[Entry]:
    """List a directory input and everything below it.

    Args:
        path: Container path of the directory (normalized).

    Returns:
        Entries of the directory itself, its directories and files.

    Raises:
        Skip: The directory holds a link to a directory or out of it
            (`link`), something that is neither a file nor a directory
            (`type`), or can't be read (`unreadable`).
    """
    root = os.path.realpath(path)
    entries = [Entry(path=path, kind=DIRECTORY)]
    pending = [path]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as listing:
                children = list(listing)
        except OSError as error:
            raise Skip("unreadable") from error
        for child in children:
            child_path = f"{directory}/{child.name}"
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


def collect(inputs: Iterable[tuple[str, str]]) -> list[Entry]:
    """List what the combined hash covers, without reading any file.

    Args:
        inputs: Container paths and declared types of the inputs.

    Returns:
        The entries, without duplicates (an input inside a directory input,
        or listed twice, counts once).

    Raises:
        Skip: An input doesn't exist (`missing`), isn't of its declared type
            (`type`), or can't be hashed safely (cf. `_walk()`).
    """
    entries: dict[tuple[str, bytes], Entry] = {}
    for raw_path, kind in inputs:
        path = _normal(raw_path)
        status = _stat(path, follow=True)
        if kind == "FILE":
            if not stat.S_ISREG(status.st_mode):
                raise Skip("type")
            found = [Entry(path, FILE, path, status.st_size)]
        else:
            if not stat.S_ISDIR(status.st_mode):
                raise Skip("type")
            found = _walk(path)
        for entry in found:
            entries[entry.path, entry.kind] = entry
    return list(entries.values())


def digest(path: str) -> bytes:
    """Hash the content of a file.

    Args:
        path: Path of the file.

    Returns:
        Its SHA-256 digest (32 bytes).

    Raises:
        Skip: The file can't be read (`unreadable`), or is gone (`missing`).
    """
    try:
        with open(path, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").digest()
    except FileNotFoundError as error:
        raise Skip("missing") from error
    except OSError as error:
        raise Skip("unreadable") from error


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
    entries = collect(request.inputs)
    if sum(entry.size for entry in entries) > request.max_bytes:
        raise Skip("size")
    return combine(
        (
            entry.path,
            entry.kind,
            digest(entry.source) if entry.source is not None else b"",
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
    try:
        if len(args) > 1:
            raise Skip("request")
        request = read_request(path)
        nonce = request.nonce
        text = line(nonce, combined=hash_inputs(request))
    except Skip as skip:
        if nonce == "-" and len(args) <= 1:
            nonce = nonce_of(path)
        text = line(nonce, reason=skip.reason)
    # The step must never fail the task
    except Exception:
        text = line(nonce, reason="error")
    print(text, file=stream, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
