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

from foca.plugins import Context, Principal, Rejected, Store
from foca.plugins.base import EmptyModel
from foca.plugins.config import PluginsConfig
from foca.plugins.engine import PluginHost
from foca.plugins.testing import (
    FakeHttp,
    make_backend,
    make_inbound,
    make_principal,
    make_response,
)
import pytest

from foca_plugins.tes.data.crypt4gh import Crypt4gh, Crypt4ghConfig
from foca_plugins.tes.metrics.usage import Usage, UsageConfig
from tests.protes.event import TaskFinished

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


GATEWAY = "https://gw.example.org/ga4gh/tes/v1"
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
COPY_IMAGE = "docker.io/library/busybox" + DIGEST


class Gateway:
    """Gateway with `tes.cache.tasks`, and others, in one pipeline.

    Attributes:
        http: Fake HTTP client, which serves the earlier tasks.
        host: Plugin host.
    """

    def __init__(
        self, location: str, placement: Mapping[str, Any] | None = None
    ) -> None:
        """Load the plugins through their entry points.

        Args:
            location: `lineage_locations` of the cache.
            placement: Settings of `tes.data.placement`; without, it's off.
        """
        config: dict[str, Any] = {
            "tes.cache.tasks": {
                "gateway_url": GATEWAY,
                "copy_image": COPY_IMAGE,
                "immutable_urls": [r"https://data\.example\.org/.*"],
                "lineage_locations": [location],
            }
        }
        if placement is not None:
            config["tes.data.placement"] = placement
        self.http = FakeHttp()
        self.host = PluginHost(
            PluginsConfig.model_validate(
                {
                    "available": {
                        name: {"config": conf} for name, conf in config.items()
                    },
                    "pipeline": [
                        {"id": f"step-{index}", "plugin": name}
                        for index, name in enumerate(config)
                    ],
                }
            ),
            api="tes",
            http_client=self.http.client,
        )

    def submit(
        self, task_id: str, output: str, command: str = "align"
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Submit a task of alice, which its backend completes.

        Args:
            task_id: Identifier that the gateway gives the task.
            output: Output URL.
            command: Command.

        Returns:
            The task as forwarded to the backend, and the cache's annotations
            of the `request` phase.
        """
        payload = {
            "executors": [{"image": BWA, "command": [command]}],
            "inputs": [{"url": "https://data.example.org/a", "path": "/in/a"}],
            "outputs": [{"url": output, "path": "/out/b"}],
            "tags": {"biotools_id": "bwa"},
        }
        self.http.add(
            "GET",
            f"{GATEWAY}/tasks/{task_id}?view=BASIC",
            json={**payload, "id": task_id, "state": "COMPLETE"},
        )
        run = self.host.start(
            make_inbound(copy.deepcopy(payload)), ALICE, request_id=task_id
        )
        run.request()
        for attempt in run.attempts([make_backend("a")]):
            forwarded = copy.deepcopy(attempt.outbound.payload)
            attempt.succeeded(
                make_response(client_payload={"id": task_id}), remote_id=task_id
            )
            break
        return forwarded, dict(run.executions[0].annotations)


PLACEMENT = {
    "prefix": "s3://work/",
    "nodes": {"node": {"prefix": "s3://node/"}},
    "owner_qualified_urls": True,
}


@pytest.fixture
def gateways() -> Iterator[list[Gateway]]:
    """Collect gateways, to close them after the test.

    Yields:
        List to add gateways to.
    """
    created: list[Gateway] = []
    yield created
    for item in created:
        item.host.close()


def test_cache_misses_overwrites_by_owner_qualified_urls(
    gateways: list[Gateway],
) -> None:
    """A known limit: the cache takes two URLs of one object for two objects.

    So `lineage_locations` must not cover a Node's prefix while
    `owner_qualified_urls` is on (see the READMEs of both plugins).

    Args:
        gateways: Gateways to close.
    """
    gateways.append(gateway_ := Gateway("s3://node", PLACEMENT))
    first, _ = gateway_.submit("t1", "s3://node/r/b")
    second, _ = gateway_.submit("t2", f"s3://node/{OWN_DIR}/r/b", "other")
    # one object: the second task overwrites the first one's output
    assert first["outputs"] == second["outputs"]
    assert first["outputs"][0]["url"] == f"s3://node/{OWN_DIR}/r/b"
    _, annotations = gateway_.submit("t3", "s3://node/new/b")
    assert annotations["cache"] == "hit"


def test_cache_sees_overwrites_by_the_same_url(gateways: list[Gateway]) -> None:
    """Overwrites of a Node's object by the same URL are seen.

    Args:
        gateways: Gateways to close.
    """
    gateways.append(gateway_ := Gateway("s3://node", PLACEMENT))
    gateway_.submit("t1", "s3://node/r/b")
    gateway_.submit("t2", "s3://node/r/b", "other")
    _, annotations = gateway_.submit("t3", "s3://node/new/b")
    assert annotations["cache"] == "miss"
    assert annotations["reason"] == "stale_outputs"


def test_cache_reuses_only_outside_the_nodes(gateways: list[Gateway]) -> None:
    """With locations outside the Nodes, as documented, only those are reused.

    Args:
        gateways: Gateways to close.
    """
    gateways.append(gateway_ := Gateway("s3://results", PLACEMENT))
    gateway_.submit("t1", "s3://node/r/b")
    _, annotations = gateway_.submit("t2", "s3://results/r/b")
    assert annotations["cache"] == "miss"
    assert annotations["reason"] == "unverifiable"
    forwarded, annotations = gateway_.submit("t3", "s3://node/new/b")
    assert annotations["cache"] == "hit"
    assert forwarded["inputs"][0]["url"] == "s3://results/r/b"
    assert forwarded["outputs"][0]["url"] == f"s3://node/{OWN_DIR}/new/b"


def finished(
    task_id: str,
    user_id: str,
    task: Mapping[str, Any],
    energy_kwh: float,
    trusted: tuple[str, ...] = ("quay.io/biocontainers/", "docker.io/library/"),
) -> TaskFinished:
    """Build proTES' event of a completed task, with its own class.

    Args:
        task_id: Identifier of the task.
        user_id: Owner.
        task: Task as forwarded.
        energy_kwh: Energy of the footprint.
        trusted: Trusted namespaces (`custom.accounting.reports.images`).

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
        plugins=["tes.cache.tasks"],
        footprint={
            "estimate": "allocation-based",
            "parameters": {"pue": 1.0},
            "energy_kwh": energy_kwh,
            "g_co2e": energy_kwh * 100,
        },
        tool=tool if repository.startswith(trusted) else None,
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


@pytest.mark.parametrize("plugin_id", LABELS)
def test_energy_labels_count_copy_tasks_of_the_cache(
    plugin_id: str, gateways: list[Gateway]
) -> None:
    """A known limit: copies keep the tool tags and count as runs of the tool.

    Unless `copy_image` is outside the trusted namespaces: then proTES'
    events have no tool, and copies are neither graded nor peers.

    Args:
        plugin_id: Energy label plugin.
        gateways: Gateways to close.
    """
    gateways.append(gateway_ := Gateway("s3://results"))
    real, _ = gateway_.submit("t1", "s3://results/1/b")
    copied, annotations = gateway_.submit("t2", "s3://results/2/b")
    assert annotations["cache"] == "hit"
    assert copied["executors"][0]["image"] == COPY_IMAGE
    assert copied["tags"]["biotools_id"] == real["tags"]["biotools_id"]

    plugin, store = label(plugin_id)
    for index in range(5):
        event = finished(f"c{index}", f"user{index}", copied, 0.001)
        plugin.on_task_finished(event, store)
    note = plugin.on_task_finished(finished("t", "alice", real, 1.0), store)
    assert note["requested_energy"]["grade"] == "G"

    plugin, store = label(plugin_id)
    trusted = ("quay.io/biocontainers/",)
    for index in range(5):
        event = finished(f"c{index}", f"user{index}", copied, 0.001, trusted)
        assert plugin.on_task_finished(event, store) is None
    event = finished("t", "alice", real, 1.0, trusted)
    assert plugin.on_task_finished(event, store) is None
