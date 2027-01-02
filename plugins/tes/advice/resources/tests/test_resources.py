"""Tests of the plugin `tes.advice.resources`.

The tools, samples and rules are tested in modules of their own; these tests
cover the plugin class, through FOCA's engine with a store that passes for
the shared one of a gateway: tasks are created, finish, and the next one of
the same user gets the advice. All users are made up.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
import json
import threading
import time
from typing import Any

from foca.plugins import Context, Principal, StoreError
from foca.plugins.base import check_plugin_class
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.errors import PipelineFailed
from foca.plugins.store import MemoryStoreBackend, StoreEntry
from foca.plugins.testing import (
    PluginHarness,
    check_plugin_contract,
    make_backend,
    make_inbound,
    make_principal,
    make_response,
)
from pydantic import ValidationError
import pytest

from foca_plugins.tes.advice.resources import (
    Resources,
    ResourcesConfig,
    ResourcesParams,
)

PLUGIN_ID = "tes.advice.resources"
ISSUER = "https://login.example.org/"
ALICE = make_principal("alice", issuer=ISSUER)
BOB = make_principal("bob", issuer=ISSUER)
SERVICE = {"issuer": ISSUER, "client_id": "service"}


def make_client(acting_for: str | None = None, issuer: str = ISSUER) -> Principal:
    """Build a service client as caller.

    Args:
        acting_for: User that it names.
        issuer: Issuer of its token.

    Returns:
        Principal.
    """
    return Principal(
        subject="service", subject_type="client", issuer=issuer, acting_for=acting_for
    )


def make_task(*command: str, **resources: Any) -> dict[str, Any]:
    """Build a task that requests 8 cores and 16 GB.

    Args:
        command: Command; `samtools` by default.
        resources: Requests that differ.

    Returns:
        Task.
    """
    return {
        "executors": [
            {"image": "samtools:1", "command": list(command or ("samtools", "sort"))}
        ],
        "resources": {"cpu_cores": 8, "ram_gb": 16} | resources,
    }


@dataclass(frozen=True)
class Event:
    """The event of a proTES version without measured usage.

    Attributes:
        task_id: Identifier of the task.
        user_id: Owner.
        state: Final state.
        end_time: End.
        run_seconds: Run time.
        resources: Requested resources.
    """

    task_id: Any
    user_id: str | None
    state: str
    end_time: datetime
    run_seconds: float
    resources: Mapping[str, Any]


@dataclass(frozen=True)
class MeasuredEvent(Event):
    """The event of a proTES version with measured usage.

    Attributes:
        measured: Measured usage.
    """

    measured: Mapping[str, Any] | None


class SharedBackend(MemoryStoreBackend):
    """Store in memory that passes for the database of all processes.

    Attributes:
        broken: Names of the methods that fail.
        stalled: Methods that hang, each until its event is set.
    """

    shared = True

    def __init__(self) -> None:
        """Create an empty store that works."""
        super().__init__()
        self.broken: set[str] = set()
        self.stalled: dict[str, threading.Event] = {}

    def _check(self, method: str) -> None:
        """Hang if the method is stalled, and fail if it is broken.

        Args:
            method: Name of the method.

        Raises:
            StoreError: It is.
        """
        if method in self.stalled:
            self.stalled[method].wait(30)
        if method in self.broken:
            raise StoreError("database down")

    def get(self, *args: Any, **kwargs: Any) -> StoreEntry | None:
        """Get an entry (cf. `MemoryStoreBackend`).

        Args:
            args: Arguments.
            kwargs: Keyword arguments.

        Returns:
            Entry.
        """
        self._check("get")
        return super().get(*args, **kwargs)

    def set(self, *args: Any, **kwargs: Any) -> None:
        """Set a value (cf. `MemoryStoreBackend`).

        Args:
            args: Arguments.
            kwargs: Keyword arguments.
        """
        self._check("set")
        super().set(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> bool:
        """Delete an entry (cf. `MemoryStoreBackend`).

        Args:
            args: Arguments.
            kwargs: Keyword arguments.

        Returns:
            Whether there was one.
        """
        self._check("delete")
        return super().delete(*args, **kwargs)

    def dump(self) -> str:
        """Get all that is stored.

        Returns:
            Keys and entries, as text.
        """
        return repr(self._entries)


class Gateway:
    """A gateway with the plugin, as far as the plugin sees it.

    Attributes:
        backend: Its database.
        host: Its plugin host.
        store: The plugin's store, as its worker passes it.
        plugin: The plugin.
        annotations: Annotations of the last task, by phase.
    """

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        store: Mapping[str, Any] | None = None,
        backend: MemoryStoreBackend | None = None,
        step: Mapping[str, Any] | None = None,
    ) -> None:
        """Start the gateway, with the plugin from its entry point.

        Args:
            config: Admin settings of the plugin.
            store: Settings of the store (default: with a key secret).
            backend: Database.
            step: Settings of the pipeline step that differ.
        """
        secret = {"key_secret": "made up"}
        self.backend = backend or SharedBackend()
        self.host = PluginHost(
            PluginsConfig.model_validate(
                {
                    "available": {PLUGIN_ID: {"config": dict(config or {})}},
                    "pipeline": [
                        {"id": "advice", "plugin": PLUGIN_ID} | dict(step or {})
                    ],
                    "defaults": {"store": secret if store is None else dict(store)},
                }
            ),
            api="tes",
            store_backend=self.backend,
        )
        self.store = self.host.store(PLUGIN_ID)
        plugin = self.host.plugins[PLUGIN_ID].instance
        assert isinstance(plugin, Resources)
        self.plugin = plugin
        self.annotations: dict[str, dict[str, Any]] = {}
        self._count = 0

    def create(
        self,
        principal: Principal = ALICE,
        task: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> str:
        """Create a task, which a backend accepts.

        Args:
            principal: Caller.
            task: Task.
            task_id: Identifier that the gateway gives the task.

        Returns:
            Identifier of the task; its annotations are in `annotations`.
        """
        self._count += 1
        task_id = task_id or f"task-{self._count}"
        payload = task or make_task()
        run = self.host.start(make_inbound(payload), principal, request_id="r")
        assert run.request().payload == payload
        run.task_id = task_id
        for attempt in run.attempts([make_backend("a")]):
            assert attempt.outbound.payload == payload
            attempt.succeeded(make_response(), remote_id="remote")
        assert {execution.outcome for execution in run.executions} == {"ok"}
        self.annotations = {e.phase: dict(e.annotations) for e in run.executions}
        return task_id

    def finish(self, task_id: Any, **fields: Any) -> None:
        """Let a task finish that used 1 core and 2 GB, and pass the event.

        Args:
            task_id: Identifier of the task.
            fields: Fields of the event that differ; `measured=None` gives
                the event of a version without the field.
        """
        values: dict[str, Any] = {
            "user_id": "alice",
            "state": "COMPLETE",
            "end_time": datetime.now(UTC),
            "run_seconds": 100.0,
            "resources": {"cpu_cores": 8, "ram_gb": 16.0},
            "measured": {
                "source": "task",
                "complete": True,
                "executors": [
                    {
                        "executor": 1,
                        "checked": True,
                        "wall_seconds": 100.0,
                        "cpu_seconds": 100.0,
                        "memory_peak_bytes": 2_000_000_000,
                        "oom_kills": 0,
                    }
                ],
            },
        } | fields
        measured = values.pop("measured")
        event = (
            Event(task_id, **values)
            if measured is None
            else MeasuredEvent(task_id, **values, measured=measured)
        )
        self.plugin.on_task_finished(event, self.store)

    def run(
        self, principal: Principal = ALICE, count: int = 5, **fields: Any
    ) -> dict[str, Any]:
        """Create tasks that finish, then one more.

        Args:
            principal: Caller.
            count: Number of tasks that finish.
            fields: Fields of their events that differ.

        Returns:
            Advice for the last task.
        """
        for _ in range(count):
            self.finish(self.create(principal), **fields)
        self.create(principal)
        return self.annotations["request"]


ADVICE = {
    "cpu_cores": 2,
    "cpu_basis": "usage",
    "ram_gb": 2.5,
    "ram_basis": "usage",
    "advice": "given",
}
"""Advice after five tasks that used 1 core and 2 GB."""


def none(reason: str) -> dict[str, str]:
    """Get the annotations of a task without advice.

    Args:
        reason: Reason.

    Returns:
        Annotations.
    """
    return {"advice": "none", "reason": reason}


@pytest.fixture
def gateway() -> Iterator[Gateway]:
    """Start a gateway with the default settings.

    Yields:
        Gateway.
    """
    gateway = Gateway()
    yield gateway
    gateway.host.close()


def test_entry_point_is_registered() -> None:
    """The plugin ID refers to the plugin class."""
    (entry_point,) = entry_points(group="foca.plugins", name=PLUGIN_ID)
    assert entry_point.load() is Resources


def test_plugin_class_is_valid() -> None:
    """FOCA accepts the class for TES gateways."""
    assert check_plugin_class(Resources, PLUGIN_ID, "tes") is Resources
    assert Resources.apis == {"tes"}
    assert set(Resources.phases()) == {"request", "response"}
    # proTES asks for a key secret, and lists what is in the provenance
    assert any("in the provenance of" in item for item in Resources.data_stored)


def test_plugin_meets_contract() -> None:
    """The plugin passes FOCA's contract checks (class, metadata, hooks)."""
    check_plugin_contract(
        Resources, plugin_id=PLUGIN_ID, inbound=make_inbound(make_task())
    )


