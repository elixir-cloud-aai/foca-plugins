"""Tests of plugins of this repository that change the same tasks together.

Plugins are tested one at a time in their own environments (CI installs one
plugin per job); these tests need several, so they run with the tests of the
scripts, which install all packages. They document how the plugins combine
in one pipeline and across chained gateways.
"""

from collections.abc import Iterator, Mapping
import copy
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import time
from typing import Any

from foca.plugins import (
    Context,
    ForwardSnapshot,
    Principal,
    Rejected,
    StageInfo,
    Store,
)
from foca.plugins.base import EmptyModel
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.store import MemoryStoreBackend
from foca.plugins.testing import (
    make_backend,
    make_inbound,
    make_principal,
    make_response,
)
import pytest

from foca_plugins.tes.advice.resources import Resources
from foca_plugins.tes.advice.resources.tool import INTERPRETERS, task_tool
from foca_plugins.tes.data.crypt4gh import Crypt4gh, Crypt4ghConfig
from foca_plugins.tes.metrics.usage import Usage, UsageConfig
from tests.protes.event import TaskFinished
from tests.protes.stage import FIRST, Finish, NextStage, StageFinished, parse_answer

DIGEST = "@sha256:" + "a" * 64
CRYPT4GH = Crypt4gh("tes.data.crypt4gh", Crypt4ghConfig(image="decrypt" + DIGEST))
USAGE = Usage("tes.metrics.usage", UsageConfig(image="collector" + DIGEST))


def task() -> dict[str, Any]:
    """Build a task with a Crypt4GH input and a key.

    Returns:
        Task.
    """
    return {
        "inputs": [
            {"path": "/in/reads.fq.c4gh", "url": "s3://b/reads.fq.c4gh"},
            {"path": "/keys/alice.sec", "url": "s3://b/alice.sec"},
        ],
        "executors": [{"image": "aligner", "command": ["align", "/in/reads.fq.c4gh"]}],
    }


def gateway(payload: dict[str, Any], *plugins: Crypt4gh | Usage) -> dict[str, Any]:
    """Run the request phase of plugins in order, as one gateway's pipeline.

    Args:
        payload: Task.
        plugins: Plugins.

    Returns:
        The forwarded task.
    """
    request = make_inbound(copy.deepcopy(payload))
    for plugin in plugins:
        plugin.on_request(
            request,
            Context(
                api="tes",
                plugin_id=plugin.id,
                principal=Principal(subject="alice"),
                params=EmptyModel(),
                original={},
                deadline=time.monotonic() + 10,
                state={},
                request_id="r1",
            ),
        )
    payload_out: dict[str, Any] = request.payload
    return payload_out


def test_usage_after_crypt4gh_wraps_its_executors() -> None:
    """In one pipeline, the decryption and teardown executors are measured too."""
    forwarded = gateway(task(), CRYPT4GH, USAGE)
    positions = USAGE.predicate(forwarded)
    assert positions is not None
    assert positions.wrapped == (1, 2, 3)
    commands = [executor["command"] for executor in forwarded["executors"]]
    assert commands[1][7] == "crypt4gh-decrypt"
    assert commands[2][7:] == ["align", "/vol/crypt4gh/reads.fq"]
    assert commands[3][7:] == ["crypt4gh-decrypt", "--clear", "/vol/crypt4gh"]


def test_usage_alone_chains_across_gateways() -> None:
    """A second gateway with the same settings keeps the wrapped task."""
    once = gateway(task(), USAGE)
    assert gateway(once, USAGE) == once


