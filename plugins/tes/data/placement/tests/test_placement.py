"""Tests of the plugin `tes.data.placement`.

Unit tests call the hooks with a context of their own; the other tests use
FOCA's plugin test kit (`foca.plugins.testing`): the contract checks, a
harness that runs the plugin through the real engine (with an in-memory
plugin store), and a pipeline that loads the plugin through its installed
entry point, as gateway apps do.
"""

from collections.abc import Iterator
import copy
from importlib.metadata import entry_points
import time
from typing import Any

from foca.plugins import (
    Backend,
    Context,
    PluginError,
    Principal,
    Rejected,
    StoreError,
    model,
)
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.errors import NoBackendAvailable, PipelineRejected
from foca.plugins.testing import (
    PluginHarness,
    check_plugin_contract,
    make_backend,
    make_inbound,
    make_outbound,
    make_response,
)
from pydantic import BaseModel, ValidationError
import pytest

from foca_plugins.tes.data.placement import (
    Placement,
    PlacementConfig,
    PlacementParams,
)
from foca_plugins.tes.data.placement.index import UNSAFE_MESSAGE

PLUGIN_ID = "tes.data.placement"
CONFIG: dict[str, Any] = {
    # the shared layout keeps the URLs of these tests readable; the per-owner
    # layout (the default) is tested in `test_owner_dirs.py`
    "shared_work_dir": True,
    "prefix": "s3://work/",
    "nodes": {
        "fi": {"prefix": "s3://fi-work/"},
        "cz": {"prefix": "https://cz.example.org/work/"},
    },
    "default_node": "cz",
}
ALICE = Principal(subject="alice", issuer="https://issuer.example.org")
BOB = Principal(subject="bob", issuer="https://issuer.example.org")


def fi() -> Backend:
    """Build a backend at the Node `fi`.

    Returns:
        Backend.
    """
    return make_backend("tesk-fi", labels={"node": "fi"})


def cz() -> Backend:
    """Build a backend at the Node `cz`.

    Returns:
        Backend.
    """
    return make_backend("tesk-cz", labels={"node": "cz"})


def make_task(
    inputs: list[str] | None = None, outputs: list[str] | None = None
) -> dict[str, Any]:
    """Build a task, new for each use, so that tests share no payload.

    Args:
        inputs: Input URLs.
        outputs: Output URLs.

    Returns:
        Task.
    """
    return {
        "executors": [{"image": "alpine", "command": ["true"]}],
        "inputs": [
            {"url": url, "path": f"/in/{index}"}
            for index, url in enumerate(inputs or [])
        ],
        "outputs": [
            {"url": url, "path": f"/out/{index}"}
            for index, url in enumerate(outputs or [])
        ],
    }


def urls(payload: Any, name: str = "inputs") -> list[str]:
    """Get the URLs of a task's inputs or outputs.

    Args:
        payload: Task.
        name: `inputs` or `outputs`.

    Returns:
        URLs.
    """
    return [item["url"] for item in payload[name]]


class LaterStage(Context):
    """Context of a later stage, also with FOCA 0.24, which has none.

    Attributes:
        stage: The stage.
    """

    stage: Any = "normal"


def make_context(
    principal: Principal = ALICE,
    store: Any = None,
    state: dict[str, Any] | None = None,
    cls: type[Context] = Context,
) -> Context:
    """Build the context of a hook call.

    Args:
        principal: Caller.
        store: Plugin store.
        state: State of the plugin.
        cls: Class of the context.

    Returns:
        Context.
    """
    return cls(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=principal,
        params=PlacementParams(),
        original={},
        deadline=time.monotonic() + 10,
        state={} if state is None else state,
        request_id="r1",
        store=store,
    )


def harness(**changes: Any) -> PluginHarness:
    """Create a harness of the plugin.

    Args:
        changes: Settings that differ from `CONFIG`.

    Returns:
        Harness.
    """
    return PluginHarness(Placement, config=CONFIG | changes, plugin_id=PLUGIN_ID)


def submit(
    h: PluginHarness,
    backend: Backend,
    task: dict[str, Any],
    principal: Principal = ALICE,
) -> None:
    """Submit a task that the backend accepts.

    Args:
        h: Harness.
        backend: Backend.
        task: Task.
        principal: Caller.
    """
    h.run_response(make_response(), backend, make_inbound(task), principal)


def forward(
    h: PluginHarness,
    backend: Backend,
    task: dict[str, Any],
    principal: Principal = ALICE,
) -> dict[str, Any]:
    """Get the task that a backend gets.

    Args:
        h: Harness.
        backend: Backend.
        task: Task.
        principal: Caller.

    Returns:
        Task for the backend.
    """
    outbound = h.run_forward(backend, make_inbound(task), principal)
    assert outbound is not None
    payload: dict[str, Any] = outbound.payload
    return payload


