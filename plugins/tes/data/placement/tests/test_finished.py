"""Tests of recording outputs when tasks finish (`on_task_finished`).

The gateway (proTES 0.11.0 or later) calls the hook once the final state of
a task is stored: at least once per task, later than the task ended (it polls
the backends), and not for every task. The events here have the attributes of
proTES' `TaskFinished` that the plugin reads.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import time
from typing import Any

from foca.plugins import Backend, Principal, Store, StoreError, StoreFullError
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import make_backend, make_inbound, make_response
import pytest

from foca_plugins.tes.data.placement import Placement
from foca_plugins.tes.data.placement import index as index_module
from foca_plugins.tes.data.placement.index import PENDING_CHUNK

PLUGIN_ID = "tes.data.placement"
CONFIG: dict[str, Any] = {
    # the shared layout keeps the URLs readable (the index is per owner)
    "shared_work_dir": True,
    "prefix": "s3://work/",
    "nodes": {
        "fi": {"prefix": "s3://fi-work/"},
        "cz": {"prefix": "s3://cz-work/"},
        "de": {"prefix": "s3://de-work/"},
    },
    "default_node": "de",
}
ALICE = Principal(subject="alice", issuer="https://issuer.example.org")
BOB = Principal(subject="bob", issuer="https://issuer.example.org")
NOW = datetime.now(UTC)


@dataclass(frozen=True)
class Finished:
    """Event of a finished task, as far as the plugin reads it.

    Attributes:
        task_id: Identifier of the task.
        state: Final state.
        end_time: End at the backend, if known.
    """

    task_id: Any
    state: Any = "COMPLETE"
    end_time: Any = None


def ago(seconds: float) -> datetime:
    """Get a time in the past.

    Args:
        seconds: Seconds before the start of the tests.

    Returns:
        Time in UTC.
    """
    return NOW - timedelta(seconds=seconds)


def make_host(store: dict[str, Any] | None = None, **changes: Any) -> PluginHost:
    """Create a plugin host that loads the installed plugin.

    Args:
        store: Settings of the plugin's store.
        changes: Settings that differ from `CONFIG`.

    Returns:
        Host whose default pipeline runs the plugin.
    """
    entry = {"config": CONFIG | changes, "store": store or {}}
    conf = PluginsConfig.model_validate(
        {
            "available": {PLUGIN_ID: entry},
            "pipeline": [{"id": "placement", "alternatives": [{"plugin": PLUGIN_ID}]}],
        }
    )
    return PluginHost(conf, api="tes")


@pytest.fixture(autouse=True)
def _no_delays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry store errors at once.

    Args:
        monkeypatch: Pytest fixture.
    """
    delays = (0.0,) * len(index_module.RETRY_DELAYS)
    monkeypatch.setattr(index_module, "RETRY_DELAYS", delays)


@pytest.fixture
def host() -> Iterator[PluginHost]:
    """Create a plugin host with the settings `CONFIG`.

    Yields:
        Host.
    """
    created = make_host()
    yield created
    created.close()


def node(name: str) -> Backend:
    """Build a backend at a Node.

    Args:
        name: Name of the Node.

    Returns:
        Backend.
    """
    return make_backend(f"tes-{name}", labels={"node": name})


def accept(
    host: PluginHost,
    task_id: str | None,
    outputs: list[str],
    principal: Principal = ALICE,
    refused_by: str | None = None,
) -> dict[str, Any]:
    """Submit a task that a backend accepts.

    Args:
        host: Plugin host.
        task_id: Identifier that the gateway gives the task, if any.
        outputs: Output URLs.
        principal: Caller.
        refused_by: Node whose backend refuses the task before, if any.

    Returns:
        Annotations of the `response` phase.
    """
    task = {"outputs": [{"url": url, "path": "/out"} for url in outputs]}
    run = host.start(make_inbound(task), principal, request_id="r")
    run.request()
    run.task_id = task_id  # as proTES does once the task is stored
    refusing = [] if refused_by is None else [node(refused_by)]
    attempts = run.attempts([*refusing, node("fi")])
    for _ in refusing:
        next(attempts).failed("refused")
    next(attempts).succeeded(make_response(), remote_id="remote")
    return dict(run.executions[-1].annotations)


