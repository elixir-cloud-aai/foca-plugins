"""The gateway's side of the hash step: add it, and read what it printed.

The step itself (`hashstep.py`) runs in its image at the TES service; here
are the parts that the plugin needs in the gateway: the executor and
request file that it adds to a task (`add_step()`), the limit of files
derived from the task's memory (`max_entries()`), and, once the task has
finished, its line (`find_line()`), whether the user's command started
(`user_started()`), its run time (`run_seconds()`), and which executor
logs the owner sees (`keep_logs()`, `all_logs()`).
"""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
import json
import re
from typing import Any

from foca_plugins.tes.cache.tasks import hashstep

STEP_VERSION = hashstep.VERSION
"""Version of the hash step's request and line (part of each pre-key)."""

REQUEST_PATH = hashstep.DEFAULT_REQUEST
"""Container path of the step's request file."""

COMMAND = ("python3", "-I", "-S", "/usr/local/bin/tes-cache-hash")
"""Command of the step's executor, as in its image."""

BASE_BYTES = 32 * 1024 * 1024
"""Memory of the step before it lists any entry (the interpreter)."""

LINE = re.compile(
    rf"{hashstep.PREFIX} (?P<nonce>\S+) "
    r"(?:in=(?P<hash>[0-9a-f]{64}) stop=0|skip=(?P<reason>[a-z]+))"
)
"""Form of the step's line (cf. `hashstep.line()`)."""

FRACTION = re.compile(r"(\.\d{6})\d+")
"""Fractions of seconds beyond microseconds, which Python can't parse."""


