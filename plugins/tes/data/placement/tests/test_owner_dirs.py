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
from foca_plugins.tes.data.placement.index import (
    StorageMap,
    owner,
    owner_segment,
    unqualified,
)

PLUGIN_ID = "tes.data.placement"
LEADING = "(it starts with whitespace or a control character)"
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


def test_owner_directory_urls_are_mapped_again() -> None:
    """URLs that already hold the caller's own directory are nested again.

    Tasks name plain Node or logical URLs; the README says so.
    """
    payload = forward(harness(), make_task([f"s3://fi-work/{ALICE_DIR}/staged/a"]))
    assert urls(payload) == [f"s3://fi-work/{ALICE_DIR}/{ALICE_DIR}/staged/a"]


def test_limits_apply_with_owner_directories() -> None:
    """`max_urls` counts the URLs as before, with owner directories."""
    with pytest.raises(PipelineRejected, match="At most 1") as caught:
        harness(max_urls=1).run_forward(
            fi(), make_inbound(make_task(["s3://work/a", "s3://work/b"])), ALICE
        )
    assert caught.value.code == 422


def test_no_warning_by_default(caplog: pytest.LogCaptureFixture) -> None:
    """Owner directories (the default) log no warning.

    Args:
        caplog: Captured log records.
    """
    with caplog.at_level(logging.WARNING):
        harness()
    assert "single-tenant" not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "https://cz.example.org./work/x",
        "https://u@cz.example.org/work/x",
        "https://cz.example.org:/work/x",
        "https://cz.example.org:443/%77ork/x",
        "https://cz.example.org//work/x",
        "https://cz.example.org/./work/x",
        "s3://u@fi-work/x",
        "s3://fi-work./x",
        "s3://FI-WORK.:/x",
        "s3://work./x",
        "s3://fi-work.?x",
        "s3://u@fi-work#x",
        "https://cz.example.org/./work/x?sig=1",
        # as Python's `urllib.parse.urlsplit` reads them (removes tab, CR
        # and LF; strips leading control characters and spaces)
        "https://cz.exa\tmple.org/work/x",
        " https://cz.example.org/work/x",
        "\nhttps://cz.example.org/work/x",
        "s3://fi-\twork/x",
        "https://other.example.org/\tx",
        # ports with leading zeros, or invalid
        "https://cz.example.org:0443/work/x",
        "https://cz.example.org:44x3/work/x",
        # hosts that decode, or map (NFKC, IDNA), to a storage host
        "https://cz.example.org%2E/work/x",
        "https://\uff43\uff5a.example.org/work/x",
        "https://cz\u3002example.org/work/x",
        # backslashes, which WHATWG URL parsers read as slashes
        "https://cz.example.org\\work/x",
        "s3:\\\\fi-work\\x",
        # paths that decode to below the prefix
        "https://cz.example.org/public/../work/x",
        "https://cz.example.org/../work/x",
        "https://cz.example.org/work;x/a",
        "https://cz.example.org/%2577ork/x",
        "https://cz.example.org/%25252577ork/x",
        # a scheme followed by fewer or more than two slashes or
        # backslashes, which WHATWG URL parsers (and curl) read as `://`
        "https:cz.example.org/work/x",
        "https:/cz.example.org/work/x",
        "https:///cz.example.org/work/x",
        "http:\\cz.example.org\\work\\x",
        "http:\\\\cz.example.org/work/x",
        "HTTPS:/cz.example.org/work/x",
        "s3:fi-work/x",
        "s3:/fi-work/x",
        "s3:\\work/x",
        # other schemes or ports at the same host
        "http://cz.example.org/work/x",
        "ftp://cz.example.org:21/work/x",
        "https://cz.example.org:8443/work/x",
    ],
)
@pytest.mark.parametrize("shared", [False, True], ids=["owner-dirs", "shared"])
def test_other_spellings_of_storage_hosts_are_rejected(url: str, shared: bool) -> None:
    """Regression: URLs at a storage host must be in the form of its prefix.

    Storage clients read these spellings as URLs below the prefix, which
    would bypass the owner directories (400, inputs and outputs).

    Args:
        url: Other spelling of a URL at a Node or in the work dir.
        shared: Whether the work dir is shared.
    """
    h = harness(shared_work_dir=shared)
    for task in (make_task([url]), make_task(outputs=[url])):
        with pytest.raises(PipelineRejected, match="spelled as its prefix") as caught:
            h.run_forward(fi(), make_inbound(task), ALICE)
        assert caught.value.code == 400


