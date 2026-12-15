"""Tests of the live intensity module shared by the carbon routing plugins.

The same tests are in each carbon routing plugin, for its own copy of
`live.py`; only the import path differs. No test reaches the network: the
HTTP client is a stand-in.
"""

from collections.abc import Callable
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import signal
import threading
from typing import Any

from foca.utils.http import DeadlineExceeded, HttpResponse
from pydantic import ValidationError
import pytest

from foca_plugins.generic.routing.carbon import live
from foca_plugins.generic.routing.carbon.live import (
    LiveConfig,
    LiveIntensities,
    ProviderError,
    Reading,
    WattnetConfig,
    WattnetProvider,
    parse_footprints,
    read_credential,
)

SECRET = "s3cr3t-value"  # noqa: S105 (a made-up value of the tests)
"""Client secret of the tests; must never show in logs or errors."""

T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
"""Time of the newest test value."""

NOW = datetime(2026, 12, 15, 11, 5, tzinfo=UTC)
"""Wall clock of the tests of the Wattnet provider."""


def footprints(
    zone: Any = "FI",
    points: list[tuple[Any, Any]] | None = None,
    status: str = "complete",
    **fields: Any,
) -> list[dict[str, Any]]:
    """Build an answer of Wattnet's `GET /footprints`.

    Args:
        zone: Zone of the footprint.
        points: Timestamps and values; by default one value of 75.5 at
            `T0`.
        status: `zone_status` of the series.
        **fields: Fields of the footprint to replace.

    Returns:
        Parsed JSON of the answer.
    """
    if points is None:
        points = [("2026-12-15T10:00:00Z", 75.5)]
    footprint = {
        "footprint_type": "carbon",
        "scope": "life-cycle",
        "zone": zone,
        "unit": "gCO2/kWh",
        "coverage": "global",
        "series": [
            {
                "valid": False,
                "zone_status": status,
                "points": [
                    {"timestamp": at, "value": value, "updated_at": at}
                    for at, value in points
                ],
            }
        ],
    }
    footprint.update(fields)
    return [footprint]


def response(status: int = 200, body: Any = None, **headers: str) -> HttpResponse:
    """Build a response.

    Args:
        status: HTTP status.
        body: Body, as JSON; none if `None`.
        **headers: Headers, with lowercase names (`_` for `-`).

    Returns:
        Response.
    """
    content = b"" if body is None else json.dumps(body).encode()
    return HttpResponse(
        status=status,
        headers={k.replace("_", "-"): v for k, v in headers.items()},
        content=content,
    )


TOKEN = response(body={"access_token": "tok", "expires_in": 3600})