class FailingStore:
    """Plugin store whose operations fail.

    Attributes:
        max_ttl: Operator's `max_ttl` of the store, in seconds.
    """

    max_ttl: float = 30 * 86_400

    def key_for(self, *parts: str) -> str:
        """Join the parts.

        Args:
            parts: Parts.

        Returns:
            Key.
        """
        return "|".join(parts)

    def get(self, key: str, *args: Any, **kwargs: Any) -> Any:
        """Fail.

        Args:
            key: Key.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Raises:
            StoreError: Always.
        """
        raise StoreError("down")

    set = get
    increment = get


@pytest.fixture
def host() -> Iterator[PluginHost]:
    """Create a plugin host that loads the installed plugin.

    Yields:
        Host whose default pipeline runs the plugin.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG}},
            "pipeline": [{"id": "placement", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    yield host
    host.close()


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Placement


def test_plugin_class_is_valid() -> None:
    """FOCA accepts the class for TES only."""
    assert check_plugin_class(Placement, PLUGIN_ID, "tes") is Placement
    with pytest.raises(ValueError, match="wes"):
        check_plugin_class(Placement, PLUGIN_ID, "wes")
    assert Placement.phases() == ("forward", "response")
    title, description = Placement.summary()
    assert title.startswith("Map the logical work dir")
    assert description.startswith("Maps a logical work dir")
    assert Placement.data_transfers == ()
    assert Placement.data_stored


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (PlacementConfig, {}),
        (PlacementConfig, CONFIG | {"other": "value"}),
        (PlacementParams, {"other": "value"}),
    ],
)
def test_settings_are_validated(model: type[BaseModel], data: dict[str, Any]) -> None:
    """Missing, invalid or unknown settings are refused.

    Args:
        model: Settings model.
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(
        Placement,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        inbound=make_inbound(make_task(["s3://work/a"], ["s3://fi-work/b"])),
    )


def test_outputs_are_indexed_and_inputs_follow() -> None:
    """A later task reads an earlier output from the Node that wrote it."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/run/1/out.txt"]))
    assert [(e.phase, e.annotations) for e in h.executions] == [
        ("forward", {}),
        ("response", {"outputs_recorded": 1}),
    ]
    payload = forward(h, cz(), make_task(["s3://work/run/1/out.txt"]))
    assert urls(payload) == ["s3://fi-work/run/1/out.txt"]
    assert h.executions[-1].annotations == {
        "inputs_from_index": 1,
        "inputs_at_default_node": 0,
        "inputs_at_other_nodes": 1,
    }


def test_directory_outputs_cover_their_files() -> None:
    """Files in a directory output are found at the directory's Node."""
    h = harness()
    submit(h, cz(), make_task(outputs=["https://cz.example.org/work/run/dir/"]))
    payload = forward(h, cz(), make_task(["s3://work/run/dir/sub/a.txt"]))
    assert urls(payload) == ["https://cz.example.org/work/run/dir/sub/a.txt"]
    assert h.executions[-1].annotations["inputs_at_other_nodes"] == 0


def test_latest_write_wins() -> None:
    """An object recorded again at another Node is found there."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]))
    submit(h, cz(), make_task(outputs=["https://cz.example.org/work/x"]))
    assert urls(forward(h, fi(), make_task(["s3://work/x"]))) == [
        "https://cz.example.org/work/x"
    ]


def test_unfinished_writes_follow_acceptance_order() -> None:
    """Until tasks finish, writes of one path are found in acceptance order.

    So they are for good on gateways that don't say when tasks finish
    (README, "Finished tasks"); see `test_finished.py` for those that do.
    """
    for accepted_last in ("fi", "cz"):
        h = harness()
        attempts = {}
        # both tasks are forwarded (submitted) before either is accepted
        for backend, url in (
            (fi(), "s3://fi-work/x"),
            (cz(), "https://cz.example.org/work/x"),
        ):
            run = h.start(make_inbound(make_task(outputs=[url])), ALICE)
            run.request()
            attempts[backend.labels["node"]] = next(iter(run.attempts([backend])))
        accepted_first = "cz" if accepted_last == "fi" else "fi"
        # `succeeded()` is the backend's acceptance: the `response` phase
        attempts[accepted_first].succeeded(make_response(), remote_id="t1")
        attempts[accepted_last].succeeded(make_response(), remote_id="t2")
        expected = {"fi": "s3://fi-work/x", "cz": "https://cz.example.org/work/x"}
        assert urls(forward(h, fi(), make_task(["s3://work/x"]))) == [
            expected[accepted_last]
        ]


def test_unknown_inputs_go_to_default_node() -> None:
    """Logical objects that the index doesn't know are at the default Node."""
    h = harness()
    payload = forward(h, fi(), make_task(["s3://work/staged/in.txt"]))
    assert urls(payload) == ["https://cz.example.org/work/staged/in.txt"]
    assert h.executions[-1].annotations == {
        "inputs_from_index": 0,
        "inputs_at_default_node": 1,
        "inputs_at_other_nodes": 1,
    }


