"""Tests of the plugin `tes.cache.tasks`.

The pipeline hooks run through the real engine with FOCA's plugin test kit
(`foca.plugins.testing`); the hook of finished stages, a hook of proTES,
gets events of the same form as proTES' (`StageFinished`, a stand-in, as
the plugin doesn't depend on proTES).
"""

from collections.abc import Iterator, Mapping
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
import json
import time
from types import MappingProxyType
from typing import Any, cast

from foca.plugins import Context, Principal, StageInfo, Store, StoreError
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.errors import NoBackendAvailable
from foca.plugins.store import MemoryStoreBackend
from foca.plugins.testing import (
    PluginHarness,
    check_plugin_contract,
    make_backend,
    make_inbound,
    make_outbound,
    make_principal,
    make_response,
)
from pydantic import ValidationError
import pytest

import foca_plugins.tes.cache.tasks as tasks_module
from foca_plugins.tes.cache.tasks import (
    BUDGET_KEY,
    DONE_KEY,
    REPORT_KEY,
    STEP_KEY,
    Tasks,
    TasksConfig,
    TasksParams,
    _has_step,
    _plain,
    _tes_1_0,
    hashstep,
)
from foca_plugins.tes.cache.tasks.step import COMMAND, REQUEST_PATH

PLUGIN_ID = "tes.cache.tasks"
DIGEST = "sha256:" + "0" * 64
STEP_IMAGE = "docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep@" + DIGEST
MIRROR = "mirror.example.org/hashstep@sha256:" + "1" * 64
CONFIG: dict[str, Any] = {
    "step_image": STEP_IMAGE,
    "backends": {"a": {}, "b": {"image": MIRROR, "default_ram_gb": 2}},
}
HASH = "ab" * 32
OTHER = "cd" * 32


def alice(acting_for: str | None = None) -> Principal:
    """Get the caller alice.

    Args:
        acting_for: User that alice, a service client then, acts for.

    Returns:
        Principal.
    """
    return make_principal(
        subject="alice",
        subject_type="client" if acting_for else "user",
        issuer="https://login.example.org",
        acting_for=acting_for,
    )


def make_task(**changes: Any) -> dict[str, Any]:
    """Build a task that can be cached, new for each use.

    Args:
        changes: Fields to replace.

    Returns:
        Task.
    """
    task: dict[str, Any] = {
        "name": "align",
        "executors": [
            {"image": "quay.io/org/tool@" + DIGEST, "command": ["tool", "/in/a"]}
        ],
        "inputs": [{"url": "https://data.example.org/run-1/a", "path": "/in/a"}],
        "outputs": [{"url": "s3://bucket/run-1/b", "path": "/out/b"}],
        "resources": {"cpu_cores": 4, "ram_gb": 1},
        "tags": {"run": "1"},
    }
    task.update(changes)
    return task


class SharedStore(MemoryStoreBackend):
    """Store in memory that passes for the database that all processes share."""

    shared = True


def harness(**config: Any) -> PluginHarness:
    """Create a harness with the test settings and a shared store.

    Args:
        config: Settings that replace the test settings.

    Returns:
        Harness.
    """
    return PluginHarness(
        Tasks, config={**CONFIG, **config}, store_backend=SharedStore()
    )


@dataclass
class Sent:
    """A task as the plugin let the gateway send it.

    Attributes:
        payload: Outbound task.
        annotations: Annotations per phase.
        nonce: Nonce of the hash step, if any.
    """

    payload: Any
    annotations: dict[str, dict[str, Any]]
    nonce: str | None = None


def submit(
    h: PluginHarness,
    task: Any,
    task_id: str | None = "t1",
    principal: Principal | None = None,
    backend: str = "a",
    labels: Mapping[str, str] | None = None,
) -> Sent:
    """Run a task through the request, forward and response phases.

    Args:
        h: Harness.
        task: Task.
        task_id: Identifier that the gateway gives the task.
        principal: Caller.
        backend: Identifier of the backend that accepts the task.
        labels: Labels of the backend.

    Returns:
        What was sent.
    """
    run = h.start(make_inbound(task), principal or alice())
    run.task_id = task_id
    run.request()
    payload = None
    for attempt in run.attempts([make_backend(backend, labels=labels)]):
        payload = attempt.outbound.payload
        attempt.succeeded(
            make_response(client_payload={"id": task_id}), remote_id="remote-1"
        )
    annotations = {e.phase: e.annotations for e in h.executions}
    nonce = None
    if isinstance(payload, dict):
        for item in payload.get("inputs") or []:
            if item.get("path") == REQUEST_PATH:
                nonce = json.loads(item["content"])["nonce"]
    return Sent(payload, annotations, nonce)


@dataclass(frozen=True)
class StageFinished:
    """Stand-in of proTES' event of a finished stage.

    Attributes:
        task_id: Identifier of the task at the gateway.
        user_id: Owner.
        acting_for: User that a service client ran the task for.
        backend: URL of the backend.
        stage: Name of the stage.
        number: Number of the stage.
        task: The owner's task.
        remote: The finished remote task.
        full: Whether `remote` is in the view `FULL`.
        plugins: Plugins that ran for the task.
    """

    task_id: str
    backend: str
    task: Mapping[str, Any]
    remote: Mapping[str, Any]
    full: bool = True
    stage: str = "first"
    number: int = 0
    user_id: str | None = "alice"
    acting_for: str | None = None
    plugins: tuple[str, ...] = field(default=(PLUGIN_ID,))


def url(backend: str = "a") -> str:
    """Get the URL of a test backend.

    Args:
        backend: Identifier.

    Returns:
        URL.
    """
    return f"https://{backend}.example.org/ga4gh/tes/v1"


