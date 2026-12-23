"""Tests of the per-owner work dirs of `tes.data.placement` (the default).

Each owner's objects are kept below a sub-prefix of its own at each Node,
named by a hash of the owner (`owner_segment()`); `shared_work_dir: true`
keeps one shared layout for all owners. The other test modules run with
`shared_work_dir: true`, so that their URLs stay readable.
"""

import hashlib
import json
import logging
import time
from typing import Any

from foca.plugins import Backend, Context, Principal
from foca.plugins.errors import PipelineRejected
from foca.plugins.testing import (
    PluginHarness,
    make_backend,
    make_inbound,
    make_outbound,
    make_response,
)
import pytest

from foca_plugins.tes.data.placement import (
    Placement,
    PlacementConfig,
    PlacementParams,
)
from foca_plugins.tes.data.placement.index import owner, owner_segment

PLUGIN_ID = "tes.data.placement"
ISSUER = "https://issuer.example.org"
CONFIG: dict[str, Any] = {
    "prefix": "s3://work/",
    "nodes": {
        "fi": {"prefix": "s3://fi-work/"},
        "cz": {"prefix": "https://cz.example.org/work/"},
    },
    "default_node": "cz",
}
ALICE = Principal(subject="alice", issuer=ISSUER)
BOB = Principal(subject="bob", issuer=ISSUER)
SERVICE = Principal(subject="wes", subject_type="client", issuer=ISSUER)


def segment(principal: Principal) -> str:
    """Get the owner's sub-prefix, as the docs say to compute it.

    Args:
        principal: Caller.

    Returns:
        First 32 hex digits of the SHA-256 of the owner as a compact JSON
        array of issuer, subject type, subject and the user acted for.
    """
    parts = [
        principal.issuer or "",
        principal.subject_type,
        principal.subject,
        principal.acting_for or "",
    ]
    encoded = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()[:32]


ALICE_DIR = segment(ALICE)
BOB_DIR = segment(BOB)


def fi() -> Backend:
    """Build a backend at the Node `fi`.

    Returns:
        Backend.
    """
    return make_backend("tesk-fi", labels={"node": "fi"})


def make_task(
    inputs: list[str] | None = None, outputs: list[str] | None = None
) -> dict[str, Any]:
    """Build a task.

    Args:
        inputs: Input URLs.
        outputs: Output URLs.

    Returns:
        Task.
    """
    return {
        "executors": [{"image": "alpine", "command": ["true"]}],
        "inputs": [
            {"url": url, "path": f"/in/{i}"} for i, url in enumerate(inputs or [])
        ],
        "outputs": [
            {"url": url, "path": f"/out/{i}"} for i, url in enumerate(outputs or [])
        ],
    }


def harness(**changes: Any) -> PluginHarness:
    """Create a harness of the plugin.

    Args:
        changes: Settings that differ from `CONFIG`.

    Returns:
        Harness.
    """
    return PluginHarness(Placement, config=CONFIG | changes, plugin_id=PLUGIN_ID)


def forward(
    h: PluginHarness, task: dict[str, Any], principal: Principal = ALICE
) -> dict[str, Any]:
    """Get the task that the backend at `fi` gets.

    Args:
        h: Harness.
        task: Task.
        principal: Caller.

    Returns:
        Task for the backend.
    """
    outbound = h.run_forward(fi(), make_inbound(task), principal)
    assert outbound is not None
    payload: dict[str, Any] = outbound.payload
    return payload


def submit(
    h: PluginHarness, task: dict[str, Any], principal: Principal = ALICE
) -> None:
    """Submit a task that the backend at `fi` accepts.

    Args:
        h: Harness.
        task: Task.
        principal: Caller.
    """
    h.run_response(make_response(), fi(), make_inbound(task), principal)


def urls(payload: dict[str, Any], name: str = "inputs") -> list[str]:
    """Get the URLs of a task's inputs or outputs.

    Args:
        payload: Task.
        name: `inputs` or `outputs`.

    Returns:
        URLs.
    """
    return [item["url"] for item in payload[name]]


def test_per_owner_is_the_default() -> None:
    """Without the setting, the work dir isn't shared."""
    assert PlacementConfig.model_validate(CONFIG).shared_work_dir is False


def test_owner_segment_is_stable() -> None:
    """The sub-prefix is a fixed function of the owner, without its subject."""
    parts = owner(ALICE)
    assert parts is not None
    assert owner_segment(parts) == ALICE_DIR
    # a fixed value: a change would hide every owner's objects
    assert owner_segment(("iss", "user", "alice", "")) == (
        "7d94d1eebea0c45921caf3868ee9eefb"
    )
    assert len(ALICE_DIR) == 32
    assert "alice" not in ALICE_DIR
    assert ALICE_DIR != BOB_DIR
    acting = Principal(
        subject="wes", subject_type="client", issuer=ISSUER, acting_for="alice"
    )
    acting_parts = owner(acting)
    assert acting_parts is not None
    assert owner_segment(acting_parts) not in (ALICE_DIR, segment(SERVICE))


def test_urls_map_into_the_owners_dir() -> None:
    """Outputs at Nodes and logical inputs go to the owner's sub-prefix."""
    h = harness()
    task = make_task(outputs=["s3://fi-work/run/out.txt", "s3://fi-work/run/dir/"])
    payload = forward(h, task)
    assert urls(payload, "outputs") == [
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/dir/",
    ]
    submit(h, task)
    payload = forward(
        h, make_task(["s3://work/run/out.txt", "s3://work/run/dir/a", "s3://work/new"])
    )
    assert urls(payload) == [
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/dir/a",
        f"https://cz.example.org/work/{ALICE_DIR}/new",
    ]


