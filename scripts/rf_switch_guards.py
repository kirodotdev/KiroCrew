#!/usr/bin/env python3
"""Guards that hold "Runtime Fabric switch off = main".

The guards, one data module (``test/runtime_fabric_guard_data.py``, the seam table):

``switch-reads`` (Guard 1)
    ``runtime_fabric_on`` (or a name bound from it, or ``KIROCREW_RUNTIME_FABRIC``)
    is read only inside a fabric-only module, in ``edition_locks``, or in a function
    on ``SWITCH_SEAMS``. A read at import time, under a cache decorator, or stored
    into a ``global`` is refused even at a listed seam.
``fabric-imports`` (Guard 2 i)
    An import of a fabric-only module from any other module sits in the on branch of
    a switch read (``if runtime_fabric_on():``, the ``else`` of ``if not ...``, after
    ``if not ...: return``) or under ``TYPE_CHECKING``. No module-level table names a
    fabric-only module (facades, ``_OWNERS``).
``off-start`` (Guard 2 ii)
    A fresh interpreter with the switch off imports ``OFF_START_ENTRIES`` and loads
    no fabric-only module; with ``--against-base`` also nothing main does not load,
    beyond ``OFF_LOAD_ALLOWED``.
``main-tests`` (Guard 3)
    Main's version of the test files the branch modified runs against the working
    tree with the switch off; the failing ids are compared with ``GUARD3_KNOWN``, and
    a listed id that passes now is red too, until its row is dropped. A run that did
    not finish, a collection error, a file that ran no test and a run given pytest
    arguments after ``--`` are red as well. It prints the main it compared with and
    leaves ``build/rf-guard3/<time>-<main>/``.
``off-projection`` / ``pin`` (Guard 4, ``rf_switch_guards_g4.py``)
    Each seam's function folded off equals its pinned row in
    ``test/runtime_fabric_guard4_rows.tsv``; ``pin`` writes the rows.
``repin`` (after a merge of main, ``rf_switch_guards_repin.py``)
    Sets ``MAIN_BASE`` to the main the tree holds, re-pins Guard 4 and its ungated rows,
    lists the twins main changed and runs Guard 3 on the test files main changed, printing
    only what a person must read; exit 1 while something needs one.
``pin-twins ROW...`` (the twin pins, ``rf_switch_guards_twins.py``)
    Re-pins the named rows (``module:qual``, or ``all``) of
    ``test/runtime_fabric_twin_sources.tsv`` and its own-source table, after their twins
    carry main's change; ``test_fabric_copies_follow_main.py`` judges them.

Each guard takes paths (``--paths``) or a lane (``--lane``) so a lane checks only its
own files, and prints one line per finding: ``path:line: RULE: detail``. Under a finding a
table row would clear, it prints that row and its file (``rf_switch_guards_rows.py``).
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Sequence

if TYPE_CHECKING:  # bound by _compose below
    from rf_switch_guards_g4 import ROWS_PATH, _projection_cli

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
DATA_PATH = REPO / "test" / "runtime_fabric_guard_data.py"

SWITCH_NAME = "runtime_fabric_on"
ENV_CONST = "RUNTIME_FABRIC_ENV"
#: The preview's name: ``preview_on(RUNTIME_FABRIC, cfg)`` reads the STORED switch, a
#: second spelling of the same choice, so it counts as a read too.
STORED_CONST = "RUNTIME_FABRIC"
SWITCH_CONSTS = frozenset({ENV_CONST, STORED_CONST})
ENV_LITERAL = "KIROCREW_RUNTIME_FABRIC"
SWITCH_HOME = "kiro_crew.edition_locks"
MEMO_DECORATORS = frozenset({"lru_cache", "cache", "cached_property"})


def load_data(path: Path = DATA_PATH) -> ModuleType:
    """The seam table, loaded by path so the script needs no ``test`` on sys.path."""
    spec = importlib.util.spec_from_file_location("runtime_fabric_guard_data", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _PROXIES.clear()
    _PROXIES.update(getattr(module, "SWITCH_PROXIES", {}))
    return module


#: The loaded data's ``SWITCH_PROXIES``: Guard 1 reads a call to one as the switch, and the
#: Guard 4 fold folds it off as it folds the switch.
_PROXIES: dict[str, str] = {}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str
    #: The row that lists it and the file it goes in (``rf_switch_guards_rows``), or empty.
    add: str = ""

    def __str__(self) -> str:
        said = f"{self.path}:{self.line}: {self.rule}: {self.detail}"
        return f"{said}\n{self.add}" if self.add else said


def module_of(rel: str) -> str:
    """``src/kiro_crew/a/b.py`` -> ``kiro_crew.a.b`` (``__init__`` -> the package)."""
    p = rel[len("src/") :] if rel.startswith("src/") else rel
    name = p[:-3].replace("/", ".") if p.endswith(".py") else p.replace("/", ".")
    return name[: -len(".__init__")] if name.endswith(".__init__") else name


def fabric_predicate(data: ModuleType, src: Path = SRC) -> Callable[[str], bool]:
    """Whether a dotted name is a fabric-only module: listed, or a ``*_fabric`` /
    ``fabric_*`` module that exists under *src* (so ``freeze_runtime_fabric``, a
    function, is not one). The seam stubs and byte-moves (``fabric_texts``) are not."""
    named = set(data.FABRIC_ONLY) | set(data.FABRIC_ONLY_PLANNED)
    main_code = set(getattr(data, "SEAM_STUBS", ())) | set(getattr(data, "BYTE_MOVE", ()))

    def is_fabric(module: str) -> bool:
        if module in named:
            return True
        last = module.rsplit(".", 1)[-1]
        if module in main_code or not module.startswith("kiro_crew."):
            return False
        if not (last.endswith("_fabric") or last.startswith("fabric_")):
            return False
        path = src.joinpath(*module.split("."))
        return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()

    tails = sorted({m.rsplit(".", 1)[-1] for m in named})
    is_fabric.pattern = re.compile(r"\b(?:\w+_fabric|fabric_\w+|" + "|".join(map(re.escape, tails)) + r")\b")  # type: ignore[attr-defined]
    return is_fabric


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    out: dict[ast.AST, ast.AST] = {}
    nodes = [tree]
    for node in nodes:
        for child in ast.iter_child_nodes(node):
            out[child] = node
            nodes.append(child)
    return out


def _resolve_from(module: str, is_package: bool, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    parts = module.split(".")
    base = parts if is_package else parts[:-1]
    base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join(base + ([node.module] if node.module else []))


def _is_docstring(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    return isinstance(parents.get(node), ast.Expr)


class _Names:
    """The names one module binds to the switch, its env constant and its home module."""

    def __init__(
        self,
        tree: ast.Module,
        module: str,
        is_package: bool,
        proxies: dict[str, str] | None = None,
    ) -> None:
        self.switch: set[str] = set()
        self.env: set[str] = set()
        self.home: set[str] = set()
        # A switch proxy (``SWITCH_PROXIES``: a function whose answer is the switch read)
        # counts as the switch for Guard 1: its module's alias -> the proxy names it holds.
        self.proxy_mods: dict[str, set[str]] = {}
        proxies = proxies or {}
        for name, home in proxies.items():
            if module == home:
                self.switch.add(name)
        nodes = list(ast.walk(tree))
        for node in nodes:
            if isinstance(node, ast.ImportFrom):
                src = _resolve_from(module, is_package, node)
                for alias in node.names:
                    bound = alias.asname or alias.name
                    for name, home in proxies.items():
                        if src == home and alias.name == name:
                            self.switch.add(bound)
                        elif f"{src}.{alias.name}" == home:
                            self.proxy_mods.setdefault(bound, set()).add(name)
                    if src == SWITCH_HOME and alias.name == SWITCH_NAME:
                        self.switch.add(bound)
                    elif src == SWITCH_HOME and alias.name in SWITCH_CONSTS:
                        self.env.add(bound)
                    elif f"{src}.{alias.name}" == SWITCH_HOME:
                        self.home.add(bound)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == SWITCH_HOME:
                        self.home.add(alias.asname or "kiro_crew")
                    for name, home in proxies.items():
                        if alias.name == home and alias.asname:
                            self.proxy_mods.setdefault(alias.asname, set()).add(name)
        # ``x = runtime_fabric_on``: a second name for the same switch.
        for node in nodes:
            if isinstance(node, ast.Assign) and self.is_switch_ref(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.switch.add(target.id)

    def is_switch_ref(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.switch
        if isinstance(node, ast.Attribute) and node.attr == SWITCH_NAME:
            return _dotted(node.value) in self.home or _dotted(node.value) == SWITCH_HOME
        if isinstance(node, ast.Attribute) and node.attr in self.proxy_mods.get(
            _dotted(node.value), ()
        ):
            return True
        return False

    def is_env_ref(self, node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.env and isinstance(node.ctx, ast.Load)
        if isinstance(node, ast.Attribute) and node.attr in SWITCH_CONSTS:
            return _dotted(node.value) in self.home or _dotted(node.value) == SWITCH_HOME
        if isinstance(node, ast.Constant) and node.value == ENV_LITERAL:
            return not _is_docstring(node, parents)
        return False

    def is_switch_call(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Call) and self.is_switch_ref(node.func)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def _token(node: ast.AST) -> str:
    if isinstance(node, ast.Constant):
        return str(node.value)
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "?")


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _scope_chain(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> list[ast.AST]:
    """The defs and classes *node* runs in, outermost first. A default, a decorator or a
    base class runs where the definition does, not in its body."""
    chain: list[ast.AST] = []
    child, cur = node, parents.get(node)
    while cur is not None:
        if isinstance(cur, _SCOPES) and isinstance(child, ast.stmt):
            chain.append(cur)
        child, cur = cur, parents.get(cur)
    return list(reversed(chain))


def _qualname(chain: Sequence[ast.AST]) -> str:
    return ".".join(n.name for n in chain if isinstance(n, _SCOPES))


def _decorator_names(fn: ast.AST) -> set[str]:
    names: set[str] = set()
    for dec in getattr(fn, "decorator_list", []):
        target = dec.func if isinstance(dec, ast.Call) else dec
        dotted = _dotted(target)
        if dotted:
            names.add(dotted.rsplit(".", 1)[-1])
    return names


def _stored_into_global(node: ast.AST, fn: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    declared = {
        n for s in ast.walk(fn) if isinstance(s, (ast.Global, ast.Nonlocal)) for n in s.names
    }
    if not declared:
        return False
    cur: ast.AST | None = node
    while cur is not None and cur is not fn:
        if isinstance(cur, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = cur.targets if isinstance(cur, ast.Assign) else [cur.target]
            return any(isinstance(t, ast.Name) and t.id in declared for t in targets)
        cur = parents.get(cur)
    return False


def repo_paths(given: Iterable[str], root: Path) -> list[str]:
    """*given* as repo-relative paths with no trailing slash, the spelling every guard
    matches on; :class:`ValueError` for one outside *root* or that is not there, which
    would select nothing and read as a clean run."""
    found = []
    for path in given:
        rel = Path(os.path.relpath(root / path, root)).as_posix()
        if rel.split("/", 1)[0] == ".." or not (root / rel).exists():
            raise ValueError(f"no file or directory {path} under {root}")
        found.append(rel)
    return found


def iter_sources(paths: Iterable[str] | None, root: Path = REPO) -> Iterator[tuple[str, str]]:
    """``(repo-relative path, source)`` for every ``.py`` under src/kiro_crew, or under
    the given paths (files or directories)."""
    targets = [root / p for p in paths] if paths else [root / "src" / "kiro_crew"]
    seen: set[Path] = set()
    for target in targets:
        files = sorted(target.rglob("*.py")) if target.is_dir() else [target]
        for f in files:
            if f in seen or not f.is_file():
                continue
            seen.add(f)
            yield f.relative_to(root).as_posix(), f.read_text(encoding="utf-8")


# ── Guard 1 ──────────────────────────────────────────────────────────────────────


def scan_switch_reads(
    rel: str,
    source: str,
    seams: frozenset[tuple[str, str]],
    is_fabric: Callable[[str], bool],
    proxies: dict[str, str] | None = None,
) -> list[Finding]:
    module = module_of(rel)
    if module == SWITCH_HOME or is_fabric(module):
        return []
    proxies = proxies or {}
    if (
        SWITCH_NAME not in source
        and "RUNTIME_FABRIC" not in source
        and not any(p in source for p in proxies)
    ):
        return []  # nothing to read: skip the parse
    tree = ast.parse(source, filename=rel)
    parents = _parents(tree)
    names = _Names(tree, module, rel.endswith("__init__.py"), proxies)
    out: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(parents.get(node), (ast.Import, ast.ImportFrom, ast.alias)):
            continue
        switch = names.is_switch_ref(node) and not (
            isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
        )
        env = not switch and names.is_env_ref(node, parents)
        if not (switch or env):
            continue
        what = SWITCH_NAME if switch else _token(node)
        chain = _scope_chain(node, parents)
        funcs = [n for n in chain if isinstance(n, _FUNCS)]
        line = getattr(node, "lineno", 0)
        if not funcs:
            out.append(
                Finding(
                    rel,
                    line,
                    "G1-import-time",
                    f"{what} read at import: the value is fixed for the process",
                )
            )
            continue
        memo = set().union(*(_decorator_names(f) for f in funcs)) & MEMO_DECORATORS
        if memo:
            out.append(
                Finding(
                    rel,
                    line,
                    "G1-memo",
                    f"{what} read under @{sorted(memo)[0]}: the first answer is kept",
                )
            )
            continue
        if any(_stored_into_global(node, f, parents) for f in funcs):
            out.append(
                Finding(rel, line, "G1-memo", f"{what} stored into a global: a first-call memo")
            )
            continue
        qual = _qualname(chain)
        if (module, qual) not in seams:
            out.append(
                Finding(
                    rel,
                    line,
                    "G1-not-a-seam",
                    f"{what} read in {module}:{qual}, not on SWITCH_SEAMS",
                    _rows.seam_hint(module, qual),
                )
            )
    return sorted(out, key=lambda f: f.line)


def stale_seams(seams: frozenset[tuple[str, str]], root: Path = REPO) -> list[str]:
    """Seams whose module or function no longer exists: the table must not rot."""
    out: list[str] = []
    for module, qual in sorted(seams):
        rel = Path("src", *module.split(".")).with_suffix(".py")
        path = root / rel
        if not path.is_file():
            path = root / "src" / Path(*module.split(".")) / "__init__.py"
        if not path.is_file():
            out.append(f"{module}:{qual}: module not found")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _parents(tree)
        quals = {
            _qualname(_scope_chain(n, parents) + [n])
            for n in ast.walk(tree)
            if isinstance(n, _FUNCS)
        }
        if qual not in quals:
            out.append(f"{module}:{qual}: function not found")
    return out


# ── Guard 2 (i) ──────────────────────────────────────────────────────────────────


def _on_test(test: ast.AST, names: _Names, on_locals: set[str]) -> bool:
    """True when *test* being true means the switch is on."""
    if isinstance(test, ast.NamedExpr):  # ``if fabric_on := runtime_fabric_on():``
        return _on_test(test.value, names, on_locals)
    if names.is_switch_call(test):
        return True
    if isinstance(test, (ast.Name, ast.Attribute)) and _dotted(test) in on_locals:
        return True  # a local copy, or a stored copy listed in SWITCH_COPIES
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_on_test(v, names, on_locals) for v in test.values)
    return False


def _off_test(test: ast.AST, names: _Names, on_locals: set[str]) -> bool:
    """True when *test* being true means the switch is off."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _on_test(test.operand, names, on_locals)
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        return any(_off_test(v, names, on_locals) for v in test.values)
    return False