def test_unknown_inputs_are_rejected_without_default_node() -> None:
    """Without default Node, logical inputs of unknown location fail."""
    h = harness(default_node=None)
    with pytest.raises(PipelineRejected, match="location is unknown") as info:
        h.run_forward(fi(), make_inbound(make_task(["s3://work/x"])), ALICE)
    assert info.value.code == 422


def test_other_urls_are_left_alone() -> None:
    """Inputs outside the logical work dir, and tasks without any, pass."""
    h = harness()
    task = make_task(["https://data.example.org/a", "s3://fi-work/b"], ["s3://out/c"])
    task["inputs"].append({"path": "/in/content", "content": "hello"})
    task["inputs"].append("invalid")
    payload = forward(h, fi(), task)
    assert payload == task
    assert h.executions[-1].annotations == {}
    submit(h, fi(), task)
    assert h.executions[-1].annotations == {}


@pytest.mark.parametrize("payload", [None, [], {"inputs": "x", "outputs": {}}])
def test_other_payloads_are_left_alone(payload: Any) -> None:
    """Payloads that aren't tasks, or have invalid lists, are left alone.

    Args:
        payload: Payload.
    """
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    outbound = make_outbound(payload, backend=fi())
    ctx = make_context(store=FailingStore())
    plugin.on_forward(outbound, ctx)
    assert outbound.payload == payload
    assert ctx.annotations == {}
    assert ctx.state == {}


def test_returned_task_keeps_logical_urls(host: PluginHost) -> None:
    """Only the backend's copy of the task is rewritten.

    Args:
        host: Plugin host.
    """
    task = make_task(["s3://work/in.txt"])
    run = host.start(make_inbound(task), ALICE, request_id="r1")
    assert run.request().payload == task
    attempt = next(run.attempts([fi()]))
    assert urls(attempt.outbound.payload) == ["https://cz.example.org/work/in.txt"]
    attempt.succeeded(make_response(), remote_id="remote-1")
    assert urls(task) == ["s3://work/in.txt"]
    assert [(e.phase, e.outcome) for e in run.executions] == [
        ("forward", "ok"),
        ("response", "ok"),
    ]


def test_index_is_per_owner() -> None:
    """Callers never see the locations of other callers' objects."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]), ALICE)
    assert urls(forward(h, cz(), make_task(["s3://work/x"]), BOB)) == [
        "https://cz.example.org/work/x"
    ]


def test_unidentified_callers_use_default_node() -> None:
    """Without identity, nothing is looked up or recorded."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]), Principal())
    assert h.executions[-1].annotations == {"outputs_unrecorded": 1}
    assert urls(forward(h, fi(), make_task(["s3://work/x"]), ALICE)) == [
        "https://cz.example.org/work/x"
    ]


@pytest.mark.parametrize(
    "url", ["s3://work/../other/x", "s3://work/a/%2E%2E/b", "s3://work/a?x=1"]
)
def test_unsafe_logical_inputs_are_rejected(url: str) -> None:
    """Logical inputs whose physical URL could leave the prefix fail.

    Args:
        url: Unsafe logical URL.
    """
    h = harness()
    with pytest.raises(PipelineRejected, match="Input URL") as info:
        h.run_forward(fi(), make_inbound(make_task([url])), ALICE)
    assert info.value.code == 400
    assert str(info.value).endswith(UNSAFE_MESSAGE)
    assert UNSAFE_MESSAGE == (
        "paths in the logical work dir or at a Node's storage must not have"
        " dot segments, backslashes, percent-encoding ('%'), '?', '#',"
        " whitespace or control characters"
    )


@pytest.mark.parametrize(
    "url", ["s3://fi-work/a/../b", "s3://work/a/..%2fb", "s3://fi-work/%252e"]
)
def test_unsafe_outputs_are_rejected(url: str) -> None:
    """Outputs at Nodes or in the work dir with unsafe paths fail.

    Args:
        url: Unsafe output URL.
    """
    h = harness()
    with pytest.raises(PipelineRejected, match="Output URL") as info:
        h.run_forward(fi(), make_inbound(make_task(outputs=[url])), ALICE)
    assert info.value.code == 400


