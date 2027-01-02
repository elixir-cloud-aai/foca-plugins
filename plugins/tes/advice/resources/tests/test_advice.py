"""Tests of the rules of the advice (`advice.py`)."""

from typing import Any

import pytest

from foca_plugins.tes.advice.resources.advice import Advice, advise
from foca_plugins.tes.advice.resources.stats import Sample

NONE = Advice()
WITHHELD = Advice(withheld=True)


def make_samples(count: int = 5, **fields: Any) -> list[Sample]:
    """Build samples of completed tasks that requested 8 cores and 16 GB.

    Args:
        count: Number of samples.
        fields: Fields that differ.

    Returns:
        Samples.
    """
    values: dict[str, Any] = {"cpu_cores": 8.0, "ram_gb": 16.0, "run_seconds": 100.0}
    return [Sample(task=str(i), end=i, **(values | fields)) for i in range(count)]


def get_advice(
    samples: list[Sample], cpu_cores: float | None = 8, ram_gb: float | None = 16
) -> Advice:
    """Get advice with the default settings.

    Args:
        samples: Samples.
        cpu_cores: Requested cores.
        ram_gb: Requested memory.

    Returns:
        Advice.
    """
    return advise(
        samples, cpu_cores=cpu_cores, ram_gb=ram_gb, min_samples=5, headroom=1.25
    )


def test_no_samples_no_advice() -> None:
    """Without samples, or without requests, there is no advice."""
    assert get_advice([]) == NONE
    samples = make_samples(cores_used=1.0, ram_peak_gb=1.0)
    assert get_advice(samples, cpu_cores=None, ram_gb=None) == NONE


@pytest.mark.parametrize(
    ("used", "requested", "expected"),
    [
        (1.5, 8, 2),
        (1.6, 8, 2),  # 1.6 * 1.25 is 2, whatever the rounding errors
        (1.7, 8, 3),
        (0.01, 8, 1),
        (1.5, 3, 2),
        (1.5, 2, None),  # no whole core less
        (8.8, 8, None),
        (0.1, 1, None),
    ],
)
def test_cores_from_usage(used: float, requested: float, expected: int | None) -> None:
    """Advised are the cores used with headroom, if at least one is saved.

    Args:
        used: Cores used.
        requested: Requested cores.
        expected: Advised cores.
    """
    advice = get_advice(make_samples(cores_used=used), cpu_cores=requested)
    assert advice.cpu_cores == expected
    assert advice.cpu_basis == (None if expected is None else "usage")


@pytest.mark.parametrize("count", [4, 19, 34])
@pytest.mark.parametrize("oldest", [True, False])
@pytest.mark.parametrize(
    "fields",
    [
        {},
        # tasks that say nothing about lower requests still show what was used
        {"cpu_cores": 7.0},
        {"cpu_cores": None},
        # as stored of failed tasks that say nothing else (cf. `_trim()`)
        {"completed": False, "ram_gb": None},
    ],
)
def test_advice_covers_the_largest_need(
    count: int, oldest: bool, fields: dict[str, Any]
) -> None:
    """One task that used more raises the advice, however many used less.

    Args:
        count: Number of tasks that used less.
        oldest: Whether the large task is the oldest known one.
        fields: Fields of the large task that differ.
    """
    low = make_samples(max(count, 5), cores_used=1.0, ram_peak_gb=0.2, ram_gb=32.0)
    values: dict[str, Any] = {"cores_used": 4.0, "ram_peak_gb": 12.0, "ram_gb": 32.0}
    high = make_samples(1, **(values | fields))
    assert get_advice(low, ram_gb=32) == Advice(
        cpu_cores=2, cpu_basis="usage", ram_gb=0.5, ram_basis="usage"
    )
    samples = high + low if oldest else low + high
    assert get_advice(samples, ram_gb=32) == Advice(
        cpu_cores=5, cpu_basis="usage", ram_gb=15.0, ram_basis="usage"
    )