def _is_type_checking(test: ast.AST) -> bool:
    return _dotted(test).rsplit(".", 1)[-1] == "TYPE_CHECKING"


def _on_locals(fn: ast.AST | None, tree: ast.Module, names: _Names) -> set[str]:
    """Names assigned straight from a switch read in this function (``fabric = ...``) and
    from nothing else: a name that may hold another value guards nothing."""
    scope = fn if fn is not None else tree
    reads: list[ast.AST] = []
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and names.is_switch_call(node.value):
            reads += [t for t in node.targets if isinstance(t, ast.Name)]
        if isinstance(node, ast.NamedExpr) and names.is_switch_call(node.value):
            reads.append(node.target)
    stores = [
        n for n in ast.walk(scope) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    ]
    other = {n.id for n in stores if not any(n is r for r in reads)}
    return {_dotted(r) for r in reads} - other


def _exits(body: list[ast.stmt]) -> bool:
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _guarded(
    node: ast.AST,
    parents: dict[ast.AST, ast.AST],
    tree: ast.Module,
    names: _Names,
    copies: frozenset[str] = frozenset(),
) -> str:
    """``""`` when *node* only runs with the switch on (or for type checking), else why not."""
    chain = _scope_chain(node, parents)
    fn = next((n for n in reversed(chain) if isinstance(n, _FUNCS)), None)
    on_locals = _on_locals(fn, tree, names) | set(copies)
    child: ast.AST = node
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, ast.If):
            in_body = any(child is s for s in cur.body)
            if _is_type_checking(cur.test) and in_body:
                return ""
            if fn is not None and in_body and _on_test(cur.test, names, on_locals):
                return ""
            if fn is not None and not in_body and _off_test(cur.test, names, on_locals):
                return ""
        for field in ("body", "orelse", "finalbody", "handlers"):
            block = getattr(cur, field, None)
            if fn is None or not isinstance(block, list) or not any(child is s for s in block):
                continue
            for stmt in block[: next(i for i, s in enumerate(block) if s is child)]:
                if (
                    isinstance(stmt, ast.If)
                    and not stmt.orelse
                    and _exits(stmt.body)
                    and _off_test(stmt.test, names, on_locals)
                ):
                    return ""
        if cur is fn:
            break
        child, cur = cur, parents.get(cur)
    if fn is None:
        return "imported at module top"
    return "not inside an on branch of a switch read"