@pytest.mark.parametrize("shared", [False, True], ids=["owner-dirs", "shared"])
def test_canonical_urls_elsewhere_on_a_storage_host_pass(shared: bool) -> None:
    """Plain URLs outside the prefix, on a Node's host, stay as they are.

    Also with a query or fragment (e.g., presigned URLs), as in 0.1.0.

    Args:
        shared: Whether the work dir is shared.
    """
    task = make_task(
        [
            "https://cz.example.org/public/x",
            "https://cz.example.org/public/x?X-Amz-Signature=a%2Fb",
            "https://cz.example.org/public/x#part",
            "https://cz.example.org/public/ref%20genome.fa",
            "http://cz.example.org:8080/public/x",
            "https://u@cz.example.org/public/x",
        ]
    )
    payload = forward(harness(shared_work_dir=shared), task)
    assert urls(payload) == urls(task)


@pytest.mark.parametrize(
    "url",
    [
        "https://[2001:db8:0:0:0:0:0:1]/work/x",
        "https://[2001:DB8::0001]/work/x",
        "https://3221225985/w/x",
        "https://0xc0.0.2.1/w/x",
        "https://192.0.513/w/x",
        # IPv4-mapped IPv6 addresses of an IPv4 prefix host
        "https://[::ffff:192.0.2.1]/w/x",
        "https://[::FFFF:c000:201]/w/x",
        "https:[::ffff:192.0.2.1]/w/x",
        # zone IDs of IPv6 hosts
        "https://[2001:db8::1%25eth0]/work/x",
        # a zone ID with a bare `%`, whose digits must not be decoded into
        # the address (`2001:db8::12`)
        "https://[2001:db8::1%32]/work/x",
        "https://[::ffff:192.0.2.1%25eth0]/w/x",
    ],
)
def test_other_spellings_of_ip_hosts_are_rejected(url: str) -> None:
    """Regression: IP literals are compared in their canonical form.

    Args:
        url: Other spelling of a URL at a Node whose host is an IP address.
    """
    nodes = {
        "ip6": {"prefix": "https://[2001:db8::1]/work/"},
        "ip4": {"prefix": "https://192.0.2.1/w/"},
    }
    h = harness(nodes=nodes, default_node=None)
    with pytest.raises(PipelineRejected, match="spelled as its prefix") as caught:
        h.run_forward(fi(), make_inbound(make_task([url])), ALICE)
    assert caught.value.code == 400


def test_control_characters_in_matched_urls_are_rejected() -> None:
    """Regression: control characters in paths at a prefix are unsafe."""
    for url in ("s3://fi-work/a\x01b", "s3://work/a\x7fb"):
        with pytest.raises(PipelineRejected) as caught:
            harness().run_forward(fi(), make_inbound(make_task([url])), ALICE)
        assert caught.value.code == 400


@pytest.mark.parametrize(
    "url",
    [
        "relative/x",
        "https://u@other.example.org/./x",
        "https://[::1]:8080/x",
        "https://[::1]/x",
        "https://[::1/x",
        "https://" + "\u00e4" * 64 + ".example.org/x",
        "mailto:someone@cz.example.org",
        "data:text/plain,cz.example.org/work/x",
        "https:other.example.org/work/x",
        # IPv4-mapped, of no prefix's host here
        "https://[::ffff:198.51.100.7]/w/x",
        # `file:` URLs: the third slash starts the path, not a host
        "file:///work/data/x.txt",
        "file:///fi-work/x",
        "file:/work/x",
        # opaque URLs whose scheme-specific part names a storage host
        "urn:fi-work/x",
        "urn:cz.example.org/work/x",
        "gs:fi-work/x",
    ],
)
def test_urls_elsewhere_keep_their_spelling(url: str) -> None:
    """URLs without scheme, or at other hosts, aren't checked or changed.

    Args:
        url: URL that is neither at a Node's host nor in the work dir.
    """
    assert urls(forward(harness(), make_task([url]))) == [url]


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (" https://cz.example.org/work/x SECRET", LEADING),
        ("\t s3://fi-work/x?sig=SECRET", LEADING),
        (
            "https:alice:SECRET@cz.example.org/work/x",
            "'https://cz.example.org/work/x'",
        ),
        (
            "https:/alice:SECRET@cz.example.org/work/x",
            "'https://cz.example.org/work/x'",
        ),
    ],
)
def test_rejections_name_urls_safely(url: str, shown: str) -> None:
    """Regression: rejections name URLs without leading spaces or credentials.

    The message used to show `Input URL ''` for a leading space, as the
    redacted URL is cut at its first whitespace (which keeps what follows
    out of failure records); spellings without `//` kept their user
    information.

    Args:
        url: Rejected URL.
        shown: URL as the message names it.
    """
    with pytest.raises(PipelineRejected) as caught:
        harness().run_forward(fi(), make_inbound(make_task([url])), ALICE)
    assert caught.value.code == 400
    assert f"Input URL {shown}:" in str(caught.value)
    assert "SECRET" not in str(caught.value)


