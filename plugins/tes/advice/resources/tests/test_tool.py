"""Tests of the tool that a TES task runs (`tool.py`)."""

from collections.abc import Callable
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
        ["env", "python", "a.py"],
        ["/usr/bin/env", "A=b", "samtools", "sort"],
        ["timeout", "60", "samtools"],
        ["nice", "-n", "5", "samtools"],
        ["/sbin/tini", "--", "samtools"],
        ["busybox", "sh", "a.sh"],
        ["conda", "run", "-n", "x", "samtools"],
    ],
)
def test_programs_that_start_others_are_no_tool(command: list[str]) -> None:
    """What they start isn't looked for, and they alone would mix tools.

    Args:
        command: Command of the executor.
    """
    assert tool(command) is None
    # also if the operator takes them for interpreters
    task = {"executors": [{"image": "image", "command": command}]}
    assert task_tool(task, [*INTERPRETERS, "env"]) is None


def make_wrapped(*commands: list[str], volume: str = "/vol/usage") -> dict[str, Any]:
    """Build a task as `tes.metrics.usage` wraps it.

    Args:
        commands: Command of each executor of the owner.
        volume: Path of the collector's volume.

    Returns:
        Task.
    """
    listed = ",".join(str(i) for i in range(1, len(commands) + 1))
    collector = f"{volume}/bin/tes-usage"
    added: dict[str, Any] = {"image": "collector"}
    return {
        "volumes": [volume],
        "executors": [
            added
            | {
                "command": [
                    *("tes-usage", "install", "--dest", f"{volume}/bin"),
                    *("--wrapped", listed),
                ]
            },
            *(
                {
                    "image": "image",
                    "command": [
                        *(collector, "run", "--executor", str(i)),
                        *("--out", f"{volume}/{i}.json", "--", *command),
                    ],
                }
                for i, command in enumerate(commands, 1)
            ),
            added
            | {
                "command": [
                    *("tes-usage", "summary", "--dir", volume),
                    *("--wrapped", listed),
                ]
            },
        ],
    }


def test_measured_task_that_is_sent_again_is_the_tool_that_it_runs() -> None:
    """The collector of `tes.metrics.usage` doesn't hide the tools."""
    small, big = ["python", "small.py"], ["python", "big.py"]
    for commands in ([small], [big], [small, ["samtools", "sort"]]):
        task = make_wrapped(*commands)
        expected = json.dumps(tool(*commands))
        assert task_tool(task, INTERPRETERS) == expected
        # without summary, in another volume, or without marker
        del task["executors"][-1]
        assert task_tool(task, INTERPRETERS) == expected
        task = make_wrapped(*commands, volume="/other")
        task["executors"][1]["command"].insert(6, "--no-marker")
        assert task_tool(task, INTERPRETERS) == expected
    inline = make_wrapped(["sh", "-c", "samtools sort"])
    assert task_tool(inline, INTERPRETERS) is None


def _edit(index: int, position: int, value: str | None) -> Any:
    """Build a change of an argument of a wrapped task.

    Args:
        index: Position of the executor.
        position: Position of the argument.
        value: New value; `None` removes the argument and those after it.

    Returns:
        Function that changes a task in place.
    """

    def edit(task: dict[str, Any]) -> None:
        command = task["executors"][index]["command"]
        command[position:] = [] if value is None else [value, *command[position + 1 :]]

    return edit


