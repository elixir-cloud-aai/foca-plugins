"""Tests of the hash step of `tes.cache.tasks` (`hashstep.py`).

The script runs in the hash step image; here, it runs in the test
environment, on files in a temporary directory that stand in for the
task's inputs. Container paths are the temporary paths themselves.
"""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import pytest

from foca_plugins.tes.cache.tasks import hashstep

HEX = "0123456789abcdef"


def write_request(path: Path, inputs: list[dict[str, str]], **fields: Any) -> Path:
    """Write a request file.

    Args:
        path: Path of the file.
        inputs: Inputs of the request.
        **fields: Fields that replace the defaults (`version`, `nonce`,
            `max_bytes`).

    Returns:
        The path.
    """
    data = {"version": 1, "nonce": "n0nce", "max_bytes": 10**9, "inputs": inputs}
    data.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def run(request: Path) -> str:
    """Run the step on a request file.

    Args:
        request: Path of the request file.

    Returns:
        The line it printed, without line break.
    """
    out = io.StringIO()
    assert hashstep.main([str(request)], out) == 0
    text = out.getvalue()
    assert text.endswith("\n")
    assert text.count("\n") == 1
    return text.rstrip("\n")


def combined_of(text: str) -> str:
    """Get the combined hash of a hash line.

    Args:
        text: Line of the step.

    Returns:
        The hash.
    """
    prefix, nonce, value, stop = text.split(" ")
    assert (prefix, nonce, stop) == ("TESCACHE1", "n0nce", "stop=0")
    assert value.startswith("in=")
    combined = value.removeprefix("in=")
    assert len(combined) == 64
    assert set(combined) <= set(HEX)
    return combined


