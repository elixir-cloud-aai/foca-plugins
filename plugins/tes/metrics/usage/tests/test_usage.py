"""Tests of the plugin `tes.metrics.usage`.

Unit tests call the hooks with a context of their own; the other tests use
FOCA's plugin test kit (`foca.plugins.testing`): the contract checks, a
harness that runs the plugin through the real engine, and a pipeline that
loads the plugin through its installed entry point, as gateway apps do. The
stage hook is called with a stand-in for proTES' event (its attributes
only, as the plugin reads it).
"""

from collections.abc import Iterator
import copy
from dataclasses import dataclass, field, replace
from importlib.metadata import entry_points, version
from pathlib import Path
import re
import time
from typing import Any

from foca.plugins import Context, FrozenMapping, NotApplicable, Principal
from foca.plugins.base import EmptyModel, Rejected, check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import PluginHarness, check_plugin_contract, make_inbound
from pydantic import ValidationError
import pytest

from foca_plugins.tes.metrics.usage import Usage, UsageConfig

PLUGIN_ID = "tes.metrics.usage"
IMAGE = "docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector@sha256:" + (
    "a" * 64
)
CONFIG = {"image": IMAGE}
RUN = "/vol/usage/bin/tes-usage"
PACKAGE = Path(__file__).resolve().parents[1]


def make_task(*executors: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """Build a task, new for each use, so that tests share no payload.

    Args:
        executors: Executors; default to two.
        fields: Other fields of the task.

    Returns:
        Task.
    """
    return {
        "inputs": [{"path": "/data/in.txt", "url": "s3://bucket/in.txt"}],
        "outputs": [{"path": "/data/out.txt", "url": "s3://bucket/out.txt"}],
        "volumes": ["/data"],
        "executors": list(executors)
        or [
            {"image": "bwa@sha256:" + "b" * 64, "command": ["bwa", "mem", "x"]},
            {
                "image": "samtools",
                "command": ["samtools", "view"],
                "workdir": "/data",
                "env": {"A": "1"},
                "stdin": "/data/in.txt",
                "stdout": "/data/out.sam",
                "ignore_error": True,
            },
        ],
        **fields,
    }


def setup_executor(indexes: str = "1,2") -> dict[str, Any]:
    """Build the setup executor that the plugin adds with the defaults.

    Args:
        indexes: Positions of the wrapped executors.

    Returns:
        Executor.
    """
    command = ["tes-usage", "install", "--dest", "/vol/usage/bin", "--wrapped"]
    return {"image": IMAGE, "command": [*command, indexes]}


def summary_executor(indexes: str = "1,2") -> dict[str, Any]:
    """Build the summary executor that the plugin adds with the defaults.

    Args:
        indexes: Positions of the wrapped executors.

    Returns:
        Executor.
    """
    command = ["tes-usage", "summary", "--dir", "/vol/usage", "--wrapped"]
    return {"image": IMAGE, "command": [*command, indexes]}


def run_command(index: int, *argv: str) -> list[str]:
    """Build the command of a wrapped executor with the defaults.

    Args:
        index: Position of the executor.
        argv: Original command.

    Returns:
        Command.
    """
    out = f"/vol/usage/{index}.json"
    return [RUN, "run", "--executor", str(index), "--out", out, "--", *argv]


def wrapped_task() -> dict[str, Any]:
    """Build the task of `make_task()` as the plugin wraps it with the defaults.

    Returns:
        Task.
    """
    task = make_task()
    first, second = task["executors"]
    first["command"] = run_command(1, "bwa", "mem", "x")
    second["command"] = run_command(2, "samtools", "view")
    task["executors"] = [setup_executor(), first, second, summary_executor()]
    task["volumes"] = ["/data", "/vol/usage"]
    return task


def make_context() -> Context:
    """Build the context of a hook call.

    Returns:
        Context.
    """
    return Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=Principal(subject="alice"),
        params=EmptyModel(),
        original={},
        deadline=time.monotonic() + 10,
        state={},
        request_id="r1",
    )


def make_plugin(**config: Any) -> Usage:
    """Create the plugin.

    Args:
        config: Settings besides the image.

    Returns:
        Plugin.
    """
    return Usage(PLUGIN_ID, UsageConfig(**{**CONFIG, **config}))


def request(task: Any, plugin: Usage | None = None) -> tuple[Any, dict[str, Any]]:
    """Run the request hook on a task.

    Args:
        task: Payload.
        plugin: Plugin; defaults to one with the default settings.

    Returns:
        The payload after the hook, and the annotations.
    """
    inbound = make_inbound(task)
    ctx = make_context()
    (plugin or make_plugin()).on_request(inbound, ctx)
    return inbound.payload, ctx.annotations


