"""TES part of `tes.metrics.usage`: the wrapped-task predicate and the rewrite.

A task is wrapped by adding the reserved volume, a setup executor at index 0
that copies the collector `tes-usage` into the volume, a wrapper around
every other executor's command, and, optionally, a summary executor at the
end. The contract (executors, marker lines, keys) is described in the
plugin's README; proTES applies the same predicate
(:py:func:`wrapped`) to decide whether it reads markers.

Fields and items of the wrong type are left alone: a task whose `executors`
is absent, null, empty or no list, whose `volumes` is no list, or with an
executor that is no object or has no `command` that is a non-empty list of
strings, is not changed; the gateway app validates it after the plugin.
Relative paths of inputs, outputs and volumes are refused, as the plugin
can't tell where they lead.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
import posixpath
from typing import Any, TypeGuard

COLLECTOR = "tes-usage"
"""Name of the collector, in its image and in the volume (`<volume>/bin/`)."""

WILDCARDS = frozenset("*?[")
"""Characters of the POSIX wildcards that TES allows in output paths."""


class PathError(ValueError):
    """The task uses the reserved volume, or a relative path.

    The message names the field and position (e.g., `outputs[2]`), not the
    path, so that it can be passed to clients and logs as it is.
    """


@dataclass(frozen=True)
class Wrapped:
    """Positions of the executors in a wrapped task.

    Attributes:
        setup_index: Position of the setup executor (always 0).
        wrapped: Positions of the wrapped executors, increasing.
        summary_index: Position of the summary executor, or `None`.
    """

    setup_index: int
    wrapped: tuple[int, ...]
    summary_index: int | None


# Fields of an executor with paths in its container
EXECUTOR_PATHS = ("workdir", "stdin", "stdout", "stderr")


def normalize(path: str) -> str:
    """Normalize an absolute path, as the container's file system reads it.

    As `normalize` of `tes.data.crypt4gh` (the same rule for reserved
    volumes).

    Args:
        path: Absolute path.

    Returns:
        The path without `.`, `..` (resolved lexically), repeated and
        trailing slashes, e.g., `/in/a` for `//in/./x/../a/`.
    """
    return "/" + posixpath.normpath(path).lstrip("/")


def within(path: str, directory: str) -> bool:
    """Tell whether a path is a directory or inside it.

    Args:
        path: Absolute path.
        directory: Absolute, normalized path of the directory.

    Returns:
        Whether `path` is `directory` or below it, as it is or normalized
        (as `..` after a symbolic link leads elsewhere).
    """
    return any(
        PurePosixPath(candidate).is_relative_to(PurePosixPath(directory))
        for candidate in (path, normalize(path))
    )


def overlaps(path: str, directory: str) -> bool:
    """Tell whether a path is a directory, inside it, or one of its parents.

    Args:
        path: Absolute path.
        directory: Absolute, normalized path of the directory.

    Returns:
        Whether mounting either changes the other.
    """
    return within(path, directory) or within(directory, normalize(path))


def fixed_directory(path: str) -> str:
    """Get the directory that an output path with wildcards is restricted to.

    Args:
        path: Absolute output path.

    Returns:
        The path itself if it has no wildcards, else the directory of its
        part before the first wildcard (e.g., `/` for `/v*/usage/*`).
    """
    index = next((i for i, char in enumerate(path) if char in WILDCARDS), None)
    if index is None:
        return path
    return path[:index].rsplit("/", 1)[0] or "/"


def _sequence(value: Any) -> TypeGuard[Sequence[Any]]:
    """Tell whether a value is a JSON array (a sequence, not a string).

    Args:
        value: Value.

    Returns:
        Whether it is a sequence other than a string or bytes.
    """
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _items(task: Mapping[str, Any], field: str) -> Sequence[Any]:
    """Get the items of a list field of a task.

    Args:
        task: TES task.
        field: Name of the field.

    Returns:
        The items, or none if the field is absent or no list.
    """
    value = task.get(field)
    return value if _sequence(value) else ()


def _command(executor: Any) -> Sequence[Any]:
    """Get the command of an executor.

    Args:
        executor: Executor (any value).

    Returns:
        Its `command`, or nothing if it is no object or the command no list.
    """
    if not isinstance(executor, Mapping):
        return ()
    command = executor.get("command")
    return command if _sequence(command) else ()


def run_prefix(volume: str, index: int) -> list[str]:
    """Get the first arguments of the command of a wrapped executor.

    Args:
        volume: Path of the reserved volume.
        index: Position of the executor in the forwarded task.

    Returns:
        `[<volume>/bin/tes-usage, run, --executor, <index>, --out]`.
    """
    return [f"{volume}/bin/{COLLECTOR}", "run", "--executor", str(index), "--out"]


def wrapped(task: Mapping[str, Any], *, image: str, volume: str) -> Wrapped | None:
    """Apply the wrapped-task predicate.

    The wrapped-task predicate (see the plugin's README), shared with the
    stage hook and proTES. It holds if the task has the volume once,
    `executors[0]` has the image and starts with `tes-usage install`, the
    last executor either is a summary executor (the image, `tes-usage
    summary`) or isn't, and every executor *i* between them starts with
    `<volume>/bin/tes-usage run --executor <i> --out`; and if there is at
    least one executor between (the plugin never makes a task without
    one). Works on read-only mappings and sequences too (e.g., the task of
    proTES' stage event).

    Args:
        task: TES task.
        image: Image of the setup and summary executors (with its digest).
        volume: Path of the reserved volume.

    Returns:
        The positions of the executors, or `None` if the predicate fails.
    """
    executors = _items(task, "executors")
    volumes = _items(task, "volumes")
    if len(executors) < 2 or list(volumes).count(volume) != 1:
        return None

    def added(executor: Any, subcommand: str) -> bool:
        return (
            isinstance(executor, Mapping)
            and executor.get("image") == image
            and list(_command(executor)[:2]) == [COLLECTOR, subcommand]
        )

    if not added(executors[0], "install"):
        return None
    last = len(executors) - 1
    summary_index = last if added(executors[last], "summary") else None
    end = last if summary_index is not None else last + 1
    indexes = tuple(range(1, end))
    if not indexes or any(
        list(_command(executors[i])[:5]) != run_prefix(volume, i) for i in indexes
    ):
        return None
    return Wrapped(setup_index=0, wrapped=indexes, summary_index=summary_index)


def malformed(task: Mapping[str, Any]) -> bool:
    """Tell whether the plugin leaves a task to the app unchanged.

    Args:
        task: TES task.

    Returns:
        Whether `executors` is absent, null, empty or no list, `volumes` is
        present and neither null nor a list, or an executor is no object or
        has no `command` that is a non-empty list of strings.
    """
    executors = task.get("executors")
    volumes = task.get("volumes")
    if not _sequence(executors) or not executors:
        return True
    if volumes is not None and not _sequence(volumes):
        return True
    return any(
        not _command(executor)
        or not all(isinstance(arg, str) for arg in _command(executor))
        for executor in executors
    )


def check_paths(task: Mapping[str, Any], volume: str, own: bool = False) -> None:
    """Check that the task leaves the reserved volume alone.

    Args:
        task: TES task.
        volume: Path of the reserved volume.
        own: Whether the task is wrapped already: then its own entry of the
            volume in `volumes` is not checked.

    Raises:
        PathError: An input, output or volume of the task has a relative
            path or one with a `..` component (after a symbolic link, it
            may lead anywhere), or is the volume, inside it or one of its
            parents, in any spelling (for outputs with wildcards, the
            directory before the first wildcard counts); or an executor's
            work directory or stream file (`workdir`, `stdin`, `stdout`,
            `stderr`) is relative, has a `..` component, or is the volume
            or inside it (the collector's files are there).
    """
    paths = [
        (f"{field}[{index}]", item.get("path"))
        for field in ("inputs", "outputs")
        for index, item in enumerate(_items(task, field))
        if isinstance(item, Mapping)
    ]
    skipped = False
    for index, path in enumerate(_items(task, "volumes")):
        if own and not skipped and path == volume:
            skipped = True
            continue
        paths.append((f"volumes[{index}]", path))
    for name, path in paths:
        if not isinstance(path, str):
            continue
        _check_form(name, path)
        checked = fixed_directory(path) if name.startswith("outputs") else path
        if overlaps(checked, volume):
            raise PathError(f"{name}: path is reserved for usage measurement")
    for index, executor in enumerate(_items(task, "executors")):
        if not isinstance(executor, Mapping):
            continue
        for field in EXECUTOR_PATHS:
            path = executor.get(field)
            if not isinstance(path, str) or not path:
                continue
            name = f"executors[{index}].{field}"
            _check_form(name, path)
            if within(path, volume):
                raise PathError(f"{name}: path is reserved for usage measurement")


def _check_form(name: str, path: str) -> None:
    """Check that a path is absolute and has no `..` component.

    Args:
        name: Field and position of the path, for the message.
        path: Path.

    Raises:
        PathError: The path is relative or has a `..` component.
    """
    if not path.startswith("/"):
        raise PathError(f"{name}: path must be absolute")
    if ".." in path.split("/"):
        raise PathError(f"{name}: path must not contain '..' components")


def setup_executor(image: str, volume: str, indexes: Sequence[int]) -> dict[str, Any]:
    """Build the setup executor.

    Args:
        image: Image of the collector.
        volume: Path of the reserved volume.
        indexes: Positions of the wrapped executors.

    Returns:
        Executor that copies the collector to `<volume>/bin/`.
    """
    return {
        "image": image,
        "command": [
            COLLECTOR,
            "install",
            "--dest",
            f"{volume}/bin",
            "--wrapped",
            ",".join(map(str, indexes)),
        ],
    }


def summary_executor(image: str, volume: str, indexes: Sequence[int]) -> dict[str, Any]:
    """Build the summary executor.

    Args:
        image: Image of the collector.
        volume: Path of the reserved volume.
        indexes: Positions of the wrapped executors.

    Returns:
        Executor that repeats the executors' JSON files as marker lines.
    """
    return {
        "image": image,
        "command": [
            COLLECTOR,
            "summary",
            "--dir",
            volume,
            "--wrapped",
            ",".join(map(str, indexes)),
        ],
    }


def wrap_executor(executor: dict[str, Any], volume: str, index: int) -> None:
    """Run an executor's command under the collector, in place.

    Only `command` changes; `--no-marker` is added if the executor sends
    its standard error to a file, where the marker would end up otherwise.

    Args:
        executor: Executor, with a command (cf. :py:func:`malformed`).
        volume: Path of the reserved volume.
        index: Position of the executor in the forwarded task.
    """
    options = [f"{volume}/{index}.json"]
    if executor.get("stderr"):
        options.append("--no-marker")
    executor["command"] = [
        *run_prefix(volume, index),
        *options,
        "--",
        *executor["command"],
    ]


def rewrite(task: dict[str, Any], *, image: str, volume: str, summary: bool) -> Wrapped:
    """Wrap a task, in place.

    Args:
        task: TES task, not wrapped yet (cf. :py:func:`wrapped`) and not
            malformed (cf. :py:func:`malformed`).
        image: Image of the collector.
        volume: Path of the reserved volume.
        summary: Whether to append the summary executor.

    Returns:
        The positions of the executors in the wrapped task.
    """
    own = list(task["executors"])
    indexes = tuple(range(1, len(own) + 1))
    for index, executor in zip(indexes, own, strict=True):
        wrap_executor(executor, volume, index)
    executors = [setup_executor(image, volume, indexes), *own]
    summary_index = None
    if summary:
        summary_index = len(executors)
        executors.append(summary_executor(image, volume, indexes))
    task["executors"] = executors
    task["volumes"] = [*_items(task, "volumes"), volume]
    return Wrapped(setup_index=0, wrapped=indexes, summary_index=summary_index)


def all_logs(remote: Mapping[str, Any]) -> list[list[int]]:
    """Get all executor logs, per task log.

    Args:
        remote: Finished remote task, as the backend serves it.

    Returns:
        Per task log (objects only, as proTES counts them), the indexes of
        its executor logs.
    """
    logs = remote.get("logs")
    return [
        list(range(len(_items(log, "logs"))))
        for log in (logs if _sequence(logs) else ())
        if isinstance(log, Mapping)
    ]


def kept_logs(remote: Mapping[str, Any], positions: Wrapped) -> list[list[int]] | None:
    """Get the executor logs that the owner sees, per task log.

    Args:
        remote: Finished remote task, as the backend serves it.
        positions: Positions of the executors in the wrapped task.

    Returns:
        Per task log (objects only, as proTES counts them), the indexes of
        the wrapped executors' logs present in it, plus those of added
        executors (setup, summary) whose exit code is non-zero or missing,
        so that a failed one stays visible; `None` if no task log has a
        wrapped executor's log (then all stay).
    """
    logs = remote.get("logs")
    if not _sequence(logs):
        return None
    added = {positions.setup_index}
    if positions.summary_index is not None:
        added.add(positions.summary_index)
    keep: list[list[int]] = []
    found = False
    for log in logs:
        if not isinstance(log, Mapping):
            continue
        executor_logs = _items(log, "logs")
        indexes: list[int] = []
        for index, entry in enumerate(executor_logs):
            if index in positions.wrapped:
                indexes.append(index)
                found = True
            elif index in added:
                code = entry.get("exit_code") if isinstance(entry, Mapping) else None
                if not isinstance(code, int) or isinstance(code, bool) or code != 0:
                    indexes.append(index)
        keep.append(indexes)
    return keep if found else None
