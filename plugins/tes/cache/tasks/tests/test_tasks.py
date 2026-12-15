"""Tests of the plugin `tes.cache.tasks`.

Unit tests call the hooks with a context of their own (e.g., with a store
that fails); the other tests use FOCA's plugin test kit
(`foca.plugins.testing`): the contract checks, a harness that runs the
plugin through the real engine with a fake HTTP client and an in-memory
store, and a pipeline that loads the plugin through its installed entry
point, as gateway apps do.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta
from importlib.metadata import entry_points
import time
from typing import Any

from foca.plugins import Context, Principal, StoreError
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.errors import NoBackendAvailable
from foca.plugins.store import MemoryStoreBackend, StoreEntry
from foca.plugins.testing import (
    FakeHttp,
    PluginHarness,
    check_plugin_contract,
    make_backend,
    make_inbound,
    make_outbound,
    make_principal,
    make_response,
)
from foca.utils.http import RequestNotSent
from pydantic import BaseModel, ValidationError
import pytest

import foca_plugins.tes.cache.tasks as tasks_module
from foca_plugins.tes.cache.tasks import (
    ENTRY_KEY,
    GENERATION_KEY,
    LINEAGE_KEY,
    PREFIX_KEY,
    Tasks,
    TasksConfig,
    TasksParams,
    _ambiguous,
    _location,
    _mark,
    _parents,
    _prefixes,
)
from foca_plugins.tes.cache.tasks.key import task_key

PLUGIN_ID = "tes.cache.tasks"
GATEWAY = "https://gw.example.org/ga4gh/tes/v1"
MINIMAL: dict[str, Any] = {
    "gateway_url": GATEWAY + "/",
    "copy_image": "busybox:1.37",
    "immutable_urls": [r"https://data\.example\.org/v[0-9]+/.*"],
}
# most tests run with the operator's trust assumptions that the defaults
# don't make: images' tags don't move, and only the gateway writes outputs
CONFIG: dict[str, Any] = {
    **MINIMAL,
    "lineage_locations": ["s3://bucket", "https://store.example.org/out/"],
    "require_image_digest": False,
}
DIGEST = "sha256:" + "0" * 64
INPUT = "https://data.example.org/v1/reads.fq"
ALICE = ("https://login.example.org", "user", "alice", "")


def fake_token(name: str) -> str:
    """Build an access token for tests.

    Args:
        name: Name of the token's user.

    Returns:
        Token.
    """
    return f"token-{name}"


def task_url(task_id: str) -> str:
    """Get the URL of the gateway's task endpoint, as the plugin calls it.

    Args:
        task_id: Identifier of the task.

    Returns:
        URL, with the view.
    """
    return f"{GATEWAY}/tasks/{task_id}?view=BASIC"


def make_task(
    run: str = "run-1", input_url: str = INPUT, output: str = "s3://bucket/{run}/b"
) -> dict[str, Any]:
    """Build a cacheable task, new for each use.

    Args:
        run: Part of the output URL, as workflow engines use one per run.
        input_url: URL of the input.
        output: Template of the output URL.

    Returns:
        Task.
    """
    return {
        "name": "align",
        "executors": [
            {"image": "quay.io/org/tool:1.2", "command": ["tool", "/in/a", "/out/b"]}
        ],
        "inputs": [{"url": input_url, "path": "/in/a"}],
        "outputs": [{"url": output.format(run=run), "path": "/out/b"}],
        "resources": {"cpu_cores": 4, "disk_gb": 10},
    }


def earlier(
    task_id: str = "t1", state: str | None = "COMPLETE", **fields: Any
) -> dict[str, Any]:
    """Build an earlier task as the gateway serves it.

    Args:
        task_id: Identifier.
        state: State.
        fields: Further fields.

    Returns:
        Task.
    """
    task = {
        **make_task("run-1"),
        "id": task_id,
        "state": state,
        "logs": [
            {
                "start_time": "2026-12-01T10:00:00Z",
                "end_time": "2026-12-01T10:10:00Z",
            }
        ],
    }
    task.update(fields)
    return task


def alice(**kwargs: Any) -> Principal:
    """Build the caller alice, with a token.

    Args:
        kwargs: Further arguments of `make_principal()`.

    Returns:
        Caller.
    """
    return make_principal("alice", token=fake_token("a"), **kwargs)


def harness(
    config: dict[str, Any] | None = None, params: dict[str, Any] | None = None
) -> PluginHarness:
    """Build a harness with a fake HTTP client.

    Args:
        config: Settings to add to `CONFIG`.
        params: Parameters.

    Returns:
        Harness.
    """
    return PluginHarness(
        Tasks,
        config={**CONFIG, **(config or {})},
        params=params or {},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
    )


def submit(
    h: PluginHarness,
    task: dict[str, Any],
    task_id: str,
    principal: Principal,
    backend: str = "a",
) -> dict[str, Any]:
    """Run a task through the request, forward and response phases.

    Args:
        h: Harness.
        task: Task.
        task_id: Identifier that the gateway gives the task.
        principal: Caller.
        backend: Identifier of the backend that accepts the task.

    Returns:
        Annotations per phase.
    """
    h.run_response(
        make_response(client_payload={"id": task_id}),
        backend=make_backend(backend),
        inbound=make_inbound(task),
        principal=principal,
    )
    return {e.phase: e.annotations for e in h.executions}


def outcome(h: PluginHarness, task: dict[str, Any], principal: Principal) -> Any:
    """Run the request phase of a task.

    Args:
        h: Harness.
        task: Task.
        principal: Caller.

    Returns:
        The request's payload after the phase, and the annotations.
    """
    payload = h.run_request(make_inbound(task), principal).payload
    return payload, h.executions[0].annotations


def entry_key(h: PluginHarness, task: dict[str, Any]) -> str:
    """Get the store key of the entry of alice's task.

    Args:
        h: Harness.
        task: Task (with inputs identified by URL patterns).

    Returns:
        Key.
    """
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    key = task_key(task, plugin._identify)
    return h.store.key_for(ENTRY_KEY, *ALICE, key)


def entry_key_of(h: PluginHarness, task_id: str) -> str:
    """Get the store key of the entry that holds a task of alice.

    Args:
        h: Harness.
        task_id: Identifier of a task that wrote `s3://bucket/r/c`.

    Returns:
        Key.
    """
    record = tasks_module._decode(
        h.store.get(h.store.key_for(LINEAGE_KEY, "s3://bucket/r/c"))
    )
    assert record is not None and record.task == task_id
    return h.store.key_for(ENTRY_KEY, *ALICE, record.key)


def entry(h: PluginHarness, task: dict[str, Any]) -> Any:
    """Get the store entry of alice's task.

    Args:
        h: Harness.
        task: Task.

    Returns:
        Stored entry, or `None`.
    """
    return h.store.get(entry_key(h, task))


def make_context(
    principal: Principal | None = None,
    params: BaseModel | None = None,
    store: Any = None,
    http: Any = None,
    state: dict[str, Any] | None = None,
    original: dict[str, Any] | None = None,
) -> Context:
    """Build the context of a hook call.

    Args:
        principal: Caller; defaults to alice.
        params: Parameters; defaults to those of `TasksParams()`.
        store: Plugin store.
        http: HTTP client.
        state: State of the plugin.
        original: Task as submitted.

    Returns:
        Context.
    """
    return Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=principal or alice(),
        params=TasksParams() if params is None else params,
        original=original or {},
        deadline=time.monotonic() + 10,
        state={} if state is None else state,
        request_id="r1",
        store=store,
        http=http,
    )


class FailingStore:
    """Plugin store whose operations fail."""

    def key_for(self, *parts: str) -> str:
        """Join the parts.

        Args:
            parts: Parts.

        Returns:
            Key.
        """
        return ":".join(parts)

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
    delete = get


class FailingDeleteStore(FailingStore):
    """Plugin store that finds an entry but fails to delete it."""

    def get(self, key: str, *args: Any, **kwargs: Any) -> Any:
        """Return an entry with one task.

        Args:
            key: Key.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Returns:
            Entry.
        """
        return {"tasks": [{"id": "t1"}]}

    def delete(self, key: str) -> bool:
        """Fail.

        Args:
            key: Key.

        Raises:
            StoreError: Always.
        """
        raise StoreError("down")


class FailingLineageStore(FailingDeleteStore):
    """Plugin store that finds an entry but fails to read lineage."""

    def get(self, key: str, *args: Any, **kwargs: Any) -> Any:
        """Fail for lineage; otherwise return an entry.

        Args:
            key: Key.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Returns:
            Entry.

        Raises:
            StoreError: For lineage records.
        """
        if key.startswith((LINEAGE_KEY, GENERATION_KEY)):
            raise StoreError("down")
        return super().get(key)


@pytest.fixture
def plugin() -> Tasks:
    """Create the plugin.

    Returns:
        Plugin.
    """
    return Tasks(PLUGIN_ID, TasksConfig.model_validate(CONFIG))


@pytest.fixture
def host() -> Iterator[PluginHost]:
    """Create a plugin host that loads the installed plugin.

    Yields:
        Host whose default pipeline runs the plugin.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG}},
            "pipeline": [{"id": "cache", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    host = PluginHost(conf, api="tes")
    yield host
    host.close()


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Tasks


def test_plugin_class_is_valid() -> None:
    """FOCA accepts the class for TES, with its phases and title."""
    assert check_plugin_class(Tasks, PLUGIN_ID, "tes") is Tasks
    assert Tasks.phases() == ("request", "route", "forward", "response")
    assert Tasks.capabilities == frozenset({"task-result-caching"})
    title, description = Tasks.summary()
    assert title == "Reuse the outputs of the owner's identical earlier tasks."
    assert description.startswith("Reuses the outputs")


def test_settings_have_defaults(plugin: Tasks) -> None:
    """Settings other than the gateway URL and the copy image are optional.

    Args:
        plugin: Plugin.
    """
    assert plugin.base_url == GATEWAY
    assert plugin.settings.cache_ttl == 7 * 86400
    assert plugin.settings.copy_command == ["true"]
    assert TasksParams().reuse is True
    defaults = TasksConfig.model_validate(MINIMAL)
    assert defaults.lineage_locations == []
    assert defaults.require_image_digest is True
    assert defaults.probe_etags is False


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (TasksConfig, {"copy_image": "i"}),
        (TasksConfig, {**CONFIG, "gateway_url": "http://gw.example.org"}),
        (TasksConfig, {**CONFIG, "gateway_url": "https://gw.example.org/?a=1"}),
        (TasksConfig, {**CONFIG, "gateway_url": "https://gw.example.org/#a"}),
        (TasksConfig, {**CONFIG, "immutable_urls": ["("]}),
        (TasksConfig, {**CONFIG, "entry_tasks": 0}),
        (TasksConfig, {**CONFIG, "copy_command": []}),
        (TasksConfig, {**CONFIG, "copy_command": ["true", ""]}),
        (TasksConfig, {**CONFIG, "other": 1}),
        (TasksParams, {"other": 1}),
    ],
)
def test_settings_are_validated(model: type[BaseModel], data: dict[str, Any]) -> None:
    """Invalid or unknown settings are refused.

    Args:
        model: Settings model.
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_invalid_pattern_is_named_not_shown() -> None:
    """The message names the position of an invalid pattern."""
    with pytest.raises(ValidationError, match=r"immutable_urls\.1 is no regular"):
        TasksConfig.model_validate({**CONFIG, "immutable_urls": ["a", "(secret"]})


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        inbound=make_inbound(make_task()),
        response=make_response(client_payload={"id": "t1"}),
    )


def test_miss_then_hit() -> None:
    """A task is recorded; the same task of the same owner becomes a copy."""
    h = harness()
    annotations = submit(h, make_task("run-1"), "t1", alice())
    assert annotations["request"] == {"cache": "miss"}
    assert annotations["response"] == {"cache_stored": True}
    assert entry(h, make_task()) == {"tasks": [{"id": "t1", "backend": "a"}]}
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {
        "cache": "hit",
        "source_backend": "a",
        "avoided_core_seconds": 2400.0,
    }
    assert payload == {
        "name": "align",
        "inputs": [{"url": "s3://bucket/run-1/b", "path": "/out/b", "type": "FILE"}],
        "outputs": [{"url": "s3://bucket/run-2/b", "path": "/out/b"}],
        "executors": [{"image": "busybox:1.37", "command": ["true"]}],
        "resources": {"cpu_cores": 1, "ram_gb": 0.5, "disk_gb": 10},
        "tags": {
            "cache.source_task": "t1",
            "cache.source_backend": "a",
            "cache.avoided_core_seconds": "2400",
        },
    }
    (call,) = h.http.calls
    assert call.headers == {"Authorization": "Bearer token-a"}


def test_copy_tasks_are_reused_with_their_source() -> None:
    """A copy task joins the entry, with the source and avoided seconds."""
    h = harness(config={"tag_prefix": ""})
    submit(h, make_task("run-1"), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice(), backend="b1")
    assert entry(h, make_task()) == {
        "tasks": [
            {
                "id": "t2",
                "backend": "b1",
                "source": "t1",
                "copied": "t1",
                "source_backend": "b1",
                "core_seconds": 2400.0,
                "reads": 1,
            },
            {"id": "t1", "backend": "b1"},
        ]
    }
    # the copy's own run time and backend don't count
    h.http.add(
        "GET",
        task_url("t2"),
        json=earlier(
            "t2",
            logs=[],
            inputs=[{"url": "s3://bucket/run-1/b", "path": "/out/b"}],
            outputs=make_task("run-2")["outputs"],
        ),
    )
    payload, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations == {
        "cache": "hit",
        "source_backend": "b1",
        "avoided_core_seconds": 2400.0,
    }
    assert payload["tags"] == {}


def test_no_hit_without_backend() -> None:
    """Without the backend that holds the outputs, a copy can't be pinned."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.store.set(entry_key(h, make_task()), {"tasks": [{"id": "t1"}]})
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss", "reason": "unknown_backend"}
    assert payload["executors"] == make_task()["executors"]


