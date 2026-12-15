"""Tests of the plugin `generic.routing.carbon`.

The ranking itself is tested in `test_ranking.py`; these tests use FOCA's
plugin test kit (`foca.plugins.testing`): the contract checks, a harness
that runs the plugin through the real engine, and a pipeline that loads
the plugin through its installed entry point, as gateway apps do.
"""

from importlib.metadata import entry_points
from inspect import signature
from typing import Any

from foca.plugins import Backend, InboundRequest, Principal
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import (
    PluginHarness,
    check_plugin_contract,
    make_backend,
    make_inbound,
)
import pytest

from foca_plugins.generic.routing.carbon import Carbon, ranking

PLUGIN_ID = "generic.routing.carbon"
CONFIG = {"intensities": {"FI": 75.71, "CZ": 480.57}}
BACKENDS = [
    make_backend("cz", labels={"carbon.zone": "CZ"}),
    make_backend("unknown"),
    make_backend("fi", labels={"carbon.zone": "FI"}),
]

WES_KIT = "api" in signature(make_inbound).parameters
"""Whether FOCA's test kit builds requests of other APIs than TES.

FOCA 0.23 added WES gateways (WES requests in the engine, WES backend
lists) and WES requests in the test kit (`make_inbound(api=)`); with
earlier FOCA, gateways and tests are TES only.
"""

APIS = [
    "tes",
    pytest.param(
        "wes",
        marks=pytest.mark.skipif(
            not WES_KIT, reason="FOCA's test kit builds WES requests from 0.23 on"
        ),
    ),
]
"""APIs whose requests the tests run the plugin on."""


def inbound(api: str) -> InboundRequest:
    """Build a minimal inbound request of an API.

    Args:
        api: API of a gateway app; other than `tes` only if `WES_KIT`.

    Returns:
        Inbound request, with FOCA's default payload of the API.
    """
    if api == "tes":
        return make_inbound()
    # Passed as a mapping: the keyword exists only from FOCA 0.23 on, and
    # mypy runs against every supported FOCA version
    kwargs: dict[str, Any] = {"api": api}
    return make_inbound(**kwargs)


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Carbon


@pytest.mark.parametrize("api", ["tes", "wes"])
def test_plugin_class_is_valid(api: str) -> None:
    """FOCA accepts the class for every API.

    Args:
        api: API of a gateway app.
    """
    assert check_plugin_class(Carbon, PLUGIN_ID, api) is Carbon


def test_plugin_class_describes_itself() -> None:
    """The class routes only, describes itself, stores nothing.

    It sends nothing but grid zones to a live provider, if configured.
    """
    assert Carbon.phases() == ("route",)
    title, description = Carbon.summary()
    assert title == "Route to the backends with the lowest estimated emissions first."
    assert description.startswith("Orders the candidate backends")
    assert Carbon.capabilities == frozenset({"routing-by-carbon-emissions"})
    (transfer,) = Carbon.data_transfers
    assert transfer.startswith("Wattnet")
    assert Carbon.data_stored == ()


@pytest.mark.parametrize("api", APIS)
def test_plugin_meets_contract(api: str) -> None:
    """The plugin passes FOCA's contract checks.

    Args:
        api: API of a gateway app.
    """
    check_plugin_contract(
        Carbon, config=CONFIG, api=api, plugin_id=PLUGIN_ID, candidates=BACKENDS
    )


