"""Tests of the sizes of inputs (`sizes`): `HEAD` requests, bounded.

Requests go to `FakeHttp` (FOCA's stand-in for `ctx.http`), which sends
nothing; subclasses of it are slow or hang, for the limits in time and
threads.
"""

import threading
import time
from typing import Any

from foca.plugins.testing import FakeHttp
from foca.utils.http import HttpResponse, RequestMaybeSent
import pytest

from foca_plugins.tes.routing.distance.sizes import (
    MAX_SIZE,
    MAX_URL_LENGTH,
    SizeProbe,
    content_length,
    url_key,
)
from foca_plugins.tes.routing.distance.threads import BoundedThreads

URL = "https://data.example.org/a.bam"


def soon(seconds: float = 5) -> float:
    """Get a deadline.

    Args:
        seconds: Seconds from now.

    Returns:
        `time.monotonic()` value.
    """
    return time.monotonic() + seconds


def make_probe(threads: int = 4, **kwargs: Any) -> SizeProbe:
    """Create a probe with a cache.

    Args:
        threads: Maximum number of requests at a time.
        kwargs: Other arguments of `SizeProbe`.

    Returns:
        Probe.
    """
    return SizeProbe(threads=threads, ttl=60, cache_size=100, **kwargs)


class HangingHttp(FakeHttp):
    """Fake client whose servers never answer: requests end at the deadline.

    Like the guarded client, a request fails once its client's deadline
    (or timeout) has passed, or once released.

    Attributes:
        asked: URLs requested, in order.
        ended: URLs whose requests ended, in order.
        started: Released once per request, when it starts.
        release: Set to end all requests at once.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Create the client.

        Args:
            kwargs: Arguments of `FakeHttp`.
        """
        super().__init__(**kwargs)
        self.asked: list[str] = []
        self.ended: list[str] = []
        self.started = threading.Semaphore(0)
        self.release = threading.Event()

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        """Wait until the deadline, then fail.

        Args:
            method: HTTP method.
            url: URL.
            kwargs: Other arguments.

        Raises:
            RequestMaybeSent: Always, at the deadline.
        """
        self.asked.append(url)
        self.started.release()
        self.release.wait(max(min(self.remaining(), 5), 0))
        self.ended.append(url)
        raise RequestMaybeSent("timed out", reason="read_timeout")


class GatedHttp(FakeHttp):
    """Fake client that answers once released.

    Attributes:
        release: Set to let requests return their canned responses.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Create the client.

        Args:
            kwargs: Arguments of `FakeHttp`.
        """
        super().__init__(**kwargs)
        self.release = threading.Event()

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        """Answer once released.

        Args:
            method: HTTP method.
            url: URL.
            kwargs: Other arguments.

        Returns:
            Canned response.
        """
        self.release.wait(5)
        return super().request(method, url, **kwargs)


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (200, {"content-length": "1234"}, 1234),
        (200, {"content-length": "1234", "content-encoding": "identity"}, 1234),
        (200, {"content-length": "1234", "content-encoding": "gzip"}, None),
        (200, {"content-length": "0"}, 0),
        (200, {"content-length": str(MAX_SIZE)}, MAX_SIZE),
        (200, {"content-length": str(MAX_SIZE + 1)}, None),
        (200, {"content-length": "12345678901234567"}, None),
        (200, {"content-length": "-1"}, None),
        (200, {"content-length": " 12"}, None),
        (200, {"content-length": "1e3"}, None),
        (200, {"content-length": "12, 12"}, None),
        (200, {"content-length": "١٢"}, None),
        (200, {"content-length": ""}, None),
        (200, {}, None),
        (206, {"content-length": "12"}, None),
        (302, {"content-length": "12"}, None),
        (404, {"content-length": "12"}, None),
    ],
)
def test_content_length(
    status: int, headers: dict[str, str], expected: int | None
) -> None:
    """Only a plain `Content-Length` of an unencoded `200` response is a size.

    Args:
        status: Status of the response.
        headers: Headers, with lowercase names.
        expected: Size.
    """
    assert content_length(HttpResponse(status=status, headers=headers)) == expected


def test_probe_measures_http_inputs() -> None:
    """`HEAD` requests give the sizes; others stay unknown, each URL once."""
    http = FakeHttp(allow_http=True)
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    http.add("HEAD", "http://data.example.org/b", headers={"Content-Length": "7"})
    http.add("HEAD", "https://data.example.org/c", status=404)
    http.add("HEAD", "https://data.example.org/d", error=RequestMaybeSent("x"))
    urls = [
        URL,
        URL,
        "http://data.example.org/b",
        "https://data.example.org/c",
        "https://data.example.org/d",
        "ftp://data.example.org/e",
        "s3://bucket/f",
        "not a url",
        "https://[invalid/g",
    ]
    sizes = make_probe(threads=8).measure(urls, http, soon())
    assert sizes == {URL: 100, "http://data.example.org/b": 7}
    assert sorted(call.url for call in http.calls) == sorted(
        [
            URL,
            "http://data.example.org/b",
            "https://data.example.org/c",
            "https://data.example.org/d",
        ]
    )
    assert {call.method for call in http.calls} == {"HEAD"}
    # sizes of encoded bodies would not be those of the inputs
    encodings = {(call.headers or {}).get("Accept-Encoding") for call in http.calls}
    assert encodings == {"identity"}


