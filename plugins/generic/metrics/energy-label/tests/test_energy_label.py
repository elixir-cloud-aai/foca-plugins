"""Tests of the plugin `generic.metrics.energy-label`.

The grading itself is tested in `test_grading.py`; these tests cover the
plugin class, its settings, its hooks and its loading through the installed
entry point, as gateway apps load it, with the event of finished tasks that
proTES passes (read-only mappings and tuples).
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.metadata import entry_points
import time
from typing import Any

from foca.plugins import Context, FrozenMapping, Principal
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import check_plugin_contract, make_inbound
from pydantic import ValidationError
import pytest

from foca_plugins.generic.metrics.energy_label import (
    EnergyLabel,
    EnergyLabelConfig,
    EnergyLabelParams,
)
from foca_plugins.generic.metrics.energy_label.grading import BASIS

PLUGIN_ID = "generic.metrics.energy-label"
CONFIG = {"min_peers": 5, "window": 50}


def freeze(value: Any) -> Any:
    """Get a read-only copy of JSON-like data, as proTES passes events.

    Args:
        value: Data.

    Returns:
        Mappings as `FrozenMapping`, lists as tuples, at every level.
    """
    if isinstance(value, dict):
        return FrozenMapping({key: freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class Finished:
    """Finished task, with the attributes of proTES' `TaskFinished` used here.

    Attributes:
        task_id: Identifier of the task.
        user_id: Owner of the task.
        energy_kwh: Energy of the footprint (after PUE 2).
        g_co2e: Emissions of the footprint.
        tool: Tool of the task.
        footprint: Footprint, from `energy_kwh` and `g_co2e` if not given.
    """

    task_id: Any
    user_id: str | None = "alice"
    energy_kwh: float = 0.2
    g_co2e: float | None = 50.0
    tool: Any = field(
        default_factory=lambda: freeze(
            {"identifiers": ["https://bio.tools/bwa"], "version": "0.7.17"}
        )
    )
    footprint: Any = None

    def __post_init__(self) -> None:
        """Build the footprint, as proTES records it."""
        if self.footprint is None:
            object.__setattr__(
                self,
                "footprint",
                freeze(
                    {
                        "estimate": "allocation-based",
                        "parameters": {"pue": 2.0},
                        "energy_kwh": self.energy_kwh,
                        "g_co2e": self.g_co2e,
                    }
                ),
            )


@dataclass(frozen=True)
class Bare:
    """Finished task of a gateway without tool or footprint.

    Attributes:
        task_id: Identifier of the task.
    """

    task_id: str


@pytest.fixture
def host() -> Iterator[PluginHost]:
    """Create a plugin host that loads the installed plugin, as proTES does.

    Yields:
        Host with the plugin available, in no pipeline.
    """
    conf = PluginsConfig.model_validate(
        {"available": {PLUGIN_ID: {"config": CONFIG}}, "pipeline": []}
    )
    host = PluginHost(conf, api="tes")
    yield host
    host.close()


def make_plugin() -> EnergyLabel:
    """Create the plugin with `CONFIG`.

    Returns:
        Plugin.
    """
    return EnergyLabel(PLUGIN_ID, EnergyLabelConfig(**CONFIG))


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is EnergyLabel


@pytest.mark.parametrize("api", ["tes", "wes"])
def test_plugin_class_is_valid(api: str) -> None:
    """FOCA accepts the class for every API.

    Args:
        api: API of a gateway app.
    """
    assert check_plugin_class(EnergyLabel, PLUGIN_ID, api) is EnergyLabel
    assert EnergyLabel.phases() == ("request",)
    title, description = EnergyLabel.summary()
    assert title == "Grade the requested energy and CO2e of finished tasks."
    assert description.startswith("Grades each finished task")


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(EnergyLabel, config=CONFIG, plugin_id=PLUGIN_ID)


def test_plugin_lists_stored_data() -> None:
    """Clients and FOCA's store warnings learn what the plugin keeps."""
    assert len(EnergyLabel.data_stored) == 3
    assert "owner" in EnergyLabel.data_stored[0]
    assert EnergyLabel.data_stored[2].startswith("Per owner, by a hash")