@pytest.fixture
def inputs(tmp_path: Path) -> Path:
    """Make a directory of inputs: two files and a directory with one file.

    Args:
        tmp_path: Temporary directory of the test.

    Returns:
        The directory of inputs.
    """
    root = tmp_path / "in"
    (root / "dir" / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    (root / "b.txt").write_text("beta", encoding="utf-8")
    (root / "dir" / "sub" / "c.txt").write_text("gamma", encoding="utf-8")
    return root


def test_combine_encoding() -> None:
    """The combined hash follows the documented encoding."""
    file_digest = hashlib.sha256(b"x").digest()
    expected = hashlib.sha256(
        b"TESCACHE1\0"
        + b"D"
        + (2).to_bytes(8, "big")
        + b"/d"
        + b"F"
        + (4).to_bytes(8, "big")
        + b"/d/f"
        + file_digest
    ).hexdigest()
    items = [("/d/f", hashstep.FILE, file_digest), ("/d", hashstep.DIRECTORY, b"")]
    assert hashstep.combine(items) == expected
    assert hashstep.combine(reversed(items)) == expected


def test_combine_is_unambiguous() -> None:
    """Moving bytes between path and content gives another hash."""
    first = hashstep.combine([("/ab", hashstep.FILE, b"\x01" * 32)])
    second = hashstep.combine([("/a", hashstep.FILE, b"b" + b"\x01" * 31)])
    assert first != second
    assert hashstep.combine([]) != hashstep.combine([("/", hashstep.DIRECTORY, b"")])


def test_hash_files(tmp_path: Path, inputs: Path) -> None:
    """Files are hashed by path and content, in any order of the request."""
    first = run(
        write_request(
            tmp_path / "r1.json",
            [
                {"path": str(inputs / "a.txt"), "type": "FILE"},
                {"path": str(inputs / "b.txt"), "type": "FILE"},
            ],
        )
    )
    second = run(
        write_request(
            tmp_path / "r2.json",
            [
                {"path": str(inputs / "b.txt"), "type": "FILE"},
                {"path": str(inputs / "a.txt"), "type": "FILE"},
            ],
        )
    )
    expected = hashstep.combine(
        [
            (str(inputs / "a.txt"), hashstep.FILE, hashlib.sha256(b"alpha").digest()),
            (str(inputs / "b.txt"), hashstep.FILE, hashlib.sha256(b"beta").digest()),
        ]
    )
    assert combined_of(first) == combined_of(second) == expected
    assert len(first.encode()) < 300


def test_content_and_path_change_hash(tmp_path: Path, inputs: Path) -> None:
    """Another content, or the same content at another path, changes the hash."""
    request = write_request(
        tmp_path / "r.json", [{"path": str(inputs / "a.txt"), "type": "FILE"}]
    )
    before = combined_of(run(request))
    (inputs / "a.txt").write_text("alpha2", encoding="utf-8")
    assert combined_of(run(request)) != before
    (inputs / "a.txt").write_text("alpha", encoding="utf-8")
    assert combined_of(run(request)) == before
    (inputs / "z.txt").write_text("alpha", encoding="utf-8")
    moved = write_request(
        tmp_path / "m.json", [{"path": str(inputs / "z.txt"), "type": "FILE"}]
    )
    assert combined_of(run(moved)) != before


def test_hash_directory(tmp_path: Path, inputs: Path) -> None:
    """A directory covers every file and directory below it."""
    request = write_request(
        tmp_path / "r.json", [{"path": f"{inputs}//dir/", "type": "DIRECTORY"}]
    )
    root = str(inputs / "dir")
    expected = hashstep.combine(
        [
            (root, hashstep.DIRECTORY, b""),
            (f"{root}/sub", hashstep.DIRECTORY, b""),
            (f"{root}/sub/c.txt", hashstep.FILE, hashlib.sha256(b"gamma").digest()),
        ]
    )
    before = combined_of(run(request))
    assert before == expected
    # An empty directory is part of the hash
    (inputs / "dir" / "empty").mkdir()
    assert combined_of(run(request)) != before


def test_duplicates_count_once(tmp_path: Path, inputs: Path) -> None:
    """An input inside a directory input, or listed twice, counts once."""
    alone = run(
        write_request(
            tmp_path / "r1.json", [{"path": str(inputs / "dir"), "type": "DIRECTORY"}]
        )
    )
    twice = run(
        write_request(
            tmp_path / "r2.json",
            [
                {"path": str(inputs / "dir"), "type": "DIRECTORY"},
                {"path": str(inputs / "dir" / "sub" / "c.txt"), "type": "FILE"},
                {"path": str(inputs / "dir"), "type": "DIRECTORY"},
            ],
        )
    )
    assert combined_of(alone) == combined_of(twice)


def test_links(tmp_path: Path, inputs: Path) -> None:
    """Links to files inside a directory count as those files; others skip."""
    directory = inputs / "dir"
    request = write_request(
        tmp_path / "r.json", [{"path": str(directory), "type": "DIRECTORY"}]
    )
    copy = directory / "copy.txt"
    copy.write_text("gamma", encoding="utf-8")
    with_copy = combined_of(run(request))
    copy.unlink()
    copy.symlink_to(directory / "sub" / "c.txt")
    assert combined_of(run(request)) == with_copy
    copy.unlink()
    copy.symlink_to(inputs / "a.txt")
    assert run(request) == "TESCACHE1 n0nce skip=link"
    copy.unlink()
    copy.symlink_to(directory / "sub")
    assert run(request) == "TESCACHE1 n0nce skip=link"
    copy.unlink()
    copy.symlink_to(directory / "gone")
    assert run(request) == "TESCACHE1 n0nce skip=missing"


def test_file_input_link_is_followed(tmp_path: Path, inputs: Path) -> None:
    """A file input that is a link is hashed by its target's content."""
    (inputs / "link.txt").symlink_to(inputs / "a.txt")
    linked = run(
        write_request(
            tmp_path / "r1.json", [{"path": str(inputs / "link.txt"), "type": "FILE"}]
        )
    )
    expected = hashstep.combine(
        [(str(inputs / "link.txt"), hashstep.FILE, hashlib.sha256(b"alpha").digest())]
    )
    assert combined_of(linked) == expected


@pytest.mark.parametrize(
    ("name", "kind", "reason"),
    [
        ("missing.txt", "FILE", "missing"),
        ("dir", "FILE", "type"),
        ("a.txt", "DIRECTORY", "type"),
    ],
)
def test_wrong_inputs(
    tmp_path: Path, inputs: Path, name: str, kind: str, reason: str
) -> None:
    """Missing inputs and inputs of another type skip."""
    request = write_request(
        tmp_path / "r.json", [{"path": str(inputs / name), "type": kind}]
    )
    assert run(request) == f"TESCACHE1 n0nce skip={reason}"


def test_special_file_skips(tmp_path: Path, inputs: Path) -> None:
    """A named pipe in a directory skips, without being read."""
    os.mkfifo(inputs / "dir" / "pipe")
    request = write_request(
        tmp_path / "r.json", [{"path": str(inputs / "dir"), "type": "DIRECTORY"}]
    )
    assert run(request) == "TESCACHE1 n0nce skip=type"


def test_size_limit(tmp_path: Path, inputs: Path, monkeypatch: Any) -> None:
    """Inputs larger than the limit skip before any file is read."""
    entries = [
        {"path": str(inputs / "a.txt"), "type": "FILE"},
        {"path": str(inputs / "b.txt"), "type": "FILE"},
    ]
    exact = write_request(tmp_path / "r1.json", entries, max_bytes=9)
    assert combined_of(run(exact))

    def forbidden(path: str, size: int) -> bytes:
        raise AssertionError(f"{path} was read")

    monkeypatch.setattr(hashstep, "digest", forbidden)
    over = write_request(tmp_path / "r2.json", entries, max_bytes=8)
    assert run(over) == "TESCACHE1 n0nce skip=size"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_unreadable(tmp_path: Path, inputs: Path) -> None:
    """Files and directories that can't be read skip."""
    file_request = write_request(
        tmp_path / "r1.json", [{"path": str(inputs / "a.txt"), "type": "FILE"}]
    )
    dir_request = write_request(
        tmp_path / "r2.json", [{"path": str(inputs / "dir"), "type": "DIRECTORY"}]
    )
    (inputs / "a.txt").chmod(0)
    (inputs / "dir" / "sub").chmod(0)
    try:
        assert run(file_request) == "TESCACHE1 n0nce skip=unreadable"
        assert run(dir_request) == "TESCACHE1 n0nce skip=unreadable"
    finally:
        (inputs / "a.txt").chmod(0o644)
        (inputs / "dir" / "sub").chmod(0o755)


def test_unreadable_stat(monkeypatch: Any) -> None:
    """A path whose status can't be read skips."""

    def denied(path: str, **_: Any) -> os.stat_result:
        raise PermissionError(path)

    monkeypatch.setattr(os, "stat", denied)
    with pytest.raises(hashstep.Skip, match="unreadable"):
        hashstep.collect([("/x", "FILE")])


def test_file_gone_before_reading(tmp_path: Path) -> None:
    """A file removed between listing and reading skips."""
    with pytest.raises(hashstep.Skip, match="missing"):
        hashstep.digest(str(tmp_path / "gone"), 0, (0, 0, 0, 0))


@pytest.mark.parametrize("content", [b"grown!", b"tiny"])
def test_file_changed_size(tmp_path: Path, content: bytes) -> None:
    """A file whose size changed since it was listed skips."""
    path = tmp_path / "f"
    path.write_bytes(content)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(path), 5, hashstep.stamp_of(path.stat()))


