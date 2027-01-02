"""Tests of the samples and their entries in the store (`stats.py`)."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import math
from typing import Any

from foca.plugins import Store
from foca.plugins.store import MemoryStoreBackend, StoreSettings
import pytest

from foca_plugins.tes.advice.resources.stats import (
    MAX_CORES,
    MAX_RAM_GB,
    MAX_RUN_SECONDS,
    MAX_SAMPLES,
    MAX_SUSPECTS,
    Sample,
    add_sample,
    make_sample,
    number,
    read_samples,
)

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
DAY = 86400.0


@dataclass
class Event:
    """The fields of an event of a proTES version without measured usage.

    Attributes:
        state: Final state.
        resources: Requested resources.
        run_seconds: Run time.
        end_time: End of the task.
    """

    state: Any = "COMPLETE"
    resources: Any = None
    run_seconds: Any = 60.0
    end_time: Any = NOW


@dataclass
class MeasuredEvent(Event):
    """The fields of an event with measured usage.

    Attributes:
        measured: Measured usage.
    """

    measured: Any = None


def executor(**fields: Any) -> dict[str, Any]:
    """Build a measured executor that used 2 cores and 3 GB for 100 seconds.

    Args:
        fields: Fields that differ; `None` leaves one out.

    Returns:
        Executor.
    """
    values = {
        "executor": 1,
        "checked": True,
        "method": "cgroup2",
        "exit_code": 0,
        "wall_seconds": 100.0,
        "cpu_seconds": 200.0,
        "memory_peak_bytes": 3_000_000_000,
        "max_rss_bytes": 2_000_000_000,
        "oom_kills": 0,
    } | fields
    return {name: value for name, value in values.items() if value is not None}


def sample_of(
    *executors: Mapping[str, Any], complete: Any = True, **fields: Any
) -> Sample | None:
    """Make the sample of a task that requested 4 cores and 8 GB.

    Args:
        executors: Measured executors.
        complete: Whether all executors have values.
        fields: Fields of the event that differ.

    Returns:
        Sample.
    """
    values: dict[str, Any] = {
        "resources": {"cpu_cores": 4, "ram_gb": 8},
        "measured": {"source": "task", "complete": complete, "executors": executors},
    } | fields
    return make_sample(MeasuredEvent(**values), "t", NOW)


def test_sample_of_allocation_data_only() -> None:
    """Without the field `measured`, a sample has the requests and the run time."""
    sample = make_sample(Event(resources={"cpu_cores": 4, "ram_gb": 8.0}), "t", NOW)
    assert sample == Sample(
        task="t",
        end=int(NOW.timestamp()),
        run_seconds=60.0,
        cpu_cores=4.0,
        ram_gb=8.0,
    )
    assert sample_of(measured=None) == sample


def test_sample_has_the_largest_usage() -> None:
    """The executor with the most counts; those of under a second don't."""
    sample = sample_of(
        executor(),
        executor(cpu_seconds=300.0, memory_peak_bytes=1_000_000_000),
        executor(wall_seconds=0.1, cpu_seconds=0.4),
    )
    assert sample is not None
    assert (sample.cores_used, sample.ram_peak_gb) == (3.0, 3.0)


def test_cores_used_are_capped() -> None:
    """More cores than requested are believed up to a tenth only."""
    sample = sample_of(executor(cpu_seconds=4000.0))
    assert sample is not None
    assert sample.cores_used == 4.4


@pytest.mark.parametrize(
    "fields",
    [
        {"checked": False},
        {"checked": None},
        {"cpu_seconds": None},
        {"wall_seconds": None},
        {"cpu_seconds": "200"},
    ],
)
def test_cores_need_checked_times_of_all_executors(fields: dict[str, Any]) -> None:
    """An executor without checked times may have used the most cores.

    Args:
        fields: Fields of one executor.
    """
    sample = sample_of(executor(), executor(**fields))
    assert sample is not None
    assert sample.cores_used is None
    assert sample.ram_peak_gb == 3.0


def test_cores_need_a_long_enough_executor() -> None:
    """Executors of under a second alone say nothing about cores."""
    sample = sample_of(executor(wall_seconds=0.5))
    assert sample is not None
    assert sample.cores_used is None


def test_cores_need_requested_cores() -> None:
    """Without requested cores, CPU times have no limit, so they don't count."""
    sample = sample_of(executor(), resources={"ram_gb": 8})
    assert sample is not None
    assert (sample.cpu_cores, sample.cores_used) == (None, None)


