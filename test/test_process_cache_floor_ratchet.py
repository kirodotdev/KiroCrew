"""Ratchet: a new module-level cache in ``src/kiro_crew`` ships its per-test reset.

A module-level dict, set or list a production function fills (a store cache, a
memo) outlives the test that filled it, so the next test on the same xdist worker
inherits it -- D11 in ``docs/system-specs/common/testing-conventions.md``. Two such
leaks in one week reached CI as order-dependent reds: a vault read-audit cache, and
``context._memory_stores``, whose default store aimed later tests' writes at an eval
run's deleted temp directory. A scalar memo leaks the same way: a module-level
``_NAME = None`` that a function fills through ``global`` (``_KIROCREW_BIN``, the
resolved launcher a test left chosen under its patches, reddened a Windows shard).

This counts two module-level shapes. An assignment of an empty mutable container
(``{}``, ``set()``, ``dict()``, ``OrderedDict()``, ...) to a name containing
``cache``, ``stores`` or ``memo``; and an assignment of ``None`` to a name that a
function in the same module (nested functions, methods and class bodies included)
declares ``global`` and binds, whatever the name. Each must be reset by the test floor: its
name and its module's name both appear in ``conftest.py`` or ``test/conftest*.py``.
The ones that had no reset when each shape landed are listed in :data:`BASELINE_FILE`;
that list only shrinks. A value that cannot leak between tests (filled once from
constants, keyed by something no test changes) says so on its line with
``# process-cache-ok: <reason>``.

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
# the test floor when the process-cache ratchet started counting their shape. Read by
# test/test_process_cache_floor_ratchet.py; one "<path under src/kiro_crew/>::<name>"
# per line.
# RATCHET: only delete lines. A new cache gets a reset in test/conftest_resets.py.
"""

_NAME = re.compile(r"cache|stores|memo", re.IGNORECASE)
_GLOBAL = re.compile(r"\bglobal\s")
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


def _is_none(value: ast.expr | None) -> bool:
    return isinstance(value, ast.Constant) and value.value is None


class _GlobalRebinds(ast.NodeVisitor):
    """Names a nested scope (a function, a method, a class body) declares ``global`` and binds.

    Every scope gets its own frame, so a name a function declares ``global`` counts only
    when THAT scope binds it; a class body inside the function binding the same name
    makes a class attribute, not a module global. A binding is any ``Name`` in store
    context (``=``, ``+=``, ``:=``, tuple unpacking, ``for`` and ``with`` targets) or
    the name an ``import`` binds.
    """

    def __init__(self) -> None:
        self.found: set[str] = set()
        self._frames: list[tuple[set[str], set[str]]] = []

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        self._frames.append((set(), set()))
        self.generic_visit(node)
        declared, bound = self._frames.pop()
        self.found |= declared & bound

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Global(self, node: ast.Global) -> None:
        if self._frames:
            self._frames[-1][0].update(node.names)

    def visit_Name(self, node: ast.Name) -> None:
        if self._frames and isinstance(node.ctx, ast.Store):
            self._frames[-1][1].add(node.id)

    def visit_alias(self, node: ast.alias) -> None:
        if self._frames:
            self._frames[-1][1].add(node.asname or node.name.split(".")[0])


def _global_rebinds(tree: ast.Module) -> set[str]:
    visitor = _GlobalRebinds()
    visitor.visit(tree)
    return visitor.found


def caches_in(source: str) -> list[tuple[int, str]]:
    """``(line, name)`` per module-level cache-named container or ``global``-filled memo."""
    has_global = bool(_GLOBAL.search(source))
    if not (has_global or _NAME.search(source)):
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    rebinds = _global_rebinds(tree) if has_global else set()
    out: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if _OK.search(lines[node.lineno - 1]):
            continue
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if _is_empty_container(value):
            out.extend((node.lineno, name) for name in names if _NAME.search(name))
        elif _is_none(value):
            out.extend((node.lineno, name) for name in names if name in rebinds)
    return out


def _floor_words() -> frozenset[str]:
    """Every identifier-shaped word in the floor files, so a reset check is a set lookup.

    A word run never splits inside an identifier, so ``name in words`` is the same test
    as a word-bounded search for ``name`` over the text, for every name the scanner reports.
    """
    return frozenset(
        word for p in FLOOR_FILES for word in re.findall(r"\w+", p.read_text(encoding="utf-8"))
    )


def _is_reset(rel: str, name: str, floor: frozenset[str]) -> bool:
    return name in floor and Path(rel).stem in floor


@functools.lru_cache(maxsize=1)
def unreset() -> frozenset[str]:
    floor = _floor_words()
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
            f"{rel}::{name}" for _, name in caches_in(source) if not _is_reset(rel, name, floor)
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
        "Module-level caches and scalar memos with no per-test reset in the test floor:\n"
        + "".join(f"  src/kiro_crew/{entry}\n" for entry in new)
        + "Add an autouse reset in test/conftest_resets.py that puts it back to its cold "
        "value (see _isolate_context_store_caches; for a scalar memo, "
        "_forget_resolved_kirocrew_bin in test/conftest_resets_launcher.py; for a live "
        "resource such as a pool or thread, shut it down before resetting it, never just "
        "set it to None), or mark a value "
        "that cannot leak between tests with `# process-cache-ok: <reason>` on its line."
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


def test_the_scanner_counts_scalar_memos_filled_through_global() -> None:
    source = "\n".join(
        [
            "_KIROCREW_BIN: str | None = None",
            "_NESTED = None",
            "_METHOD = None",
            "_LEFT = None",
            "_RIGHT = None",
            "_WALRUS = None",
            "_LAST = None",
            "_lib = None",
            "_NEVER_FILLED = None",
            "_READ_ONLY = None",
            "_CLASS_ATTR = None",
            "_WARNED = False",
            "_COUNT: int = 0",
            "_ok_bin = None  # process-cache-ok: filled once from constants at import",
            "def resolve():",
            "    global _KIROCREW_BIN, _ok_bin, _LEFT, _RIGHT, _WALRUS, _LAST, _lib",
            "    _KIROCREW_BIN = 'x'",
            "    _ok_bin = 'y'",
            "    _LEFT, _RIGHT = 'l', 'r'",
            "    for _LAST in 'ab':",
            "        pass",
            "    import json as _lib",
            "    def inner():",
            "        global _NESTED",
            "        _NESTED = 1",
            "    return _WALRUS or (_WALRUS := 'w')",
            "class Store:",
            "    def fill(self):",
            "        global _METHOD",
            "        _METHOD = self",
            "def flags():",
            "    global _WARNED, _COUNT, _READ_ONLY, _CLASS_ATTR",
            "    _WARNED = True",
            "    _COUNT += 1",
            "    class State:",
            "        _CLASS_ATTR = object()",
            "    return _READ_ONLY",
        ]
    )
    assert caches_in(source + "\n") == [
        (1, "_KIROCREW_BIN"),
        (2, "_NESTED"),
        (3, "_METHOD"),
        (4, "_LEFT"),
        (5, "_RIGHT"),
        (6, "_WALRUS"),
        (7, "_LAST"),
        (8, "_lib"),
    ]


def test_the_launcher_reset_counts_as_the_floor_entry_for_its_memo() -> None:
    assert _is_reset("agent_parts/kirocrew_launcher.py", "_KIROCREW_BIN", _floor_words())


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
