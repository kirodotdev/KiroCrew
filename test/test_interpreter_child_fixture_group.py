"""A shared fixture that starts a Python child keeps its cases on one xdist worker.

pytest builds a module-, package- or session-scoped fixture once PER WORKER, so a module
whose cases ``--dist loadgroup`` spreads over the workers starts one copy of the child in
each of them, all at once. A child that imports the package costs hundreds of megabytes,
and several of them together exhaust a Windows runner's memory. An ``xdist_group`` mark
on the module (or on every case that requests the fixture) sends those cases to one
worker, so the child starts once.

testing-conventions.md, "A real interpreter child is started once per module, not once
per test", is the rule; this test holds new modules to it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import source_corpus

_TEST_DIR = Path(__file__).resolve().parent

#: Calls that start a child process, keyed by the module they are called on.
_SPAWNERS = {
    "subprocess": frozenset({"run", "Popen", "check_output", "check_call", "call"}),
    "asyncio": frozenset({"create_subprocess_exec"}),
}

#: Fixture scopes pytest builds once per worker rather than once per test.
_SHARED_SCOPES = frozenset({"module", "package", "session"})

#: Modules that broke the rule before it was checked. Only shrinks: group the module
#: and delete its row.
_KNOWN_UNGROUPED: frozenset[str] = frozenset(
    {
        "test_codex_session_mcp.py",
        "test_pi_real_adapter.py",
        "test_review_diff.py",
    }
)

_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _is_group_mark(node: ast.expr) -> bool:
    return any(isinstance(n, ast.Attribute) and n.attr == "xdist_group" for n in ast.walk(node))


def _shared_scope(fn: _Function) -> bool:
    for dec in fn.decorator_list:
        if not isinstance(dec, ast.Call) or not ast.unparse(dec.func).endswith("fixture"):
            continue
        for keyword in dec.keywords:
            value = keyword.value
            if keyword.arg == "scope" and isinstance(value, ast.Constant):
                if value.value in _SHARED_SCOPES:
                    return True
    return False


def _spawns(fn: _Function) -> bool:
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        receiver = node.func.value
        if isinstance(receiver, ast.Name) and node.func.attr in _SPAWNERS.get(receiver.id, ()):
            return True
    return False


def _names_the_interpreter(fn: _Function, aliases: set[str]) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Attribute) and ast.unparse(node) == "sys.executable":
            return True
        if isinstance(node, ast.Name) and node.id in aliases:
            return True
    return False


def _reaches_a_child(fn: _Function, functions: dict[str, _Function], aliases: set[str]) -> bool:
    """Whether *fn* and the module-level functions it calls start a Python child.

    shortcut: the interpreter and the spawn call may sit in different functions of the
    call chain (a fixture builds the argv, a helper runs it), so a chain that names
    ``sys.executable`` for some other purpose and spawns another program also counts;
    upgrade to tracking the argv when such a module needs to leave the baseline.
    """
    seen = {fn.name}
    pending = [fn]
    spawns = names = False
    while pending:
        current = pending.pop()
        spawns = spawns or _spawns(current)
        names = names or _names_the_interpreter(current, aliases)
        for node in ast.walk(current):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                name = node.func.id
                if name in functions and name not in seen:
                    seen.add(name)
                    pending.append(functions[name])
    return spawns and names


def _interpreter_aliases(tree: ast.Module) -> set[str]:
    """Module-level names bound to ``sys.executable`` (``PY = sys.executable``)."""
    return {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign) and ast.unparse(node.value) == "sys.executable"
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _module_is_grouped(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            if _is_group_mark(value):
                return True
    return False


def _consumers_are_grouped(tree: ast.Module, fixture: str) -> bool:
    """Whether every test requesting *fixture* directly carries an ``xdist_group`` mark."""
    consumers = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test")
        and fixture in {arg.arg for arg in node.args.args}
    ]
    return bool(consumers) and all(
        any(_is_group_mark(dec) for dec in node.decorator_list) for node in consumers
    )


def violates(text: str) -> bool:
    """A shared-scope fixture starts a Python child and its cases are not grouped."""
    tree = ast.parse(text)
    if _module_is_grouped(tree):
        return False
    functions = {
        n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    aliases = _interpreter_aliases(tree)
    return any(
        _shared_scope(fn)
        and _reaches_a_child(fn, functions, aliases)
        and not _consumers_are_grouped(tree, fn.name)
        for fn in functions.values()
    )


@pytest.fixture(scope="module")
def violating_modules() -> set[str]:
    """The top-level ``test_*.py`` modules that break the rule.

    shortcut: subdirectories and ``conftest.py`` files are not scanned; widen the filter
    when a shared child fixture lands in one of them.
    """
    scopes = [f"{quote}{scope}{quote}" for scope in sorted(_SHARED_SCOPES) for quote in "\"'"]
    interpreter = source_corpus.attribute("executable")
    words = (interpreter, "subprocess", "fixture", "scope", scopes)
    return {
        path.name
        for path, text in source_corpus.texts_with(*words, under="test")
        if path.parent == _TEST_DIR and path.name.startswith("test_") and violates(text)
    }


_CHILD_FIXTURE = """
import subprocess, sys
import pytest