def test_memory_needs_peaks_of_all_executors() -> None:
    """The largest process is no substitute for the peak of the cgroup."""
    sample = sample_of(executor(), executor(memory_peak_bytes=None))
    assert sample is not None
    assert sample.ram_peak_gb is None
    assert sample.cores_used == 2.0


@pytest.mark.parametrize("complete", [False, None, 1])
def test_incomplete_usage_does_not_count(complete: Any) -> None:
    """If executors are missing, the largest usage may be missing.

    Args:
        complete: Value of `complete`.
    """
    sample = sample_of(executor(), complete=complete)
    assert sample is not None
    assert (sample.cores_used, sample.ram_peak_gb) == (None, None)


@pytest.mark.parametrize(
    "measured",
    [
        "x",
        {},
        {"complete": True, "executors": "x"},
        {"complete": True, "executors": []},
        {"complete": True, "executors": [executor(), "x"]},
    ],
)
def test_invalid_usage_does_not_count(measured: Any) -> None:
    """Usage of another shape is left out.

    Args:
        measured: Measured usage.
    """
    sample = sample_of(measured=measured)
    assert sample is not None
    assert (sample.cores_used, sample.ram_peak_gb) == (None, None)


@pytest.mark.parametrize("state", ["CANCELED", "PREEMPTED", "SYSTEM_ERROR", None])
def test_other_states_give_no_sample(state: Any) -> None:
    """Tasks that were stopped say nothing about the tool, whatever they used.

    Args:
        state: Final state.
    """
    assert sample_of(executor(oom_kills=1), state=state) is None


def test_exit_code_does_not_tell_that_memory_ran_out() -> None:
    """Exit code 137 alone may have other causes, e.g., a time limit."""
    killed = executor(exit_code=137)
    sample = sample_of(killed, state="EXECUTOR_ERROR")
    assert sample is not None
    assert sample.unexplained
    killed["oom_kills"] = 1
    # also if other executors never ran
    sample = sample_of(killed, state="EXECUTOR_ERROR", complete=False)
    assert sample is not None
    assert (sample.completed, sample.out_of_memory) == (False, True)


def test_completed_task_may_have_run_out_of_memory() -> None:
    """A tool may survive the loss of a process."""
    sample = sample_of(executor(oom_kills=2))
    assert sample is not None
    assert (sample.completed, sample.out_of_memory) == (True, True)


@pytest.mark.parametrize(
    "end",
    [None, "2027-01-01", NOW.replace(tzinfo=None), NOW + timedelta(days=99)],
)
def test_unknown_or_future_end_is_now(end: Any) -> None:
    """A clock of a backend that is ahead doesn't keep samples longer.

    Args:
        end: End of the task.
    """
    sample = sample_of(end_time=end)
    assert sample is not None
    assert sample.end == int(NOW.timestamp())


@pytest.mark.parametrize("resources", [None, {"cpu_cores": 0, "ram_gb": -1}])
def test_missing_requests_are_unknown(resources: Any) -> None:
    """Requests that are missing or no amounts are unknown.

    Args:
        resources: Requested resources.
    """
    sample = sample_of(resources=resources)
    assert sample is not None
    assert (sample.cpu_cores, sample.ram_gb) == (None, None)


@pytest.mark.parametrize(
    "value", [None, "1", True, -1, math.nan, math.inf, 10**400, 101]
)
def test_numbers_that_are_refused(value: Any) -> None:
    """Values that aren't amounts within the limit are unknown.

    Args:
        value: Value.
    """
    assert number(value, 100) is None
    assert number(101) == 101


def make_store(
    max_ttl: float = 30 * DAY, clock: datetime = NOW, **settings: Any
) -> Store:
    """Create a store in memory.

    Args:
        max_ttl: Longest time to live.
        clock: Current time.
        settings: Other settings.

    Returns:
        Store.
    """
    values: dict[str, Any] = {
        "namespace": "test",
        "mode": "shared",
        "backend": MemoryStoreBackend(),
        "max_entry_size": 4096,
        "max_namespace_size": 1024 * 1024,
        "max_ttl": max_ttl,
    } | settings
    return Store(StoreSettings(**values), clock=lambda: clock)