def finish(host: PluginHost, event: Any) -> None:
    """Tell the plugin that a task finished, as the gateway does.

    Args:
        host: Plugin host.
        event: Event.
    """
    plugin = host.plugins[PLUGIN_ID].instance
    assert isinstance(plugin, Placement)
    assert plugin.on_task_finished(event, host.store(PLUGIN_ID)) is None  # type: ignore[func-returns-value]


def read(host: PluginHost, path: str, principal: Principal = ALICE) -> str:
    """Get the physical URL that a task's logical input is rewritten to.

    Args:
        host: Plugin host.
        path: Path below the logical prefix.
        principal: Caller.

    Returns:
        URL.
    """
    task = {"inputs": [{"url": f"s3://work/{path}", "path": "/in"}]}
    run = host.start(make_inbound(task), principal, request_id="r")
    run.request()
    attempt = next(iter(run.attempts([node("fi")])))
    url: str = attempt.outbound.payload["inputs"][0]["url"]
    return url


def entries(host: PluginHost) -> dict[str, Any]:
    """Get the live entries of the plugin's (in-memory) store.

    Args:
        host: Plugin host.

    Returns:
        Stored values as JSON, by key, without the write budgets' counters.
    """
    backend: Any = host.store_settings(PLUGIN_ID).backend
    return {
        key: entry.value
        for (_, key), entry in backend._entries.items()
        if entry.count is None
    }


@pytest.mark.parametrize("accepted_last", ["fi", "cz"])
@pytest.mark.parametrize("ended_last", ["fi", "cz"])
@pytest.mark.parametrize("told_last", ["fi", "cz"])
def test_concurrent_writes_follow_completion_order(
    host: PluginHost, accepted_last: str, ended_last: str, told_last: str
) -> None:
    """The write that ended last wins, whatever was accepted or told last.

    Args:
        host: Plugin host.
        accepted_last: Node of the task that is accepted last.
        ended_last: Node of the task that ends last.
        told_last: Node of the task whose event comes last.
    """
    for name in sorted(["fi", "cz"], key=lambda name: name == accepted_last):
        accept(host, name, [f"s3://{name}-work/x"])
    for name in sorted(["fi", "cz"], key=lambda name: name == told_last):
        end = ago(10 if name == ended_last else 20)
        finish(host, Finished(name, end_time=end))
    assert read(host, "x") == f"s3://{ended_last}-work/x"


def test_running_task_doesnt_replace_finished_write(host: PluginHost) -> None:
    """Readers get the finished copy while another task rewrites the path.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    finish(host, Finished("t1", end_time=ago(20)))
    accept(host, "t2", ["s3://cz-work/x"])
    assert read(host, "x") == "s3://fi-work/x"
    finish(host, Finished("t2", end_time=ago(10)))
    assert read(host, "x") == "s3://cz-work/x"


@pytest.mark.parametrize(
    "state", ["EXECUTOR_ERROR", "SYSTEM_ERROR", "CANCELED", "PREEMPTED", None]
)
def test_unsuccessful_tasks_leave_no_entries(host: PluginHost, state: Any) -> None:
    """Outputs of tasks that didn't complete are dropped.

    Args:
        host: Plugin host.
        state: Final state.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    finish(host, Finished("t1", state=state))
    assert read(host, "x") == "s3://de-work/x"  # the default Node
    assert entries(host) == {}


def test_failed_rewrite_keeps_finished_write(host: PluginHost) -> None:
    """A failed task doesn't touch the entry of an earlier finished write.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    finish(host, Finished("t1"))
    accept(host, "t2", ["s3://cz-work/x"])
    finish(host, Finished("t2", state="EXECUTOR_ERROR"))
    assert read(host, "x") == "s3://fi-work/x"


def test_failed_task_keeps_entries_of_others(host: PluginHost) -> None:
    """A failed task drops its own entry only, not a later task's.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    accept(host, "t2", ["s3://cz-work/x"])
    finish(host, Finished("t1", state="CANCELED"))
    assert read(host, "x") == "s3://cz-work/x"


