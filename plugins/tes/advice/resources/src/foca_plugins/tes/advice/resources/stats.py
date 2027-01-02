"""Statistics of finished tasks: samples per user and tool, in the store.

Independent of the gateway's API: it uses only the event of finished tasks
(proTES' `TaskFinished`, which has nothing specific to TES) and keys that
the plugin of an API makes, so that a plugin of another API can copy this
module.

One entry holds the recent samples of one tool and one scope (the user that
the samples may be used for). The store has no compare-and-set: of two tasks
of the same entry that finish at the same moment, one sample may get lost,
also that of the largest one, whose need then stays unknown.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
import math
from operator import attrgetter
from typing import Any

from foca.plugins import Store

COMPLETED = "COMPLETE"
"""State of tasks whose usage says what the tool needs."""

FAILED = "EXECUTOR_ERROR"
"""State of tasks that never count towards `min_samples`: they may have lacked
memory, and show how much the tool may need."""

MIN_WALL_SECONDS = 1.0
"""Least wall time of an executor whose CPU time is used: shorter ones say
nothing about the cores that the tool needs."""

CPU_FACTOR = 1.1
"""Most cores used that are believed, as a multiple of those requested."""

MAX_CORES = 10_000.0
MAX_RAM_GB = 1_000_000.0
MAX_RUN_SECONDS = 1e9
"""Largest values that are taken for real; they also bound an entry's size."""

MAX_NUMBER = 2.0**53
"""Largest number of any value of an event that is taken for real."""

MAX_SAMPLES = 33
"""Most samples that an entry has room for, next to `MAX_SUSPECTS` and two more
(cf. `_trim()`), at FOCA's default `max_entry_size` (4096 bytes)."""

MAX_SUSPECTS = 5
"""Most failed tasks that are kept as they may have lacked memory, one per
amount of memory; they take no room of other samples."""

TASK_TAG_LENGTH = 16
"""Characters of the hash by which an entry recognises a task."""

GB = 1e9
"""Bytes per GB."""


@dataclass(frozen=True, kw_only=True)
class Sample:
    """What one finished task says about the needs of its tool.

    Attributes:
        task: Start of a hash of the task's identifier.
        end: End of the task, in seconds since the epoch.
        completed: Whether the task completed; otherwise it only tells that
            its memory ran out, or that it may have (cf. `unexplained`).
        run_seconds: Run time.
        cpu_cores: Requested cores.
        ram_gb: Requested memory in GB.
        cores_used: Measured CPU time by wall time, of the executor with the
            most.
        ram_peak_gb: Measured peak of the memory in GB, of the executor with
            the most.
        out_of_memory: Whether a process was killed as memory ran out.
    """

    task: str
    end: float
    completed: bool = True
    run_seconds: float | None = None
    cpu_cores: float | None = None
    ram_gb: float | None = None
    cores_used: float | None = None
    ram_peak_gb: float | None = None
    out_of_memory: bool = False

    @property
    def unexplained(self) -> bool:
        """Tell whether the task failed for a reason that isn't known.

        Returns:
            Whether it failed, and nothing says that its memory ran out.
        """
        return not self.completed and not self.out_of_memory

    def dump(self) -> list[Any]:
        """Get the sample as stored.

        Returns:
            Its values, in the order of the attributes.
        """
        return [
            self.task,
            self.end,
            int(self.completed),
            self.run_seconds,
            self.cpu_cores,
            self.ram_gb,
            self.cores_used,
            self.ram_peak_gb,
            int(self.out_of_memory),
        ]

    @classmethod
    def load(cls, value: Any) -> "Sample | None":
        """Read a stored sample.

        Args:
            value: Stored value.

        Returns:
            The sample; `None` if the value isn't one.
        """
        match value:
            case [str(task), ended, int(completed), *numbers, int(oom)] if (
                len(numbers) == 5 and (end := number(ended)) is not None
            ):
                run, cores, ram, used, peak = map(number, numbers)
                return cls(
                    task=task,
                    end=end,
                    completed=bool(completed),
                    run_seconds=run,
                    cpu_cores=cores,
                    ram_gb=ram,
                    cores_used=used,
                    ram_peak_gb=peak,
                    out_of_memory=bool(oom),
                )
        return None


