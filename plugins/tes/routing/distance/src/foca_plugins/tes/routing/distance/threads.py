"""Work in daemon threads, bounded in number, shared by concurrent callers.

Name resolution (:py:class:`~foca_plugins.tes.routing.distance.geo.Resolver`)
and the sizes of inputs
(:py:class:`~foca_plugins.tes.routing.distance.sizes.SizeProbe`) block on
servers that clients choose, and can't always be interrupted. So each piece
of work runs in a daemon thread, which callers abandon at their deadline;
a process runs at most a fixed number of them at a time, and work for the
same key runs once at a time, its callers sharing the result.
"""

from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
import threading
from typing import Generic, TypeVar

K = TypeVar("K", bound=Hashable)
R = TypeVar("R")


@dataclass
class Job(Generic[K, R]):
    """Work for one key, in a thread of its own.

    Attributes:
        key: Key of the work.
        done: Set when the work is over (also if its thread didn't start).
        result: Result, once done; `None` if the work failed or its thread
            didn't start.
    """

    key: K
    done: threading.Event = field(default_factory=threading.Event)
    result: R | None = None


class BoundedThreads(Generic[K, R]):
    """Runs work in daemon threads, at most `threads` at a time, once per key.

    Attributes:
        name: Name of the threads.
    """

    def __init__(self, threads: int, name: str) -> None:
        """Create the pool.

        Args:
            threads: Maximum number of threads at a time.
            name: Name of the threads.
        """
        self.name = name
        self._slots = threading.BoundedSemaphore(threads)
        self._lock = threading.Lock()
        self._jobs: dict[K, Job[K, R]] = {}

    def start(
        self, key: K, work: Callable[[], R], *, may_start: bool = True
    ) -> tuple[Job[K, R] | None, bool]:
        """Get the running work of a key, or start it in a thread.

        Args:
            key: Key of the work.
            work: Work, if it has to be started; it should not raise (its
                errors are left to the thread's exception hook).
            may_start: Whether work may be started.

        Returns:
            The job (`None` if none runs and none was started, e.g., as all
            threads are busy), and whether it was started.
        """
        with self._lock:
            job = self._jobs.get(key)
            if job is not None:
                return job, False
            if not may_start or not self._slots.acquire(blocking=False):
                return None, False
            job = self._jobs[key] = Job(key)
        try:
            threading.Thread(
                target=self._run, args=(job, work), name=self.name, daemon=True
            ).start()
        except RuntimeError:  # no more threads
            self._release(key)
            job.done.set()  # wake callers that share the job: no result
            return None, False
        return job, True

    def _run(self, job: Job[K, R], work: Callable[[], R]) -> None:
        """Do the work of a job (in its thread), then free its slot.

        Args:
            job: Job.
            work: Work.
        """
        try:
            job.result = work()
        finally:
            self._release(job.key)
            job.done.set()

    def _release(self, key: K) -> None:
        """Forget the job of a key and free its thread slot.

        Args:
            key: Key.
        """
        with self._lock:
            del self._jobs[key]
            self._slots.release()
