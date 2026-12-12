"""Tests of the sizes of inputs (`sizes`): `HEAD` requests, bounded.

Requests go to `FakeHttp` (FOCA's stand-in for `ctx.http`), which sends
nothing; a subclass of it hangs, for the limits in time and threads.
"""

import threading
import time
from typing import Any

from foca.plugins.testing import FakeHttp
from foca.utils.http import HttpResponse, RequestMaybeSent
import pytest

from foca_plugins.tes.routing.distance.sizes import (
    MAX_SIZE,
    SizeProbe,
    content_length,
)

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
    """Fake client whose `HEAD` requests hang until released.

    Attributes:
        release: Set to let requests return (`RequestMaybeSent`).
        asked: URLs requested, in order.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Create the client.

        Args:
            kwargs: Arguments of `FakeHttp`.
        """
        super().__init__(**kwargs)
        self.release = threading.Event()
        self.asked: list[str] = []
        self._asked_lock = threading.Lock()

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        """Hang until released, then fail.

        Args:
            method: HTTP method.
            url: URL.
            kwargs: Other arguments.

        Raises:
            RequestMaybeSent: Always, once released.
        """
        with self._asked_lock:
            self.asked.append(url)
        self.release.wait(5)
        raise RequestMaybeSent("timed out", reason="read_timeout")


@pytest.fixture
def hanging() -> Any:
    """Create a hanging client, released afterwards.

    Yields:
        Client.
    """
    http = HangingHttp()
    yield http
    http.release.set()


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (200, {"content-length": "1234"}, 1234),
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
    """Only a plain `Content-Length` of a `200` response is a size.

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


def test_probe_caches_answers_not_errors() -> None:
    """Sizes and answers without size are cached; errors are asked again."""
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    http.add("HEAD", "https://data.example.org/none", status=403)
    http.add("HEAD", "https://data.example.org/error", error=RequestMaybeSent("x"))
    urls = [
        URL,
        "https://data.example.org/none",
        "https://data.example.org/error",
    ]
    probe = make_probe()
    assert probe.measure(urls, http, soon()) == {URL: 100}
    assert probe.measure(urls, http, soon()) == {URL: 100}
    asked = [call.url for call in http.calls]
    assert asked.count(URL) == 1
    assert asked.count("https://data.example.org/none") == 1
    assert asked.count("https://data.example.org/error") == 2


def test_probe_without_cache_asks_again() -> None:
    """With a cache size of 0, each call asks again."""
    http = FakeHttp()
    http.add("HEAD", URL, headers={"Content-Length": "100"})
    probe = SizeProbe(threads=2, ttl=60, cache_size=0)
    assert probe.measure([URL], http, soon()) == {URL: 100}
    assert probe.measure([URL], http, soon()) == {URL: 100}
    assert len(http.calls) == 2


def test_probe_stops_at_deadline(hanging: HangingHttp) -> None:
    """Hanging requests are abandoned at the deadline.

    Args:
        hanging: Hanging client.
    """
    started = time.monotonic()
    assert make_probe().measure([URL], hanging, soon(0.05)) == {}
    assert time.monotonic() - started < 1
    assert hanging.asked == [URL]


def test_probe_starts_nothing_after_deadline(hanging: HangingHttp) -> None:
    """No request starts once the deadline has passed.

    Args:
        hanging: Hanging client.
    """
    before = threading.active_count()
    assert make_probe().measure([URL], hanging, soon(-1)) == {}
    assert hanging.asked == []
    assert threading.active_count() == before


def test_probe_bounds_threads(hanging: HangingHttp) -> None:
    """At most `threads` requests run at a time, in all calls.

    Args:
        hanging: Hanging client.
    """
    probe = make_probe(threads=2)
    urls = [f"https://h{i}.example.org/x" for i in range(5)]
    assert probe.measure(urls, hanging, soon(0.05)) == {}
    assert probe.measure(urls, hanging, soon(0.05)) == {}
    # two requests hang; the others aren't sent
    assert hanging.asked == urls[:2]


def test_probe_limits_requests_per_call(hanging: HangingHttp) -> None:
    """One call starts at most `per_call` requests.

    Args:
        hanging: Hanging client.
    """
    probe = make_probe(threads=8, per_call=2)
    urls = [f"https://h{i}.example.org/x" for i in range(5)]
    assert probe.measure(urls, hanging, soon(0.05)) == {}
    assert sorted(hanging.asked) == urls[:2]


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