@pytest.fixture
def host() -> Iterator[PluginHost]:
    """Create a plugin host that loads the installed plugin.

    Yields:
        Host whose default pipeline runs the plugin.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG}},
            "pipeline": [{"id": "usage", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    yield host
    host.close()


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Usage


def test_plugin_class_is_valid() -> None:
    """FOCA accepts the class for TES; it has the request phase only."""
    assert check_plugin_class(Usage, PLUGIN_ID, "tes") is Usage
    assert Usage.phases() == ("request",)
    title, description = Usage.summary()
    assert title == "Measure TES executors from inside the task."
    assert "a wrapper around each executor's command" in description
    assert Usage.capabilities == frozenset({"usage-measurement"})


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(Usage, config=CONFIG, plugin_id=PLUGIN_ID)


def test_collector_version_is_plugin_version() -> None:
    """The collector reports the plugin's version, bumped together."""
    path = PACKAGE / "collector" / "record.go"
    if not path.is_file():  # pragma: no cover - an sdist has no collector
        pytest.skip("the collector's sources are not here (e.g., an sdist)")
    source = path.read_text()
    match = re.search(r'^const version = "([^"]+)"$', source, re.MULTILINE)
    assert match is not None
    assert match.group(1) == version("foca-plugin-tes-metrics-usage")


def test_settings_have_defaults() -> None:
    """Only the image is required."""
    config = UsageConfig(image=IMAGE)
    assert (config.volume, config.summary) == ("/vol/usage", True)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"image": "collector:0.1.0"},
        {"image": "collector@sha256:" + "a" * 63},
        {"image": "collector@sha256:" + "A" * 64},
        {"image": "collector:0.1.0@sha512:" + "a" * 64},
        {"image": "coll ector@sha256:" + "a" * 64},
        {"image": IMAGE + "\n"},
        {"image": IMAGE, "volume": "/vol/usage\n"},
        {"image": IMAGE, "volume": "vol/usage"},
        {"image": IMAGE, "volume": "/"},
        {"image": IMAGE, "volume": "/vol/usage/"},
        {"image": IMAGE, "volume": "/vol/../usage"},
        {"image": IMAGE, "volume": "//vol/usage"},
        {"image": IMAGE, "volume": "/vol/us age"},
        {"image": IMAGE, "volume": "/vol/a,b"},
        {"image": IMAGE, "other": "value"},
    ],
)
def test_settings_are_validated(data: dict[str, Any]) -> None:
    """Images without a digest, odd volumes and unknown settings are refused.

    Args:
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        UsageConfig.model_validate(data)


def test_request_wraps_task() -> None:
    """Setup executor first, every executor wrapped, summary last, volume added."""
    task, annotations = request(make_task())
    assert task == wrapped_task()
    assert annotations == {
        "setup_index": 0,
        "summary_index": 3,
        "wrapped_count": 2,
        "wrapped": [1, 2],
    }


def test_request_keeps_executor_fields() -> None:
    """Only `command` changes: image, workdir, env, streams, ignore_error stay."""
    original = make_task()
    task, _ = request(make_task())
    pairs = zip(original["executors"], task["executors"][1:3], strict=True)
    for before, after in pairs:
        assert {k: v for k, v in after.items() if k != "command"} == {
            k: v for k, v in before.items() if k != "command"
        }
        command = after["command"]
        assert command[command.index("--") + 1 :] == before["command"]


def test_request_without_summary() -> None:
    """With `summary: false`, no summary executor."""
    task, annotations = request(make_task(), make_plugin(summary=False))
    assert task["executors"] == wrapped_task()["executors"][:3]
    assert annotations["summary_index"] is None


def test_request_with_other_volume() -> None:
    """The volume setting applies to all paths of the added executors."""
    task, _ = request(make_task(), make_plugin(volume="/m"))
    assert task["volumes"] == ["/data", "/m"]
    assert task["executors"][0]["command"][3] == "/m/bin"
    run = ["/m/bin/tes-usage", "run", "--executor", "1", "--out", "/m/1.json"]
    assert task["executors"][1]["command"][:6] == run
    assert task["executors"][3]["command"][3] == "/m"


def test_request_adds_no_marker_with_stderr_file() -> None:
    """An executor with a `stderr` file gets `--no-marker`; empty ones don't."""
    task, _ = request(
        make_task(
            {"image": "a", "command": ["a"], "stderr": "/data/err.txt"},
            {"image": "b", "command": ["b"], "stderr": ""},
            {"image": "c", "command": ["c"], "stderr": None},
        )
    )
    commands = [executor["command"] for executor in task["executors"][1:4]]
    assert commands[0][6:] == ["--no-marker", "--", "a"]
    assert commands[1][6:] == ["--", "b"]
    assert commands[2][6:] == ["--", "c"]
    assert task["executors"][1]["stderr"] == "/data/err.txt"


