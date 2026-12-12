"""Tests of copy tasks (`foca_plugins.tes.cache.tasks.copy`)."""

from typing import Any

import pytest

from foca_plugins.tes.cache.tasks.copy import OutputsMismatch, copy_task, core_seconds

EARLIER = {
    "id": "t1",
    "state": "COMPLETE",
    "outputs": [
        {"url": "s3://bucket/run-1/b", "path": "/out/b", "type": "FILE"},
        {"url": "s3://bucket/run-1/d", "path": "/out/d", "type": "DIRECTORY"},
        {"path": "/out/no-url"},
        "invalid",
    ],
}


def make_task(**changes: Any) -> dict[str, Any]:
    """Build a new task, new for each use.

    Args:
        changes: Fields to replace.

    Returns:
        Task.
    """
    task: dict[str, Any] = {
        "name": "align",
        "description": "Align reads",
        "executors": [{"image": "tool:1", "command": ["tool"]}],
        "inputs": [{"url": "https://data.example.org/a", "path": "/in/a"}],
        "outputs": [
            {"url": "s3://bucket/run-2/b", "path": "/out/b"},
            {"url": "s3://bucket/run-2/d", "path": "/out/d", "type": "DIRECTORY"},
        ],
        "resources": {"cpu_cores": 8, "ram_gb": 32, "disk_gb": 100},
        "tags": {"run": "2"},
    }
    task.update(changes)
    return task


def build(task: dict[str, Any]) -> dict[str, Any]:
    """Build the copy task of a task, from `EARLIER`.

    Args:
        task: New task.

    Returns:
        Copy task.
    """
    return copy_task(
        task,
        EARLIER,
        image="busybox:1",
        command=["true"],
        cpu_cores=1,
        ram_gb=0.5,
        tags={"cache.source_task": "t1"},
    )


def test_copy_task_copies_earlier_outputs() -> None:
    """Earlier outputs become inputs at the same paths; outputs stay."""
    task = make_task()
    assert build(task) == {
        "name": "align",
        "description": "Align reads",
        "inputs": [
            {"url": "s3://bucket/run-1/b", "path": "/out/b", "type": "FILE"},
            {"url": "s3://bucket/run-1/d", "path": "/out/d", "type": "DIRECTORY"},
        ],
        "outputs": task["outputs"],
        "executors": [{"image": "busybox:1", "command": ["true"]}],
        "resources": {"cpu_cores": 1, "ram_gb": 0.5, "disk_gb": 100},
        "tags": {"run": "2", "cache.source_task": "t1"},
    }


def test_copy_task_without_optional_fields() -> None:
    """Without name, description, disk and tags, the copy has none either."""
    task = make_task(name=None, description=None, resources=None, tags=None)
    copy = build(task)
    assert "name" not in copy
    assert "description" not in copy
    assert copy["resources"] == {"cpu_cores": 1, "ram_gb": 0.5}
    assert copy["tags"] == {"cache.source_task": "t1"}


def test_copy_task_types_default() -> None:
    """Types come from the earlier output, else the new one, else FILE."""
    earlier = {"outputs": [{"url": "s3://b/x", "path": "/x"}]}
    for output, expected in (
        ({"url": "s3://c/x", "path": "/x"}, "FILE"),
        ({"url": "s3://c/x", "path": "/x", "type": "DIRECTORY"}, "DIRECTORY"),
    ):
        copy = copy_task(
            make_task(outputs=[output]),
            earlier,
            image="i",
            command=["true"],
            cpu_cores=1,
            ram_gb=1,
            tags={},
        )
        assert copy["inputs"][0]["type"] == expected


@pytest.mark.parametrize(
    "outputs",
    [
        [{"url": "s3://bucket/x", "path": "/out/other"}],
        [{"url": "s3://bucket/x", "path": "/out/no-url"}],
        [{"url": "s3://bucket/x"}],
        ["invalid"],
        "invalid",
    ],
)
def test_copy_task_needs_all_outputs(outputs: Any) -> None:
    """New outputs without path or without earlier output with URL mismatch.

    Args:
        outputs: Outputs of the new task.
    """
    with pytest.raises(OutputsMismatch):
        build(make_task(outputs=outputs))


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        (
            {
                "resources": {"cpu_cores": 4},
                "logs": [
                    {
                        "start_time": "2026-12-01T10:00:00Z",
                        "end_time": "2026-12-01T10:01:00Z",
                    },
                    {"start_time": "2026-12-01T11:00:00+00:00"},
                    "invalid",
                ],
            },
            240.0,
        ),
        (
            {
                "resources": {"cpu_cores": True},
                "logs": [
                    {
                        "start_time": "2026-12-01T10:00:00Z",
                        "end_time": "2026-12-01T10:00:30Z",
                    }
                ],
            },
            30.0,
        ),
        (
            {
                "logs": [
                    {
                        "start_time": "2026-12-01T10:00:00Z",
                        "end_time": "2026-12-01T10:00:10Z",
                    }
                ]
            },
            10.0,
        ),
        ({"resources": {"cpu_cores": 0}, "logs": None}, None),
        ({"logs": [{"start_time": "2026-12-01T10:00:00", "end_time": "x"}]}, None),
        (
            {
                "logs": [
                    {
                        "start_time": "2026-12-01T10:00:10Z",
                        "end_time": "2026-12-01T10:00:00Z",
                    }
                ]
            },
            None,
        ),
        ({"logs": [{"start_time": 1, "end_time": "not a time"}]}, None),
    ],
)
def test_core_seconds(task: dict[str, Any], expected: float | None) -> None:
    """Requested cores (1 by default) times the run time of the last attempt.

    Args:
        task: Finished task.
        expected: Expected core-seconds.
    """
    assert core_seconds(task) == expected