def test_plugin_works_from_several_threads() -> None:
    """With a shared store, one instance serves all requests."""
    with PluginHarness(
        Resources,
        plugin_id=PLUGIN_ID,
        defaults={"store": {"key_secret": "made up"}},
        store_backend=SharedBackend(),
    ) as harness:
        harness.run_response(inbound=make_inbound(make_task()), principal=ALICE)
        request, response = harness.executions
        assert dict(request.annotations) == none("few_samples")
        # the harness gives its runs no task identifier
        assert dict(response.annotations) == {"learning": "no_task_id"}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (ResourcesConfig, {"min_samples": 0}),
        (ResourcesConfig, {"min_samples": 21}),
        (ResourcesConfig, {"samples": 41}),
        (ResourcesConfig, {"headroom": 0.9}),
        (ResourcesConfig, {"retention": float("inf")}),
        (ResourcesConfig, {"single_user_clients": ["service"]}),
        (ResourcesConfig, {"single_user_clients": [{"client_id": "service"}]}),
        # no settings for advice from tasks of other users
        (ResourcesConfig, {"aggregate": True}),
        (ResourcesParams, {"other": "value"}),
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


def test_owner_gets_advice_from_earlier_tasks(gateway: Gateway) -> None:
    """Five finished tasks of a tool give advice for the next one.

    Args:
        gateway: Gateway.
    """
    assert gateway.run(count=4) == none("few_samples")
    gateway.finish("task-5")
    gateway.create()
    assert gateway.annotations == {"request": ADVICE, "response": {}}
    # another tool, and a request that fits
    gateway.create(task=make_task("bcftools"))
    assert gateway.annotations["request"] == none("few_samples")
    gateway.create(task=make_task(cpu_cores=2, ram_gb=2.5))
    assert gateway.annotations["request"] == none("no_change")


