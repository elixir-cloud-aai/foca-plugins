"""Copy tasks: how a cache hit is run.

A hit rewrites the new task into a task that copies the outputs of the
earlier one to where the new task wants them: the earlier outputs become
inputs at the same paths, the new outputs stay, and one executor does
nothing else. The backend's filer moves the data, with its own credentials
(cf. `DESIGN.md`).
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from foca_plugins.tes.cache.tasks.key import parse_outputs


class OutputsMismatch(Exception):
    """The earlier task lacks an output of the new one (path or URL)."""


def copy_task(
    task: Mapping[str, Any],
    earlier: Mapping[str, Any],
    *,
    image: str,
    command: Sequence[str],
    cpu_cores: int,
    ram_gb: float,
    tags: Mapping[str, str],
) -> dict[str, Any]:
    """Build the copy task of a cache hit.

    Args:
        task: The new task.
        earlier: The earlier task, as the gateway serves it (view `BASIC`).
        image: Image of the copy executor.
        command: Command of the copy executor.
        cpu_cores: CPU cores of the copy task.
        ram_gb: Memory of the copy task, in GB.
        tags: Tags to add to the new task's tags.

    Returns:
        Copy task: name, description, tags and outputs of the new task;
        the earlier task's outputs as inputs; one executor; small
        resources, with the disk of the new task.

    Raises:
        OutputsMismatch: An output of the new task has no path, or no
            output with the same path and a URL in the earlier task.
    """
    earlier_outputs = {
        output.path: output
        for output in parse_outputs(earlier.get("outputs")) or []
        if output.path is not None and output.url is not None
    }
    parsed = parse_outputs(task.get("outputs"))
    if parsed is None:
        raise OutputsMismatch("invalid outputs")
    outputs = list(task.get("outputs") or [])
    inputs = []
    for output in parsed:
        source = None if output.path is None else earlier_outputs.get(output.path)
        if source is None:
            raise OutputsMismatch(output.path)
        inputs.append(
            {
                "url": source.url,
                "path": output.path,
                "type": source.type or output.type or "FILE",
            }
        )
    resources: dict[str, Any] = {"cpu_cores": cpu_cores, "ram_gb": ram_gb}
    disk = (task.get("resources") or {}).get("disk_gb")
    if disk is not None:
        resources["disk_gb"] = disk
    copy: dict[str, Any] = {
        "inputs": inputs,
        "outputs": outputs,
        "executors": [{"image": image, "command": list(command)}],
        "resources": resources,
        "tags": {**(task.get("tags") or {}), **tags},
    }
    for name in ("name", "description"):
        if task.get(name) is not None:
            copy[name] = task[name]
    return copy


def _time(value: Any) -> datetime | None:
    """Parse a time of a TES log.

    Args:
        value: RFC 3339 time, or anything else.

    Returns:
        Time with time zone, or `None` if the value is none.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def core_seconds(task: Mapping[str, Any]) -> float | None:
    """Estimate the core-seconds of a finished task from its request.

    Allocation-based: the requested CPU cores (1 if none) times the run
    time of the last attempt in the task's logs.

    Args:
        task: Finished task, as the gateway serves it.

    Returns:
        Core-seconds, or `None` if the logs have no start and end time.
    """
    resources = task.get("resources")
    cores = resources.get("cpu_cores") if isinstance(resources, Mapping) else None
    if not isinstance(cores, int | float) or isinstance(cores, bool) or cores <= 0:
        cores = 1
    logs = task.get("logs")
    for log in reversed(logs if isinstance(logs, list) else []):
        if not isinstance(log, Mapping):
            continue
        start, end = _time(log.get("start_time")), _time(log.get("end_time"))
        if start is not None and end is not None and end >= start:
            return float(cores) * (end - start).total_seconds()
    return None