@pytest.mark.parametrize(
    "edit",
    [
        _edit(0, 1, "version"),
        _edit(0, 3, "/vol/usage"),
        _edit(0, 3, "/vol/other/bin"),
        _edit(0, 5, "1"),
        _edit(0, 5, "1,2,3"),
        _edit(0, 5, None),
        _edit(1, 0, "tes-usage"),
        _edit(1, 1, "summary"),
        _edit(1, 3, "2"),
        _edit(1, 3, "01"),
        _edit(1, 5, "/vol/usage/2.json"),
        _edit(1, 6, "--other"),
        _edit(1, 7, None),
        _edit(1, 7, "/vol/other/bin/tes-usage"),
        _edit(2, 0, "/vol/other/bin/tes-usage"),
        _edit(3, 3, "/vol/other"),
        _edit(3, 5, "1"),
        lambda task: task["executors"][3].update(image="other"),
        lambda task: task["executors"][3].update(command="x"),
        lambda task: task["executors"].pop(0),
        lambda task: task["executors"].pop(1),
        lambda task: task["executors"].insert(1, {"image": "i", "command": ["a"]}),
        lambda task: task["executors"].__setitem__(1, "x"),
        lambda task: task["executors"].reverse(),
        lambda task: task.update(volumes=[]),
        lambda task: task.update(volumes=["/vol/usage"] * 2),
        lambda task: task.pop("volumes"),
    ],
)
def test_almost_measured_tasks_have_no_tool(edit: Any) -> None:
    """Nothing is guessed: clients may send whatever looks like the collector.

    Args:
        edit: Change of the task, in place.
    """
    task = make_wrapped(["samtools", "sort"], ["python", "a.py"])
    assert task_tool(task, INTERPRETERS) is not None
    edit(task)
    assert task_tool(task, INTERPRETERS) is None


@pytest.mark.parametrize(
    "command",
    [
        ["/vol/usage/bin/tes-usage", "run"],
        ["sh", "/vol/usage/bin/tes-usage", "run"],
        ["launcher", "/vol/usage/bin/tes-usage", "run", "--", "samtools"],
    ],
)
def test_collector_alone_is_no_tool(command: list[str]) -> None:
    """A command with the collector anywhere gives no tool.

    Args:
        command: Command of the executor.
    """
    assert tool(command) is None


def make_command(*command: str) -> dict[str, Any]:
    """Build a task with one executor.

    Args:
        command: Its command.

    Returns:
        Task.
    """
    return {"executors": [{"image": "image", "command": list(command)}]}


@pytest.mark.parametrize(
    "make_task",
    [
        lambda n: make_command("1" * n + "x"),
        lambda n: make_command("python" + "3." * (n // 2) + "x", "run.py"),
        lambda n: make_command("sh", "-" + "c" * n + "!"),
        lambda n: make_command("sh", "-" + "a" * n + "!"),
        lambda n: make_command("sh", "-" + "o" * n + "!"),
        lambda n: make_command("python", "-" + "a" * n + "!"),
        lambda n: make_command("perl", "-" + "1" * n + "!"),
        lambda n: make_command("/" * n),
        lambda n: make_command("sh", *["-a"] * (n // 4)),
        lambda n: make_command("sh", "x" * n),
        lambda n: make_wrapped(*[["sh", "-c", "x"]] * (n // 10)),
    ],
)
def test_time_grows_with_the_length_only(
    make_task: Callable[[int], dict[str, Any]],
) -> None:
    """Long commands have no tool, and take time in proportion to their length.

    The times of two lengths are compared, so that the machine's speed doesn't
    matter: eight times the length would take 64 times as long if the time
    grew with its square.

    Args:
        make_task: Function that builds a task of about a length.
    """

    def measure(size: int) -> float:
        task = make_task(size)
        times = []
        for _ in range(3):
            start = time.process_time()
            assert task_tool(task, INTERPRETERS) is None
            times.append(time.process_time() - start)
        return min(times)

    # at least 0.2 ms, as less can't be measured well; a slowdown that stays below
    # 24 times that (5 ms) wouldn't matter
    assert measure(80_000) < 24 * max(measure(10_000), 0.0002)


def test_long_values_are_skipped() -> None:
    """The value of an option may be long, as it isn't looked at."""
    assert tool(["java", "-cp", "a.jar:" * 10_000, "Main"]) == tool(["java", "Main"])
    assert tool(["samtools"], image="i" * 10_000) is None
