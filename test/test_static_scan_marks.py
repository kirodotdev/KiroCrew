"""Contract tests for the ``static_scan`` mark (test/static-scan-tests.txt, applied in test/conftest_floor_reporting.py).

Pinned:

* LIST -- every entry names one test function that exists, in a test file that exists;
  the entries are sorted and unique.
* DEFINITION -- a listed test asks for no fixture that touches the host and names no
  process, temporary path, environment or platform in its own body.
* MARK -- the collection hook marks every parameter of a listed test, with or without an
  xdist group tag, and nothing else; the mark is registered.
* WINDOWS -- only the Windows shards' full and selected runs deselect the mark; the
  reduced and leaf runs keep it, and no other job names it.
"""

from __future__ import annotations

import ast
import configparser
import functools
import re
from pathlib import Path
from types import SimpleNamespace

import conftest_floor_reporting as floor
import pytest

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
LIST = ROOT / "test" / floor.STATIC_SCAN_LIST


def _listed() -> list[str]:
    """The list's entries, read by the same reader the collection hook uses."""
    entries = floor._list_entries(floor.STATIC_SCAN_LIST)
    assert entries is not None, f"{LIST} is missing"
    return entries


#: Fixtures a static scan never asks for: each one reaches the host.
HOST_FIXTURES = frozenset(
    {
        "tmp_path",
        "tmpdir",
        "tmp_path_factory",
        "tmpdir_factory",
        "monkeypatch",
        "capsys",
        "capfd",
        "caplog",
    }
)
#: Names a static scan's own body never uses: a process, a temporary path, the
#: environment, the platform, a socket or a working directory.
HOST_NAMES = frozenset(
    {
        "subprocess",
        "Popen",
        "spawn",
        "fork",
        "run_cli",
        "socket",
        "environ",
        "getenv",
        "platform",
        "platform_compat",
        "chdir",
        "mkdtemp",
        "TemporaryDirectory",
        "NamedTemporaryFile",
        "tmp_path",
        "tmpdir",
        "monkeypatch",
    }
)


@functools.cache
def _tree(module: str) -> ast.Module:
    return ast.parse((ROOT / module).read_text(encoding="utf-8"))


