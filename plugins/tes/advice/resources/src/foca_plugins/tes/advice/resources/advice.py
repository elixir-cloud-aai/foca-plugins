"""Rules of the right-sizing advice: from samples to cores and memory.

Independent of the gateway's API: a plugin of another API can copy this
module (cf. :py:mod:`stats`). All samples given to the rules must be of the
same tool and of the one user that gets the advice.
"""

from collections.abc import Sequence
from dataclasses import dataclass
import math
from statistics import median

from foca_plugins.tes.advice.resources.stats import Sample

PERCENTILE = 0.95
"""Share of the samples whose need the advice covers."""

MIN_SPEEDUP = 0.2
"""Share of the run time that more cores must save to be worth it."""

RAM_STEP_GB = 0.5
"""Step of advised memory, in GB."""

RAM_RATIO = 1.5
"""Least ratio of requested to advised memory for advice to request less."""

RAM_DIFFERENCE_GB = 1.0
"""Least difference between them, in GB."""


@dataclass(frozen=True, kw_only=True)
class Advice:
    """Advice on the resources of a task.

    Attributes:
        cpu_cores: Advised cores, if other than requested.
        cpu_basis: What they come from: `usage` (measured) or `run_times`
            (run times with different numbers of cores).
        ram_gb: Advised memory in GB, if other than requested.
        ram_basis: What it comes from: `usage` (measured) or
            `out_of_memory` (an earlier task ran out of it).
    """

    cpu_cores: int | None = None
    cpu_basis: str | None = None
    ram_gb: float | None = None
    ram_basis: str | None = None


def _percentile(values: Sequence[float]) -> float:
    """Get the percentile of values that the advice covers (nearest rank).

    Args:
        values: Values, at least one.

    Returns:
        The smallest value that `PERCENTILE` of the values don't exceed.
    """
    return sorted(values)[math.ceil(PERCENTILE * len(values)) - 1]


def _ceil(value: float, step: float = 1.0) -> float:
    """Round up to a step.

    Args:
        value: Value.
        step: Step.

    Returns:
        The next multiple of the step; rounding errors of floating-point
        numbers don't count as more.
    """
    return math.ceil(round(value / step, 6)) * step


def _comparable(samples: Sequence[Sample], cores: float | None) -> list[Sample]:
    """Get the samples that say what a request with these cores needs.

    Args:
        samples: Samples of tasks that completed.
        cores: Requested cores, if any.

    Returns:
        Those that had at least as many cores: a task can't use more than it
        gets, and may need less memory with fewer of them; all if the
        request names none.
    """
    if cores is None:
        return list(samples)
    return [s for s in samples if s.cpu_cores is not None and s.cpu_cores >= cores]


def _cores_by_usage(
    samples: Sequence[Sample], cores: float, min_samples: int, headroom: float
) -> int | None:
    """Get the cores that a tool needs, from those that it used.

    Args:
        samples: Comparable samples of tasks that completed.
        cores: Requested cores.
        min_samples: Fewest samples with usage.
        headroom: Factor on top of what was used.

    Returns:
        Cores, at most those requested; `None` with too few samples.
    """
    used = [s.cores_used for s in samples if s.cores_used is not None]
    if len(used) < min_samples:
        return None
    return int(min(max(1.0, _ceil(_percentile(used) * headroom)), cores))


def _cores_by_run_time(
    samples: Sequence[Sample], cores: float, min_samples: int
) -> int | None:
    """Get the fewest cores with which a tool was about as fast.

    Args:
        samples: Samples of tasks that completed.
        cores: Requested cores.
        min_samples: Fewest samples per number of cores.

    Returns:
        Cores, fewer than requested, with which the median run time was
        less than `MIN_SPEEDUP` longer, as a share of the longer one; `None`
        if no such number is known.
    """
    groups: dict[float, list[float]] = {}
    for sample in samples:
        if sample.cpu_cores is not None and sample.run_seconds is not None:
            groups.setdefault(sample.cpu_cores, []).append(sample.run_seconds)
    times = {n: median(g) for n, g in groups.items() if len(g) >= min_samples}
    if cores not in times:
        return None
    for fewer in sorted(times):
        if fewer < cores and times[cores] > (1 - MIN_SPEEDUP) * times[fewer]:
            return int(_ceil(fewer))
    return None


