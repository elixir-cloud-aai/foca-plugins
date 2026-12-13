"""Tests of the input bytes per location (`measure_input_bytes`).

The plugin runs through FOCA's engine (`PluginHarness`, with `FakeHttp`
answering the `HEAD` requests), or is called with a context of its own.
Hosts are IP addresses in the networks of the test database, so that no
test needs DNS or the network.
"""

from collections.abc import Iterator
from pathlib import Path
import socket
import time
from typing import Any

from foca.plugins import Backend, Context, Location, NotApplicable, Principal
from foca.plugins.base import EmptyModel
from foca.plugins.context import MAX_ANNOTATIONS_SIZE
from foca.plugins.testing import FakeHttp, PluginHarness, make_backend, make_inbound
from foca.utils.http import GuardedClient, HttpResponse, RequestMaybeSent
from pydantic import ValidationError
import pytest

from foca_plugins.tes.routing.distance import (
    MAX_LISTED_CANDIDATES,
    Distance,
    DistanceConfig,
    geo,
)
from foca_plugins.tes.routing.distance.sizes import MAX_SIZE

PLUGIN_ID = "tes.routing.distance"

NEW_ANNOTATIONS = {
    "sized_inputs",
    "unsized_inputs",
    "input_bytes",
    "located_input_bytes",
    "local_input_bytes",
}
"""Annotations of the measurement."""


def make_task(*urls: str) -> dict[str, Any]:
    """Build a task with inputs.

    Args:
        urls: URLs of the inputs.

    Returns:
        Task.
    """
    return {
        "executors": [{"image": "alpine", "command": ["true"]}],
        "inputs": [
            {"url": url, "path": f"/in/{index}"} for index, url in enumerate(urls)
        ],
    }


def backend(name: str, host: str, location: Location | None = None) -> Backend:
    """Build a candidate backend.

    Args:
        name: Identifier.
        host: Host of its URL.
        location: Location configured by the admin.

    Returns:
        Backend.
    """
    return make_backend(name, f"https://{host}/ga4gh/tes/v1", location=location)


@pytest.fixture
def world(addresses: dict[str, str], places: dict[str, Location]) -> list[Backend]:
    """Build backends in Sydney, Mountain View, Helsinki, Zurich and nowhere.

    Args:
        addresses: Addresses in the networks of the test database.
        places: Places of the networks of the test database.

    Returns:
        Backends; the one in Zurich has a configured location, the last one
        a private address (not located).
    """
    return [
        backend("sydney", addresses["sydney"]),
        backend("mountain_view", addresses["mountain_view"]),
        backend("helsinki", f"[{addresses['helsinki']}]"),
        backend("zurich", "tes.example.org", location=places["zurich"]),
        backend("nowhere", "10.0.0.1"),
    ]


@pytest.fixture
def urls(addresses: dict[str, str]) -> dict[str, str]:
    """Get input URLs.

    Args:
        addresses: Addresses in the networks of the test database.

    Returns:
        URLs by name: two in Zurich with sizes, one in Zurich without, one
        in Helsinki, one on a host without location and a bucket.
    """
    return {
        "zurich_a": f"https://{addresses['zurich']}/a",
        "zurich_b": f"https://{addresses['zurich']}/b",
        "zurich_none": f"https://{addresses['zurich']}/none",
        "helsinki": f"https://[{addresses['helsinki']}]/d",
        "unlocated": "https://5.5.5.5/f",
        "bucket": "s3://bucket/key",
    }


@pytest.fixture
def http(urls: dict[str, str]) -> FakeHttp:
    """Create a fake client that answers `HEAD` requests for the inputs.

    Args:
        urls: Input URLs.

    Returns:
        Client.
    """
    http = FakeHttp()
    for name, size in {
        "zurich_a": "100",
        "zurich_b": "50",
        "helsinki": "1000",
        "unlocated": "7",
    }.items():
        http.add("HEAD", urls[name], headers={"Content-Length": size})
    http.add("HEAD", urls["zurich_none"], status=404)
    return http


def make_harness(database: Path, http: FakeHttp, **config: Any) -> PluginHarness:
    """Create a harness of the plugin with the offline provider.

    Args:
        database: Test database.
        http: Fake client of the calls.
        config: Other settings.

    Returns:
        Harness.
    """
    return PluginHarness(
        Distance,
        config={"database": str(database), **config},
        plugin_id=PLUGIN_ID,
        http=http,
    )


def test_config_defaults(database: Path) -> None:
    """The measurement is off by default, with bounded settings.

    Args:
        database: Test database.
    """
    config = DistanceConfig(database=database)
    assert config.measure_input_bytes is False
    assert config.measure_timeout == 2
    assert config.measure_max_inputs == 16
    assert config.measure_threads == 64
    assert config.measure_cache_ttl == 300
    assert config.local_distance_km == 50


