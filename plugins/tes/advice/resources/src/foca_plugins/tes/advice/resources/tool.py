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

_VERSION = re.compile(r"[0-9.]+$")
"""Version at the end of the name of an interpreter (e.g., `python3.13`)."""


class _Options(NamedTuple):
    """Options of an interpreter that matter for finding its script.

    Attributes:
        code: Pattern of the options that take the code itself, or read it
            from the standard input, so that there is no script.
        value: Pattern of the options that take the next argument as their
            value.
    """

    code: str
    value: str


_SHELL = _Options(
    r"[-+][A-Za-z]*[cs][A-Za-z]*|-",
    r"[-+][A-Za-z]*[oO]|--rcfile|--init-file",
)
_OPTIONS = {
    "bash": _SHELL,
    "sh": _SHELL,
    "python": _Options(r"-(?![WX])[A-Za-z]*c.*|-", r"-[WX]"),
    "perl": _Options(r"-(?![IMm])[A-Za-z0-9]*[eE].*|-", r"-I"),
    "Rscript": _Options(r"-e|-", r"(?!)"),
    "node": _Options(r"-e|-p|-pe|--eval(=.*)?|--print(=.*)?|-", r"-r|--require"),
    "java": _Options(
        r"(?!)",
        r"-cp|-classpath|--class-path|-p|--module-path|--add-modules",
    ),
}
"""Options of the known interpreters; `(?!)` matches nothing."""

_OTHER = _Options(r"-", r"(?!)")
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
    for name in (program, _VERSION.sub("", program)):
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
        nor the value of one; `None` if there is none, or if the code is
        given inline (e.g., `sh -c`) or on the standard input.
    """
    options = _OPTIONS.get(_VERSION.sub("", interpreter), _OTHER)
    skip = False
    for position, argument in enumerate(arguments):
        if skip:
            skip = False
        elif argument == "--":
            rest = arguments[position + 1 :]
            return (_name(rest[0]) or None) if rest else None
        elif re.fullmatch(options.value, argument):
            skip = True
        elif re.fullmatch(options.code, argument, re.DOTALL):
            return None
        elif not argument.startswith(("-", "+")):
            return _name(argument) or None
    return None


def _executor_tool(executor: Any, interpreters: Collection[str]) -> list[str] | None:
    """Get the tool of an executor.

    Args:
        executor: Executor of a TES task.
        interpreters: Names of interpreters.

    Returns:
        Image, program and, for interpreters, script; `None` if the
        executor is invalid or its script is unknown.
    """
    if not isinstance(executor, Mapping):
        return None
    image, command = executor.get("image"), executor.get("command")
    if not isinstance(command, list) or not command:
        return None
    if not image or not all(isinstance(part, str) for part in (image, *command)):
        return None
    program = _name(command[0])
    if not program:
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