def test_allocation_data_only(gateway: Gateway) -> None:
    """Without measured usage, run times with other numbers of cores help.

    Args:
        gateway: Gateway.
    """
    assert gateway.run(measured=None) == none("no_change")
    advice = gateway.run(measured=None, resources={"cpu_cores": 2, "ram_gb": 16})
    assert advice == {"cpu_cores": 2, "cpu_basis": "run_times", "advice": "given"}


def test_memory_that_ran_out_gives_advice_at_once(gateway: Gateway) -> None:
    """One task that failed for lack of memory is enough.

    Args:
        gateway: Gateway.
    """
    measured = {"complete": False, "executors": [{"executor": 1, "oom_kills": 1}]}
    advice = gateway.run(count=1, state="EXECUTOR_ERROR", measured=measured)
    assert advice == {"ram_gb": 32.0, "ram_basis": "out_of_memory", "advice": "given"}


def test_advice_is_not_repeated_after_a_failure(gateway: Gateway) -> None:
    """If a task that followed the advice fails, it isn't given again.

    Backends may not tell that memory ran out.

    Args:
        gateway: Gateway.
    """
    assert gateway.run() == ADVICE
    gateway.finish(
        gateway.create(),
        state="EXECUTOR_ERROR",
        measured=None,
        resources={"cpu_cores": 8, "ram_gb": 2.5},
    )
    gateway.create()
    assert gateway.annotations["request"] == {
        "cpu_cores": 2,
        "cpu_basis": "usage",
        "advice": "given",
        # of memory, there is none
        "reason": "failed_tasks",
    }


