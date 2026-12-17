"""A module-scoped fixture that starts a Python child puts its module in one xdist group.

pytest builds a module-scoped (or session-scoped) fixture once PER WORKER, so a module
whose cases ``--dist loadgroup`` spreads over eight workers starts up to eight copies of
the child at once. A child that imports the package is hundreds of megabytes; eight of
them on a loaded Windows shard ran the runner out of memory, and every case of
``test_mirrored_owner_storage.py`` errored with the child's ``MemoryError``. An
``xdist_group`` mark sends the module to one worker, so the child starts once.

testing-conventions.md, "A real interpreter child is started once per module, not once
per test", is the rule; this test holds new modules to it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_TEST_DIR = Path(__file__).resolve().parent

#: Calls that start a child process.
_SPAWNERS = frozenset({"run", "Popen", "check_output", "check_call", "create_subprocess_exec"})

#: Fixture scopes pytest builds once per worker rather than once per test.
_SHARED_SCOPES = frozenset({"module", "package", "session"})

#: Modules that broke the rule before it was checked. Only shrinks: group the module
#: and delete its row.
_KNOWN_UNGROUPED: frozenset[str] = frozenset(
    {
        "test_aiohttp39_imports.py",
        "test_cli_lazy_command_modules.py",
        "test_pi_real_adapter.py",
        "test_review_diff.py",
        "test_spawn_tools_without_manager.py",
    }
)


def _shared_scope(fn: ast.FunctionDef) -> bool:
    for dec in fn.decorator_list:
        if not isinstance(dec, ast.Call) or not ast.unparse(dec.func).endswith("fixture"):
            continue
        for keyword in dec.keywords:
            value = keyword.value
            if keyword.arg == "scope" and isinstance(value, ast.Constant):
                if value.value in _SHARED_SCOPES:
                    return True
    return False


def _starts_interpreter(fn: ast.FunctionDef) -> bool:
    if "sys.executable" not in ast.unparse(fn):
        return False
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _SPAWNERS
        for node in ast.walk(fn)
    )


def _called_names(fn: ast.FunctionDef) -> set[str]:
    return {
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def _reaches_a_child(fn: ast.FunctionDef, functions: dict[str, ast.FunctionDef]) -> bool:
    """Whether *fn*, or a module-level function it calls (transitively), starts one."""
    seen: set[str] = set()
    pending = [fn]
    while pending:
        current = pending.pop()
        if _starts_interpreter(current):
            return True
        for name in _called_names(current) - seen:
            seen.add(name)
            if name in functions:
                pending.append(functions[name])
    return False


def violates(text: str) -> bool:
    """A shared-scope fixture starts a Python child and the module carries no group."""
    if "sys.executable" not in text or "scope=" not in text:
        return False
    tree = ast.parse(text)
    if any(isinstance(n, ast.Attribute) and n.attr == "xdist_group" for n in ast.walk(tree)):
        return False
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    return any(
        _shared_scope(fn) and _reaches_a_child(fn, functions) for fn in functions.values()
    )


def _violating_modules() -> set[str]:
    return {
        path.name
        for path in _TEST_DIR.glob("test_*.py")
        if violates(path.read_text(encoding="utf-8", errors="replace"))
    }


_CHILD_FIXTURE = """
import subprocess, sys
import pytest

def _spawn():
    return subprocess.run([sys.executable, "-c", "pass"], check=True)

@pytest.fixture(scope="module")
def verdicts():
    return _spawn()
"""


@pytest.mark.parametrize(
    ("text", "expected", "why"),
    [
        (_CHILD_FIXTURE, True, "a module fixture reaching a child through a helper"),
        (
            "import pytest\npytestmark = pytest.mark.xdist_group(name='g')\n" + _CHILD_FIXTURE,
            False,
            "the same module with a group",
        ),
        (
            _CHILD_FIXTURE.replace('scope="module"', 'scope="function"'),
            False,
            "a function-scoped fixture, which starts one child per test anyway",
        ),
        (
            _CHILD_FIXTURE.replace("sys.executable", "'node'"),
            False,
            "a child that is not this interpreter",
        ),
    ],
)
def test_the_detector_answers_both_ways(text: str, expected: bool, why: str) -> None:
    assert violates(text) is expected, why


def test_no_unlisted_module_starts_a_shared_interpreter_child_ungrouped() -> None:
    unlisted = sorted(_violating_modules() - _KNOWN_UNGROUPED)
    assert unlisted == [], (
        f"{unlisted}: a module- or session-scoped fixture starts a Python child, and "
        "pytest builds it once per worker, so the child runs once per worker at the same "
        "time. Add pytestmark = pytest.mark.xdist_group(name='<module>') so one worker "
        "runs the module (testing-conventions.md, 'A real interpreter child is started "
        "once per module, not once per test')."
    )


def test_the_baseline_names_only_modules_that_still_break_the_rule() -> None:
    stale = sorted(_KNOWN_UNGROUPED - _violating_modules())
    assert stale == [], f"{stale} no longer break the rule; delete them from _KNOWN_UNGROUPED"