def add(store: Store, name: str, ago: float = 0, **options: Any) -> bool:
    """Add a sample, with at most 3 per entry and 2 entries per owner.

    Args:
        store: Store.
        name: Identifier of the task.
        ago: Seconds since the task ended.
        options: Arguments that differ.

    Returns:
        Whether it counts.
    """
    sample = Sample(task=name, end=NOW.timestamp() - ago)
    values: dict[str, Any] = {
        "key": "k",
        "budget": "b",
        "max_keys": 2,
        "limit": 3,
        "retention": 10 * DAY,
        "now": NOW,
    } | options
    return add_sample(store, values.pop("key"), sample, **values)


def names(store: Store, retention: float = 10 * DAY) -> list[str] | None:
    """Get the tasks of an entry.

    Args:
        store: Store.
        retention: Seconds for which samples count.

    Returns:
        Identifiers, in order.
    """
    samples = read_samples(store, "k", retention, NOW)
    return None if samples is None else [sample.task for sample in samples]


def test_entry_keeps_the_latest_tasks() -> None:
    """The tasks that ended last are kept, whatever the order of the events."""
    store = make_store()
    assert names(store) is None
    for name, ago in [("c", 3), ("a", 1), ("e", 5), ("b", 2), ("d", 4)]:
        # "d" ended before the three that are there
        assert add(store, name, ago) is (name != "d")
    assert names(store) == ["c", "b", "a"]


def test_task_counts_once() -> None:
    """An event that comes again doesn't add a sample."""
    store = make_store()
    assert add(store, "a")
    assert add(store, "a")
    assert names(store) == ["a"]


def test_samples_age_out_one_by_one() -> None:
    """A new sample doesn't keep old ones beyond the retention."""
    store = make_store()
    for name, ago in [("old", 9 * DAY), ("new", DAY)]:
        add(store, name, ago)
    assert names(store) == ["old", "new"]
    assert names(store, retention=5 * DAY) == ["new"]
    add(store, "newer", retention=5 * DAY)
    assert names(store) == ["new", "newer"]
    # the operator's `max_ttl` caps the retention of samples, too
    capped = make_store(max_ttl=5 * DAY)
    assert not add(capped, "old", 9 * DAY)
    assert names(capped) is None


def test_expired_task_takes_no_room() -> None:
    """An event that comes after the retention neither counts nor is stored."""
    store = make_store()
    assert not add(store, "late", 10 * DAY, key="k1")
    assert store.get("k1") is None
    assert add(store, "a", key="k2")
    assert add(store, "b", key="k3")


def test_entry_expires_with_its_newest_sample() -> None:
    """Nothing is kept once no sample counts, even if the event came late."""
    backend = MemoryStoreBackend()
    assert add(make_store(backend=backend), "a", 9 * DAY)
    later = make_store(backend=backend, clock=NOW + timedelta(days=2))
    assert later.get("k") is None


def test_read_applies_the_current_limit() -> None:
    """A lower limit counts at once, not only once a task finishes."""
    store = make_store()
    for name, ago in [("a", 3), ("b", 2), ("c", 1)]:
        add(store, name, ago)
    samples = read_samples(store, "k", 10 * DAY, NOW, limit=2)
    assert samples is not None
    assert [sample.task for sample in samples] == ["b", "c"]


def test_tasks_of_one_second_keep_their_order() -> None:
    """Ends are compared, and kept, with fractions of a second."""
    store = make_store()
    for name, ago in [("d", 0.1), ("c", 0.2), ("b", 0.3), ("a", 0.4)]:
        assert add(store, name, ago) is (name != "a")
    assert names(store) == ["b", "c", "d"]
    event = Event()
    event.end_time = NOW - timedelta(milliseconds=250)
    sample = make_sample(event, "t", NOW)
    assert sample is not None
    assert sample.end == NOW.timestamp() - 0.25


def fail(store: Store, name: str, ram_gb: float | None, **fields: Any) -> bool:
    """Add a sample of a task with this memory.

    Args:
        store: Store.
        name: Identifier of the task.
        ram_gb: Requested memory.
        fields: Fields that differ from those of a failed task.

    Returns:
        Whether it counts.
    """
    values: dict[str, Any] = {"completed": False} | fields
    sample = Sample(task=name, end=int(NOW.timestamp()), ram_gb=ram_gb, **values)
    return add_sample(
        store, "k", sample, budget="b", max_keys=9, limit=9, retention=DAY, now=NOW
    )