def test_too_few_samples_give_no_advice() -> None:
    """Four samples with usage aren't enough, whatever other samples there are."""
    samples = make_samples(4, cores_used=1.0, ram_peak_gb=1.0) + make_samples(5)
    assert get_advice(samples) == NONE


def test_usage_with_fewer_cores_says_nothing_about_more() -> None:
    """Tasks that had fewer cores couldn't use more: they don't count."""
    samples = make_samples(cpu_cores=2.0, cores_used=2.0, ram_peak_gb=1.0)
    assert get_advice(samples) == NONE
    unknown = make_samples(cpu_cores=None, ram_peak_gb=1.0)
    assert get_advice(unknown) == NONE
    # if the request names no cores, all count
    assert get_advice(samples, cpu_cores=None).ram_gb == 1.5


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(200.0, None), (125.0, None), (124.0, 2), (100.0, 2), (50.0, 2)],
)
def test_cores_from_run_times(seconds: float, expected: int | None) -> None:
    """Fewer cores are advised if more of them saved less than a fifth.

    Args:
        seconds: Run time with 2 cores; it was 100 with 8.
        expected: Advised cores.
    """
    samples = make_samples() + make_samples(cpu_cores=2.0, run_seconds=seconds)
    advice = get_advice(samples)
    assert advice.cpu_cores == expected
    assert advice.cpu_basis == (None if expected is None else "run_times")
    # no run times are known for 6 cores, and none for fewer than 2
    assert get_advice(samples, cpu_cores=6) == NONE
    assert get_advice(samples, cpu_cores=2) == NONE


def test_run_times_do_not_outweigh_measured_cores() -> None:
    """Fewer cores than a task is known to have used aren't advised."""
    samples = make_samples() + make_samples(cpu_cores=2.0)
    samples += make_samples(cpu_cores=4.0)
    for used, expected in [(2.0, 2), (3.9, 4), (6.0, None)]:
        measured = make_samples(1, cores_used=used)
        assert get_advice(samples + measured).cpu_cores == expected
    # a task that used all that it had doesn't rule its own number out
    full = make_samples(1, cpu_cores=2.0, cores_used=2.2)
    assert get_advice(samples + full).cpu_cores == 2


def test_run_times_need_enough_samples_each() -> None:
    """Each number of cores needs enough samples with a run time."""
    assert get_advice(make_samples() + make_samples(4, cpu_cores=2.0)) == NONE
    untimed = make_samples(cpu_cores=2.0, run_seconds=None)
    assert get_advice(make_samples() + untimed) == NONE


def test_usage_comes_before_run_times() -> None:
    """Measured usage decides if there is enough of it."""
    samples = make_samples(cores_used=7.5) + make_samples(cpu_cores=2.0)
    assert get_advice(samples) == NONE


@pytest.mark.parametrize(
    ("peak", "requested", "expected"),
    [
        (3.0, 16, 4.0),
        (3.3, 16, 4.5),
        (0.1, 2, 0.5),
        (3.0, 6, 4.0),
        (3.0, 5.9, None),  # less than 1.5 times as much
        (0.1, 1.4, None),  # less than 1 GB more
        (16.0, 16, None),
    ],
)
def test_less_memory(peak: float, requested: float, expected: float | None) -> None:
    """Less memory is advised only if the request is clearly too large.

    Args:
        peak: Memory peak.
        requested: Requested memory.
        expected: Advised memory.
    """
    advice = get_advice(make_samples(ram_peak_gb=peak), ram_gb=requested)
    assert advice.ram_gb == expected
    assert advice.ram_basis == (None if expected is None else "usage")