def finished(
    sent: Sent,
    *,
    task_id: str = "t1",
    state: str = "COMPLETE",
    line: str | None = None,
    user_logs: list[dict[str, Any]] | None = None,
    image: str = STEP_IMAGE,
    **fields: Any,
) -> StageFinished:
    """Build the event of a finished first stage of a sent task.

    Args:
        sent: The sent task.
        task_id: Identifier of the task at the gateway.
        state: State of the remote task.
        line: Output of the step; by default its line with `HASH`.
        user_logs: Executor logs of the user's executors.
        image: Image of the remote task's first executor.
        fields: Further fields of the event.

    Returns:
        Event.
    """
    if line is None:
        line = f"TESCACHE1 {sent.nonce} in={HASH} stop=0\n"
    if user_logs is None:
        user_logs = [
            {
                "exit_code": 0,
                "start_time": "2026-12-01T10:00:00Z",
                "end_time": "2026-12-01T10:10:00Z",
                "stdout": "user output",
            }
        ]
    task = make_task()
    remote = {
        "id": "remote-1",
        "state": state,
        "executors": [{"image": image, "command": list(COMMAND)}, *task["executors"]],
        "logs": [{"logs": [{"exit_code": 0, "stdout": line}, *user_logs]}],
    }
    task["tags"] = MappingProxyType(task["tags"])
    return StageFinished(
        task_id=task_id,
        backend=fields.pop("backend", url()),
        task=MappingProxyType(task),
        remote=remote,
        **fields,
    )


def report(h: PluginHarness, name: str) -> Any:
    """Get today's value of a counter.

    Args:
        h: Harness.
        name: Name of the counter.

    Returns:
        Its value, if any.
    """
    day = datetime.now(UTC).date().isoformat()
    return h.store.get(f"{REPORT_KEY}:{day}:{name}")


def instance(h: PluginHarness) -> Tasks:
    """Get the plugin of a harness.

    Args:
        h: Harness.

    Returns:
        The plugin.
    """
    plugin = h.plugin.instance
    assert isinstance(plugin, Tasks)
    return plugin


def stage(h: PluginHarness, event: StageFinished) -> Any:
    """Call the plugin's hook of finished stages, as proTES does.

    Args:
        h: Harness.
        event: Finished stage.

    Returns:
        The answer.
    """
    return instance(h).on_stage_finished(event, h.store)


class FailingStore:
    """Plugin store that fails.

    Attributes:
        fail_get: Whether reads fail.
        values: Values that reads return otherwise.
    """

    max_ttl = 86400.0
    mode = "shared"

    def __init__(self, *, fail_get: bool = True, values: Any = None) -> None:
        """Create the store.

        Args:
            fail_get: Whether reads fail.
            values: Values that reads return otherwise, by key part.
        """
        self.fail_get = fail_get
        self.values = values or {}

    def key_for(self, *parts: str) -> str:
        """Derive a key.

        Args:
            parts: Parts.

        Returns:
            Key: the first part.
        """
        return parts[0]

    def get(self, key: str, default: Any = None) -> Any:
        """Read a value, or fail.

        Args:
            key: Key.
            default: Default.

        Returns:
            The value of the key's first part.

        Raises:
            StoreError: If reads fail.
        """
        if self.fail_get:
            raise StoreError("down")
        return self.values.get(key, default)

    def set(self, *args: Any, **kwargs: Any) -> None:
        """Fail.

        Args:
            args: Arguments.
            kwargs: Keyword arguments.

        Raises:
            StoreError: Always.
        """
        raise StoreError("down")

    increment = set
    delete = set


def as_store(store: FailingStore) -> Store:
    """Pass a failing store where the plugin expects FOCA's.

    Args:
        store: Failing store.

    Returns:
        The same store, typed as FOCA's.
    """
    return cast(Store, store)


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
    assert Tasks.phases() == ("request", "forward", "response")
    assert Tasks.capabilities == frozenset({"task-result-caching"})
    title, description = Tasks.summary()
    assert title.startswith("Count the tasks of an owner that repeat")
    assert description.startswith("Counts the tasks")
    assert Tasks.data_transfers == ()


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(
        Tasks,
        config=CONFIG,
        plugin_id=PLUGIN_ID,
        inbound=make_inbound(make_task()),
        response=make_response(client_payload={"id": "t1"}),
    )


def test_loads_through_the_entry_point(host: PluginHost) -> None:
    """Gateways load the plugin by its ID and run it in their pipeline.

    Args:
        host: Plugin host with the installed plugin.
    """
    run = host.start(make_inbound(make_task()), alice())
    run.request()
    assert run.executions[0].annotations == {}


def test_settings() -> None:
    """Only the step's image is required; images need a digest."""
    defaults = TasksConfig.model_validate({"step_image": STEP_IMAGE})
    assert defaults.backends == {}
    assert defaults.step_memory_share == 0.5
    assert defaults.step_entry_bytes == 2048
    assert defaults.entry_tasks == 8
    assert defaults.owner_daily_tasks == 500
    for config in (
        {},
        {"step_image": "docker.io/elixircloud/hashstep:0.1.0"},
        {"step_image": "x@sha256:abc"},
        {"step_image": STEP_IMAGE, "backends": {"a": {"image": "mirror:1"}}},
        {"step_image": STEP_IMAGE, "backends": {"a": {"unknown": 1}}},
        {"step_image": STEP_IMAGE, "step_memory_share": 0},
        {"step_image": STEP_IMAGE, "owner_daily_tasks": 0},
        {"step_image": STEP_IMAGE, "lineage_locations": []},
    ):
        with pytest.raises(ValidationError):
            TasksConfig.model_validate(config)