def max_entries(ram_gb: float, share: float, entry_bytes: int) -> int:
    """Derive the most files and directories that the step may hash.

    The step runs with the task's memory, and running out of it kills the
    task, which the step can't catch: so it may list only as many entries
    as fit into its share of the task's memory.

    Args:
        ram_gb: Memory of the task, in GB (10^9 bytes).
        share: Share of it that the step may use.
        entry_bytes: Memory of the step per entry, in bytes.

    Returns:
        The number of entries, at most the step's ceiling
        (`hashstep.MAX_ENTRIES`); 0 if none fit.
    """
    budget = ram_gb * 1e9 * share - BASE_BYTES
    if budget >= hashstep.MAX_ENTRIES * entry_bytes:
        return hashstep.MAX_ENTRIES  # also if it is infinite, as an overflow
    return max(0, int(budget // entry_bytes))


def add_step(
    task: dict[str, Any],
    *,
    image: str,
    nonce: str,
    max_bytes: int,
    entries: int,
    inputs: Sequence[tuple[str, str]],
) -> None:
    """Add the hash step to a task, as its first executor.

    Args:
        task: TES task, changed in place.
        image: Image of the step.
        nonce: Value that the step's line repeats.
        max_bytes: Largest total size of the inputs.
        entries: Most files and directories to hash.
        inputs: Container paths and types of the inputs to hash.
    """
    content = json.dumps(
        {
            "version": hashstep.VERSION,
            "nonce": nonce,
            "max_bytes": max_bytes,
            "max_entries": entries,
            "inputs": [{"path": path, "type": kind} for path, kind in inputs],
        },
        separators=(",", ":"),
    )
    task["executors"] = [
        {"image": image, "command": list(COMMAND)},
        *task["executors"],
    ]
    task["inputs"] = [
        *(task.get("inputs") or []),
        {"path": REQUEST_PATH, "type": "FILE", "content": content},
    ]


def _sequence(value: Any) -> list[Any]:
    """Get the items of a list of a remote task.

    Args:
        value: Value of a field.

    Returns:
        Its items; none if it is no list (or tuple, as in read-only views).
    """
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return list(value)
    return []


def _task_logs(remote: Mapping[str, Any]) -> list[Any]:
    """Get the task logs of a remote task.

    Args:
        remote: Remote task as JSON.

    Returns:
        Its task logs; none if they aren't a list.
    """
    return _sequence(remote.get("logs"))


def _executor_logs(log: Any) -> list[Any]:
    """Get the executor logs of a task log.

    Args:
        log: Task log.

    Returns:
        Its executor logs; none if it is no mapping or they aren't a list.
    """
    return _sequence(log.get("logs") if isinstance(log, Mapping) else None)


def keep_logs(remote: Mapping[str, Any]) -> list[list[int]]:
    """Get the executor logs that the owner sees: all but the step's.

    Args:
        remote: Remote task as JSON.

    Returns:
        Per task log, the indexes of its executor logs but the first.
    """
    return [list(range(1, len(_executor_logs(log)))) for log in _task_logs(remote)]


def all_logs(remote: Mapping[str, Any]) -> list[list[int]]:
    """Get all executor logs, for a task without the step.

    Args:
        remote: Remote task as JSON.

    Returns:
        Per task log, the indexes of its executor logs.
    """
    return [list(range(len(_executor_logs(log)))) for log in _task_logs(remote)]


def looks_stepped(remote: Mapping[str, Any], task: Mapping[str, Any]) -> bool:
    """Tell from a remote task alone whether it got the step.

    Args:
        remote: Remote task as JSON.
        task: The owner's task, without the step.

    Returns:
        Whether it has more executors than the owner's task, and the first
        one runs the step's command.
    """
    executors = _sequence(remote.get("executors"))
    if not executors:
        return False
    command = executors[0].get("command") if isinstance(executors[0], Mapping) else None
    return _sequence(command) == list(COMMAND) and len(executors) > len(
        _sequence(task.get("executors"))
    )


def _texts(log: Any) -> Iterator[str]:
    """Get the lines of an executor log.

    Args:
        log: Executor log.

    Yields:
        The lines of its standard output and error, stripped.
    """
    if not isinstance(log, Mapping):
        return
    for field in ("stdout", "stderr"):
        text = log.get(field)
        if isinstance(text, str):
            yield from (line.strip() for line in text.splitlines())


def find_line(remote: Mapping[str, Any], nonce: str) -> tuple[str, str] | None:
    """Find the step's line in the log of its last run.

    TES services may mix standard output and error, so the line is
    searched; it must repeat the nonce, and all lines with it must agree.

    Args:
        remote: Finished remote task as JSON, in the view `FULL`.
        nonce: The nonce that the step was given.

    Returns:
        `("in", <hash>)` for the combined hash of the inputs, `("skip",
        <reason>)` if the step skipped them; `None` if there is no valid
        line, or lines disagree.
    """
    logs = _task_logs(remote)
    executor_logs = _executor_logs(logs[-1]) if logs else []
    if not executor_logs:
        return None
    found = set()
    for text in _texts(executor_logs[0]):
        match = LINE.fullmatch(text)
        if match is None or match["nonce"] != nonce:
            continue
        if match["hash"] is not None:
            found.add(("in", match["hash"]))
        elif match["reason"] in hashstep.REASONS:
            found.add(("skip", match["reason"]))
    return found.pop() if len(found) == 1 else None


def user_started(remote: Mapping[str, Any]) -> bool:
    """Tell whether anything proves that the user's command started.

    Args:
        remote: Finished remote task as JSON.

    Returns:
        Whether the task is `COMPLETE`, or an executor log after the step's,
        in any task log, has an exit code, a start or end time, or output.
    """
    if remote.get("state") == "COMPLETE":
        return True
    for log in _task_logs(remote):
        for executor_log in _executor_logs(log)[1:]:
            if not isinstance(executor_log, Mapping):
                continue
            if any(
                executor_log.get(field) is not None
                for field in ("exit_code", "start_time", "end_time")
            ) or any(executor_log.get(field) for field in ("stdout", "stderr")):
                return True
    return False


def _time(value: Any) -> datetime | None:
    """Parse a time of a TES log.

    Args:
        value: RFC 3339 time, e.g., `2026-12-01T10:00:00.123456789Z`.

    Returns:
        The time; `None` if it is none, or has no time zone.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(FRACTION.sub(r"\1", value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def run_seconds(remote: Mapping[str, Any]) -> float | None:
    """Get the run time of the user's executors in the last task log.

    Args:
        remote: Finished remote task as JSON.

    Returns:
        Seconds from the first start to the last end of the executors after
        the step's; `None` if not known.
    """
    logs = _task_logs(remote)
    executor_logs = [
        log
        for log in (_executor_logs(logs[-1]) if logs else [])[1:]
        if isinstance(log, Mapping)
    ]
    starts = (_time(log.get("start_time")) for log in executor_logs)
    ends = (_time(log.get("end_time")) for log in executor_logs)
    known_starts = [start for start in starts if start is not None]
    known_ends = [end for end in ends if end is not None]
    if not known_starts or not known_ends:
        return None
    seconds = (max(known_ends) - min(known_starts)).total_seconds()
    return seconds if seconds >= 0 else None
