"""Tests of the pre-keys of tasks (`foca_plugins.tes.cache.tasks.key`)."""

from typing import Any

import pytest

from foca_plugins.tes.cache.tasks.key import (
    RESERVED_PATHS,
    NotCacheable,
    canonical_hash,
    check_image,
    content_identity,
    pre_key,
    reserved,
    task_parts,
)

DIGEST = "sha256:" + "0" * 64
STEP = {"version": 1, "image": "example.org/step@" + DIGEST}


def make_task(**changes: Any) -> dict[str, Any]:
    """Build a task that can be cached, new for each use.

    Args:
        changes: Fields to replace.

    Returns:
        Task.
    """
    task: dict[str, Any] = {
        "name": "align",
        "executors": [
            {
                "image": "quay.io/org/tool@" + DIGEST,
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
        "volumes": ["/scratch"],
        "resources": {"cpu_cores": 4, "ram_gb": 8},
        "tags": {"run": "1"},
    }
    task.update(changes)
    return task


def key(task: dict[str, Any], backend: str = "a", **kwargs: Any) -> str:
    """Compute the pre-key of a task at a backend.

    Args:
        task: Task.
        backend: Identifier of the backend.
        kwargs: Further arguments of `task_parts()`.

    Returns:
        Pre-key.
    """
    return pre_key(task_parts(task, **kwargs), backend, STEP)


def reason(task: dict[str, Any], **kwargs: Any) -> str:
    """Get the reason why a task can't be cached.

    Args:
        task: Task.
        kwargs: Further arguments of `task_parts()`.

    Returns:
        Reason code.
    """
    with pytest.raises(NotCacheable) as caught:
        task_parts(task, **kwargs)
    return caught.value.reason


def test_hashes() -> None:
    """Hashes are canonical and content identities SHA-256."""
    assert canonical_hash({"b": 1, "a": [1]}) == canonical_hash({"a": [1], "b": 1})
    assert content_identity("x") == (
        "sha256:2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
    )


def test_ignores_addresses_names_tags_and_resources() -> None:
    """Addresses, names, tags, CPU and memory don't change the pre-key."""
    other = make_task(
        name="other",
        tags={"run": "2"},
        resources={"cpu_cores": 1, "ram_gb": 1},
        inputs=[
            {"url": "https://data.example.org/new-run/a", "path": "/in/a"},
            {"content": "x", "path": "/in/c", "name": "c"},
        ],
        outputs=[{"url": "s3://bucket/run-2/b", "path": "/out/b"}],
    )
    assert key(make_task()) == key(other)


@pytest.mark.parametrize(
    "changes",
    [
        {"executors": [{"image": "quay.io/org/tool@" + DIGEST, "command": ["x"]}]},
        {"inputs": [{"url": "https://data.example.org/a", "path": "/in/z"}]},
        {
            "inputs": [
                {"url": "https://data.example.org/a", "path": "/in/a"},
                {"content": "y", "path": "/in/c"},
            ]
        },
        {
            "inputs": [
                {
                    "url": "https://data.example.org/a",
                    "path": "/in/a",
                    "type": "DIRECTORY",
                },
                {"content": "x", "path": "/in/c"},
            ]
        },
        {"outputs": [{"url": "s3://bucket/run-1/b", "path": "/out/z"}]},
        {"outputs": [{"url": "s3://b/c", "path": "/out/*", "path_prefix": "/out"}]},
        {"volumes": ["/other"]},
    ],
)
def test_parts_of_the_pre_key(changes: dict[str, Any]) -> None:
    """Commands, paths, types, contents and volumes change the pre-key."""
    assert key(make_task()) != key(make_task(**changes))


def test_backend_and_step_in_the_pre_key() -> None:
    """The backend and the version of the hash step are part of the pre-key."""
    parts = task_parts(make_task())
    assert pre_key(parts, "a", STEP) != pre_key(parts, "b", STEP)
    assert pre_key(parts, "a", STEP) != pre_key(parts, "a", {**STEP, "version": 2})


def test_input_order() -> None:
    """The order of the inputs doesn't change the pre-key."""
    task = make_task()
    shuffled = make_task(inputs=list(reversed(task["inputs"])))
    assert key(task) == key(shuffled)


def test_wildcard_and_directory_outputs() -> None:
    """Wildcard and directory outputs can be cached (their paths count)."""
    task = make_task(
        outputs=[
            {"url": "s3://b/w/", "path": "/work/*.txt", "path_prefix": "/work"},
            {"url": "s3://b/d", "path": "/work/d", "type": "DIRECTORY"},
        ]
    )
    assert key(task) != key(make_task())
    # tasks without outputs, too (only their command counts)
    assert key(make_task(outputs=[])) == key(make_task(outputs=None))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"executors": []}, "invalid_task"),
        ({"executors": None}, "invalid_task"),
        ({"executors": ["tool"]}, "invalid_task"),
        ({"executors": [{"command": ["x"]}]}, "invalid_task"),
        ({"inputs": "x"}, "invalid_task"),
        ({"inputs": ["x"]}, "invalid_task"),
        ({"inputs": [{"url": "https://x.org/a"}]}, "invalid_task"),
        ({"inputs": [{"path": "/in/a"}]}, "invalid_task"),
        ({"inputs": [{"path": "/in/a", "url": ""}]}, "invalid_task"),
        ({"inputs": [{"content": "x", "path": "/in/c"}]}, "no_input_address"),
        ({"inputs": []}, "no_input_address"),
        ({"inputs": None}, "no_input_address"),
        (
            {
                "inputs": [
                    {"url": "https://x.org/a", "path": "/in/a", "streamable": True}
                ]
            },
            "streamed_input",
        ),
        ({"outputs": "x"}, "invalid_task"),
        ({"outputs": ["x"]}, "invalid_task"),
        ({"outputs": [{"url": "s3://b/c"}]}, "invalid_task"),
        ({"volumes": "x"}, "invalid_task"),
        ({"volumes": [1]}, "invalid_task"),
    ],
)
def test_not_cacheable(changes: dict[str, Any], expected: str) -> None:
    """Invalid tasks, and tasks that must not be cached, aren't."""
    assert reason(make_task(**changes)) == expected