@pytest.mark.parametrize(
    "data",
    [
        {"measure_timeout": 0},
        {"measure_timeout": 61},
        {"measure_max_inputs": 0},
        {"measure_max_inputs": 1001},
        {"measure_threads": 0},
        {"measure_threads": 257},
        {"measure_cache_ttl": -1},
        {"local_distance_km": -1},
        {"local_distance_km": 20100},
    ],
)
def test_config_rejects_invalid_settings(database: Path, data: dict[str, Any]) -> None:
    """Invalid settings of the measurement are refused.

    Args:
        database: Test database.
        data: Settings.
    """
    with pytest.raises(ValidationError):
        DistanceConfig(database=database, **data)


def test_off_by_default(
    database: Path, world: list[Backend], urls: dict[str, str], http: FakeHttp
) -> None:
    """By default, no request is sent and nothing is recorded.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
        http: Fake client.
    """
    harness = make_harness(database, http)
    harness.run_route(world, make_inbound(make_task(*urls.values())))
    (execution,) = harness.executions
    assert http.calls == []
    assert not NEW_ANNOTATIONS & set(execution.annotations)


def test_records_input_bytes_per_location(
    database: Path, world: list[Backend], urls: dict[str, str], http: FakeHttp
) -> None:
    """Bytes in total, of located inputs, and near each candidate, in order.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
        http: Fake client.
    """
    harness = make_harness(database, http, measure_input_bytes=True)
    routed = harness.run_route(world, make_inbound(make_task(*urls.values())))
    assert [b.id for b in routed] == [
        "zurich",
        "helsinki",
        "mountain_view",
        "sydney",
        "nowhere",
    ]
    (execution,) = harness.executions
    annotations = execution.annotations
    assert annotations["inputs"] == 6
    assert annotations["sized_inputs"] == 4
    # the bucket and the input whose server gave no size
    assert annotations["unsized_inputs"] == 2
    assert annotations["input_bytes"] == 1157
    assert annotations["located_input_bytes"] == 1150
    # in the order of the candidates; null for the one without location
    assert annotations["local_input_bytes"] == [150, 1000, 0, 0, None]
    assert {call.method for call in http.calls} == {"HEAD"}
    assert len(http.calls) == 5
    # no hosts, addresses or URLs in the annotations
    text = repr(annotations)
    assert not any(
        part in text for part in ("http", "9.9.9.9", "2001:", "5.5.5.5", "bucket")
    )


def test_local_distance_widens_the_site(
    database: Path, world: list[Backend], urls: dict[str, str], http: FakeHttp
) -> None:
    """Inputs within `local_distance_km` of a candidate count as local.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
        http: Fake client.
    """
    harness = make_harness(
        database, http, measure_input_bytes=True, local_distance_km=2000
    )
    harness.run_route(world, make_inbound(make_task(*urls.values())))
    (execution,) = harness.executions
    # Zurich and Helsinki are about 1,900 km apart
    assert execution.annotations["local_input_bytes"] == [1150, 1150, 0, 0, None]


def test_answers_are_cached(
    database: Path, world: list[Backend], urls: dict[str, str], http: FakeHttp
) -> None:
    """A second task with the same inputs sends no requests.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
        http: Fake client.
    """
    harness = make_harness(database, http, measure_input_bytes=True)
    task = make_task(*urls.values())
    harness.run_route(world, make_inbound(task))
    (first,) = harness.executions
    harness.run_route(world, make_inbound(task))
    assert len(http.calls) == 5
    second = harness.executions[-1]
    for key in NEW_ANNOTATIONS:
        assert second.annotations[key] == first.annotations[key]


def test_measures_at_most_max_inputs(
    database: Path, world: list[Backend], urls: dict[str, str], http: FakeHttp
) -> None:
    """Inputs beyond `measure_max_inputs` are counted without size.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
        http: Fake client.
    """
    harness = make_harness(
        database, http, measure_input_bytes=True, measure_max_inputs=2
    )
    harness.run_route(world, make_inbound(make_task(*urls.values())))
    (execution,) = harness.executions
    assert len(http.calls) == 2
    assert execution.annotations["sized_inputs"] == 2
    assert execution.annotations["unsized_inputs"] == 4
    assert execution.annotations["input_bytes"] == 150