def test_file_grows_while_read(tmp_path: Path, monkeypatch: Any) -> None:
    """Data beyond the listed size, or less of it, skips."""
    path = tmp_path / "f"
    path.write_bytes(b"12345")
    reads = iter([b"12345", b"6"])
    monkeypatch.setattr(os, "read", lambda fd, n: next(reads))
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(path), 5, hashstep.stamp_of(path.stat()))
    monkeypatch.setattr(os, "read", lambda fd, n: b"")
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(path), 5, hashstep.stamp_of(path.stat()))


def test_file_read_error(tmp_path: Path, monkeypatch: Any) -> None:
    """An error while reading skips."""
    path = tmp_path / "f"
    path.write_bytes(b"12345")

    def failing(fd: int, n: int) -> bytes:
        raise OSError("I/O error")

    monkeypatch.setattr(os, "read", failing)
    with pytest.raises(hashstep.Skip, match="unreadable"):
        hashstep.digest(str(path), 5, hashstep.stamp_of(path.stat()))


def test_file_replaced_by_link_or_pipe(tmp_path: Path) -> None:
    """A file replaced by a link or a named pipe skips, without blocking."""
    target = tmp_path / "target"
    target.write_bytes(b"12345")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(link), 5, hashstep.stamp_of(target.stat()))
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(pipe), 0, (0, 0, 0, 0))