def test_failed_tasks_count_if_they_may_have_lacked_memory() -> None:
    """Only those with less memory than all completed ones, and one of them."""
    store = make_store()
    # no entry, which would count for the owner, without anything to keep
    assert not fail(store, "first", None)
    assert names(store) is None
    assert fail(store, "1 GB", 1)
    assert fail(store, "good", 8, completed=True)
    assert names(store) == ["1 GB", "good"]
    assert not fail(store, "other reason", 8)
    assert not fail(store, "unknown", None)
    assert fail(store, "4 GB", 4)
    assert fail(store, "2 GB", 2)
    assert fail(store, "6 GB", 6)
    assert names(store) == ["1 GB", "good", "4 GB", "2 GB", "6 GB"]
    # memory that is known to have run out counts on its own
    assert fail(store, "killed", 8, out_of_memory=True)
    # the tool completes with less: only what failed with even less matters
    assert fail(store, "small", 3, completed=True)
    assert names(store) == ["1 GB", "good", "2 GB", "killed", "small"]


def test_old_task_that_ran_out_of_memory_stays_a_suspect() -> None:
    """Newer tasks don't make one whose memory ran out be forgotten."""
    store = make_store()
    assert fail(store, "killed", 4, out_of_memory=True)
    assert fail(store, "killed, unknown request", None, out_of_memory=True)
    for index in range(9):
        assert fail(store, f"good {index}", 32, completed=True)
    samples = read_samples(store, "k", DAY, NOW)
    assert samples is not None
    assert [s.task for s in samples if not s.completed] == ["killed"]
    # it no longer stands for the last tasks, which would give other advice
    assert samples[0].unexplained


def test_failed_tasks_do_not_push_out_others() -> None:
    """Failed tasks have room of their own, for a few amounts of memory."""
    store = make_store()
    for index in range(9):
        assert fail(store, f"good {index}", 50, completed=True)
    good = [f"good {index}" for index in range(9)]
    for ram_gb in range(1, 9):
        assert fail(store, f"{ram_gb} GB", ram_gb)
    assert not fail(store, "other reason", 50)
    last = [f"{ram_gb} GB" for ram_gb in range(4, 9)]
    assert names(store) == good + last
    # the latest of each amount
    assert fail(store, "again", 4)
    assert names(store) == [*good, *last[1:], "again"]


@pytest.mark.parametrize("order", [(4, 64), (64, 4)])
def test_all_early_failures_are_kept_until_a_task_completes(
    order: tuple[int, int],
) -> None:
    """Which failures matter is known only once a task completed.

    Args:
        order: Memory of the failed tasks.
    """
    store = make_store()
    for ram_gb in order:
        assert fail(store, f"{ram_gb} GB", ram_gb)
    assert names(store) == [f"{ram_gb} GB" for ram_gb in order]
    assert fail(store, "good", 32, completed=True)
    assert names(store) == ["4 GB", "good"]


def test_owner_may_add_limited_entries() -> None:
    """Only new entries count towards the limit of an owner."""
    store = make_store()
    assert add(store, "a", key="k1")
    assert add(store, "b", key="k1")
    assert add(store, "c", key="k2")
    assert not add(store, "d", key="k3")
    assert store.get("k3") is None
    assert add(store, "e", key="k2")
    assert add(store, "f", key="k3", budget="of another owner")


def test_entries_in_use_count_again_in_each_window() -> None:
    """Entries kept by new samples don't add up over the windows of the limit."""
    backend = MemoryStoreBackend()
    alive = []
    for window in range(5):
        now = NOW + timedelta(days=9 * window)
        store = make_store(clock=now, backend=backend)
        for index in range(10):
            sample = Sample(task=f"{window}-{index}", end=int(now.timestamp()))
            add_sample(
                store,
                f"k{index}" if index < 2 else f"k{window}-{index}",
                sample,
                budget="b",
                max_keys=4,
                limit=3,
                retention=10 * DAY,
                now=now,
            )
        keys = [f"k{w}-{i}" for w in range(5) for i in range(10)] + ["k0", "k1"]
        alive.append(sum(store.get(key) is not None for key in keys))
    assert alive[0] == 4
    assert max(alive) <= 3 * 4
    # the oldest entry in use was counted again, so less room was left
    assert alive[-1] <= alive[1]


