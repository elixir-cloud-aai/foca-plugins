"""Tests of the plugin `generic.routing.carbon`.

The ranking itself is tested in `test_ranking.py`; these tests use FOCA's
plugin test kit (`foca.plugins.testing`): the contract checks, a harness
that runs the plugin through the real engine, and a pipeline that loads
the plugin through its installed entry point, as gateway apps do.
"""

from importlib.metadata import entry_points
from inspect import signature
from typing import Any

from foca.plugins import InboundRequest, Principal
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

from foca_plugins.generic.routing.carbon import Carbon

PLUGIN_ID = "generic.routing.carbon"
CONFIG = {"intensities": {"FI": 75.71, "CZ": 480.57}}
BACKENDS = [
    make_backend("cz", labels={"carbon.zone": "CZ"}),
    make_backend("unknown"),
    make_backend("fi", labels={"carbon.zone": "FI"}),
]

WES_KIT = "api" in signature(make_inbound).parameters
"""Whether FOCA's test kit builds requests of other APIs than TES.

FOCA 0.23 added WES requests to the test kit (`make_inbound(api=)`) and the
engine; with earlier FOCA, the plugin runs for any API, but only TES
requests can be built in tests.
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
    """The class routes only, describes itself, sends and stores nothing."""
    assert Carbon.phases() == ("route",)
    title, description = Carbon.summary()
    assert title == "Route to the backends with the lowest estimated emissions first."
    assert description.startswith("Orders the candidate backends")
    assert Carbon.capabilities == frozenset({"routing-by-carbon-intensity"})
    assert Carbon.data_transfers == ()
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


def test_harness_ranks_reference_workload() -> None:
    """Through the engine, the reference workload of the parameters counts."""
    harness = PluginHarness(
        Carbon,
        config=CONFIG,
        params={"cores": 4, "memory_gb": 16},
        plugin_id=PLUGIN_ID,
    )
    routed = harness.run_route(BACKENDS, make_inbound({"resources": {"cpu_cores": 64}}))
    assert [b.id for b in routed] == ["fi", "cz", "unknown"]
    ((phase, outcome, annotations),) = [
        (e.phase, e.outcome, e.annotations) for e in harness.executions
    ]
    assert (phase, outcome) == ("route", "ok")
    assert annotations["cores"] == 4
    assert annotations["memory_gb"] == 16
    assert annotations["from_request"] == 0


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
        assert run.provenance()["route"]["candidates_out"] == ["fi", "cz", "unknown"]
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