def test_lists_at_most_16_candidates(
    database: Path, addresses: dict[str, str], places: dict[str, Location]
) -> None:
    """The bytes near candidates cover the first 16; sums are capped.

    Args:
        database: Test database.
        addresses: Addresses in the networks of the test database.
        places: Places of the networks of the test database.
    """
    url_a = f"https://{addresses['zurich']}/a"
    url_b = f"https://{addresses['zurich']}/b"
    http = FakeHttp()
    http.add("HEAD", url_a, headers={"Content-Length": str(MAX_SIZE)})
    http.add("HEAD", url_b, headers={"Content-Length": str(MAX_SIZE)})
    candidates = [
        backend(f"zurich-{index}", f"tes{index}.example.org", places["zurich"])
        for index in range(20)
    ]
    harness = make_harness(database, http, measure_input_bytes=True)
    harness.run_route(candidates, make_inbound(make_task(url_a, url_b)))
    (execution,) = harness.executions
    assert execution.outcome == "ok"
    assert execution.annotations["input_bytes"] == MAX_SIZE
    assert execution.annotations["local_input_bytes"] == [MAX_SIZE] * 16
    assert len(repr(execution.annotations)) < MAX_ANNOTATIONS_SIZE


def make_context(task: Any, http: GuardedClient | None, seconds: float = 10) -> Context:
    """Build the context of a hook call.

    Args:
        task: Task, as submitted (`ctx.original`).
        http: Client of `ctx.http`.
        seconds: Seconds until the deadline.

    Returns:
        Context.
    """
    return Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=Principal(subject="alice"),
        params=EmptyModel(),
        original=task,
        deadline=time.monotonic() + seconds,
        state={},
        request_id="r1",
        http=http,
    )


@pytest.fixture
def plugin(database: Path) -> Iterator[Distance]:
    """Create the plugin with the measurement on and a short time budget.

    Args:
        database: Test database.

    Yields:
        Plugin, closed afterwards.
    """
    plugin = Distance(
        PLUGIN_ID,
        DistanceConfig(
            database=database, measure_input_bytes=True, measure_timeout=0.1
        ),
    )
    yield plugin
    plugin.close()


def test_without_http_client_inputs_are_unsized(
    plugin: Distance, world: list[Backend], urls: dict[str, str]
) -> None:
    """Without `ctx.http` (contexts built by hand), no input has a size.

    Args:
        plugin: Plugin.
        world: Backends.
        urls: Input URLs.
    """
    ctx = make_context(make_task(*urls.values()), None)
    plugin.on_route(world, ctx)
    assert ctx.annotations["sized_inputs"] == 0
    assert ctx.annotations["unsized_inputs"] == 6
    assert ctx.annotations["input_bytes"] == 0
    assert ctx.annotations["local_input_bytes"] == [0, 0, 0, 0, None]


class HangingHttp(FakeHttp):
    """Fake client whose servers never answer: requests end at the deadline.

    Like the guarded client, a request fails once its client's deadline
    (or timeout) has passed.

    Attributes:
        deadlines: Deadlines of the clients of the requests, in order.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Create the client.

        Args:
            kwargs: Arguments of `FakeHttp`.
        """
        super().__init__(**kwargs)
        self.deadlines: list[float | None] = []

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        """Wait until the deadline, then fail.

        Args:
            method: HTTP method.
            url: URL.
            kwargs: Other arguments.

        Raises:
            RequestMaybeSent: Always, at the deadline.
        """
        self.deadlines.append(self.deadline)
        time.sleep(max(min(self.remaining(), 5), 0))
        raise RequestMaybeSent("timed out", reason="read_timeout")


def test_hanging_servers_never_hold_up_routing(
    plugin: Distance, world: list[Backend], urls: dict[str, str]
) -> None:
    """Requests end within `measure_timeout`; routing goes on.

    Args:
        plugin: Plugin.
        world: Backends.
        urls: Input URLs.
    """
    http = HangingHttp()
    ctx = make_context(make_task(*urls.values()), http)
    started = time.monotonic()
    routed = plugin.on_route(world, ctx)
    elapsed = time.monotonic() - started
    assert elapsed < plugin.settings.resolve_timeout + 0.1 + 1
    assert routed[0].id == "zurich"
    assert ctx.annotations["sized_inputs"] == 0
    assert ctx.annotations["unsized_inputs"] == 6
    # the requests' own deadline is the measurement's (0.1 s), not the call's
    assert http.deadlines
    assert all(
        deadline is not None and deadline <= started + elapsed
        for deadline in http.deadlines
    )


def test_never_beyond_half_the_time_left(
    plugin: Distance, world: list[Backend], urls: dict[str, str]
) -> None:
    """The measurement takes at most half of the time left in the step.

    Args:
        plugin: Plugin.
        world: Backends.
        urls: Input URLs.
    """
    plugin.settings = plugin.settings.model_copy(update={"measure_timeout": 60})
    http = HangingHttp()
    ctx = make_context(make_task(*urls.values()), http, seconds=0.4)
    plugin.on_route(world, ctx)
    assert http.deadlines
    assert all(
        deadline is not None and deadline < ctx.deadline for deadline in http.deadlines
    )
    assert ctx.remaining() > 0


