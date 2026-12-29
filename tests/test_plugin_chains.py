"""Tests of plugins of this repository that change the same tasks together.

Plugins are tested one at a time in their own environments (CI installs one
plugin per job); these tests need several, so they run with the tests of the
scripts, which install all packages. They document how the plugins combine
in one pipeline and across chained gateways.
"""

from collections.abc import Iterator, Mapping
import copy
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
from foca.plugins.testing import (
    make_backend,
    make_inbound,
    make_principal,
    make_response,
)
import pytest

from foca_plugins.tes.data.crypt4gh import Crypt4gh, Crypt4ghConfig
from foca_plugins.tes.metrics.usage import Usage, UsageConfig
from tests.protes.event import TaskFinished
from tests.protes.stage import FIRST, NextStage, StageFinished, parse_answer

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
PLACED_URLS = [f"s3://node/{OWN_DIR}/r/a", f"s3://node/{OWN_DIR}/r/b"]
"""URLs of `CACHED` as `tes.data.placement` changes them."""


@pytest.fixture(params=["cache first", "placement first"])
def cached(request: pytest.FixtureRequest) -> Iterator[PluginHost]:
    """Load `tes.cache.tasks` and `tes.data.placement`, in both orders.

    Args:
        request: Fixture request, with the order.

    Yields:
        Plugin host whose pipeline runs both.
    """
    config: dict[str, Any] = {
        "tes.cache.tasks": {"step_image": STEP_IMAGE, "backends": {"a": {}}},
        "tes.data.placement": {
            "prefix": "s3://work/",
            "nodes": {"node": {"prefix": "s3://node/"}},
        },
    }
    order = list(config) if request.param == "cache first" else list(config)[::-1]
    host = PluginHost(
        PluginsConfig.model_validate(
            {
                "available": {name: {"config": conf} for name, conf in config.items()},
                "pipeline": [
                    {"id": name.split(".")[1], "plugin": name} for name in order
                ],
            }
        ),
        api="tes",
    )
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
    images = [[item["image"] for item in task["executors"]] for task in sent]
    assert images == [[STEP_IMAGE, BWA], [BWA]]
    assert [urls(task) for task in sent] == [PLACED_URLS, PLACED_URLS]


def test_rerun_without_hash_step_keeps_placement(cached: PluginHost) -> None:
    """The rerun of the safety rule is placed as the first stage was.

    With proTES' own event and check of the answer, and FOCA's `forward` phase
    of later stages, from a stored snapshot, as proTES runs it.

    Args:
        cached: Plugin host with the cache and the data placement.
    """
    backend = make_backend("a")
    run = cached.start(make_inbound(copy.deepcopy(CACHED)), ALICE, request_id="t1")
    run.task_id = "t1"
    run.request()
    for attempt in run.attempts([backend]):
        first = copy.deepcopy(attempt.outbound.payload)
        attempt.succeeded(make_response(), remote_id="remote-1")
    assert [item["image"] for item in first["executors"]] == [STEP_IMAGE, BWA]
    snapshot = run.forward_snapshot().model_dump_json()
    remote = {"state": "SYSTEM_ERROR", "executors": first["executors"], "logs": []}
    event = StageFinished(
        task_id="t1",
        user_id="alice",
        acting_for=None,
        backend=backend.url,
        stage=FIRST,
        number=0,
        task=CACHED,
        remote=remote,
        full=True,
        plugins=("tes.cache.tasks", "tes.data.placement"),
    )
    cache: Any = cached.plugins["tes.cache.tasks"].instance
    answer = cache.on_stage_finished(event, cached.store("tes.cache.tasks"))
    stage = parse_answer(answer, event.remote)
    assert stage == NextStage(name="normal", task=CACHED)
    outbound = cached.forward_stage(
        ForwardSnapshot.model_validate_json(snapshot),
        backend,
        stage.task,
        StageInfo(name=stage.name, number=1),
    )
    assert [item["image"] for item in outbound.payload["executors"]] == [BWA]
    assert urls(outbound.payload) == PLACED_URLS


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