def test_custom_tag_prefix() -> None:
    """Copy tasks get the tags with the configured prefix."""
    h = harness(config={"tag_prefix": "x-"})
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, _ = outcome(h, make_task("run-2"), alice())
    assert payload["tags"] == {
        "x-source_task": "t1",
        "x-source_backend": "a",
        "x-avoided_core_seconds": "2400",
    }


def test_failed_copies_drop_their_source() -> None:
    """A failed copy takes the task it copied out of the entry.

    The retry runs the task anew instead of copying the same outputs again.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    submit(h, make_task("run-0"), "t0", alice())
    h.http.add("GET", task_url("t0"), json=earlier("t0", state="RUNNING"))
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t2", "t0"]
    h.store.set(
        entry_key(h, make_task()),
        {
            "tasks": [
                *entry(h, make_task())["tasks"],
                {"id": "t1", "backend": "a"},
            ]
        },
    )
    h.http.add("GET", task_url("t2"), json=earlier("t2", state="SYSTEM_ERROR"))
    payload, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations == {"reason": "invalidated", "cache": "miss"}
    assert payload["executors"] == make_task()["executors"]
    assert entry(h, make_task()) == {"tasks": [{"id": "t0", "backend": "a"}]}
    assert task_url("t1") not in [call.url for call in h.http.calls[-2:]]


def test_vanished_copies_keep_their_source() -> None:
    """A copy that isn't the caller's any more says nothing of its source."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    h.http.add("GET", task_url("t2"), status=404)
    _, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations["cache"] == "hit"
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t1"]