@pytest.mark.parametrize(
    ("fields", "requested", "expected"),
    [
        ({"ram_gb": 4.0}, 4, 8.0),
        ({"ram_gb": 4.0}, 2, 8.0),
        ({"ram_gb": 4.0}, None, 8.0),
        ({"ram_gb": 4.0, "ram_peak_gb": 10.0}, 4, 12.5),
        ({"ram_gb": None, "ram_peak_gb": 4.0}, None, 5.0),
        ({"ram_gb": None}, 4, None),
        # more than requested was used, and wasn't enough
        ({"ram_gb": 4.0, "ram_peak_gb": 10.0}, 5, 12.5),
        # the owner requests more already: the advice doesn't run away
        ({"ram_gb": 4.0}, 5, None),
    ],
)
def test_more_memory_after_it_ran_out(
    fields: dict[str, Any], requested: float | None, expected: float | None
) -> None:
    """One task whose memory ran out is enough for advice to request more.

    Args:
        fields: Requested memory and peak of the failed task.
        requested: Requested memory of the new task.
        expected: Advised memory.
    """
    failed = make_samples(1, completed=False, out_of_memory=True, **fields)
    advice = get_advice(failed, ram_gb=requested)
    assert advice.ram_gb == expected
    assert advice.ram_basis == (None if expected is None else "out_of_memory")


@pytest.mark.parametrize(
    ("completed", "failed", "expected"),
    [
        # the tool usually runs with 4 GB: one large task says nothing of it
        (19, [64.0], None),
        (5, [64.0], None),
        (4, [64.0], 128.0),
        # memory also ran out with what is requested: that counts, only
        (19, [4.0], 8.0),
        (19, [4.0, 64.0], 8.0),
        (19, [None], None),
    ],
)
def test_more_memory_only_if_the_request_is_not_known_to_work(
    completed: int, failed: list[float | None], expected: float | None
) -> None:
    """Enough completed tasks with no more memory outweigh larger ones that failed.

    Args:
        completed: Number of tasks that completed with 4 GB.
        failed: Requested memory of the tasks whose memory ran out.
        expected: Advised memory for a request of 4 GB.
    """
    samples = make_samples(completed, ram_gb=4.0)
    for ram_gb in failed:
        samples += make_samples(1, completed=False, out_of_memory=True, ram_gb=ram_gb)
    assert get_advice(samples, ram_gb=4).ram_gb == expected


def test_one_completed_task_outweighs_a_larger_one_that_failed() -> None:
    """A single completed sample is enough, if the operator says so."""
    samples = make_samples(1, ram_gb=4.0, ram_peak_gb=3.0)
    samples += make_samples(1, completed=False, out_of_memory=True, ram_gb=64.0)
    advice = advise(samples, cpu_cores=8, ram_gb=4, min_samples=1, headroom=1.25)
    assert advice == NONE


@pytest.mark.parametrize("requested", [3.9, 2, None])
def test_memory_known_to_work_counts_for_smaller_requests(
    requested: float | None,
) -> None:
    """A much larger task doesn't drive up requests below what is known to work.

    Args:
        requested: Requested memory.
    """
    samples = make_samples(19, ram_gb=4.0)
    samples += make_samples(1, completed=False, out_of_memory=True, ram_gb=64.0)
    assert get_advice(samples, ram_gb=requested).ram_gb is None
    samples += make_samples(1, completed=False, out_of_memory=True, ram_gb=4.0)
    assert get_advice(samples, ram_gb=requested).ram_gb == 8.0


def test_peak_counts_where_the_request_is_unknown() -> None:
    """A task without requested memory that ran out of it isn't ignored."""
    samples = make_samples(ram_gb=16.0)
    unknown: dict[str, Any] = {"completed": False, "out_of_memory": True}
    samples += make_samples(1, ram_gb=None, ram_peak_gb=12.0, **unknown)
    assert get_advice(samples, ram_gb=8).ram_gb == 15.0
    # nor next to one with a request
    samples += make_samples(1, ram_gb=4.0, **unknown)
    assert get_advice(samples, ram_gb=8).ram_gb == 15.0