def test_pipeline_step_keeps_requests() -> None:
    """Listed as a pipeline step, the plugin leaves requests as they are."""
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG}},
            "pipeline": [{"id": "label", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    try:
        run = host.start(
            make_inbound({"name": "task"}), Principal(subject="alice"), request_id="r1"
        )
        assert run.request().payload == {"name": "task"}
        assert [(e.phase, e.outcome) for e in run.executions] == [("request", "ok")]
    finally:
        host.close()


def test_settings_have_defaults() -> None:
    """Admin settings and parameters are optional."""
    config = make_plugin().grader.config
    assert (config.min_peers, config.min_owners, config.window) == (5, 5, 50)
    defaults = EnergyLabel(PLUGIN_ID, EnergyLabelConfig()).grader.config
    assert (defaults.min_peers, defaults.min_owners, defaults.window) == (20, 5, 100)
    assert EnergyLabelParams().model_dump() == {}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (EnergyLabelConfig, {"min_peers": 0}),
        (EnergyLabelConfig, {"other": "value"}),
        (EnergyLabelParams, {"other": "value"}),
    ],
)
def test_settings_are_validated(model: Any, data: dict[str, Any]) -> None:
    """Invalid or unknown settings are refused.

    Args:
        model: Settings model.
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_on_request_does_nothing() -> None:
    """In a request pipeline, the plugin changes and records nothing."""
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=Principal(subject="alice"),
        params=EnergyLabelParams(),
        original={"name": "task"},
        deadline=time.monotonic() + 10,
        state={},
        request_id="r1",
    )
    request = make_inbound({"name": "task"})
    make_plugin().on_request(request, ctx)
    assert request == make_inbound({"name": "task"})
    assert ctx.annotations == {}


@pytest.mark.parametrize("task_id", [None, "", 42])
def test_on_task_finished_needs_task_id(host: PluginHost, task_id: Any) -> None:
    """Events without task identifier get no note.

    Args:
        host: Plugin host.
        task_id: Invalid identifier.
    """
    store = host.store(PLUGIN_ID)
    assert make_plugin().on_task_finished(Finished(task_id), store) is None


def test_on_task_finished_needs_store() -> None:
    """Without store, there are no peers and no note."""
    assert make_plugin().on_task_finished(Finished("t"), None) is None


def test_on_task_finished_reads_events_without_attributes(host: PluginHost) -> None:
    """Events of gateways without tool or footprint get no note.

    Args:
        host: Plugin host.
    """
    assert make_plugin().on_task_finished(Bare("t"), host.store(PLUGIN_ID)) is None


def test_loaded_plugin_grades_finished_tasks(host: PluginHost) -> None:
    """Loaded as gateways do, the plugin grades tasks against earlier ones.

    Args:
        host: Plugin host.
    """
    plugin = host.plugins[PLUGIN_ID].instance
    assert isinstance(plugin, EnergyLabel)
    deadline = time.monotonic() + 10
    for index in range(5):
        event = Finished(f"t{index}", f"user{index}", 0.1 * (index + 1))
        assert plugin.on_task_finished(event, host.store(PLUGIN_ID, deadline)) is None
    note = plugin.on_task_finished(
        Finished("big", energy_kwh=10.0, g_co2e=None),
        host.store(PLUGIN_ID, deadline),
    )
    assert note is not None
    assert note == {
        "basis": BASIS,
        "class": "https://bio.tools/bwa@0.7.17",
        "scale": note["scale"],
        "requested_energy": {
            "grade": "G",
            "peers": 5,
            "value_kwh": 5.0,
        },
    }
    again = plugin.on_task_finished(
        Finished("big", energy_kwh=0.0), host.store(PLUGIN_ID, deadline)
    )
    assert again == note


def test_on_task_finished_skips_other_estimates(host: PluginHost) -> None:
    """Footprints that aren't allocation-based estimates get no note.

    Args:
        host: Plugin host.
    """
    event = Finished("t", footprint=freeze({"estimate": "measured"}))
    assert make_plugin().on_task_finished(event, host.store(PLUGIN_ID)) is None
