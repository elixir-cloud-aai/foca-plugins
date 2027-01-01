"""Pre-keys of TES tasks, and which tasks can be cached.

The pre-key is the part of a task's cache key that the gateway computes
from the request alone: what runs (each executor's image, command,
environment, working directory, standard streams and `ignore_error`),
where it reads and writes (paths and types of inputs and outputs, path
prefixes, volumes), the content of inline inputs, the backend and the
version of the hash step; not addresses, names, tags, CPU or memory (cf.
`DESIGN.md`). The owner is part of the store key of each entry, the hash
of the input bytes (from the hash step) of its items. Which tasks get no
hash step at all is decided here too (`task_parts()`, `NotCacheable`).
"""

from collections.abc import Mapping, Sequence
import hashlib
import json
import posixpath
import re
from typing import Any

KEY_VERSION = 2
"""Version of the pre-key: part of each pre-key, raised when its parts
change."""

DIGEST = re.compile(r"sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128}")
"""Digests of images that identify their content (OCI's registered ones)."""

WILDCARDS = re.compile(r"[*?\[]")
"""Characters of wildcard paths (TES 1.1 outputs)."""

EXECUTOR_FIELDS = (
    "image",
    "command",
    "workdir",
    "env",
    "stdin",
    "stdout",
    "stderr",
    "ignore_error",
)
"""Fields of executors that are part of the pre-key."""

RESERVED_PATHS = ("/.tes-cache", "/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc")
"""Container paths of the hash step: its request file, program, interpreter
and libraries. TES mounts a task's inputs, outputs and volumes into every
executor, the hash step's too: a path at or below one of these (or above,
as `/`) could change what the step prints (security decision of 18 Dec
2026, `eoc-hashstep-python`)."""


class NotCacheable(Exception):
    """The task gets no hash step.

    Attributes:
        reason: Reason code, e.g., `no_input_address` (for annotations).
    """

    def __init__(self, reason: str) -> None:
        """Create the exception.

        Args:
            reason: Reason code.
        """
        super().__init__(reason)
        self.reason = reason


def canonical_hash(value: Any) -> str:
    """Hash JSON data in canonical form (sorted keys, compact).

    Args:
        value: JSON data.

    Returns:
        Hexadecimal SHA-256 of the canonical JSON.
    """
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode(errors="surrogatepass")).hexdigest()


def content_identity(content: str) -> str:
    """Get the identity of inline content.

    Args:
        content: Inline content of an input.

    Returns:
        `sha256:` and the hexadecimal SHA-256 of the content (UTF-8).
    """
    data = content.encode(errors="surrogatepass")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def check_image(image: Any, mutable_tags: Sequence[str], require_digest: bool) -> None:
    """Check that an executor image names immutable content.

    Args:
        image: Image reference, e.g., `quay.io/org/tool:1.2`.
        mutable_tags: Tags that move (e.g., `latest`); images without tag
            or digest have the tag `latest`.
        require_digest: Whether images must be pinned by digest.

    Raises:
        NotCacheable: The image is missing, has a malformed digest, has a
            mutable tag, or has no digest although one is required.
    """
    if not isinstance(image, str) or not image:
        raise NotCacheable("invalid_task")
    if "@" in image:
        name, _, digest = image.rpartition("@")
        if not name or not DIGEST.fullmatch(digest):
            raise NotCacheable("invalid_image_digest")
        return
    if require_digest:
        raise NotCacheable("image_without_digest")
    name = image.rsplit("/", 1)[-1]
    tag = name.partition(":")[2] or "latest"
    if tag in mutable_tags:
        raise NotCacheable("mutable_image_tag")


def reserved(path: str) -> bool:
    """Tell whether a container path may change what the hash step prints.

    Args:
        path: Container path, e.g., of an input.

    Returns:
        Whether, after normalization (dot segments, repeated and trailing
        slashes), it is one of `RESERVED_PATHS`, lies below one, or above
        one (`/`); also for paths that aren't absolute or hold a null
        character, as where they end up isn't known.
    """
    if not path.startswith("/") or "\0" in path:
        return True
    # `normpath` keeps two leading slashes (POSIX leaves their meaning open)
    normal = "/" + posixpath.normpath(path).lstrip("/")
    for root in RESERVED_PATHS:
        if normal == root or normal.startswith(root + "/"):
            return True
        if root.startswith(normal.rstrip("/") + "/"):
            return True
    return False


def _reserved_output(path: str) -> bool:
    """Tell whether an output path may change what the hash step prints.

    Args:
        path: Container path of an output, possibly with wildcards.

    Returns:
        Whether it is reserved (cf. `reserved()`); for a wildcard path, the
        directory before its first wildcard, which it may write anything
        below. The path is normalized first, as TES services resolve dot
        segments after a wildcard too (`/a/x*/../../usr/f` is `/usr/f`).
    """
    if not path.startswith("/") or "\0" in path:
        return True
    path = "/" + posixpath.normpath(path).lstrip("/")
    match = WILDCARDS.search(path)
    if match is None:
        return reserved(path)
    return reserved(path[: match.start()].rpartition("/")[0] or "/")