def test_too_many_urls_per_task_are_rejected_first() -> None:
    """`max_task_urls` caps all URLs of a task, before any other check.

    It bounds the cost of the spelling check, which runs on every URL; a
    task over the cap is refused (422) even if one of its URLs is unsafe.
    """
    h = harness(max_task_urls=2)
    many = make_task(["https://other.example.org/a", "s3://work/../b"], ["x://c"])
    for task in (many, make_task(outputs=["x://a", "x://b", "x://c"])):
        with pytest.raises(
            PipelineRejected, match="At most 2 input and output URLs"
        ) as caught:
            h.run_forward(fi(), make_inbound(task), ALICE)
        assert caught.value.code == 422
    task = make_task(["https://other.example.org/a"], ["s3://fi-work/b"])
    assert urls(forward(h, task), "outputs") == [f"s3://fi-work/{ALICE_DIR}/b"]


def test_url_cap_comes_before_the_window_check() -> None:
    """A task over `max_task_urls` gets its 422, also if the settings fail.

    `budget_window` longer than the store's `max_ttl` fails every task
    with a plugin error, but only after the cap.
    """
    h = harness(max_task_urls=1, budget_window=10**9)
    task = make_task(["x://a", "x://b"])
    with pytest.raises(PipelineRejected, match="At most 1 input") as caught:
        h.run_forward(fi(), make_inbound(task), ALICE)
    assert caught.value.code == 422


