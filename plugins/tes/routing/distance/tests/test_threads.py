"""Tests of the bounded daemon threads (`threads.BoundedThreads`)."""

import threading
from typing import Any

import pytest

from foca_plugins.tes.routing.distance.threads import BoundedThreads, Job


def test_runs_work_and_frees_its_slot() -> None:
    """Work runs in a thread; its result is set; the slot is free again."""
    pool: BoundedThreads[str, int] = BoundedThreads(1, "test")
    job, new = pool.start("a", lambda: 1)
    assert new
    assert job is not None
    assert job.done.wait(5)
    assert job.result == 1
    other, new = pool.start("b", lambda: 2)
    assert new
    assert other is not None
    assert other.done.wait(5)


def test_callers_share_running_work() -> None:
    """Work of a running key is shared, not started again."""
    release = threading.Event()
    pool: BoundedThreads[str, int] = BoundedThreads(4, "test")

    def work() -> int:
        """Wait for the release.

        Returns:
            1.
        """
        release.wait(5)
        return 1

    job, new = pool.start("a", work)
    shared, again = pool.start("a", lambda: 2)
    release.set()
    assert new
    assert not again
    assert shared is job
    assert job is not None
    assert job.done.wait(5)
    assert job.result == 1


def test_bounds_threads_and_may_start() -> None:
    """No work starts beyond the slots, or if it may not start."""
    release = threading.Event()
    pool: BoundedThreads[str, bool] = BoundedThreads(1, "test")
    job, _ = pool.start("a", lambda: release.wait(5))
    try:
        assert pool.start("b", lambda: True) == (None, False)
    finally:
        release.set()
    assert job is not None
    assert job.done.wait(5)
    assert pool.start("c", lambda: True, may_start=False) == (None, False)


def test_wakes_callers_if_no_thread_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Callers that share a job whose thread didn't start don't wait for it.

    Args:
        monkeypatch: Pytest fixture.
    """
    pool: BoundedThreads[str, int] = BoundedThreads(1, "test")
    shared: list[Job[str, int] | None] = []

    def refuse(self: threading.Thread) -> None:
        """Let a concurrent caller get the job, then refuse to start.

        Args:
            self: Thread.

        Raises:
            RuntimeError: Always.
        """
        job, new = pool.start("a", lambda: 2)
        assert not new
        shared.append(job)
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        assert pool.start("a", lambda: 1) == (None, False)
    (job,) = shared
    assert job is not None
    assert job.done.is_set()
    assert job.result is None
    # the slot was freed
    job, new = pool.start("a", lambda: 3)
    assert new
    assert job is not None
    assert job.done.wait(5)


def test_failing_work_frees_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Work that raises leaves no result; its slot is freed.

    Args:
        monkeypatch: Pytest fixture.
    """
    errors: list[Any] = []
    reported = threading.Event()

    def hook(args: Any) -> None:
        """Note an exception of a thread.

        Args:
            args: Exception of the thread.
        """
        errors.append(args)
        reported.set()

    monkeypatch.setattr(threading, "excepthook", hook)
    pool: BoundedThreads[str, int] = BoundedThreads(1, "test")

    def fail() -> int:
        """Fail.

        Raises:
            ValueError: Always.
        """
        raise ValueError("boom")

    job, _ = pool.start("a", fail)
    assert job is not None
    assert job.done.wait(5)
    assert job.result is None
    other, new = pool.start("b", lambda: 1)
    assert new
    assert other is not None
    assert other.done.wait(5)
    assert reported.wait(5)
    assert len(errors) == 1