def test_unsafe_inputs_at_nodes_are_rejected() -> None:
    """Inputs at a Node's storage with unsafe paths fail too."""
    h = harness()
    with pytest.raises(PipelineRejected, match="Input URL") as info:
        h.run_forward(fi(), make_inbound(make_task(["s3://fi-work/../x"])), ALICE)
    assert info.value.code == 400


@pytest.mark.parametrize(
    ("inputs", "outputs", "shown", "default_node"),
    [
        (
            ["s3://work/a?X-Amz-Signature=SECRET"],
            [],
            "Input URL 's3://work/a':",
            "cz",
        ),
        (
            ["s3://fi-work/../x?X-Amz-Signature=SECRET"],
            [],
            "Input URL 's3://fi-work/../x':",
            "cz",
        ),
        (
            [],
            ["s3://fi-work/x?X-Amz-Signature=SECRET"],
            "Output URL 's3://fi-work/x':",
            "cz",
        ),
        (
            [],
            ["s3://work/x#SECRET"],
            "Output URL 's3://work/x':",
            "cz",
        ),
        (
            ["s3://work/a%3FX-Amz-Signature%3DSECRET"],
            [],
            "Input URL 's3://work/a':",
            "cz",
        ),
        (
            ["s3://work/a\tSECRET"],
            [],
            "Input URL 's3://work/a':",
            "cz",
        ),
        (
            ["s3://work/x"],
            [],
            "Input URL 's3://work/x' is in the logical work dir, but its"
            " location is unknown",
            None,
        ),
    ],
)
def test_rejections_show_no_queries(
    inputs: list[str], outputs: list[str], shown: str, default_node: str | None
) -> None:
    """Rejection messages show URLs without query, fragment or user info.

    Failure records keep the message, so a presigned URL's signature must
    not end up there (regression test, foca-plugins#146).

    Args:
        inputs: Input URLs.
        outputs: Output URLs.
        shown: Start of the expected message.
        default_node: Default Node.
    """
    h = harness(default_node=default_node)
    with pytest.raises(PipelineRejected) as info:
        h.run_forward(fi(), make_inbound(make_task(inputs, outputs)), ALICE)
    assert shown in str(info.value)
    assert "SECRET" not in str(info.value)


def test_typed_directory_outputs_cover_their_files() -> None:
    """TES outputs of type DIRECTORY cover their files; file outputs don't."""
    h = harness()
    task = make_task(outputs=["s3://fi-work/run/dir", "s3://fi-work/run/file"])
    task["outputs"][0]["type"] = "DIRECTORY"
    submit(h, fi(), task)
    payload = forward(
        h, cz(), make_task(["s3://work/run/dir/a", "s3://work/run/file/a"])
    )
    assert urls(payload) == [
        "s3://fi-work/run/dir/a",
        "https://cz.example.org/work/run/file/a",
    ]


def test_logical_outputs_are_rejected() -> None:
    """Outputs in the logical work dir would be written where nobody finds them."""
    h = harness()
    with pytest.raises(PipelineRejected, match="must be written") as info:
        h.run_forward(fi(), make_inbound(make_task(outputs=["s3://work/x"])), ALICE)
    assert info.value.code == 422


def test_unattributed_clients_get_no_index() -> None:
    """Users behind a service client that names none share no index."""
    client = Principal(subject="wes", subject_type="client", issuer="iss")
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]), client)
    assert h.executions[-1].annotations == {"outputs_unrecorded": 1}
    h = harness(index_unattributed_clients=True)
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]), client)
    assert urls(forward(h, cz(), make_task(["s3://work/x"]), client)) == [
        "s3://fi-work/x"
    ]


def test_write_budget_is_enforced() -> None:
    """Owners can't write more entries per window than their budget."""
    h = harness(max_writes_per_owner=3)
    submit(h, fi(), make_task(outputs=["s3://fi-work/a", "s3://fi-work/b"]))
    with pytest.raises(PipelineRejected, match="budget") as info:
        h.run_forward(
            fi(),
            make_inbound(make_task(outputs=["s3://fi-work/c", "s3://fi-work/d"])),
            ALICE,
        )
    assert info.value.code == 422
    submit(h, fi(), make_task(outputs=["s3://fi-work/c"]), BOB)  # own budget