def test_request_without_volumes_field() -> None:
    """A task without (or with null) `volumes` gets the reserved one only."""
    for volumes in ({}, {"volumes": None}):
        task = make_task()
        del task["volumes"]
        result, _ = request({**task, **volumes})
        assert result["volumes"] == ["/vol/usage"]


def test_request_is_idempotent() -> None:
    """A wrapped task (e.g., through a second gateway) is kept, same annotations."""
    once, first = request(make_task())
    twice, second = request(copy.deepcopy(once))
    assert twice == once == wrapped_task()
    assert second == first


def test_request_keeps_task_wrapped_without_summary() -> None:
    """The predicate holds without a summary executor, whatever the setting."""
    task = wrapped_task()
    task["executors"] = task["executors"][:3]
    result, annotations = request(copy.deepcopy(task))
    assert result == task
    assert annotations["summary_index"] is None


def test_request_refuses_reserved_paths_of_wrapped_task() -> None:
    """A wrapped task is still checked, but for its own volume entry."""
    task = wrapped_task()
    task["outputs"].append({"path": "/vol/usage/1.json", "url": "s3://b/x"})
    with pytest.raises(Rejected, match=r"outputs\[1\]: path is reserved") as info:
        request(task)
    assert info.value.status == 422
    task = wrapped_task()
    task["volumes"].append("/vol/usage/sub")
    with pytest.raises(Rejected, match=r"volumes\[2\]"):
        request(task)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("inputs", {"path": "/vol/usage/bin/tes-usage", "url": "x"}, r"inputs\[1\]"),
        ("inputs", {"path": "/vol", "type": "DIRECTORY", "url": "x"}, r"inputs\[1\]"),
        ("inputs", {"path": "//vol/./usage", "url": "x"}, r"inputs\[1\]"),
        ("outputs", {"path": "/", "url": "x"}, r"outputs\[1\]"),
        ("outputs", {"path": "/v*/usage/x", "url": "x"}, r"outputs\[1\]"),
        ("outputs", {"path": "/vol/x/../usage/1.json", "url": "x"}, r"outputs\[1\]"),
        ("volumes", "/vol/usage", r"volumes\[1\]"),
        ("volumes", "/vol/usage/sub", r"volumes\[1\]"),
        (
            "inputs",
            {"path": "in.txt", "url": "x"},
            r"inputs\[1\]: path must be absolute",
        ),
        # A symbolic link before `..` may lead anywhere, the volume included
        (
            "inputs",
            {"path": "/data/link/../x", "url": "x"},
            r"inputs\[1\]: path must not contain",
        ),
        ("volumes", "/data/..", r"volumes\[1\]: path must not contain"),
    ],
)
def test_request_refuses_reserved_paths(field: str, value: Any, message: str) -> None:
    """Paths that are the volume, in it or its parents are refused with 422.

    Args:
        field: Field of the task.
        value: Item added to the field.
        message: Pattern of the message (names the position, not the path).
    """
    task = make_task()
    task[field].append(value)
    with pytest.raises(Rejected, match=message) as info:
        request(task)
    assert info.value.status == 422
    assert "/vol/usage" not in str(info.value)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("stdout", "/vol/usage/0.json", r"executors\[0\]\.stdout: path is reserved"),
        ("stderr", "//vol/usage/./x", r"executors\[0\]\.stderr: path is reserved"),
        ("stdin", "/vol/usage/bin/tes-usage", r"executors\[0\]\.stdin"),
        ("workdir", "/vol/usage", r"executors\[0\]\.workdir"),
        ("stdout", "out.txt", r"executors\[0\]\.stdout: path must be absolute"),
        ("stdout", "/data/../vol/usage/1.json", r"executors\[0\]\.stdout: path must"),
    ],
)
def test_request_refuses_reserved_executor_paths(
    field: str, value: str, message: str
) -> None:
    """Work directories and stream files in the volume are refused with 422.

    The collector writes `<volume>/<i>.json` and runs from `<volume>/bin/`:
    an executor's stream file there would overwrite them or be overwritten.

    Args:
        field: Field of the executor.
        value: Path.
        message: Pattern of the message (names the position, not the path).
    """
    task = make_task()
    task["executors"][0][field] = value
    with pytest.raises(Rejected, match=message) as info:
        request(task)
    assert info.value.status == 422
    assert "/vol/usage" not in str(info.value)