def test_entry_in_use_needs_room_in_the_next_window() -> None:
    """An entry that lasted for a window is extended only within the limit."""
    backend = MemoryStoreBackend()
    for days, budget, counts in [(0, "b", True), (9, "b", True), (11, "full", False)]:
        now = NOW + timedelta(days=days)
        store = make_store(clock=now, backend=backend)
        store.increment("full", ttl=DAY, limit=1)
        sample = Sample(task=str(days), end=int(now.timestamp()))
        assert counts is add_sample(
            store,
            "k",
            sample,
            budget=budget,
            max_keys=1,
            limit=3,
            retention=10 * DAY,
            now=now,
        )
    samples = read_samples(store, "k", 10 * DAY, now)
    assert samples is not None
    assert [sample.task for sample in samples] == ["9"]


@pytest.mark.parametrize("field", ["ram_peak_gb", "cores_used"])
def test_needs_of_old_tasks_that_ran_out_of_memory_are_kept(field: str) -> None:
    """The largest use counts, also once such a task isn't among the last ones.

    Args:
        field: Value that the old task had the most of.
    """
    used: dict[str, Any] = {field: 30.0}
    old = Sample(task="old", end=NOW.timestamp() - DAY / 2, completed=False)
    old = replace(old, ram_gb=32.0, out_of_memory=True, **used)
    store = make_store()
    samples = [old] + [
        # six failed tasks with less memory, and more completed ones than kept
        Sample(
            task=f"{i}",
            end=NOW.timestamp() - 100 + i,
            completed=i > 5,
            ram_gb=16.0 if i > 5 else 1.0 + i,
            ram_peak_gb=1.0,
            cores_used=1.0,
        )
        for i in range(12)
    ]
    for sample in samples:
        add_sample(
            store,
            "k",
            sample,
            budget="b",
            max_keys=1,
            limit=3,
            retention=DAY,
            now=NOW,
        )
    found = read_samples(store, "k", DAY, NOW, limit=3) or []
    assert max(getattr(s, field) or 0 for s in found) == 30.0


def test_full_entry_fits_into_the_store() -> None:
    """As many samples as allowed, with the longest values, fit an entry."""
    store = make_store()
    end = NOW.timestamp() - 0.001
    full: dict[str, Any] = {
        "end": end,
        "run_seconds": MAX_RUN_SECONDS - 0.001,
        "cpu_cores": MAX_CORES - 0.001,
        "cores_used": MAX_CORES - 1.001,
        "ram_peak_gb": MAX_RAM_GB - 1.001,
    }
    failed: dict[str, Any] = {"completed": False, "ram_gb": MAX_RAM_GB - 0.001} | full
    more: list[dict[str, Any]] = [
        {"cores_used": MAX_CORES - 0.001},
        {"ram_peak_gb": MAX_RAM_GB - 0.001},
    ]
    largest = [
        Sample(task=f"{i:016d}", **(failed | fields))
        for i, fields in enumerate(more, 200)
    ]
    samples = [
        Sample(task=f"{i:016d}", ram_gb=MAX_RAM_GB - 0.001, out_of_memory=True, **full)
        for i in range(MAX_SAMPLES + 1)
    ] + [
        Sample(task=f"{i:016d}", ram_gb=MAX_RAM_GB - i - 0.001, completed=False, **full)
        for i in range(100, 100 + MAX_SUSPECTS + 1)
    ]
    for sample in [*samples, *largest]:
        add_sample(
            store,
            "k",
            sample,
            budget="b",
            max_keys=1,
            limit=MAX_SAMPLES,
            retention=DAY,
            now=NOW,
        )
    found = read_samples(store, "k", DAY, NOW)
    assert found == [*samples[1:-1], *largest]
    assert len(json.dumps(store.get("k"), separators=(",", ":"))) <= 4096


@pytest.mark.parametrize(
    "stored",
    [
        "x",
        3,
        [1],
        {},
        {"since": "x", "samples": "x"},
        {"since": 1e18, "samples": [1, [], ["a", 1, 1]]},
        {"since": 1, "samples": [["a", "1", 1, 1, 1, 1, 1, 1, 0]]},
    ],
)
def test_invalid_entries_are_ignored(stored: Any) -> None:
    """Entries of another shape give no samples, and are replaced.

    Args:
        stored: Stored value.
    """
    store = make_store()
    store.set("k", stored)
    assert names(store) == []
    assert add(store, "a")
    assert names(store) == ["a"]