@pytest.mark.skipif(
    not hasattr(PluginHarness, "run_forward_stage"),
    reason="FOCA 0.24 has no later stages",
)
def test_write_budget_is_not_checked_for_later_stages() -> None:
    """A later stage runs with a used-up budget, and records nothing (#200)."""
    # untyped, as FOCA 0.24 has neither `run_forward_stage` nor `StageInfo`
    h: Any = harness(max_writes_per_owner=1)
    foca_model: Any = model
    outbound = h.run_forward_stage(
        foca_model.StageInfo(name="normal", number=1),
        make_task(["s3://work/a"], ["s3://fi-work/a", "s3://fi-work/b"]),
        fi(),
        make_inbound(make_task(outputs=["s3://fi-work/a"])),  # uses up the budget
        ALICE,
    )
    assert urls(outbound.payload) == ["s3://fi-work/a"]
    assert urls(outbound.payload, "outputs") == ["s3://fi-work/a", "s3://fi-work/b"]
    store = h.host.store(PLUGIN_ID)
    key = store.key_for("writes", "https://issuer.example.org", "user", "alice", "")
    assert store.get(key) == 1
    # the output of the later stage only isn't in the index (default Node)
    assert urls(forward(h, fi(), make_task(["s3://work/b"]))) == [
        "https://cz.example.org/work/b"
    ]
    # the first stage of a new task is still refused
    with pytest.raises(PipelineRejected, match="budget") as info:
        h.run_forward(fi(), make_inbound(make_task(outputs=["s3://fi-work/c"])), ALICE)
    assert info.value.code == 422


@pytest.mark.skipif(
    not hasattr(PluginHarness, "run_forward_stage"),
    reason="FOCA 0.24 has no later stages",
)
@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("written", ["run/x", "run/", "run/y"])
def test_later_stage_reads_inputs_where_the_first_did(
    known: bool, written: str
) -> None:
    """A task that replaces its input reads the old one in later stages, too.

    The accepted first stage recorded the output, which it never wrote if it
    failed: the index alone would send the later stage to the wrong Node.
    `run_forward_stage` runs the first stage, too, and keeps its state.

    Args:
        known: Whether the index knows the input, or the default Node has it.
        written: Path of the task's output, at the Node `fi`: the input,
            the directory around it, or another file.
    """
    h: Any = harness()
    foca_model: Any = model
    if known:
        submit(h, cz(), make_task(outputs=["https://cz.example.org/work/run/x"]))
    task = make_task(["s3://work/run/x"], [f"s3://fi-work/{written}"])
    outbound = h.run_forward_stage(
        foca_model.StageInfo(name="normal", number=1),
        copy.deepcopy(task),
        fi(),
        make_inbound(task),
        ALICE,
    )
    assert urls(outbound.payload) == ["https://cz.example.org/work/run/x"]


@pytest.mark.parametrize(
    ("written", "kept"),
    [("run/x", True), ("run/x/", True), ("run/", True), ("run", False)],
)
def test_only_directory_outputs_cover_paths_below(written: str, kept: bool) -> None:
    """An input is kept only if the output's index entry replaces its own.

    As in the index, a file output has an entry for its own path only.

    Args:
        written: Path of the task's output, at the Node `fi`.
        kept: Whether the output replaces the input `run/x`.
    """
    h = harness()
    plugin = h.plugin.instance
    assert isinstance(plugin, Placement)
    task = make_task(["s3://work/run/x"], [f"s3://fi-work/{written}"])
    ctx = make_context(store=h.store)
    plugin.on_forward(make_outbound(copy.deepcopy(task)), ctx)
    assert ("located" in ctx.state) is kept
    # what `response` records: the index names the output's Node if it covers
    plugin.on_response(make_response(), ctx)
    plugin.on_forward(
        outbound := make_outbound(copy.deepcopy(task)), make_context(store=h.store)
    )
    node = "s3://fi-work/" if kept else "https://cz.example.org/work/"
    assert urls(outbound.payload) == [f"{node}run/x"]


@pytest.mark.parametrize("directory", [True, False])
def test_same_node_inputs_are_not_kept(directory: bool) -> None:
    """Inputs replaced at the Node where they are read take no state.

    The index names the same Node later, and gateways refuse later stages
    if the plugins' states are too large (64 KiB with FOCA 0.25).

    Args:
        directory: Whether one output directory covers all the inputs.
    """
    paths = [f"run/{index:03}{'x' * 400}" for index in range(100)]
    outputs = ["run/"] if directory else paths
    h = harness()
    plugin = h.plugin.instance
    assert isinstance(plugin, Placement)
    ctx = make_context(store=h.store)
    outbound = make_outbound(
        make_task(
            [f"s3://work/{path}" for path in paths],
            [f"https://cz.example.org/work/{path}" for path in outputs],
        )
    )
    plugin.on_forward(outbound, ctx)
    assert len(ctx.state["written"]) == len(outputs)
    assert "located" not in ctx.state


