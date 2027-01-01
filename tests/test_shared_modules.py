"""Tests that the copies of modules shared by plugins stay the same.

Plugins are distributions of their own, so helpers that several plugins
need are copied into each of them rather than shared through a library
distribution. Each copy must be identical, so that a fix of one reaches
all. The tests of shared modules are copied too: they must be identical
apart from the import path of the plugin's package.
"""

import re

import pytest

from scripts.packages import ROOT

SHARED = {
    "attach.py": "plugins/wes/workflow/*/src/foca_plugins/wes/workflow/*",
    "grading.py": (
        "plugins/*/metrics/energy-label/src/foca_plugins/*/metrics/energy_label"
    ),
    "live.py": "plugins/*/routing/carbon/src/foca_plugins/*/routing/carbon",
    "ranking.py": "plugins/*/routing/carbon/src/foca_plugins/*/routing/carbon",
}
"""Shared modules (file names) and the pattern of the packages with a copy;
every module of that name in those packages is a copy."""


SHARED_TESTS = {
    "test_grading.py": (
        "plugins/*/metrics/energy-label/tests",
        r"foca_plugins\.[a-z0-9_]+\.metrics\.energy_label",
    ),
    "test_live.py": (
        "plugins/*/routing/carbon/tests",
        r"foca_plugins\.[a-z0-9_]+\.routing\.carbon",
    ),
    "test_ranking.py": (
        "plugins/*/routing/carbon/tests",
        r"foca_plugins\.[a-z0-9_]+\.routing\.carbon",
    ),
}
"""Tests of shared modules (file names), with the pattern of the directories
with a copy and a regular expression of the import path that differs
between the copies."""


@pytest.mark.parametrize(("name", "pattern"), SHARED.items())
def test_copies_are_identical(name: str, pattern: str) -> None:
    """Every copy of a shared module has the same content.

    Args:
        name: File name of the module.
        pattern: Glob pattern of the packages with a copy.
    """
    copies = {
        path: path.read_bytes() for path in sorted(ROOT.glob(f"{pattern}/{name}"))
    }
    assert len(copies) >= 2
    first = next(iter(copies.values()))
    assert [str(p) for p, content in copies.items() if content != first] == []


@pytest.mark.parametrize(("name", "spec"), SHARED_TESTS.items())
def test_test_copies_are_identical(name: str, spec: tuple[str, str]) -> None:
    """Every copy of a shared test module is the same, but for its imports.

    Args:
        name: File name of the test module.
        spec: Glob pattern of the directories with a copy, and a regular
            expression of the import path that differs between the copies.
    """
    pattern, import_path = spec
    copies = {
        path: re.sub(import_path, "<package>", path.read_text())
        for path in sorted(ROOT.glob(f"{pattern}/{name}"))
    }
    assert len(copies) >= 2
    first = next(iter(copies.values()))
    assert "<package>" in first
    assert [str(p) for p, content in copies.items() if content != first] == []