def test_request_allows_executor_paths_outside_volume() -> None:
    """The root or a parent of the volume as work directory is fine."""
    task = make_task()
    task["executors"][0].update(
        {"workdir": "/", "stdin": "/data/in", "stdout": "/vol/out", "stderr": None}
    )
    task["executors"][0]["env"] = {"A": "b"}
    result, _ = request(task)
    assert result["executors"][1]["workdir"] == "/"


def test_request_allows_unrelated_paths() -> None:
    """Neighbours of the volume and items without paths are fine."""
    task = make_task()
    task["inputs"] += [{"path": "/vol/usage2/x", "url": "x"}, {"content": "x"}, "odd"]
    task["outputs"].append({"path": "/data/*.txt", "url": "x"})
    task["volumes"].append(None)
    result, _ = request(task)
    assert result["volumes"][-1] == "/vol/usage"


@pytest.mark.parametrize(
    "task",
    [
        {"name": "no executors"},
        {"executors": None},
        {"executors": []},
        {"executors": "x"},
        {"executors": [{"image": "a", "command": ["a"]}], "volumes": "x"},
        {"executors": ["x"]},
        {"executors": [{"image": "a"}]},
        {"executors": [{"image": "a", "command": []}]},
        {"executors": [{"image": "a", "command": "a"}]},
        {"executors": [{"image": "a", "command": ["a", 1]}]},
    ],
)
def test_request_leaves_malformed_tasks(task: dict[str, Any]) -> None:
    """Tasks of the wrong shape are left to the app, unchanged and unannotated.

    Args:
        task: Malformed task.
    """
    result, annotations = request(copy.deepcopy(task))
    assert result == task
    assert annotations == {}


def test_request_skips_non_tasks() -> None:
    """A payload that is no JSON object doesn't apply."""
    with pytest.raises(NotApplicable):
        make_plugin().on_request(make_inbound(["x"]), make_context())


def test_request_records_positions_of_many_executors() -> None:
    """Above 16 wrapped executors, only their count is recorded."""
    executors = [{"image": "a", "command": [str(i)]} for i in range(17)]
    task, annotations = request(make_task(*executors))
    assert len(task["executors"]) == 19
    assert annotations == {
        "setup_index": 0,
        "summary_index": 18,
        "wrapped_count": 17,
    }


def test_harness_runs_request() -> None:
    """Through the engine, the request phase wraps the task and records."""
    harness = PluginHarness(Usage, config=CONFIG, plugin_id=PLUGIN_ID)
    result = harness.run_request(make_inbound(make_task()))
    assert result.payload == wrapped_task()
    assert [(e.phase, e.outcome) for e in harness.executions] == [("request", "ok")]


def test_pipeline_runs_plugin(host: PluginHost) -> None:
    """The engine loads the installed plugin and wraps the task.

    Args:
        host: Plugin host.
    """
    inbound = make_inbound(make_task())
    run = host.start(inbound, Principal(subject="alice"), request_id="r1")
    assert run.request().payload == wrapped_task()


@dataclass(frozen=True)
class Stage:
    """Stand-in for proTES' `StageFinished` (the attributes the plugin reads).

    Attributes:
        task: Stored task.
        remote: Finished remote task.
        number: Number of the stage.
        plugins: Plugins that ran for the task.
        full: Whether `remote` is in the view `FULL`.
    """

    task: Any = field(default_factory=wrapped_task)
    remote: Any = None
    number: int = 0
    full: bool = True
    plugins: tuple[str, ...] = (PLUGIN_ID,)


def remote(*task_logs: list[int | None]) -> FrozenMapping:
    """Build a finished remote task, read-only as proTES passes it.

    Args:
        task_logs: Per task log, the exit codes of its executor logs (`None`
            for a log without exit code).

    Returns:
        Remote task.
    """
    logs = [
        {"logs": [{} if code is None else {"exit_code": code} for code in codes]}
        for codes in task_logs
    ]
    return FrozenMapping({"id": "t1", "state": "COMPLETE", "logs": logs})


def test_stage_hook_hides_added_executors() -> None:
    """Successful setup and summary logs are hidden; user executors stay."""
    stage = Stage(remote=remote([0, 0, 3, 0]))
    answer = make_plugin().on_stage_finished(stage, None)
    assert answer == {"keep_executor_logs": [[1, 2]]}