def test_step_added() -> None:
    """A listed backend gets the task with the hash step first."""
    h = harness()
    task = make_task(
        inputs=[
            {"url": "https://data.example.org/run-1/a", "path": "/in/a"},
            {"content": "x", "path": "/in/c"},
            {"url": "https://data.example.org/d", "path": "/in/d", "type": "DIRECTORY"},
        ]
    )
    sent = submit(h, task)
    assert sent.annotations["response"] == {"cache": "hashed"}
    executors = sent.payload["executors"]
    assert executors[0] == {"image": STEP_IMAGE, "command": list(COMMAND)}
    assert executors[1:] == task["executors"]
    request = sent.payload["inputs"][-1]
    assert request["path"] == REQUEST_PATH
    parsed = hashstep.parse_request(json.loads(request["content"]))
    assert parsed.inputs == (
        ("/in/a", "FILE"),
        ("/in/c", "FILE"),
        ("/in/d", "DIRECTORY"),
    )
    assert parsed.max_bytes == 10 * 1024**3
    # 1 GB of the task, half for the step, 2 KiB per entry
    assert parsed.max_entries == (500_000_000 - 32 * 1024**2) // 2048
    assert sent.payload["inputs"][:-1] == task["inputs"]
    record = h.store.get(h.store.key_for(STEP_KEY, "t1"))
    assert record["nonce"] == parsed.nonce
    assert record["backend"] == url()
    assert record["image"] == STEP_IMAGE
    assert record["mode"] == "default"


def test_backend_image_and_default_ram() -> None:
    """A backend may have its own image, and memory for tasks without."""
    h = harness()
    sent = submit(h, make_task(resources={"cpu_cores": 1}), backend="b")
    assert sent.payload["executors"][0]["image"] == MIRROR
    parsed = hashstep.parse_request(json.loads(sent.payload["inputs"][-1]["content"]))
    assert parsed.max_entries == (1_000_000_000 - 32 * 1024**2) // 2048


@pytest.mark.parametrize(
    ("changes", "kwargs", "reason"),
    [
        ({}, {"backend": "c"}, "backend_not_listed"),
        ({}, {"labels": {"tes.version": "1.0.0"}}, "tes_1_0"),
        ({}, {"task_id": None}, "no_task_id"),
        ({"resources": {"cpu_cores": 1}}, {}, "no_ram"),
        ({"resources": {"ram_gb": True}}, {}, "no_ram"),
        ({"resources": None}, {}, "no_ram"),
        ({"resources": {"ram_gb": float("inf")}}, {}, "no_ram"),
        ({"resources": {"ram_gb": float("nan")}}, {}, "no_ram"),
        ({"resources": {"ram_gb": 10**400}}, {}, "no_ram"),
        ({"resources": {"ram_gb": 0.05}}, {}, "step_memory"),
        ({"description": "x" * 200_000}, {}, "task_too_large"),
    ],
)
def test_no_step_at_backend(
    changes: dict[str, Any], kwargs: dict[str, Any], reason: str
) -> None:
    """Backends that aren't listed, and tasks that don't fit, get no step."""
    h = harness()
    task = make_task(**changes)
    sent = submit(h, task, **kwargs)
    assert sent.annotations["response"] == {"cache": "skipped", "reason": reason}
    assert sent.payload == task
    assert h.store.get(h.store.key_for(STEP_KEY, "t1")) is None


def test_backend_settings_take_effect() -> None:
    """The step gets the backend's limits, not the defaults."""
    settings = {"max_bytes": 1234, "max_task_bytes": 2000}
    h = harness(backends={"a": settings}, step_memory_share=0.25, step_entry_bytes=4096)
    sent = submit(h, make_task())
    request = json.loads(sent.payload["inputs"][-1]["content"])
    assert request["max_bytes"] == 1234
    assert request["max_entries"] == (250_000_000 - 32 * 1024**2) // 4096
    large = submit(h, make_task(description="x" * 2000), task_id="t2")
    assert large.annotations["response"]["reason"] == "task_too_large"


@pytest.mark.parametrize(
    ("config", "image", "reason"),
    [
        ({"require_image_digest": False}, "tool:1", None),
        ({"require_image_digest": False}, "tool:latest", "mutable_image_tag"),
        (
            {"require_image_digest": False, "mutable_image_tags": ["edge"]},
            "tool:edge",
            "mutable_image_tag",
        ),
        (
            {"require_image_digest": False, "mutable_image_tags": ["edge"]},
            "tool:latest",
            None,
        ),
    ],
)
def test_image_settings_take_effect(
    config: dict[str, Any], image: str, reason: str | None
) -> None:
    """The settings for images without digest decide which can be cached."""
    task = make_task(executors=[{"image": image, "command": ["x"]}])
    sent = submit(harness(**config), task)
    assert sent.annotations["request"].get("reason") == reason
    assert (sent.nonce is None) is (reason is not None)


