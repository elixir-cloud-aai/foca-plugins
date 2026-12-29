"""Tests of the wrapped-task predicate and the path rules of `tes.metrics.usage`."""

from typing import Any

import pytest

from foca_plugins.tes.metrics.usage.task import (
    PathError,
    Wrapped,
    check_paths,
    fixed_directory,
    normalize,
    overlaps,
    wrapped,
)

IMAGE = "collector@sha256:" + "a" * 64
VOLUME = "/vol/usage"
RUN = f"{VOLUME}/bin/tes-usage"


def task(*commands: list[str], volumes: Any = (VOLUME,)) -> dict[str, Any]:
    """Build a task whose executors run the given commands.

    Commands starting with `tes-usage` get the collector image.

    Args:
        commands: Commands of the executors.
        volumes: Volumes.

    Returns:
        Task.
    """
    return {
        "volumes": list(volumes),
        "executors": [
            {"image": IMAGE if cmd[:1] == ["tes-usage"] else "user", "command": cmd}
            for cmd in commands
        ],
    }


INSTALL = ["tes-usage", "install", "--dest", f"{VOLUME}/bin", "--wrapped", "1,2"]
SUMMARY = ["tes-usage", "summary", "--dir", VOLUME, "--wrapped", "1,2"]


def run(index: int) -> list[str]:
    """Build the command of a wrapped executor.

    Args:
        index: Position of the executor.

    Returns:
        Command.
    """
    return [
        RUN,
        "run",
        "--executor",
        str(index),
        "--out",
        f"{VOLUME}/{index}.json",
        "--",
        "x",
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (task(INSTALL, run(1), run(2), SUMMARY), Wrapped(0, (1, 2), 3)),
        (task(INSTALL, run(1), run(2)), Wrapped(0, (1, 2), None)),
        (task(INSTALL, run(1)), Wrapped(0, (1,), None)),
        (task(INSTALL, run(1), SUMMARY, volumes=["/d", VOLUME]), Wrapped(0, (1,), 2)),
    ],
)
def test_predicate_holds(value: dict[str, Any], expected: Wrapped) -> None:
    """Wrapped tasks give the positions of their executors.

    Args:
        value: Task.
        expected: Positions.
    """
    assert wrapped(value, image=IMAGE, volume=VOLUME) == expected


def other_image(command: list[str]) -> dict[str, Any]:
    """Build a task whose setup executor has another image.

    Args:
        command: Command of the setup executor.

    Returns:
        Task.
    """
    value = task(command, run(1))
    value["executors"][0]["image"] = "collector:latest"
    return value


@pytest.mark.parametrize(
    "value",
    [
        task(run(1), run(2)),
        task(INSTALL),
        task(INSTALL, SUMMARY),
        task(INSTALL, run(1), volumes=[]),
        task(INSTALL, run(1), volumes=[VOLUME, VOLUME]),
        task(INSTALL, run(1), volumes=["/vol/usage/"]),
        task(INSTALL, run(2)),
        task(INSTALL, run(1), ["x"]),
        task(INSTALL, run(1), run(3), SUMMARY),
        task(["tes-usage", "summary"], run(1)),
        task(INSTALL, [RUN, "run", "--executor", "1"]),
        other_image(INSTALL),
        {"executors": "x", "volumes": [VOLUME]},
        {"executors": ["x", "y"], "volumes": [VOLUME]},
        {
            "executors": [{"image": IMAGE, "command": "tes-usage install"}, {}],
            "volumes": [VOLUME],
        },
    ],
)
def test_predicate_fails(value: dict[str, Any]) -> None:
    """Tasks that the plugin didn't wrap (with these settings) don't match.

    Args:
        value: Task.
    """
    assert wrapped(value, image=IMAGE, volume=VOLUME) is None


def test_predicate_summary_with_other_image_is_wrapped_executor() -> None:
    """A last executor that only looks like a summary must be wrapped itself."""
    value = task(INSTALL, run(1), SUMMARY)
    value["executors"][2]["image"] = "user"
    assert wrapped(value, image=IMAGE, volume=VOLUME) is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [("//in/./x/../a/", "/in/a"), ("/", "/"), ("/a", "/a")],
)
def test_normalize(path: str, expected: str) -> None:
    """Paths are normalized lexically.

    Args:
        path: Path.
        expected: Normalized path.
    """
    assert normalize(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/vol/usage", True),
        ("/vol/usage/1.json", True),
        ("/vol", True),
        ("/", True),
        ("/vol/usage2", False),
        ("/data", False),
        ("/vol/x/../usage", True),
    ],
)
def test_overlaps(path: str, expected: bool) -> None:
    """The volume, paths in it and its parents overlap it.

    Args:
        path: Path.
        expected: Whether it overlaps `/vol/usage`.
    """
    assert overlaps(path, VOLUME) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [("/a/b", "/a/b"), ("/a/*.txt", "/a"), ("/*", "/"), ("/a/b?/c", "/a")],
)
def test_fixed_directory(path: str, expected: str) -> None:
    """Outputs with wildcards are restricted to the directory before them.

    Args:
        path: Output path.
        expected: Directory.
    """
    assert fixed_directory(path) == expected


def test_check_paths_skips_odd_executors() -> None:
    """Executors of the wrong shape (left to the app) aren't checked."""
    check_paths({"executors": ["odd", {"stdout": 1}, {"stderr": ""}]}, VOLUME)
    with pytest.raises(PathError, match=r"executors\[1\]\.stdout"):
        check_paths({"executors": ["odd", {"stdout": "/vol/usage/1.json"}]}, VOLUME)