def test_copies_are_pinned_to_the_backend_of_the_outputs() -> None:
    """Only the backend that wrote the outputs gets the copy task."""
    h = harness()
    submit(h, make_task(), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    routed = h.run_route(
        [make_backend("b2"), make_backend("b1"), make_backend("b3")],
        inbound=make_inbound(make_task("run-2")),
        principal=alice(),
    )
    assert [backend.id for backend in routed] == ["b1"]
    # tasks that are no copies keep their candidates
    h.store.delete(entry_key(h, make_task()))
    routed = h.run_route(
        [make_backend("b2"), make_backend("b1")],
        inbound=make_inbound(make_task("run-2")),
        principal=alice(),
    )
    assert [backend.id for backend in routed] == ["b2", "b1"]


def test_copies_to_other_backends_are_refused() -> None:
    """The forward hook refuses other backends than the pin."""
    h = harness()
    submit(h, make_task(), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    with pytest.raises(NoBackendAvailable):
        submit(h, make_task("run-2"), "t2", alice(), backend="b2")
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t1"]


def test_tasks_run_anew_if_no_backend_took_their_copy() -> None:
    """A retry of a copy that no backend accepted runs the task itself.

    The pinned backend is no candidate, or refuses the copy; the entry stays.
    """
    h = harness()
    submit(h, make_task(), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    for candidates, kept, reasons in (
        (["b2", "b3"], [], {"reason": "backend_unavailable"}),
        (["b2", "b1"], ["b1"], {}),
    ):
        routed = h.run_route(
            [make_backend(name) for name in candidates],
            inbound=make_inbound(make_task("run-2")),
            principal=alice(),
        )
        assert [backend.id for backend in routed] == kept
        route = next(e for e in h.executions if e.phase == "route")
        assert route.annotations == reasons
        # the retry
        payload, annotations = outcome(h, make_task("run-2"), alice())
        assert annotations == {"reason": "copy_not_accepted", "cache": "miss"}
        assert payload["executors"] == make_task()["executors"]
        # once: the next task is copied again
        _, annotations = outcome(h, make_task("run-3"), alice())
        assert annotations["cache"] == "hit"


def test_accepted_copies_clear_the_flag() -> None:
    """After an accepted copy, the next task is looked up as usual."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    for number in (2, 3):
        annotations = submit(h, make_task(f"run-{number}"), f"t{number}", alice())
        assert annotations["request"]["cache"] == "hit"
        done = earlier(
            f"t{number}", outputs=make_task(f"run-{number}")["outputs"], logs=[]
        )
        h.http.add("GET", task_url(f"t{number}"), json=done)
    assert "copying" not in entry(h, make_task())


def test_misrouted_copies_are_not_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy accepted by another backend than its pin isn't recorded.

    It gets no entry and gives no lineage (for example, if its route and
    forward hooks timed out with `on_failure: skip`).

    Args:
        monkeypatch: Pytest fixture.
    """
    h = PluginHarness(
        Tasks,
        config=CONFIG,
        params={},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        on_failure="skip",
    )
    submit(h, make_task(), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())

    def fail(*args: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(h.plugin.instance, "on_route", fail)
    monkeypatch.setattr(h.plugin.instance, "on_forward", fail)
    annotations = submit(h, make_task("run-2"), "t2", alice(), backend="b2")
    assert annotations["request"]["cache"] == "hit"
    assert annotations["response"] == {"backend_mismatch": True}
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t1"]
    # its outputs have no lineage either
    monkeypatch.undo()
    done = earlier("t2", outputs=make_task("run-2")["outputs"])
    h.http.add("GET", task_url("t2"), json=done)
    _, annotations = outcome(h, make_task(input_url="s3://bucket/run-2/b"), alice())
    assert annotations["reason"] == "input_without_identity"


def test_lineage_inputs_need_their_writers_backend() -> None:
    """A task that read lineage inputs at another backend isn't recorded.

    It may have read other data than the writer wrote.
    """
    h = harness()
    submit(h, make_task("run-1"), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    reader = make_task(input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c")
    annotations = submit(h, reader, "r1", alice(), backend="b2")
    assert annotations["request"] == {"cache": "miss"}
    assert annotations["response"] == {"backend_mismatch": True}
    # its outputs have no lineage either
    h.http.add("GET", task_url("r1"), json=earlier("r1", outputs=reader["outputs"]))
    next_step = make_task(input_url=reader["outputs"][0]["url"], output="s3://bucket/d")
    _, annotations = outcome(h, next_step, alice())
    assert annotations["reason"] == "input_without_identity"
    annotations = submit(h, reader, "r2", alice(), backend="b1")
    assert annotations["response"] == {"cache_stored": True}


def test_lineage_inputs_need_a_known_writer_backend() -> None:
    """Without the writer's entry, an input has no lineage identity."""
    h = harness()
    submit(h, make_task("run-1"), "t1", alice(), backend="b1")
    h.store.delete(entry_key(h, make_task()))
    h.http.add("GET", task_url("t1"), json=earlier())
    reader = make_task(input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c")
    annotations = submit(h, reader, "r1", alice(), backend="b1")
    assert annotations["request"]["reason"] == "input_without_identity"


def test_last_forwarded_backend_is_recorded(plugin: Tasks) -> None:
    """Of several attempts, the backend of the last one is recorded.

    Args:
        plugin: Plugin.
    """
    h = harness()
    ctx = make_context(
        store=h.store,
        state={"owner": list(ALICE), "outputs": [], "key": "k"},
    )
    plugin.on_forward(make_outbound(backend=make_backend("b1")), ctx)
    plugin.on_forward(make_outbound(backend=make_backend("b2")), ctx)
    plugin.on_response(make_response(client_payload={"id": "t1"}), ctx)
    assert h.store.get(h.store.key_for(ENTRY_KEY, *ALICE, "k")) == {
        "tasks": [{"id": "t1", "backend": "b2"}]
    }


def test_forward_of_skipped_requests_notes_nothing(plugin: Tasks) -> None:
    """Requests that the plugin skipped get no backend.

    Args:
        plugin: Plugin.
    """
    ctx = make_context(state={})
    plugin.on_forward(make_outbound(backend=make_backend("b1")), ctx)
    assert "backend" not in ctx.state


def test_hit_without_run_time() -> None:
    """Earlier tasks without times give hits without avoided seconds."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(logs=None))
    payload, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "hit", "source_backend": "a"}
    assert payload["tags"] == {
        "cache.source_task": "t1",
        "cache.source_backend": "a",
    }


@pytest.mark.parametrize(
    "other",
    [
        make_principal("bob", token=fake_token("b")),
        make_principal(
            "alice", token=fake_token("a"), issuer="https://other.example.org"
        ),
        make_principal("alice", token=fake_token("a"), subject_type="client"),
        make_principal(
            "alice", token=fake_token("a"), subject_type="client", acting_for="carol"
        ),
    ],
)
def test_other_owners_never_hit(other: Principal) -> None:
    """Entries are scoped to issuer, subject type, subject and acted-for user.

    Args:
        other: Another caller.
    """
    h = harness(config={"cache_unattributed_clients": True})
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, annotations = outcome(h, make_task("run-2"), other)
    assert annotations == {"cache": "miss"}
    assert payload == make_task("run-2")
    assert h.http.calls == []


def client(acting_for: str | None = None) -> Principal:
    """Build the service client conquest, with a token.

    Args:
        acting_for: User that the client names.

    Returns:
        Caller.
    """
    return make_principal(
        "conquest",
        token=fake_token("c"),
        subject_type="client",
        acting_for=acting_for,
    )


def test_unattributed_clients_are_skipped() -> None:
    """Clients that name no user are not cached: users behind may differ."""
    h = harness()
    annotations = submit(h, make_task(), "t1", client())
    assert annotations["request"] == {
        "cache": "skipped",
        "reason": "unattributed_client",
    }
    assert annotations["response"] == {}
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, annotations = outcome(h, make_task("run-2"), client())
    assert annotations["cache"] == "skipped"
    assert payload == make_task("run-2")
    assert h.http.calls == []


def test_clients_acting_for_users_are_cached_per_user() -> None:
    """Clients that name the user are cached per user."""
    h = harness()
    submit(h, make_task(), "t1", client("carol"))
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), client("dave"))
    assert annotations == {"cache": "miss"}
    _, annotations = outcome(h, make_task("run-2"), client("carol"))
    assert annotations["cache"] == "hit"


def test_users_behind_one_client_are_kept_apart() -> None:
    """Users behind one client share no hits, and the client asks for tasks.

    As proTES passes them: the client is the caller and owns all tasks at the
    gateway (which would thus serve it carol's task for dave), and the user is
    named as stored there, with the issuer.
    """
    carol, dave = (f"{name}@https://issuer.example.org" for name in ("carol", "dave"))
    h = harness()
    submit(h, step(), "t1", client(carol))
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    _, annotations = outcome(h, make_task(output=MID), client(dave))
    assert annotations["cache"] == "miss"
    # neither by key, nor by lineage of what carol's task wrote
    _, annotations = outcome(h, step(), client(dave))
    assert annotations == {"cache": "miss"}
    _, annotations = outcome(h, reader("run-a"), client(dave))
    assert annotations["reason"] == "input_without_identity"
    assert h.http.calls == []
    _, annotations = outcome(h, step(), client(carol))
    assert annotations["cache"] == "hit"
    headers = {"Authorization": f"Bearer {client().token}"}
    assert [call.headers for call in h.http.calls] == [headers]


def test_unattributed_clients_can_be_opted_in() -> None:
    """With `cache_unattributed_clients`, a client is one owner."""
    h = harness(config={"cache_unattributed_clients": True})
    submit(h, make_task(), "t1", client())
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), client())
    assert annotations["cache"] == "hit"


@pytest.mark.parametrize("state", ["QUEUED", "RUNNING", "UNKNOWN"])
def test_running_tasks_are_skipped(state: str) -> None:
    """Earlier tasks that may still complete give a miss, and stay.

    Args:
        state: State of the earlier task.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(state=state))
    payload, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss"}
    assert payload == make_task("run-2")
    assert entry(h, make_task()) == {"tasks": [{"id": "t1", "backend": "a"}]}


def test_newer_running_task_falls_back_to_older() -> None:
    """The next task of an entry is tried after a running one."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    submit(h, make_task("run-2"), "t2", alice())
    h.http.add("GET", task_url("t2"), json=earlier("t2", state="RUNNING"))
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations["cache"] == "hit"


@pytest.mark.parametrize(
    "answer",
    [
        {"json": earlier(state="EXECUTOR_ERROR")},
        {"json": earlier(state="CANCELED")},
        {"json": earlier(state="PREEMPTED")},
        {"status": 404, "json": {}},
        {"status": 403, "json": {}},
        {"status": 401, "json": {}},
    ],
)
def test_failed_or_vanished_tasks_invalidate(answer: dict[str, Any]) -> None:
    """Failed, unknown-state or inaccessible earlier tasks remove the entry.

    Args:
        answer: Answer of the gateway.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), **answer)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"reason": "invalidated", "cache": "miss"}
    assert entry(h, make_task()) is None


@pytest.mark.parametrize(
    "answer",
    [
        {"status": 500, "json": {}},
        {"content": b"not json"},
        {"json": ["not", "a", "task"]},
        {"error": RequestNotSent("down")},
    ],
)
def test_failed_lookups_keep_the_entry(answer: dict[str, Any]) -> None:
    """Errors of the gateway give a miss, and the entry stays.

    Args:
        answer: Answer of the gateway.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), **answer)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"reason": "lookup_failed", "cache": "miss"}
    assert entry(h, make_task()) == {"tasks": [{"id": "t1", "backend": "a"}]}


def test_outputs_mismatch_is_a_miss() -> None:
    """An earlier task without the requested outputs is not reused."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(outputs=[]))
    payload, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss", "reason": "outputs_mismatch"}
    assert payload == make_task("run-2")


def test_entries_are_bounded_and_deduplicated() -> None:
    """Entries keep the newest `entry_tasks` tasks, each once."""
    h = harness(config={"entry_tasks": 2}, params={"reuse": False})
    for task_id in ("t1", "t2", "t2", "t3"):
        annotations = submit(h, make_task(), task_id, alice())
        assert annotations["request"] == {"cache": "miss", "reason": "reuse_off"}
    assert entry(h, make_task()) == {
        "tasks": [{"id": "t3", "backend": "a"}, {"id": "t2", "backend": "a"}]
    }


def test_invalid_entries_are_ignored() -> None:
    """Stored items without string identifier are skipped."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.store.set(
        entry_key(h, make_task()),
        {"tasks": ["x", {"id": 1}, {"id": "t1", "backend": "a"}]},
    )
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"
    h.store.set(entry_key(h, make_task()), {"tasks": "t1"})
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss"}


@pytest.mark.parametrize(
    ("principal", "expected"),
    [
        (make_principal(None), {"cache": "skipped", "reason": "no_owner"}),
        (make_principal("alice", token=None), {"reason": "no_lookup", "cache": "miss"}),
    ],
)
def test_callers_without_identity_or_token(
    principal: Principal, expected: dict[str, str]
) -> None:
    """Unidentified callers are skipped; callers without token never hit.

    Args:
        principal: Caller.
        expected: Expected annotations of the second request.
    """
    h = harness()
    submit(h, make_task(), "t1", principal)
    _, annotations = outcome(h, make_task("run-2"), principal)
    assert annotations == expected


@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({**make_task(), "outputs": []}, "no_outputs"),
        (
            make_task(input_url="https://elsewhere.example.org/x"),
            "input_without_identity",
        ),
        ({**make_task(), "inputs": [{"path": "/in/a"}]}, "input_without_identity"),
        (
            {**make_task(), "executors": [{"image": "tool", "command": ["x"]}]},
            "mutable_image_tag",
        ),
    ],
)
def test_tasks_that_cannot_be_cached_run_as_they_are(
    task: dict[str, Any], reason: str
) -> None:
    """Tasks without key are skipped, unchanged, and not stored.

    Args:
        task: Task.
        reason: Expected reason.
    """
    h = harness()
    annotations = submit(h, task, "t1", alice())
    assert annotations["request"] == {"cache": "skipped", "reason": reason}
    assert annotations["response"] == {}


def test_inline_content_identifies_inputs() -> None:
    """Inputs with inline content are identified by its hash."""
    h = harness()
    task = {**make_task(), "inputs": [{"content": "echo hi", "path": "/in/a"}]}
    annotations = submit(h, task, "t1", alice())
    assert annotations["request"] == {"cache": "miss"}


def test_lineage_identifies_outputs_of_earlier_tasks() -> None:
    """Outputs of an owner's earlier tasks identify the inputs that read them."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"] == {"cache": "miss"}
    # another owner's identical task has no lineage
    annotations = submit(
        h, downstream, "t3", make_principal("bob", token=fake_token("b"))
    )
    assert annotations["request"] == {
        "cache": "skipped",
        "reason": "input_without_identity",
    }


def test_uncached_tasks_remove_lineage() -> None:
    """A task without key that writes an output URL removes its lineage."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    overwrite = {
        **make_task(),
        "executors": [{"image": "tool:latest", "command": ["x"]}],
    }
    submit(h, overwrite, "t2", alice())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t3", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


FIXED = "s3://bucket/fixed/b"


def other_params(output: str = FIXED) -> dict[str, Any]:
    """Build a task with other parameters that writes the same output URL.

    Args:
        output: Output URL.

    Returns:
        Task.
    """
    return {
        **make_task(output=output),
        "executors": [{"image": "quay.io/org/tool:1.2", "command": ["tool", "-x"]}],
    }


def test_overwritten_outputs_are_not_reused() -> None:
    """A re-run misses if another task of the owner rewrote the outputs."""
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    submit(h, other_params(), "t2", alice())
    h.http.add(
        "GET", task_url("t1"), json=earlier(outputs=[{"url": FIXED, "path": "/out/b"}])
    )
    payload, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}
    assert payload == make_task(output="s3://bucket/new/b")
    assert entry(h, make_task(output=FIXED)) is None


def test_outputs_overwritten_by_uncached_tasks_are_not_reused() -> None:
    """Outputs rewritten by a task without key are not reused either."""
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    uncached = {**other_params(), "executors": [{"image": "tool", "command": ["x"]}]}
    submit(h, uncached, "t2", alice())
    h.http.add(
        "GET", task_url("t1"), json=earlier(outputs=[{"url": FIXED, "path": "/out/b"}])
    )
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_lineage_store_errors_give_misses(plugin: Tasks) -> None:
    """Hits whose outputs can't be checked are misses.

    Args:
        plugin: Plugin.
    """
    http = FakeHttp()
    http.add("GET", task_url("t1"), json=earlier())
    ctx = make_context(store=FailingLineageStore(), http=http)
    plugin.on_request(make_inbound(make_task("run-2")), ctx)
    assert ctx.annotations == {"reason": "store_error", "cache": "miss"}


@pytest.mark.parametrize(
    "output",
    [
        {"url": "s3://bucket/run-1/", "path": "/out/d", "type": "DIRECTORY"},
        {"url": "s3://bucket/run-1", "path": "/out/d", "type": "DIRECTORY"},
        {"url": "s3://bucket/run-1/b", "path": "/out/d", "type": "DIRECTORY"},
        {"url": "s3://bucket", "path": "/out/*.txt", "path_prefix": "/out"},
        {"url": "s3://bucket/run-1"},
    ],
)
def test_directory_writes_revoke_lineage_below(output: dict[str, Any]) -> None:
    """Directory or wildcard outputs revoke the lineage of files below.

    Args:
        output: Output of a task that rewrites the earlier output.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    writer = {**make_task(), "outputs": [output]}
    annotations = submit(h, writer, "t2", alice())
    assert annotations["request"]["cache"] == "skipped"
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t3", alice())
    assert annotations["request"]["reason"] == "input_without_identity"
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_directory_writes_keep_lineage_elsewhere() -> None:
    """Directory outputs revoke nothing outside their prefix."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    writer = {
        **make_task(),
        "outputs": [{"url": "s3://bucket/run-10", "path": "/d", "type": "DIRECTORY"}],
    }
    submit(h, writer, "t2", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"


def test_directory_inputs_get_no_lineage() -> None:
    """Directory inputs are never identified by lineage."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    downstream["inputs"][0]["type"] = "DIRECTORY"
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


def test_deep_urls_get_no_lineage() -> None:
    """URLs deeper than the plugin checks for directory writes get none."""
    h = harness()
    deep = "s3://bucket/" + "d/" * 40 + "b"
    submit(h, make_task(output=deep), "t1", alice())
    downstream = make_task(input_url=deep, output="s3://bucket/{run}/c")
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


def test_tasks_with_too_many_outputs_mark_their_directories() -> None:
    """Tasks with more than `max_outputs` outputs revoke lineage there only."""
    h = harness(config={"max_outputs": 1})
    submit(h, make_task("many"), "t1", alice())
    submit(h, make_task("run-5"), "t4", alice())
    many = {
        **make_task(),
        "outputs": [
            {"url": f"s3://bucket/many/{n}", "path": f"/out/{n}"} for n in range(3)
        ],
    }
    annotations = submit(h, many, "t2", alice())
    assert annotations["request"] == {"cache": "skipped", "reason": "too_many_outputs"}
    assert annotations["response"] == {}
    h.http.add("GET", task_url("t1"), json=earlier("t1"))
    downstream = make_task(input_url="s3://bucket/many/b", output="s3://bucket/{run}/c")
    annotations = submit(h, downstream, "t3", alice())
    assert annotations["request"]["reason"] == "input_without_identity"
    # files elsewhere keep their lineage
    h.http.add("GET", task_url("t4"), json=earlier("t4"))
    downstream = make_task(
        input_url="s3://bucket/run-5/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t5", alice())
    assert annotations["request"]["cache"] == "miss"


def test_hits_need_locations() -> None:
    """Without listed locations, outputs can't be checked: no hits."""
    h = harness(config={"lineage_locations": []})
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"reason": "unverifiable", "cache": "miss"}
    assert h.http.calls == []
    h = harness(config={"lineage_locations": ["s3://bucket"]})
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"


def test_vanished_tasks_leave_the_others() -> None:
    """A vanished task is removed from its entry; the next is checked."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    submit(h, make_task("run-2"), "t2", alice())
    h.http.add("GET", task_url("t2"), status=404, json={})
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations["cache"] == "hit"
    assert annotations["reason"] == "invalidated"
    assert entry(h, make_task()) == {"tasks": [{"id": "t1", "backend": "a"}]}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("s3://b/r/x", ["s3://b/r/x", "s3://b/r", "s3://b"]),
        ("s3://b/r/", ["s3://b/r", "s3://b"]),
        ("data/x", ["data/x", "data"]),
    ],
)
def test_prefixes(url: str, expected: list[str]) -> None:
    """URLs have their prefixes, longest first, without trailing slashes.

    Args:
        url: URL.
        expected: Prefixes.
    """
    assert _prefixes(url) == [*expected, ""]


class LaterBackend(MemoryStoreBackend):
    """In-memory store backend whose reads can be moved into the future.

    Attributes:
        later: Time added to the time of reads.
    """

    later = timedelta()

    def get(
        self, ns: str, key: str, now: datetime, timeout: float
    ) -> StoreEntry | None:
        """Get an entry, `later` than now.

        Args:
            ns: Namespace.
            key: Key.
            now: Current time.
            timeout: Seconds that the call may take.

        Returns:
            Entry, unless absent or expired at the later time.
        """
        return super().get(ns, key, now + self.later, timeout)


def test_entries_expire_after_cache_ttl() -> None:
    """Entries and lineage live for `cache_ttl` seconds."""
    backend = LaterBackend()
    h = PluginHarness(
        Tasks,
        config={**CONFIG, "cache_ttl": 60},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    backend.later = timedelta(seconds=59)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"
    backend.later = timedelta(seconds=61)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss"}


@pytest.mark.parametrize(
    ("config", "task", "reason"),
    [
        ({"require_image_digest": True}, make_task(), "image_without_digest"),
        (
            {"max_outputs": 1},
            {
                **make_task(),
                "outputs": [
                    {"url": "s3://bucket/b", "path": "/out/b"},
                    {"url": "s3://bucket/c", "path": "/out/c"},
                ],
            },
            "too_many_outputs",
        ),
        ({"mutable_image_tags": ["1.2"]}, make_task(), "mutable_image_tag"),
        (
            {"max_inputs": 1},
            {
                **make_task(),
                "inputs": [
                    {"content": "a", "path": "/in/a"},
                    {"content": "b", "path": "/in/b"},
                ],
            },
            "too_many_inputs",
        ),
    ],
)
def test_settings_decide_what_is_cached(
    config: dict[str, Any], task: dict[str, Any], reason: str
) -> None:
    """`require_image_digest`, `max_outputs` and `mutable_image_tags`.

    Args:
        config: Settings.
        task: Task that the settings make not cacheable.
        reason: Expected reason.
    """
    annotations = submit(harness(config=config), task, "t1", alice())
    assert annotations["request"] == {"cache": "skipped", "reason": reason}


def test_untagged_images_can_be_allowed() -> None:
    """Without mutable tags, images without tag are cached."""
    h = harness(config={"mutable_image_tags": []})
    task = {**make_task(), "executors": [{"image": "tool", "command": ["x"]}]}
    annotations = submit(h, task, "t1", alice())
    assert annotations["request"] == {"cache": "miss"}


def test_copy_tasks_use_the_copy_settings() -> None:
    """`copy_image`, `copy_command` and `copy_resources` make copy tasks."""
    h = harness(
        config={
            "copy_image": "copier@sha256:" + "0" * 64,
            "copy_command": ["sh", "-c", "exit 0"],
            "copy_resources": {"cpu_cores": 2, "ram_gb": 1.5},
        }
    )
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    payload, _ = outcome(h, make_task("run-2"), alice())
    assert payload["executors"] == [
        {"image": "copier@sha256:" + "0" * 64, "command": ["sh", "-c", "exit 0"]}
    ]
    assert payload["resources"] == {"cpu_cores": 2, "ram_gb": 1.5, "disk_gb": 10}


def fixed(task_id: str, **fields: Any) -> dict[str, Any]:
    """Build an earlier task that wrote `FIXED`, as the gateway serves it.

    Args:
        task_id: Identifier.
        fields: Further fields (e.g., `state`).

    Returns:
        Task.
    """
    return earlier(task_id, outputs=[{"url": FIXED, "path": "/out/b"}], **fields)


def test_rewrites_by_tasks_that_never_ran_still_count() -> None:
    """A rewriter of the same key that was canceled doesn't restore lineage.

    t0 (key K) writes U; t1 (K') rewrites U; t2 (K, sent by a step that
    only records) is accepted for U, but canceled before it wrote: U holds
    t1's data, so K's re-run misses.
    """
    backend, http = MemoryStoreBackend(), FakeHttp()
    h = PluginHarness(
        Tasks, config=CONFIG, plugin_id=PLUGIN_ID, http=http, store_backend=backend
    )
    recorder = PluginHarness(
        Tasks,
        config=CONFIG,
        params={"reuse": False},
        plugin_id=PLUGIN_ID,
        http=http,
        store_backend=backend,
    )
    submit(h, make_task(output=FIXED), "t0", alice())
    h.http.add("GET", task_url("t0"), json=fixed("t0"))
    submit(h, other_params(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    submit(recorder, make_task(output=FIXED), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2", state="CANCELED"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_overlapping_writers_contest_lineage() -> None:
    """A writer accepted while an earlier writer runs has no lineage."""
    h = harness()
    submit(h, other_params(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1", state="RUNNING"))
    submit(h, make_task(output=FIXED), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}
    downstream = make_task(input_url=FIXED, output="s3://bucket/{run}/c")
    annotations = submit(h, downstream, "t3", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


def test_finished_earlier_writers_leave_lineage() -> None:
    """A writer accepted after the earlier writer finished has lineage."""
    h = harness()
    submit(h, other_params(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1", state="EXECUTOR_ERROR"))
    submit(h, make_task(output=FIXED), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations["cache"] == "hit"


def test_inputs_need_a_complete_writer() -> None:
    """Outputs of running or failed tasks give inputs no lineage identity."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    for state in ("RUNNING", "SYSTEM_ERROR"):
        h.http.add("GET", task_url("t1"), json=earlier(state=state))
        annotations = submit(h, downstream, "t2", alice())
        assert annotations["request"]["reason"] == "input_without_identity"


def test_outputs_of_failed_copies_have_no_lineage() -> None:
    """A copy task whose copy failed gives its outputs no lineage."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    h.http.add("GET", task_url("t2"), json=earlier("t2", state="SYSTEM_ERROR"))
    downstream = make_task(
        input_url="s3://bucket/run-2/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t3", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


def test_lineage_checks_are_bounded() -> None:
    """Beyond `max_lineage_checks` reads, inputs have no lineage identity."""
    h = harness(config={"max_lineage_checks": 0})
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"]["reason"] == "input_without_identity"
    assert h.http.calls == []


def test_rewrites_by_other_owners_count() -> None:
    """Another owner's rewrite of a URL revokes the owner's lineage."""
    h = harness()
    bob = make_principal("bob", token=fake_token("b"))
    submit(h, make_task(output=FIXED), "t1", alice())
    submit(h, other_params(), "t2", bob)
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


@pytest.mark.parametrize(
    "writer",
    [
        make_principal(None),
        make_principal("conquest", token=fake_token("c"), subject_type="client"),
    ],
)
def test_rewrites_by_skipped_callers_count(writer: Principal) -> None:
    """Rewrites by callers that the plugin skips revoke lineage too.

    Args:
        writer: Caller that the plugin skips.
    """
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    submit(h, other_params(), "t2", writer)
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_directory_writes_of_other_owners_count() -> None:
    """Another owner's directory output revokes the lineage below it."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    writer = {
        **make_task(),
        "outputs": [{"url": "s3://bucket/run-1", "path": "/d", "type": "DIRECTORY"}],
    }
    submit(h, writer, "t2", make_principal("bob", token=fake_token("b")))
    h.http.add("GET", task_url("t1"), json=earlier())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_rewrites_without_request_state_count() -> None:
    """Accepted tasks whose `request` step failed revoke lineage too."""
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=alice(),
        params=TasksParams(),
        original=other_params(),
        deadline=time.monotonic() + 10,
        state={},
        store=h.store,
    )
    instance = h.plugin.instance
    assert isinstance(instance, Tasks)
    instance.on_response(make_response(client_payload={"id": "t2"}), ctx)
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_urls_are_compared_with_lowercase_scheme_and_host() -> None:
    """Scheme and host of URLs are case-insensitive for lineage."""
    h = harness()
    submit(h, make_task(output="S3://Bucket/{run}/b"), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"] == {"cache": "miss"}
    writer = {
        **make_task(),
        "outputs": [{"url": "S3://BUCKET/run-1", "path": "/d", "type": "DIRECTORY"}],
    }
    submit(h, writer, "t3", alice())
    annotations = submit(h, downstream, "t4", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


class FullBackend(MemoryStoreBackend):
    """In-memory store backend that can refuse writes of new entries.

    Attributes:
        full: Whether writes of new entries are refused, as by a full
            namespace (replacements of the same size are not).
    """

    full = False

    def set(self, ns: str, key: str, value: str, *args: Any, **kwargs: Any) -> None:
        """Set a value, unless it is new and the store is full.

        Args:
            ns: Namespace.
            key: Key.
            value: Value as compact JSON.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Raises:
            StoreError: The store is full and the key is new (as
                `StoreFullError` does from FOCA 0.23 on).
        """
        if self.full and (ns, key) not in self._entries:
            # `StoreFullError` from FOCA 0.23 on, a `StoreError`
            raise StoreError("full")
        super().set(ns, key, value, *args, **kwargs)


def test_unanswered_writers_revoke_lineage() -> None:
    """A task whose backend didn't answer may have rewritten its outputs."""
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    new = make_task(output="s3://bucket/new/b")
    _, annotations = outcome(h, new, alice())
    assert annotations["cache"] == "hit"
    h.run_forward(inbound=make_inbound(other_params()), principal=alice())
    _, annotations = outcome(h, new, alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_failed_attempts_do_not_contest_the_accepted_one() -> None:
    """The next backend's acceptance settles what an attempt announced."""
    h = harness()
    submit(h, make_task(output=FIXED), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    task = other_params()
    ctx = make_context(store=h.store, original=task, principal=alice(), http=h.http)
    plugin.on_request(make_inbound(task), ctx)
    for name in ("a", "b"):
        plugin.on_forward(make_outbound(backend=make_backend(name)), ctx)
    plugin.on_response(make_response(client_payload={"id": "t2"}), ctx)
    record = tasks_module._decode(h.store.get(h.store.key_for(LINEAGE_KEY, FIXED)))
    assert record is not None
    assert (record.task, record.contested) == ("t2", False)


def test_full_stores_do_not_repeat_failing_copies() -> None:
    """If the store has no room for the flag, the entry is deleted."""

    class GrowthRefusing(MemoryStoreBackend):
        """In-memory store backend that can refuse to grow."""

        full = False

        def set(self, ns: str, key: str, value: str, *args: Any, **kwargs: Any) -> None:
            """Set a value, unless it needs more room than the one before.

            Args:
                ns: Namespace.
                key: Key.
                value: Value as compact JSON.
                args: Further arguments.
                kwargs: Further keyword arguments.

            Raises:
                StoreError: The store is full.
            """
            if self.full and "copying" in value:
                raise StoreError("full")
            super().set(ns, key, value, *args, **kwargs)

    backend = GrowthRefusing()
    h = PluginHarness(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    submit(h, make_task(), "t1", alice(), backend="b1")
    h.http.add("GET", task_url("t1"), json=earlier())
    backend.full = True
    routed = h.run_route(
        [make_backend("b2")],
        inbound=make_inbound(make_task("run-2")),
        principal=alice(),
    )
    assert routed == []
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss"}


def test_full_stores_revoke_lineage() -> None:
    """A write that a full store refuses resets the lineage generation."""
    backend = FullBackend()
    h = PluginHarness(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    submit(h, make_task(output=FIXED), "t1", alice())
    backend.full = True
    writer = {
        **make_task(),
        "outputs": [{"url": "s3://bucket/fixed", "path": "/d", "type": "DIRECTORY"}],
    }
    annotations = submit(h, writer, "t2", alice())
    assert annotations["forward"] == {"store_error": True, "lineage_reset": True}
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_full_stores_without_generation_give_no_lineage() -> None:
    """Without a generation that can be stored, nothing has lineage."""
    backend = FullBackend()
    backend.full = True
    h = PluginHarness(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    annotations = submit(h, make_task(), "t1", alice())
    assert annotations["response"] == {"store_error": True}
    h.http.add("GET", task_url("t1"), json=earlier())
    downstream = make_task(
        input_url="s3://bucket/run-1/b", output="s3://bucket/{run}/c"
    )
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


@pytest.mark.parametrize(
    ("url", "location", "mark"),
    [
        ("S3://Bucket/Run/x", "s3://bucket/Run/x", "s3://bucket/Run/x"),
        ("s3://bucket", "s3://bucket", "s3://bucket"),
        ("https://H.example:443/a", "https://h.example/a", "https://h.example/a"),
        ("http://h.example.:80/a", "http://h.example/a", "http://h.example/a"),
        ("https://h.:08443/a", "https://h:8443/a", "https://h:8443/a"),
        ("https://h:/a", "https://h/a", "https://h/a"),
        ("https://[::1]:443/a", "https://[::1]/a", "https://[::1]/a"),
        ("https://h:8443/a@b", "https://h:8443/a@b", "https://h:8443/a@b"),
        ("file:///data/f", "file:///data/f", "file:///data/f"),
        ("http://10.0.0.5:9000/a", "http://10.0.0.5:9000/a", "http://10.0.0.5:9000/a"),
        ("http://[0:0::1]/a", "http://[::1]/a", "http://[::1]/a"),
        ("s3://2024/a", "s3://2024/a", "s3://2024/a"),
        # other spellings of a file
        ("http://[::ffff:10.0.0.5]/a", None, "http://10.0.0.5/a"),
        ("https://h:0/a", None, "https://h/a"),
        ("https://h:000/a", None, "https://h/a"),
        ("https://u:p@h/a/b", None, "https://h/a/b"),
        ("https://h/a/b?sig=%2F..", None, "https://h/a/b"),
        ("https://h/a/b#part", None, "https://h/a/b"),
        ("https://h/%61/b", None, "https://h/a/b"),
        ("https://h/a//b/", None, "https://h/a/b"),
        ("https://h/a;v=1/b", None, "https://h/a/b"),
        ("https://%68/a", None, "https://h/a"),
        ("https://h?x", None, "https://h"),
        ("https://h/a/QC report.html", None, "https://h/a/QC report.html"),
        ("https://h/a/100%25.txt", None, "https://h/a/100%.txt"),
        ("https://h/a/%2562", None, "https://h/a/b"),
        ("https://h/a%2Fb", None, "https://h/a/b"),
        ("https://h/a/b%3Fx", None, "https://h/a/b"),
        (" ht\ttps://h/a\n", None, "https://h/a"),
        ("\u2003https://h/a", None, "https://h/a"),
        ("https://h/\u00e9", None, "https://h/\u00e9"),
        ("file://localhost/data/f", None, "file:///data/f"),
        ("file:/data/f", None, "file:///data/f"),
        ("/data/f", None, "file:///data/f"),
        # may name any file of the host
        ("https:///h/a", None, "https://h"),
        ("https:/h/a", None, "https://h"),
        ("s3:/bucket/a", None, "s3://bucket"),
        ("data/f", None, "file://"),
        ("", None, "file://"),
        ("https://h/x%252F..%252Fa", None, "https://h"),
        ("https://h/a\x00b", None, "https://h"),
        # may name any file
        ("https://h .example/a", None, ""),
        ("https://\uff53tore.example.org/a", None, ""),
        ("https://st\u00adore.example.org/a", None, ""),
        ("https://h%40x/a", None, ""),
        ("http://0x0a.0.0.5/a", None, ""),
        ("http://167772165/a", None, ""),
        ("http://10.0.0.05/a", None, ""),
        ("http://[::1::]/a", None, ""),
        ("//h/a", None, ""),
        ("https://h\\a", None, ""),
        ("https:\\\\h\\a", None, ""),
        ("https://h?@x/a", None, ""),
        ("https:", None, ""),
        ("\u00e9://h/a", None, ""),
        ("https://h/x/../a/b", None, "https://h"),
        ("https://h/x/%2e%2e/a", None, "https://h"),
        ("https://h/x/..;v/a", None, "https://h"),
        ("https://h/x\\a", None, "https://h"),
    ],
)
def test_locations(url: str, location: str | None, mark: str) -> None:
    """Only plain URLs are locations; others are marked where they may write.

    Args:
        url: URL.
        location: Its location.
        mark: What a write of it may change.
    """
    assert _location(url) == location
    assert _mark(url) == mark


@pytest.mark.parametrize(
    "url",
    [
        "https://h/%" + "25" * 100_000,
        "https://h:" + "0" * 100_000 + "x/a",
        "https://" + "a." * 100_000 + "!/a",
        "https://h/" + "%61;/" * 50_000,
    ],
)
def test_long_urls_take_little_time(url: str) -> None:
    """The time to read a URL doesn't grow with the square of its length.

    Args:
        url: URL.
    """
    start = time.monotonic()
    _location(url)
    _mark(url)
    assert time.monotonic() - start < 2


@pytest.mark.parametrize(
    "location",
    [
        "s3://",
        "bucket/a",
        "s3://bucket/a/../b",
        "s3://bucket/%61",
        "https://u@h/a",
        "https://h/a?x",
        "s3://bucket//a",
        "s3://bucket/a//",
        "s3://bucket" + "/a" * 32,
    ],
)
def test_unclear_locations_are_refused(location: str) -> None:
    """Locations that could never match, or other files, are config errors.

    Args:
        location: Location.
    """
    with pytest.raises(ValidationError, match=r"lineage_locations\.1 "):
        TasksConfig.model_validate(
            {**CONFIG, "lineage_locations": ["s3://bucket", location]}
        )


@pytest.mark.parametrize(
    ("locations", "covered"),
    [
        (["s3://bucket/w"], True),
        (["S3://Bucket/w/"], True),
        (["s3://other", "s3://bucket"], True),
        (["s3://bucket/w/mid"], True),
        (["s3://bucket/w/mi"], False),
        (["s3://bucket/w/mid/x"], False),
        (["s3://bucket/W"], False),
        (["s3://buck"], False),
        (["https://bucket/w"], False),
    ],
)
def test_reuse_needs_listed_locations(locations: list[str], covered: bool) -> None:
    """Outputs and lineage inputs count only in listed locations.

    Args:
        locations: Setting `lineage_locations`.
        covered: Whether they hold `MID`, by whole path segments.
    """
    h = harness(config={"lineage_locations": locations})
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    _, annotations = outcome(h, step(), alice())
    assert annotations["cache"] == ("hit" if covered else "miss")
    if not covered:
        assert annotations["reason"] == "unverifiable"
        # nothing is wrong with the task: it stays
        assert entry(h, step())["tasks"][0]["id"] == "t1"
    _, annotations = outcome(h, reader("run-a"), alice())
    assert annotations.get("reason") != "input_without_identity" or not covered
    assert (annotations["cache"] == "skipped") is not covered


def test_reuse_needs_locations_for_all_outputs() -> None:
    """One output outside the listed locations prevents a hit."""
    h = harness(config={"lineage_locations": ["s3://bucket/a"]})
    task = make_task(output="s3://bucket/a/x")
    task["outputs"].append({"url": "s3://bucket/ab/y", "path": "/out/y"})
    submit(h, task, "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=task["outputs"]))
    _, annotations = outcome(h, task, alice())
    assert annotations == {"reason": "unverifiable", "cache": "miss"}


def test_removed_locations_end_reuse() -> None:
    """Tasks that read in a location that is no longer listed aren't reused."""
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    task = make_task(input_url=MID, output="s3://bucket/r/c")
    submit(h, task, "r1", alice())
    h.http.add("GET", task_url("r1"), json=earlier("r1", outputs=task["outputs"]))
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    ctx = make_context(store=h.store)
    (item,) = h.store.get(entry_key_of(h, "r1"))["tasks"]
    assert plugin._holds(h.store, ALICE, item, ctx)
    config = {**CONFIG, "lineage_locations": ["s3://bucket/r"]}
    plugin.setup(TasksConfig.model_validate(config))
    assert not plugin._holds(h.store, ALICE, item, ctx)


@pytest.mark.parametrize("order", [1, -1])
def test_same_locations_keep_lineage(order: int) -> None:
    """The order of the listed locations, and repeated ones, don't matter.

    Args:
        order: Step through the locations.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    locations = [*CONFIG["lineage_locations"], "S3://bucket/"][::order]
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    plugin.setup(TasksConfig.model_validate({**CONFIG, "lineage_locations": locations}))
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"


def test_changed_locations_revoke_lineage() -> None:
    """What was written before a location was listed isn't reused.

    While it wasn't, others may have written there, also if it had been
    listed before.
    """
    h = harness()
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    both = TasksConfig.model_validate(CONFIG)
    one = TasksConfig.model_validate(
        {**CONFIG, "lineage_locations": ["https://store.example.org/out"]}
    )
    h.http.add("GET", task_url("t1"), json=earlier())
    plugin.setup(one)
    submit(h, make_task(), "t1", alice())
    plugin.setup(both)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["reason"] == "stale_outputs"
    submit(h, make_task(), "t1", alice())
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"
    plugin.setup(one)
    annotations = submit(h, other_params("s3://elsewhere/b"), "t2", alice())
    assert annotations["response"]["lineage_reset"] is True
    plugin.setup(both)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["reason"] == "stale_outputs"


@pytest.mark.parametrize(
    "alias",
    [
        "https://store.example.org:443/out/f",
        "https://STORE.example.org/out/f",
        "https://u@store.example.org/out/f",
        "https://store.example.org/out/f?versionId=1",
        "https://store.example.org/out/f#part",
        "https://store.example.org/out/%66",
        "https://store.example.org/out//f",
        "https://store.example.org/x/../out/f",
        "https://store.example.org/x/%2e%2e/out/f",
        " https://store.example.org/out/f",
        "ht\ttps://store.example.org/out/f",
        "https://store.exam\nple.org/out/f",
        "\u2003https://store.example.org/out/f",
        "https://\uff53tore.example.org/out/f",
        "https://store\u3002example.org/out/f",
        "https:///store.example.org/out/f",
        "https://store.example.org\\out\\f",
    ],
)
def test_writes_by_other_spellings_revoke_lineage(alias: str) -> None:
    """A write of another spelling of an output's URL makes it unknown.

    Args:
        alias: URL that names the same file.
    """
    h = harness()
    task = make_task(output="https://store.example.org/out/f")
    submit(h, task, "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=task["outputs"]))
    new = make_task(output="s3://bucket/new")
    _, annotations = outcome(h, new, alice())
    assert annotations["cache"] == "hit"
    submit(h, other_params(alias), "t2", make_principal("bob", token=fake_token("b")))
    _, annotations = outcome(h, new, alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_odd_file_names_spare_the_rest() -> None:
    """Spaces and percent signs in a file name end no other file's lineage."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    for name in ("QC report.html", "QC%20report.html", "100%25.txt"):
        submit(h, other_params(f"s3://bucket/bob/{name}"), "t2", client("bob"))
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["cache"] == "hit"


def test_runs_outside_the_locations_hide_no_others() -> None:
    """A newer task that can't be checked leaves the older ones usable."""
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    other = make_task(output="s3://elsewhere/b")
    assert submit(h, other, "t2", alice())["request"]["cache"] == "hit"
    h.http.add("GET", task_url("t2"), json=earlier("t2", outputs=other["outputs"]))
    payload, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations["cache"] == "hit"
    assert payload["inputs"][0]["url"] == make_task()["outputs"][0]["url"]
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t2", "t1"]


@pytest.mark.parametrize("extra", ["?sig=1", "#a", "/../f", "/%66"])
def test_unclear_urls_are_not_reused(extra: str) -> None:
    """Signed and other unclear output URLs in a location give no hits.

    Args:
        extra: What makes the URL unclear.
    """
    h = harness()
    task = make_task(output="https://store.example.org/out/f" + extra)
    submit(h, task, "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=task["outputs"]))
    _, annotations = outcome(h, task, alice())
    assert annotations == {"reason": "unverifiable", "cache": "miss"}


def test_writers_are_read_once_per_phase() -> None:
    """Inputs written by one task read that task once."""
    h = harness()
    two = {
        **make_task(),
        "outputs": [
            {"url": "s3://bucket/run-1/b", "path": "/out/b"},
            {"url": "s3://bucket/run-1/c", "path": "/out/c"},
        ],
    }
    submit(h, two, "t1", alice())
    h.http.add("GET", task_url("t1"), json={**earlier(), "outputs": two["outputs"]})
    downstream = {
        **make_task(output="s3://bucket/{run}/d"),
        "inputs": [
            {"url": "s3://bucket/run-1/b", "path": "/in/b"},
            {"url": "s3://bucket/run-1/c", "path": "/in/c"},
        ],
    }
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"] == {"cache": "miss"}
    assert len(h.http.calls) == 1


def test_canceling_writers_may_still_write() -> None:
    """An earlier writer that is still canceling contests the next one."""
    h = harness()
    submit(h, other_params(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=fixed("t1", state="CANCELING"))
    submit(h, make_task(output=FIXED), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


@pytest.mark.parametrize("state", ["CANCELING", None, "LATER"])
def test_canceling_tasks_stay_in_the_entry(state: str | None) -> None:
    """Tasks that may still write, or of unknown state, aren't removed.

    Args:
        state: State of the earlier task.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(state=state))
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations == {"cache": "miss"}
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t1"]


def test_files_below_live_markers_are_contested() -> None:
    """Files written below a marked directory stay contested.

    So their lineage doesn't revive when the directory's mark expires.
    """
    h = harness()
    writer = {
        **make_task(),
        "outputs": [{"url": "s3://bucket/fixed", "path": "/d", "type": "DIRECTORY"}],
    }
    submit(h, writer, "t1", alice())
    submit(h, make_task(output=FIXED), "t2", alice())
    h.store.delete(h.store.key_for(PREFIX_KEY, "s3://bucket/fixed"))
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_oversized_writers_mark_their_directories() -> None:
    """Writers with more than `max_outputs` outputs mark their directories."""
    h = harness(config={"max_outputs": 2})
    many = {
        **make_task(),
        "outputs": [
            {"url": f"s3://bucket/fixed/x{n}", "path": f"/out/{n}"} for n in range(3)
        ],
    }
    annotations = submit(h, many, "t1", alice())
    assert annotations["response"] == {}
    submit(h, make_task(output=FIXED), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


@pytest.mark.parametrize(
    ("urls", "limit", "expected"),
    [
        (["s3://b/r/x", "s3://b/r/y", "s3://b/q/z"], 2, ["s3://b/q", "s3://b/r"]),
        (["s3://b/r/x", "s3://b/r/y", "s3://b/q/z"], 1, ["s3://b"]),
        (["s3://a/x", "s3://b/y", "s3://c/z"], 2, None),
        (["s3://b"], 1, ["s3://b"]),
        (["data/x", "data/y/z"], 1, ["data"]),
    ],
)
def test_parents(urls: list[str], limit: int, expected: list[str] | None) -> None:
    """Oversized writers mark at most `limit` parent directories.

    Args:
        urls: Output URLs.
        limit: Most directories.
        expected: Directories; `None` if `limit` can't cover them.
    """
    assert _parents(urls, limit) == expected


def test_oversized_writers_across_locations_mark_them() -> None:
    """Oversized writers mark their top-level locations if need be."""
    locations = ["s3://bucket", "s3://bucket-0"]
    h = harness(config={"max_outputs": 1, "lineage_locations": locations})
    many = {
        **make_task(),
        "outputs": [
            {"url": f"s3://bucket-{n}/x", "path": f"/out/{n}"} for n in range(2)
        ],
    }
    annotations = submit(h, many, "t1", alice())
    assert annotations["response"] == {}
    submit(h, make_task(output="s3://bucket-0/y"), "t2", alice())
    h.http.add(
        "GET",
        task_url("t2"),
        json=earlier("t2", outputs=[{"url": "s3://bucket-0/y", "path": "/out/b"}]),
    )
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_unmarkable_oversized_writers_are_annotated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Oversized writers in more locations than markers are annotated.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(tasks_module, "MAX_MARKERS", 1)
    h = harness(config={"max_outputs": 1})
    many = {
        **make_task(),
        "outputs": [
            {"url": f"s3://bucket-{n}/x", "path": f"/out/{n}"} for n in range(2)
        ],
    }
    annotations = submit(h, many, "t1", alice())
    assert annotations["forward"] == {"lineage_reset": True, "lineage_unmarked": True}


def test_hits_read_the_generation_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reset after the request read the generation revokes its hit.

    Args:
        monkeypatch: Pytest fixture.
    """
    h = harness()
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    instance = h.plugin.instance
    assert isinstance(instance, Tasks)
    lookup = instance._lookup

    def reset_meanwhile(
        task: Any, key: str, owner: tuple[str, ...], ctx: Context
    ) -> Any:
        """Reset the generation after the request read it.

        Args:
            task: New task.
            key: Cache key.
            owner: Owner.
            ctx: Context of the call.

        Returns:
            What `_lookup()` returns.
        """
        assert ctx.store is not None
        stale = instance._generation(ctx.store, ctx)
        instance._reset(ctx.store, ctx)
        ctx.state["generation"] = stale
        return lookup(task, key, owner, ctx)

    monkeypatch.setattr(instance, "_lookup", reset_meanwhile)
    _, annotations = outcome(h, make_task("run-2"), alice())
    assert annotations["reason"] == "stale_outputs"


def test_delayed_responses_of_older_writers_are_contested() -> None:
    """A response recorded after a newer writer's record is contested.

    t1 is forwarded first, but its `response` step runs only after t2,
    which rewrote the URL, completed: the URL holds t2's data.
    """
    h = harness()
    instance = h.plugin.instance
    assert isinstance(instance, Tasks)
    ctx = make_context(store=h.store, http=h.http)
    task = make_task(output=FIXED)
    instance.on_request(make_inbound(task), ctx)
    instance.on_forward(make_outbound(task, backend=make_backend("a")), ctx)
    submit(h, other_params(), "t2", alice())
    h.http.add("GET", task_url("t2"), json=fixed("t2"))
    instance.on_response(make_response(client_payload={"id": "t1"}), ctx)
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


class BrokenBackend(MemoryStoreBackend):
    """In-memory store backend that can fail every write.

    Attributes:
        broken: Whether writes fail.
        deletes_fail: Whether deletes fail too while `broken`.
    """

    broken = False
    deletes_fail = False

    def set(self, ns: str, key: str, value: str, *args: Any, **kwargs: Any) -> None:
        """Set a value, unless broken.

        Args:
            ns: Namespace.
            key: Key.
            value: Value as compact JSON.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Raises:
            StoreError: The backend is broken.
        """
        if self.broken:
            raise StoreError("broken")
        super().set(ns, key, value, *args, **kwargs)

    def delete(self, ns: str, key: str, *args: Any, **kwargs: Any) -> bool:
        """Delete an entry, unless broken and `deletes_fail`.

        Args:
            ns: Namespace.
            key: Key.
            args: Further arguments.
            kwargs: Further keyword arguments.

        Returns:
            Whether an entry was deleted.

        Raises:
            StoreError: The backend is broken.
        """
        if self.broken and self.deletes_fail:
            raise StoreError("broken")
        return bool(super().delete(ns, key, *args, **kwargs))


@pytest.mark.parametrize("deletes_fail", [False, True])
def test_failed_resets_fail_closed(deletes_fail: bool) -> None:
    """Old lineage doesn't hold again after a reset failed.

    Args:
        deletes_fail: Whether deleting the generation fails as well.
    """
    backend = BrokenBackend()
    backend.deletes_fail = deletes_fail
    h = PluginHarness(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    submit(h, make_task(output=FIXED), "t1", alice())
    backend.broken = True
    annotations = submit(h, other_params(), "t2", alice())
    assert annotations["response"]["store_error"] is True
    assert annotations["response"].get("lineage_suspended", False) is deletes_fail
    backend.broken = False
    h.http.add("GET", task_url("t1"), json=fixed("t1"))
    _, annotations = outcome(h, make_task(output="s3://bucket/new/b"), alice())
    assert annotations["reason"] == "stale_outputs"


def test_lineage_can_be_turned_off() -> None:
    """Without lineage, outputs of earlier tasks have no identity."""
    h = harness(config={"lineage_locations": []})
    submit(h, make_task(), "t1", alice())
    downstream = make_task(input_url="s3://bucket/run-1/b")
    annotations = submit(h, downstream, "t2", alice())
    assert annotations["request"]["reason"] == "input_without_identity"
    url = "s3://bucket/run-1/b"
    assert h.store.get(h.store.key_for(LINEAGE_KEY, url)) is None


@pytest.mark.parametrize(
    ("answer", "cached"),
    [
        ({"headers": {"ETag": '"abc"'}}, True),
        ({"headers": {"ETag": 'W/"abc"'}}, False),
        ({"headers": {}}, False),
        ({"status": 404, "headers": {"ETag": '"abc"'}}, False),
        ({"error": RequestNotSent("down")}, False),
    ],
)
def test_etags_identify_inputs(answer: dict[str, Any], cached: bool) -> None:
    """With `probe_etags`, strong ETags of HEAD requests identify inputs.

    Args:
        answer: Answer to the HEAD request.
        cached: Whether the task is cached.
    """
    url = "https://files.example.org/reads.fq"
    h = harness(config={"probe_etags": True})
    h.http.add("HEAD", url, **answer)
    annotations = submit(h, make_task(input_url=url), "t1", alice())
    assert (annotations["request"]["cache"] == "miss") is cached


def test_etags_are_not_probed_by_default_or_for_http() -> None:
    """No HEAD requests without `probe_etags`, nor for non-https URLs."""
    h = harness()
    submit(h, make_task(input_url="https://files.example.org/x"), "t1", alice())
    assert h.http.calls == []
    h = harness(config={"probe_etags": True})
    submit(h, make_task(input_url="ftp://files.example.org/x"), "t1", alice())
    assert h.http.calls == []


def test_uncacheable_tasks_are_not_probed() -> None:
    """Tasks that can't be cached for other reasons cause no HEAD requests."""
    url = "https://files.example.org/reads.fq"
    h = harness(config={"probe_etags": True})
    h.http.add("HEAD", url, headers={"ETag": '"abc"'})
    for task in (
        {**make_task(input_url=url), "volumes": "/v"},
        {
            **make_task(input_url=url),
            "executors": [{"image": "tool:latest", "command": ["x"]}],
        },
        {
            **make_task(input_url=url),
            "inputs": [{"url": url, "path": "/in/a"}, {"path": "/in/b"}],
        },
    ):
        annotations = submit(h, task, "t1", alice())
        assert annotations["request"]["cache"] == "skipped"
    assert h.http.calls == []


def test_invalid_payload_is_skipped(plugin: Tasks) -> None:
    """Payloads that are no task are left alone.

    Args:
        plugin: Plugin.
    """
    ctx = make_context()
    plugin.on_request(make_inbound(["no", "task"]), ctx)
    assert ctx.annotations == {"cache": "skipped", "reason": "invalid_task"}


def test_lookup_needs_store_and_http(plugin: Tasks) -> None:
    """Without store or HTTP client, there is no lookup, and nothing stored.

    Args:
        plugin: Plugin.
    """
    ctx = make_context()
    plugin.on_request(make_inbound(make_task()), ctx)
    assert ctx.annotations == {"reason": "no_lookup", "cache": "miss"}
    plugin.on_response(make_response(client_payload={"id": "t1"}), ctx)
    assert ctx.annotations == {"reason": "no_lookup", "cache": "miss"}


def test_etag_needs_http(plugin: Tasks) -> None:
    """Without HTTP client, inputs are not probed.

    Args:
        plugin: Plugin.
    """
    plugin.setup(TasksConfig.model_validate({**CONFIG, "probe_etags": True}))
    ctx = make_context()
    plugin.on_request(make_inbound(make_task(input_url="https://x.example.org/a")), ctx)
    assert ctx.annotations["reason"] == "input_without_identity"


def test_store_errors_never_fail_requests(plugin: Tasks) -> None:
    """Failing stores give misses and records, never errors.

    Args:
        plugin: Plugin.
    """
    ctx = make_context(store=FailingStore(), http=FakeHttp())
    plugin.on_request(make_inbound(make_task(input_url="s3://bucket/x")), ctx)
    assert ctx.annotations["reason"] == "input_without_identity"
    ctx = make_context(store=FailingStore(), http=FakeHttp())
    plugin.on_request(make_inbound(make_task()), ctx)
    assert ctx.annotations == {"reason": "store_error", "cache": "miss"}
    plugin.on_response(make_response(client_payload={"id": "t1"}), ctx)
    assert ctx.annotations["store_error"] is True


def test_failed_invalidation_is_recorded(plugin: Tasks) -> None:
    """An entry that can't be deleted is recorded as a store error.

    Args:
        plugin: Plugin.
    """
    http = FakeHttp()
    http.add("GET", task_url("t1"), status=404, json={})
    ctx = make_context(store=FailingDeleteStore(), http=http)
    plugin.on_request(make_inbound(make_task()), ctx)
    assert ctx.annotations == {
        "reason": "invalidated",
        "store_error": True,
        "cache": "miss",
    }


def test_response_without_request_state(plugin: Tasks) -> None:
    """Responses of skipped requests, or without identifier, store nothing.

    Args:
        plugin: Plugin.
    """
    ctx = make_context(store=FailingStore())
    plugin.on_response(make_response(client_payload={"id": "t1"}), ctx)
    assert ctx.annotations == {}
    plugin.setup(TasksConfig.model_validate({**CONFIG, "lineage_locations": []}))
    ctx = make_context(
        store=FailingStore(),
        state={"owner": list(ALICE), "outputs": [], "key": "k"},
    )
    plugin.on_response(make_response(client_payload="no id"), ctx)
    assert ctx.annotations == {}


def test_hooks_refuse_other_params(plugin: Tasks) -> None:
    """Parameters of another model are a programming error.

    Args:
        plugin: Plugin.
    """
    with pytest.raises(TypeError, match="Unexpected parameters"):
        plugin.on_request(
            make_inbound(make_task()),
            make_context(params=TasksConfig.model_validate(CONFIG)),
        )


def test_pipeline_runs_plugin(host: PluginHost) -> None:
    """The engine loads the installed plugin and runs its request hook.

    Args:
        host: Plugin host.
    """
    run = host.start(make_inbound(make_task()), alice(), request_id="r1")
    assert run.request().payload == make_task()
    assert [(e.phase, e.outcome) for e in run.executions] == [("request", "ok")]


def defaults_harness() -> PluginHarness:
    """Build a harness with the default settings (no trust assumptions).

    Returns:
        Harness.
    """
    return PluginHarness(
        Tasks, config=MINIMAL, params={}, plugin_id=PLUGIN_ID, http=FakeHttp()
    )


def test_defaults_fail_closed() -> None:
    """By default, images need digests, and without lineage nothing hits."""
    h = defaults_harness()
    annotations = submit(h, make_task("run-1"), "t1", alice())
    assert annotations["request"] == {
        "cache": "skipped",
        "reason": "image_without_digest",
    }
    pinned = make_task("run-1")
    pinned["executors"][0]["image"] = f"quay.io/org/tool@{DIGEST}"
    h = defaults_harness()
    assert submit(h, pinned, "t1", alice())["response"] == {"cache_stored": True}
    h.http.add("GET", task_url("t1"), json=earlier())
    pinned["outputs"][0]["url"] = "s3://bucket/run-2/b"
    _, annotations = outcome(h, pinned, alice())
    assert annotations == {"reason": "unverifiable", "cache": "miss"}
    assert h.http.calls == []


@pytest.mark.parametrize(
    "image", [f"tool:latest@{DIGEST}x", "tool@sha256:abc", "@" + DIGEST, "tool@x"]
)
def test_malformed_digests_are_not_cached(image: str) -> None:
    """Images with a malformed digest are not cached, whatever the settings.

    Args:
        image: Image.
    """
    task = make_task()
    task["executors"][0]["image"] = image
    annotations = submit(harness(), task, "t1", alice())
    assert annotations["request"] == {
        "cache": "skipped",
        "reason": "invalid_image_digest",
    }


def test_changed_content_at_the_same_url_never_hits() -> None:
    """An input URL whose ETag changed gives another key: no hit."""
    url = "https://files.example.org/reads.fq"
    h = harness(config={"probe_etags": True})
    # the content behind the URL changes between the two tasks
    h.http.add("HEAD", url, headers={"ETag": '"v1"'})
    h.http.add("HEAD", url, headers={"ETag": '"v2"'})
    submit(h, make_task("run-1", input_url=url), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(inputs=[{"url": url}]))
    payload, annotations = outcome(h, make_task("run-2", input_url=url), alice())
    assert annotations == {"cache": "miss"}
    assert payload["executors"] == make_task()["executors"]
    assert [call.method for call in h.http.calls] == ["HEAD", "HEAD"]


def test_urls_without_identity_are_not_cached() -> None:
    """An input URL without verifiable identity: the task runs uncached."""
    url = "https://files.example.org/reads.fq"
    h = harness()
    for run in ("run-1", "run-2"):
        annotations = submit(h, make_task(run, input_url=url), "t1", alice())
        assert annotations["request"] == {
            "cache": "skipped",
            "reason": "input_without_identity",
        }


def test_etags_do_not_identify_directories() -> None:
    """The ETag of a directory URL says nothing about its files."""
    url = "https://files.example.org/data/"
    h = harness(config={"probe_etags": True})
    h.http.add("HEAD", url, headers={"ETag": '"abc"'})
    task = make_task()
    task["inputs"] = [{"url": url, "path": "/in/a", "type": "DIRECTORY"}]
    annotations = submit(h, task, "t1", alice())
    assert annotations["request"]["reason"] == "input_without_identity"
    assert h.http.calls == []


@pytest.mark.parametrize(
    "url",
    [
        "https://data.example.org/v1/../latest/reads.fq",
        "https://data.example.org/v1/./reads.fq",
        "https://data.example.org/v1/%2e%2e/latest/reads.fq",
        "https://data.example.org/v1/a%2Fb",
        "https://data.example.org/v1/a%5cb",
        "https://data.example.org/v1/a\\..\\b",
        "https://data.example.org/v1/reads.fq@x/../y",
    ],
)
def test_ambiguous_urls_never_match_immutable_urls(url: str) -> None:
    """URLs that may resolve elsewhere than they read get no URL identity.

    Args:
        url: Input URL that the pattern matches as a string.
    """
    h = harness()
    annotations = submit(h, make_task(input_url=url), "t1", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


@pytest.mark.parametrize(
    ("url", "ambiguous"),
    [
        ("https://h.example.org/a/b", False),
        ("https://h.example.org/a/b?x=..&y=a@b", False),
        ("https://h.example.org/a@b", False),
        ("https://h.example.org/a/b#..", False),
        ("a/b", False),
        ("a/../b", True),
        ("./b", True),
        ("https://u@h.example.org/a", True),
        ("https://h.example.org/a/..", True),
        ("https://h.example.org/a?x=%2f", True),
        ("https://h.example.org/a%252e%252e/b", True),
        ("https://h.example.org/a%2E", True),
        ("https://h.example.org/a/.\t./b", True),
        ("https://h.example.org/a b", True),
        ("https://h.example.org/a/..;x/b", True),
        ("https://h.example.org/a/b;x", False),
        ("https://h.example.org/a/..%3Bx/b", True),
        ("//u@h.example.org/a", True),
        ("//h.example.org/a", False),
        ("a//b@c", False),
        ("https:///h.example.org/a", True),
        ("https:/h.example.org/a", True),
        ("file:///a/b", False),
        ("https://u%40h.example.org/a", True),
        ("https://h.example.org/a%40b", False),
    ],
)
def test_ambiguous_urls(url: str, ambiguous: bool) -> None:
    """Which URLs may name another location than they read as.

    Args:
        url: URL.
        ambiguous: Whether it is ambiguous.
    """
    assert _ambiguous(url) is ambiguous


def test_user_information_never_matches_immutable_urls() -> None:
    """URLs with user information get no URL identity, whatever the pattern."""
    h = harness(config={"immutable_urls": ["https://.*"]})
    for url, reason in (
        ("https://user@data.example.org/v1/a", "input_without_identity"),
        ("https://data.example.org/v1/a", None),
    ):
        annotations = submit(h, make_task(input_url=url), "t1", alice())
        assert annotations["request"].get("reason") == reason


def test_dot_segments_in_queries_are_fine() -> None:
    """Dots after the path (query) and URLs without scheme are no paths."""
    h = harness(
        config={"immutable_urls": [r"https://data\.example\.org/v1/x\?a=\.\.", "x"]}
    )
    for url in ("https://data.example.org/v1/x?a=..", "x"):
        annotations = submit(h, make_task(input_url=url), "t1", alice())
        assert annotations["request"] == {"cache": "miss"}


def test_copies_need_the_inputs_they_copied_unchanged() -> None:
    """A copy whose source was rewritten since it was accepted isn't reused.

    The copy may have run after the rewrite, so its outputs are unknown.
    """
    h = harness()
    submit(h, make_task("run-1"), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    # another task of alice rewrites the source while the copy waits
    other = make_task("run-1")
    other["executors"][0]["command"] = ["other"]
    submit(h, other, "t3", alice())
    copy = earlier(
        "t2",
        inputs=[{"url": "s3://bucket/run-1/b", "path": "/out/b"}],
        outputs=make_task("run-2")["outputs"],
    )
    h.http.add("GET", task_url("t2"), json=copy)
    _, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}
    assert [item["id"] for item in entry(h, make_task())["tasks"]] == ["t1"]


@pytest.mark.parametrize("reads", [None, 0, -1, 1025, "1", [], 2])
def test_copies_without_known_reads_are_not_reused(reads: Any) -> None:
    """Copies whose copied outputs aren't known, or rewritten, are stale.

    Args:
        reads: `reads` of the copy's item (1 entry is stored).
    """
    h = harness()
    submit(h, make_task("run-1"), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    item: dict[str, Any] = {"id": "t2", "backend": "a", "source": "t1"}
    if reads is not None:
        item["reads"] = reads
    h.store.set(entry_key(h, make_task()), {"tasks": [item]})
    copy = earlier("t2", outputs=make_task("run-2")["outputs"])
    h.http.add("GET", task_url("t2"), json=copy)
    _, annotations = outcome(h, make_task("run-3"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


MID = "s3://bucket/w/mid"


def step(command: str = "tool") -> dict[str, Any]:
    """Build a first workflow step that writes `MID`.

    Args:
        command: Command, to make other keys.

    Returns:
        Task.
    """
    task = make_task(output=MID)
    task["executors"][0]["command"] = [command]
    return task


def reader(run: str) -> dict[str, Any]:
    """Build a second workflow step that reads `MID`.

    Args:
        run: Part of the output URL.

    Returns:
        Task.
    """
    return make_task(run, input_url=MID, output="s3://bucket/{run}/c")


def test_inputs_rewritten_while_waiting_are_not_reused() -> None:
    """A reader whose lineage input was rewritten since isn't reused.

    The rewrite may have come before the reader downloaded its input.
    """
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    submit(h, reader("run-a"), "r1", alice())
    # another step rewrites the input before r1 reads it
    submit(h, step("other"), "t3", alice())
    h.http.add("GET", task_url("t3"), json=earlier("t3"))
    # the original step runs again: the input has the first identity again
    submit(h, step(), "t4", alice())
    h.http.add("GET", task_url("t4"), json=earlier("t4", outputs=step()["outputs"]))
    done = earlier("r1", outputs=reader("run-a")["outputs"])
    h.http.add("GET", task_url("r1"), json=done)
    _, annotations = outcome(h, reader("run-b"), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_outputs_of_stale_copies_give_no_lineage() -> None:
    """Readers of a copy whose source was rewritten get no lineage identity."""
    h = harness()
    submit(h, make_task("run-1"), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier())
    submit(h, make_task("run-2"), "t2", alice())
    other = make_task("run-1")
    other["executors"][0]["command"] = ["other"]
    submit(h, other, "t3", alice())
    h.http.add("GET", task_url("t2"), json=earlier("t2"))
    task = make_task(input_url="s3://bucket/run-2/b", output="s3://bucket/{run}/c")
    annotations = submit(h, task, "r1", alice())
    assert annotations["request"] == {
        "cache": "skipped",
        "reason": "input_without_identity",
    }


def test_lineage_writers_need_their_entry() -> None:
    """Without the writer's item (e.g., expired), an input has no lineage."""
    h = harness()
    submit(h, step(), "t1", alice())
    h.store.delete(entry_key(h, step()))
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    annotations = submit(h, reader("run-a"), "r1", alice())
    assert annotations["request"]["reason"] == "input_without_identity"


def test_writes_without_lineage_revoke_earlier_lineage() -> None:
    """Writes while lineage is off revoke what was recorded before."""
    backend = MemoryStoreBackend()
    on = PluginHarness(
        Tasks,
        config=CONFIG,
        params={},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    off = PluginHarness(
        Tasks,
        config={**CONFIG, "lineage_locations": []},
        params={},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=backend,
    )
    fixed = "s3://bucket/fixed/b"
    submit(on, make_task(output=fixed), "t1", alice())
    other = make_task(output=fixed)
    other["executors"][0]["command"] = ["other"]
    annotations = submit(off, other, "t2", alice())
    assert annotations["request"] == {"reason": "unverifiable", "cache": "miss"}
    on.http.add("GET", task_url("t1"), json=earlier(outputs=other["outputs"]))
    _, annotations = outcome(on, make_task(output=fixed), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_failed_revocations_are_recorded(plugin: Tasks) -> None:
    """A store that can't revoke lineage while it is off is recorded.

    Args:
        plugin: Plugin.
    """
    plugin.setup(TasksConfig.model_validate({**CONFIG, "lineage_locations": []}))
    ctx = make_context(store=FailingStore(), original=make_task())
    plugin.on_forward(make_outbound(), ctx)
    assert ctx.annotations == {"store_error": True}


def test_writer_items_are_found_among_others() -> None:
    """The writer's item is found behind newer items of its entry."""
    h = harness()
    submit(h, step(), "t1", alice())
    key = entry_key(h, step())
    h.store.set(key, {"tasks": [{"id": "t5"}, *h.store.get(key)["tasks"]]})
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    annotations = submit(h, reader("run-a"), "r1", alice())
    assert annotations["request"] == {"cache": "miss"}


def test_route_without_store_pins_copies(plugin: Tasks) -> None:
    """Without store, an unavailable pin still gets no backend.

    Args:
        plugin: Plugin.
    """
    ctx = make_context(state={"pin": "b1", "owner": list(ALICE), "key": "k"})
    assert plugin.on_route([make_backend("b2")], ctx) == []
    assert ctx.annotations == {"reason": "backend_unavailable"}


def test_route_store_errors_are_recorded(plugin: Tasks) -> None:
    """A store that fails while flagging the entry is recorded.

    Args:
        plugin: Plugin.
    """
    ctx = make_context(
        store=FailingStore(),
        state={"pin": "b1", "owner": list(ALICE), "key": "k"},
    )
    assert plugin.on_route([make_backend("b2")], ctx) == []
    assert ctx.annotations == {"reason": "backend_unavailable", "store_error": True}


def test_writer_backend_is_the_writers_own() -> None:
    """Other tasks of the writer's entry don't lend it their backend."""
    h = harness()
    submit(h, step(), "t1", alice(), backend="b1")
    key = entry_key(h, step())
    h.store.set(
        key,
        {"tasks": [{"id": "t5", "backend": "b5"}, *h.store.get(key)["tasks"]]},
    )
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    assert submit(h, reader("run-a"), "r1", alice(), backend="b5")["response"] == {
        "backend_mismatch": True
    }
    annotations = submit(h, reader("run-a"), "r2", alice(), backend="b1")
    assert annotations["response"] == {"cache_stored": True}


def test_tags_of_the_plugin_cannot_be_forged() -> None:
    """Callers' tags under the prefix are removed, on misses, hits and skips."""
    h = harness()
    forged = {"cache.source_task": "x", "cache.avoided_core_seconds": "9", "a": "b"}
    payload, annotations = outcome(h, {**make_task(), "tags": forged}, alice())
    assert annotations["cache"] == "miss"
    assert payload["tags"] == {"a": "b"}
    submit(h, make_task(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier(logs=[]))
    payload, annotations = outcome(h, {**make_task("run-2"), "tags": forged}, alice())
    assert annotations["cache"] == "hit"
    assert payload["tags"] == {
        "a": "b",
        "cache.source_task": "t1",
        "cache.source_backend": "a",
    }
    payload, annotations = outcome(h, {"tags": forged}, alice())
    assert annotations["cache"] == "skipped"
    assert payload["tags"] == {"a": "b"}
    payload, _ = outcome(h, {"tags": None}, alice())
    assert payload["tags"] is None
    h = harness(config={"tag_prefix": ""})
    payload, _ = outcome(h, {**make_task(), "tags": forged}, alice())
    assert payload["tags"] == forged


def many_outputs(run: str, number: int) -> dict[str, Any]:
    """Build a task with several outputs at long URLs.

    Args:
        run: Part of the output URLs.
        number: Number of outputs.

    Returns:
        Task.
    """
    task = make_task()
    task["outputs"] = [
        {"url": f"s3://bucket/{run}/{'x' * 80}/{n}", "path": f"/out/{n}"}
        for n in range(number)
    ]
    return task


def test_entries_of_tasks_with_many_files_fit_the_store() -> None:
    """Tasks with the most inputs and outputs are stored, copied and reused."""
    h = harness()
    first = many_outputs("run-1", 64)
    submit(h, first, "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=first["outputs"]))
    # a gather step reads all outputs
    gather = make_task("a", output="s3://bucket/{run}/c")
    gather["inputs"] = [
        {"url": out["url"], "path": f"/in{out['path']}"} for out in first["outputs"]
    ]
    annotations = submit(h, gather, "g1", alice())
    assert annotations["request"] == {"cache": "miss"}
    assert annotations["response"] == {"cache_stored": True}
    h.http.add("GET", task_url("g1"), json=earlier("g1", outputs=gather["outputs"]))
    _, annotations = outcome(h, gather, alice())
    assert annotations["cache"] == "hit"
    # copies, and copies of copies
    for number in (2, 3, 4):
        again = many_outputs(f"run-{number}", 64)
        annotations = submit(h, again, f"t{number}", alice())
        assert annotations["request"]["cache"] == "hit"
        assert annotations["response"] == {"cache_stored": True}
        done = earlier(f"t{number}", outputs=again["outputs"])
        h.http.add("GET", task_url(f"t{number}"), json=done)


def test_entries_too_large_for_the_store_are_recorded() -> None:
    """A task whose entry the store refuses for its size is annotated."""
    h = harness()
    annotations = submit(h, make_task(), "t" * 5000, alice())
    assert annotations["response"] == {"store_error": True}


def test_urls_are_stored_by_hash_only() -> None:
    """No URL reaches the store in clear: they may hold credentials."""
    stored: list[str] = []

    class Spy(MemoryStoreBackend):
        """Store backend that notes what is written."""

        def set(self, *args: Any, **kwargs: Any) -> Any:
            """Note the arguments, and write.

            Args:
                args: Arguments.
                kwargs: Keyword arguments.

            Returns:
                Result of the backend.
            """
            stored.append(repr((args, kwargs)))
            return super().set(*args, **kwargs)

    h = PluginHarness(
        Tasks,
        config=CONFIG,
        params={},
        plugin_id=PLUGIN_ID,
        http=FakeHttp(),
        store_backend=Spy(),
    )
    signed = "https://s.example.org/PRIVATE/b?X-Amz-Signature=SECRET"
    submit(h, make_task(output=signed), "t0", alice())
    url = "https://store.example.org/out/PRIVATE/b"
    submit(h, make_task(output=url), "t1", alice())
    done = earlier("t1", outputs=make_task(output=url)["outputs"])
    h.http.add("GET", task_url("t1"), json=done)
    task = make_task(input_url=url, output="s3://bucket/{run}/c")
    assert submit(h, task, "r1", alice())["request"] == {"cache": "miss"}
    assert submit(h, make_task("x"), "t2", alice())["request"]["cache"] == "hit"
    assert stored
    assert not any("SECRET" in value or "PRIVATE" in value for value in stored)


def test_copies_onto_the_same_url_are_reused() -> None:
    """A copy that rewrites the output it copied, unchanged, is reused."""
    h = harness()
    submit(h, step(), "t1", alice())
    for number in range(1, 5):
        done = earlier(f"t{number}", outputs=step()["outputs"])
        h.http.add("GET", task_url(f"t{number}"), json=done)
        annotations = submit(h, step(), f"t{number + 1}", alice())
        assert annotations["request"]["cache"] == "hit"


def test_copies_onto_a_url_rewritten_since_are_not_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copy onto the same URL is stale if another task wrote it between.

    The other task wrote between the copy's lookup and its acceptance, so
    that the copy may have read what the other task wrote.

    Args:
        monkeypatch: Pytest fixture.
    """
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    h.http.add("GET", task_url("t2"), json=earlier("t2", outputs=step()["outputs"]))
    now = tasks_module._now

    def late() -> int:
        monkeypatch.setattr(tasks_module, "_now", now)
        submit(h, step("other"), "t2", alice())
        return now()

    monkeypatch.setattr(tasks_module, "_now", late)
    annotations = submit(h, step(), "t3", alice())
    assert annotations["request"]["cache"] == "hit"
    h.http.add("GET", task_url("t3"), json=earlier("t3", outputs=step()["outputs"]))
    _, annotations = outcome(h, step(), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}


def test_writers_are_checked_after_they_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An input rewritten until its reader completed is found.

    The rewrite comes while the gateway answers that the reader completed.

    Args:
        monkeypatch: Pytest fixture.
    """
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    submit(h, reader("run-a"), "r1", alice())
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    check = plugin._check

    def late(task_id: str, *args: Any) -> Any:
        if task_id == "r1":
            submit(h, step("other"), "t3", alice())
        return check(task_id, *args)

    monkeypatch.setattr(plugin, "_check", late)
    done = earlier("r1", outputs=reader("run-a")["outputs"])
    h.http.add("GET", task_url("r1"), json=done)
    last = make_task(input_url="s3://bucket/run-a/c", output="s3://bucket/{run}/d")
    _, annotations = outcome(h, last, alice())
    assert annotations == {"reason": "input_without_identity", "cache": "skipped"}


def test_outputs_rewritten_during_the_check_give_no_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A URL rewritten while the gateway answers for its writer is found.

    Args:
        monkeypatch: Pytest fixture.
    """
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    check = plugin._check

    def late(task_id: str, *args: Any) -> Any:
        monkeypatch.setattr(plugin, "_check", check)
        submit(h, step("other"), "t3", alice())
        return check(task_id, *args)

    monkeypatch.setattr(plugin, "_check", late)
    _, annotations = outcome(h, reader("run-a"), alice())
    assert annotations == {"reason": "input_without_identity", "cache": "skipped"}


def test_deep_urls_of_oversized_writers_are_cut() -> None:
    """The work for an oversized writer doesn't grow with the URL's depth."""
    deep = "s3://z" + "/a" * 100_000
    assert _parents([deep], 1) == ["s3://z" + "/a" * 31]
    assert _parents([deep, *(f"s3://h{n}/x" for n in range(64))], 64) is None


def test_writes_to_odd_paths_revoke_lineage() -> None:
    """An output path that isn't valid Unicode doesn't hide a write."""
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))
    other = step("other")
    other["outputs"][0]["path"] = "/x\ud800"
    annotations = submit(h, other, "t2", make_principal("bob", token=fake_token("b")))
    assert "store_error" not in annotations["response"]
    _, annotations = outcome(h, step(), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}
    odd = {**step("\ud800"), "inputs": [{"content": "\ud800", "path": "/in"}]}
    _, annotations = outcome(h, odd, alice())
    assert annotations == {"cache": "miss"}


def test_failed_recording_of_writes_revokes_all_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any error while writes are recorded starts a new generation.

    Args:
        monkeypatch: Pytest fixture.
    """
    h = harness()
    submit(h, step(), "t1", alice())
    h.http.add("GET", task_url("t1"), json=earlier("t1", outputs=step()["outputs"]))

    def fail(*args: Any) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(tasks_module, "_encode", fail)
        annotations = submit(h, make_task("x"), "t2", alice())
    assert annotations["response"]["lineage_reset"] is True
    _, annotations = outcome(h, step(), alice())
    assert annotations == {"reason": "stale_outputs", "cache": "miss"}