def test_retention(monkeypatch: pytest.MonkeyPatch) -> None:
    """What is stored per task and owner expires as documented.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    ttls: list[tuple[str, Any]] = []
    for name in ("set", "increment"):
        original = getattr(Store, name)

        def spy(
            self: Store, key: str, *args: Any, original: Any = original, **kwargs: Any
        ) -> Any:
            """Note the key and TTL, then call the store."""
            ttls.append((key, kwargs.get("ttl")))
            return original(self, key, *args, **kwargs)

        monkeypatch.setattr(Store, name, spy)
    h = harness(cache_ttl=1000)
    stage(h, finished(submit(h, make_task())))
    step = h.store.key_for(STEP_KEY, "t1")
    kept = dict(ttls)
    assert kept[step] == 1000
    assert kept[h.store.get(step)["entry"]] == 1000
    assert kept[h.store.key_for(DONE_KEY, "t1")] == 1000
    day = datetime.now(UTC).date().isoformat()
    owner = ["https://login.example.org", "user", "alice", ""]
    assert kept[h.store.key_for(BUDGET_KEY, *owner, day)] == tasks_module.BUDGET_TTL


def test_forward_skipped() -> None:
    """A task whose `forward` hook left no result is annotated as such."""
    plugin = Tasks(PLUGIN_ID, TasksConfig.model_validate(CONFIG))
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=alice(),
        params=TasksParams(),
        original=make_task(),
        deadline=time.monotonic() + 5,
        state={"mode": "default"},
        task_id="t1",
        store=as_store(FailingStore()),
    )
    plugin.on_response(make_response(), ctx)
    assert ctx.annotations == {"cache": "skipped", "reason": "not_forwarded"}


@pytest.mark.parametrize("enabled", [True, False])
def test_no_step_without_shared_store(enabled: bool) -> None:
    """Without a store for all processes, no task gets the step.

    The worker that finishes a task wouldn't find the step's record: the
    safety rule and the counts would fail in silence, and the owners' budgets
    would apply per process.

    Args:
        enabled: Whether the store is on (but without a database), or off.
    """
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: {"config": CONFIG, "store": {"enabled": enabled}}},
            "pipeline": [{"id": "cache", "plugin": PLUGIN_ID}],
        }
    )
    # a database is of no use if the operator turned the store off
    host = PluginHost(conf, api="tes", store_backend=None if enabled else SharedStore())
    try:
        assert host.store_settings(PLUGIN_ID).mode == ("local" if enabled else "off")
        task = make_task()
        run = host.start(make_inbound(task), alice())
        run.task_id = "t1"
        run.request()
        attempt = next(run.attempts([make_backend("a")]))
        assert attempt.outbound.payload["executors"] == task["executors"]
        attempt.succeeded(make_response(), remote_id="remote-1")
        assert run.executions[-1].annotations == {
            "cache": "skipped",
            "reason": "store_not_shared",
        }
        store = host.store(PLUGIN_ID)
        assert store.get(store.key_for(STEP_KEY, "t1")) is None
    finally:
        host.close()


def test_tes_version_labels() -> None:
    """Only labels that say TES 1.0 keep the step away."""
    assert _tes_1_0("1.0") and _tes_1_0("v1.0.1")
    assert not _tes_1_0("1.1.0") and not _tes_1_0(None) and not _tes_1_0("1")


def test_no_step_without_store_record() -> None:
    """A task whose step can't be noted, or no task, gets none."""
    plugin = Tasks(PLUGIN_ID, TasksConfig.model_validate(CONFIG))
    task = make_task()
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=alice(),
        params=TasksParams(),
        original=task,
        deadline=time.monotonic() + 5,
        state={"mode": "default"},
        task_id="t1",
        store=as_store(FailingStore()),
    )
    outbound = make_outbound(make_task())
    plugin.on_forward(outbound, ctx)
    assert outbound.payload == task
    assert ctx.state["step_reason"] == "store_error"
    # a payload that a plugin made no task of gets none either
    plugin.on_forward(make_outbound("x"), ctx)
    assert ctx.state["step_reason"] == "invalid_task"
    # what is sent counts, also if a later plugin changed it
    changed = make_task(volumes=["/usr/lib"])
    plugin.on_forward(outbound := make_outbound(changed), ctx)
    assert outbound.payload == changed
    assert ctx.state["step_reason"] == "reserved_path"


@pytest.mark.parametrize(
    ("task", "principal", "reason"),
    [
        (make_task(), make_principal(subject=None), "no_owner"),
        (make_task(), make_principal(subject_type="client"), "unattributed_client"),
        ("x", alice(), "invalid_task"),
        (make_task(tags={"cache.mode": "off"}), alice(), "mode_off"),
        (make_task(tags={"cache.mode": "maybe"}), alice(), "invalid_mode"),
        (make_task(tags={"cache.network": "true"}), alice(), "network"),
        (make_task(tags={"cache.network": "yes"}), alice(), "network"),
        (
            make_task(executors=[{"image": "tool:1", "command": ["x"]}]),
            alice(),
            "image_without_digest",
        ),
        (make_task(volumes=["/usr/local"]), alice(), "reserved_path"),
        (
            make_task(inputs=[{"url": "https://x.org/a", "path": "/etc/hosts"}]),
            alice(),
            "reserved_path",
        ),
        (
            make_task(inputs=[{"content": "x", "path": "/in/c"}]),
            alice(),
            "no_input_address",
        ),
        (make_task(outputs=[]), alice(), "no_outputs"),
    ],
)
def test_skipped(task: Any, principal: Principal, reason: str) -> None:
    """Tasks that can't be cached are sent as they are."""
    h = harness()
    sent = submit(h, task, principal=principal)
    assert sent.annotations["request"] == {"cache": "skipped", "reason": reason}
    assert "response" not in sent.annotations or sent.annotations["response"] == {}
    assert sent.nonce is None


def test_tags_read_and_removed() -> None:
    """The caller's tags under the prefix are read, then removed."""
    h = harness()
    task = make_task(
        tags={"run": "1", "cache.mode": "refresh", "cache.network": "False", "x": "y"}
    )
    sent = submit(h, task)
    assert sent.payload["tags"] == {"run": "1", "x": "y"}
    assert h.store.get(h.store.key_for(STEP_KEY, "t1"))["mode"] == "refresh"
    # values that aren't strings are removed without being read
    other = submit(h, make_task(tags={"cache.mode": 1}), task_id="t2")
    assert other.payload["tags"] == {}
    assert other.annotations["response"] == {"cache": "hashed"}
    # without prefix, nothing is read or removed
    plain = submit(harness(tag_prefix=""), make_task(tags={"cache.mode": "off"}))
    assert plain.payload["tags"] == {"cache.mode": "off"}
    assert plain.annotations["response"] == {"cache": "hashed"}