def test_repeated_events_change_nothing(host: PluginHost) -> None:
    """An event that comes again after a later write is ignored.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    accept(host, "t2", ["s3://cz-work/x"])
    finish(host, Finished("t1"))
    finish(host, Finished("t2"))
    before = entries(host)
    finish(host, Finished("t1"))
    finish(host, Finished("t1", state="CANCELED"))
    assert entries(host) == before
    assert read(host, "x") == "s3://cz-work/x"


def test_event_after_failure_is_completed(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the store fails on an event, the same event again records the rest.

    A task that ended later, and was told of in between, still wins.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    accept(host, "t1", ["s3://fi-work/x", "s3://fi-work/y"])
    accept(host, "t2", ["s3://cz-work/x"])
    original = Store.set
    written: list[str] = []

    def flaky(self: Store, key: str, value: Any, *, ttl: float | None = None) -> None:
        if written:
            raise StoreError("down")
        written.append(key)
        original(self, key, value, ttl=ttl)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", flaky)
        with pytest.raises(StoreError):
            finish(host, Finished("t1", end_time=ago(20)))
    finish(host, Finished("t2", end_time=ago(10)))
    finish(host, Finished("t1", end_time=ago(20)))
    assert read(host, "x") == "s3://cz-work/x"
    assert read(host, "y") == "s3://fi-work/y"
    assert len(entries(host)) == 2  # nothing pending is left


@pytest.mark.parametrize("operation", ["get", "set", "delete"])
@pytest.mark.parametrize("failing_call", [1, 2])
def test_short_store_failure_is_retried(
    host: PluginHost,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failing_call: int,
) -> None:
    """One failed store call doesn't lose the event, which isn't repeated.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
        operation: Store operation that fails once.
        failing_call: Which of its calls fails.
    """
    accept(host, "t1", ["s3://fi-work/x", "s3://fi-work/y"])
    finish(host, Finished("t1", end_time=ago(20)))
    accept(host, "t2", ["s3://cz-work/x", "s3://cz-work/y"])
    original = getattr(Store, operation)
    calls = 0

    def flaky(self: Store, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == failing_call:
            raise StoreError("blip")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, operation, flaky)
        finish(host, Finished("t2", end_time=ago(10)))
    assert read(host, "x") == "s3://cz-work/x"
    assert read(host, "y") == "s3://cz-work/y"
    assert len(entries(host)) == 2


def test_failing_output_doesnt_stop_others(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outputs after one that can't be recorded are recorded.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    accept(host, "t1", ["s3://fi-work/x", "s3://fi-work/y"])
    finish(host, Finished("t1", end_time=ago(20)))
    accept(host, "t2", ["s3://cz-work/x", "s3://cz-work/y"])
    original = Store.set
    refused: list[str] = []

    def refuse_first(
        self: Store, key: str, value: Any, *, ttl: float | None = None
    ) -> None:
        if not refused:
            refused.append(key)
        if key in refused:
            raise StoreError("down")
        original(self, key, value, ttl=ttl)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", refuse_first)
        with pytest.raises(StoreError):
            finish(host, Finished("t2", end_time=ago(10)))
    assert read(host, "x") == "s3://fi-work/x"
    assert read(host, "y") == "s3://cz-work/y"


def test_only_failed_outputs_are_retried(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry doesn't write again what is recorded, to save the call's time.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    accept(host, "t1", [f"s3://fi-work/{i}" for i in range(5)])
    original = Store.set
    keys: list[str] = []

    def flaky(self: Store, key: str, value: Any, *, ttl: float | None = None) -> None:
        keys.append(key)
        if len(keys) == 5:
            raise StoreError("blip")
        original(self, key, value, ttl=ttl)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", flaky)
        finish(host, Finished("t1"))
    assert len(keys) == 6
    assert keys[4] == keys[5]
    assert len(entries(host)) == 5


def test_no_retry_once_the_call_is_nearly_over(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook doesn't wait beyond the gateway's time for the call.

    proTES skips the plugin for other tasks while a call that timed out runs.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    slept: list[float] = []
    now = time.monotonic()

    def slow(self: Store, *args: Any, **kwargs: Any) -> None:
        nonlocal now
        now += index_module.RETRY_WINDOW  # the store took that long
        raise StoreError("Plugin store not called: deadline passed")

    accept(host, "t1", ["s3://fi-work/x"])
    with monkeypatch.context() as patch:
        patch.setattr(index_module, "RETRY_DELAYS", (0.1, 0.5))
        patch.setattr(index_module.time, "monotonic", lambda: now)
        patch.setattr(index_module.time, "sleep", slept.append)
        patch.setattr(Store, "get", slow)
        with pytest.raises(StoreError):
            finish(host, Finished("t1"))
    assert slept == []


@pytest.mark.parametrize("running", [[], ["s3://cz-work/"]])
def test_reader_during_the_event_finds_the_output(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch, running: list[str]
) -> None:
    """A task that finishes between a reader's lookups is still found.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
        running: Outputs of a running task: a directory around the output.
    """
    accept(host, "t0", running)
    accept(host, "t1", ["s3://fi-work/run/"])
    original = Store.get
    told = False

    def overtaken(self: Store, key: str, default: Any = None) -> Any:
        nonlocal told
        # the reader found no finished write, and looks for noted entries
        if not told and not key.startswith("finished:"):
            told = True
            finish(host, Finished("t1"))
        return original(self, key, default)

    monkeypatch.setattr(Store, "get", overtaken)
    assert read(host, "run/a") == "s3://fi-work/run/a"
    assert told


def test_smaller_entry_size_in_the_worker_is_a_store_error(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finished entry above the worker's `max_entry_size` stops no others.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    accept(host, "t1", ["s3://fi-work/run/", "s3://fi-work/x"])
    original = Store.set

    def limited(self: Store, key: str, value: Any, *, ttl: float | None = None) -> None:
        if "directory" in value:
            raise ValueError("Value of 60 bytes exceeds 50 bytes")
        original(self, key, value, ttl=ttl)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "set", limited)
        with pytest.raises(StoreError, match="exceeds"):
            finish(host, Finished("t1"))
    accept(host, "t2", ["s3://cz-work/run/", "s3://cz-work/x"])
    assert read(host, "run/a") == "s3://cz-work/run/a"  # only noted
    assert read(host, "x") == "s3://fi-work/x"  # finished


def fill(host: PluginHost) -> None:
    """Fill the plugin's namespace, down to the last bytes.

    Args:
        host: Plugin host.
    """
    store = host.store(PLUGIN_ID)
    for size in (500, 1):
        for number in range(1000):
            try:
                store.set(f"fill:{size}:{number}", "x" * size)
            except StoreFullError:
                break


def test_tasks_finish_in_a_full_store() -> None:
    """Finishing needs no free space: the entries it replaces make room."""
    host = make_host({"max_namespace_size": 20_000})
    try:
        accept(host, "t0", ["s3://fi-work/b"])
        finish(host, Finished("t0", end_time=ago(20)))
        accept(host, "t1", ["s3://cz-work/a", "s3://cz-work/b"])
        fill(host)
        finish(host, Finished("t1", end_time=ago(10)))
        assert read(host, "a") == "s3://cz-work/a"
        assert read(host, "b") == "s3://cz-work/b"
    finally:
        host.close()


def test_noted_entry_is_put_back_if_its_room_is_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An output that can't be recorded in a full store is still found.

    Args:
        monkeypatch: Pytest fixture.
    """
    host = make_host({"max_namespace_size": 20_000})
    original = Store.set

    def refuse(self: Store, key: str, value: Any, *, ttl: float | None = None) -> None:
        if key.startswith("finished:"):
            raise StoreFullError("full")
        original(self, key, value, ttl=ttl)

    try:
        accept(host, "t1", ["s3://cz-work/a"])
        with monkeypatch.context() as patch:
            patch.setattr(Store, "set", refuse)
            with pytest.raises(StoreFullError):
                finish(host, Finished("t1"))
        assert read(host, "a") == "s3://cz-work/a"
        finish(host, Finished("t1"))  # the note is still the task's
        assert len(entries(host)) == 1
    finally:
        host.close()