def test_file_replaced_after_listing(tmp_path: Path, inputs: Path) -> None:
    """A file replaced by another of the same size after listing skips."""
    entries = hashstep.collect([(str(inputs / "a.txt"), "FILE")])
    (tmp_path / "other").write_text("ALPHA", encoding="utf-8")
    os.replace(tmp_path / "other", inputs / "a.txt")
    (entry,) = entries
    assert entry.source is not None
    assert entry.stamp is not None
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(entry.source, entry.size, entry.stamp)


def test_file_rewritten_after_listing(inputs: Path) -> None:
    """A file written in place, at the same size, after listing skips."""
    (entry,) = hashstep.collect([(str(inputs / "a.txt"), "FILE")])
    with open(inputs / "a.txt", "r+b") as handle:
        handle.write(b"ALPHA")
    os.utime(inputs / "a.txt", ns=(1, 1))
    assert entry.source is not None
    assert entry.stamp is not None
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(entry.source, entry.size, entry.stamp)


def test_file_modified_while_read(tmp_path: Path, monkeypatch: Any) -> None:
    """A file written in place, at the same size, while it is read skips."""
    path = tmp_path / "f"
    path.write_bytes(b"12345")
    stamp = hashstep.stamp_of(path.stat())
    read = os.read

    def writing(fd: int, n: int) -> bytes:
        chunk = read(fd, n)
        os.utime(path, ns=(1, 1))
        return chunk

    monkeypatch.setattr(os, "read", writing)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.digest(str(path), 5, stamp)


def _after_first_stat(name: str, action: Any, monkeypatch: Any) -> None:
    """Run an action right after the first status read of a path's name.

    Args:
        name: Last part of the path.
        action: What to run then, once (e.g., replace the path).
        monkeypatch: Pytest's fixture.
    """
    original = os.stat
    done: list[bool] = []

    def hooked(path: Any, **kwargs: Any) -> os.stat_result:
        status = original(path, **kwargs)
        if not done and os.fsdecode(path).endswith(name):
            done.append(True)
            action()
        return status

    monkeypatch.setattr(os, "stat", hooked)


def test_directory_replaced_by_link(
    tmp_path: Path, inputs: Path, monkeypatch: Any
) -> None:
    """A directory replaced by a link after listing isn't followed."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    sub = inputs / "dir" / "sub"

    def swap() -> None:
        os.rename(sub, inputs / "dir" / "moved")
        os.symlink(outside, sub)

    _after_first_stat("sub", swap, monkeypatch)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.collect([(str(inputs / "dir"), "DIRECTORY")])


def test_directory_gone(inputs: Path, monkeypatch: Any) -> None:
    """A directory removed after listing skips."""
    sub = inputs / "dir" / "sub"

    def remove() -> None:
        os.unlink(sub / "c.txt")
        os.rmdir(sub)

    _after_first_stat("sub", remove, monkeypatch)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep.collect([(str(inputs / "dir"), "DIRECTORY")])


def test_directory_replaced_by_other(tmp_path: Path, inputs: Path) -> None:
    """A path that is another directory or a file now skips."""
    other = os.stat(tmp_path)
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep._walk(str(inputs), 10, hashstep.identity_of(other))
    with pytest.raises(hashstep.Skip, match="changed"):
        hashstep._walk(str(inputs / "a.txt"), 10, hashstep.identity_of(other))


def test_directory_open_error(inputs: Path, monkeypatch: Any) -> None:
    """A directory that can't be opened skips."""
    status = os.stat(inputs)
    opened = os.open

    def failing(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if flags & os.O_DIRECTORY:
            raise PermissionError(path)
        return opened(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing)
    with pytest.raises(hashstep.Skip, match="unreadable"):
        hashstep._walk(str(inputs), 10, hashstep.identity_of(status))


def test_directory_status_error(inputs: Path, monkeypatch: Any) -> None:
    """A directory whose status can't be read once open skips."""
    status = os.stat(inputs)

    def failing(descriptor: int) -> os.stat_result:
        raise OSError(5, "Input/output error")

    # undone right away: pytest itself reads the status of descriptors
    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", failing)
        with pytest.raises(hashstep.Skip, match="unreadable"):
            hashstep._walk(str(inputs), 10, hashstep.identity_of(status))


def test_directory_list_error(inputs: Path, monkeypatch: Any) -> None:
    """A directory that can be opened but not listed skips."""

    def failing(descriptor: int) -> Any:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "scandir", failing)
    with pytest.raises(hashstep.Skip, match="unreadable"):
        hashstep.collect([(str(inputs), "DIRECTORY")])


