"""Tests of the tool that a TES task runs (`tool.py`)."""

import json
import time
from typing import Any

import pytest

from foca_plugins.tes.advice.resources.tool import INTERPRETERS, task_tool


def tool(*commands: list[str], image: str = "image") -> Any:
    """Get the tool of a task.

    Args:
        commands: Command of each executor.
        image: Image of all executors.

    Returns:
        Tool of each executor, or `None`.
    """
    task = {"executors": [{"image": image, "command": list(c)} for c in commands]}
    found = task_tool(task, INTERPRETERS)
    return None if found is None else json.loads(found)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["samtools", "sort", "/in/a.bam"], ["samtools"]),
        (["/usr/local/bin/samtools", "view"], ["samtools"]),
        (["python", "/app/a.py", "x"], ["python", "a.py"]),
        # a version doesn't hide an interpreter
        (["/usr/bin/python3.13", "-u", "a.py"], ["python3.13", "a.py"]),
        (["python", "-W", "ignore", "-X", "dev", "a.py"], ["python", "a.py"]),
        (["python", "-Wonce", "a.py"], ["python", "a.py"]),
        (["python", "-m", "package", "x"], ["python", "package"]),
        (["python", "--", "-a.py"], ["python", "-a.py"]),
        (["bash", "-euo", "pipefail", "run.sh", "x"], ["bash", "run.sh"]),
        (["sh", "-x", "+o", "posix", "run.sh"], ["sh", "run.sh"]),
        (["bash", "--login", "run.sh"], ["bash", "run.sh"]),
        (["Rscript", "--vanilla", "a.R"], ["Rscript", "a.R"]),
        (["perl", "-I", "lib", "-Mstrict", "a.pl"], ["perl", "a.pl"]),
        (["node", "-r", "hook", "a.js"], ["node", "a.js"]),
        (["node", "--max-old-space-size=99", "a.js"], ["node", "a.js"]),
        (["java", "--source", "17", "A.java"], ["java", "A.java"]),
        (["java", "-Da=b", "-ea", "Main"], ["java", "Main"]),
        (
            ["python", "--check-hash-based-pycs", "always", "a.py"],
            ["python", "a.py"],
        ),
        (["python", "-um", "package"], ["python", "package"]),
        (["perl", "-wI", "lib", "a.pl"], ["perl", "a.pl"]),
        (["perl", "-w", "-i.bak", "-0777", "a.pl"], ["perl", "a.pl"]),
        (["java", "-Xmx4g", "-cp", "lib", "-jar", "/p.jar", "S"], ["java", "p.jar"]),
    ],
)
def test_program_and_script_make_the_tool(
    command: list[str], expected: list[str]
) -> None:
    """The tool is the program and, for interpreters, the script.

    Args:
        command: Command of the executor.
        expected: Program and script.
    """
    assert tool(command) == [["image", *expected]]


@pytest.mark.parametrize(
    "command",
    [
        ["sh", "-c", "samtools sort /in/a.bam"],
        ["bash", "-lc", "samtools sort /in/a.bam"],
        ["bash", "-euo", "pipefail", "-c", "true"],
        ["bash", "-ceuo", "pipefail", "samtools view /data/x"],
        ["bash", "-s", "x"],
        ["bash"],
        ["python", "-c", "print(1)\nprint(2)"],
        ["python", "-"],
        ["python", "--"],
        ["perl", "-lane", "print"],
        ["Rscript", "-e", "1"],
        ["node", "--eval=1"],
        ["python", "/"],
        # unknown options: the next argument may be their value
        ["python", "--new", "x", "a.py"],
        ["python", "-mpackage", "x"],
        ["java", "--new", "x", "Main"],
        ["node", "--new", "x", "a.js"],
        ["bash", "--new", "x", "a.sh"],
        ["Rscript", "-g", "Tk", "a.R"],
        ["/"],
    ],
)
def test_inline_code_is_no_tool(command: list[str]) -> None:
    """Code that is given inline or as standard input names no tool.

    Args:
        command: Command of the executor.
    """
    assert tool(command) is None
    # also if another executor has one
    assert tool(["samtools"], command) is None


def test_arguments_do_not_count() -> None:
    """Tasks with other arguments run the same tool; images and order count."""
    assert tool(["bwa", "/a"]) == tool(["bwa", "/b", "-t", "4"])
    assert tool(["bwa"], image="bwa:1") != tool(["bwa"], image="bwa:2")
    assert tool(["bwa"], ["samtools"]) != tool(["samtools"], ["bwa"])
    assert tool(["python", "a.py"]) != tool(["python", "b.py"])


def test_operators_can_name_interpreters() -> None:
    """Scripts of interpreters that only the operator names count, too."""
    task = {"executors": [{"image": "i", "command": ["ruby", "-w", "a.rb"]}]}
    assert task_tool(task, ["ruby"]) == '[["i", "ruby", "a.rb"]]'
    assert task_tool(task, []) == '[["i", "ruby"]]'
    # only shells have options with a plus
    task["executors"][0]["command"] = ["ruby", "+a.rb"]
    assert task_tool(task, ["ruby"]) == '[["i", "ruby", "+a.rb"]]'


@pytest.mark.parametrize(
    "task",
    [
        None,
        {},
        {"executors": []},
        {"executors": "x"},
        {"executors": ["x"]},
        {"executors": [{"command": ["a"]}]},
        {"executors": [{"image": "", "command": ["a"]}]},
        {"executors": [{"image": "i"}]},
        {"executors": [{"image": "i", "command": []}]},
        {"executors": [{"image": "i", "command": ["a", 1]}]},
    ],
)
def test_invalid_tasks_have_no_tool(task: Any) -> None:
    """Tasks that aren't valid have no tool, and raise nothing.

    Args:
        task: Invalid task.
    """
    assert task_tool(task, INTERPRETERS) is None


@pytest.mark.parametrize(
    "command",
    [
        ["1" * 1_000_000 + "x"],
        ["python" + "3." * 500_000 + "x", "run.py"],
        ["sh", "-" + "c" * 1_000_000 + "!"],
        ["sh", "-" + "a" * 1_000_000 + "!"],
        ["sh", "-" + "o" * 1_000_000 + "!"],
        ["python", "-" + "a" * 1_000_000 + "!"],
        ["perl", "-" + "1" * 1_000_000 + "!"],
        ["/" * 1_000_000],
        ["sh", *["-a"] * 300_000],
        ["sh", "x" * 1_000_000],
    ],
)
def test_long_commands_take_no_time(command: list[str]) -> None:
    """Long commands have no tool, and don't keep the gateway busy.

    Args:
        command: Command of about 1 MB.
    """
    start = time.process_time()
    assert (
        task_tool({"executors": [{"image": "image", "command": command}]}, INTERPRETERS)
        is None
    )
    assert time.process_time() - start < 2


def test_long_values_are_skipped() -> None:
    """The value of an option may be long, as it isn't looked at."""
    assert tool(["java", "-cp", "a.jar:" * 10_000, "Main"]) == tool(["java", "Main"])
    assert tool(["samtools"], image="i" * 10_000) is None