def test_streamable_false() -> None:
    """Inputs that aren't streamed can be cached."""
    task = make_task(
        inputs=[{"url": "https://x.org/a", "path": "/in/a", "streamable": False}]
    )
    assert task_parts(task)


@pytest.mark.parametrize("root", RESERVED_PATHS)
@pytest.mark.parametrize("field", ["inputs", "outputs", "volumes"])
def test_reserved_paths(root: str, field: str) -> None:
    """Inputs, outputs and volumes at or below reserved paths aren't cached.

    Each reserved path, paths below one (also spelled with dot segments or
    repeated slashes), and near misses (e.g., `/usr2`).
    """
    for path, refused in [
        (root, True),
        (root + "/", True),
        (f"{root}/x/y", True),
        (f"/x/..{root}/y", True),
        (f"//{root}/./y", True),
        (root + "2", False),
        (root + "-x/y", False),
    ]:
        task = make_task()
        if field == "inputs":
            task["inputs"].append({"url": "https://x.org/r", "path": path})
        elif field == "outputs":
            task["outputs"].append({"url": "s3://b/r", "path": path})
        else:
            task["volumes"] = [path]
        if refused:
            assert reason(task) == "reserved_path", path
        else:
            assert task_parts(task), path


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", True),
        ("//", True),
        ("relative/path", True),
        ("", True),
        ("/data/\0x", True),
        ("/usr", True),
        ("/usr/local/bin/python3", True),
        ("/a/../etc/passwd", True),
        ("/.tes-cache/request.json", True),
        ("/.tes-cachex", False),
        ("/usr2", False),
        ("/data/usr", False),
        ("/work", False),
    ],
)
def test_reserved(path: str, expected: bool) -> None:
    """Paths at, below or above a reserved path, or not absolute, are reserved."""
    assert reserved(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/u*", True),
        ("/usr/*.so", True),
        ("/work/*.txt", False),
        ("/work/us?", False),
        ("/[e]tc/x", True),
        ("/data/x*/../../usr/local/bin/out", True),
        ("/data/x*/../../work/out", False),
        ("/data/x*/./y/../usr", False),
        ("/data/*/..", False),
        ("/data/x*/../..", True),
        ("work/x*/../out", True),
    ],
)
def test_reserved_wildcard_outputs(path: str, expected: bool) -> None:
    """Wildcard outputs are normalized, then checked before the first wildcard."""
    task = make_task(outputs=[{"url": "s3://b/c", "path": path}])
    if expected:
        assert reason(task) == "reserved_path"
    else:
        assert task_parts(task)


def test_reserved_path_prefix() -> None:
    """The path prefix of an output is a container path too."""
    task = make_task(
        outputs=[{"url": "s3://b/c", "path": "/work/*", "path_prefix": "/etc"}]
    )
    assert reason(task) == "reserved_path"


def test_images() -> None:
    """Images by tag aren't cached by default; mutable tags never."""
    by_tag = make_task(executors=[{"image": "quay.io/org/tool:1.2", "command": ["x"]}])
    assert reason(by_tag) == "image_without_digest"
    assert task_parts(by_tag, require_digest=False)
    latest = make_task(executors=[{"image": "quay.io/org/tool", "command": ["x"]}])
    assert reason(latest, require_digest=False) == "mutable_image_tag"


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        (None, "invalid_task"),
        ("", "invalid_task"),
        ("tool@sha256:abc", "invalid_image_digest"),
        ("@" + DIGEST, "invalid_image_digest"),
        ("tool:1@" + DIGEST, None),
        ("tool@sha512:" + "a" * 128, None),
        ("registry:5000/tool:dev", "mutable_image_tag"),
        ("registry:5000/tool", "mutable_image_tag"),
        ("registry:5000/tool:1.0", None),
    ],
)
def test_check_image(image: Any, expected: str | None) -> None:
    """Images need a well-formed digest, or a tag that doesn't move."""
    if expected is None:
        check_image(image, ["latest", "dev"], require_digest=False)
        return
    with pytest.raises(NotCacheable) as caught:
        check_image(image, ["latest", "dev"], require_digest=False)
    assert caught.value.reason == expected