def test_more_memory_covers_the_largest_peak() -> None:
    """Advice to request more isn't less than what completed tasks used."""
    failed = make_samples(1, completed=False, out_of_memory=True, ram_gb=1.0)
    samples = make_samples(ram_peak_gb=12.0) + failed
    assert get_advice(samples, ram_gb=1).ram_gb == 15.0
    # but a larger task that failed, too, says nothing of such requests
    large = {"out_of_memory": True, "ram_gb": 64.0, "ram_peak_gb": 64.0}
    samples += make_samples(1, completed=False, **large)
    assert get_advice(samples, ram_gb=1).ram_gb == 15.0


def test_completed_tasks_that_ran_out_of_memory_prove_nothing() -> None:
    """Tasks that completed although memory ran out don't show that it is enough."""
    samples = make_samples(ram_gb=4.0, out_of_memory=True)
    samples += make_samples(1, completed=False, out_of_memory=True, ram_gb=8.0)
    assert get_advice(samples, ram_gb=4).ram_gb == 16.0


def test_no_less_memory_after_it_ran_out() -> None:
    """Less memory isn't advised while a task that ran out is among the samples."""
    samples = make_samples(ram_peak_gb=1.0)
    assert get_advice(samples).ram_gb == 1.5
    failed = make_samples(1, completed=False, out_of_memory=True, ram_gb=1.0)
    assert get_advice(samples + failed) == WITHHELD


def test_no_memory_with_which_a_task_failed() -> None:
    """Advice isn't repeated after a task with so little memory failed."""
    samples = make_samples(ram_peak_gb=1.0)
    for ram_gb, expected in [(1.0, 1.5), (1.5, None), (None, 1.5)]:
        failed = make_samples(1, completed=False, ram_gb=ram_gb)
        advice = get_advice(samples + failed)
        assert advice.ram_gb == expected
        assert advice.withheld is (expected is None)


def test_more_memory_is_not_an_amount_that_failed() -> None:
    """Advice to request more isn't given if a task failed with that much."""
    samples = make_samples(1, completed=False, out_of_memory=True, ram_gb=1.0)
    for ram_gb, expected in [(1.5, 2.0), (2.0, None), (16.0, None)]:
        failed = make_samples(1, completed=False, ram_gb=ram_gb)
        advice = get_advice(samples + failed, ram_gb=1)
        assert advice.ram_gb == expected
        assert advice.withheld is (expected is None)


def test_failed_tasks_do_not_count_as_samples() -> None:
    """Usage and run times of failed tasks don't lead to lower requests."""
    failed = make_samples(
        completed=False, out_of_memory=True, cores_used=1.0, ram_gb=None
    )
    assert get_advice(failed) == WITHHELD


@pytest.mark.parametrize(
    ("fields", "requested", "withheld"),
    [
        # a task failed with as much, for an unknown reason
        ({"ram_gb": 4.0}, 4, True),
        ({"ram_gb": 4.0}, 2, True),
        ({"ram_gb": 4.0}, 5, False),
        ({"ram_gb": 4.0}, None, False),
        ({"ram_gb": None}, 4, False),
        # memory ran out, but nobody knows how much there was
        ({"ram_gb": None, "out_of_memory": True}, 4, True),
        # the request is above what wasn't enough
        ({"ram_gb": 4.0, "out_of_memory": True}, 5, False),
    ],
)
def test_advice_says_if_it_is_withheld(
    fields: dict[str, Any], requested: float | None, withheld: bool
) -> None:
    """Without advice on memory, a failed task may still cast doubt on the request.

    Args:
        fields: Fields of the failed task.
        requested: Requested memory of the new task.
        withheld: Whether the advice is withheld because of the failed task.
    """
    failed = make_samples(1, completed=False, **fields)
    assert get_advice(failed, ram_gb=requested) == Advice(withheld=withheld)