def test_stage_hook_keeps_failed_added_executors() -> None:
    """A failed or unknown setup or summary stays visible, per task log."""
    logs = remote([1], [0, 0, 0, 2], [None, 0, 0, None], [0, 0])
    answer = make_plugin().on_stage_finished(Stage(remote=logs), None)
    # The first attempt failed at setup: no wrapped log there, but others have
    assert answer == {"keep_executor_logs": [[0], [1, 2, 3], [0, 1, 2, 3], [1]]}


def test_stage_hook_with_read_only_task() -> None:
    """The stored task comes as read-only mappings and tuples from proTES."""
    executors = tuple(FrozenMapping(e) for e in wrapped_task()["executors"])
    task = FrozenMapping(
        {**wrapped_task(), "executors": executors, "volumes": ("/data", "/vol/usage")}
    )
    stage = Stage(task=task, remote=remote([0, 0, 0, 0]))
    answer = make_plugin().on_stage_finished(stage, None)
    assert answer == {"keep_executor_logs": [[1, 2]]}


@pytest.mark.parametrize(
    "stage",
    [
        Stage(remote=remote([1])),
        Stage(remote=remote([])),
        Stage(remote=FrozenMapping({"logs": None})),
        Stage(remote=FrozenMapping({})),
        Stage(remote=None),
        Stage(remote=remote([0, 0, 0, 0]), number=1),
        Stage(remote=remote([0, 0, 0, 0]), plugins=("tes.data.crypt4gh",)),
        Stage(task=make_task(), remote=remote([0, 0, 0, 0])),
        Stage(task=None, remote=remote([0, 0, 0, 0])),
    ],
)
def test_stage_hook_answers_nothing(stage: Stage) -> None:
    """Later stages, other or unwrapped tasks, no wrapped logs: no answer.

    Args:
        stage: Finished stage.
    """
    assert make_plugin().on_stage_finished(stage, None) is None


@pytest.mark.parametrize(
    ("stage", "keep"),
    [
        (Stage(remote=remote([1])), [[0]]),  # the setup executor failed
        (Stage(remote=remote([0, 0, 0, 0], [1]), number=1), [[0, 1, 2, 3], [0]]),
        (Stage(task=make_task(), remote=remote([0, 3])), [[0, 1]]),
        (Stage(remote=remote([])), [[]]),
        (Stage(remote=FrozenMapping({"logs": None})), []),
        (Stage(remote=FrozenMapping({"logs": ("x", {"logs": "x"})})), [[]]),
        # as with the view `FULL`
        (Stage(remote=remote([0, 0, 3, 0])), [[1, 2]]),
    ],
)
def test_stage_hook_names_all_logs_without_full_view(
    stage: Stage, keep: list[list[int]]
) -> None:
    """Without the view `FULL`, all logs are named if none are to be hidden.

    proTES releases after 0.11.0 would show the owner none of them then.

    Args:
        stage: Finished stage.
        keep: The executor logs that the owner sees.
    """
    answer = make_plugin().on_stage_finished(replace(stage, full=False), None)
    assert answer == {"keep_executor_logs": keep}


@pytest.mark.parametrize(
    "stage",
    [
        Stage(remote=None, full=False),
        Stage(remote=remote([0]), full=False, plugins=("tes.data.crypt4gh",)),
    ],
)
def test_stage_hook_without_full_view_answers_nothing(stage: Stage) -> None:
    """Without a remote task, or for tasks of other plugins: no answer.

    Args:
        stage: Finished stage.
    """
    assert make_plugin().on_stage_finished(stage, None) is None


def test_stage_hook_without_summary_and_extra_logs() -> None:
    """Without a summary executor; logs beyond the executors are hidden."""
    task = wrapped_task()
    task["executors"] = task["executors"][:3]
    stage = Stage(task=task, remote=remote([0, 0, 0, 5]))
    answer = make_plugin().on_stage_finished(stage, None)
    assert answer == {"keep_executor_logs": [[1, 2]]}


def test_stage_hook_skips_odd_task_logs() -> None:
    """Task logs that are no objects aren't counted (as proTES counts them)."""
    logs = ("x", {"logs": [{"exit_code": 0}, {"exit_code": 0}]})
    answer = make_plugin().on_stage_finished(
        Stage(remote=FrozenMapping({"logs": logs})), None
    )
    assert answer == {"keep_executor_logs": [[1]]}
    odd = ({"logs": [{"exit_code": True}, {}, {}, "x"]},)
    answer = make_plugin().on_stage_finished(
        Stage(remote=FrozenMapping({"logs": odd})), None
    )
    assert answer == {"keep_executor_logs": [[0, 1, 2, 3]]}
