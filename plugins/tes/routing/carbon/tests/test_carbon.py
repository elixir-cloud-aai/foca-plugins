"""Tests of the plugin `tes.routing.carbon`.

The ranking itself is tested in `test_ranking.py`; these tests cover the
workload of TES tasks, and use FOCA's plugin test kit
(`foca.plugins.testing`): the contract checks, a harness that runs the
plugin through the real engine, and a pipeline that loads the plugin
through its installed entry point, as gateway apps do.
"""

from importlib.metadata import entry_points
import time
from typing import Any

from foca.plugins import Backend, Context, Principal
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

from foca_plugins.tes.routing.carbon import (
    Carbon,
    CarbonConfig,
    CarbonParams,
    Workload,
    ranking,
)

PLUGIN_ID = "tes.routing.carbon"
CONFIG = {"intensities": {"FI": 75.71, "CZ": 480.57}}
BACKENDS = [
    make_backend("cz", labels={"carbon.zone": "CZ"}),
    make_backend("unknown"),
    make_backend("fi", labels={"carbon.zone": "FI"}),
]
PARAMS = CarbonParams(cores=2, memory_gb=8)


def workload(task: Any) -> Workload:
    """Get the workload that the plugin compares for a task.

    Args:
        task: Task, as submitted.

    Returns:
        Workload.
    """
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=Principal(subject="alice"),
        params=PARAMS,
        original=task,
        deadline=time.monotonic() + 10,
        state={},
    )
    return Carbon(PLUGIN_ID, CarbonConfig()).workload(PARAMS, ctx)


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Carbon


def test_plugin_class_is_valid_for_tes_only() -> None:
    """FOCA accepts the class for TES, not for WES."""
    assert check_plugin_class(Carbon, PLUGIN_ID, "tes") is Carbon
    with pytest.raises(ValueError):
        check_plugin_class(Carbon, PLUGIN_ID, "wes")


def test_plugin_class_describes_itself() -> None:
    """The class routes only, describes itself, stores nothing.

    It sends nothing but grid zones to a live provider, if configured.
    """
    assert Carbon.phases() == ("route",)
    title, description = Carbon.summary()
    assert title == (
        "Route TES tasks to the backends with the lowest estimated emissions."
    )
    assert description.startswith("Orders the candidate TES backends")
    assert Carbon.capabilities == frozenset({"routing-by-carbon-emissions"})
    (transfer,) = Carbon.data_transfers
    assert transfer.startswith("Wattnet")
    assert Carbon.data_stored == ()


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks."""
    check_plugin_contract(
        Carbon,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        inbound=make_inbound({"resources": {"cpu_cores": 4, "ram_gb": 16.0}}),
        candidates=BACKENDS,
    )


def test_workload_from_task() -> None:
    """Requested cores and memory of the task count."""
    assert workload({"resources": {"cpu_cores": 16, "ram_gb": 64}}) == Workload(
        cores=16, memory_gb=64, from_request=2
    )
    assert workload({"resources": {"cpu_cores": 4}}) == Workload(
        cores=4, memory_gb=8, from_request=1
    )
    assert workload({"resources": {"ram_gb": 0.5}}) == Workload(
        cores=2, memory_gb=0.5, from_request=1
    )


def test_workload_whole_number_float_cores() -> None:
    """Whole-number floats count as cores, as JSON doesn't tell 8 from 8.0."""
    assert workload({"resources": {"cpu_cores": 8.0}}) == Workload(
        cores=8, memory_gb=8, from_request=1
    )


@pytest.mark.parametrize(
    "task",
    [
        None,
        [],
        {},
        {"resources": None},
        {"resources": []},
        {"resources": {"cpu_cores": 0, "ram_gb": -1}},
        {"resources": {"cpu_cores": True, "ram_gb": False}},
        {"resources": {"cpu_cores": 2.5, "ram_gb": "8"}},
        {"resources": {"cpu_cores": 100000.0001, "ram_gb": 10000000.5}},
        {"resources": {"cpu_cores": 1e300, "ram_gb": None}},
        {"resources": {"cpu_cores": "2", "ram_gb": None}},
        {"resources": {"cpu_cores": -2, "ram_gb": float("nan")}},
        {"resources": {"cpu_cores": 10**400, "ram_gb": 1e300}},
        {"resources": {"cpu_cores": 100001, "ram_gb": float("inf")}},
    ],
)
def test_workload_defaults(task: Any) -> None:
    """Missing, mistyped or out-of-range values take the parameters.

    Args:
        task: Task, as submitted.
    """
    assert workload(task) == Workload(cores=2, memory_gb=8, from_request=0)