def _fabric_targets(
    node: ast.AST, module: str, is_package: bool, is_fabric: Callable[[str], bool]
) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names if is_fabric(a.name)]
    if isinstance(node, ast.ImportFrom):
        src = _resolve_from(module, is_package, node)
        if is_fabric(src):
            return [src]
        return [f"{src}.{a.name}" for a in node.names if is_fabric(f"{src}.{a.name}")]
    if isinstance(node, ast.Call) and _dotted(node.func).rsplit(".", 1)[-1] in {
        "import_module",
        "__import__",
    }:
        arg = node.args[0] if node.args else None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and is_fabric(arg.value):
            return [arg.value]
    return []


def _may_name_fabric(source: str, is_fabric: Callable[[str], bool]) -> bool:
    """Cheap text test before the parse: does any word of *source* end like a fabric
    module name (``*_fabric`` or a listed module's last part)?"""
    pattern = getattr(is_fabric, "pattern", None)
    return pattern is None or pattern.search(source) is not None


def scan_fabric_imports(
    rel: str,
    source: str,
    is_fabric: Callable[[str], bool],
    copies: frozenset[str] = frozenset(),
    exceptions: Iterable[tuple[str, str, str]] = (),
) -> list[Finding]:
    """Guard 2 (i) on one file; *copies* are its stored switch copies (``SWITCH_COPIES``)."""
    module = module_of(rel)
    if is_fabric(module) or not _may_name_fabric(source, is_fabric):
        return []
    is_package = rel.endswith("__init__.py")
    tree = ast.parse(source, filename=rel)
    parents = _parents(tree)
    names = _Names(tree, module, is_package, _PROXIES)
    out: list[Finding] = []
    for node in ast.walk(tree):
        targets = _fabric_targets(node, module, is_package, is_fabric)
        if targets:
            where = _qualname(_scope_chain(node, parents))
            targets = [t for t in targets if (module, where, t) not in set(exceptions)]
            why = _guarded(node, parents, tree, names, copies) if targets else ""
            if why:
                rule = (
                    "G2-top-level-import"
                    if why.startswith("imported at module")
                    else "G2-unguarded-import"
                )
                for target in targets:
                    out.append(Finding(rel, node.lineno, rule, f"{target}: {why}"))
            continue
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and is_fabric(node.value)
            and not _is_docstring(node, parents)
            and not any(isinstance(n, _FUNCS) for n in _scope_chain(node, parents))
        ):
            out.append(
                Finding(
                    rel,
                    node.lineno,
                    "G2-owner-table",
                    f"{node.value} named in a module-level table",
                )
            )
    return sorted(out, key=lambda f: f.line)