@pytest.mark.parametrize("ram_gb", [16.0, None])
@pytest.mark.parametrize("newest", [True, False])
def test_failed_task_shows_what_the_tool_may_need(
    gateway: Gateway, ram_gb: float | None, newest: bool
) -> None:
    """A large task that failed for another reason than memory isn't forgotten.

    Args:
        gateway: Gateway.
        ram_gb: Memory that it requested: no less than the others.
        newest: Whether it is the last one.
    """
    usage = {
        "executor": 1,
        "checked": True,
        "wall_seconds": 100.0,
        "cpu_seconds": 400.0,
        "memory_peak_bytes": 8_000_000_000,
    }
    if newest:
        gateway.run(count=20)
    gateway.finish(
        gateway.create(),
        state="EXECUTOR_ERROR",
        measured={"source": "task", "complete": True, "executors": [usage]},
        resources={"cpu_cores": 8, "ram_gb": ram_gb},
    )
    advice = gateway.run(count=0 if newest else 25)
    assert advice == ADVICE | {"cpu_cores": 5, "ram_gb": 10.0}


@pytest.mark.parametrize("completed_first", [True, False])
def test_memory_with_which_a_task_failed_is_remembered(completed_first: bool) -> None:
    """Nor is it advised once what hid or replaced the failure is forgotten.

    Args:
        completed_first: Whether the tool completed with as much before, in a
            task that is no longer among the last ones; otherwise, tasks with
            more memory failed before, longer than `retention` ago by now.
    """
    gateway = Gateway({"samples": 5, "retention": 3600})
    now = datetime.now(UTC)

    def finish(ram_gb: float, ago: float, cores: float = 1, **fields: Any) -> None:
        usage = {"executor": 1, "checked": True, "wall_seconds": 100.0}
        usage |= {"cpu_seconds": 100 * cores, "memory_peak_bytes": 2_000_000_000}
        gateway.finish(
            gateway.create(),
            end_time=now - timedelta(seconds=ago),
            resources={"cpu_cores": 8, "ram_gb": ram_gb},
            measured={"source": "task", "complete": True, "executors": [usage]},
            **fields,
        )

    if completed_first:
        finish(2, 3000)
    else:
        for ram_gb in (4, 5, 6, 7, 8):
            # still known when the next task fails, but not in the end
            finish(ram_gb, 3599.5, state="EXECUTOR_ERROR")
    # the failed task that used the most cores
    finish(3, 2000, cores=2, state="EXECUTOR_ERROR")
    time.sleep(0 if completed_first else 0.6)
    for i in range(5):
        finish(16, 1000 - i)
    gateway.create()
    # 2.5 GB would be less than what wasn't enough
    assert gateway.annotations["request"] == {
        "cpu_cores": 3,
        "cpu_basis": "usage",
        "advice": "given",
        "reason": "failed_tasks",
    }
    gateway.host.close()


def test_advice_withheld_after_failures_has_a_reason(gateway: Gateway) -> None:
    """The owner learns that tasks failed, rather than that the request fits.

    Args:
        gateway: Gateway.
    """
    advice = gateway.run(count=1, state="EXECUTOR_ERROR", measured=None)
    assert advice == none("failed_tasks")
    # a request above what wasn't enough is fine, as far as is known
    gateway.create(task=make_task(ram_gb=17))
    assert gateway.annotations["request"] == none("few_samples")


def test_measured_tasks_that_are_sent_again_stay_apart(gateway: Gateway) -> None:
    """Tasks as the gateway serves them count for their own scripts.

    Args:
        gateway: Gateway.
    """

    def wrap(script: str) -> dict[str, Any]:
        task = make_task("python", script)
        own = task["executors"][0]
        run = "/vol/usage/bin/tes-usage run --executor 1 --out /vol/usage/1.json --"
        own["command"] = [*run.split(), *own["command"]]
        install = "tes-usage install --dest /vol/usage/bin --wrapped 1"
        setup = {"image": "collector", "command": install.split()}
        return task | {"executors": [setup, own], "volumes": ["/vol/usage"]}

    for _ in range(5):
        gateway.finish(gateway.create(task=wrap("small.py")))
    for task, expected in [
        (wrap("big.py"), none("few_samples")),
        (wrap("small.py"), ADVICE),
        # with or without the collector, it is the same tool
        (make_task("python", "small.py"), ADVICE),
    ]:
        gateway.create(task=task)
        assert gateway.annotations["request"] == expected