def test_inputs_at_nodes_map_into_the_owners_dir() -> None:
    """Inputs given by their physical URL at a Node are the owner's too."""
    h = harness()
    task = make_task(["s3://fi-work/run/out.txt", "s3://other/x"], ["s3://other/y"])
    payload = forward(h, task)
    assert urls(payload) == [f"s3://fi-work/{ALICE_DIR}/run/out.txt", "s3://other/x"]
    assert urls(payload, "outputs") == ["s3://other/y"]


def test_owners_cant_reach_each_others_objects() -> None:
    """Regression: one owner neither resolves nor writes another's paths."""
    h = harness()
    submit(h, make_task(outputs=["s3://fi-work/run/out.txt"]))
    # Bob's logical read of Alice's path: not in Bob's index, so the default
    # Node, in Bob's dir
    assert urls(forward(h, make_task(["s3://work/run/out.txt"]), BOB)) == [
        f"https://cz.example.org/work/{BOB_DIR}/run/out.txt"
    ]
    # Alice's physical URL, named by Bob, stays in Bob's dir
    alice_url = f"s3://fi-work/{ALICE_DIR}/run/out.txt"
    payload = forward(
        h,
        make_task(
            [alice_url, f"s3://work/{ALICE_DIR}/run/out.txt"],
            ["s3://fi-work/run/out.txt", alice_url],
        ),
        BOB,
    )
    assert urls(payload) == [
        f"s3://fi-work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
        f"https://cz.example.org/work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
    ]
    assert urls(payload, "outputs") == [
        f"s3://fi-work/{BOB_DIR}/run/out.txt",
        f"s3://fi-work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
    ]
    assert all(
        not url.startswith(f"s3://fi-work/{ALICE_DIR}/") for url in urls(payload)
    )


@pytest.mark.parametrize(
    "principal",
    [Principal(), SERVICE],
    ids=["unidentified", "client-without-user"],
)
@pytest.mark.parametrize(
    "task",
    [
        make_task(["s3://work/a"]),
        make_task(["s3://fi-work/a"]),
        make_task(outputs=["s3://fi-work/a"]),
    ],
    ids=["logical-input", "input-at-node", "output-at-node"],
)
def test_tasks_without_owner_are_refused(
    principal: Principal, task: dict[str, Any]
) -> None:
    """Without an owner, tasks that use the work dir are refused (403).

    Args:
        principal: Caller without an owner.
        task: Task with a URL in the work dir or at a Node.
    """
    with pytest.raises(PipelineRejected) as caught:
        harness().run_forward(fi(), make_inbound(task), principal)
    assert caught.value.code == 403
    assert "owner" in str(caught.value)


def test_tasks_without_owner_and_work_dir_pass() -> None:
    """Tasks that don't use the work dir need no owner."""
    payload = forward(harness(), make_task(["s3://other/a"]), Principal())
    assert urls(payload) == ["s3://other/a"]


def test_unattributed_clients_get_a_dir_if_allowed() -> None:
    """With `index_unattributed_clients`, a client is one owner."""
    payload = forward(
        harness(index_unattributed_clients=True), make_task(["s3://fi-work/a"]), SERVICE
    )
    assert urls(payload) == [f"s3://fi-work/{segment(SERVICE)}/a"]


def test_identity_node_maps_into_the_owners_dir() -> None:
    """A Node whose prefix is the logical prefix maps to its owners' dirs."""
    nodes = {"central": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi-work/"}}
    h = harness(nodes=nodes, default_node="central")
    payload = forward(h, make_task(["s3://work/staged/a"], ["s3://work/run/b"]))
    assert urls(payload) == [f"s3://work/{ALICE_DIR}/staged/a"]
    assert urls(payload, "outputs") == [f"s3://work/{ALICE_DIR}/run/b"]


def test_without_store_logical_inputs_go_to_the_owners_dir() -> None:
    """Without plugin store, the default Node is still per owner."""
    plugin = Placement(PLUGIN_ID, PlacementConfig.model_validate(CONFIG))
    ctx = Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=BOB,
        params=PlacementParams(),
        original={},
        deadline=time.monotonic() + 10,
        state={},
        request_id="r1",
        store=None,
    )
    outbound = make_outbound(make_task(["s3://work/a"]), backend=fi())
    plugin.on_forward(outbound, ctx)
    assert urls(outbound.payload) == [f"https://cz.example.org/work/{BOB_DIR}/a"]


def test_shared_work_dir_keeps_the_shared_layout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`shared_work_dir: true` keeps one layout for all, with a warning.

    Args:
        caplog: Captured log records.
    """
    with caplog.at_level(logging.WARNING):
        h = harness(shared_work_dir=True)
        submit(h, make_task(outputs=["s3://fi-work/run/out.txt"]))
    assert "single-tenant" in caplog.text
    assert urls(forward(h, make_task(["s3://work/run/out.txt"]))) == [
        "s3://fi-work/run/out.txt"
    ]
    # no owner: the default Node, as before
    assert urls(forward(h, make_task(["s3://work/a"]), Principal())) == [
        "https://cz.example.org/work/a"
    ]