# ── Guard 2 (ii) ─────────────────────────────────────────────────────────────────

_PROBE = """
import importlib, json, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(m for m in sys.modules if m == "kiro_crew" or m.startswith("kiro_crew."))))
"""


def _off_probe(probe: str, src: Path, args: Sequence[str], home: Path, timeout: float) -> str:
    """The last line *probe* prints with *args* in a switch-off interpreter on *src*."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(KIROCREW_HOME=str(home), PYTHONPATH=str(src), PYTHONDONTWRITEBYTECODE="1")
    env[ENV_LITERAL] = "0"
    proc = subprocess.run(
        [sys.executable, "-c", probe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(home),
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"switch-off probe exited {proc.returncode}: {proc.stderr[-2000:]}")
    return proc.stdout.strip().splitlines()[-1]


def off_start_modules(
    src: Path, entries: Sequence[str], home: Path, timeout: float = 180.0
) -> list[str]:
    """``kiro_crew`` modules a fresh switch-off interpreter holds after importing *entries*."""
    return list(json.loads(_off_probe(_PROBE, src, entries, home, timeout)))


#: Prints, as one JSON line, each named module's ``__all__`` and the names it lists that it
#: does not resolve, or the exception that stops its import (no entry: no ``__all__``).
_ALL_PROBE = """
import importlib, json, sys
out = {}
for name in sys.argv[1:]:
    try:
        module = importlib.import_module(name)
    except Exception as exc:
        out[name] = {"error": type(exc).__name__}
        continue
    names = getattr(module, "__all__", None)
    if names is not None:
        names = list(names)
        out[name] = {"all": names, "unresolved": [n for n in names if not hasattr(module, n)]}
