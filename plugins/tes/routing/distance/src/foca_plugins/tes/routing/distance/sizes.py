"""Sizes of task inputs, from `HEAD` requests bounded in time and threads.

:py:class:`SizeProbe` asks the servers of `http(s)` inputs for their sizes
(`Content-Length` of a `HEAD` response), through a copy of the call's
guarded HTTP client (`ctx.http`: public addresses only, no redirects) whose
deadline is that of the measurement. The URLs come from clients, so slow or
hostile servers must not tie up the gateway: requests run in daemon threads
(cf. :py:class:`~foca_plugins.tes.routing.distance.threads.BoundedThreads`),
a bounded number per process and per call, one per URL at a time, and end
by the measurement's deadline. Answers are cached by a hash of the URL:
URLs can hold credentials (e.g., presigned query strings).

The guarded client resolves the host of each request once more, in a
thread of FOCA's own. FOCA 0.24.0 bounds these threads
(https://github.com/elixir-cloud-aai/foca/pull/858); with FOCA 0.19 to
0.23, nothing bounds them and they can outlive the request
(https://github.com/elixir-cloud-aai/foca/issues/855). The plugin
therefore asks only for URLs whose hosts its own bounded resolver has just
resolved, so that the system usually answers from its cache; with FOCA
0.19 to 0.23, a name server that answers the plugin's lookup but hangs on
FOCA's can still hold such threads.

The requests go to URLs that clients choose, from the gateway's network
position, and the sizes come back to the task's owner in annotations: a
client can learn whether objects exist, and their sizes, at servers that
trust the gateway's address (for example, by an IP allow list) but not the
client's. Operators turn the measurement on only where no such server is
reachable (see the README).
"""

from collections.abc import Callable, Iterable
import copy
from functools import partial
import hashlib
import re
import time
from urllib.parse import urlsplit

from foca.utils.http import GuardedClient, HttpResponse

from foca_plugins.tes.routing.distance.cache import TtlCache
from foca_plugins.tes.routing.distance.threads import BoundedThreads, Job

MAX_SIZE = 2**53 - 1
"""Largest size taken (larger ones are no exact I-JSON integers)."""

MAX_URL_LENGTH = 8192
"""Longest URL asked for, in UTF-8 bytes; longer ones stay without size."""

SIZE_SCHEMES = frozenset({"http", "https"})
"""Schemes of URLs whose sizes are asked for."""

HEADERS = {"Accept-Encoding": "identity"}
"""Headers of the requests: the sizes of the inputs, not of encodings."""

_LENGTH = re.compile(r"[0-9]{1,16}")


def content_length(response: HttpResponse) -> int | None:
    """Get the size of an input from the response to a `HEAD` request.

    Args:
        response: Response.

    Returns:
        The `Content-Length` of a `200` response without content coding, if
        it is one plain decimal number up to `MAX_SIZE`; otherwise `None`
        (e.g., redirects, errors, encoded bodies, missing, repeated or
        invalid headers).
    """
    if response.status != 200:
        return None
    encoding = response.headers.get("content-encoding", "identity")
    if encoding.strip().lower() != "identity":
        return None
    value = response.headers.get("content-length", "")
    if not _LENGTH.fullmatch(value):
        return None
    size = int(value)
    return size if size <= MAX_SIZE else None


def url_key(url: str) -> bytes:
    """Get the key of a URL in the cache: its SHA-256 hash.

    Args:
        url: URL.

    Returns:
        Hash of the URL (UTF-8, lone surrogates kept).
    """
    return hashlib.sha256(url.encode("utf-8", "surrogatepass")).digest()


def _url_length(url: str) -> int:
    """Get the length of a URL in UTF-8 bytes.

    Args:
        url: URL.

    Returns:
        Length, in bytes (lone surrogates kept).
    """
    return len(url.encode("utf-8", "surrogatepass"))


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