def number(value: Any, limit: float = MAX_NUMBER) -> float | None:
    """Get a number of a task or an event.

    Args:
        value: Value.
        limit: Largest number that is taken for real.

    Returns:
        The value if it is a finite number from 0 to the limit (no
        Boolean), to three decimals; otherwise `None`.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= limit:  # also refuses NaN
        return None
    return round(float(value), 3)


def requested(resources: Any, name: str, limit: float) -> float | None:
    """Get an amount of a resource that a task requests.

    Args:
        resources: Requested resources.
        name: Name of the resource.
        limit: Largest amount that is taken for real.

    Returns:
        Amount above 0, or `None`.
    """
    if not isinstance(resources, Mapping):
        return None
    return number(resources.get(name), limit) or None


def _executors(measured: Any) -> tuple[list[Mapping[str, Any]], bool]:
    """Get the executors of measured usage.

    Args:
        measured: The event's `measured`, if any.

    Returns:
        The executors, and whether these are all that should have values;
        without, the largest value may be missing.
    """
    if not isinstance(measured, Mapping):
        return [], False
    executors = measured.get("executors")
    if not isinstance(executors, Sequence) or isinstance(executors, str):
        return [], False
    found = [executor for executor in executors if isinstance(executor, Mapping)]
    whole = len(found) == len(executors) > 0
    return found, whole and measured.get("complete") is True


def _cores_used(
    executors: Sequence[Mapping[str, Any]], cpu_cores: float | None
) -> float | None:
    """Get the cores that a task used, from its CPU and wall times.

    Args:
        executors: All measured executors.
        cpu_cores: Requested cores, if any.

    Returns:
        The most of any executor of at least `MIN_WALL_SECONDS`; `None` if
        there is none, if one of them has no checked times, or without
        requested cores.
    """
    if cpu_cores is None:
        return None
    used = []
    for executor in executors:
        wall = number(executor.get("wall_seconds"))
        cpu = number(executor.get("cpu_seconds"))
        if executor.get("checked") is not True or wall is None or cpu is None:
            return None
        if wall >= MIN_WALL_SECONDS:
            used.append(cpu / wall)
    return number(min(max(used), CPU_FACTOR * cpu_cores)) if used else None


def _ram_peak(executors: Sequence[Mapping[str, Any]]) -> float | None:
    """Get the peak of the memory that a task used.

    Args:
        executors: All measured executors.

    Returns:
        GB of the executor with the most; `None` if one has no peak of its
        cgroup (the peak of its largest process, `max_rss_bytes`, may be
        less than the need).
    """
    peaks = [number(e.get("memory_peak_bytes"), MAX_RAM_GB * GB) for e in executors]
    known = [peak for peak in peaks if peak]
    return number(max(known) / GB) if known and len(known) == len(peaks) else None


def make_sample(event: Any, task: str, now: datetime) -> Sample | None:
    """Make the sample of a finished task.

    Args:
        event: Event of the finished task (proTES' `TaskFinished`), also of
            versions without `measured`.
        task: Start of a hash of the task's identifier.
        now: Current time.

    Returns:
        The sample; `None` for tasks that say nothing about the needs of
        their tool: those that were stopped, or that the backend failed.
    """
    state = getattr(event, "state", None)
    executors, whole = _executors(getattr(event, "measured", None))
    out_of_memory = any(number(e.get("oom_kills")) for e in executors)
    if state not in (COMPLETED, FAILED):
        return None
    resources = getattr(event, "resources", None)
    cpu_cores = requested(resources, "cpu_cores", MAX_CORES)
    end = getattr(event, "end_time", None)
    if not isinstance(end, datetime) or end.tzinfo is None or end > now:
        end = now
    return Sample(
        task=task,
        end=round(end.timestamp(), 3),
        completed=state == COMPLETED,
        run_seconds=number(getattr(event, "run_seconds", None), MAX_RUN_SECONDS),
        cpu_cores=cpu_cores,
        ram_gb=requested(resources, "ram_gb", MAX_RAM_GB),
        cores_used=_cores_used(executors, cpu_cores) if whole else None,
        ram_peak_gb=_ram_peak(executors) if whole else None,
        out_of_memory=out_of_memory,
    )


def _read(
    store: Store, key: str, retention: float, now: datetime
) -> tuple[float | None, list[Sample] | None]:
    """Read the entry of a tool.

    Args:
        store: The plugin's store.
        key: Key of the entry.
        retention: Seconds for which samples count, from the task's end.
        now: Current time.

    Returns:
        When the entry last counted towards the owner's limit (`None` if
        unknown), and its samples (cf. `read_samples()`).

    Raises:
        foca.plugins.StoreError: The store failed.
    """
    stored = store.get(key)
    if stored is None:
        return None, None
    entry = stored if isinstance(stored, Mapping) else {}
    values = entry.get("samples")
    samples = map(Sample.load, values if isinstance(values, list) else [])
    oldest = now.timestamp() - min(retention, store.max_ttl)
    return number(entry.get("since"), now.timestamp()), [
        s for s in samples if s is not None and s.end > oldest
    ]


def read_samples(
    store: Store,
    key: str,
    retention: float,
    now: datetime,
    *,
    limit: int = MAX_SAMPLES,
) -> list[Sample] | None:
    """Read the samples of a tool.

    Args:
        store: The plugin's store.
        key: Key of the entry.
        retention: Seconds for which samples count, from the task's end.
        now: Current time.
        limit: Most samples, without suspects (cf. `_trim()`); may be less
            than when they were stored.

    Returns:
        Samples that still count; `None` if the store has no entry.

    Raises:
        foca.plugins.StoreError: The store failed.
    """
    samples = _read(store, key, retention, now)[1]
    return None if samples is None else _trim(samples, limit)


def find_suspects(samples: Sequence[Sample]) -> list[Sample]:
    """Get the failed tasks that may have lacked memory (cf. `_trim()`).

    Args:
        samples: Samples of a tool.

    Returns:
        Those that failed for an unknown reason with less memory than all
        completed ones had.
    """
    enough = min(
        (s.ram_gb for s in samples if s.completed and s.ram_gb is not None),
        default=math.inf,
    )
    return [
        s
        for s in samples
        if s.unexplained and s.ram_gb is not None and s.ram_gb < enough
    ]


def _trim(samples: Sequence[Sample], limit: int) -> list[Sample]:
    """Get the samples of a tool that are worth keeping.

    Where a lack of memory also ends what measures it (e.g., under
    Kubernetes' defaults), such a task looks like any other that failed. So
    those that had less memory than all completed ones are suspects; where
    the tool completed with the same or less, the reason was another one.
    Suspects of several amounts of memory are kept, as a later task may
    complete with less than some of them had. Tasks whose memory ran out become
    suspects once they are no longer among the last ones.

    Of all failed tasks, the one with the largest memory peak and the one that
    used the most cores are kept, too: whatever they failed for, the tool may
    need as much. They may be no suspects, or not yet: the completed task that
    shows that less memory is enough may be forgotten before them.

    Args:
        samples: Samples of a tool, by the end of their tasks.
        limit: Most samples, without suspects.

    Returns:
        Of the samples that aren't `unexplained`, the last ones; and the last
        suspect of each of the largest `MAX_SUSPECTS` amounts of memory; and
        the failed ones with the largest memory peak and the most cores used.
    """
    last = {s.task for s in [s for s in samples if not s.unexplained][-limit:]}
    samples = [
        s if s.task in last else replace(s, out_of_memory=False)
        for s in samples
        if s.task in last or not s.completed
    ]
    suspects = {s.ram_gb or 0: s for s in find_suspects(samples)}
    last_suspects = [suspects[ram_gb] for ram_gb in sorted(suspects)[-MAX_SUSPECTS:]]
    kept = last | {s.task for s in last_suspects}
    for name in ("ram_peak_gb", "cores_used"):
        measured = [
            s for s in samples if s.unexplained and getattr(s, name) is not None
        ]
        if measured:
            kept.add(max(measured, key=attrgetter(name, "end")).task)
    return [s for s in samples if s.task in kept]


def add_sample(
    store: Store,
    key: str,
    sample: Sample,
    *,
    budget: str,
    max_keys: int,
    limit: int,
    retention: float,
    now: datetime,
) -> bool:
    """Add a sample to those of its tool, once per task.

    Args:
        store: The plugin's store.
        key: Key of the entry.
        sample: Sample.
        budget: Key of the counter of the owner's entries.
        max_keys: Most entries that the owner may have counted within
            `retention`. An entry counts when it is added, and again with the
            first sample after each `retention`: each sample extends it, so
            entries in use would else add up without limit.
        limit: Most samples that are kept, next to the suspects (cf.
            `_trim()`): those of the tasks that ended last, in whatever order
            their events come.
        retention: Seconds for which samples are kept, from the task's end.
        now: Current time.

    Returns:
        Whether the sample is, or was already, taken into account; `False`
        if it says nothing (cf. `_trim()`), if its task ended before all
        that are kept, or longer than `retention` ago, or if the owner may
        have no more entries.

    Raises:
        foca.plugins.StoreError: The store failed.
        ValueError: The entry is larger than the store allows.
    """
    window = min(retention, store.max_ttl)
    if sample.end <= now.timestamp() - window:
        return False
    since, known = _read(store, key, retention, now)
    samples = known or []
    if any(s.task == sample.task for s in samples):
        return True
    samples = _trim(sorted([*samples, sample], key=lambda s: s.end), limit)
    if all(s.task != sample.task for s in samples):
        return False
    if since is None or now.timestamp() - since >= window:
        if store.increment(budget, ttl=retention, limit=max_keys) is None:
            return False
        since = int(now.timestamp())
    entry = {"since": since, "samples": [s.dump() for s in samples]}
    # gone once the newest sample no longer counts
    store.set(key, entry, ttl=samples[-1].end + window - now.timestamp())
    return True