def test_probe_skips_long_urls() -> None:
    """URLs longer than `MAX_URL_LENGTH` are not asked for."""
    http = FakeHttp()
    long_url = "https://data.example.org/" + "a" * MAX_URL_LENGTH
    http.add("HEAD", long_url, headers={"Content-Length": "1"})
    assert make_probe().measure([long_url], http, soon()) == {}
    assert http.calls == []


def test_probe_counts_url_length_in_bytes() -> None:
    """The length limit counts UTF-8 bytes, not characters."""
    http = FakeHttp()
    wide_url = "https://data.example.org/" + "\u00e9" * (MAX_URL_LENGTH // 2)
    assert len(wide_url) < MAX_URL_LENGTH
    http.add("HEAD", wide_url, headers={"Content-Length": "1"})
    assert make_probe().measure([wide_url], http, soon()) == {}
    assert http.calls == []


def test_probe_rechecks_cache_before_asking() -> None:
    """An answer cached meanwhile (by another call) isn't asked for again."""
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    probe = make_probe()
    probe.cache.put(url_key(URL), 42, 60)
    real_get = probe.cache.get
    missed: list[bytes] = []

    def get_after_miss(key: bytes) -> tuple[bool, int | None]:
        """Miss once (as if the answer came in just after), then look up.

        Args:
            key: Key.

        Returns:
            Whether cached, and the size.
        """
        if not missed:
            missed.append(key)
            return False, None
        return real_get(key)

    probe.cache.get = get_after_miss  # type: ignore[method-assign]
    assert probe.measure([URL], http, soon()) == {URL: 42}
    assert http.calls == []


def test_probe_never_asks_with_private_addresses_allowed() -> None:
    """Where private addresses are allowed, nothing is asked for.

    URLs that clients choose must not reach internal hosts.
    """
    http = FakeHttp(allow_private_addresses=True)
    http.add("HEAD", URL, headers={"Content-Length": "1"})
    assert make_probe().measure([URL], http, soon()) == {}
    assert http.calls == []


def test_probe_caches_answers_by_hash() -> None:
    """Answers of `200` and `404` are cached by a hash of the URL."""
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    http.add("HEAD", "https://data.example.org/gone", status=404)
    urls = [URL, "https://data.example.org/gone"]
    probe = make_probe()
    assert probe.measure(urls, http, soon()) == {URL: 100}
    assert probe.measure(urls, http, soon()) == {URL: 100}
    assert len(http.calls) == 2
    # no URLs (which may hold credentials) kept in memory
    assert probe.cache.get(url_key(URL)) == (True, 100)
    assert url_key(URL) != url_key("https://data.example.org/gone")
    assert len(url_key("https://x.example.org/\udc80")) == 32  # lone surrogate


@pytest.mark.parametrize(("failure_ttl", "asked"), [(0, 2), (60, 1)])
def test_probe_caches_failures_briefly(failure_ttl: float, asked: int) -> None:
    """Other answers and errors are cached for `failure_ttl` only.

    Args:
        failure_ttl: Seconds to keep failures.
        asked: Requests per URL in two calls.
    """
    http = FakeHttp()
    http.add("HEAD", "https://data.example.org/denied", status=403)
    http.add("HEAD", "https://data.example.org/error", error=RequestMaybeSent("x"))
    urls = ["https://data.example.org/denied", "https://data.example.org/error"]
    probe = make_probe(failure_ttl=failure_ttl)
    assert probe.measure(urls, http, soon()) == {}
    assert probe.measure(urls, http, soon()) == {}
    calls = [call.url for call in http.calls]
    assert calls.count(urls[0]) == asked
    assert calls.count(urls[1]) == asked


def test_probe_without_cache_asks_again() -> None:
    """With a cache size of 0, each call asks again."""
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    probe = SizeProbe(threads=2, ttl=60, cache_size=0)
    assert probe.measure([URL], http, soon()) == {URL: 100}
    assert probe.measure([URL], http, soon()) == {URL: 100}
    assert len(http.calls) == 2


def test_probe_stops_at_deadline() -> None:
    """Requests to servers that never answer are abandoned at the deadline."""
    http = HangingHttp()
    started = time.monotonic()
    assert make_probe().measure([URL], http, soon(0.1)) == {}
    assert time.monotonic() - started < 0.1 + 1
    assert http.asked == [URL]


def test_probe_frees_slots_at_deadline() -> None:
    """Requests end at the measurement's deadline, not the call's: slots free."""
    http = HangingHttp()  # no deadline of its own: its timeout is 30 s
    probe = make_probe(threads=1)
    assert probe.measure(["https://a.example.org/x"], http, soon(0.1)) == {}
    for _ in range(50):  # the request ends at the deadline it was given
        if http.ended:
            break
        time.sleep(0.05)
    assert http.ended == ["https://a.example.org/x"]
    assert probe.measure(["https://b.example.org/x"], http, soon(0.1)) == {}
    assert http.asked == ["https://a.example.org/x", "https://b.example.org/x"]


def test_probe_starts_nothing_after_deadline() -> None:
    """No request starts once the deadline has passed."""
    http = HangingHttp()
    before = threading.active_count()
    assert make_probe().measure([URL], http, soon(-1)) == {}
    assert http.asked == []
    assert threading.active_count() == before


def test_probe_bounds_threads() -> None:
    """At most `threads` requests run at a time, in all calls."""
    http = HangingHttp()
    probe = make_probe(threads=2)
    urls = [f"https://h{i}.example.org/x" for i in range(5)]
    first = threading.Thread(target=probe.measure, args=(urls[:2], http, soon(5)))
    first.start()
    try:
        assert http.started.acquire(timeout=5)
        assert http.started.acquire(timeout=5)
        # the first call holds both threads: the second one asks nothing
        assert probe.measure(urls[2:], http, soon(0.05)) == {}
    finally:
        http.release.set()
    first.join(5)
    assert sorted(http.asked) == urls[:2]


def test_probe_limits_requests_per_call() -> None:
    """One call starts at most `per_call` requests."""
    http = HangingHttp()
    probe = make_probe(threads=8, per_call=2)
    urls = [f"https://h{i}.example.org/x" for i in range(5)]
    assert probe.measure(urls, http, soon(0.05)) == {}
    assert sorted(http.asked) == urls[:2]


def test_probe_coalesces_concurrent_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent calls for the same URL share one request.

    Args:
        monkeypatch: Pytest fixture.
    """
    http = GatedHttp()
    http.add("HEAD", URL, headers={"Content-Length": "9"})
    probe = SizeProbe(threads=4, ttl=60, cache_size=0)
    results: list[dict[str, int]] = []
    joined = threading.Semaphore(0)
    start = BoundedThreads.start

    def counted(self: Any, *args: Any, **kwargs: Any) -> Any:
        """Start or join work, and note it.

        Args:
            self: Pool.
            args: Arguments.
            kwargs: Keyword arguments.

        Returns:
            Job, and whether it was started.
        """
        result = start(self, *args, **kwargs)
        joined.release()
        return result

    monkeypatch.setattr(BoundedThreads, "start", counted)

    def call() -> None:
        """Measure the URL."""
        results.append(probe.measure([URL], http, soon()))

    callers = [threading.Thread(target=call) for _ in range(3)]
    for caller in callers:
        caller.start()
    try:
        for _ in callers:  # all three got the job while it runs
            assert joined.acquire(timeout=5)
    finally:
        http.release.set()
    for caller in callers:
        caller.join(5)
    assert results == [{URL: 9}] * 3
    assert len(http.calls) == 1


def test_coalesced_request_ends_with_its_starter() -> None:
    """A shared request ends by the deadline of the call that started it.

    A later caller with more time gets no size from it.
    """
    http = HangingHttp()
    probe = make_probe(threads=2)
    first = threading.Thread(target=probe.measure, args=([URL], http, soon(0.2)))
    first.start()
    assert http.started.acquire(timeout=5)
    started = time.monotonic()
    assert probe.measure([URL], http, soon(5)) == {}
    assert time.monotonic() - started < 2
    first.join(5)
    assert http.asked == [URL]


def test_probe_frees_slots_when_requests_end() -> None:
    """Finished requests free their slots."""
    http = FakeHttp()
    urls = [f"https://h{i}.example.org/x" for i in range(4)]
    for url in urls:
        http.add("HEAD", url, headers={"Content-Length": "1"})
    probe = SizeProbe(threads=1, ttl=60, cache_size=0)
    for url in urls:
        assert probe.measure([url], http, soon()) == {url: 1}


def test_probe_survives_thread_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """If no thread can be started, the size stays unknown; slots free.

    Args:
        monkeypatch: Pytest fixture.
    """

    def refuse(self: threading.Thread) -> None:
        """Refuse to start a thread.

        Args:
            self: Thread.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("can't start new thread")

    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "5"})
    probe = make_probe(threads=1)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        started = time.monotonic()
        assert probe.measure([URL], http, soon(5)) == {}
        assert time.monotonic() - started < 1
    # the slot was freed
    assert probe.measure([URL], http, soon()) == {URL: 5}


def test_probe_survives_unexpected_errors() -> None:
    """Any error of a request leaves the size unknown, never raises."""

    class Broken(FakeHttp):
        """Client that fails unexpectedly."""

        def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
            """Fail.

            Args:
                method: HTTP method.
                url: URL.
                kwargs: Other arguments.

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("closed")

    probe = make_probe(threads=1)
    assert probe.measure([URL], Broken(), soon()) == {}
    # the slot was freed
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "5"})
    assert probe.measure([URL], http, soon()) == {URL: 5}