def test_users_never_get_advice_from_others(gateway: Gateway) -> None:
    """Tasks of other users don't count, whatever they have in common.

    Args:
        gateway: Gateway.
    """
    assert gateway.run() == ADVICE
    for principal in (
        BOB,
        # the same subject, of another issuer, or of none
        make_principal("alice", issuer="https://other.example.org/"),
        make_principal("alice"),
        # a client with the name of a user, or that acts for one
        make_client(acting_for="alice"),
        Principal(
            subject="alice", subject_type="client", issuer=ISSUER, acting_for="x"
        ),
    ):
        gateway.create(principal)
        assert gateway.annotations["request"] == none("few_samples")


def test_users_of_a_client_are_kept_apart(gateway: Gateway) -> None:
    """Each user that a client names gets advice from their own tasks.

    Args:
        gateway: Gateway.
    """
    assert gateway.run(make_client("carol")) == ADVICE
    gateway.create(make_client("dave"))
    assert gateway.annotations["request"] == none("few_samples")


def test_client_naming_no_user_gets_no_advice(gateway: Gateway) -> None:
    """Such tasks may be of several users: nothing is read or stored.

    Args:
        gateway: Gateway.
    """
    assert gateway.run(make_client()) == none("unattributed_client")
    assert gateway.annotations["response"] == {}
    assert isinstance(gateway.backend, SharedBackend)
    assert gateway.backend.dump() == "{}"


def test_single_user_client_gets_advice() -> None:
    """Listed clients do, by issuer and ID, apart from users that they name."""
    gateway = Gateway({"single_user_clients": [SERVICE]})
    assert gateway.run(make_client()) == ADVICE
    gateway.create(make_client("carol"))
    assert gateway.annotations["request"] == none("few_samples")
    gateway.create(make_client(issuer="https://other.example.org/"))
    assert gateway.annotations["request"] == none("unattributed_client")
    gateway.host.close()


@pytest.mark.parametrize(
    ("principal", "task", "reason"),
    [
        (Principal(), make_task(), "no_owner"),
        (ALICE, make_task("sh", "-c", "samtools sort"), "no_tool"),
    ],
)
def test_tasks_without_owner_or_tool(
    gateway: Gateway, principal: Principal, task: dict[str, Any], reason: str
) -> None:
    """They get no advice, and don't count.

    Args:
        gateway: Gateway.
        principal: Caller.
        task: Task.
        reason: Reason.
    """
    gateway.finish(gateway.create(principal, task))
    assert gateway.annotations == {"request": none(reason), "response": {}}


def test_event_without_owner_does_not_count(gateway: Gateway) -> None:
    """A task that the gateway stored without owner is nobody's.

    Args:
        gateway: Gateway.
    """
    assert gateway.run(user_id=None) == none("few_samples")


def test_advice_is_for_the_task_as_sent(gateway: Gateway) -> None:
    """Executors that earlier plugins of the pipeline add don't matter.

    Args:
        gateway: Gateway.
    """
    assert gateway.run() == ADVICE
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=ALICE,
        params=ResourcesParams(),
        original=make_task(),
        deadline=float("inf"),
        state={},
        store=gateway.store,
    )
    wrapped = make_task("collector")
    gateway.plugin.on_request(make_inbound(wrapped), ctx)
    assert ctx.annotations == ADVICE


def test_task_counts_once(gateway: Gateway) -> None:
    """Events that come again, or of tasks that weren't noted, don't count.

    Args:
        gateway: Gateway.
    """
    task_id = gateway.create()
    for _ in range(5):
        gateway.finish(task_id)
        gateway.finish("unknown")
        gateway.finish("")
        gateway.finish(None)
    gateway.create()
    assert gateway.annotations["request"] == none("few_samples")


def test_event_without_store(gateway: Gateway) -> None:
    """Without a store, or with an event of another shape, nothing happens.

    Args:
        gateway: Gateway.
    """
    gateway.plugin.on_task_finished(Event("t", "alice", "COMPLETE", *[None] * 3), None)  # type: ignore[arg-type]
    gateway.plugin.on_task_finished(object(), gateway.store)


@pytest.mark.parametrize("broken", ["set", "delete"])
def test_event_that_comes_again_after_a_failure(broken: str) -> None:
    """A task counts, and only once, if the store failed the first time.

    Args:
        broken: Method of the store that fails.
    """
    backend = SharedBackend()
    gateway = Gateway({"min_samples": 2}, backend=backend)
    task_id = gateway.create()
    backend.broken = {broken}
    with pytest.raises(StoreError):
        gateway.finish(task_id)
    backend.broken = set()
    gateway.finish(task_id)
    assert gateway.run(count=0) == none("few_samples")
    assert gateway.run(count=1) == ADVICE
    gateway.host.close()