def test_owner_budget() -> None:
    """Each owner gets the step for at most `owner_daily_tasks` tasks a day."""
    h = harness(owner_daily_tasks=2)
    for task_id in ("t1", "t2"):
        sent = submit(h, make_task(), task_id=task_id)
        assert sent.annotations["response"] == {"cache": "hashed"}
    third = submit(h, make_task(), task_id="t3")
    assert third.annotations["response"] == {
        "cache": "skipped",
        "reason": "owner_budget",
    }
    assert third.payload == make_task()
    assert h.store.get(h.store.key_for(STEP_KEY, "t3")) is None
    # other owners, also users that a client acts for, have budgets of their own
    other = submit(h, make_task(), task_id="t4", principal=alice("bob"))
    assert other.annotations["response"] == {"cache": "hashed"}
    # the budget is per day
    day = datetime.now(UTC).date().isoformat()
    owner = ["https://login.example.org", "user", "alice", ""]
    assert h.store.get(h.store.key_for(BUDGET_KEY, *owner, day)) == 2


def test_owner_budget_once_per_task() -> None:
    """A task tried at several backends uses one unit of its owner's budget."""
    h = harness(owner_daily_tasks=1)
    run = h.start(make_inbound(make_task()), alice())
    run.task_id = "t1"
    run.request()
    payloads = []
    for attempt in run.attempts([make_backend("a"), make_backend("b")]):
        payloads.append(attempt.outbound.payload)
        if attempt.backend.id == "a":
            attempt.failed("http_503")
        else:
            attempt.succeeded(
                make_response(client_payload={"id": "t1"}), remote_id="remote-1"
            )
    assert [p["executors"][0]["image"] for p in payloads] == [STEP_IMAGE, MIRROR]


def test_owner_budget_given_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A task whose step can't be noted doesn't use its owner's budget.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    h = harness(owner_daily_tasks=1)
    skipped = {"cache": "skipped", "reason": "store_error"}

    def fail(*args: Any, **kwargs: Any) -> None:
        """Fail as a store that is down."""
        raise StoreError("down")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", fail)
        assert submit(h, make_task()).annotations["response"] == skipped
    sent = submit(h, make_task(), task_id="t2")
    assert sent.annotations["response"] == {"cache": "hashed"}
    # it stays used if giving it back fails too
    increment = Store.increment

    def only_up(self: Store, key: str, by: int = 1, **kwargs: Any) -> Any:
        """Fail to decrement."""
        return increment(self, key, by, **kwargs) if by > 0 else fail()

    h = harness(owner_daily_tasks=1)
    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", fail)
        patch.setattr(Store, "increment", only_up)
        assert submit(h, make_task()).annotations["response"] == skipped
    sent = submit(h, make_task(), task_id="t2")
    assert sent.annotations["response"]["reason"] == "owner_budget"


def test_owner_budget_per_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget starts anew each day (UTC).

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    h = harness(owner_daily_tasks=1)
    assert submit(h, make_task(), task_id="t1").annotations["response"] == {
        "cache": "hashed"
    }
    assert submit(h, make_task(), task_id="t2").annotations["response"] == {
        "cache": "skipped",
        "reason": "owner_budget",
    }

    class Tomorrow(datetime):
        """`datetime` a day later."""

        @classmethod
        def now(cls, tz: Any = None) -> "Tomorrow":
            """Get the time a day from now.

            Args:
                tz: Time zone.

            Returns:
                The time.
            """
            return cast(Tomorrow, datetime.now(tz) + timedelta(days=1))

    monkeypatch.setattr(tasks_module, "datetime", Tomorrow)
    assert submit(h, make_task(), task_id="t3").annotations["response"] == {
        "cache": "hashed"
    }


def test_pre_key_ignores_addresses() -> None:
    """Runs with new addresses share an entry; another backend doesn't."""
    h = harness()
    first = submit(h, make_task(), task_id="t1")
    other_run = make_task(
        inputs=[{"url": "https://data.example.org/run-2/a", "path": "/in/a"}],
        outputs=[{"url": "s3://bucket/run-2/b", "path": "/out/b"}],
        resources={"cpu_cores": 1, "ram_gb": 3},
    )
    second = submit(h, other_run, task_id="t2")
    elsewhere = submit(h, make_task(), task_id="t3", backend="b")
    entries = [
        h.store.get(h.store.key_for(STEP_KEY, task_id))["entry"]
        for task_id in ("t1", "t2", "t3")
    ]
    assert entries[0] == entries[1] != entries[2]
    assert len({first.nonce, second.nonce, elsewhere.nonce}) == 3
    # other owners, also users a client acts for, have entries of their own
    submit(h, make_task(), task_id="t4", principal=alice("bob"))
    assert h.store.get(h.store.key_for(STEP_KEY, "t4"))["entry"] != entries[0]


def test_repeat_counted() -> None:
    """The same inputs again: the task could have been copied."""
    h = harness()
    first = submit(h, make_task(), task_id="t1")
    answer = stage(h, finished(first, task_id="t1"))
    assert answer == {"keep_executor_logs": [[1]]}
    assert report(h, "hashed") == 1
    assert report(h, "repeats") is None
    second = submit(h, make_task(), task_id="t2")
    assert stage(h, finished(second, task_id="t2")) == {"keep_executor_logs": [[1]]}
    assert report(h, "hashed") == 2
    assert report(h, "repeats") == 1
    assert report(h, "saved_run_seconds") == 600
    assert report(h, "saved_core_seconds") == 2400
    # the task's mark: an atomic counter that can't pass 1
    assert h.store.get(h.store.key_for(DONE_KEY, "t2")) == 1
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t2"))["entry"])
    assert [item["t"] for item in entry] == ["t2"]
    assert entry[0]["h"] == HASH
    assert "b" not in entry[0]  # the backend is part of the pre-key
    assert entry[0]["s"] == 600.0


def test_counted_once() -> None:
    """A stage seen again isn't counted again (the hook may run twice)."""
    h = harness()
    sent = submit(h, make_task())
    event = finished(sent)
    stage(h, event)
    stage(h, event)
    assert report(h, "hashed") == 1
    # nor is a task its own repeat
    assert report(h, "repeats") is None
    # nor does its entry become the newest again
    second = submit(h, make_task(), task_id="t2")
    line = f"TESCACHE1 {second.nonce} in={OTHER} stop=0"
    stage(h, finished(second, task_id="t2", line=line))
    stage(h, event)
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t1"))["entry"])
    assert [item["t"] for item in entry] == ["t2", "t1"]


