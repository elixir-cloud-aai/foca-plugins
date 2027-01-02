"""The tool that a TES task runs, as the key of its statistics.

Only tasks of the same tool say anything about each other's needs. The tool
is taken from the executors as the owner sent them: per executor, the image
as given and the program of the command; for interpreters (e.g., `python`),
also the script, so that different scripts don't share advice. No other
arguments count, and the caller stores the result as a hash only.

A task that `tes.metrics.usage` has wrapped already (an owner sent it again as
the gateway served it, or it came through another gateway) counts as the tool
that its owner runs, not as the collector. The commands are the client's, so
only the exact form that this plugin writes is taken for a wrapped task.
"""

from collections.abc import Collection, Mapping, Sequence
import json
import re
from typing import Any, NamedTuple

INTERPRETERS = ("python", "Rscript", "bash", "sh", "perl", "java", "node")
"""Programs that run scripts, by default; without version, cf. `_known()`."""

WRAPPERS = frozenset(
    {
        "busybox",
        "catchsegv",
        "chroot",
        "chrt",
        "conda",
        "doas",
        "dumb-init",
        "env",
        "gosu",
        "ionice",
        "mamba",
        "micromamba",
        "mpiexec",
        "mpirun",
        "nice",
        "nohup",
        "numactl",
        "parallel",
        "pipenv",
        "pixi",
        "poetry",
        "setpriv",
        "setsid",
        "srun",
        "stdbuf",
        "strace",
        "su",
        "su-exec",
        "sudo",
        "taskset",
        "time",
        "timeout",
        "tini",
        "tini-static",
        "toybox",
        "unbuffer",
        "uv",
        "xargs",
        "xvfb-run",
    }
)
"""Programs that start another one, which isn't looked for: such a command names
no tool, as the program alone would mix the tools that it starts."""

COLLECTOR = "tes-usage"
"""Name of the collector of `tes.metrics.usage`, in its image and volume."""

_VERSION = "0123456789."
"""Characters of a version at the end of a name (e.g., `python3.13`)."""

MAX_LENGTH = 4096
"""Longest image, program, option and script that are looked at."""


class _Options(NamedTuple):
    """Options of an interpreter that matter for finding its script.

    Clients choose the arguments, so the patterns must take linear time.
    Options that match none of the patterns aren't known: the next argument
    may be their value, so the script isn't known either.

    Attributes:
        code: Pattern of the options that take the code itself, or read it
            from the standard input, so that there is no script.
        value: Pattern of the options that take the next argument as their
            value.
        flag: Pattern of the options without value, or with one of their own.
    """

    code: str
    value: str
    flag: str


_SHELL = _Options(
    # `[A-Zabd-rt-z]`: letters without `c` and `s`, as `[A-Za-z]*[cs]` takes
    # quadratic time for a long argument that doesn't match in the end
    r"[-+][A-Zabd-rt-z]*[cs][A-Za-z]*|-",
    r"[-+][A-Za-z]*[oO]|--rcfile|--init-file",
    r"[-+][A-Za-z]+|--(login|noediting|noprofile|norc|posix|restricted|verbose)",
)
_OPTIONS = {
    "bash": _SHELL,
    "sh": _SHELL,
    "python": _Options(
        r"-(?![WX])[A-Za-z]*c.*|-",
        r"-[WX]|--check-hash-based-pycs",
        # the module after `-m` counts as the script
        r"-[bBdEiIOPqRsSuvx]*m?|-[WX].+",
    ),
    "perl": _Options(
        r"-(?![IMm])[A-Za-z0-9]*[eE].*|-",
        r"-(?![FIMimx])[A-Za-z0-9]*I|-I",
        r"-[A-Za-z0-9]+|-[FIMimx].+",
    ),
    "Rscript": _Options(r"-e|-", r"(?!)", r"--[A-Za-z-]+(=.*)?"),
    "node": _Options(
        r"-e|-p|-pe|--eval(=.*)?|--print(=.*)?|-",
        r"-r|--require|--import|-C|--conditions|--env-file",
        r"--[A-Za-z0-9_-]+=.*|--enable-source-maps|--expose[-_]gc"
        r"|--no-deprecation|--no-warnings|--trace-warnings",
    ),
    "java": _Options(
        r"(?!)",
        r"-cp|-classpath|--class-path|-p|--module-path|--upgrade-module-path"
        r"|--(add|limit)-modules|--add-(exports|opens|reads)|--source"
        r"|--enable-native-access",
        r"-[DX].+|-(ea|da|enableassertions|disableassertions)(:.*)?|-esa|-dsa"
        r"|-(agentlib|agentpath|javaagent|splash|verbose):.*|-verbose|-server"
        r"|-client|-jar|-m|--module|--enable-preview|--[a-z-]+=.*",
    ),
}
"""Options of the known interpreters; `(?!)` matches nothing."""

_OTHER = _Options(r"-", r"(?!)", r"-.+")
"""Options of interpreters that only the operator names."""


def _name(path: str) -> str:
    """Get the last component of a path.

    Args:
        path: Path, or a plain name.

    Returns:
        Its last component that isn't empty; empty if it has none.
    """
    return path.rstrip("/").rpartition("/")[2]