@pytest.mark.parametrize("summary", [True, False])
@pytest.mark.parametrize("stderr", [None, "/out/stderr"])
def test_advice_knows_the_tools_of_measured_tasks(
    summary: bool, stderr: str | None
) -> None:
    """Tasks that the usage plugin wrapped count as the tools that they run.

    Args:
        summary: Whether the usage plugin adds the summary executor.
        stderr: File for the standard error of the executors.
    """
    config = UsageConfig(image="collector" + DIGEST, volume="/v", summary=summary)
    own = {
        "executors": [
            {"image": "python", "command": ["python", script], "stderr": stderr}
            for script in ("small.py", "big.py")
        ]
    }
    measured = gateway(own, Usage("tes.metrics.usage", config))
    assert len(measured["executors"]) == 3 + summary
    found = task_tool(measured, INTERPRETERS)
    assert found is not None
    assert found == task_tool(own, INTERPRETERS)


def test_crypt4gh_and_usage_do_not_chain_across_gateways() -> None:
    """The second gateway's crypt4gh rejects the task instead of decrypting twice.

    `tes.data.crypt4gh` recognises a task that it changed by its decryption
    executor at index 0, where `tes.metrics.usage` puts its setup executor;
    so it finds its volume in use and rejects the task (see the README of
    `tes.metrics.usage`, "With `tes.data.crypt4gh`").
    """
    once = gateway(task(), CRYPT4GH, USAGE)
    with pytest.raises(Rejected, match="reserved for decrypted files") as info:
        gateway(once, CRYPT4GH, USAGE)
    assert info.value.status == 422