class FakeClient:
    """Stand-in for FOCA's guarded HTTP client: answers from a list.

    Attributes:
        answers: Responses (or exceptions to raise), in order.
        requests: Requests sent: method, URL and keyword arguments.
        closed: Whether `close()` was called.
    """

    def __init__(self, *answers: HttpResponse | Exception) -> None:
        """Create the client.

        Args:
            *answers: Responses (or exceptions to raise), in order.
        """
        self.answers = list(answers)
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.closed = False

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        """Answer a request with the next answer.

        Args:
            method: HTTP method.
            url: URL.
            **kwargs: Other arguments.

        Returns:
            Next response.

        Raises:
            Exception: The next answer is an exception.
        """
        self.requests.append((method, url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        """Note the closing."""
        self.closed = True


@pytest.fixture
def credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the client ID and secret in the default environment variables.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setenv("WATTNET_CLIENT_ID", "client")
    monkeypatch.setenv("WATTNET_CLIENT_SECRET", SECRET)


def provider(
    *answers: HttpResponse | Exception, clock: Callable[[], float] = lambda: 0.0
) -> tuple[WattnetProvider, FakeClient]:
    """Build a Wattnet provider with a stand-in client.

    Args:
        *answers: Answers of the client.
        clock: Monotonic clock.

    Returns:
        Provider and its client.
    """
    client = FakeClient(*answers)
    wattnet = WattnetProvider(
        WattnetConfig(),
        10800,
        client=client,  # type: ignore[arg-type]
        clock=clock,
        wall_clock=NOW.timestamp,
    )
    return wattnet, client


# Settings


def test_live_config_defaults_and_normalizes() -> None:
    """Zones are normalized; the defaults are documented values."""
    config = LiveConfig(zones=[" fi", "se3"])
    assert config.zones == ["FI", "SE3"]
    assert (config.provider, config.refresh_interval, config.max_age) == (
        "wattnet",
        900.0,
        10800.0,
    )
    assert config.request_interval == 1.0
    assert config.wattnet.api_url == "https://api.wattnet.eu/v1"
    assert config.wattnet.scope == "life-cycle"
    assert config.wattnet.client_secret_env == "WATTNET_CLIENT_SECRET"  # noqa: S105


@pytest.mark.parametrize(
    "data",
    [
        {"zones": []},
        {"zones": ["FI", "fi"]},
        {"zones": ["F I"]},
        {"zones": [f"Z{i}" for i in range(33)]},
        {"zones": ["FI"], "refresh_interval": 10},
        {"zones": ["FI"], "max_age": 7199},
        {"zones": ["FI"], "max_age": 86401},
        {"zones": ["FI"], "refresh_interval": 6600},
        {
            "zones": [f"Z{i}" for i in range(32)],
            "request_interval": 60,
            "max_age": 7200,
            "refresh_interval": 1800,
        },
        {"zones": ["FI"], "request_interval": False},
        {"zones": ["FI"], "refresh_interval": True},
        {"zones": ["FI"], "wattnet": {"timeout": True}},
        {"zones": ["FI"], "provider": "other"},
        {"zones": ["FI"], "client_secret": SECRET},
        {"zones": ["FI"], "wattnet": {"api_url": "http://api.example.org"}},
        {"zones": ["FI"], "wattnet": {"client_secret": SECRET}},
        {"zones": ["FI"], "wattnet": {"client_secret_env": "NOT-A-NAME"}},
        {"zones": ["FI"], "wattnet": {"scope": "other"}},
        {"zones": "FI"},
    ],
)
def test_live_config_is_validated(data: dict[str, Any]) -> None:
    """Invalid settings are refused, also secrets in the settings.

    Args:
        data: Settings.
    """
    with pytest.raises(ValidationError):
        LiveConfig.model_validate(data)


# Credentials


def test_read_credential_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A credential comes from its environment variable, stripped.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setenv("MY_SECRET", f" {SECRET}\n")
    assert read_credential("MY_SECRET", None) == SECRET
    monkeypatch.setenv("MY_SECRET", "  ")
    assert read_credential("MY_SECRET", None) is None
    monkeypatch.delenv("MY_SECRET")
    assert read_credential("MY_SECRET", None) is None


def test_read_credential_from_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A file takes precedence; an unreadable one is logged without content.

    Args:
        tmp_path: Pytest fixture.
        monkeypatch: Pytest fixture.
        caplog: Pytest fixture.
    """
    monkeypatch.setenv("MY_SECRET", "from-env")
    path = tmp_path / "secret"
    path.write_text(f"{SECRET}\n")
    assert read_credential("MY_SECRET", str(path)) == SECRET
    path.write_bytes(b"\xff\xfe")
    with caplog.at_level(logging.WARNING):
        assert read_credential("MY_SECRET", str(path)) is None
        assert read_credential("MY_SECRET", str(tmp_path / "missing")) is None
    assert "Can't read" in caplog.text


# Parsing


def test_parse_footprints_takes_newest_point() -> None:
    """The newest point of complete and preview series counts."""
    body = footprints(
        points=[("2026-12-15T09:45:00Z", 80), ("2026-12-15T10:00Z", 75.5)]
    )
    body[0]["series"].append(
        {
            "valid": False,
            "zone_status": "preview",
            "points": [{"timestamp": "2026-12-15T09:30:00+00:00", "value": 90}],
        }
    )
    assert parse_footprints(body, "FI", "life-cycle", NOW) == Reading(
        intensity=75.5, time=T0, source="wattnet"
    )


def test_parse_footprints_skips_forecasts_and_malformed_entries() -> None:
    """Missing (forecast) series and malformed entries are left out."""
    body: list[Any] = [
        "x",
        *footprints(zone="SE"),
        *footprints(unit="l/kWh"),
        *footprints(footprint_type="water"),
        *footprints(scope="operational"),
        *footprints(zone=1),
        *footprints(series="x"),
        *footprints(points=[("2026-12-15T11:00:00Z", 10)], status="missing"),
        *footprints(
            points=[
                ("2026-12-15T12:00:00Z", -1),
                ("2026-12-15T12:00:00Z", 5001),
                ("2026-12-15T12:00:00Z", True),
                ("2026-12-15T12:00:00Z", "75"),
                ("2026-12-15T12:00:00Z", float("nan")),
                ("2026-12-15T12:00:00", 10),
                ("not a time", 10),
                (12, 10),
                ("0001-01-01T00:00:00+23:00", 10),
                ("2026-12-15T10:00:00Z", 10**400),
                ("2026-12-15T11:15:00Z", 10),  # later than asked for
                ("2026-12-15T09:00:00Z", 60),
            ]
        ),
    ]
    body[-1]["series"].insert(0, "x")
    body[-1]["series"][1]["points"].insert(0, "x")
    body[-1]["series"].append({"zone_status": "complete", "points": "x"})
    body[-1]["series"].append({"zone_status": ["complete"], "points": []})
    reading = parse_footprints(body, "FI", "life-cycle", NOW)
    assert (reading.intensity, reading.time) == (
        60,
        datetime(2026, 12, 15, 9, tzinfo=UTC),
    )


@pytest.mark.parametrize("body", [{}, [], footprints(points=[])])
def test_parse_footprints_without_value(body: Any) -> None:
    """An answer without a valid value is an error.

    Args:
        body: Parsed answer.
    """
    with pytest.raises(ProviderError, match="No current carbon intensity"):
        parse_footprints(body, "FI", "life-cycle", NOW)


# Wattnet provider


@pytest.mark.usefixtures("credentials")
def test_wattnet_uses_data_before_forecasts() -> None:
    """If the newest intervals are forecasts, the newest data before count."""
    body = footprints(points=[("2026-12-15T11:00:00Z", 10)], status="missing")
    body[0]["series"].extend(footprints()[0]["series"])
    wattnet, _ = provider(TOKEN, response(body=body))
    assert wattnet.fetch("FI") == Reading(75.5, T0, "wattnet")


@pytest.mark.usefixtures("credentials")
def test_wattnet_fetches_with_token() -> None:
    """A token is requested once and reused; the query names the zone."""
    wattnet, client = provider(
        TOKEN, response(body=footprints()), response(body=footprints())
    )
    assert wattnet.fetch("FI") == Reading(75.5, T0, "wattnet")
    assert wattnet.fetch("FI").intensity == 75.5
    (token_request, first, _) = client.requests
    method, url, kwargs = token_request
    assert (method, url) == (
        "POST",
        "https://auth.wattnet.eu/realms/wattnet/protocol/openid-connect/token",
    )
    assert kwargs["data"] == (
        f"grant_type=client_credentials&client_id=client&client_secret={SECRET}"
    )
    method, url, kwargs = first
    assert (method, url) == ("GET", "https://api.wattnet.eu/v1/footprints")
    assert kwargs["params"] == {
        "zone": "FI",
        "footprint_type": "carbon",
        "scope": "life-cycle",
        "start": "2026-12-15T08:04:00Z",
        "end": "2026-12-15T11:04:00Z",
    }
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    wattnet.close()
    assert client.closed


@pytest.mark.usefixtures("credentials")
def test_wattnet_renews_expired_and_refused_tokens() -> None:
    """A token is renewed before it expires, and after a `401`."""
    now = [0.0]
    wattnet, client = provider(
        response(body={"access_token": "t1", "expires_in": 120}),
        response(body=footprints()),
        response(body={"access_token": "t2"}),  # no lifetime: 300 s
        response(401),
        response(body={"access_token": "t3", "expires_in": True}),
        response(body=footprints()),
        clock=lambda: now[0],
    )
    wattnet.fetch("FI")
    now[0] = 61.0  # 120 s minus the margin of 60 s
    with pytest.raises(ProviderError, match="HTTP 401"):
        wattnet.fetch("FI")
    wattnet.fetch("FI")
    tokens = [
        r[2]["headers"]["Authorization"] for r in client.requests if r[0] == "GET"
    ]
    assert tokens == ["Bearer t1", "Bearer t2", "Bearer t3"]


def test_wattnet_needs_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without client ID or secret, nothing is requested.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setenv("WATTNET_CLIENT_ID", "client")
    monkeypatch.delenv("WATTNET_CLIENT_SECRET", raising=False)
    wattnet, client = provider()
    with pytest.raises(ProviderError, match="not set"):
        wattnet.fetch("FI")
    assert client.requests == []


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize(
    ("answers", "message", "retry_after", "stop"),
    [
        ([response(401)], "token request failed: HTTP 401", None, True),
        ([response(429, retry_after="30")], "HTTP 429", 30.0, True),
        ([response(429, retry_after="99999")], "HTTP 429", 3600.0, True),
        ([response(503, retry_after="Wed, 21 Oct 2026")], "503", None, True),
        ([response(body=["x"])], "no access token", None, True),
        ([response(body={"access_token": ""})], "no access token", None, True),
        ([HttpResponse(status=200, content=b"<html>")], "not JSON", None, True),
        ([DeadlineExceeded("late")], "request failed: deadline", None, True),
        ([TOKEN, response(429, retry_after="5")], "zone FI: HTTP 429", 5.0, True),
        ([TOKEN, response(429, retry_after="\u00b2")], "HTTP 429", None, True),
        ([TOKEN, response(429)], "zone FI: HTTP 429", None, True),
        (
            [TOKEN, response(429, retry_after="Tue, 15 Dec 2026 11:07:00 GMT")],
            "HTTP 429",
            120.0,
            True,
        ),
        (
            [TOKEN, response(503, retry_after="Tue, 15 Dec 2026 11:00:00 GMT")],
            "HTTP 503",
            0.0,
            True,
        ),
        (
            [TOKEN, response(503, retry_after="Tue, 15 Dec 2026 11:07:00")],
            "HTTP 503",
            120.0,
            True,
        ),
        ([TOKEN, response(401)], "zone FI: HTTP 401", None, True),
        ([TOKEN, response(503, retry_after="7")], "HTTP 503", 7.0, True),
        ([TOKEN, response(500)], "zone FI: HTTP 500", None, False),
        ([TOKEN, DeadlineExceeded("late")], "request failed: deadline", None, False),
    ],
)
def test_wattnet_errors(
    answers: list[HttpResponse | Exception],
    message: str,
    retry_after: float | None,
    stop: bool,
) -> None:
    """Failures are provider errors; those of all zones stop the round.

    Args:
        answers: Answers of the client.
        message: Part of the error message.
        retry_after: Expected seconds to wait.
        stop: Whether the error ends the round.
    """
    wattnet, _ = provider(*answers)
    with pytest.raises(ProviderError, match=message) as info:
        wattnet.fetch("FI")
    assert (info.value.retry_after, info.value.stop) == (retry_after, stop)
    assert SECRET not in str(info.value)


@pytest.mark.usefixtures("credentials")
@pytest.mark.parametrize("lifetime", [10**400, float("nan"), float("inf"), -1])
def test_wattnet_reuses_token_with_odd_lifetime(lifetime: float) -> None:
    """Huge lifetimes are capped and invalid ones replaced: one token request.

    Args:
        lifetime: `expires_in` of the token.
    """
    wattnet, client = provider(
        response(body={"access_token": "tok", "expires_in": lifetime}),
        response(body=footprints()),
        response(body=footprints()),
    )
    assert wattnet.fetch("FI").intensity == 75.5
    assert wattnet.fetch("FI").intensity == 75.5
    assert [request[0] for request in client.requests] == ["POST", "GET", "GET"]


def test_wattnet_default_client_is_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a client, FOCA's guarded client with the timeout is used.

    Args:
        monkeypatch: Pytest fixture.
    """
    created: list[float] = []

    class Guarded(FakeClient):
        def __init__(self, *, timeout: float) -> None:
            super().__init__()
            created.append(timeout)

    monkeypatch.setattr(live, "GuardedClient", Guarded)
    live.PROVIDERS["wattnet"](
        LiveConfig(zones=["FI"], wattnet=WattnetConfig(timeout=3))
    )
    assert created == [3]


# Cache and refresh


class FakeProvider:
    """Provider that answers from a mapping of zones to values or errors.

    Attributes:
        name: Name of the source.
        answers: Value or error by zone.
        fetched: Zones asked for, in order.
        closed: Whether `close()` was called.
    """

    name = "fake"

    def __init__(self, answers: dict[str, Reading | Exception]) -> None:
        """Create the provider.

        Args:
            answers: Value or error by zone.
        """
        self.answers = answers
        self.fetched: list[str] = []
        self.closed = False

    def fetch(self, zone: str) -> Reading:
        """Answer from the mapping.

        Args:
            zone: Zone.

        Returns:
            Value.

        Raises:
            Exception: The answer of the zone is an error.
        """
        self.fetched.append(zone)
        answer = self.answers[zone]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        """Note the closing."""
        self.closed = True


def cache(
    fake: FakeProvider, zones: list[str], now: float = T0.timestamp()
) -> LiveIntensities:
    """Build a cache of a provider.

    Args:
        fake: Provider.
        zones: Zones.
        now: Wall clock time.

    Returns:
        Cache, refresh interval 900 s, maximum age 3 h.
    """
    return LiveIntensities(lambda: fake, zones, 900, 10800, clock=lambda: now)


def test_refresh_caches_newest_values() -> None:
    """A refresh stores each zone's value; older ones don't replace newer."""
    fake = FakeProvider({"FI": Reading(70, T0, "fake"), "CZ": ProviderError("down")})
    intensities = cache(fake, ["FI", "CZ"])
    assert intensities.get("FI") is None
    assert intensities.refresh(fake, threading.Event()) == 60  # backoff
    assert intensities.get("FI") == Reading(70, T0, "fake")
    assert intensities.get("CZ") is None
    fake.answers["FI"] = Reading(90, datetime(2026, 12, 15, 9, tzinfo=UTC), "fake")
    fake.answers["CZ"] = Reading(400, T0, "fake")
    assert intensities.refresh(fake, threading.Event()) == 900
    assert intensities.get("FI") == Reading(70, T0, "fake")
    assert intensities.get("CZ") == Reading(400, T0, "fake")


def test_values_expire_after_max_age() -> None:
    """Values older (or later) than `max_age` aren't used."""
    fake = FakeProvider({"FI": Reading(70, T0, "fake")})
    for offset, used in [(10800, True), (10801, False), (-10801, False)]:
        intensities = cache(fake, ["FI"], now=T0.timestamp() + offset)
        intensities.refresh(fake, threading.Event())
        assert (intensities.get("FI") is not None) is used


def test_refresh_backs_off_and_respects_retry_after() -> None:
    """Failed rounds wait longer each time; `Retry-After` ends a round."""
    fake = FakeProvider({"FI": ProviderError("down"), "CZ": Reading(1, T0, "fake")})
    intensities = cache(fake, ["FI", "CZ"])
    stop = threading.Event()
    assert [intensities.refresh(fake, stop) for _ in range(6)] == [
        60,
        120,
        240,
        480,
        900,
        900,
    ]
    fake.answers["FI"] = ProviderError("slow down", retry_after=1200)
    fake.fetched.clear()
    assert intensities.refresh(fake, stop) == 1200
    assert fake.fetched == ["FI"]  # the round ended
    fake.answers["FI"] = ProviderError("bad credentials", stop=True)
    intensities = cache(fake, ["FI", "CZ"])
    fake.fetched.clear()
    assert intensities.refresh(fake, stop) == 60
    assert fake.fetched == ["FI"]
    fake.answers["FI"] = Reading(2, T0, "fake")
    assert intensities.refresh(fake, stop) == 900
    fake.answers["FI"] = Reading(2, T0, "fake")
    assert intensities.refresh(fake, stop) == 900
    fake.answers["FI"] = ProviderError("down")
    assert intensities.refresh(fake, stop) == 60  # backoff starts again


def test_refresh_spaces_requests_and_stops() -> None:
    """Requests wait `request_interval`; a stop ends the round."""
    fake = FakeProvider({z: Reading(1, T0, "fake") for z in ("A", "B")})
    waits: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout or 0)
            self.set()
            return True

    intensities = LiveIntensities(lambda: fake, ["A", "B"], 900, 10800, 2.5)
    intensities.refresh(fake, Stop())
    assert (fake.fetched, waits) == (["A"], [2.5])
    stopped = threading.Event()
    stopped.set()
    fake.fetched.clear()
    intensities.refresh(fake, stopped)
    assert fake.fetched == []


def test_refresh_resumes_at_the_zone_that_ended_a_round() -> None:
    """With a rate limit below the number of zones, every zone has its turn."""
    zones = [f"Z{i}" for i in range(5)]

    class Limited(FakeProvider):
        def fetch(self, zone: str) -> Reading:
            if len(self.fetched) == 2:
                raise ProviderError("slow down", stop=True)
            return super().fetch(zone)

    fake = Limited({zone: Reading(1, T0, "fake") for zone in zones})
    intensities = cache(fake, zones)
    seen = []
    for _ in range(3):
        fake.fetched.clear()
        intensities.refresh(fake, threading.Event())
        seen.append(list(fake.fetched))
    assert seen == [["Z0", "Z1"], ["Z2", "Z3"], ["Z4", "Z0"]]


def test_zone_that_always_ends_rounds_does_not_starve_others() -> None:
    """A round that can't get past its first zone makes the next skip it."""
    fake = FakeProvider({z: Reading(1, T0, "fake") for z in ("A", "B", "C")})
    fake.answers["B"] = ProviderError("unavailable", retry_after=1)
    intensities = cache(fake, ["A", "B", "C"])
    for _ in range(3):
        intensities.refresh(fake, threading.Event())
    assert fake.fetched == ["A", "B", "B", "C", "A", "B"]


def test_refresh_survives_unexpected_errors(caplog: pytest.LogCaptureFixture) -> None:
    """An unexpected error fails its zone only; its text isn't logged.

    Args:
        caplog: Pytest fixture.
    """
    fake = FakeProvider({"FI": RuntimeError(SECRET), "CZ": Reading(1, T0, "fake")})
    intensities = cache(fake, ["FI", "CZ"])
    assert intensities.refresh(fake, threading.Event()) == 60
    assert intensities.get("CZ") is not None
    assert "RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_value_from_the_future_is_replaced() -> None:
    """A value dated after now doesn't keep out valid ones."""
    later = datetime(2026, 12, 17, tzinfo=UTC)
    fake = FakeProvider({"FI": Reading(1, later, "fake")})
    intensities = cache(fake, ["FI"])
    intensities.refresh(fake, threading.Event())
    assert intensities.get("FI") is None
    fake.answers["FI"] = Reading(70, T0, "fake")
    intensities.refresh(fake, threading.Event())
    assert intensities.get("FI") == Reading(70, T0, "fake")


def test_thread_refreshes_until_closed() -> None:
    """The thread refreshes repeatedly, is the only one, and stops."""
    fetched = threading.Event()

    class Signalling(FakeProvider):
        def fetch(self, zone: str) -> Reading:
            reading = super().fetch(zone)
            if len(self.fetched) >= 2:
                fetched.set()
            return reading

    fake = Signalling({"FI": Reading(70, T0, "fake")})
    intensities = LiveIntensities(lambda: fake, ["FI"], 0.01, 10800, clock=T0.timestamp)
    intensities.start()
    thread = intensities._thread
    intensities.start()
    assert intensities._thread is thread
    assert fetched.wait(5)
    intensities.close()
    assert thread is not None
    thread.join(5)
    assert not thread.is_alive()
    assert fake.closed
    assert intensities.get("FI") == Reading(70, T0, "fake")
    intensities.start()  # closed: no new thread
    assert intensities._thread is thread


def test_closed_cache_never_starts() -> None:
    """A cache closed before its first start, or in a fork, stays closed."""
    intensities = cache(FakeProvider({}), ["FI"])
    intensities.close()
    intensities.start()
    assert intensities._thread is None
    live._reset_after_fork()
    intensities.start()
    assert intensities._thread is None


def test_start_without_free_threads_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """If no thread can start, the next try and warning come a minute later.

    Args:
        monkeypatch: Pytest fixture.
        caplog: Pytest fixture.
    """
    now = [0.0]
    tries: list[float] = []

    def fail(self: threading.Thread) -> None:
        tries.append(now[0])
        raise RuntimeError("can't start new thread")

    intensities = cache(FakeProvider({"FI": Reading(1, T0, "fake")}), ["FI"])
    with monkeypatch.context() as patch:
        patch.setattr(live.time, "monotonic", lambda: now[0])
        patch.setattr(threading.Thread, "start", fail)
        for now[0] in (0.0, 1.0, 59.0, 60.0):
            intensities.start()
    assert intensities._thread is None
    assert tries == [0.0, 60.0]
    assert caplog.text.count("can't start") == 2
    intensities._start_after = 0.0
    intensities.start()
    thread = intensities._thread
    assert thread is not None
    intensities.close()
    thread.join(5)


def test_thread_closed_during_start_delay_fetches_nothing() -> None:
    """Closing before the first refresh sends no request."""
    built: list[bool] = []

    def factory() -> FakeProvider:
        built.append(True)
        return FakeProvider({})

    intensities = LiveIntensities(factory, ["FI"], 900, 10800, start_delay=60)
    intensities.start()
    intensities.close()
    thread = intensities._thread
    assert thread is not None
    thread.join(5)
    assert not thread.is_alive()
    assert built == []


def test_failing_provider_factory_backs_off(caplog: pytest.LogCaptureFixture) -> None:
    """A provider that can't be built is tried again after the backoff.

    Args:
        caplog: Pytest fixture.
    """
    waits: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout or 0)
            return len(waits) == 3

    def factory() -> FakeProvider:
        raise RuntimeError(SECRET)

    LiveIntensities(factory, ["FI"], 900, 10800)._run(Stop())
    assert waits[0] == 0
    assert 60 <= waits[1] <= 66  # with jitter
    assert 120 <= waits[2] <= 132
    assert SECRET not in caplog.text


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded")
def test_thread_restarts_after_fork() -> None:
    """In a forked process, a new thread starts, whatever locks were held."""
    fake = FakeProvider({"FI": Reading(70, T0, "fake")})
    intensities = LiveIntensities(
        lambda: fake, ["FI"], 900, 10800, clock=T0.timestamp, start_delay=60
    )
    intensities.start()
    first = intensities._thread
    with intensities._lock:
        pid = os.fork()
        if pid == 0:  # pragma: no cover (coverage doesn't follow the child)
            signal.alarm(5)  # ends a child that hangs
            intensities.start()
            second = intensities._thread
            alive = second is not None and second.is_alive()
            os._exit(0 if alive and intensities.get("FI") is None else 1)
    _, status = os.waitpid(pid, 0)
    intensities.close()
    assert first is not None
    first.join(5)
    assert status == 0


def test_from_config_uses_provider_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cache gets the settings and builds its provider lazily.

    Args:
        monkeypatch: Pytest fixture.
    """
    fake = FakeProvider({})
    monkeypatch.setitem(live.PROVIDERS, "wattnet", lambda config: fake)
    config = LiveConfig(zones=["FI"], refresh_interval=600, max_age=7200)
    intensities = LiveIntensities.from_config(config)
    assert (intensities.zones, intensities.refresh_interval) == (("FI",), 600)
    assert (intensities.max_age, intensities.request_interval) == (7200, 1.0)
    assert 1 <= intensities.start_delay <= 5
    assert intensities._provider() is fake