def test_link_retargeted_while_listed(
    tmp_path: Path, inputs: Path, monkeypatch: Any
) -> None:
    """A link retargeted after it was resolved lists the resolved file."""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = inputs / "link.txt"
    link.symlink_to(inputs / "a.txt")
    resolve = os.path.realpath

    def retargeting(path: Any, **kwargs: Any) -> str:
        resolved = resolve(path, **kwargs)
        if os.fsdecode(path) == str(link):
            link.unlink()
            link.symlink_to(outside)
        return resolved

    monkeypatch.setattr(os.path, "realpath", retargeting)
    entries = hashstep.collect([(str(inputs), "DIRECTORY")])
    (entry,) = [entry for entry in entries if entry.path == str(link)]
    assert entry.source == resolve(inputs / "a.txt")
    assert entry.stamp == hashstep.stamp_of((inputs / "a.txt").stat())


def test_file_entry_without_stamp() -> None:
    """A file entry without source or stamp is an error, not an empty file."""
    with pytest.raises(hashstep.Skip, match="error"):
        hashstep._content(hashstep.Entry("/f", hashstep.FILE))
    assert hashstep._content(hashstep.Entry("/d", hashstep.DIRECTORY)) == b""


def test_entry_limit(tmp_path: Path, inputs: Path) -> None:
    """More files and directories than `max_entries` skip."""
    directory = [{"path": str(inputs / "dir"), "type": "DIRECTORY"}]
    # the directory, its subdirectory and file
    exact = write_request(tmp_path / "r1.json", directory, max_entries=3)
    assert combined_of(run(exact))
    over = write_request(tmp_path / "r2.json", directory, max_entries=2)
    assert run(over) == "TESCACHE1 n0nce skip=count"
    files = [
        {"path": str(inputs / "a.txt"), "type": "FILE"},
        {"path": str(inputs / "b.txt"), "type": "FILE"},
    ]
    assert combined_of(run(write_request(tmp_path / "r3.json", files, max_entries=2)))
    assert (
        run(write_request(tmp_path / "r4.json", files, max_entries=1))
        == "TESCACHE1 n0nce skip=count"
    )


def test_entry_limit_counts_repeated_walks(tmp_path: Path, inputs: Path) -> None:
    """A directory listed by several inputs counts each time it is walked."""
    directory = {"path": str(inputs / "dir"), "type": "DIRECTORY"}
    twice = write_request(tmp_path / "r.json", [directory, directory], max_entries=5)
    assert run(twice) == "TESCACHE1 n0nce skip=count"
    enough = write_request(tmp_path / "e.json", [directory, directory], max_entries=6)
    assert combined_of(run(enough))


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_full_output_device(tmp_path: Path) -> None:
    """A standard output that can't be written doesn't change the exit status."""
    with open("/dev/full", "w") as full:
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-I", "-S", hashstep.__file__, str(tmp_path / "none")],
            stdout=full,
            stderr=subprocess.PIPE,
            check=False,
        )
    assert result.returncode == 0
    assert result.stderr == b""


