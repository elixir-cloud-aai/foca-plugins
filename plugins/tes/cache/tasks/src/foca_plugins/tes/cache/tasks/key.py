"""Cache keys of TES tasks.

A key is the SHA-256 hash of the canonical JSON of what determines a task's
outputs: its executors, the content identities of its inputs, the paths and
types of its outputs, and its volumes; not its resources, name, description,
tags or output URLs (cf. `DESIGN.md`). Identities of inputs come from the
caller (`identify`), as they may need the plugin store or HTTP requests.
"""

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
from typing import Any

KEY_VERSION = 1
"""Version of the key: part of each key, raised when its parts change."""

WILDCARDS = frozenset("*?[")
"""Characters of wildcard paths (TES 1.1 outputs), which are not cached."""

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
"""Fields of executors that are part of the key."""


class NotCacheable(Exception):
    """The task can't be cached.

    Attributes:
        reason: Reason code, e.g., `input_without_identity` (for records).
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
    return hashlib.sha256(text.encode()).hexdigest()


def content_identity(content: str) -> str:
    """Get the identity of inline content.

    Args:
        content: Inline content of an input.

    Returns:
        `sha256:` and the hexadecimal SHA-256 of the content (UTF-8).
    """
    return "sha256:" + hashlib.sha256(content.encode()).hexdigest()


def check_image(image: Any, mutable_tags: Sequence[str], require_digest: bool) -> None:
    """Check that an executor image names immutable content.

    Args:
        image: Image reference, e.g., `quay.io/org/tool:1.2`.
        mutable_tags: Tags that move (e.g., `latest`); images without tag
            or digest have the tag `latest`.
        require_digest: Whether images must be pinned by digest.

    Raises:
        NotCacheable: The image is missing, has a mutable tag, or has no
            digest although one is required.
    """
    if not isinstance(image, str) or not image:
        raise NotCacheable("invalid_task")
    if "@" in image:
        return
    if require_digest:
        raise NotCacheable("image_without_digest")
    name = image.rsplit("/", 1)[-1]
    tag = name.partition(":")[2] or "latest"
    if tag in mutable_tags:
        raise NotCacheable("mutable_image_tag")


def _executor(
    executor: Any, mutable_tags: Sequence[str], require_digest: bool
) -> dict[str, Any]:
    """Get the part of an executor that is part of the key.

    Args:
        executor: Executor of the task.
        mutable_tags: Cf. :py:func:`check_image`.
        require_digest: Cf. :py:func:`check_image`.

    Returns:
        The executor's fields of the key that are set.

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


def _path(item: Any) -> str:
    """Get the path of an input or output.

    Args:
        item: Input or output of the task.

    Returns:
        Path.

    Raises:
        NotCacheable: The item is no mapping or has no path.
    """
    if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
        raise NotCacheable("invalid_task")
    return str(item["path"])


def outputs_of(task: Mapping[str, Any], max_outputs: int) -> list[dict[str, Any]]:
    """Get the outputs of a task that are part of the key.

    Args:
        task: TES task.
        max_outputs: Most outputs of a task that is cached.

    Returns:
        Path, type and path prefix of each output, sorted by path.

    Raises:
        NotCacheable: The task has no outputs, too many, an invalid one, or
            one with a wildcard path.
    """
    outputs = task.get("outputs") or []
    if not isinstance(outputs, list):
        raise NotCacheable("invalid_task")
    if not outputs:
        raise NotCacheable("no_outputs")
    if len(outputs) > max_outputs:
        raise NotCacheable("too_many_outputs")
    parts = []
    for output in outputs:
        path = _path(output)
        if WILDCARDS & set(path):
            raise NotCacheable("wildcard_output")
        parts.append(
            {
                "path": path,
                "type": output.get("type") or "FILE",
                "path_prefix": output.get("path_prefix"),
            }
        )
    return sorted(parts, key=lambda part: part["path"])


def task_key(
    task: Mapping[str, Any],
    identify: Callable[[Mapping[str, Any]], str],
    *,
    mutable_tags: Sequence[str] = ("latest",),
    require_digest: bool = False,
    max_outputs: int = 64,
) -> str:
    """Compute the cache key of a task.

    Args:
        task: TES task.
        identify: Content identity of an input; raises `NotCacheable` for
            inputs without one.
        mutable_tags: Cf. :py:func:`check_image`.
        require_digest: Cf. :py:func:`check_image`.
        max_outputs: Cf. :py:func:`outputs_of`.

    Returns:
        Hexadecimal SHA-256 of the key's parts.

    Raises:
        NotCacheable: The task can't be cached.
    """
    executors = task.get("executors")
    if not isinstance(executors, list) or not executors:
        raise NotCacheable("invalid_task")
    outputs = outputs_of(task, max_outputs)
    executor_parts = [
        _executor(executor, mutable_tags, require_digest) for executor in executors
    ]
    inputs = task.get("inputs") or []
    if not isinstance(inputs, list):
        raise NotCacheable("invalid_task")
    input_parts = sorted(
        (
            {
                "path": _path(item),
                "type": item.get("type") or "FILE",
                "identity": identify(item),
            }
            for item in inputs
        ),
        key=lambda part: (part["path"], part["identity"]),
    )
    volumes = task.get("volumes") or []
    if not isinstance(volumes, list):
        raise NotCacheable("invalid_task")
    return canonical_hash(
        {
            "version": KEY_VERSION,
            "executors": executor_parts,
            "inputs": input_parts,
            "outputs": outputs,
            "volumes": sorted(str(volume) for volume in volumes),
        }
    )