def test_later_stage_uses_kept_locations() -> None:
    """Later stages use the first stage's locations, at Nodes that still exist."""
    h = harness()
    plugin = h.plugin.instance
    assert isinstance(plugin, Placement)
    kept = {"x": ["fi", "index"], "y": ["cz", "default"], "z": ["gone", "index"]}
    ctx = make_context(store=h.store, state={"located": kept}, cls=LaterStage)
    task = make_task(["s3://work/x", "s3://work/y", "s3://work/z"])
    plugin.on_forward(outbound := make_outbound(copy.deepcopy(task)), ctx)
    assert urls(outbound.payload) == [
        "s3://fi-work/x",
        "https://cz.example.org/work/y",
        "https://cz.example.org/work/z",
    ]
    assert ctx.annotations["inputs_from_index"] == 1
    assert ctx.annotations["inputs_at_default_node"] == 2
    # the first stage forgets those of an earlier attempt
    ctx = make_context(store=h.store, state={"located": kept})
    plugin.on_forward(outbound := make_outbound(task), ctx)
    assert urls(outbound.payload)[0] == "https://cz.example.org/work/x"
    assert "located" not in ctx.state


def test_write_budget_is_taken_once_per_request(host: PluginHost) -> None:
    """Failover to another backend takes no more of the budget.

    Args:
        host: Plugin host.
    """
    task = make_task(outputs=["s3://fi-work/a"])
    run = host.start(make_inbound(task), ALICE, request_id="r1")
    run.request()
    attempts = run.attempts([fi(), cz()])
    first = next(attempts)
    first.failed("refused")
    second = next(attempts)
    second.succeeded(make_response(), remote_id="remote-1")
    key = host.store(PLUGIN_ID).key_for(
        "writes", "https://issuer.example.org", "user", "alice", ""
    )
    assert host.store(PLUGIN_ID).get(key) == 1
    assert [(e.phase, e.annotations) for e in run.executions][-1] == (
        "response",
        {"outputs_recorded": 1},
    )


def test_rejected_tasks_take_no_budget() -> None:
    """Tasks rejected for their inputs leave the budget as it was."""
    h = harness(default_node=None, max_writes_per_owner=1)
    task = make_task(["s3://work/unknown"], ["s3://fi-work/a"])
    with pytest.raises(PipelineRejected, match="location is unknown"):
        h.run_forward(fi(), make_inbound(task), ALICE)
    submit(h, fi(), make_task(outputs=["s3://fi-work/a"]))
    assert h.executions[-1].annotations == {"outputs_recorded": 1}


def test_unaccepted_tasks_take_no_budget(host: PluginHost) -> None:
    """Tasks that pass the plugin but no backend accepts take no budget.

    Args:
        host: Plugin host.
    """
    task = make_task(outputs=["s3://fi-work/a"])
    run = host.start(make_inbound(task), ALICE, request_id="r1")
    run.request()
    with pytest.raises(NoBackendAvailable):
        for attempt in run.attempts([fi(), cz()]):
            attempt.failed("refused")
    store = host.store(PLUGIN_ID)
    key = store.key_for("writes", "https://issuer.example.org", "user", "alice", "")
    assert store.get(key) is None