ALICE = make_principal("alice", token="token-a")  # noqa: S106 (made up)
OWN_DIR = hashlib.sha256(
    json.dumps(
        [ALICE.issuer, ALICE.subject_type, ALICE.subject, ALICE.acting_for or ""],
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
).hexdigest()[:32]
"""Alice's owner directory (README of `tes.data.placement`)."""

BWA = "quay.io/biocontainers/bwa" + DIGEST
STEP_IMAGE = "docker.io/elixircloud/hashstep" + DIGEST
CACHED: dict[str, Any] = {
    "executors": [{"image": BWA, "command": ["align"]}],
    "inputs": [{"url": "s3://node/r/a", "path": "/in/a"}],
    "outputs": [{"url": "s3://node/r/b", "path": "/out/b"}],
    "resources": {"ram_gb": 1},
}
CACHE_CONFIG: dict[str, Any] = {"step_image": STEP_IMAGE, "backends": {"a": {}}}
PLACED_URLS = [f"s3://node/{OWN_DIR}/r/a", f"s3://node/{OWN_DIR}/r/b"]
"""URLs of `CACHED` as `tes.data.placement` changes them."""


class SharedStore(MemoryStoreBackend):
    """Store in memory that passes for the database that all processes share.

    `tes.cache.tasks` adds its step only with a shared store.
    """

    shared = True


def load(pipeline: Mapping[str, Mapping[str, Any]]) -> PluginHost:
    """Load plugins into a pipeline.

    Args:
        pipeline: Settings of the plugins by identifier, in the order of
            their steps.

    Returns:
        Plugin host whose default pipeline runs them.
    """
    return PluginHost(
        PluginsConfig.model_validate(
            {
                "available": {
                    name: {"config": config} for name, config in pipeline.items()
                },
                "pipeline": [
                    {"id": name.split(".")[1], "plugin": name} for name in pipeline
                ],
            }
        ),
        api="tes",
        store_backend=SharedStore(),
    )


@pytest.fixture(params=["cache first", "placement first"])
def cached(request: pytest.FixtureRequest) -> Iterator[PluginHost]:
    """Load `tes.cache.tasks` and `tes.data.placement`, in both orders.

    Args:
        request: Fixture request, with the order.

    Yields:
        Plugin host whose pipeline runs both.
    """
    config: dict[str, Any] = {
        "tes.cache.tasks": CACHE_CONFIG,
        "tes.data.placement": {
            "prefix": "s3://work/",
            "nodes": {
                "node": {"prefix": "s3://node/"},
                "other": {"prefix": "s3://other/"},
            },
        },
    }
    order = list(config) if request.param == "cache first" else list(config)[::-1]
    host = load({name: config[name] for name in order})
    yield host
    host.close()


def urls(payload: Mapping[str, Any]) -> list[str]:
    """Get the URLs of a task's files with an address.

    Args:
        payload: Task.

    Returns:
        URLs of its inputs, then its outputs.
    """
    files = [*payload["inputs"], *payload["outputs"]]
    return [item["url"] for item in files if "url" in item]


def test_refused_hash_step_keeps_placement(cached: PluginHost) -> None:
    """A task refused with the hash step is sent without it, but placed.

    Args:
        cached: Plugin host with the cache and the data placement.
    """
    run = cached.start(make_inbound(copy.deepcopy(CACHED)), ALICE, request_id="t1")
    run.task_id = "t1"
    run.request()
    sent = []
    for attempt in run.attempts([make_backend("a")]):
        sent.append(copy.deepcopy(attempt.outbound.payload))
        if attempt.retry_of is None:
            attempt.failed("http_413")
        else:
            attempt.succeeded(make_response(), remote_id="remote-1")
    assert [images(task) for task in sent] == [[STEP_IMAGE, BWA], [BWA]]
    assert [urls(task) for task in sent] == [PLACED_URLS, PLACED_URLS]


@dataclass(frozen=True)
class Sent:
    """First stage of a task that a backend accepted.

    Attributes:
        task: The task as proTES stores it (after the `request` phase).
        payload: The task as the backend got it.
        snapshot: Snapshot for later stages, as proTES stores it.
    """

    task: dict[str, Any]
    payload: dict[str, Any]
    snapshot: str


def send(host: PluginHost, payload: Mapping[str, Any], task_id: str = "t1") -> Sent:
    """Send a task of Alice to the backend `a`, which accepts it.

    Args:
        host: Plugin host.
        payload: Task.
        task_id: Identifier of the task at the gateway.

    Returns:
        What was sent.
    """
    inbound = make_inbound(copy.deepcopy(dict(payload)))
    run = host.start(inbound, ALICE, request_id=task_id)
    run.task_id = task_id
    stored = copy.deepcopy(run.request().payload)
    for attempt in run.attempts([make_backend("a")]):
        sent = copy.deepcopy(attempt.outbound.payload)
        attempt.succeeded(make_response(), remote_id="remote-1")
    return Sent(stored, sent, run.forward_snapshot().model_dump_json())


def ask(
    host: PluginHost, sent: Sent, state: str, logs: list[dict[str, Any]]
) -> tuple[str | None, Finish | NextStage]:
    """Ask the plugins about a finished first stage, as proTES does.

    With proTES' own event and check of the answers: the first answer counts,
    in the order of the plugins' identifiers.

    Args:
        host: Plugin host.
        sent: The first stage.
        state: Final state of the remote task.
        logs: Its executor logs.

    Returns:
        The plugin that answered, if any, and its answer.
    """
    event = StageFinished(
        task_id="t1",
        user_id="alice",
        acting_for=None,
        backend=make_backend("a").url,
        stage=FIRST,
        number=0,
        task=sent.task,
        remote={
            "state": state,
            "executors": sent.payload["executors"],
            "logs": [{"logs": logs}],
        },
        full=True,
        plugins=tuple(host.plugins),
    )
    for plugin_id in event.plugins:
        hook = getattr(host.plugins[plugin_id].instance, "on_stage_finished", None)
        if hook is not None:
            answer = parse_answer(hook(event, host.store(plugin_id)), event.remote)
            if answer != Finish():
                return plugin_id, answer
    return None, Finish()


def rerun(host: PluginHost, sent: Sent) -> dict[str, Any]:
    """Run a task again whose hash step couldn't start (the safety rule).

    With FOCA's `forward` phase of later stages, from a stored snapshot, as
    proTES runs it.

    Args:
        host: Plugin host.
        sent: The first stage.

    Returns:
        The task as the backend gets it.
    """
    plugin_id, stage = ask(host, sent, "SYSTEM_ERROR", [])
    assert plugin_id == "tes.cache.tasks"
    assert stage == NextStage(name="normal", task=sent.task)
    outbound = host.forward_stage(
        ForwardSnapshot.model_validate_json(sent.snapshot),
        make_backend("a"),
        stage.task,
        StageInfo(name=stage.name, number=1),
    )
    payload: dict[str, Any] = outbound.payload
    return payload


def images(task: Mapping[str, Any]) -> list[str]:
    """Get the images of a task's executors.

    Args:
        task: Task.

    Returns:
        Images, in order.
    """
    return [executor["image"] for executor in task["executors"]]


def test_rerun_without_hash_step_keeps_placement(cached: PluginHost) -> None:
    """The rerun of the safety rule is placed as the first stage was.

    Args:
        cached: Plugin host with the cache and the data placement.
    """
    sent = send(cached, CACHED)
    assert images(sent.payload) == [STEP_IMAGE, BWA]
    again = rerun(cached, sent)
    assert images(again) == [BWA]
    assert urls(again) == PLACED_URLS


def test_rerun_reads_replaced_input_where_the_first_stage_did(
    cached: PluginHost,
) -> None:
    """The rerun of a task that replaces its input at another Node reads the old one.

    The accepted first stage recorded the output, which it never wrote.

    Args:
        cached: Plugin host with the cache and the data placement.
    """
    earlier = CACHED | {"outputs": [{"url": "s3://node/r/x", "path": "/out/x"}]}
    send(cached, earlier, "t0")
    sent = send(
        cached,
        CACHED
        | {
            "inputs": [{"url": "s3://work/r/x", "path": "/in/x"}],
            "outputs": [{"url": "s3://other/r/x", "path": "/out/x"}],
        },
    )
    placed = [f"s3://node/{OWN_DIR}/r/x", f"s3://other/{OWN_DIR}/r/x"]
    assert urls(sent.payload) == placed
    assert urls(rerun(cached, sent)) == placed


DECRYPT = "decrypt" + DIGEST
SECRET: dict[str, Any] = {
    "inputs": [
        {"path": "/in/reads.fq.c4gh", "url": "s3://b/reads.fq.c4gh"},
        {"path": "/keys/alice.sec", "url": "s3://b/alice.sec"},
    ],
    "outputs": [{"path": "/out/b", "url": "s3://b/b"}],
    "executors": [{"image": BWA, "command": ["align", "/in/reads.fq.c4gh"]}],
    "resources": {"ram_gb": 1},
}


def test_hash_step_runs_before_decryption() -> None:
    """The hash step comes before the executors of `tes.data.crypt4gh`.

    The owner sees all logs but the step's, and the rerun of the safety rule
    still decrypts.
    """
    host = load(
        {
            "tes.data.crypt4gh": {"image": DECRYPT},
            "tes.cache.tasks": CACHE_CONFIG,
        }
    )
    try:
        sent = send(host, SECRET)
        decrypting = [DECRYPT, BWA, DECRYPT]
        assert images(sent.task) == decrypting
        assert images(sent.payload) == [STEP_IMAGE, *decrypting]
        assert sent.payload["executors"][1:] == sent.task["executors"]
        done = [{"exit_code": 0, "start_time": "2026-12-01T10:00:00Z"}] * 4
        assert ask(host, sent, "COMPLETE", done) == (
            "tes.cache.tasks",
            Finish(keep=((1, 2, 3),)),
        )
        # a failed decryption is the task's own failure: no rerun
        failed = [{"exit_code": 0}, {"exit_code": 1}]
        assert ask(host, sent, "EXECUTOR_ERROR", failed) == (
            "tes.cache.tasks",
            Finish(keep=((1,),)),
        )
        again = rerun(host, sent)
        assert again["executors"] == sent.task["executors"]
        assert again["volumes"] == sent.payload["volumes"]
    finally:
        host.close()


def test_hash_step_and_usage_conflict() -> None:
    """`tes.metrics.usage` can't hide its logs next to `tes.cache.tasks`.

    Both READMEs say not to combine them: proTES takes the answer of the
    cache only, which hides the hash step's log, but not those of the setup
    and summary executors. If this test fails, update the READMEs.
    """
    host = load(
        {
            "tes.metrics.usage": {"image": "collector" + DIGEST},
            "tes.cache.tasks": CACHE_CONFIG,
        }
    )
    try:
        sent = send(host, CACHED)
        assert images(sent.payload) == [
            STEP_IMAGE,
            "collector" + DIGEST,  # setup
            BWA,
            "collector" + DIGEST,  # summary
        ]
        done = [{"exit_code": 0, "start_time": "2026-12-01T10:00:00Z"}] * 4
        assert ask(host, sent, "COMPLETE", done) == (
            "tes.cache.tasks",
            Finish(keep=((1, 2, 3),)),
        )
    finally:
        host.close()


def finished(
    task_id: str,
    user_id: str,
    task: Mapping[str, Any],
    energy_kwh: float,
) -> TaskFinished:
    """Build proTES' event of a completed task, with its own class.

    Args:
        task_id: Identifier of the task.
        user_id: Owner.
        task: Task as forwarded.
        energy_kwh: Energy of the footprint.

    Returns:
        Event, with the tool as proTES derives it from tags and image.
    """
    repository = task["executors"][0]["image"].partition("@")[0]
    tool = {
        "name": repository.rsplit("/", 1)[-1],
        "repository": repository,
        "version": None,  # images with a digest have none
        "package_version": None,
        "identifiers": [
            f"https://bio.tools/{task['tags']['biotools_id']}",
            f"docker://{repository}",
        ],
    }
    return TaskFinished.create(
        task_id=task_id,
        user_id=user_id,
        acting_for=None,
        backend="https://tes.example.org",
        state="COMPLETE",
        start_time=datetime(2026, 12, 1, 12, tzinfo=UTC),
        end_time=datetime(2026, 12, 1, 13, tzinfo=UTC),
        run_seconds=3600.0,
        resources={"cpu_cores": 4, "ram_gb": 8.0},
        plugins=[],
        footprint={
            "estimate": "allocation-based",
            "parameters": {"pue": 1.0},
            "energy_kwh": energy_kwh,
            "g_co2e": energy_kwh * 100,
        },
        tool=tool,
    )


def label(plugin_id: str) -> tuple[Any, Store]:
    """Load an energy label plugin, with a store in memory.

    Args:
        plugin_id: `tes.metrics.energy-label` or its generic variant.

    Returns:
        Plugin and store.
    """
    host = PluginHost(
        PluginsConfig.model_validate(
            {"available": {plugin_id: {"config": {"min_peers": 5}}}, "pipeline": []}
        ),
        api="tes",
    )
    return host.plugins[plugin_id].instance, host.store(plugin_id)


LABELS = ("tes.metrics.energy-label", "generic.metrics.energy-label")


@pytest.mark.parametrize("plugin_id", LABELS)
def test_energy_labels_take_protes_events(plugin_id: str) -> None:
    """The energy labels grade events of proTES' own class (see `tests.protes`).

    Args:
        plugin_id: Energy label plugin.
    """
    plugin, store = label(plugin_id)
    task = {"executors": [{"image": BWA}], "tags": {"biotools_id": "bwa"}}
    for index in range(5):
        event = finished(f"t{index}", f"user{index}", task, 1.0)
        assert plugin.on_task_finished(event, store) is None
    note = plugin.on_task_finished(finished("t", "alice", task, 0.1), store)
    assert note["class"] == "https://bio.tools/bwa"
    assert note["requested_energy"]["grade"] == note["co2e"]["grade"] == "A"
    assert note["requested_energy"]["peers"] == 5


def test_placement_takes_protes_events() -> None:
    """The data placement records outputs by events of proTES' own class."""
    config = {
        "shared_work_dir": True,
        "prefix": "s3://work/",
        "nodes": {"a": {"prefix": "s3://a/"}, "b": {"prefix": "s3://b/"}},
    }
    host = load({"tes.data.placement": config})
    try:
        task = {**CACHED, "tags": {"biotools_id": "bwa"}}
        for name in ("a", "b"):
            send(
                host,
                {**task, "inputs": [], "outputs": [{"url": f"s3://{name}/x"}]},
                name,
            )
        plugin: Any = host.plugins["tes.data.placement"].instance
        # accepted first, but the only one that finished
        plugin.on_task_finished(
            finished("a", "alice", task, 1.0), host.store("tes.data.placement")
        )
        reader = {**task, "inputs": [{"url": "s3://work/x"}], "outputs": []}
        assert urls(send(host, reader, "c").payload) == ["s3://a/x"]
    finally:
        host.close()


@pytest.mark.parametrize("order", [1, -1])
def test_advice_from_usage_that_the_collector_measured(order: int) -> None:
    """`tes.advice.resources` learns from `tes.metrics.usage`, in any order.

    With proTES' own event: the executors that the collector adds are no part
    of the tool, and the usage of the wrapped one gives advice.

    Args:
        order: Order of the two plugins in the pipeline.
    """
    config: list[tuple[str, dict[str, Any]]] = [
        ("tes.advice.resources", {"min_samples": 2}),
        ("tes.metrics.usage", {"image": "collector" + DIGEST}),
    ]
    host = PluginHost(
        PluginsConfig.model_validate(
            {
                "available": {name: {"config": conf} for name, conf in config},
                "pipeline": [
                    {"id": name.split(".")[1], "plugin": name}
                    for name, _ in config[::order]
                ],
                "defaults": {"store": {"key_secret": "made up"}},
            }
        ),
        api="tes",
        store_backend=SharedStore(),
    )
    advisor = host.plugins["tes.advice.resources"].instance
    assert isinstance(advisor, Resources)
    found = []
    try:
        for task_id in ("t1", "t2", "t3"):
            payload = CACHED | {"resources": {"cpu_cores": 8, "ram_gb": 16}}
            run = host.start(make_inbound(copy.deepcopy(payload)), ALICE)
            assert len(run.request().payload["executors"]) == 3
            run.task_id = task_id
            for attempt in run.attempts([make_backend("a")]):
                attempt.succeeded(make_response(), remote_id="remote-1")
            found.append(
                next(
                    dict(execution.annotations)
                    for execution in run.executions
                    if execution.plugin == "tes.advice.resources"
                )
            )
            event = TaskFinished.create(
                task_id=task_id,
                user_id="alice",
                acting_for=None,
                backend="https://tes.example.org",
                state="COMPLETE",
                start_time=None,
                end_time=datetime.now(UTC),
                run_seconds=100.0,
                resources=payload["resources"],
                plugins=[],
                footprint=None,
                measured={
                    "source": "task",
                    "complete": True,
                    "executors": [
                        {
                            "executor": 1,
                            "checked": True,
                            "method": "cgroup2",
                            "exit_code": 0,
                            "wall_seconds": 90.0,
                            "cpu_seconds": 180.0,
                            "memory_peak_bytes": 3_000_000_000,
                            "oom_kills": 0,
                        }
                    ],
                },
            )
            advisor.on_task_finished(event, host.store("tes.advice.resources"))
    finally:
        host.close()
    few = {"advice": "none", "reason": "few_samples"}
    assert found == [
        few,
        few,
        {
            "cpu_cores": 3,
            "cpu_basis": "usage",
            "ram_gb": 4.0,
            "ram_basis": "usage",
            "advice": "given",
        },
    ]