def _function(nodeid: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """The one definition *nodeid* names: ``path::name`` or ``path::Class::name``."""
    module, *scope = nodeid.split("::")
    body: list[ast.stmt] = _tree(module).body
    found: ast.AST | None = None
    for name in scope:
        found = next((node for node in body if getattr(node, "name", None) == name), None)
        assert found is not None, f"{nodeid}: no {name!r} in {module}"
        body = getattr(found, "body", [])
    assert isinstance(found, (ast.FunctionDef, ast.AsyncFunctionDef)), f"{nodeid}: not a function"
    return found


def _parametrized(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The argument names the function's own ``parametrize`` marks supply."""
    names: set[str] = set()
    for decorator in fn.decorator_list:
        if not (
            isinstance(decorator, ast.Call) and ast.unparse(decorator.func).endswith("parametrize")
        ):
            continue
        first = decorator.args[0] if decorator.args else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            names.update(part.strip() for part in first.value.split(","))
        elif isinstance(first, (ast.Tuple, ast.List)):
            names.update(
                e.value
                for e in first.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    return names


# -- LIST -----------------------------------------------------------------------


def test_the_list_is_read_by_the_one_reader_the_other_node_id_lists_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "x.txt").write_text(
        "# heading\n\ntest/test_a.py::test_one\n  test/test_b.py::C::test_two  \n   \n",
        encoding="utf-8",
    )
    monkeypatch.setattr(floor, "_REPO_ROOT", tmp_path)
    assert floor._list_entries("x.txt") == [
        "test/test_a.py::test_one",
        "test/test_b.py::C::test_two",
    ]
    assert floor._list_entries("absent.txt") is None


def test_every_entry_names_one_test_function_that_exists() -> None:
    entries = sorted(_listed())
    assert entries, "the list is empty: nothing leaves Windows"
    for nodeid in entries:
        module = nodeid.split("::", 1)[0]
        assert re.fullmatch(
            r"test/test_[A-Za-z0-9_]+\.py", module
        ), f"{nodeid}: not a test file under test/"
        assert (ROOT / module).is_file(), f"{nodeid}: {module} does not exist"
        assert _function(nodeid).name.startswith("test_"), f"{nodeid}: not a test function"


def test_the_entries_are_sorted_and_unique() -> None:
    lines = [
        line.split("#", 1)[0].strip() for line in LIST.read_text(encoding="utf-8").splitlines()
    ]
    entries = [line for line in lines if line]
    assert entries == sorted(set(entries)), "keep test/static-scan-tests.txt sorted, one entry each"


# -- DEFINITION -----------------------------------------------------------------


def test_no_listed_test_asks_for_a_fixture_that_touches_the_host() -> None:
    wrong = {}
    for nodeid in sorted(_listed()):
        fn = _function(nodeid)
        asked = {a.arg for a in fn.args.args + fn.args.kwonlyargs} - _parametrized(fn)
        if asked & HOST_FIXTURES:
            wrong[nodeid] = sorted(asked & HOST_FIXTURES)
    assert not wrong, f"a static scan asks for a host fixture: {wrong}"


def _reached(nodeid: str) -> list[ast.AST]:
    """The test's function and every module-level function of its module it calls, transitively.

    Helpers imported from another module are not followed: the shared corpus readers
    (``test/source_corpus.py``) list the checkout and have tests of their own.
    """
    module = nodeid.split("::", 1)[0]
    top = {
        node.name: node
        for node in _tree(module).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    seen: list[ast.AST] = []
    todo: list[ast.AST] = [_function(nodeid)]
    while todo:
        fn = todo.pop()
        if fn in seen:
            continue
        seen.append(fn)
        for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
            if isinstance(call.func, ast.Name) and call.func.id in top:
                todo.append(top[call.func.id])
    return seen


def test_no_listed_test_names_a_process_a_temporary_path_or_the_platform() -> None:
    wrong = {}
    for nodeid in sorted(_listed()):
        used: set[str] = set()
        for fn in _reached(nodeid):
            used |= {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            used |= {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
        if used & HOST_NAMES:
            wrong[nodeid] = sorted(used & HOST_NAMES)
    assert (
        not wrong
    ), f"a static scan, or a helper of its module it calls, reaches the host: {wrong}"


# -- MARK -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nodeid", "marked"),
    [
        pytest.param("{listed}", True, id="listed"),
        pytest.param("{listed}[a-1]", True, id="a parameter of a listed test"),
        pytest.param("{listed}@tree_scan_x", True, id="an xdist group tag"),
        pytest.param("{listed}[a-1]@tree_scan_x", True, id="a parameter and a group tag"),
        pytest.param("{listed}_and_more", False, id="a longer name"),
        pytest.param("test/test_static_scan_marks.py::test_nothing", False, id="not listed"),
    ],
)
def test_the_hook_marks_a_listed_test_and_each_of_its_parameters_only(
    nodeid: str, marked: bool
) -> None:
    added: list[pytest.MarkDecorator] = []
    item = SimpleNamespace(nodeid=nodeid.format(listed=min(_listed())), add_marker=added.append)
    floor._apply_static_scan_mark([item])
    assert [m.name for m in added] == (["static_scan"] if marked else [])


def test_the_mark_is_registered() -> None:
    config = configparser.ConfigParser()
    config.read(ROOT / "setup.cfg", encoding="utf-8")
    names = [
        line.split(":", 1)[0].strip() for line in config["tool:pytest"]["markers"].splitlines()
    ]
    assert "static_scan" in names


# -- WINDOWS --------------------------------------------------------------------


def _job(text: str, name: str) -> str:
    """The text of one top-level job in a workflow, up to the next job."""
    start = re.search(rf"^  {re.escape(name)}:\n", text, re.M)
    assert start is not None, f"no job {name}"
    end = re.search(r"^  [A-Za-z0-9_-]+:\n", text[start.end() :], re.M)
    return text[start.start() : start.end() + (end.start() if end else len(text))]


def test_only_the_windows_full_and_selected_runs_deselect_the_mark() -> None:
    text = CI.read_text(encoding="utf-8")
    windows = _job(text, "backend-test-windows")
    expressions = re.findall(r'-m "([^"]*)"', windows)
    deselecting = [e for e in expressions if "static_scan" in e]
    assert deselecting == ["not real_venv and not static_scan"] * 2, expressions
    # A selected run takes the tests the full run would, and the same commit's Linux
    # shards run the marked ones. The reduced and leaf runs name whole files.
    selected, full = (
        m.group()
        for m in re.finditer(r"python -m pytest(?:[^\n]*\\\n)*[^\n]*", windows)
        if "static_scan" in m.group()
    )
    assert "--file-shard-pins scripts/ci_file_shard_pins_windows.txt" in full
    assert "--file-shard-targets" not in full
    assert '--file-shard-targets-sha256="$SELECTED_SHA256"' in selected
    assert text.count("static_scan") == windows.count(
        "static_scan"
    ), "only the Windows job names the mark"