def test_budget_is_checked_again_at_acceptance() -> None:
    """Tasks that passed the check together record only within the budget."""
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG | {"max_writes_per_owner": 1}}},
            "pipeline": [{"id": "placement", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    try:
        attempts = []
        for number, name in enumerate(["a", "b"]):
            task = make_task(outputs=[f"s3://fi-work/{name}"])
            run = host.start(make_inbound(task), ALICE, request_id=f"r{number}")
            run.request()
            attempts.append((run, next(run.attempts([fi()]))))
        for number, (_, attempt) in enumerate(attempts):
            attempt.succeeded(make_response(), remote_id=f"remote-{number}")
        assert [run.executions[-1].annotations for run, _ in attempts] == [
            {"outputs_recorded": 1},
            {"budget_exceeded": True, "outputs_unrecorded": 1},
        ]
    finally:
        host.close()


def test_store_off_keeps_index_per_process() -> None:
    """With the store off for the plugin, each process keeps its own index."""
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG, "store": {"enabled": False}}},
            "pipeline": [{"id": "placement", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    try:
        assert host.store_settings(PLUGIN_ID).mode == "off"
        run = host.start(
            make_inbound(make_task(outputs=["s3://fi-work/x"])), ALICE, request_id="r1"
        )
        run.request()
        next(run.attempts([fi()])).succeeded(make_response(), remote_id="remote-1")
        run = host.start(
            make_inbound(make_task(["s3://work/x"])), ALICE, request_id="r2"
        )
        run.request()
        attempt = next(run.attempts([cz()]))
        assert urls(attempt.outbound.payload) == ["s3://fi-work/x"]
    finally:
        host.close()


def window_host(max_ttl: float, **changes: Any) -> PluginHost:
    """Create a plugin host whose plugin store has a given `max_ttl`.

    Args:
        max_ttl: Operator's `max_ttl` of the plugin's store, in seconds.
        changes: Settings that differ from `CONFIG`.

    Returns:
        Host whose default pipeline runs the plugin.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {
                PLUGIN_ID: {
                    "config": CONFIG | changes,
                    "store": {"max_ttl": max_ttl},
                }
            },
            "pipeline": [{"id": "placement", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    return PluginHost(conf, api="tes")


def test_budget_window_longer_than_max_ttl_fails_forwarding() -> None:
    """A budget window that the store can't keep fails every task.

    The store caps the counters' lifetime at its `max_ttl`, so a longer
    window would give owners a new budget every `max_ttl`.
    """
    host = window_host(3600)
    try:
        assert host.store(PLUGIN_ID).max_ttl == 3600
        run = host.start(make_inbound(make_task()), ALICE, request_id="r1")
        run.request()
        with pytest.raises(NoBackendAvailable):
            next(run.attempts([fi()]))
        assert [(e.phase, e.outcome) for e in run.executions] == [("forward", "error")]
        store = host.store(PLUGIN_ID)
        key = store.key_for("writes", "https://issuer.example.org", "user", "alice", "")
        assert store.get(key) is None
    finally:
        host.close()


def test_budget_window_up_to_max_ttl_is_accepted() -> None:
    """A budget window of at most the store's `max_ttl` works."""
    host = window_host(3600, budget_window=3600)
    try:
        run = host.start(
            make_inbound(make_task(outputs=["s3://fi-work/a"])), ALICE, request_id="r1"
        )
        run.request()
        next(run.attempts([fi()])).succeeded(make_response(), remote_id="remote-1")
        assert run.executions[-1].annotations == {"outputs_recorded": 1}
    finally:
        host.close()


def test_budget_window_check_names_both_settings() -> None:
    """The error says which settings to change."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    store = FailingStore()
    store.max_ttl = 3600
    outbound = make_outbound(make_task(), backend=fi())
    message = (
        r"budget_window \(86400 s\).*max_ttl \(3600 s\).*"
        r'plugins\.available\."tes\.data\.placement"\.store\.max_ttl'
    )
    with pytest.raises(PluginError, match=message):
        plugin.on_forward(outbound, make_context(store=store))


def test_failed_attempts_take_no_budget(host: PluginHost) -> None:
    """A store failure in one attempt takes no budget; the next takes it once.

    Args:
        host: Plugin host.
    """
    backend = host.store_settings(PLUGIN_ID).backend
    original = backend.get
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise StoreError("blip")
        return original(*args, **kwargs)

    task = make_task(["s3://work/in"], ["s3://fi-work/a", "s3://fi-work/b"])
    run = host.start(make_inbound(task), ALICE, request_id="r1")
    run.request()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backend, "get", flaky)
        attempt = next(run.attempts([fi(), cz()]))
        attempt.succeeded(make_response(), remote_id="remote-1")
    store = host.store(PLUGIN_ID)
    key = store.key_for("writes", "https://issuer.example.org", "user", "alice", "")
    assert store.get(key) == 2
    assert [(e.phase, e.outcome) for e in run.executions] == [
        ("forward", "error"),
        ("forward", "ok"),
        ("response", "ok"),
    ]


def test_full_store_fails_forwarding() -> None:
    """A store failure while checking the budget fails forwarding."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    outbound = make_outbound(make_task(outputs=["s3://fi-work/y"]), backend=fi())
    with pytest.raises(StoreError):
        plugin.on_forward(outbound, make_context(store=FailingStore()))


def test_lookup_budget_is_enforced() -> None:
    """Requests that need too many index reads fail."""
    h = harness(max_lookups=2)
    with pytest.raises(PipelineRejected, match="index reads") as info:
        h.run_forward(fi(), make_inbound(make_task(["s3://work/a/b/c"])), ALICE)
    assert info.value.code == 422


def test_noted_entries_dont_count_as_lookups() -> None:
    """Reads for entries noted at acceptance come on top of `max_lookups`."""
    h = harness(max_lookups=4)
    submit(h, fi(), make_task(outputs=["s3://fi-work/a/"]))
    # 4 reads for finished writes (the prefix is a level, too), then 3 more
    assert urls(forward(h, fi(), make_task(["s3://work/a/b/c"]))) == [
        "s3://fi-work/a/b/c"
    ]


def test_deep_paths_use_nearest_levels() -> None:
    """Directory entries more than 32 levels up aren't found."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/top/"]))
    deep = "/".join(f"d{i}" for i in range(40))
    assert urls(forward(h, fi(), make_task([f"s3://work/top/{deep}"]))) == [
        f"https://cz.example.org/work/top/{deep}"
    ]
    shallow = "/".join(f"d{i}" for i in range(10))
    assert urls(forward(h, fi(), make_task([f"s3://work/top/{shallow}"]))) == [
        f"s3://fi-work/top/{shallow}"
    ]


def test_too_many_urls_are_rejected() -> None:
    """Requests with more than `max_urls` logical inputs or outputs fail."""
    h = harness(max_urls=2)
    inputs = [f"s3://work/{index}" for index in range(3)]
    with pytest.raises(PipelineRejected, match="At most 2") as info:
        h.run_forward(fi(), make_inbound(make_task(inputs)), ALICE)
    assert info.value.code == 422
    outputs = [f"s3://fi-work/{index}" for index in range(3)]
    with pytest.raises(PipelineRejected, match="At most 2"):
        h.run_forward(fi(), make_inbound(make_task(outputs=outputs)), ALICE)


def test_duplicate_outputs_are_recorded_once() -> None:
    """Outputs of the same object count once."""
    h = harness(max_urls=1)
    submit(h, fi(), make_task(outputs=["s3://fi-work/x", "s3://fi-work/x/"]))
    assert h.executions[-1].annotations == {"outputs_recorded": 1}


def test_stale_entries_are_counted() -> None:
    """Entries of Nodes no longer configured are ignored and counted."""
    h = harness()
    submit(h, fi(), make_task(outputs=["s3://fi-work/x"]))
    nodes = {"cz": CONFIG["nodes"]["cz"], "de": {"prefix": "s3://de/"}}
    h2 = PluginHarness(
        Placement,
        config=CONFIG | {"nodes": nodes},
        plugin_id=PLUGIN_ID,
        store_backend=h.host._store_backend,  # the same entries
    )
    payload = forward(h2, cz(), make_task(["s3://work/x"]))
    assert urls(payload) == ["https://cz.example.org/work/x"]
    assert h2.executions[-1].annotations["stale_entries"] == 1


def test_backends_without_node_label_record_no_comparison() -> None:
    """Without the backend's Node, inputs at other Nodes aren't counted."""
    h = harness()
    forward(h, make_backend("x"), make_task(["s3://work/x"]))
    assert h.executions[-1].annotations == {
        "inputs_from_index": 0,
        "inputs_at_default_node": 1,
    }


def test_identity_node_maps_to_itself() -> None:
    """A Node whose prefix is the logical one keeps logical URLs."""
    nodes = {"cz": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi-work/"}}
    h = harness(nodes=nodes)
    submit(h, cz(), make_task(outputs=["s3://work/run/x"]))
    assert h.executions[-1].annotations == {"outputs_recorded": 1}
    submit(h, fi(), make_task(outputs=["s3://fi-work/run/y"]))
    payload = forward(h, cz(), make_task(["s3://work/run/x", "s3://work/run/y"]))
    assert urls(payload) == ["s3://work/run/x", "s3://fi-work/run/y"]


def test_store_errors_fail_forwarding() -> None:
    """Without the index, logical URLs are never forwarded unresolved."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    outbound = make_outbound(make_task(["s3://work/x"]), backend=fi())
    with pytest.raises(StoreError):
        plugin.on_forward(outbound, make_context(store=FailingStore()))


def test_store_errors_after_acceptance_are_recorded() -> None:
    """Failed budget or index writes of an accepted task are annotated."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    ctx = make_context(store=FailingStore(), state={"written": [["fi", "a", False]]})
    plugin.on_response(make_response(), ctx)
    assert ctx.annotations == {
        "store_error": True,
        "outputs_recorded": 0,
        "outputs_unrecorded": 1,
    }


def test_contexts_without_store_record_nothing() -> None:
    """Hand-built contexts without store use the default Node only."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    outbound = make_outbound(
        make_task(["s3://work/x"], ["s3://fi-work/y"]), backend=fi()
    )
    ctx = make_context()
    plugin.on_forward(outbound, ctx)
    assert urls(outbound.payload) == ["https://cz.example.org/work/x"]
    assert ctx.state == {"written": [["fi", "y", False]]}
    plugin.on_response(make_response(), ctx)
    assert ctx.annotations["outputs_unrecorded"] == 1


def test_failover_notes_outputs_per_attempt() -> None:
    """Each attempt notes the outputs of its own payload."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    ctx = make_context(state={"written": [["fi", "old", False]]})
    plugin.on_forward(make_outbound(make_task(), backend=cz()), ctx)
    assert ctx.state == {}


def test_rejected_is_raised_by_hook() -> None:
    """The hook itself raises `Rejected` (the engine turns it into a 4xx)."""
    plugin = Placement(
        PLUGIN_ID, PlacementConfig.model_validate(CONFIG | {"default_node": None})
    )
    with pytest.raises(Rejected):
        plugin.on_forward(
            make_outbound(make_task(["s3://work/x"]), backend=fi()), make_context()
        )
