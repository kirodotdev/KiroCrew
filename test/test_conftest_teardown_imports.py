"""No per-test teardown in a conftest imports a module.

``_a_shared_monkeypatch_first`` builds the shared ``monkeypatch`` before every other
function-scoped fixture and guard, so it is undone after their teardowns, and a test's
``monkeypatch.setitem(sys.modules, ...)`` still holds while they run. An import there
resolves against the test's stand-in, or raises ``import of kiro_crew halted; None in
sys.modules`` when the module was not imported earlier in that worker, so whether the
teardown fails depends on which test the worker ran first. A teardown reads the module
it resets through ``sys.modules.get`` (a module never imported has nothing to reset) or
binds it before its ``yield``.

The scan reads every conftest and conftest part the checkout holds and refuses an
import written where it can run after a ``yield`` of a function-scoped generator,
whatever decorator makes it a fixture or a guard. A generator with a wider ``scope=``
tears down after the tests it served have undone their patches, so it is left out.

shortcut: ``pytest_*`` hook implementations are left out too, though the code after
the ``yield`` of a setup, call or makereport wrapper also runs while the test's patches
hold; scan those wrappers once one of them gains an import there.

shortcut: an import inside a helper the teardown calls is not followed
(``check_read_budget``'s is safe, since its fixture binds the module before the
``yield``); follow same-file calls once a helper imports a module nothing binds first.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import source_corpus

#: Fixture scopes that tear down only after every test they served has been undone.
_WIDE_SCOPES = frozenset({"session", "package", "module", "class"})

#: Nodes whose body does not run where they are written.
_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

_IMPORT_CALLS = frozenset({"importlib.import_module", "import_module", "__import__"})


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_hook(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return func.name.startswith("pytest_") or any(
        _dotted(d.func if isinstance(d, ast.Call) else d) in {"pytest.hookimpl", "hookimpl"}
        for d in func.decorator_list
    )


def _scope(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    for decorator in func.decorator_list:
        if isinstance(decorator, ast.Call) and _dotted(decorator.func) in {
            "pytest.fixture",
            "fixture",
        }:
            for keyword in decorator.keywords:
                if keyword.arg == "scope" and isinstance(keyword.value, ast.Constant):
                    return str(keyword.value.value)
    return "function"


def _own_nodes(node: ast.AST):
    """Every node under *node* that runs where it is written."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(c for c in ast.iter_child_nodes(current) if not isinstance(c, _NESTED))


def _yields(nodes: list[ast.stmt]) -> bool:
    return any(isinstance(n, (ast.Yield, ast.YieldFrom)) for s in nodes for n in _own_nodes(s))


def _imports(nodes: list[ast.stmt]) -> list[int]:
    return [
        n.lineno
        for s in nodes
        for n in _own_nodes(s)
        if isinstance(n, (ast.Import, ast.ImportFrom))
        or (isinstance(n, ast.Call) and _dotted(n.func) in _IMPORT_CALLS)
    ]


def _block(statements: list[ast.stmt], yielded: bool, found: list[int]) -> bool:
    """Record the imports in *statements* that run after a yield.

    Returns whether control can leave the end of the block having yielded."""
    for statement in statements:
        if yielded:
            found += _imports([statement])
        else:
            yielded = _statement(statement, found)
        if isinstance(statement, (ast.Return, ast.Raise)):
            return False
    return yielded


def _statement(statement: ast.stmt, found: list[int]) -> bool:
    if isinstance(statement, _NESTED):
        return False
    if isinstance(statement, ast.If):
        in_body = _block(statement.body, False, found)
        return _block(statement.orelse, False, found) or in_body
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return _block(statement.body, False, found)
    if isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
        if _yields(statement.body):
            found += _imports([statement])
            return True
        _block(statement.body, False, found)
        _block(statement.orelse, False, found)
        return False
    if isinstance(statement, ast.Try):
        body_yields = _yields(statement.body)
        yielded = _block(statement.body, False, found)
        for handler in statement.handlers:
            if body_yields:
                found += _imports(handler.body)
            else:
                yielded = _block(handler.body, False, found) or yielded
        yielded = _block(statement.orelse, yielded, found) or yielded
        if body_yields:
            found += _imports(statement.finalbody)
        else:
            _block(statement.finalbody, False, found)
        return yielded
    if isinstance(statement, ast.Match):
        return any([_block(case.body, False, found) for case in statement.cases])
    return _yields([statement])


def teardown_imports(source: str) -> list[tuple[str, int]]:
    """Each ``(function, line)`` of an import a per-test generator runs after a yield."""
    found: list[tuple[str, int]] = []
    for func in ast.walk(ast.parse(source)):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not _yields(func.body) or _scope(func) in _WIDE_SCOPES or _is_hook(func):
            continue
        lines: list[int] = []
        _block(func.body, False, lines)
        found += [(func.name, line) for line in lines]
    return found


def _conftests() -> list[Path]:
    return sorted(
        path
        for path in source_corpus.repo_files()
        if path.name.startswith("conftest") and path.suffix == ".py"
    )


def test_the_scan_reads_both_suite_conftests_and_their_parts():
    names = {path.relative_to(source_corpus.repo_root()).as_posix() for path in _conftests()}
    assert {"conftest.py", "test/conftest.py", "test/conftest_resets.py"} <= names


def test_no_conftest_teardown_imports_a_module():
    root = source_corpus.repo_root()
    offenders = [
        f"{path.relative_to(root).as_posix()}:{line} {function}"
        for path in _conftests()
        for function, line in teardown_imports(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "these per-test teardowns import a module, which runs while the test's own "
        "sys.modules patches still hold; read the module through sys.modules.get or "
        "bind it before the yield:\n" + "\n".join(offenders)
    )


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("def f():\n    yield\n    import os\n", id="after-the-yield"),
        pytest.param(
            "def f():\n    try:\n        yield\n    finally:\n        from a import b\n",
            id="in-the-finally",
        ),
        pytest.param(
            "def f():\n    with ctx():\n        yield\n    import_module('a')\n",
            id="after-a-with-block",
        ),
        pytest.param(
            "@per_test_guard\ndef f():\n    yield\n    importlib.import_module('a')\n",
            id="in-a-guard",
        ),
    ],
)
def test_an_import_that_runs_at_teardown_is_found(source):
    assert len(teardown_imports(source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("def f():\n    import os\n    yield\n", id="before-the-yield"),
        pytest.param(
            "def f(other):\n    if other:\n        yield 1\n        return\n"
            "    import os\n    yield 2\n",
            id="before-the-yield-of-its-own-branch",
        ),
        pytest.param(
            "@pytest.fixture(scope='session')\ndef f():\n    yield\n    import os\n",
            id="a-session-fixture",
        ),
        pytest.param(
            "def f():\n    yield\n    module = sys.modules.get('a')\n", id="a-sys-modules-read"
        ),
        pytest.param(
            "@pytest.hookimpl(wrapper=True)\ndef pytest_runtest_teardown(item):\n"
            "    yield\n    import os\n",
            id="a-hook-wrapper",
        ),
    ],
)
def test_setup_imports_wide_scope_teardowns_and_sys_modules_reads_are_allowed(source):
    assert teardown_imports(source) == []
