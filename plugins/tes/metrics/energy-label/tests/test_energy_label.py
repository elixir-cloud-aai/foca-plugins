"""Tests of the plugin `tes.metrics.energy-label`.

The grading itself is tested in `test_grading.py`; these tests cover the
classes of TES tasks, the plugin class and its loading through the installed
entry point, as gateway apps load it. The events have the shape of proTES'
`TaskFinished` (all its fields, read-only), and the notes are checked as
proTES checks the answers of `on_task_finished`.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import entry_points
import json
import time
from typing import Any

from foca.plugins import Context, FrozenMapping, Principal, Store
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import check_plugin_contract, make_inbound
from pydantic import ValidationError
import pytest

from foca_plugins.tes.metrics.energy_label import (
    EnergyLabel,
    EnergyLabelConfig,
    EnergyLabelParams,
    class_tool,
)

PLUGIN_ID = "tes.metrics.energy-label"
CONFIG = {"min_peers": 5, "window": 50}

MAX_NOTE_SIZE = 2048
"""Default of proTES' `custom.task_events.max_note_size`, in bytes."""

BIOTOOLS = "https://bio.tools/bwa"
RRID = "https://identifiers.org/RRID/RRID:SCR_010910"
REPOSITORY = "quay.io/biocontainers/bwa"
IMAGE = f"docker://{REPOSITORY}"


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


def make_tool(
    *identifiers: str, repository: str = REPOSITORY, version: str | None = "0.7.17"
) -> Mapping[str, Any]:
    """Build the tool of an event, as proTES derives it from a task.

    Args:
        identifiers: Identifiers from the task's tags (bio.tools, RRID).
        repository: Image repository.
        version: Version from the image tag; `None` for images with a
            digest, the tag `latest` or no tag.

    Returns:
        Tool, read-only, with the image repository as last identifier.
    """
    tool = freeze(
        {
            "name": repository.rsplit("/", 1)[-1],
            "repository": repository,
            "version": version,
            "package_version": None if version is None else f"{version}--h5bf99c6_8",
            "identifiers": [*identifiers, f"docker://{repository}"],
        }
    )
    assert isinstance(tool, Mapping)
    return tool


@dataclass(frozen=True, kw_only=True)
class TaskFinished:
    """Finished task: the fields of proTES' `pro_tes.events.TaskFinished`.

    Attributes:
        task_id: Identifier of the task.
        user_id: Owner of the task.
        acting_for: User that the owning service client ran the task for.
        backend: URL of the TES instance.
        state: Final state at the TES instance.
        start_time: Start of the first attempt.
        end_time: End of the last attempt.
        run_seconds: Run time.
        resources: Requested resources.
        plugins: Plugins that ran when the task was created.
        footprint: Allocation-based estimate of energy and emissions.
        tool: Tool of the task; `None` unless the task completed and its
            image is in a trusted namespace.
    """

    task_id: str
    user_id: str | None
    acting_for: str | None
    backend: str
    state: str
    start_time: datetime | None
    end_time: datetime | None
    run_seconds: float | None
    resources: Mapping[str, Any]
    plugins: tuple[str, ...]
    footprint: Mapping[str, Any] | None
    tool: Mapping[str, Any] | None


def make_event(task_id: str = "task", **fields: Any) -> TaskFinished:
    """Build the event of a completed task.

    Args:
        task_id: Identifier of the task.
        fields: Fields that differ from the defaults, and `energy_kwh`, the
            energy of the footprint (after PUE 2).

    Returns:
        Event.
    """
    energy = fields.pop("energy_kwh", 0.2)
    values: dict[str, Any] = {
        "user_id": "alice",
        "acting_for": None,
        "backend": "https://tes.example.org",
        "state": "COMPLETE",
        "start_time": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        "end_time": datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
        "run_seconds": 3600.0,
        "resources": freeze(
            {"cpu_cores": 4, "ram_gb": 8.0, "disk_gb": None, "preemptible": False}
        ),
        "plugins": (),
        "footprint": freeze(
            {
                "estimate": "allocation-based",
                "parameters": {"pue": 2.0},
                "energy_kwh": energy,
                "g_co2e": 50.0,
            }
        ),
        "tool": make_tool(),
        **fields,
    }
    return TaskFinished(task_id=task_id, **values)