@pytest.mark.parametrize(
    ("params", "order", "cores", "memory_gb"),
    [
        ({}, ["cores", "memory"], 1, 4),
        ({"cores": 1, "memory_gb": 64}, ["memory", "cores"], 1, 64),
        ({"cores": 16, "memory_gb": 1}, ["cores", "memory"], 16, 1),
    ],
)
def test_harness_ranks_reference_workload(
    params: dict[str, float], order: list[str], cores: float, memory_gb: float
) -> None:
    """Through the engine, the reference workload of the parameters counts.

    The backends are on the same grid but differ in power per core and per
    GB, so the workload decides between them; the request (64 cores) does
    not count.

    Args:
        params: Parameters of the step.
        order: Expected order of the backends.
        cores: Cores of the workload compared.
        memory_gb: Memory of the workload compared, in GB.
    """
    backends = [
        make_backend(
            "memory",
            labels={
                "carbon.intensity": "100",
                "energy.power_per_core": "20",
                "energy.power_per_gb": "0.1",
            },
        ),
        make_backend(
            "cores",
            labels={
                "carbon.intensity": "100",
                "energy.power_per_core": "2",
                "energy.power_per_gb": "2",
            },
        ),
    ]
    harness = PluginHarness(Carbon, config={}, params=params, plugin_id=PLUGIN_ID)
    request = make_inbound({"resources": {"cpu_cores": 64}})
    assert [b.id for b in harness.run_route(backends, request)] == order
    ((phase, outcome, annotations),) = [
        (e.phase, e.outcome, e.annotations) for e in harness.executions
    ]
    assert (phase, outcome) == ("route", "ok")
    assert annotations["cores"] == cores
    assert annotations["memory_gb"] == memory_gb
    assert annotations["from_request"] == 0


INBOUND = make_inbound()
"""Request; its content doesn't count, the parameters say 1 core and 4 GB."""

LABELED = make_backend(
    "labeled",
    labels={
        "carbon.intensity": "100",
        "energy.pue": "1.0",
        "energy.power_per_core": "10",
        "energy.power_per_gb": "1",
    },
)
"""Backend with all labels: 1 core and 4 GB take 14 W, 1.4 gCO2e/h."""


def defaulted(label: str) -> Backend:
    """Build a backend on a cleaner grid that lacks one energy label.

    Args:
        label: Energy label left out, so that the setting of the same name
            counts.

    Returns:
        Backend whose other values are those of `LABELED`, but for a
        carbon intensity of 80 gCO2e/kWh.
    """
    labels = dict(LABELED.labels, **{"carbon.intensity": "80"})
    del labels[label]
    return make_backend("defaulted", labels=labels)


@pytest.mark.parametrize(
    ("label", "setting", "greener"),
    [
        ("energy.pue", {"pue": 1.2}, "defaulted"),
        ("energy.pue", {"pue": 1.3}, "labeled"),
        ("energy.power_per_core", {"power_per_core": 10}, "defaulted"),
        ("energy.power_per_core", {"power_per_core": 20}, "labeled"),
        ("energy.power_per_gb", {"power_per_gb": 1}, "defaulted"),
        ("energy.power_per_gb", {"power_per_gb": 5}, "labeled"),
    ],
)
def test_harness_applies_energy_settings(
    label: str, setting: dict[str, float], greener: str
) -> None:
    """Settings of PUE and power count for backends without the label.

    Args:
        label: Energy label that one backend lacks.
        setting: Admin setting of the same value.
        greener: Backend that the setting makes come first.
    """
    harness = PluginHarness(
        Carbon,
        config=setting,
        params={"cores": 1, "memory_gb": 4},
        plugin_id=PLUGIN_ID,
    )
    routed = harness.run_route([LABELED, defaulted(label)], INBOUND)
    assert routed[0].id == greener


class Reversing:
    """Stand-in for `random.SystemRandom` that reverses instead of shuffling."""

    def shuffle(self, items: list[Any]) -> None:
        """Reverse a list in place.

        Args:
            items: List.
        """
        items.reverse()


@pytest.mark.parametrize(
    ("tolerance", "order"),
    [(0, ["a", "b", "c"]), (0.1, ["b", "a", "c"]), (1, ["c", "b", "a"])],
)
def test_harness_spreads_within_tolerance(
    monkeypatch: pytest.MonkeyPatch, tolerance: float, order: list[str]
) -> None:
    """Backends within `tolerance` of each other are shuffled.

    Args:
        monkeypatch: Pytest fixture to patch the randomness.
        tolerance: Parameter of the step.
        order: Expected order, with shuffling replaced by reversing.
    """
    monkeypatch.setattr(ranking, "SystemRandom", Reversing)
    backends = [
        make_backend(name, labels={"carbon.intensity": intensity})
        for name, intensity in [("a", "100"), ("b", "105"), ("c", "150")]
    ]
    harness = PluginHarness(
        Carbon,
        config={},
        params={"cores": 1, "memory_gb": 4, "tolerance": tolerance},
        plugin_id=PLUGIN_ID,
    )
    assert [b.id for b in harness.run_route(backends, INBOUND)] == order


