"""Sizes of task inputs, from `HEAD` requests bounded in time and threads.

:py:class:`SizeProbe` asks the servers of `http(s)` inputs for their sizes
(`Content-Length` of a `HEAD` response), through the call's guarded HTTP
client (`ctx.http`: public addresses only, no redirects, the call's
deadline). The URLs come from clients, so slow or hostile servers must not
tie up the gateway: requests run in daemon threads, which callers abandon
at their deadline, at most a fixed number per process and per call, as
host names are resolved (cf.
:py:class:`~foca_plugins.tes.routing.distance.geo.Resolver`).
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import re
import threading
import time
from urllib.parse import urlsplit

from foca.utils.http import GuardedClient, HttpResponse

from foca_plugins.tes.routing.distance.cache import TtlCache

MAX_SIZE = 2**53 - 1
"""Largest size taken (larger ones are no exact I-JSON integers)."""

SIZE_SCHEMES = frozenset({"http", "https"})
"""Schemes of URLs whose sizes are asked for."""

_LENGTH = re.compile(r"[0-9]{1,16}")


def content_length(response: HttpResponse) -> int | None:
    """Get the size of an input from the response to a `HEAD` request.

    Args:
        response: Response.

    Returns:
        The `Content-Length` of a `200` response, if it is one plain
        decimal number up to `MAX_SIZE`; otherwise `None` (e.g., redirects,
        errors, missing, repeated or invalid headers).
    """
    if response.status != 200:
        return None
    value = response.headers.get("content-length", "")
    if not _LENGTH.fullmatch(value):
        return None
    size = int(value)
    return size if size <= MAX_SIZE else None


def _scheme(url: str) -> str:
    """Get the scheme of a URL.

    Args:
        url: URL.

    Returns:
        Scheme, lowercase; empty if the URL has none or is invalid.
    """
    try:
        return urlsplit(url).scheme.lower()
    except ValueError:
        return ""


@dataclass
class _Probe:
    """`HEAD` request for the size of one input, in a thread of its own.

    Attributes:
        url: URL of the input.
        http: Client of the request.
        done: Set when the request is over.
        size: Size, once done, if known.
    """

    url: str
    http: GuardedClient
    done: threading.Event = field(default_factory=threading.Event)
    size: int | None = None


class SizeProbe:
    """Asks for the sizes of inputs, bounded in time and threads.

    Each `HEAD` request runs in a daemon thread, which callers abandon at
    their deadline (the request itself ends by the deadline of its client,
    the call's). A process runs at most `threads` requests at a time, and
    one call starts at most `per_call`; further inputs stay without size in
    that call. Answers (sizes, and responses without size) are cached for
    `ttl`, by URL, in the memory of the process; errors are not.

    Attributes:
        ttl: Seconds to keep answers.
        per_call: Maximum number of requests that one call starts; `None`
            for no limit but `threads`.
        cache: Sizes by URL; `None` for answers without size.
    """

    def __init__(
        self,
        threads: int,
        ttl: float,
        cache_size: int,
        *,
        per_call: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the probe.

        Args:
            threads: Maximum number of requests at a time.
            ttl: Seconds to keep answers; 0 keeps none.
            cache_size: Maximum number of cached URLs; 0 caches none.
            per_call: Maximum number of requests that one call starts.
            clock: Clock of the cache, for tests.
        """
        self.ttl = ttl
        self.per_call = per_call
        self.cache: TtlCache[str, int | None] = TtlCache(cache_size, clock)
        self._slots = threading.BoundedSemaphore(threads)

    def measure(
        self, urls: Iterable[str], http: GuardedClient, deadline: float
    ) -> dict[str, int]:
        """Get the sizes of inputs, asking their servers in parallel.

        Args:
            urls: URLs of the inputs; only `http` and `https` URLs are
                asked for (as far as `http` allows them).
            http: Client of the requests, e.g., `ctx.http`.
            deadline: Deadline, in `time.monotonic()` seconds; no request
                starts after it, and none is waited for beyond it.

        Returns:
            Sizes of the URLs that were cached or answered in time with a
            size; other URLs are left out.
        """
        sizes: dict[str, int] = {}
        probes: list[_Probe] = []
        for url in dict.fromkeys(urls):
            cached, size = self.cache.get(url)
            if cached:
                if size is not None:
                    sizes[url] = size
                continue
            if (
                _scheme(url) not in SIZE_SCHEMES
                or time.monotonic() >= deadline
                or (self.per_call is not None and len(probes) >= self.per_call)
            ):
                continue
            probe = self._start(url, http)
            if probe is not None:
                probes.append(probe)
        for probe in probes:
            if probe.done.wait(max(deadline - time.monotonic(), 0)) and (
                probe.size is not None
            ):
                sizes[probe.url] = probe.size
        return sizes

    def _start(self, url: str, http: GuardedClient) -> _Probe | None:
        """Start a request, if a thread slot is free.

        Args:
            url: URL of the input.
            http: Client of the request.

        Returns:
            The running request; `None` if none was started.
        """
        if not self._slots.acquire(blocking=False):
            return None
        probe = _Probe(url, http)
        try:
            threading.Thread(
                target=self._run, args=(probe,), name="distance-size", daemon=True
            ).start()
        except RuntimeError:  # no more threads
            self._slots.release()
            return None
        return probe

    def _run(self, probe: _Probe) -> None:
        """Ask for the size of an input and cache the answer (in its thread).

        Args:
            probe: Request.
        """
        try:
            response = probe.http.request("HEAD", probe.url)
        except Exception:  # whatever fails, the input is without size
            return
        else:
            probe.size = content_length(response)
            self.cache.put(probe.url, probe.size, self.ttl)
        finally:
            self._slots.release()
            probe.done.set()