def test_full_store_keeps_completion_order() -> None:
    """In a full store, too, the write that ended last wins."""
    host = make_host({"max_namespace_size": 20_000})
    try:
        accept(host, "t1", ["s3://cz-work/a"])
        accept(host, "t2", ["s3://fi-work/a"])
        fill(host)
        finish(host, Finished("t2", end_time=ago(10)))
        finish(host, Finished("t1", end_time=ago(20)))
        assert read(host, "a") == "s3://fi-work/a"
    finally:
        host.close()


def test_full_store_prefers_newer_file_to_older_directory() -> None:
    """In a full store, too, a finished file is found below a directory."""
    host = make_host({"max_namespace_size": 20_000})
    try:
        accept(host, "t1", ["s3://fi-work/run/"])
        finish(host, Finished("t1"))
        accept(host, "t2", ["s3://cz-work/run/a"])
        fill(host)
        finish(host, Finished("t2"))
        accept(host, "t3", ["s3://fi-work/run/a"])
        finish(host, Finished("t3", state="CANCELED"))
        assert read(host, "run/a") == "s3://cz-work/run/a"
    finally:
        host.close()


def test_larger_rewrite_replaces_finished_write_in_a_full_store() -> None:
    """The older copy isn't read if the entry of the newer one doesn't fit."""
    name = "n" * 64
    host = make_host(
        {"max_namespace_size": 20_000},
        nodes=CONFIG["nodes"] | {name: {"prefix": "s3://n-work/"}},
    )
    try:
        accept(host, "t1", ["s3://fi-work/x"])
        finish(host, Finished("t1", end_time=ago(20)))
        accept(host, "t2", ["s3://n-work/x"])
        fill(host)
        finish(host, Finished("t2", end_time=ago(10)))
        assert read(host, "x") == "s3://n-work/x"
    finally:
        host.close()