def note_size(note: Any) -> int:
    """Check a note as proTES does, and get its size.

    Args:
        note: Answer of the hook, other than `None`.

    Returns:
        Size as compact JSON (UTF-8), in bytes.
    """
    assert type(note) is dict
    text = json.dumps(note, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return len(text.encode())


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


@pytest.fixture
def store(host: PluginHost) -> Store:
    """Get the plugin's store.

    Args:
        host: Plugin host.

    Returns:
        Store, as proTES passes it to the hook.
    """
    return host.store(PLUGIN_ID, deadline=time.monotonic() + 30)


@pytest.fixture
def plugin(host: PluginHost) -> EnergyLabel:
    """Get the plugin as loaded by the host.

    Args:
        host: Plugin host.

    Returns:
        Plugin.
    """
    instance = host.plugins[PLUGIN_ID].instance
    assert isinstance(instance, EnergyLabel)
    return instance


def add_peers(plugin: EnergyLabel, store: Store, **fields: Any) -> None:
    """Let one task each of five other owners finish.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
        fields: Fields of the events that differ from the defaults.
    """
    for index in range(5):
        event = make_event(f"peer{index}", **{"user_id": f"user{index}", **fields})
        assert plugin.on_task_finished(event, store) is None


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is EnergyLabel


def test_plugin_class_is_valid() -> None:
    """FOCA accepts the class for TES gateways."""
    assert check_plugin_class(EnergyLabel, PLUGIN_ID, "tes") is EnergyLabel
    assert EnergyLabel.apis == {"tes"}
    assert EnergyLabel.phases() == ("request",)
    title, description = EnergyLabel.summary()
    assert title == "Grade the requested energy and CO2e of finished TES tasks."
    assert description.startswith("Grades each completed TES task")


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(EnergyLabel, config=CONFIG, plugin_id=PLUGIN_ID)


def test_plugin_declares_stored_data() -> None:
    """The plugin declares its data, so that proTES asks for a key secret."""
    assert len(EnergyLabel.data_stored) == 3
    assert "owner" in EnergyLabel.data_stored[0]
    assert EnergyLabel.data_stored[2].startswith("Per owner, by a hash")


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


def test_on_request_does_nothing(plugin: EnergyLabel) -> None:
    """In a request pipeline, the plugin changes and records nothing.

    Args:
        plugin: Plugin.
    """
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
    plugin.on_request(request, ctx)
    assert request == make_inbound({"name": "task"})
    assert ctx.annotations == {}


@pytest.mark.parametrize(
    ("identifiers", "expected"),
    [
        ([BIOTOOLS, RRID, IMAGE], BIOTOOLS),
        ([RRID, IMAGE], RRID),
        ([IMAGE], IMAGE),
        # by kind, not by position
        ([IMAGE, RRID, BIOTOOLS], BIOTOOLS),
        (["https://example.org/bwa", 42, IMAGE], IMAGE),
    ],
)
def test_class_prefers_tool_tags(identifiers: list[Any], expected: str) -> None:
    """The class is the bio.tools, else the RRID identifier, else the image.

    Args:
        identifiers: Identifiers of the event's tool.
        expected: Identifier of the class.
    """
    tool = freeze({"identifiers": identifiers, "version": "0.7.17"})
    assert class_tool(tool) == {"identifiers": (expected,), "version": "0.7.17"}


@pytest.mark.parametrize(
    ("repository", "expected"),
    [
        ("ubuntu", "docker.io/library/ubuntu"),
        ("library/ubuntu", "docker.io/library/ubuntu"),
        ("docker.io/ubuntu", "docker.io/library/ubuntu"),
        ("index.docker.io/library/ubuntu", "docker.io/library/ubuntu"),
        ("registry-1.docker.io/library/ubuntu", "docker.io/library/ubuntu"),
        ("biocontainers/bwa", "docker.io/biocontainers/bwa"),
        ("Docker.io/biocontainers/bwa", "docker.io/biocontainers/bwa"),
        ("Quay.io/biocontainers/bwa", "quay.io/biocontainers/bwa"),
        ("localhost/bwa", "localhost/bwa"),
        ("registry:5000/bwa", "registry:5000/bwa"),
        # a path at Docker Hub, although it looks like a host
        ("docker.io/quay.io/bwa", "docker.io/quay.io/bwa"),
    ],
)
def test_image_spellings_share_a_class(repository: str, expected: str) -> None:
    """The class of an image doesn't depend on how the task names it.

    Args:
        repository: Image repository, as in the task.
        expected: Repository of the class.
    """
    tool = class_tool(make_tool(repository=repository))
    assert tool == {"identifiers": (f"docker://{expected}",), "version": "0.7.17"}


@pytest.mark.parametrize(
    "tool",
    [
        None,
        "bwa",
        {},
        {"identifiers": None},
        {"identifiers": BIOTOOLS},
        {"identifiers": []},
        {"identifiers": ["https://example.org/bwa"]},
    ],
)
def test_class_needs_known_identifier(tool: Any) -> None:
    """Tools without an identifier of a known kind have no class.

    Args:
        tool: Tool of the event.
    """
    assert class_tool(freeze(tool)) is None


def test_task_is_graded_within_tool(plugin: EnergyLabel, store: Store) -> None:
    """A task is graded against tasks of its tool, also of other images.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    other_image = make_tool(BIOTOOLS, repository="biocontainers/bwa")
    add_peers(plugin, store, tool=other_image)
    note = plugin.on_task_finished(
        make_event(energy_kwh=10.0, tool=make_tool(BIOTOOLS)), store
    )
    assert note is not None
    assert note["class"] == f"{BIOTOOLS}@0.7.17"
    assert note["requested_energy"] == {"grade": "G", "peers": 5, "value_kwh": 5.0}
    assert note["co2e"]["peers"] == 5


def test_task_without_tool_tags_is_graded_within_image(
    plugin: EnergyLabel, store: Store
) -> None:
    """Without tool tags, the class is the image repository and version.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    add_peers(plugin, store)
    note = plugin.on_task_finished(make_event("same"), store)
    assert note is not None
    assert note["class"] == f"{IMAGE}@0.7.17"
    # other versions, unknown versions and tool tags are other classes
    for index, tool in enumerate(
        [make_tool(version="0.7.18"), make_tool(version=None), make_tool(BIOTOOLS)]
    ):
        event = make_event(f"other{index}", tool=tool)
        assert plugin.on_task_finished(event, store) is None


def test_users_of_a_service_client_are_one_owner(
    plugin: EnergyLabel, store: Store
) -> None:
    """Tasks of one service client give no grades, whoever it acts for.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    for index in range(10):
        event = make_event(
            f"run{index}", user_id="wes-client", acting_for=f"user{index}"
        )
        assert plugin.on_task_finished(event, store) is None
    # to another owner, the client's tasks are those of a single owner
    assert plugin.on_task_finished(make_event("task"), store) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"tool": None},
        {"footprint": None},
        {"task_id": ""},
        {"task_id": None},
        {"state": "EXECUTOR_ERROR"},
    ],
)
def test_other_tasks_get_no_note(
    plugin: EnergyLabel, store: Store, fields: dict[str, Any]
) -> None:
    """Tasks that didn't complete, or lack a tool or estimate, get no note.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
        fields: Fields of the event.
    """
    add_peers(plugin, store)
    assert plugin.on_task_finished(make_event("good"), store) is not None
    assert plugin.on_task_finished(make_event(**fields), store) is None


def test_failed_tasks_are_no_peers(plugin: EnergyLabel, store: Store) -> None:
    """Tasks that didn't complete don't count as peers of later tasks.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    add_peers(plugin, store, state="SYSTEM_ERROR")
    assert plugin.on_task_finished(make_event(), store) is None


def test_no_note_without_store_or_fields(plugin: EnergyLabel, store: Store) -> None:
    """Without store, or for events of other shapes, there is no note.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    assert plugin.on_task_finished(make_event(), None) is None
    assert plugin.on_task_finished(object(), store) is None


def test_notes_meet_gateway_contract(plugin: EnergyLabel, store: Store) -> None:
    """Notes are JSON objects within proTES' default size, also repeated ones.

    The tool has the longest identifiers and version that proTES derives: an
    image repository of 255 characters and a tag of 128.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    tool = make_tool(repository="r" * 255, version="v" * 128)
    add_peers(plugin, store, tool=tool)
    event = make_event(energy_kwh=1.23456789e-05, tool=tool)
    note = plugin.on_task_finished(event, store)
    assert {"requested_energy", "co2e"} <= set(note or {})
    assert note_size(note) <= MAX_NOTE_SIZE / 2
    # delivered again: the same note, although there are more peers now
    again = plugin.on_task_finished(event, store)
    assert again == note
    assert note_size(again) == note_size(note)


def test_notes_name_no_users_or_tasks(plugin: EnergyLabel, store: Store) -> None:
    """Notes hold nothing of other users' tasks, owners or task identifiers.

    Args:
        plugin: Plugin.
        store: Store of the plugin.
    """
    add_peers(plugin, store, acting_for="carol")
    note = plugin.on_task_finished(make_event("mine", user_id="alice"), store)
    assert set(note or {}) == {"basis", "class", "scale", "requested_energy", "co2e"}
    text = json.dumps(note)
    for name in ("user0", "peer0", "carol", "alice", "mine"):
        assert name not in text