def _spawn(argv):
    return subprocess.run(argv, check=True)

@pytest.fixture(scope="module")
def verdicts():
    return _spawn([sys.executable, "-c", "pass"])

def test_one(verdicts):
    pass

def test_two(verdicts):
    pass
"""

_GROUP = "@pytest.mark.xdist_group(name='g')\n"


@pytest.mark.parametrize(
    ("text", "expected", "why"),
    [
        (_CHILD_FIXTURE, True, "a fixture whose helper spawns the argv it builds"),
        (
            _CHILD_FIXTURE.replace("[sys.executable,", "[PY,").replace(
                "import pytest\n", "import pytest\nPY = sys.executable\n"
            ),
            True,
            "the interpreter through a module-level alias",
        ),
        (
            _CHILD_FIXTURE.replace('scope="module"', "scope = 'session'"),
            True,
            "a session scope spelled with spaces",
        ),
        (
            _CHILD_FIXTURE.replace("def test_two", _GROUP + "def test_two"),
            True,
            "one grouped consumer beside an ungrouped one",
        ),
        (
            _CHILD_FIXTURE + "pytestmark = pytest.mark.xdist_group(name='g')\n",
            False,
            "the same module with a module-level group",
        ),
        (
            _CHILD_FIXTURE.replace("def test_", _GROUP + "def test_"),
            False,
            "every consumer grouped",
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
        (
            _CHILD_FIXTURE.replace("subprocess.run(argv, check=True)", "runner.run(argv)"),
            False,
            "a run() that is not subprocess.run",
        ),
    ],
)
def test_the_detector_answers_both_ways(text: str, expected: bool, why: str) -> None:
    assert violates(text) is expected, why


def test_no_unlisted_module_starts_a_shared_interpreter_child_ungrouped(
    violating_modules: set[str],
) -> None:
    unlisted = sorted(violating_modules - _KNOWN_UNGROUPED)
    assert unlisted == [], (
        f"{unlisted}: a module-, package- or session-scoped fixture starts a Python child, "
        "and pytest builds it once per worker, so the child runs once per worker at the "
        "same time. Add pytestmark = pytest.mark.xdist_group(name='<module>') so one "
        "worker runs the module (testing-conventions.md, 'A real interpreter child is "
        "started once per module, not once per test')."
    )


def test_the_baseline_names_only_modules_that_still_break_the_rule(
    violating_modules: set[str],
) -> None:
    stale = sorted(_KNOWN_UNGROUPED - violating_modules)
    assert stale == [], f"{stale} no longer break the rule; delete them from _KNOWN_UNGROUPED"
