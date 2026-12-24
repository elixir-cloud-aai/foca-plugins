"""Tests of plugins of this repository that change the same tasks together.

Plugins are tested one at a time in their own environments (CI installs one
plugin per job); these tests need several, so they run with the tests of the
scripts, which install all packages. They document how the plugins combine
in one pipeline and across chained gateways.
"""

import copy
import time
from typing import Any

from foca.plugins import Context, Principal, Rejected
from foca.plugins.base import EmptyModel
from foca.plugins.testing import make_inbound
import pytest

from foca_plugins.tes.data.crypt4gh import Crypt4gh, Crypt4ghConfig
from foca_plugins.tes.metrics.usage import Usage, UsageConfig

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