def _executor(
    executor: Any, mutable_tags: Sequence[str], require_digest: bool
) -> dict[str, Any]:
    """Get the part of an executor that is part of the pre-key.

    Args:
        executor: Executor of the task.
        mutable_tags: Cf. `check_image()`.
        require_digest: Cf. `check_image()`.

    Returns:
        The executor's fields of the pre-key that are set.

    Raises:
        NotCacheable: The executor is no mapping, or its image can't be
            cached.
    """
    if not isinstance(executor, Mapping):
        raise NotCacheable("invalid_task")
    check_image(executor.get("image"), mutable_tags, require_digest)
    return {
        name: executor[name]
        for name in EXECUTOR_FIELDS
        if executor.get(name) is not None
    }


def _list(task: Mapping[str, Any], field: str) -> list[Any]:
    """Get a list field of a task.

    Args:
        task: TES task.
        field: Name of the field.

    Returns:
        Its items; none if it is missing or `null`.

    Raises:
        NotCacheable: It is no list (`invalid_task`).
    """
    value = task.get(field)
    if value is None:
        return []
    if not isinstance(value, list):
        raise NotCacheable("invalid_task")
    return value


def _inputs(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Get the inputs of a task that are part of the pre-key.

    Args:
        task: TES task.

    Returns:
        Path, type and, for inline inputs, the content identity of each
        input, sorted.

    Raises:
        NotCacheable: An input is invalid (`invalid_task`), streamed
            (`streamed_input`) or at a reserved path (`reserved_path`), or
            no input has an address (`no_input_address`).
    """
    parts = []
    addressed = False
    for item in _list(task, "inputs"):
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise NotCacheable("invalid_task")
        content = item.get("content")
        url = item.get("url")
        inline = isinstance(content, str)
        if not inline and (not isinstance(url, str) or not url):
            raise NotCacheable("invalid_task")
        if item.get("streamable") is True:
            # reading a streamed input may use it up
            raise NotCacheable("streamed_input")
        if reserved(item["path"]):
            raise NotCacheable("reserved_path")
        addressed = addressed or not inline
        parts.append(
            {
                "path": item["path"],
                "type": item.get("type") or "FILE",
                "content": content_identity(content)
                if isinstance(content, str)
                else None,
            }
        )
    if not addressed:
        # e.g., a download task whose command holds the URL: what is behind
        # it may change
        raise NotCacheable("no_input_address")
    return sorted(parts, key=lambda part: (part["path"], part["type"]))


def _outputs(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Get the outputs of a task that are part of the pre-key.

    Args:
        task: TES task.

    Returns:
        Path, type and path prefix of each output, sorted by path.

    Raises:
        NotCacheable: An output is invalid (`invalid_task`) or at a
            reserved path (`reserved_path`), or there is none, so nothing
            could be copied (`no_outputs`).
    """
    parts = []
    for item in _list(task, "outputs"):
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise NotCacheable("invalid_task")
        prefix = item.get("path_prefix")
        if _reserved_output(item["path"]) or (
            isinstance(prefix, str) and reserved(prefix)
        ):
            raise NotCacheable("reserved_path")
        parts.append(
            {
                "path": item["path"],
                "type": item.get("type") or "FILE",
                "path_prefix": prefix,
            }
        )
    if not parts:
        raise NotCacheable("no_outputs")
    return sorted(parts, key=lambda part: (part["path"], part["type"]))


def task_parts(
    task: Mapping[str, Any],
    *,
    mutable_tags: Sequence[str] = ("latest",),
    require_digest: bool = True,
) -> dict[str, Any]:
    """Check that a task can get the hash step; get its parts of the pre-key.

    Args:
        task: TES task.
        mutable_tags: Cf. `check_image()`.
        require_digest: Cf. `check_image()`.

    Returns:
        Executors, inputs, outputs and volumes as the pre-key has them.

    Raises:
        NotCacheable: The task gets no hash step.
    """
    executors = task.get("executors")
    if not isinstance(executors, list) or not executors:
        raise NotCacheable("invalid_task")
    executor_parts = [
        _executor(executor, mutable_tags, require_digest) for executor in executors
    ]
    volumes = _list(task, "volumes")
    if not all(isinstance(volume, str) for volume in volumes):
        raise NotCacheable("invalid_task")
    outputs = _outputs(task)
    inputs = _inputs(task)
    if any(reserved(volume) for volume in volumes):
        raise NotCacheable("reserved_path")
    return {
        "executors": executor_parts,
        "inputs": inputs,
        "outputs": outputs,
        "volumes": sorted(volumes),
    }


def pre_key(parts: Mapping[str, Any], backend: str, step: Mapping[str, Any]) -> str:
    """Compute the pre-key of a task at a backend.

    Args:
        parts: Parts of the task (cf. `task_parts()`).
        backend: Identifier of the backend.
        step: Version and image of the hash step.

    Returns:
        Hexadecimal SHA-256 of the pre-key's parts.
    """
    return canonical_hash(
        {"version": KEY_VERSION, **parts, "backend": backend, "step": dict(step)}
    )