def test_other_inputs_not_a_repeat() -> None:
    """Other input bytes: no repeat; both entries are kept, newest first."""
    h = harness(entry_tasks=2)
    stage(h, finished(submit(h, make_task(), task_id="t1"), task_id="t1"))
    second = submit(h, make_task(), task_id="t2")
    line = f"TESCACHE1 {second.nonce} in={OTHER} stop=0"
    stage(h, finished(second, task_id="t2", line=line))
    third = submit(h, make_task(), task_id="t3")
    line = f"TESCACHE1 {third.nonce} in={'ef' * 32} stop=0"
    stage(h, finished(third, task_id="t3", line=line))
    assert report(h, "repeats") is None
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t3"))["entry"])
    assert [item["t"] for item in entry] == ["t3", "t2"]


def test_refresh_not_counted() -> None:
    """`cache.mode=refresh` runs the task and replaces the entry."""
    h = harness()
    stage(h, finished(submit(h, make_task(), task_id="t1"), task_id="t1"))
    task = make_task(tags={"cache.mode": "refresh"})
    stage(h, finished(submit(h, task, task_id="t2"), task_id="t2"))
    assert report(h, "repeats") is None
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t2"))["entry"])
    assert [item["t"] for item in entry] == ["t2"]


def test_failed_after_start_counted_not_stored() -> None:
    """A task that failed in the user's command counts, but isn't an entry."""
    h = harness()
    stage(h, finished(submit(h, make_task(), task_id="t1"), task_id="t1"))
    second = submit(h, make_task(), task_id="t2")
    event = finished(
        second, task_id="t2", state="EXECUTOR_ERROR", user_logs=[{"exit_code": 1}]
    )
    assert stage(h, event) == {"keep_executor_logs": [[1]]}
    assert report(h, "repeats") == 1
    # without times, nothing to save is known
    assert report(h, "saved_run_seconds") is None
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t2"))["entry"])
    assert [item["t"] for item in entry] == ["t1"]


@pytest.mark.parametrize(
    "resources",
    [
        {"ram_gb": 1},
        {"cpu_cores": float("inf")},
        {"cpu_cores": 1e308},
        {"cpu_cores": 10**14},
        {"cpu_cores": 10_001},
    ],
)
def test_repeat_without_cores(resources: dict[str, Any]) -> None:
    """Without a plausible number of cores, only the run time is counted."""
    h = harness()
    stage(h, finished(submit(h, make_task(), task_id="t1"), task_id="t1"))
    second = submit(h, make_task(), task_id="t2")
    event = finished(second, task_id="t2")
    task = dict(event.task)
    task["resources"] = resources
    stage(h, StageFinished(**{**event.__dict__, "task": task}))
    assert report(h, "saved_run_seconds") == 600
    assert report(h, "saved_core_seconds") is None
    entry = h.store.get(h.store.get(h.store.key_for(STEP_KEY, "t2"))["entry"])
    assert [(item["t"], item["c"]) for item in entry] == [("t2", None)]


def test_safety_rule() -> None:
    """A failed task whose command may not have started runs again, plain."""
    h = harness()
    sent = submit(h, make_task())
    event = finished(sent, state="SYSTEM_ERROR", line="", user_logs=[])
    answer = stage(h, event)
    assert answer == {"next_stage": {"name": "normal", "task": make_task()}}
    assert isinstance(answer["next_stage"]["task"]["tags"], dict)
    assert report(h, "reruns") == 1
    stage(h, event)
    assert report(h, "reruns") == 1
    # also if the store fails meanwhile
    store = FailingStore(
        fail_get=False,
        values={STEP_KEY: h.store.get(h.store.key_for(STEP_KEY, "t1"))},
    )
    assert instance(h).on_stage_finished(event, as_store(store)) == answer


def test_no_rerun_after_start_or_cancel() -> None:
    """Tasks whose command started, or that were canceled, aren't run again."""
    h = harness()
    sent = submit(h, make_task())
    for state, user_logs in [
        ("EXECUTOR_ERROR", [{"exit_code": 1}]),
        ("CANCELED", []),
        ("PREEMPTED", []),
    ]:
        event = finished(sent, state=state, user_logs=user_logs)
        assert "keep_executor_logs" in stage(h, event)


def test_no_line() -> None:
    """Without the step's line, the step is hidden, the task not counted."""
    h = harness()
    sent = submit(h, make_task())
    assert stage(h, finished(sent, line="garbage")) == {"keep_executor_logs": [[1]]}
    assert report(h, "no_line") == 1
    assert report(h, "hashed") is None
    # a forged line with another nonce doesn't count either
    second = submit(h, make_task(), task_id="t2")
    stage(h, finished(second, task_id="t2", line=f"TESCACHE1 x in={HASH} stop=0"))
    assert report(h, "no_line") == 2


def test_skip_line() -> None:
    """A step that skipped the inputs is counted as such."""
    h = harness()
    sent = submit(h, make_task())
    stage(h, finished(sent, line=f"TESCACHE1 {sent.nonce} skip=size"))
    assert report(h, "skipped") == 1
    assert report(h, "hashed") is None


def test_not_full() -> None:
    """Without the view `FULL`, the step is hidden, nothing counted."""
    h = harness()
    sent = submit(h, make_task())
    assert stage(h, finished(sent, full=False)) == {"keep_executor_logs": [[1]]}
    assert report(h, "no_line") is None