def _known(program: str, interpreters: Collection[str]) -> str | None:
    """Get the interpreter that a program is.

    Args:
        program: Name of the program.
        interpreters: Names of interpreters.

    Returns:
        The name as listed, also if the program's has a version (e.g.,
        `python` for `python3.13`); `None` if it is no interpreter.
    """
    for name in (program, program.rstrip(_VERSION)):
        if name in interpreters:
            return name
    return None


def _script(interpreter: str, arguments: Sequence[str]) -> str | None:
    """Get the script (or module) that an interpreter runs.

    Args:
        interpreter: Name of the interpreter, as listed.
        arguments: Its arguments.

    Returns:
        Last path component of the first argument that is neither an option
        nor the value of one; `None` if there is none, if an option before it
        isn't known, if the code is given inline (e.g., `sh -c`) or on the
        standard input, or if an argument before it, or itself, is too long.
    """
    options = _OPTIONS.get(interpreter.rstrip(_VERSION), _OTHER)
    skip = False
    for position, argument in enumerate(arguments):
        if skip:
            skip = False
        elif len(argument) > MAX_LENGTH:
            return None
        elif argument == "--":
            script = "".join(arguments[position + 1 : position + 2])
            return (_name(script) or None) if len(script) <= MAX_LENGTH else None
        elif re.fullmatch(options.code, argument, re.DOTALL):
            # first, as shells take `-ceo pipefail <code>`, too
            return None
        elif re.fullmatch(options.value, argument):
            skip = True
        elif not re.fullmatch(options.flag, argument, re.DOTALL):
            return None if argument.startswith("-") else _name(argument) or None
    return None


def _executor_tool(executor: Any, interpreters: Collection[str]) -> list[str] | None:
    """Get the tool of an executor.

    Args:
        executor: Executor of a TES task.
        interpreters: Names of interpreters.

    Returns:
        Image, program and, for interpreters, script; `None` if the
        executor is invalid, its script is unknown, a name is too long, or
        the program starts another one (cf. `WRAPPERS`), also if it may be
        the collector (any argument with its name).
    """
    if not isinstance(executor, Mapping):
        return None
    image, command = executor.get("image"), executor.get("command")
    if not isinstance(command, list) or not command:
        return None
    if not image or not all(isinstance(part, str) for part in (image, *command)):
        return None
    program = _name(command[0])
    if (
        not program
        or max(len(program), len(image)) > MAX_LENGTH
        or program in WRAPPERS
        or any(_name(part) == COLLECTOR for part in command)
    ):
        return None
    interpreter = _known(program, interpreters)
    if interpreter is None:
        return [image, program]
    script = _script(interpreter, command[1:])
    return None if script is None else [image, program, script]


def _command(executor: Any) -> list[Any]:
    """Get the command of an executor.

    Args:
        executor: Executor of a TES task.

    Returns:
        Its command; empty if it has none.
    """
    command = executor.get("command") if isinstance(executor, Mapping) else None
    return command if isinstance(command, list) else []


def _own_executors(executors: list[Any], volumes: Any) -> list[Any]:
    """Get the executors of a task without what `tes.metrics.usage` added.

    The contract is described in the README of `tes.metrics.usage`; its image
    and volume are settings of that plugin, so both are taken from the task,
    and have to agree wherever they occur.

    Args:
        executors: Executors of the task, at least one.
        volumes: Volumes of the task.

    Returns:
        If the task is wrapped exactly as that plugin does it, the owner's
        executors, with their own commands; otherwise all, as they are (cf.
        `_executor_tool()`, which knows no tool for the collector).
    """
    match _command(executors[0]):
        case [str(program), "install", "--dest", str(directory), "--wrapped", listed]:
            volume = directory.removesuffix("/bin")
        case _:
            return executors
    added = [program, "summary", "--dir", volume, "--wrapped", listed]
    last = executors[-1]
    summary = _command(last) == added and last.get("image") == executors[0].get("image")
    wrapped = executors[1:-1] if summary else executors[1:]
    if (
        program != COLLECTOR
        or volume == directory
        or not isinstance(volumes, list)
        or volumes.count(volume) != 1
        or not wrapped
        or listed != ",".join(str(i) for i in range(1, len(wrapped) + 1))
    ):
        return executors
    own = []
    for index, executor in enumerate(wrapped, 1):
        run = [f"{volume}/bin/{COLLECTOR}", "run", "--executor", str(index)]
        run += ["--out", f"{volume}/{index}.json"]
        command = _command(executor)
        rest = command[len(run) :]
        if rest[:1] == ["--no-marker"]:
            rest = rest[1:]
        if command[: len(run)] != run or rest[:1] != ["--"]:
            return executors
        own.append({"image": executor.get("image"), "command": rest[1:]})
    return own


def task_tool(task: Any, interpreters: Collection[str]) -> str | None:
    """Get the tool that a task runs.

    Args:
        task: TES task, as its owner sent it.
        interpreters: Names of interpreters, whose scripts count too.

    Returns:
        The tools of all executors, in order, as JSON; `None` if one isn't
        known, e.g., as its code is inline (`sh -c`): code differs with each
        file name, so it names no tool, and the interpreter alone would mix
        the tools that it runs. Executors that `tes.metrics.usage` added don't
        count.
    """
    executors = task.get("executors") if isinstance(task, Mapping) else None
    if not isinstance(executors, list) or not executors:
        return None
    own = _own_executors(executors, task.get("volumes"))
    tools = [_executor_tool(executor, interpreters) for executor in own]
    return None if None in tools else json.dumps(tools)