def test_noted_keys_are_checked(gateway: Gateway) -> None:
    """A noted task of another shape is dropped.

    Args:
        gateway: Gateway.
    """
    key = gateway.store.key_for("task", "t")
    for noted in ({"key": 1, "owner": "o"}, {"key": "k"}):
        gateway.store.set(key, noted)
        gateway.finish("t")
        assert gateway.store.get(key) is None
    gateway.store.set(key, "x")
    gateway.finish("t")
    assert gateway.store.get("k") is None


def test_store_errors_never_fail_a_request() -> None:
    """The task is created without advice, and the annotations say why."""
    backend = SharedBackend()
    gateway = Gateway(backend=backend)
    backend.broken = {"get"}
    gateway.create()
    assert gateway.annotations == {"request": none("store_error"), "response": {}}
    backend.broken = {"set"}
    gateway.create()
    assert gateway.annotations == {
        "request": none("few_samples"),
        "response": {"learning": "store_error"},
    }
    gateway.host.close()


@pytest.mark.parametrize("method", ["get", "set"])
def test_stalled_store_fails_no_request_if_the_step_is_skipped(method: str) -> None:
    """A store that hangs costs the step's timeout, and the task is created.

    With FOCA's default (`on_failure: fail`), the request fails instead, so
    the README asks for `skip`.

    Args:
        method: Method of the store that hangs.
    """
    release = threading.Event()
    backend = SharedBackend()
    task = make_task()
    for on_failure in ("skip", "fail"):
        gateway = Gateway(
            backend=backend, step={"on_failure": on_failure, "timeout": 0.2}
        )
        backend.stalled = {method: release}
        run = gateway.host.start(make_inbound(task), ALICE, request_id="r")
        run.task_id = "task"
        start = time.monotonic()
        try:
            if on_failure == "fail" and method == "get":
                with pytest.raises(PipelineFailed):
                    run.request()
            else:
                assert run.request().payload == task
                for attempt in run.attempts([make_backend("a")]):
                    attempt.succeeded(make_response(), remote_id="remote")
        finally:
            release.set()
        assert time.monotonic() - start < 5
        assert "timeout" in {execution.outcome for execution in run.executions}
        release.clear()
        backend.stalled = {}
        gateway.host.close()


def test_entries_too_large_for_the_store_never_fail_a_request() -> None:
    """A store for tiny entries only gives no advice, but no errors."""
    gateway = Gateway(store={"key_secret": "made up", "max_entry_size": 10})
    gateway.create()
    assert gateway.annotations["response"] == {"learning": "store_error"}
    gateway.host.close()


def test_owner_can_not_fill_the_store() -> None:
    """Tools and tasks are limited per owner, also of clients naming users."""
    gateway = Gateway({"max_new_keys": 1, "max_pending": 7, "min_samples": 1})
    assert gateway.run(make_client("carol"), count=1) == ADVICE
    # the client's second user is no second owner
    assert gateway.run(make_client("dave"), count=1) == none("few_samples")
    # other owners have limits of their own
    assert gateway.run(ALICE, count=1) == ADVICE
    for _ in range(3):
        gateway.create(make_client("carol"))
        assert gateway.annotations["response"] == {}
    gateway.create(make_client("carol"))
    assert gateway.annotations["response"] == {"learning": "too_many_tasks"}
    gateway.host.close()


def test_store_must_be_shared_and_keyed() -> None:
    """Without, the plugin stores nothing."""
    local = Gateway(backend=MemoryStoreBackend())
    assert local.run() == none("store_not_shared")
    local.host.close()
    backend = SharedBackend()
    plain = Gateway(store={}, backend=backend)
    assert plain.run() == none("store_not_keyed")
    assert backend.dump() == "{}"
    plain.host.close()


def test_nothing_is_stored_or_annotated_in_clear(gateway: Gateway) -> None:
    """Neither store nor provenance names users, tasks or tools.

    Args:
        gateway: Gateway.
    """
    gateway.run(make_client("carol"))
    advice = json.dumps(gateway.annotations)
    assert isinstance(gateway.backend, SharedBackend)
    stored = gateway.backend.dump()
    for name in ("carol", "service", ISSUER, "task-1", "samtools", "sort"):
        assert name not in stored
        assert name not in advice
    assert "h:" not in stored.replace("hk:", "")