def plain(event: StageFinished, **changes: Any) -> StageFinished:
    """Get the event of a task that was sent without the step.

    Args:
        event: Event of a task with the step.
        changes: Fields to replace.

    Returns:
        Event, whose remote task has the user's executors and logs only.
    """
    remote = {
        **event.remote,
        "executors": event.remote["executors"][1:],
        "logs": [{"logs": log["logs"][1:]} for log in event.remote["logs"]],
    }
    return StageFinished(**{**event.__dict__, "remote": remote, **changes})


@pytest.mark.parametrize(
    "changes", [{"number": 1, "stage": "normal"}, {"task_id": "unknown"}]
)
def test_stages_without_step(changes: dict[str, Any]) -> None:
    """Later stages, and tasks without the step, keep all their logs.

    Without the view `FULL`, proTES hides the executor logs of a task that no
    plugin names, so the plugin names them all.

    Args:
        changes: Fields of the event.
    """
    h = harness()
    event = plain(finished(submit(h, make_task())), **changes)
    assert stage(h, event) is None
    basic = StageFinished(**{**event.__dict__, "full": False})
    assert stage(h, basic) == {"keep_executor_logs": [[0]]}


@pytest.mark.parametrize("executors", [None, [], "x"])
@pytest.mark.parametrize("state", ["COMPLETE", "SYSTEM_ERROR"])
@pytest.mark.parametrize("record", [True, False])
def test_no_executors_listed(executors: Any, state: str, record: bool) -> None:
    """Without the remote task's executors, only the step's line proves the step.

    A record alone may be left of an attempt that was refused, whose task was
    then sent without the step: no second run of the owner's command, and all
    logs are shown.

    Args:
        executors: What the remote task lists as executors.
        state: Final state of the remote task.
        record: Whether the task has a record of the step.
    """
    h = harness()
    sent = submit(h, make_task())
    event = finished(sent, state=state, user_logs=[], line="")
    remote = {**event.remote, "executors": executors}
    task_id = "t1" if record else "unknown"
    plain_task = StageFinished(
        **{**event.__dict__, "remote": remote, "task_id": task_id}
    )
    assert stage(h, plain_task) is None
    basic = StageFinished(**{**plain_task.__dict__, "full": False})
    assert stage(h, basic) == {"keep_executor_logs": [[0]]}
    assert report(h, "reruns") is None


def test_owner_uses_the_step_image() -> None:
    """The owner's executor in the step's image isn't taken for the step.

    With a record left of a refused attempt, its command would run twice.
    """
    h = harness()
    event = plain(finished(submit(h, make_task()), state="EXECUTOR_ERROR"))
    own = {"image": STEP_IMAGE, "command": ["mine"]}
    remote = {**event.remote, "executors": [own]}
    event = StageFinished(**{**event.__dict__, "remote": remote})
    assert stage(h, event) is None
    assert report(h, "reruns") is None


def test_no_executors_listed_with_line() -> None:
    """The step's line proves the step: it is hidden, and the task counted."""
    h = harness()
    event = finished(submit(h, make_task()))
    remote = {**event.remote, "executors": None}
    event = StageFinished(**{**event.__dict__, "remote": remote})
    assert stage(h, event) == {"keep_executor_logs": [[1]]}
    assert report(h, "hashed") == 1


@pytest.mark.parametrize(
    "changes", [{"task_id": "lost"}, {"backend": url("b")}, {"image": MIRROR}]
)
@pytest.mark.parametrize("full", [True, False])
def test_step_without_record(changes: dict[str, Any], full: bool) -> None:
    """A step whose record is lost stays hidden; no rerun, nothing counted.

    Args:
        changes: Fields of the event that no record fits.
        full: Whether the event has the view `FULL`.
    """
    h = harness()
    sent = submit(h, make_task())
    event = finished(sent, state="SYSTEM_ERROR", user_logs=[], full=full, **changes)
    assert stage(h, event) == {"keep_executor_logs": [[]]}
    assert report(h, "reruns") is None
    event = finished(sent, full=full, **changes)
    assert stage(h, event) == {"keep_executor_logs": [[1]]}
    assert report(h, "hashed") is None


def test_invalid_step_record() -> None:
    """A stored step of another form, or one that can't be read, is ignored."""
    h = harness()
    sent = submit(h, make_task())
    key = h.store.key_for(STEP_KEY, "t1")
    record = h.store.get(key)
    kept = {"keep_executor_logs": [[1]]}
    for value in ({**record, "nonce": 1}, "x"):
        h.store.set(key, value)
        assert stage(h, finished(sent)) == kept
    store = as_store(FailingStore())
    assert instance(h).on_stage_finished(finished(sent), store) == kept
    assert report(h, "hashed") is None


def attempts(
    h: PluginHarness, *outcomes: str | None, backends: str = "a", task_id: str = "t1"
) -> tuple[list[Any], dict[str, Any]]:
    """Forward a task to backends that refuse or accept it.

    Args:
        h: Harness.
        outcomes: Reason of the refusal of each attempt; `None`: accepted.
        backends: Identifiers of the candidates, one character each.
        task_id: Identifier that the gateway gives the task.

    Returns:
        Per attempt, the backend and the first executor's image; and the
        annotations of the last execution.
    """
    run = h.start(make_inbound(make_task()), alice())
    run.task_id = task_id
    run.request()
    seen = []
    expected = iter(outcomes)
    with contextlib.suppress(NoBackendAvailable):
        for attempt in run.attempts([make_backend(name) for name in backends]):
            seen.append(
                (attempt.backend.id, attempt.outbound.payload["executors"][0]["image"])
            )
            reason = next(expected)
            if reason is None:
                attempt.succeeded(
                    make_response(client_payload={"id": task_id}), remote_id="remote-1"
                )
            else:
                attempt.failed(reason)
    assert next(expected, "none left") == "none left"
    return seen, dict(h.executions[-1].annotations)


TOOL = make_task()["executors"][0]["image"]


