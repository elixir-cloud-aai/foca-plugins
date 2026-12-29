"""Tests of the gateway's side of the hash step (`step`)."""

import json
from typing import Any

import pytest

from foca_plugins.tes.cache.tasks import hashstep
from foca_plugins.tes.cache.tasks.step import (
    BASE_BYTES,
    COMMAND,
    REQUEST_PATH,
    STEP_VERSION,
    add_step,
    all_logs,
    find_line,
    keep_logs,
    looks_stepped,
    max_entries,
    run_seconds,
    user_started,
)

HASH = "ab" * 32


def remote(
    *executor_logs: dict[str, Any], state: str = "COMPLETE", logs: Any = None
) -> dict[str, Any]:
    """Build a finished remote task.

    Args:
        executor_logs: Executor logs of its one task log.
        state: State.
        logs: Task logs instead of one with `executor_logs`.

    Returns:
        Remote task.
    """
    if logs is None:
        logs = [{"logs": list(executor_logs)}]
    return {"id": "r1", "state": state, "logs": logs}


def test_max_entries_small_and_default_ram() -> None:
    """`max_entries` follows the task's RAM, up to the step's ceiling."""
    # 0.1 GB, half of it for the step: about 12000 entries of 1.5 KiB
    assert max_entries(0.1, 0.5, 1536) == (50_000_000 - BASE_BYTES) // 1536
    # a default of TES services and engines, 4 GB: about 1.3 million
    # entries would fit, more than the step accepts
    assert max_entries(4, 0.5, 1536) == hashstep.MAX_ENTRIES
    assert max_entries(1, 0.5, 1536) == (500_000_000 - BASE_BYTES) // 1536
    # absurd, but finite: too large for a float once in bytes
    assert max_entries(1e308, 0.5, 1536) == hashstep.MAX_ENTRIES
    # nothing fits beside the interpreter
    assert max_entries(0.05, 0.5, 1536) == 0
    assert max_entries(0, 0.5, 1536) == 0


def test_add_step() -> None:
    """The step becomes the first executor, its request an inline input."""
    task: dict[str, Any] = {
        "executors": [{"image": "tool", "command": ["x"]}],
        "inputs": [{"url": "https://x.org/a", "path": "/in/a"}],
    }
    add_step(
        task,
        image="step@sha256:" + "0" * 64,
        nonce="n1",
        max_bytes=10,
        entries=20,
        inputs=[("/in/a", "FILE")],
    )
    assert task["executors"][0] == {
        "image": "step@sha256:" + "0" * 64,
        "command": list(COMMAND),
    }
    assert task["executors"][1] == {"image": "tool", "command": ["x"]}
    request = task["inputs"][-1]
    assert request["path"] == REQUEST_PATH
    assert request["type"] == "FILE"
    parsed = hashstep.parse_request(json.loads(request["content"]))
    assert parsed == hashstep.Request(
        nonce="n1", max_bytes=10, max_entries=20, inputs=(("/in/a", "FILE"),)
    )
    # tasks without inputs get the list
    bare: dict[str, Any] = {"executors": [{"image": "tool", "command": ["x"]}]}
    add_step(bare, image="s", nonce="n", max_bytes=1, entries=1, inputs=[])
    assert bare["inputs"][0]["path"] == REQUEST_PATH


def test_find_line() -> None:
    """The step's line is searched in its log, with the nonce checked."""
    line = f"TESCACHE1 n1 in={HASH} stop=0"
    mixed = {"stdout": f"warning: x\n{line}\r\nmore\n"}
    assert find_line(remote(mixed, {"stdout": "user"}), "n1") == ("in", HASH)
    assert find_line(remote({"stderr": line}), "n1") == ("in", HASH)
    skip = {"stdout": "TESCACHE1 n1 skip=size\n"}
    assert find_line(remote(skip), "n1") == ("skip", "size")


@pytest.mark.parametrize(
    "logs",
    [
        None,
        "x",
        [],
        ["x"],
        [{"logs": []}],
        [{"logs": "x"}],
        [{"logs": ["x"]}],
        [{"logs": [{"stdout": None}]}],
        [{"logs": [{"stdout": f"TESCACHE1 other in={HASH} stop=0"}]}],
        [{"logs": [{"stdout": f"TESCACHE1 n1 in={HASH} stop=1"}]}],
        [{"logs": [{"stdout": f"TESCACHE1 n1 in={HASH[:-1]} stop=0"}]}],
        [{"logs": [{"stdout": f"x TESCACHE1 n1 in={HASH} stop=0"}]}],
        [{"logs": [{"stdout": "TESCACHE1 n1 skip=nosuchreason"}]}],
        # two lines that disagree: neither counts
        [
            {
                "logs": [
                    {
                        "stdout": f"TESCACHE1 n1 in={HASH} stop=0\n"
                        f"TESCACHE1 n1 in={'cd' * 32} stop=0"
                    }
                ]
            }
        ],
        # the line of an earlier attempt: only the last one counts
        [
            {"logs": [{"stdout": f"TESCACHE1 n1 in={HASH} stop=0"}]},
            {"logs": [{"stdout": "nothing"}]},
        ],
    ],
)
def test_no_line(logs: Any) -> None:
    """Without one valid line of the step's last run, there is none."""
    assert find_line(remote(logs=logs), "n1") is None


