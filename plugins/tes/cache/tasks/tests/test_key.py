"""Tests of the cache keys of tasks (`foca_plugins.tes.cache.tasks.key`)."""

from collections.abc import Mapping
from typing import Any

import pytest

from foca_plugins.tes.cache.tasks.key import (
    NotCacheable,
    Output,
    canonical_hash,
    check_image,
    content_identity,
    parse_outputs,
    task_key,
)


def by_url(item: Mapping[str, Any]) -> str:
    """Identify inputs by their URL or content (for tests).

    Args:
        item: Input.

    Returns:
        Identity.
    """
    return str(item.get("url") or item.get("content"))


def make_task(**changes: Any) -> dict[str, Any]:
    """Build a cacheable task, new for each use.

    Args:
        changes: Fields to replace.

    Returns:
        Task.
    """
    task: dict[str, Any] = {
        "name": "align",
        "executors": [
            {
                "image": "quay.io/org/tool:1.2",
                "command": ["tool", "/in/a", "/out/b"],
                "workdir": "/work",
                "env": {"A": "1"},
            }
        ],
        "inputs": [
            {"url": "https://data.example.org/a", "path": "/in/a"},
            {"content": "x", "path": "/in/c"},
        ],
        "outputs": [{"url": "s3://bucket/run-1/b", "path": "/out/b"}],
        "resources": {"cpu_cores": 4},
        "tags": {"run": "1"},
    }
    task.update(changes)
    return task


def key(task: Mapping[str, Any], **kwargs: Any) -> str:
    """Compute the key of a task with identities by URL.

    Args:
        task: Task.
        kwargs: Further arguments of `task_key()`.

    Returns:
        Key.
    """
    return task_key(task, by_url, **kwargs)


def test_hashes() -> None:
    """Hashes are canonical and content identities SHA-256."""
    assert canonical_hash({"b": 1, "a": [1]}) == canonical_hash({"a": [1], "b": 1})
    assert content_identity("x") == (
        "sha256:2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
    )


@pytest.mark.parametrize(
    "image",
    [
        "quay.io/org/tool:1.2",
        "tool@sha256:" + "0" * 64,
        "tool:1.2@sha512:" + "f" * 128,
        "host:5000/org/tool:1.2",
    ],
)
def test_immutable_images_are_accepted(image: str) -> None:
    """Images with digest or with an immutable tag are cached.

    Args:
        image: Image.
    """
    check_image(image, ["latest"], require_digest=False)


@pytest.mark.parametrize(
    ("image", "require_digest", "reason"),
    [
        (None, False, "invalid_task"),
        ("", False, "invalid_task"),
        ("tool", False, "mutable_image_tag"),
        ("tool:latest", False, "mutable_image_tag"),
        ("host:5000/org/tool", False, "mutable_image_tag"),
        ("tool:1.2", True, "image_without_digest"),
        ("tool:latest@x", False, "invalid_image_digest"),
        ("tool@sha256:" + "0" * 63, True, "invalid_image_digest"),
        ("tool@sha256:" + "A" * 64, True, "invalid_image_digest"),
        ("@sha256:" + "0" * 64, True, "invalid_image_digest"),
    ],
)
def test_mutable_images_are_refused(
    image: Any, require_digest: bool, reason: str
) -> None:
    """Missing images, mutable tags and (if required) tags without digest.

    Args:
        image: Image.
        require_digest: Whether digests are required.
        reason: Expected reason.
    """
    with pytest.raises(NotCacheable) as info:
        check_image(image, ["latest"], require_digest)
    assert info.value.reason == reason


def test_key_ignores_what_does_not_change_results() -> None:
    """Resources, names, tags, output URLs and input order are left out."""
    task = make_task()
    other = make_task(
        name="other",
        resources={"cpu_cores": 1},
        tags={},
        outputs=[{"url": "s3://bucket/run-2/b", "path": "/out/b", "type": "FILE"}],
        inputs=list(reversed(make_task()["inputs"])),
    )
    assert key(task) == key(other)


@pytest.mark.parametrize(
    "changes",
    [
        {"executors": [{"image": "quay.io/org/tool:1.3", "command": ["tool"]}]},
        {"inputs": [{"url": "https://data.example.org/z", "path": "/in/a"}]},
        {"outputs": [{"url": "s3://bucket/b", "path": "/out/c"}]},
        {"volumes": ["/scratch"]},
    ],
)
def test_key_changes_with_what_changes_results(changes: dict[str, Any]) -> None:
    """Executors, inputs, output paths and volumes are part of the key.

    Args:
        changes: Changes of the task.
    """
    assert key(make_task()) != key(make_task(**changes))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"executors": []}, "invalid_task"),
        ({"executors": "tool"}, "invalid_task"),
        ({"executors": ["tool"]}, "invalid_task"),
        ({"outputs": "b"}, "invalid_task"),
        ({"outputs": []}, "no_outputs"),
        ({"outputs": None}, "no_outputs"),
        ({"outputs": [{"url": "s3://b/x"}]}, "invalid_task"),
        ({"outputs": ["x"]}, "invalid_task"),
        ({"outputs": [{"url": "s3://b/", "path": "/out/*.txt"}]}, "wildcard_output"),
        (
            {"outputs": [{"url": "s3://b/d", "path": "/out/d", "type": "DIRECTORY"}]},
            "directory_output",
        ),
        ({"inputs": "a"}, "invalid_task"),
        ({"volumes": "/v"}, "invalid_task"),
    ],
)
def test_invalid_tasks_are_not_cached(changes: dict[str, Any], reason: str) -> None:
    """Tasks of unexpected shapes, without or with wildcard outputs.

    Args:
        changes: Changes of the task.
        reason: Expected reason.
    """
    with pytest.raises(NotCacheable) as info:
        key(make_task(**changes))
    assert info.value.reason == reason