def test_stale_finished_entries_are_counted_once(host: PluginHost) -> None:
    """A finished entry of a removed Node is ignored, and counted once.

    Args:
        host: Plugin host.
    """
    store = host.store(PLUGIN_ID)
    accept(host, "t1", ["s3://fi-work/x"])
    finish(host, Finished("t1"))
    (key,) = entries(host)
    store.set(key, {"node": "gone", "ended": 1.0})
    task = {"inputs": [{"url": "s3://work/x", "path": "/in"}]}
    run = host.start(make_inbound(task), ALICE, request_id="r")
    run.request()
    next(iter(run.attempts([node("fi")])))
    assert run.executions[-1].annotations["stale_entries"] == 1


def test_full_store_keeps_the_note_of_a_later_task() -> None:
    """A finished write that doesn't fit leaves another task's entry alone."""
    host = make_host({"max_namespace_size": 20_000})
    try:
        accept(host, "t1", ["s3://fi-work/x"])
        accept(host, "t2", ["s3://cz-work/x"])
        fill(host)
        with pytest.raises(StoreFullError):
            finish(host, Finished("t1"))
        assert read(host, "x") == "s3://cz-work/x"
    finally:
        host.close()


def test_full_store_still_updates_noted_entries() -> None:
    """If the pending outputs don't fit, entries of the paths are replaced."""
    host = make_host({"max_namespace_size": 20_000})
    try:
        accept(host, None, ["s3://fi-work/x"])
        fill(host)
        assert accept(host, "t2", ["s3://cz-work/x"]) == {
            "outputs_recorded": 1,
            "store_error": True,
        }
        assert read(host, "x") == "s3://cz-work/x"
        # nothing is pending, so that the entry stays as without the hook
        finish(host, Finished("t2"))
        assert read(host, "x") == "s3://cz-work/x"
    finally:
        host.close()