def test_same_line_twice() -> None:
    """A line that appears twice (e.g., standard output and error) counts."""
    line = f"TESCACHE1 n1 in={HASH} stop=0"
    assert find_line(remote({"stdout": line, "stderr": line}), "n1") == ("in", HASH)


def test_keep_logs() -> None:
    """The step's executor log is cut from each task log."""
    task = remote(
        logs=[
            {"logs": [{"stdout": "step"}, {"stdout": "user"}, {"stdout": "2"}]},
            {"logs": [{"stdout": "step"}]},
            {"logs": []},
            {},
            "x",
        ]
    )
    assert keep_logs(task) == [[1, 2], [], [], [], []]
    assert keep_logs(remote(logs="x")) == []


@pytest.mark.parametrize(
    ("executor_logs", "state", "expected"),
    [
        ([], "EXECUTOR_ERROR", False),
        ([{"exit_code": 1}], "EXECUTOR_ERROR", False),
        ([{"exit_code": 0}, {}], "EXECUTOR_ERROR", False),
        ([{"exit_code": 0}, "x"], "EXECUTOR_ERROR", False),
        ([{"exit_code": 0}, {"stdout": ""}], "SYSTEM_ERROR", False),
        ([{"exit_code": 0}, {"exit_code": 1}], "EXECUTOR_ERROR", True),
        ([{"exit_code": 0}, {"start_time": "2026-12-01T10:00:00Z"}], "X", True),
        ([{"exit_code": 0}, {"end_time": "2026-12-01T10:00:00Z"}], "X", True),
        ([{"exit_code": 0}, {"stdout": "out"}], "SYSTEM_ERROR", True),
        ([{"exit_code": 0}, {"stderr": "err"}], "SYSTEM_ERROR", True),
        ([], "COMPLETE", True),
    ],
)
def test_user_started(executor_logs: list[Any], state: str, expected: bool) -> None:
    """A log entry, exit code or time of a user's executor proves it started."""
    assert user_started(remote(*executor_logs, state=state)) is expected


def test_user_started_in_earlier_attempt() -> None:
    """Proof in any task log counts."""
    task = remote(
        logs=[{"logs": [{}, {"exit_code": 137}]}, {"logs": []}],
        state="SYSTEM_ERROR",
    )
    assert user_started(task)
    assert not user_started(remote(logs=None, state="SYSTEM_ERROR") | {"logs": 1})


def test_run_seconds() -> None:
    """The run time is that of the user's executors of the last task log."""
    task = remote(
        {"start_time": "2026-12-01T09:00:00Z", "end_time": "2026-12-01T09:00:10Z"},
        {"start_time": "2026-12-01T10:00:00Z", "end_time": "2026-12-01T10:01:00Z"},
        {
            "start_time": "2026-12-01T10:01:00.123456789+00:00",
            "end_time": "2026-12-01T10:02:30Z",
        },
    )
    assert run_seconds(task) == 150.0


@pytest.mark.parametrize(
    "executor_logs",
    [
        [],
        [{}],
        [{}, {}],
        [{}, "x"],
        [{}, {"start_time": "2026-12-01T10:00:00Z"}],
        [{}, {"start_time": "x", "end_time": "2026-12-01T10:00:00Z"}],
        [{}, {"start_time": 1, "end_time": "2026-12-01T10:00:00Z"}],
        [{}, {"start_time": "2026-12-01T10:00:00", "end_time": "2026-12-01T10:00Z"}],
        [
            {},
            {"start_time": "2026-12-01T10:00:00Z", "end_time": "2026-12-01T09:00:00Z"},
        ],
    ],
)
def test_no_run_seconds(executor_logs: list[Any]) -> None:
    """Without start and end of the user's executors, the run time is unknown."""
    assert run_seconds(remote(*executor_logs)) is None
    assert run_seconds(remote(logs=[])) is None


def test_step_version_is_the_programs() -> None:
    """The pre-key changes with the version of the step's protocol."""
    assert STEP_VERSION == hashstep.VERSION


def test_looks_stepped() -> None:
    """The step's command first, and one executor more than the owner's task."""
    step = {"image": "any", "command": tuple(COMMAND)}
    user = {"image": "tool", "command": ["x"]}
    task = {"executors": [user]}
    assert looks_stepped({"executors": (step, user)}, task) is True
    assert looks_stepped({"executors": [user, user]}, task) is False
    # the owner's own executor runs the same command
    assert looks_stepped({"executors": [step]}, {"executors": [step]}) is False
    assert looks_stepped({"executors": ["x", user]}, task) is False
    for executors in list[Any]((None, [], "x")):
        assert looks_stepped({"executors": executors}, task) is False


def test_all_logs() -> None:
    """All executor logs of each task log."""
    assert all_logs({"logs": [{"logs": [{}, {}]}, {"logs": None}]}) == [[0, 1], []]