print(json.dumps(out))
"""


def off_all_listings(
    src: Path, modules: Sequence[str], home: Path, timeout: float = 300.0
) -> dict[str, dict[str, object]]:
    """What :data:`_ALL_PROBE` prints for *modules* in a switch-off interpreter on *src*."""
    return dict(json.loads(_off_probe(_ALL_PROBE, src, modules, home, timeout)))


def judge_off_start(
    loaded: Iterable[str],
    is_fabric: Callable[[str], bool],
    base_loaded: Iterable[str] | None = None,
    allowed: frozenset[str] = frozenset(),
) -> list[Finding]:
    loaded = set(loaded)
    out = [
        Finding(m, 0, "G2-loaded-off", "fabric-only module loaded with the switch off")
        for m in sorted(loaded)
        if is_fabric(m)
    ]
    if base_loaded is not None:
        extra = loaded - set(base_loaded) - allowed
        out += [
            Finding(
                m,
                0,
                "G2-new-off",
                "loaded off at the head, not by main, not on OFF_LOAD_ALLOWED",
                _rows.off_load_hint(REPO, m),
            )
            for m in sorted(extra)
            if not is_fabric(m)
        ]
    return out


def extract_base(ref: str, dest: Path, paths: Sequence[str]) -> None:
    archive = subprocess.run(
        ["git", "-C", str(REPO), "archive", ref, *paths],
        env=_git_env(),
        capture_output=True,
        check=True,
        timeout=300,
    )
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True, timeout=300)


# ── Guard 3 ──────────────────────────────────────────────────────────────────────


def _sibling(name: str) -> ModuleType:
    """A sibling module of this script, loaded by path (it is not on sys.path in tests)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


