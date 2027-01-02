"""The tool that a TES task runs, as the key of its statistics.

Only tasks of the same tool say anything about each other's needs. The tool
is taken from the executors as the owner sent them: per executor, the image
as given and the program of the command; for interpreters (e.g., `python`),
also the script, so that different scripts don't share advice. No other
arguments count, and the caller stores the result as a hash only.
"""

from collections.abc import Collection, Mapping, Sequence
import json
import re
from typing import Any, NamedTuple

INTERPRETERS = ("python", "Rscript", "bash", "sh", "perl", "java", "node")
"""Programs that run scripts, by default; without version, cf. `_known()`."""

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
        executor is invalid, its script is unknown, or a name is too long.
    """
    if not isinstance(executor, Mapping):
        return None
    image, command = executor.get("image"), executor.get("command")
    if not isinstance(command, list) or not command:
        return None
    if not image or not all(isinstance(part, str) for part in (image, *command)):
        return None
    program = _name(command[0])
    if not program or max(len(program), len(image)) > MAX_LENGTH:
        return None
    interpreter = _known(program, interpreters)
    if interpreter is None:
        return [image, program]
    script = _script(interpreter, command[1:])
    return None if script is None else [image, program, script]


def task_tool(task: Any, interpreters: Collection[str]) -> str | None:
    """Get the tool that a task runs.

    Args:
        task: TES task, as its owner sent it.
        interpreters: Names of interpreters, whose scripts count too.

    Returns:
        The tools of all executors, in order, as JSON; `None` if one isn't
        known, e.g., as its code is inline (`sh -c`): code differs with each
        file name, so it names no tool, and the interpreter alone would mix
        the tools that it runs.
    """
    executors = task.get("executors") if isinstance(task, Mapping) else None
    if not isinstance(executors, list) or not executors:
        return None
    tools = [_executor_tool(executor, interpreters) for executor in executors]
    return None if None in tools else json.dumps(tools)