def central() -> PluginHarness:
    """Create a harness with a central Node and owner-qualified URLs.

    The central Node's prefix is the logical prefix, and it is the
    `default_node`: the pattern of engines that use their work dir directly.

    Returns:
        Harness.
    """
    nodes = {"central": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi-work/"}}
    return harness(nodes=nodes, default_node="central", owner_qualified_urls=True)


def test_owner_qualified_urls_are_off_by_default() -> None:
    """Without the setting, URLs with the owner's directory are nested."""
    assert PlacementConfig.model_validate(CONFIG).owner_qualified_urls is False


def test_owner_qualified_urls_need_owner_directories() -> None:
    """The setting has no meaning with a shared work dir, so it's refused."""
    with pytest.raises(ValueError, match="shared_work_dir"):
        PlacementConfig.model_validate(
            CONFIG | {"shared_work_dir": True, "owner_qualified_urls": True}
        )


def test_owner_qualified_urls_arent_mapped_again() -> None:
    """URLs that name the caller's own directory keep it, once."""
    h = harness(owner_qualified_urls=True)
    task = make_task(
        [f"s3://fi-work/{ALICE_DIR}/staged/a", "s3://fi-work/staged/b"],
        [f"s3://fi-work/{ALICE_DIR}/run/out.txt", "s3://fi-work/run/plain.txt"],
    )
    payload = forward(h, task)
    assert urls(payload) == [
        f"s3://fi-work/{ALICE_DIR}/staged/a",
        f"s3://fi-work/{ALICE_DIR}/staged/b",
    ]
    assert urls(payload, "outputs") == [
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/plain.txt",
    ]
    assert h.executions[-1].annotations["owner_qualified_urls"] == 2


def test_owner_qualified_logical_inputs_use_the_index() -> None:
    """Qualified and plain logical URLs share one index entry per path."""
    h = harness(owner_qualified_urls=True)
    submit(h, make_task(outputs=[f"s3://fi-work/{ALICE_DIR}/run/out.txt"]))
    submit(h, make_task(outputs=["s3://fi-work/run/dir/"]))
    payload = forward(
        h,
        make_task(
            [
                f"s3://work/{ALICE_DIR}/run/out.txt",
                "s3://work/run/out.txt",
                f"s3://work/{ALICE_DIR}/run/dir/a",
                f"s3://work/{ALICE_DIR}/new",
            ]
        ),
    )
    assert urls(payload) == [
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/dir/a",
        f"https://cz.example.org/work/{ALICE_DIR}/new",
    ]
    assert h.executions[-1].annotations["inputs_from_index"] == 3


def test_owner_qualified_urls_at_a_central_node() -> None:
    """An engine whose work dir is the owner's directory finds its files.

    It stages inputs and reads outputs at `s3://work/<owner>/` itself; the
    gateway forwards those URLs as they are, and records the outputs.
    """
    h = central()
    staged = f"s3://work/{ALICE_DIR}/run/1/in.txt"
    out = f"s3://work/{ALICE_DIR}/run/1/out.txt"
    task = make_task([staged], [out])
    payload = forward(h, task)
    assert urls(payload) == [staged]
    assert urls(payload, "outputs") == [out]
    submit(h, task)
    # the plain logical URL by the index; the qualified one at the Node
    assert urls(forward(h, make_task([out, "s3://work/run/1/out.txt"]))) == [out, out]
    assert h.executions[-1].annotations["inputs_from_index"] == 1


def test_owner_qualified_root_of_the_owners_dir() -> None:
    """The owner's directory itself, with or without `/`, is its root."""
    h = central()
    payload = forward(
        h,
        make_task(
            [f"s3://work/{ALICE_DIR}", f"s3://fi-work/{ALICE_DIR}/"],
            [f"s3://work/{ALICE_DIR}/"],
        ),
    )
    assert urls(payload) == [f"s3://work/{ALICE_DIR}/", f"s3://fi-work/{ALICE_DIR}/"]
    assert urls(payload, "outputs") == [f"s3://work/{ALICE_DIR}/"]


def test_owner_qualified_urls_cant_name_other_owners() -> None:
    """Regression: another owner's directory stays below the caller's own."""
    h = central()
    submit(h, make_task(outputs=[f"s3://work/{ALICE_DIR}/run/out.txt"]))
    alice_urls = [
        f"s3://work/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{ALICE_DIR}/run/out.txt",
        f"s3://work/{ALICE_DIR.upper()}/run/out.txt",
        f"s3://work/{ALICE_DIR[:-1]}/run/out.txt",
        f"s3://work/{ALICE_DIR}x/run/out.txt",
    ]
    payload = forward(h, make_task(alice_urls, alice_urls[:2]), BOB)
    assert urls(payload) == [
        f"s3://work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
        f"s3://work/{BOB_DIR}/{ALICE_DIR.upper()}/run/out.txt",
        f"s3://work/{BOB_DIR}/{ALICE_DIR[:-1]}/run/out.txt",
        f"s3://work/{BOB_DIR}/{ALICE_DIR}x/run/out.txt",
    ]
    assert urls(payload, "outputs") == [
        f"s3://work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
        f"s3://fi-work/{BOB_DIR}/{ALICE_DIR}/run/out.txt",
    ]
    assert all(
        not url.startswith((f"s3://work/{ALICE_DIR}", f"s3://fi-work/{ALICE_DIR}"))
        for url in urls(payload) + urls(payload, "outputs")
    )
    assert "owner_qualified_urls" not in h.executions[-1].annotations


def test_owner_qualified_urls_strip_one_directory_only() -> None:
    """A path that repeats the directory keeps the inner copy."""
    payload = forward(central(), make_task([f"s3://fi-work/{ALICE_DIR}/{ALICE_DIR}/a"]))
    assert urls(payload) == [f"s3://fi-work/{ALICE_DIR}/{ALICE_DIR}/a"]


def test_owner_qualified_urls_of_acting_clients() -> None:
    """A service client acting for a user has the directory of that pair."""
    acting = Principal(
        subject="wes", subject_type="client", issuer=ISSUER, acting_for="alice"
    )
    own = segment(acting)
    payload = forward(
        central(),
        make_task([f"s3://work/{own}/a", f"s3://work/{ALICE_DIR}/a"]),
        acting,
    )
    assert urls(payload) == [f"s3://work/{own}/a", f"s3://work/{own}/{ALICE_DIR}/a"]


def test_owner_qualified_urls_still_need_an_owner() -> None:
    """Tasks without an owner are refused as before (403)."""
    with pytest.raises(PipelineRejected) as caught:
        central().run_forward(
            fi(), make_inbound(make_task([f"s3://work/{ALICE_DIR}/a"])), Principal()
        )
    assert caught.value.code == 403


@pytest.mark.parametrize(
    ("path", "plain"),
    [
        (ALICE_DIR, ""),
        (f"{ALICE_DIR}/", ""),
        (f"{ALICE_DIR}/run/a", "run/a"),
        (f"{ALICE_DIR}/{ALICE_DIR}/a", f"{ALICE_DIR}/a"),
        (f"{ALICE_DIR}x/a", None),
        (f"{ALICE_DIR.upper()}/a", None),
        (f"{BOB_DIR}/a", None),
        (f"run/{ALICE_DIR}/a", None),
        ("", None),
    ],
)
def test_unqualified(path: str, plain: str | None) -> None:
    """Only the caller's directory, as the first segment, is taken off.

    Args:
        path: Path below a prefix.
        plain: Expected path without the directory, if any.
    """
    assert unqualified(path, ALICE_DIR) == plain


def test_plain_urls_with_owner_qualified_urls() -> None:
    """With the setting, plain URLs map as before, without the annotation."""
    h = harness(owner_qualified_urls=True)
    payload = forward(h, make_task(["s3://fi-work/a"], ["s3://fi-work/b"]))
    assert urls(payload) == [f"s3://fi-work/{ALICE_DIR}/a"]
    assert urls(payload, "outputs") == [f"s3://fi-work/{ALICE_DIR}/b"]
    assert "owner_qualified_urls" not in h.executions[-1].annotations


def test_owner_qualified_inputs_at_a_central_node_skip_the_index() -> None:
    """Regression: files the engine staged at the central Node are read there.

    An index entry of an enclosing directory at another Node doesn't
    redirect a URL that names the caller's directory at the central Node;
    plain logical URLs still resolve by the index.
    """
    h = central()
    submit(h, make_task(outputs=[f"s3://fi-work/{ALICE_DIR}/run/1/"]))
    staged = f"s3://work/{ALICE_DIR}/run/1/staged.txt"
    payload = forward(h, make_task([staged, "s3://work/run/1/staged.txt"]))
    assert urls(payload) == [staged, f"s3://fi-work/{ALICE_DIR}/run/1/staged.txt"]
    assert h.executions[-1].annotations["inputs_from_index"] == 1


def test_owner_qualified_root_with_slash_is_a_directory() -> None:
    """The owner's directory as an output with `/` covers the paths below."""
    h = harness(owner_qualified_urls=True)
    submit(h, make_task(outputs=[f"s3://fi-work/{ALICE_DIR}/"]))
    assert urls(forward(h, make_task(["s3://work/x/y"]))) == [
        f"s3://fi-work/{ALICE_DIR}/x/y"
    ]


def test_identity_node() -> None:
    """The Node whose prefix is the logical prefix, if any."""
    nodes = {"central": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi-work/"}}
    config = PlacementConfig.model_validate(
        CONFIG | {"nodes": nodes, "default_node": "central"}
    )
    assert StorageMap.from_config(config).identity_node == "central"
    config = PlacementConfig.model_validate(CONFIG)
    assert StorageMap.from_config(config).identity_node is None


def test_owner_qualified_inputs_at_a_central_node_are_annotated() -> None:
    """Inputs read in place at the central Node count as at another Node."""
    h = central()
    forward(h, make_task([f"s3://work/{ALICE_DIR}/a", f"s3://work/{ALICE_DIR}/b"]))
    assert h.executions[-1].annotations == {
        "owner_qualified_urls": 2,
        "inputs_from_index": 0,
        "inputs_at_default_node": 0,
        "inputs_at_other_nodes": 2,
    }
    backend = make_backend("central", labels={"node": "central"})
    outbound = h.run_forward(
        backend, make_inbound(make_task([f"s3://work/{ALICE_DIR}/a"])), ALICE
    )
    assert outbound is not None
    assert h.executions[-1].annotations["inputs_at_other_nodes"] == 0


def test_owner_qualified_inputs_at_a_central_node_need_no_lookups() -> None:
    """Inputs read in place count as inputs at a Node, not to `max_urls`.

    `max_urls` bounds the index lookups, which these inputs don't need;
    `max_task_urls` still bounds them.
    """
    task = make_task([f"s3://work/{ALICE_DIR}/a", f"s3://work/{ALICE_DIR}/b"])
    nodes = {"central": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi-work/"}}
    h = harness(
        nodes=nodes, default_node="central", owner_qualified_urls=True, max_urls=1
    )
    assert len(urls(forward(h, task))) == 2
    h = harness(
        nodes=nodes, default_node="central", owner_qualified_urls=True, max_task_urls=1
    )
    with pytest.raises(PipelineRejected, match="At most 1 input") as caught:
        h.run_forward(fi(), make_inbound(task), ALICE)
    assert caught.value.code == 422