_g3 = _sibling("rf_switch_guards_g3")
_gm = _sibling("rf_switch_guards_merge")
_rows = _sibling("rf_switch_guards_rows")
_git_env, MAIN_COPY_SUFFIX, RUN_ARTIFACT = _g3._git_env, _g3.MAIN_COPY_SUFFIX, _g3.RUN_ARTIFACT
modified_test_files, runnable_main_tests = _g3.modified_test_files, _g3.runnable_main_tests
main_copy_name, original_id, failed_ids = _g3.main_copy_name, _g3.original_id, _g3.failed_ids
judge_main_tests, main_tests_red = _g3.judge_main_tests, _g3.main_tests_red
JunitReport, read_junit, judge_run = _g3.JunitReport, _g3.read_junit, _g3.judge_run


def run_main_tests(
    files: Sequence[str], rev: str, workers: str, extra: Sequence[str], out: Path
) -> tuple[JunitReport | None, int]:
    """Write main's copy (at *rev*) beside each file in a private checkout of this one,
    run only the copies switch off there, and remove the checkout. The junit report is
    written to *out* and read before the checkout goes; None when pytest wrote none.

    Main's copy sits next to the head's file under a new name, so the head's conftest
    and helpers apply and no file a lane edits is overwritten. The checkout is
    :func:`rf_switch_guards_g3.private_tree`, so no other run in this one reads a copy.
    A SIGTERM (``timeout``, a cancelled job) removes it too (``exit_on_sigterm``), and
    what the caller printed is flushed before pytest writes to the same stdout."""
    out.mkdir(parents=True, exist_ok=True)
    junit = out / "junit.xml"
    junit.unlink(missing_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="rf-guard3-") as tmp,
        _g3.exit_on_sigterm(),
        _g3.private_tree(REPO) as tree,
    ):
        _g3.note_head(out, tree)
        base = Path(tmp)
        extract_base(rev, base, list(files))
        for rel in files:
            dest = tree / main_copy_name(rel)
            if dest.exists():
                raise RuntimeError(f"{dest} exists: remove it first")
            shutil.copyfile(base / rel, dest)
        # PYTEST_ADDOPTS can narrow the run (``-k``) and junit holds no trace of it.
        env = {k: v for k, v in os.environ.items() if k not in (ENV_LITERAL, "PYTEST_ADDOPTS")}
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            *[main_copy_name(f) for f in files],
            "-p",
            "no:cacheprovider",
            "-q",
            f"--junitxml={junit}",
            "-o",
            "junit_family=xunit1",
            # Always named: setup.cfg's addopts carry ``-n auto``, so "0" must say it.
            *("-n", workers, "--dist", "loadgroup", "--max-worker-restart=2"),
        ]
        sys.stdout.flush()
        proc = subprocess.run([*cmd, *extra], cwd=str(tree), env=env, check=False, timeout=7200)
        return (_g3.read_junit(junit, tree) if junit.is_file() else None), proc.returncode


# ── Guard 4: the off projection (rf_switch_guards_g4.py) ─────────────────────────


def _compose(name: str) -> None:
    """Run sibling *name*'s body in this module's namespace.

    The owner is one responsibility split out of this file. Run here, its code reads this
    module's names as globals, and a patch through this module (a test's
    ``monkeypatch.setattr(g, ...)``) reaches it, as when it was one file. Its docstring is
    its own, so this module's ``__doc__`` (the CLI's help) is kept."""
    path = Path(__file__).with_name(f"{name}.py")
    doc = globals().get("__doc__")
    # Reviewed: the source is this checkout's own sibling file, named by a literal below.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), globals())
    globals()["__doc__"] = doc


_compose("rf_switch_guards_g4")


# ── CLI ──────────────────────────────────────────────────────────────────────────


#: The guards that read source files, so ``--lane`` picks their files by ``FILE_LANE``.
_LANE_GUARDS = frozenset({"switch-reads", "fabric-imports", "off-projection", "pin"})


def _lane_paths(data: ModuleType, lane: str) -> list[str]:
    return sorted(
        p for p, owner in data.FILE_LANE.items() if owner == lane and (REPO / p).is_file()
    )