def test_readers_before_the_event_use_the_accepted_entry(host: PluginHost) -> None:
    """Between a task's end and its event, readers find its outputs.

    So do all readers on gateways that never call the hook: there, the task
    accepted last wins, as before.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x", "s3://fi-work/run/"])
    assert read(host, "x") == "s3://fi-work/x"
    assert read(host, "run/a/b") == "s3://fi-work/run/a/b"
    accept(host, "t2", ["s3://cz-work/x"])
    assert read(host, "x") == "s3://cz-work/x"


def test_finished_directory_beats_running_file(host: PluginHost) -> None:
    """A finished directory is read rather than a file still being written.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/run/"])
    finish(host, Finished("t1"))
    accept(host, "t2", ["s3://cz-work/run/a"])
    assert read(host, "run/a") == "s3://fi-work/run/a"
    finish(host, Finished("t2"))
    assert read(host, "run/a") == "s3://cz-work/run/a"


def test_tasks_without_identifier_are_recorded_at_acceptance(host: PluginHost) -> None:
    """Without the task's identifier, no event can be matched to it.

    Args:
        host: Plugin host.
    """
    assert accept(host, None, ["s3://fi-work/x"]) == {"outputs_recorded": 1}
    assert len(entries(host)) == 1
    assert read(host, "x") == "s3://fi-work/x"


def test_only_the_accepting_backends_outputs_count(host: PluginHost) -> None:
    """A task that several backends got is recorded once.

    Args:
        host: Plugin host.
    """
    annotations = accept(host, "t1", ["s3://fi-work/x"], refused_by="cz")
    assert annotations == {"outputs_recorded": 1}
    finish(host, Finished("t1"))
    assert read(host, "x") == "s3://fi-work/x"
    assert len(entries(host)) == 1


def test_finished_entries_are_per_owner(host: PluginHost) -> None:
    """Finished writes are visible to the task's owner only.

    Args:
        host: Plugin host.
    """
    accept(host, "t1", ["s3://fi-work/x"], ALICE)
    finish(host, Finished("t1"))
    assert read(host, "x", BOB) == "s3://de-work/x"


def test_store_names_neither_owner_task_nor_path(host: PluginHost) -> None:
    """Entries hold no owner, path or task identifier as they are.

    Args:
        host: Plugin host.
    """
    accept(host, "task-one", ["s3://fi-work/secret/"])
    accept(host, "task-two", ["s3://fi-work/secret/"])
    finish(host, Finished("task-one"))
    stored = repr(entries(host))
    assert "fi" in stored
    for name in ("alice", "secret", "task-one", "task-two"):
        assert name not in stored


def test_many_outputs_fit_the_stores_entry_size() -> None:
    """Pending outputs are split, so that no entry gets too large."""
    name = "n" * 64  # the longest allowed
    host = make_host(nodes=CONFIG["nodes"] | {name: {"prefix": "s3://n-work/"}})
    try:
        count = 2 * PENDING_CHUNK + 1
        assert accept(host, "t1", [f"s3://n-work/{i}/" for i in range(count)]) == {
            "outputs_recorded": count
        }
        assert len(entries(host)) == count + 3
        # FOCA's default `max_entry_size`: larger ones are refused
        assert max(len(value) for value in entries(host).values()) < 4096
        finish(host, Finished("t1"))
        assert len(entries(host)) == count
        assert read(host, f"{count - 1}/a") == f"s3://n-work/{count - 1}/a"
    finally:
        host.close()


@pytest.mark.parametrize("limit", [1024, 200])
def test_smaller_entry_sizes_split_further(limit: int) -> None:
    """Pending outputs fit the operator's `max_entry_size`.

    Args:
        limit: Setting `max_entry_size` of the plugin's store.
    """
    host = make_host({"max_entry_size": limit})
    try:
        urls = [f"s3://fi-work/{i}" for i in range(PENDING_CHUNK + 1)]
        assert accept(host, "t1", urls) == {"outputs_recorded": len(urls)}
        finish(host, Finished("t1"))
        assert len(entries(host)) == len(urls)
        accept(host, "t2", ["s3://cz-work/0"])
        assert read(host, "0") == "s3://fi-work/0"  # recorded as written
    finally:
        host.close()