def make_host(config: dict[str, Any], api: str) -> PluginHost:
    """Create a plugin host that loads the installed plugin.

    Args:
        config: Admin settings of the plugin.
        api: API of the gateway app.

    Returns:
        Host whose default pipeline routes with the plugin, falling back to
        FOCA's ordered routing.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": config}},
            "pipeline": [
                {
                    "id": "route",
                    "alternatives": [
                        {"plugin": PLUGIN_ID},
                        {"plugin": "foca.routing.ordered"},
                    ],
                }
            ],
        }
    )
    return PluginHost(conf, api=api)


@pytest.mark.parametrize("api", APIS)
def test_pipeline_runs_plugin(api: str) -> None:
    """The engine loads the installed plugin and routes with it.

    Args:
        api: API of a gateway app.
    """
    host = make_host(CONFIG, api)
    try:
        run = host.start(inbound(api), Principal(subject="alice"), request_id="r1")
        run.request()
        routed = run.route(BACKENDS)
        assert [b.id for b in routed] == ["fi", "cz", "unknown"]
        route = run.provenance()["route"]
        assert route["candidates_out"] == ["fi", "cz", "unknown"]
        # the default backend is the first candidate in, here "cz"
        annotations = run.executions[0].annotations
        rates = annotations["rates"]
        default = route["candidates_out"].index(route["candidates_in"][0])
        assert annotations["default_rate_estimate"] == rates[default]
        assert annotations["chosen_rate_estimate"] == rates[0]
        assert annotations["default_rate_estimate"] > rates[0]
    finally:
        host.close()


@pytest.mark.parametrize("api", APIS)
def test_pipeline_falls_back_without_intensities(api: str) -> None:
    """Without known intensities, the next alternative routes.

    Args:
        api: API of a gateway app.
    """
    host = make_host({}, api)
    try:
        run = host.start(inbound(api), Principal(subject="alice"), request_id="r1")
        run.request()
        assert [b.id for b in run.route(BACKENDS)] == ["cz", "unknown", "fi"]
        assert [(e.plugin, e.outcome) for e in run.executions] == [
            (PLUGIN_ID, "not_applicable"),
            ("foca.routing.ordered", "ok"),
        ]
    finally:
        host.close()


INTENSITIES = {"FI": 75.71, "CZ": 480.57, "DE": 333.77}
"""Intensities of the test of an earlier routing step."""

TIER = {"tier": "a"}
"""Label that the earlier routing step keeps."""


@pytest.mark.parametrize("api", APIS)
def test_pipeline_default_after_earlier_routing_step(api: str) -> None:
    """With an earlier routing step, its first backend is the default.

    The provenance's `route.candidates_in` is the order before the whole
    phase, so the estimate must come from the plugin, not from it: here
    FOCA's ordered routing keeps only the labelled backends, so the carbon
    step's first candidate is "de", not "cz".

    Args:
        api: API of a gateway app.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": {"intensities": INTENSITIES}}},
            "pipeline": [
                {
                    "id": "default-order",
                    "alternatives": [
                        {"plugin": "foca.routing.ordered", "params": {"labels": TIER}}
                    ],
                },
                {"id": "route", "alternatives": [{"plugin": PLUGIN_ID}]},
            ],
        }
    )
    host = PluginHost(conf, api=api)
    try:
        run = host.start(inbound(api), Principal(subject="alice"), request_id="r1")
        run.request()
        backends = [
            make_backend("cz", labels={"carbon.zone": "CZ"}),
            make_backend("de", labels={"carbon.zone": "DE", **TIER}),
            make_backend("fi", labels={"carbon.zone": "FI", **TIER}),
        ]
        assert [b.id for b in run.route(backends)] == ["fi", "de"]
        assert run.provenance()["route"]["candidates_in"][0] == "cz"
        annotations = run.executions[-1].annotations
        watts = 12 + 4 * 0.3725
        assert annotations["default_rate_estimate"] == round(
            watts * 1.56 * INTENSITIES["DE"] / 1000, 3
        )
        assert annotations["chosen_rate_estimate"] == round(
            watts * 1.56 * INTENSITIES["FI"] / 1000, 3
        )
    finally:
        host.close()
