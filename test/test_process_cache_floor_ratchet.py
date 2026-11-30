"""Ratchet: a new module-level cache in ``src/kiro_crew`` ships its per-test reset.

A module-level dict, set or list a production function fills (a store cache, a
memo) outlives the test that filled it, so the next test on the same xdist worker
inherits it -- D11 in ``docs/system-specs/common/testing-conventions.md``. Two such
leaks in one week reached CI as order-dependent reds: a vault read-audit cache, and
``context._memory_stores``, whose default store aimed later tests' writes at an eval
run's deleted temp directory.

This counts two shapes. A module-level assignment of an empty mutable container
(``{}``, ``set()``, ``dict()``, ``OrderedDict()``, ...) to a name containing
``cache``, ``stores`` or ``memo``. And a scalar memo, whatever its name: a
module-level ``_NAME = None`` (annotated or not) that a function in the same module
rebinds through ``global _NAME`` to something other than ``None``, as
``agent_parts.kirocrew_launcher._KIROCREW_BIN`` keeps the first resolved launcher.
Each must be reset by the test floor: its name and its module's name both appear
in ``conftest.py`` or ``test/conftest*.py``. The ones that had no reset when each
shape was first counted are listed in :data:`BASELINE_FILE`; that list only
shrinks. A value that cannot leak between tests (filled once from constants, keyed
by something no test changes, a worker pool or lock holding no per-test data) says
so on its line with ``# process-cache-ok: <reason>``.

``python test/test_process_cache_floor_ratchet.py --write-baseline`` drops lines
that are now reset or gone; it never adds one.
"""

from __future__ import annotations

import ast
import functools
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "kiro_crew"
BASELINE_FILE = Path(__file__).resolve().parent / "process_cache_floor_baseline.txt"
FLOOR_FILES = (REPO_ROOT / "conftest.py", *sorted((REPO_ROOT / "test").glob("conftest*.py")))

_HEADER = """\
# Module-level caches and scalar memos under src/kiro_crew with no per-test reset in
# the test floor when the process-cache ratchet first counted their shape. Read by
# test/test_process_cache_floor_ratchet.py;
# one "<path under src/kiro_crew/>::<name>" per line.
# RATCHET: only delete lines. A new cache gets a reset in test/conftest_resets.py.
"""

_NAME = re.compile(r"cache|stores|memo", re.IGNORECASE)
_OK = re.compile(r"#\s*process-cache-ok:\s*\S.{9,}")
_CONTAINERS = {
    "dict",
    "set",
    "list",
    "OrderedDict",
    "defaultdict",
    "WeakValueDictionary",
    "WeakKeyDictionary",
}


def _is_empty_container(value: ast.expr | None) -> bool:
    if isinstance(value, ast.Dict):
        return not value.keys
    if isinstance(value, (ast.Set, ast.List)):
        return not value.elts
    if isinstance(value, ast.Call):
        func = value.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        return name in _CONTAINERS
    return False


@functools.lru_cache(maxsize=1)
def _parse(source: str) -> ast.Module | None:
    """Parse once per file: both scanners read the same source back to back."""
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def caches_in(source: str) -> list[tuple[int, str]]:
    """``(line, name)`` for each module-level cache-named mutable container."""
    if not _NAME.search(source):
        return []
    tree = _parse(source)
    if tree is None:
        return []
    lines = source.splitlines()
    out: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if not _is_empty_container(value) or _OK.search(lines[node.lineno - 1]):
            continue
        out.extend(
            (node.lineno, t.id) for t in targets if isinstance(t, ast.Name) and _NAME.search(t.id)
        )
    return out


def _is_none(value: ast.expr | None) -> bool:
    return isinstance(value, ast.Constant) and value.value is None


# A cheap text pass first: only a file where a ``global`` name also appears on an
# unindented line is parsed; the AST then decides whether that line binds ``None``.
_GLOBAL_LINE = re.compile(r"^[^\n#]*?\bglobal[ \t]+([\w \t,]+)", re.M)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _own_nodes(func: ast.AST) -> list[ast.AST]:
    """The nodes of *func*'s own scope: a nested def or class is its own scope."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return out


def _functions_declaring(
    tree: ast.Module, source: str, candidates: set[str]
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The functions whose span holds a ``global`` line naming one of *candidates*.

    Only the nodes whose line span holds such a line are descended into, so a large
    module with one memo costs a few nodes instead of a whole-tree walk.
    """
    lines = [
        source.count("\n", 0, m.start()) + 1
        for m in _GLOBAL_LINE.finditer(source)
        if candidates.intersection(re.split(r"[\s,]+", m.group(1)))
    ]
    out: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        lo, hi = getattr(node, "lineno", None), getattr(node, "end_lineno", None)
        if lo is not None and hi is not None and not any(lo <= line <= hi for line in lines):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _globally_filled(tree: ast.Module, source: str, candidates: set[str]) -> set[str]:
    """The *candidates* a function rebinds through ``global`` to something other than ``None``."""
    filled: set[str] = set()
    for func in _functions_declaring(tree, source, candidates):
        own = _own_nodes(func)
        declared = {
            n for st in own if isinstance(st, ast.Global) for n in st.names if n in candidates
        }
        if not declared:
            continue
        for st in own:
            if isinstance(st, ast.Assign) and not _is_none(st.value):
                targets: list[ast.expr] = st.targets
            elif isinstance(st, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr)) and not _is_none(
                st.value
            ):
                targets = [st.target]
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                targets = [st.target]
            elif isinstance(st, ast.withitem) and st.optional_vars is not None:
                targets = [st.optional_vars]
            else:
                continue
            filled.update(
                n.id
                for t in targets
                for n in ast.walk(t)
                if isinstance(n, ast.Name) and n.id in declared
            )
    return filled