class SizeProbe:
    """Asks for the sizes of inputs, bounded in time and threads.

    Each `HEAD` request runs in a daemon thread and ends by the deadline of
    its measurement, also if its caller has gone. A process runs at most
    `threads` requests at a time, one per URL (concurrent callers share
    it), and one call starts at most `per_call`; further inputs stay without
    size in that call, unless cached or already asked for by another call.
    A shared request ends by the deadline of the call that started it: a
    later caller with more time may get no size from it. Answers of `200`
    (with or without size) and `404` are cached for `ttl`; other answers
    and errors (e.g., timeouts) for `failure_ttl`, so that a slow server
    isn't asked on every request. The cache holds hashes of URLs, never
    URLs.

    Attributes:
        ttl: Seconds to keep answers of `200` and `404`.
        failure_ttl: Seconds to keep other answers and errors.
        per_call: Maximum number of requests that one call starts; `None`
            for no limit but `threads`.
        cache: Sizes by hash of the URL (cf. :py:func:`url_key`); `None`
            for inputs without size.
    """

    def __init__(
        self,
        threads: int,
        ttl: float,
        cache_size: int,
        *,
        failure_ttl: float = 0,
        per_call: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the probe.

        Args:
            threads: Maximum number of requests at a time.
            ttl: Seconds to keep answers of `200` and `404`; 0 keeps none.
            cache_size: Maximum number of cached URLs; 0 caches none.
            failure_ttl: Seconds to keep other answers and errors; 0 keeps
                none.
            per_call: Maximum number of requests that one call starts.
            clock: Clock of the cache, for tests.
        """
        self.ttl = ttl
        self.failure_ttl = failure_ttl
        self.per_call = per_call
        self.cache: TtlCache[bytes, int | None] = TtlCache(cache_size, clock)
        self._threads: BoundedThreads[bytes, int | None] = BoundedThreads(
            threads, "distance-size"
        )

    def measure(
        self, urls: Iterable[str], http: GuardedClient, deadline: float
    ) -> dict[str, int]:
        """Get the sizes of inputs, asking their servers in parallel.

        Nothing is asked for if `http` allows private addresses: URLs that
        clients choose must not reach internal hosts.

        Args:
            urls: URLs of the inputs; duplicates are asked for once. Only
                `http` and `https` URLs of up to `MAX_URL_LENGTH`
                bytes (UTF-8) are asked for (`http` only if `http` allows it).
            http: Client of the call, e.g., `ctx.http`; the requests use a
                copy of it with `deadline`.
            deadline: Deadline, in `time.monotonic()` seconds; no request
                starts after it, none is waited for beyond it, and all end
                by it.

        Returns:
            Sizes of the URLs that were cached or answered in time with a
            size; other URLs are left out.
        """
        if http.allow_private_addresses:
            return {}
        client = copy.copy(http)  # same guards, session and settings
        client.deadline = deadline
        sizes: dict[str, int] = {}
        jobs: list[tuple[str, Job[bytes, int | None]]] = []
        started = 0
        for url in dict.fromkeys(urls):
            if _url_length(url) > MAX_URL_LENGTH or _scheme(url) not in SIZE_SCHEMES:
                continue
            key = url_key(url)
            cached, size = self.cache.get(key)
            if cached:
                if size is not None:
                    sizes[url] = size
                continue
            if time.monotonic() >= deadline:
                continue
            may_start = self.per_call is None or started < self.per_call
            job, new = self._threads.start(
                key, partial(self._ask, url, key, client), may_start=may_start
            )
            started += new
            if job is not None:
                jobs.append((url, job))
        for url, job in jobs:
            if job.done.wait(max(deadline - time.monotonic(), 0)) and (
                job.result is not None
            ):
                sizes[url] = job.result
        return sizes

    def _ask(self, url: str, key: bytes, client: GuardedClient) -> int | None:
        """Ask for the size of an input and cache the answer (in its thread).

        Args:
            url: URL of the input.
            key: Key of the URL in the cache.
            client: Client of the request, with the measurement's deadline.

        Returns:
            Size, if known.
        """
        # answered meanwhile, by a request of another call that ended
        # between this call's cache lookup and the start of this one
        cached, size = self.cache.get(key)
        if cached:
            return size
        try:
            response = client.request("HEAD", url, headers=HEADERS)
        except Exception:  # whatever fails, the input is without size
            self.cache.put(key, None, self.failure_ttl)
            return None
        size = content_length(response)
        answered = response.status in (200, 404)
        self.cache.put(key, size, self.ttl if answered else self.failure_ttl)
        return size