def test_too_small_entry_size_leaves_noted_entries() -> None:
    """If not even one pending output fits, the outputs are still noted."""
    host = make_host({"max_entry_size": 60})
    try:
        assert accept(host, "t1", ["s3://fi-work/x"]) == {
            "outputs_recorded": 1,
            "store_error": True,
        }
        assert read(host, "x") == "s3://fi-work/x"
    finally:
        host.close()


@pytest.mark.parametrize("limit", [10, 85])
def test_too_small_entry_size_is_annotated(limit: int) -> None:
    """If not even the noted entry fits, that is recorded as a store error.

    Args:
        limit: Setting `max_entry_size` of the plugin's store.
    """
    host = make_host({"max_entry_size": limit})
    try:
        assert accept(host, "t1", ["s3://fi-work/x"]) == {
            "outputs_recorded": 0,
            "outputs_unrecorded": 1,
            "store_error": True,
        }
    finally:
        host.close()


def test_pending_outputs_expire() -> None:
    """What tasks without an event leave expires with `ttl`.

    An event after that finds nothing to record.
    """
    host = make_host(ttl=1)
    try:
        accept(host, "t1", ["s3://fi-work/x"])
        time.sleep(1.1)
        finish(host, Finished("t1"))
        assert read(host, "x") == "s3://de-work/x"
    finally:
        host.close()


def test_failed_tasks_keep_their_budget() -> None:
    """Outputs count when they are accepted, also if the task fails later."""
    host = make_host(max_writes_per_owner=1)
    try:
        assert accept(host, "t1", ["s3://fi-work/x"]) == {"outputs_recorded": 1}
        finish(host, Finished("t1", state="CANCELED"))
        store = host.store(PLUGIN_ID)
        key = store.key_for("writes", ALICE.issuer or "", "user", "alice", "")
        assert store.get(key) == 1
    finally:
        host.close()


@pytest.mark.parametrize(
    "end",
    [None, "2026-12-31", datetime.now(UTC) + timedelta(days=1)],
    ids=["none", "invalid", "future"],
)
def test_unusable_end_times_count_as_now(host: PluginHost, end: Any) -> None:
    """A missing or future end doesn't keep later writes out.

    Args:
        host: Plugin host.
        end: End of the first task.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    accept(host, "t2", ["s3://cz-work/x"])
    finish(host, Finished("t1", end_time=end))
    finish(host, Finished("t2", end_time=datetime.now(UTC)))
    assert read(host, "x") == "s3://cz-work/x"


def test_end_times_without_zone_are_utc(
    host: PluginHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End times without time zone are taken as UTC, not as local time.

    Args:
        host: Plugin host.
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setenv("TZ", "Etc/GMT-5")  # 5 hours ahead of UTC
    time.tzset()
    try:
        accept(host, "t1", ["s3://fi-work/x"])
        accept(host, "t2", ["s3://cz-work/x"])
        finish(host, Finished("t1", end_time=ago(20)))
        finish(host, Finished("t2", end_time=ago(10).replace(tzinfo=None)))
        assert read(host, "x") == "s3://cz-work/x"
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize(
    "event", [object(), Finished(None), Finished(""), Finished("unknown")]
)
def test_other_events_are_ignored(host: PluginHost, event: Any) -> None:
    """Events without identifier, or of tasks without outputs, do nothing.

    Args:
        host: Plugin host.
        event: Event.
    """
    accept(host, "t1", ["s3://fi-work/x"])
    before = entries(host)
    finish(host, event)
    assert entries(host) == before


def test_event_without_store_is_ignored(host: PluginHost) -> None:
    """Gateways that pass no store get no error.

    Args:
        host: Plugin host.
    """
    plugin = host.plugins[PLUGIN_ID].instance
    assert isinstance(plugin, Placement)
    plugin.on_task_finished(Finished("t1"), None)