def test_harness_ranks_task_workload() -> None:
    """Through the engine, the task's resources decide between backends.

    The efficient backend on the dirtier grid wins for many cores, the
    cleaner grid for much memory.
    """
    efficient = make_backend(
        "efficient",
        labels={"carbon.intensity": "200", "energy.power_per_core": "2"},
    )
    clean = make_backend(
        "clean",
        labels={"carbon.intensity": "100", "energy.power_per_gb": "0.1"},
    )
    harness = PluginHarness(Carbon, config=CONFIG, plugin_id=PLUGIN_ID)
    cores = make_inbound({"resources": {"cpu_cores": 32, "ram_gb": 1}})
    assert harness.run_route([clean, efficient], cores) == [efficient, clean]
    annotations = [e.annotations for e in harness.executions]
    memory = make_inbound({"resources": {"cpu_cores": 1, "ram_gb": 512}})
    assert harness.run_route([efficient, clean], memory) == [clean, efficient]
    annotations += [e.annotations for e in harness.executions]
    assert [(a["cores"], a["memory_gb"], a["from_request"]) for a in annotations] == [
        (32, 1, 2),
        (1, 512, 2),
    ]


INBOUND = make_inbound({"resources": {"cpu_cores": 1, "ram_gb": 4}})
"""Task of 1 core and 4 GB."""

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
        params={"tolerance": tolerance},
        plugin_id=PLUGIN_ID,
    )
    assert [b.id for b in harness.run_route(backends, INBOUND)] == order


def test_pipeline_runs_plugin() -> None:
    """The engine loads the installed plugin, as in a `green` preset.

    The preset's `tolerance` of 0.1 doesn't group FI and CZ, whose
    emissions differ by a factor of about six, so their order is fixed;
    the shuffling within the tolerance is tested above.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG}},
            "presets": {
                "green": [
                    {
                        "id": "route",
                        "alternatives": [
                            {"plugin": PLUGIN_ID, "params": {"tolerance": 0.1}},
                            {"plugin": "foca.routing.ordered"},
                        ],
                    }
                ]
            },
            "client_pipelines": {"enabled": True, "allowed": ["presets"]},
        }
    )
    host = PluginHost(conf, api="tes")
    try:
        task = {"resources": {"cpu_cores": 1}, "tags": {"gateway.pipeline": "green"}}
        run = host.start(
            make_inbound(task), Principal(subject="alice"), request_id="r1"
        )
        run.request()
        routed = run.route(BACKENDS)
        assert [b.id for b in routed] == ["fi", "cz", "unknown"]
        assert [(e.plugin, e.outcome) for e in run.executions] == [(PLUGIN_ID, "ok")]
        # the default backend is the first candidate in, here "cz"
        route = run.provenance()["route"]
        annotations = run.executions[0].annotations
        rates = annotations["rates"]
        default = route["candidates_out"].index(route["candidates_in"][0])
        assert annotations["default_rate_estimate"] == rates[default]
        assert annotations["chosen_rate_estimate"] == rates[0]
        assert annotations["default_rate_estimate"] > rates[0]
    finally:
        host.close()


INTENSITIES = {"FI": 75.71, "CZ": 480.57, "DE": 333.77}
"""Intensities of the test of an earlier routing step."""

TIER = {"tier": "a"}
"""Label that the earlier routing step keeps."""


def test_pipeline_default_after_earlier_routing_step() -> None:
    """With an earlier routing step, its first backend is the default.

    The provenance's `route.candidates_in` is the order before the whole
    phase, so the estimate must come from the plugin, not from it: here
    FOCA's ordered routing keeps only the labelled backends, so the carbon
    step's first candidate is "de", not "cz".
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
    host = PluginHost(conf, api="tes")
    try:
        run = host.start(INBOUND, Principal(subject="alice"), request_id="r1")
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