def test_failing_standard_output(monkeypatch: Any) -> None:
    """A failing standard output is replaced, so that exiting can't fail."""

    class Full(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

    full = Full()
    monkeypatch.setattr(sys, "stdout", full)
    assert hashstep.main(["/nonexistent/request.json"]) == 0
    replaced = sys.stdout
    assert replaced is not full
    assert replaced.name == os.devnull
    replaced.close()


def test_entry_limit_ceiling() -> None:
    """`max_entries` up to the hard ceiling is accepted."""
    request = hashstep.parse_request(
        {
            "version": 1,
            "nonce": "n",
            "max_bytes": 1,
            "max_entries": hashstep.MAX_ENTRIES,
            "inputs": [],
        }
    )
    assert request.max_entries == hashstep.MAX_ENTRIES


def test_default_entry_limit() -> None:
    """Without `max_entries`, the default limit applies."""
    request = hashstep.parse_request(
        {"version": 1, "nonce": "n", "max_bytes": 1, "inputs": []}
    )
    assert request.max_entries == hashstep.DEFAULT_MAX_ENTRIES


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"version": 2, "nonce": "n", "max_bytes": 1, "inputs": []},
        {"version": True, "nonce": "n", "max_bytes": 1, "inputs": []},
        {"version": 1.0, "nonce": "n", "max_bytes": 1, "inputs": []},
        {"version": "1", "nonce": "n", "max_bytes": 1, "inputs": []},
        {"version": 1, "nonce": "", "max_bytes": 1, "inputs": []},
        {"version": 1, "nonce": "a b", "max_bytes": 1, "inputs": []},
        {"version": 1, "nonce": "n" * 65, "max_bytes": 1, "inputs": []},
        {"version": 1, "nonce": 1, "max_bytes": 1, "inputs": []},
        {"version": 1, "nonce": "n", "max_bytes": -1, "inputs": []},
        {"version": 1, "nonce": "n", "max_bytes": True, "inputs": []},
        {"version": 1, "nonce": "n", "max_bytes": 1.5, "inputs": []},
        {"version": 1, "nonce": "n", "max_bytes": 1, "max_entries": -1, "inputs": []},
        {"version": 1, "nonce": "n", "max_bytes": 1, "max_entries": "9", "inputs": []},
        {
            "version": 1,
            "nonce": "n",
            "max_bytes": 1,
            "max_entries": hashstep.MAX_ENTRIES + 1,
            "inputs": [],
        },
        {"version": 1, "nonce": "n", "max_bytes": 1, "inputs": {}},
        {"version": 1, "nonce": "n", "max_bytes": 1, "inputs": ["/a"]},
        {"version": 1, "nonce": "n", "max_bytes": 1, "inputs": [{"path": "a"}]},
        {
            "version": 1,
            "nonce": "n",
            "max_bytes": 1,
            "inputs": [{"path": "relative", "type": "FILE"}],
        },
        {
            "version": 1,
            "nonce": "n",
            "max_bytes": 1,
            "inputs": [{"path": "/a\0b", "type": "FILE"}],
        },
        {
            "version": 1,
            "nonce": "n",
            "max_bytes": 1,
            "inputs": [{"path": "/a", "type": "LINK"}],
        },
    ],
)
def test_invalid_requests(data: Any) -> None:
    """Invalid requests are refused."""
    with pytest.raises(hashstep.Skip, match="request"):
        hashstep.parse_request(data)


def test_invalid_request_keeps_valid_nonce(tmp_path: Path) -> None:
    """A skip for an invalid request repeats its nonce if that is valid."""
    request = write_request(tmp_path / "r.json", [], version=2)
    assert run(request) == "TESCACHE1 n0nce skip=request"
    bad_nonce = write_request(tmp_path / "b.json", [], version=2, nonce="a b")
    assert run(bad_nonce) == "TESCACHE1 - skip=request"