@pytest.mark.parametrize("reason", ["http_400", "http_413", "http_422"])
def test_refused_with_step_sent_without(reason: str) -> None:
    """A task refused with the step goes to the same backend without it.

    Args:
        reason: Reason of the refusal.
    """
    h = harness()
    seen, annotations = attempts(h, reason, None, backends="ab")
    assert seen == [("a", STEP_IMAGE), ("a", TOOL)]
    assert annotations == {"cache": "skipped", "reason": "refused"}
    # nothing is left that would take the task for one with the step
    assert h.store.get(h.store.key_for(STEP_KEY, "t1")) is None


def test_other_refusals_not_sent_again() -> None:
    """Only refusals of the content of tasks with the step are tried again."""
    h = harness()
    seen, _ = attempts(h, "http_503", None, backends="ab")
    assert seen == [("a", STEP_IMAGE), ("b", MIRROR)]
    seen, _ = attempts(h, "http_400", None, backends="ca", task_id="t2")
    assert seen == [("c", TOOL), ("a", STEP_IMAGE)]


def test_refused_everywhere() -> None:
    """Each backend gets the task with and without the step; one budget unit."""
    h = harness(owner_daily_tasks=1)
    seen, _ = attempts(h, "http_413", "http_413", "http_413", None, backends="ab")
    assert seen == [("a", STEP_IMAGE), ("a", TOOL), ("b", MIRROR), ("b", TOOL)]


def test_retry_if_store_fails() -> None:
    """The retry has no step, also if the step's record can't be removed.

    Nor if there is none, as another plugin asked for the retry.
    """
    plugin = Tasks(PLUGIN_ID, TasksConfig.model_validate(CONFIG))
    for store in (
        FailingStore(),
        FailingStore(fail_get=False),
        FailingStore(fail_get=False, values={STEP_KEY: {}}),
    ):
        ctx = Context(
            api="tes",
            plugin_id=PLUGIN_ID,
            principal=alice(),
            params=TasksParams(),
            original=make_task(),
            deadline=time.monotonic() + 5,
            state={"mode": "default"},
            task_id="t1",
            store=as_store(store),
            phase="forward",
            refusal_retry=True,
        )
        plugin.on_forward(outbound := make_outbound(make_task()), ctx)
        assert outbound.payload == make_task()
        assert ctx.state["step_reason"] == "refused"


def test_later_stage_gets_no_step() -> None:
    """The rerun without the step runs the `forward` phase, but gets no step."""
    h = harness()
    run = h.start(make_inbound(make_task()), alice())
    run.task_id = "t1"
    run.request()
    for attempt in run.attempts([make_backend("a")]):
        attempt.succeeded(make_response(), remote_id="remote-1")
    key = h.store.key_for(STEP_KEY, "t1")
    record = h.store.get(key)
    outbound = h.host.forward_stage(
        run.forward_snapshot(),
        make_backend("a"),
        make_task(),
        StageInfo(name="normal", number=1),
    )
    assert outbound.payload == make_task()
    assert h.store.get(key) == record


def test_state_without_task_data() -> None:
    """The state holds nothing of the task.

    proTES stores the state for later stages, and gives none to tasks whose
    state holds signed URLs or is large; the safety rule needs them.
    """
    h = harness()
    executor = make_task()["executors"][0]
    executor["command"] = ["curl", "https://x.org/a?X-Amz-Signature=secret"]
    executor["env"] = {"LARGE": "x" * 70_000}
    run = h.start(make_inbound(make_task(executors=[executor])), alice())
    run.task_id = "t1"
    run.request()
    for attempt in run.attempts([make_backend("a")]):
        assert attempt.outbound.payload["executors"][0]["image"] == STEP_IMAGE
        attempt.succeeded(make_response(), remote_id="remote-1")
    (state,) = run.forward_snapshot().states.values()
    assert state == {"mode": "default", "stepped": True, "budgeted": True}


def test_has_step() -> None:
    """The remote task must begin with the step's image."""
    record = {"image": STEP_IMAGE, "nonce": "n1"}
    assert not _has_step({}, record)
    assert not _has_step({"executors": ["x"]}, record)
    assert not _has_step({"executors": [{"image": MIRROR}]}, record)
    assert _has_step({"executors": [{"image": STEP_IMAGE}]}, record)
    assert not _has_step({"executors": [{"image": STEP_IMAGE, "command": 1}]}, record)


def test_store_fails_while_counting(caplog: pytest.LogCaptureFixture) -> None:
    """A store that fails keeps the step hidden, without counting.

    Args:
        caplog: Captured logs.
    """
    h = harness()
    sent = submit(h, make_task())
    record = h.store.get(h.store.key_for(STEP_KEY, "t1"))
    store = FailingStore(fail_get=False, values={STEP_KEY: record})
    answer = instance(h).on_stage_finished(finished(sent), as_store(store))
    assert answer == {"keep_executor_logs": [[1]]}
    assert "not counted: StoreError" in caplog.text
    assert "t1" in caplog.text
    # no file names or hashes in logs
    assert HASH not in caplog.text


def test_invalid_entry_items() -> None:
    """Items of an entry of another form are dropped."""
    h = harness()
    sent = submit(h, make_task())
    entry = h.store.get(h.store.key_for(STEP_KEY, "t1"))["entry"]
    h.store.set(entry, ["x", {"h": HASH, "t": "t0"}])
    stage(h, finished(sent))
    assert report(h, "repeats") == 1
    assert [item["t"] for item in h.store.get(entry)] == ["t1"]
    h.store.set(entry, "x")
    second = submit(h, make_task(), task_id="t2")
    stage(h, finished(second, task_id="t2"))
    assert report(h, "repeats") == 1


def test_plain() -> None:
    """Read-only data becomes plain JSON data."""
    frozen = MappingProxyType({"a": (1, MappingProxyType({"b": "c"})), 1: b"x"})
    assert _plain(frozen) == {"a": [1, {"b": "c"}], "1": b"x"}