def _report(findings: list[Finding], data: ModuleType, label: str) -> int:
    for f in findings:
        print(f)
    per_lane: dict[str, int] = {}
    for f in findings:
        lane = data.FILE_LANE.get(f.path, "?")
        per_lane[lane] = per_lane.get(lane, 0) + 1
    files = len({f.path for f in findings})
    print(
        f"{label}: {len(findings)} finding(s) in {files} file(s); per lane: {json.dumps(dict(sorted(per_lane.items())))}"
        + _spec_hint(bool(findings))
    )
    return 1 if findings else 0


def _spec_hint(red: bool) -> str:
    """The tail of a red summary line: the spec section that says what each guard
    proves and how to clear it (M4)."""
    return f"; what this guard proves and how to clear it: {_gm.SPEC}" if red else ""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "guard",
        choices=[
            "switch-reads",
            "fabric-imports",
            "off-start",
            "off-settings",
            "main-tests",
            "off-projection",
            "pin",
            "pin-twins",
            "repin",
        ],
    )
    parser.add_argument(
        "--main",
        help="off-projection / pin: main's sha (default MAIN_BASE; pin refuses a MAIN_BASE "
        "that is not the main the tree holds)",
    )
    parser.add_argument(
        "--root", help="off-projection / pin / pin-twins: the tree to read (default this repo)"
    )
    parser.add_argument(
        "--diff", action="store_true", help="off-projection: print each shaped row's diff"
    )
    parser.add_argument("--paths", nargs="*", help="files or directories (repo-relative) to check")
    parser.add_argument(
        "--lane", help="check the files FILE_LANE gives this lane (Guard 3: its ids' files)"
    )
    parser.add_argument(
        "--against-base", action="store_true", help="off-start: also diff with main's start"
    )
    parser.add_argument(
        "-n", dest="workers", default="4", help="main-tests / repin: xdist workers, 0 for none"
    )
    parser.add_argument(
        "--no-guard3", action="store_true", help="repin: print the Guard 3 command, do not run it"
    )
    parser.add_argument(
        "pytest_args",
        nargs="*",
        help="main-tests: extra pytest arguments after -- (a debugging run, never green); "
        "pin-twins: the rows to re-pin",
    )
    raw = list(sys.argv[1:] if argv is None else argv)
    # Everything after the first ``--`` is the positional tail, split off here: argparse
    # on Python 3.12.3 (Ubuntu 24.04's) and 3.10 refuses a ``--`` that follows an option
    # (``--paths a -- -k x``) and drops a second ``--``.
    cut = raw.index("--") if "--" in raw else len(raw)
    args = parser.parse_args(raw[:cut])
    args.pytest_args = [*args.pytest_args, *raw[cut + 1 :]]
    pins_root = args.root and args.guard in {"off-projection", "pin"}
    data = load_data(Path(args.root).resolve() / _rows.DATA_FILE) if pins_root else load_data()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import rf_switch_guards_settings as gs

    held = held_why = ""
    if gs.reads_tree_main(args.guard, args.against_base):
        found, why = _gm.main_in_tree(REPO, data.MAIN_BASE)
        if found is None and why.startswith(f"{_gm.LANDED}:"):
            print(f"{args.guard}: not judged, {why}: off equals main by construction")
            return 0
        if found is None:
            print(f"{args.guard}: the main this tree holds is not named here: {why} ({_gm.SPEC})")
            return 2
        held, held_why = found, why
    rev = gs.needs_main(args.guard, args.main, data.MAIN_BASE)
    if args.guard == "off-projection" and not args.main and _gm.landed(REPO, data.MAIN_BASE):
        rev = None  # landed: no pin is compared with main, so none need be here
    if rev is not None and (refused := gs.refuse_without_main(rev, REPO, _gm.SPEC)) is not None:
        return refused
    is_fabric = fabric_predicate(data)
    try:
        # Guard 3 takes a path this tree no longer holds: it says why it runs no copy of it.
        gone_ok = args.guard == "main-tests"
        at = Path(args.root).resolve() if args.root else REPO
        paths = list(args.paths or []) if gone_ok else repo_paths(args.paths or [], at)
    except ValueError as exc:
        print(f"{args.guard}: {exc}")
        return 2
    if not paths and args.lane and args.guard in _LANE_GUARDS:
        paths = _lane_paths(data, args.lane)
        if not paths:  # an empty list would read as every file
            print(f"{args.guard}: FILE_LANE gives lane {args.lane} no file here")
            return 2
    if args.guard in {"off-projection", "pin"}:
        return _projection_cli(args, data, paths)
    if args.guard == "pin-twins":
        return _pin_twins_cli(args, data)
    if args.guard == "repin":
        workers = None if args.no_guard3 else args.workers
        repin = _sibling("rf_switch_guards_repin").repin
        return repin(sys.modules[__name__], data, REPO, ROWS_PATH, DATA_PATH, workers)
    if args.guard == "switch-reads":
        found = [
            f
            for rel, src in iter_sources(paths or None)
            for f in scan_switch_reads(
                rel, src, data.SWITCH_SEAMS, is_fabric, getattr(data, "SWITCH_PROXIES", {})
            )
        ]
        if not paths:
            found += [
                Finding("test/runtime_fabric_guard_data.py", 0, "G1-stale-seam", s)
                for s in stale_seams(data.SWITCH_SEAMS)
            ]
        return _report(found, data, "Guard 1 switch-reads")
    if args.guard == "fabric-imports":
        found = [
            f
            for rel, src in iter_sources(paths or None)
            for f in scan_fabric_imports(
                rel,
                src,
                is_fabric,
                data.SWITCH_COPIES.get(module_of(rel), frozenset()),
                getattr(data, "G2_EXCEPTIONS", {}),
            )
        ]
        return _report(found, data, "Guard 2 fabric-imports")
    if args.guard == "off-start":
        with tempfile.TemporaryDirectory(prefix="rf-guard2-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            loaded = off_start_modules(SRC, data.OFF_START_ENTRIES, home)
            base_loaded = None
            if args.against_base:
                extract_base(held, Path(tmp), ["src"])
                base_loaded = off_start_modules(Path(tmp) / "src", data.OFF_START_ENTRIES, home)
        found = judge_off_start(loaded, is_fabric, base_loaded, data.OFF_LOAD_ALLOWED)
        if args.lane:
            found = [f for f in found if _report_lane(data, f.path) == args.lane]
        return _report(
            [replace(f, path=f"src/{f.path.replace('.', '/')}.py") for f in found],
            data,
            "Guard 2 off-start",
        )
    if args.guard == "off-settings":
        return gs.off_settings_cli(SRC, REPO, held, data.OFF_SETTINGS_EXTRA, extract_base, _gm.SPEC)
    files = _g3.selected_test_files(paths, modified_test_files(held)) if paths else []
    if not paths:
        files = modified_test_files(held)
        if args.lane:
            mine = {k[0].split("::", 1)[0] for k in data.GUARD3_KNOWN if k[2] == args.lane}
            files = [f for f in files if f in mine]
    files, skipped = runnable_main_tests(files, held)
    for rel, why in skipped:
        print(f"skip {rel}: {why}")
    print(f"Guard 3 main-tests: main {held[:12]} ({held_why})")
    if not files:
        print("Guard 3 main-tests: no file to run")
        return 2 if paths else 0  # files were named and none was checked
    out = _g3.artifact_dir(REPO, held)
    extra = list(args.pytest_args)
    report, code = run_main_tests(files, held, args.workers, extra, out)
    verdict = judge_run(
        report, code, files, data.GUARD3_KNOWN, data.MUST_BE_ZERO, data.GUARD3_ALL_SKIP, extra
    )
    for key in _g3.VERDICT_LINES:
        for line in verdict[key]:
            print(f"{key}: {line}")
    if hint := _rows.guard3_hint(verdict["new"]):
        print(hint)
    red = main_tests_red(verdict)
    record = {"main": held, "main_why": held_why, "files": files, "pytest_exit": code}
    _g3.write_artifact(out, {**record, "pytest_args": extra, "verdict": verdict, "red": red})
    print(
        "Guard 3 main-tests: "
        + json.dumps({k: len(v) for k, v in verdict.items()})
        + f" files={len(files)} pytest_exit={code} main={held[:12]}"
        + f" evidence={_g3.shown(out, REPO)}"
        + _spec_hint(red)
    )
    return 1 if red else 0


def _pin_twins_cli(args: argparse.Namespace, data: ModuleType) -> int:
    """``pin-twins``: re-pin the twin rows named, printing one line per change."""
    names = list(args.pytest_args)
    if not names:
        print(f"pin-twins: name the rows to re-pin (module:qual), or all ({_gm.SPEC})")
        return 2
    copies = {m: frozenset(v) for m, v in getattr(data, "SWITCH_COPIES", {}).items()}
    root = Path(args.root).resolve() if args.root else REPO
    try:
        log = _sibling("rf_switch_guards_twins").pin_twins(
            sys.modules[__name__], _gm, root, data.MAIN_BASE, names, copies
        )
    except RuntimeError as exc:
        print(f"{exc} ({_gm.SPEC})")
        return 2
    for line in log:
        print(line)
    print(f"pin-twins: {len(log)} row(s) changed")
    return 0


def _report_lane(data: ModuleType, module: str) -> str:
    rel = f"src/{module.replace('.', '/')}.py"
    return data.FILE_LANE.get(rel) or data.FILE_LANE.get(rel.replace(".py", "/__init__.py"), "?")


if __name__ == "__main__":
    sys.exit(main())