def _failures(
    samples: Sequence[Sample], ram: float | None, min_samples: int
) -> list[Sample]:
    """Get the tasks whose memory ran out that matter for a request.

    Args:
        samples: Samples.
        ram: Requested memory in GB, if any.
        min_samples: Fewest completed tasks that show that memory is enough.

    Returns:
        Those with no more memory than is known to be enough, or than is
        requested, if that is more: a larger task (e.g., another step that
        counts as the same tool) says nothing about such requests. All if no
        memory is known to be enough.
    """
    failed = [s for s in samples if s.out_of_memory]
    enough = sorted(
        s.ram_gb
        for s in samples
        if s.completed and not s.out_of_memory and s.ram_gb is not None
    )
    if len(enough) < min_samples:
        return failed
    most = max(enough[min_samples - 1], ram or 0)
    return [s for s in failed if s.ram_gb is not None and s.ram_gb <= most]


def _ram_after_failure(
    samples: Sequence[Sample], ram: float | None, headroom: float
) -> float | None:
    """Get the memory to request after tasks ran out of it.

    Args:
        samples: Samples of tasks whose memory ran out.
        ram: Requested memory in GB, if any.
        headroom: Factor on top of the peak.

    Returns:
        Twice the most memory that wasn't enough, or its peak with headroom,
        if that is more; `None` if neither is known, or if the request is
        already above what wasn't enough.
    """
    requests = [s.ram_gb for s in samples if s.ram_gb is not None]
    peaks = [s.ram_peak_gb for s in samples if s.ram_peak_gb is not None]
    failed = max(requests or peaks, default=None)
    if failed is None or (ram is not None and ram > failed):
        return None
    needed = max([2 * r for r in requests] + [p * headroom for p in peaks])
    return _ceil(needed, RAM_STEP_GB)


def _ram_by_usage(
    samples: Sequence[Sample], ram: float, min_samples: int, headroom: float
) -> float | None:
    """Get the memory that a tool needs, if it is clearly less than requested.

    Args:
        samples: Comparable samples of tasks that completed.
        ram: Requested memory in GB.
        min_samples: Fewest samples with a memory peak.
        headroom: Factor on top of the peak.

    Returns:
        GB, or `None`.
    """
    peaks = [s.ram_peak_gb for s in samples if s.ram_peak_gb is not None]
    if len(peaks) < min_samples:
        return None
    advised = max(RAM_STEP_GB, _ceil(_percentile(peaks) * headroom, RAM_STEP_GB))
    if ram >= RAM_RATIO * advised and ram - advised >= RAM_DIFFERENCE_GB:
        return advised
    return None


def advise(
    samples: Sequence[Sample],
    *,
    cpu_cores: float | None,
    ram_gb: float | None,
    min_samples: int,
    headroom: float,
) -> Advice:
    """Advise on the resources that a task requests.

    Args:
        samples: Recent samples of the same tool and user.
        cpu_cores: Cores that the task requests, if any.
        ram_gb: Memory that it requests, in GB, if any.
        min_samples: Fewest samples of completed tasks that advice to
            request less needs.
        headroom: Factor on top of what earlier tasks used.

    Returns:
        The advice; without values if the request fits what is known, or too
        little is known.
    """
    completed = [s for s in samples if s.completed]
    comparable = _comparable(completed, cpu_cores)
    cores, cpu_basis = None, "usage"
    if cpu_cores is not None:
        cores = _cores_by_usage(comparable, cpu_cores, min_samples, headroom)
        if cores is None:
            cores = _cores_by_run_time(completed, cpu_cores, min_samples)
            cpu_basis = "run_times"
        if cores is not None and cpu_cores - cores < 1:
            cores = None
    ram, ram_basis = None, "usage"
    if any(s.out_of_memory for s in samples):
        # no advice to request less while such a task is among the recent ones
        failed = _failures(samples, ram_gb, min_samples)
        ram, ram_basis = _ram_after_failure(failed, ram_gb, headroom), "out_of_memory"
    elif ram_gb is not None:
        ram = _ram_by_usage(comparable, ram_gb, min_samples, headroom)
        # a task with as little memory failed, maybe for lack of it
        suspects = [s.ram_gb for s in samples if s.unexplained and s.ram_gb]
        if ram is not None and ram <= max(suspects, default=0):
            ram = None
    return Advice(
        cpu_cores=cores,
        cpu_basis=None if cores is None else cpu_basis,
        ram_gb=ram,
        ram_basis=None if ram is None else ram_basis,
    )