def test_private_addresses_allowed_nothing_is_measured(
    database: Path, world: list[Backend], urls: dict[str, str]
) -> None:
    """Where the operator allows private addresses, no request is sent.

    Args:
        database: Test database.
        world: Backends.
        urls: Input URLs.
    """
    http = FakeHttp(allow_private_addresses=True)
    for url in urls.values():
        http.add("HEAD", url, headers={"Content-Length": "1"})
    harness = make_harness(database, http, measure_input_bytes=True)
    harness.run_route(world, make_inbound(make_task(*urls.values())))
    (execution,) = harness.executions
    assert http.calls == []
    assert execution.annotations["sized_inputs"] == 0
    assert execution.annotations["unsized_inputs"] == 6


def test_listed_candidates_match_focas_limit() -> None:
    """`MAX_LISTED_CANDIDATES` is FOCA's limit of annotation lists."""
    ctx = make_context({}, None)
    ctx.record("local_input_bytes", [0] * MAX_LISTED_CANDIDATES)
    with pytest.raises(ValueError, match="at most"):
        ctx.record("local_input_bytes", [0] * (MAX_LISTED_CANDIDATES + 1))


def test_unlocated_tasks_are_not_measured(
    plugin: Distance, world: list[Backend]
) -> None:
    """Tasks without located inputs raise `NotApplicable`, unmeasured.

    Args:
        plugin: Plugin.
        world: Backends.
    """
    http = FakeHttp()
    ctx = make_context(make_task("https://5.5.5.5/f"), http)
    with pytest.raises(NotApplicable):
        plugin.on_route(world, ctx)
    assert http.calls == []
    assert not NEW_ANNOTATIONS & set(ctx.annotations)


def test_probe_keeps_failures_like_lookups(plugin: Distance) -> None:
    """Failed requests are kept for `cache_failure_ttl`, answers longer.

    Args:
        plugin: Plugin.
    """
    settings = plugin.settings
    assert plugin.size_probe.failure_ttl == settings.cache_failure_ttl
    assert plugin.size_probe.ttl == settings.measure_cache_ttl
    assert plugin.size_probe.per_call == settings.measure_threads // 4


def test_only_hosts_resolved_by_the_plugin_are_asked(
    database: Path,
    world: list[Backend],
    addresses: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inputs on hosts the plugin's bounded resolver didn't resolve are unsized.

    So that FOCA's client never resolves names the plugin couldn't (in
    threads the plugin doesn't bound).

    Args:
        database: Test database.
        world: Backends.
        addresses: Addresses in the networks of the test database.
        monkeypatch: Pytest fixture.
    """
    answers = {
        "good.example.org": [addresses["zurich"]],
        "private.example.org": ["10.0.0.1"],
    }

    def getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        """Resolve the test names; fail for others.

        Args:
            host: Host name.
            args: Other arguments.
            kwargs: Other keyword arguments.

        Returns:
            Address infos.

        Raises:
            OSError: The name is unknown.
        """
        if host not in answers:
            raise OSError("unknown")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
            for address in answers[host]
        ]

    monkeypatch.setattr(geo.socket, "getaddrinfo", getaddrinfo)
    urls = [
        "https://good.example.org/a",
        "https://bad.example.org/b",
        "https://private.example.org/c",
    ]
    http = FakeHttp()
    for url in urls:
        http.add("HEAD", url, headers={"Content-Length": "10"})
    harness = make_harness(database, http, measure_input_bytes=True)
    harness.run_route(world, make_inbound(make_task(*urls)))
    (execution,) = harness.executions
    assert [call.url for call in http.calls] == [urls[0]]
    assert execution.annotations["sized_inputs"] == 1
    assert execution.annotations["unsized_inputs"] == 2


def test_hosts_beyond_max_hosts_are_not_asked(
    database: Path, world: list[Backend], addresses: dict[str, str]
) -> None:
    """Inputs on hosts beyond `max_hosts` (not resolved) are unsized.

    Args:
        database: Test database.
        world: Backends.
        addresses: Addresses in the networks of the test database.
    """
    urls = [f"https://{addresses['zurich']}/a", "https://5.5.5.5/b"]
    http = FakeHttp()
    for url in urls:
        http.add("HEAD", url, headers={"Content-Length": "10"})
    harness = make_harness(database, http, measure_input_bytes=True, max_hosts=1)
    harness.run_route(world, make_inbound(make_task(*urls)))
    (execution,) = harness.executions
    assert [call.url for call in http.calls] == [urls[0]]
    assert execution.annotations["unsized_inputs"] == 1
