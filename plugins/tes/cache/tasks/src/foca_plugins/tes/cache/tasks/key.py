"""Cache keys of TES tasks.

A key is the SHA-256 hash of the canonical JSON of what determines a task's
outputs: its executors, the content identities of its inputs, the paths and
types of its outputs, and its volumes; not its resources, name, description,
tags or output URLs (cf. `DESIGN.md`). Identities of inputs come from the
caller (`identify`), as they may need the plugin store or HTTP requests.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

KEY_VERSION = 1
"""Version of the key: part of each key, raised when its parts change."""

DIGEST = re.compile(r"sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128}")
"""Digests of images that identify their content (OCI's registered ones)."""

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


def _executor(
    executor: Any, mutable_tags: Sequence[str], require_digest: bool
) -> dict[str, Any]:
    """Get the part of an executor that is part of the key.

    Args:
        executor: Executor of the task.
        mutable_tags: Cf. `check_image()`.
        require_digest: Cf. `check_image()`.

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
    """Get the path of an input.

    Args:
        item: Input of the task.

    Returns:
        Path.

    Raises:
        NotCacheable: The item is no mapping or has no path.
    """
    if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
        raise NotCacheable("invalid_task")
    return str(item["path"])


@dataclass(frozen=True)
class Output:
    """An output of a TES task, as the plugin reads it.

    Attributes:
        path: Path in the container; `None` if missing or no string.
        url: URL; `None` if missing or no string.
        type: Type, as given (`FILE` if `None`).
        path_prefix: Path prefix (TES 1.1 wildcard outputs), if any.
    """

    path: str | None
    url: str | None
    type: Any = None
    path_prefix: Any = None

    @property
    def writes_prefix(self) -> bool:
        """Whether the output may write anything below its URL.

        Returns:
            Whether it is a directory, has a wildcard path, or no path.
        """
        return (
            self.type == "DIRECTORY"
            or self.path is None
            or bool(WILDCARDS & set(self.path))
        )


def parse_outputs(value: Any) -> list[Output] | None:
    """Parse the outputs of a task (its field `outputs`).

    The one parser of outputs of the plugin: of keys, lineage records and
    copy tasks.

    Args:
        value: Field `outputs` of a task; `None` for none.

    Returns:
        Outputs, in order (items that are no mapping as outputs without
        path and URL); `None` if the value is no list.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    return [
        Output(
            path=item["path"] if isinstance(item.get("path"), str) else None,
            url=item["url"] if isinstance(item.get("url"), str) else None,
            type=item.get("type"),
            path_prefix=item.get("path_prefix"),
        )
        if isinstance(item, Mapping)
        else Output(path=None, url=None)
        for item in value
    ]


def outputs_of(task: Mapping[str, Any], max_outputs: int) -> list[dict[str, Any]]:
    """Get the outputs of a task that are part of the key.

    Args:
        task: TES task.
        max_outputs: Most outputs of a task that is cached.

    Returns:
        Path, type and path prefix of each output, sorted by path.

    Raises:
        NotCacheable: The task has no outputs, too many, an invalid one, or
            one with a wildcard path or of type `DIRECTORY` (their contents
            can't be checked at a hit, cf. `DESIGN.md`).
    """
    outputs = parse_outputs(task.get("outputs"))
    if outputs is None:
        raise NotCacheable("invalid_task")
    if not outputs:
        raise NotCacheable("no_outputs")
    if len(outputs) > max_outputs:
        raise NotCacheable("too_many_outputs")
    parts = []
    for output in outputs:
        if output.path is None:
            raise NotCacheable("invalid_task")
        if WILDCARDS & set(output.path):
            raise NotCacheable("wildcard_output")
        if output.type == "DIRECTORY":
            raise NotCacheable("directory_output")
        parts.append(
            {
                "path": output.path,
                "type": output.type or "FILE",
                "path_prefix": output.path_prefix,
            }
        )
    return sorted(parts, key=lambda part: part["path"])


def task_key(
    task: Mapping[str, Any],
    identify: Callable[[Mapping[str, Any]], str | None],
    probe: Callable[[Mapping[str, Any]], str] | None = None,
    *,
    mutable_tags: Sequence[str] = ("latest",),
    require_digest: bool = False,
    max_outputs: int = 64,
    max_inputs: int = 64,
) -> str:
    """Compute the cache key of a task.

    Cheap checks come first: the task's shape, outputs, images and volumes,
    then the cheap identities of all inputs (`identify`), and only then the
    costly ones (`probe`, e.g., HTTP requests), so that tasks that can't be
    cached cause no requests.

    Args:
        task: TES task.
        identify: Cheap content identity of an input (e.g., of inline
            content, or from the plugin store); `None` if it has none that
            is cheap; raises `NotCacheable` for inputs that can have none.
        probe: Costly content identity of an input without a cheap one;
            raises `NotCacheable` if it has none. If `None`, such inputs
            have none.
        mutable_tags: Cf. `check_image()`.
        require_digest: Cf. `check_image()`.
        max_outputs: Cf. `outputs_of()`.
        max_inputs: Most inputs of a task that is cached (so that
            identifying them stays bounded).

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
    volumes = task.get("volumes") or []
    if not isinstance(volumes, list):
        raise NotCacheable("invalid_task")
    inputs = task.get("inputs") or []
    if not isinstance(inputs, list):
        raise NotCacheable("invalid_task")
    if len(inputs) > max_inputs:
        raise NotCacheable("too_many_inputs")
    paths = [_path(item) for item in inputs]
    identities: list[str | None] = []
    for item in inputs:
        identity = identify(item)
        if identity is None and probe is None:
            raise NotCacheable("input_without_identity")
        identities.append(identity)
    for position, identity in enumerate(identities):
        if identity is None and probe is not None:
            identities[position] = probe(inputs[position])
    input_parts = sorted(
        (
            {"path": path, "type": item.get("type") or "FILE", "identity": identity}
            for path, item, identity in zip(paths, inputs, identities, strict=True)
        ),
        key=lambda part: (part["path"], part["identity"]),
    )
    return canonical_hash(
        {
            "version": KEY_VERSION,
            "executors": executor_parts,
            "inputs": input_parts,
            "outputs": outputs,
            "volumes": sorted(str(volume) for volume in volumes),
        }
    )