def test_request_files(tmp_path: Path, monkeypatch: Any) -> None:
    """Missing, malformed and too large request files skip, without nonce."""
    assert run(tmp_path / "missing.json") == "TESCACHE1 - skip=request"
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{", encoding="utf-8")
    assert run(malformed) == "TESCACHE1 - skip=request"
    listed = tmp_path / "list.json"
    listed.write_text("[]", encoding="utf-8")
    assert run(listed) == "TESCACHE1 - skip=request"
    monkeypatch.setattr(hashstep, "MAX_REQUEST_BYTES", 10)
    large = write_request(tmp_path / "large.json", [])
    assert run(large) == "TESCACHE1 - skip=request"


def test_request_not_a_regular_file(tmp_path: Path) -> None:
    """A request that is a named pipe or a directory skips, without blocking."""
    pipe = tmp_path / "pipe.json"
    os.mkfifo(pipe)
    # in a process of its own, so that a blocking open can't hang the tests
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-S", hashstep.__file__, str(pipe)],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout == b"TESCACHE1 - skip=request\n"
    assert run(tmp_path) == "TESCACHE1 - skip=request"
    assert run(Path("/dev/null")) == "TESCACHE1 - skip=request"


def test_deeply_nested_request(tmp_path: Path) -> None:
    """Deeply nested JSON (`RecursionError`) gives a skip line."""
    nested = tmp_path / "nested.json"
    nested.write_text('{"nonce": "n0nce", "x": ' + "[" * 100_000, encoding="utf-8")
    assert run(nested) == "TESCACHE1 - skip=request"


def test_closed_output() -> None:
    """A closed standard output doesn't fail the step."""
    out = io.StringIO()
    out.close()
    assert hashstep.main(["/nonexistent/request.json"], out) == 0


def test_empty_inputs(tmp_path: Path) -> None:
    """A request without inputs gives the hash of nothing."""
    request = write_request(tmp_path / "r.json", [])
    assert combined_of(run(request)) == hashstep.combine([])


def test_extra_arguments(tmp_path: Path) -> None:
    """More than one argument skips, without nonce."""
    request = write_request(tmp_path / "r.json", [])
    out = io.StringIO()
    assert hashstep.main([str(request), "extra"], out) == 0
    assert out.getvalue() == "TESCACHE1 - skip=request\n"


def test_unexpected_error(tmp_path: Path, monkeypatch: Any) -> None:
    """An unexpected error skips with exit status 0."""

    def broken(request: hashstep.Request) -> str:
        raise RuntimeError("broken")

    monkeypatch.setattr(hashstep, "hash_inputs", broken)
    request = write_request(tmp_path / "r.json", [])
    assert run(request) == "TESCACHE1 n0nce skip=error"


def test_default_request_path(monkeypatch: Any, capsys: Any) -> None:
    """Without arguments, the step reads the default request path."""
    paths = []

    def read(path: str) -> Any:
        paths.append(path)
        raise hashstep.Skip("request")

    monkeypatch.setattr(hashstep, "read_request", read)
    monkeypatch.setattr(sys, "argv", ["tes-cache-hash"])
    assert hashstep.main() == 0
    assert paths == ["/.tes-cache/request.json"]
    assert capsys.readouterr().out == "TESCACHE1 - skip=request\n"


def test_reasons_are_documented() -> None:
    """Every reason that the step uses is in `REASONS` and the README."""
    source = Path(hashstep.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'Skip\("([a-z]+)"\)', source)) | {"error"}
    assert used == set(hashstep.REASONS)
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Hash step", 1)[1].split("\n## ", 1)[0]
    documented = set(re.findall(r"^\| `([a-z]+)` \|", section, flags=re.MULTILINE))
    assert documented == set(hashstep.REASONS)


def test_runs_as_script_in_isolated_mode(tmp_path: Path, inputs: Path) -> None:
    """The file runs alone, isolated, as the image runs it."""
    request = write_request(
        tmp_path / "r.json", [{"path": str(inputs / "a.txt"), "type": "FILE"}]
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-S", hashstep.__file__, str(request)],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert combined_of(result.stdout.rstrip("\n")) == combined_of(run(request))
    assert result.stderr == ""