def test_too_many_outputs_are_not_cached() -> None:
    """Tasks with more outputs than allowed are not cached."""
    outputs = [{"url": f"s3://b/{n}", "path": f"/out/{n}"} for n in range(3)]
    with pytest.raises(NotCacheable, match="too_many_outputs"):
        key(make_task(outputs=outputs), max_outputs=2)
    assert key(make_task(outputs=outputs), max_outputs=3)


def test_identities_decide() -> None:
    """Inputs without identity make the task not cacheable."""

    def refuse(item: Mapping[str, Any]) -> str:
        raise NotCacheable("input_without_identity")

    with pytest.raises(NotCacheable, match="input_without_identity"):
        task_key(make_task(), refuse)
    assert task_key(make_task(inputs=None), refuse)


def test_identities_need_probe_without_cheap_one() -> None:
    """Inputs without cheap identity have none unless a probe gives one."""
    with pytest.raises(NotCacheable, match="input_without_identity"):
        task_key(make_task(), lambda item: None)
    assert task_key(make_task(), lambda item: None, lambda item: "etag")


@pytest.mark.parametrize(
    "changes",
    [
        {"volumes": "/v"},
        {"executors": [{"image": "tool:latest", "command": ["x"]}]},
        {"outputs": []},
        {"inputs": [{"url": "https://data.example.org/a"}]},
        {
            "inputs": [
                {"url": "https://data.example.org/a", "path": "/in/a"},
                {"path": "/in/b"},
            ]
        },
    ],
)
def test_probes_come_last(changes: dict[str, Any]) -> None:
    """Tasks that can't be cached for cheap reasons are never probed.

    Args:
        changes: Changes of the task that make it not cacheable.
    """
    probed: list[Any] = []

    def cheap(item: Mapping[str, Any]) -> str | None:
        if "url" not in item:
            raise NotCacheable("input_without_identity")
        return None

    def probe(item: Mapping[str, Any]) -> str:
        probed.append(item)
        return "etag"

    with pytest.raises(NotCacheable):
        task_key(make_task(**changes), cheap, probe)
    assert probed == []


def test_cheap_identities_come_first() -> None:
    """All inputs get their cheap identity before any is probed."""
    calls: list[str] = []

    def cheap(item: Mapping[str, Any]) -> str | None:
        calls.append(f"cheap:{item['path']}")
        return None if "url" in item else "content"

    def probe(item: Mapping[str, Any]) -> str:
        calls.append(f"probe:{item['path']}")
        return "etag"

    task_key(make_task(), cheap, probe)
    assert calls == ["cheap:/in/a", "cheap:/in/c", "probe:/in/a"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, []),
        ("x", None),
        (
            [{"url": "s3://b/x", "path": "/x", "type": "DIRECTORY"}, "x", {"url": 1}],
            [
                Output(path="/x", url="s3://b/x", type="DIRECTORY"),
                Output(path=None, url=None),
                Output(path=None, url=None),
            ],
        ),
    ],
)
def test_parse_outputs(value: Any, expected: list[Output] | None) -> None:
    """Outputs are parsed leniently; only non-lists are refused.

    Args:
        value: Field `outputs`.
        expected: Parsed outputs.
    """
    assert parse_outputs(value) == expected


def test_identification_stops_without_probe() -> None:
    """Without probe, inputs after one without identity aren't identified."""
    calls: list[str] = []

    def cheap(item: Mapping[str, Any]) -> str | None:
        calls.append(item["path"])
        return None

    with pytest.raises(NotCacheable, match="input_without_identity"):
        task_key(make_task(), cheap)
    assert calls == ["/in/a"]


def test_too_many_inputs_are_not_cached() -> None:
    """Tasks with more inputs than allowed are not cached, unidentified."""
    calls: list[str] = []

    def cheap(item: Mapping[str, Any]) -> str | None:
        calls.append(item["path"])
        return "x"

    with pytest.raises(NotCacheable, match="too_many_inputs"):
        task_key(make_task(), cheap, max_inputs=1)
    assert calls == []
    assert task_key(make_task(), cheap, max_inputs=2)