def scalar_memos_in(source: str) -> list[tuple[int, str]]:
    """``(line, name)`` for each module-level ``None`` a function fills via ``global``.

    shortcut: a flag that starts as ``True``/``False``/a number, or a memo filled
    through ``setattr(module, ...)`` or an ``import ... as``, or a name continued onto
    the next line of its ``global`` with a backslash, is not counted; widen the
    scanner when one of those leaks between tests.
    """
    declared = {n for m in _GLOBAL_LINE.findall(source) for n in re.split(r"[\s,]+", m) if n}
    if not any(re.search(rf"^(?![\s#])[^\n]*\b{re.escape(n)}\b", source, re.M) for n in declared):
        return []
    tree = _parse(source)
    if tree is None:
        return []
    lines = source.splitlines()
    nones: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if not _is_none(value) or _OK.search(lines[node.lineno - 1]):
            continue
        nones.extend((node.lineno, t.id) for t in targets if isinstance(t, ast.Name))
    if not nones:
        return []
    filled = _globally_filled(tree, source, {name for _, name in nones})
    return [(line, name) for line, name in nones if name in filled]


def _floor_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in FLOOR_FILES)


@functools.lru_cache(maxsize=2)
def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text))


def _is_reset(rel: str, name: str, floor: str) -> bool:
    words = _words(floor)
    return name in words and Path(rel).stem in words


@functools.lru_cache(maxsize=1)
def unreset() -> frozenset[str]:
    floor = _floor_text()
    found: set[str] = set()
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(SRC_ROOT).as_posix()
        if "tests" in Path(rel).parts:
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found.update(
            f"{rel}::{name}"
            for _, name in (*caches_in(source), *scalar_memos_in(source))
            if not _is_reset(rel, name, floor)
        )
    return frozenset(found)


def read_baseline(path: Path = BASELINE_FILE) -> set[str]:
    return {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }


def test_every_new_module_level_cache_has_a_per_test_reset() -> None:
    new = sorted(unreset() - read_baseline())
    assert new == [], (
        "Module-level caches or scalar memos with no per-test reset in the test floor:\n"
        + "".join(f"  src/kiro_crew/{entry}\n" for entry in new)
        + "Add an autouse reset in test/conftest_resets.py (see "
        "_isolate_context_store_caches, or _forget_resolved_bins in "
        "test/conftest_resets_launcher.py for a resolved program path), or "
        "mark a value that cannot leak between tests with "
        "`# process-cache-ok: <reason>` on its line."
    )


def test_the_scanner_counts_cache_containers_and_honours_the_excuse() -> None:
    source = "\n".join(
        [
            "_memory_stores: dict[str, object] = {}",
            "_SHIM_CACHE = dict()",
            "_seen_memo = set()",
            "_PLAIN = {}",
            "_FIXED_CACHE = {'a': 1}",
            "_ok_cache = {}  # process-cache-ok: filled once from constants at import",
            "def f():",
            "    _local_cache = {}",
        ]
    )
    assert [name for _, name in caches_in(source + "\n")] == [
        "_memory_stores",
        "_SHIM_CACHE",
        "_seen_memo",
    ]


def test_the_scanner_counts_scalar_memos_a_function_fills_through_global() -> None:
    source = "\n".join(
        [
            "_BIN: str | None = None",
            "_client = None",
            "_RESET_ONLY = None",
            "_UNTOUCHED = None",
            "_LOCAL = None",
            "_ok = None  # process-cache-ok: a worker pool with no per-test data",
            "_FLAG = False",
            "_WALRUS = None",
            "_LOOPED = None",
            "_OPENED = None",
            "_ONE_LINE = None",
            "def one_line(): global _ONE_LINE; _ONE_LINE = 1",
            "def other_fills():",
            "    global _WALRUS, _LOOPED, _OPENED",
            "    if (_WALRUS := object()):",
            "        pass",
            "    for _LOOPED in range(2):",
            "        pass",
            "    with open(__file__) as _OPENED:",
            "        pass",
            "def resolve():",
            "    global _BIN, _ok, _FLAG",
            "    _BIN = 'kirocrew.exe'",
            "    _ok = object()",
            "    _FLAG = True",
            "async def connect():",
            "    global _client",
            "    _client, other = object(), 1",
            "def forget():",
            "    global _RESET_ONLY",
            "    _RESET_ONLY = None",
            "def shadow():",
            "    _LOCAL = 'not the module global'",
        ]
    )
    assert [name for _, name in scalar_memos_in(source + "\n")] == [
        "_BIN",
        "_client",
        "_WALRUS",
        "_LOOPED",
        "_OPENED",
        "_ONE_LINE",
    ]


def test_the_launcher_memo_counts_as_reset_by_its_floor_entry() -> None:
    rel = "agent_parts/kirocrew_launcher.py"
    source = (SRC_ROOT / rel).read_text(encoding="utf-8")
    assert "_KIROCREW_BIN" in [name for _, name in scalar_memos_in(source)]
    assert _is_reset(rel, "_KIROCREW_BIN", _floor_text())


def _write_baseline() -> int:
    kept = read_baseline() & unreset() if BASELINE_FILE.exists() else set(unreset())
    BASELINE_FILE.write_text(
        _HEADER + "".join(f"{e}\n" for e in sorted(kept)), encoding="utf-8", newline="\n"
    )
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-baseline"]:
        sys.exit(_write_baseline())
    print("\n".join(sorted(unreset())))
