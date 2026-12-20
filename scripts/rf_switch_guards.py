#!/usr/bin/env python3
"""Guards that hold "Runtime Fabric switch off = main".

Three guards, one data module (``test/runtime_fabric_guard_data.py``, the seam table):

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
    tree with the switch off; the failing ids are compared with ``GUARD3_KNOWN``.

Each guard takes paths (``--paths``) or a lane (``--lane``) so a lane checks only its
own files, and prints one line per finding: ``path:line: RULE: detail``.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable, Iterable, Iterator, Sequence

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

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.detail}"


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
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            out[child] = node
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
        for node in ast.walk(tree):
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
        for node in ast.walk(tree):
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
    chain: list[ast.AST] = []
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, _SCOPES):
            chain.append(cur)
        cur = parents.get(cur)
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
    """Names assigned straight from a switch read in this function (``fabric = ...``)."""
    scope = fn if fn is not None else tree
    out: set[str] = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and names.is_switch_call(node.value):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
        if isinstance(node, ast.NamedExpr) and names.is_switch_call(node.value):
            out.add(node.target.id)
    return out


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
    names = _Names(tree, module, is_package)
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
                m, 0, "G2-new-off", "loaded off at the head, not by main, not on OFF_LOAD_ALLOWED"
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
_git_env, MAIN_COPY_SUFFIX, RUN_ARTIFACT = _g3._git_env, _g3.MAIN_COPY_SUFFIX, _g3.RUN_ARTIFACT
modified_test_files, runnable_main_tests = _g3.modified_test_files, _g3.runnable_main_tests
main_copy_name, original_id, failed_ids = _g3.main_copy_name, _g3.original_id, _g3.failed_ids
judge_main_tests = _g3.judge_main_tests


def run_main_tests(
    files: Sequence[str], rev: str, workers: str, extra: Sequence[str]
) -> tuple[dict[str, str], int]:
    """Write main's copy (at *rev*) beside each file, run only the copies switch off,
    remove them.

    Main's copy sits next to the head's file under a new name, so the head's
    conftest and helpers apply and no file a lane edits is overwritten."""
    created: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="rf-guard3-") as tmp:
        base = Path(tmp)
        extract_base(rev, base, list(files))
        try:
            for rel in files:
                dest = REPO / main_copy_name(rel)
                if dest.exists():
                    raise RuntimeError(f"{dest} exists: remove it first")
                shutil.copyfile(base / rel, dest)
                created.append(dest)
            junit = base / "junit.xml"
            env = {k: v for k, v in os.environ.items() if k != ENV_LITERAL}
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
            ]
            if workers != "0":
                cmd += ["-n", workers, "--dist", "loadgroup", "--max-worker-restart=2"]
            proc = subprocess.run([*cmd, *extra], cwd=str(REPO), env=env, check=False, timeout=7200)
            return (_g3.failure_messages(junit) if junit.is_file() else {}), proc.returncode
        finally:
            for dest in created:
                dest.unlink(missing_ok=True)


# ── Guard 4: the off projection ──────────────────────────────────────────────────

ROWS_PATH = REPO / "test" / "runtime_fabric_guard4_rows.tsv"
ROW_FIELDS = (
    "module",
    "function",
    "digest",
    "kind",
    "lane",
    "reason",
    "main_at",
    "main_digest",
    "delta",
)
TODO_REASON = "TODO: why the off projection is not main's"


@dataclass
class Row:
    module: str
    function: str
    digest: str
    kind: str
    lane: str
    reason: str
    main_at: str
    #: main's function at MAIN_BASE and our ordered -/+ lines against it (merge fallback).
    main_digest: str = ""
    delta: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.module, self.function)


def read_rows(path: Path = ROWS_PATH) -> dict[tuple[str, str], Row]:
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()[1:]
    rows = [Row(*line.split("\t")) for line in lines if line]
    return {r.key: r for r in rows}


def write_rows(rows: dict[tuple[str, str], Row], path: Path = ROWS_PATH) -> None:
    body = ["\t".join(ROW_FIELDS)]
    body += ["\t".join(getattr(r, f) for f in ROW_FIELDS) for _, r in sorted(rows.items())]
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


class Inexact(Exception):
    """A shape the fold cannot make exact (named in the message)."""


def _decided(cond: ast.expr) -> bool | None:
    """The truth of ``x and False`` / ``x or True`` once ``x`` ran; None otherwise."""
    if isinstance(cond, ast.BoolOp) and isinstance(cond.values[-1], ast.Constant):
        last = cond.values[-1].value
        if isinstance(cond.op, ast.And) and last is False:
            return False
        if isinstance(cond.op, ast.Or) and last is True:
            return True
    return None


def _surely_bool(node: ast.expr) -> bool:
    """An expression whose value is always a bool, so truthiness and value agree."""
    if isinstance(node, ast.Compare):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return True
    if isinstance(node, ast.Constant):
        return node.value is True or node.value is False
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id in {"bool", "isinstance", "callable", "hasattr"}
    if isinstance(node, ast.BoolOp):
        return all(_surely_bool(v) for v in node.values)
    return False


class _Fold:
    """Fold the switch to False in one function and drop what that makes dead."""

    def __init__(
        self,
        names: _Names,
        copies: frozenset[str],
        aliases: set[str],
        single: frozenset[str] = frozenset(),
    ) -> None:
        self.names, self.copies, self.aliases, self.single = names, copies, aliases, single

    def is_off(self, node: ast.AST) -> bool:
        if self.names.is_switch_call(node):
            return True
        if isinstance(node, ast.NamedExpr) and node.target.id in self.aliases:
            return True  # ``(fabric_on := runtime_fabric_on())`` is False off
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            return node.id in self.aliases
        return isinstance(node, ast.Attribute) and _dotted(node) in self.copies

    def expr(self, node: ast.expr, test: bool = False) -> ast.expr:
        if self.is_off(node):
            return ast.Constant(False)
        if (none := self._proxy_is_none(node)) is not None:
            return ast.Constant(none)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self.expr(node.operand, test=True)
            if isinstance(inner, ast.Constant):
                return ast.Constant(not inner.value)
            return ast.UnaryOp(ast.Not(), inner)
        if isinstance(node, ast.BoolOp):
            return self.boolop(node, test)
        if isinstance(node, ast.IfExp):
            cond = self.expr(node.test, test=True)
            if isinstance(cond, ast.Constant):
                return self.expr(node.body if cond.value else node.orelse, test)
            return ast.IfExp(cond, self.expr(node.body, test), self.expr(node.orelse, test))
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.expr):
                setattr(node, field, self.expr(value))
            elif isinstance(value, list):
                setattr(node, field, [self._any(v) for v in value])
            elif isinstance(value, ast.AST):
                setattr(node, field, self.generic(value))
        return node

    def _proxy_is_none(self, node: ast.expr) -> bool | None:
        """``proxy() is None`` / ``(x := proxy()) is not None`` for a ``SWITCH_PROXIES``
        name that returns None off (``edition_locks.runtime_fabric_gate``): its off truth."""
        if not (isinstance(node, ast.Compare) and len(node.ops) == 1):
            return None
        left, (op,), (right,) = node.left, node.ops, node.comparators
        call = left.value if isinstance(left, ast.NamedExpr) else left
        if not (isinstance(right, ast.Constant) and right.value is None):
            return None
        if not (isinstance(op, (ast.Is, ast.IsNot)) and self.names.is_switch_call(call)):
            return None
        return isinstance(op, ast.Is)

    def _any(self, value: object) -> object:
        if isinstance(value, ast.expr):
            return self.expr(value)
        return self.generic(value) if isinstance(value, ast.AST) else value

    def generic(self, node: ast.AST) -> ast.AST:
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.expr):
                setattr(node, field, self.expr(value))
            elif isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                setattr(node, field, self.block(value) or ([ast.Pass()] if field == "body" else []))
            elif isinstance(value, list):
                setattr(node, field, [self._any(v) for v in value])
            elif isinstance(value, ast.AST):
                setattr(node, field, self.generic(value))
        return node

    def boolop(self, node: ast.BoolOp, test: bool) -> ast.expr:
        """Reduce around a folded switch, never dropping an operand that runs first:
        ``x and False`` stays ``x and False`` (``x`` is still evaluated), and an ``if``
        on it becomes the bare ``x`` (see :meth:`stmt`)."""
        values = [self.expr(v, test) for v in node.values]
        is_and = isinstance(node.op, ast.And)
        kept: list[ast.expr] = []
        for i, v in enumerate(values):
            if isinstance(v, ast.Constant) and (v.value is True or v.value is False):
                decides = (v.value is False) if is_and else (v.value is True)
                if decides:
                    # short-circuit: what follows never runs
                    return ast.Constant(v.value) if not kept else ast.BoolOp(node.op, [*kept, v])
                last = i == len(values) - 1
                if not last or test or all(_surely_bool(k) for k in kept):
                    continue  # ``True and x`` -> x; ``b and True`` -> b for a bool b
                kept.append(v)  # ``x and True`` in a value position keeps its value
                continue
            kept.append(v)
        if not kept:
            return ast.Constant(is_and)
        return kept[0] if len(kept) == 1 else ast.BoolOp(node.op, kept)

    def stmt(self, node: ast.stmt) -> list[ast.stmt]:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            keep = [
                a
                for a in node.names
                if (a.asname or a.name) not in self.names.switch | self.names.env
            ]
            if not keep:
                return []
            node.names = keep
            return [node]
        if isinstance(node, ast.Assign):
            if all(
                (isinstance(t, ast.Name) and t.id in self.aliases) or _dotted(t) in self.copies
                for t in node.targets
            ):
                return []
            (target,) = node.targets if len(node.targets) == 1 else (None,)
            if isinstance(target, ast.Name) and target.id in self.single:
                value = self.expr(node.value)
                if isinstance(value, ast.Constant) and value.value in (None, False):
                    # ``fabric = DispatchFabric(self) if fabric_on else None``: a local
                    # that only the switch fills is falsy off, like a switch copy.
                    self.aliases.add(target.id)
                    return []
                node.value = value
                return [node]
        if isinstance(node, (ast.If, ast.While)):
            cond = self.expr(node.test, test=True)
            if isinstance(cond, ast.Constant) and not (isinstance(node, ast.While) and cond.value):
                return self.block(node.body if cond.value else node.orelse, keep_empty=True)
            decided = _decided(cond)
            if isinstance(node, ast.If) and decided is not None:
                # ``if x and False:`` runs ``x`` for its effects, then the else branch.
                ran = cond.values[0] if len(cond.values) == 2 else ast.BoolOp(cond.op, cond.values[:-1])  # type: ignore[attr-defined]
                rest = self.block(node.body if decided else node.orelse, keep_empty=True)
                # shortcut: an operand with no call, await or walrus has no effect to keep
                # (a property read is taken as pure); one with a call stays as a statement.
                if not any(
                    isinstance(n, (ast.Call, ast.Await, ast.NamedExpr, ast.Yield, ast.YieldFrom))
                    for n in ast.walk(ran)
                ):
                    return rest
                return [ast.Expr(ran), *rest]
            node.test = cond
            node.body = self.block(node.body) or [ast.Pass()]
            node.orelse = self.block(node.orelse)
            return [node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            node.body = self.block(_drop_docstring(node.body)) or [ast.Pass()]
            node.decorator_list = [self.expr(d) for d in node.decorator_list]
            return [node]
        out = self.generic(node)
        if isinstance(out, ast.Try) and not (out.handlers or out.orelse or out.finalbody):
            return out.body  # ``try: X finally: <folded away>`` is X
        return [out]  # type: ignore[list-item]

    def block(self, body: list[ast.stmt], keep_empty: bool = False) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for node in body:
            out.extend(self.stmt(node))
            if out and isinstance(out[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break)):
                break  # what follows is dead
        return out if out or keep_empty else []


def _drop_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0] if body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return body[1:]
    return body


def find_function(tree: ast.Module, qual: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    parents = _parents(tree)
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, _FUNCS) and _qualname(_scope_chain(node, parents) + [node]) == qual
    ]
    # The last definition is the one the name binds (an ``@overload`` stub comes first).
    return max(found, key=lambda node: node.lineno, default=None)


def _in_truth_position(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether only the truth of *node* is used (an ``if``/``while`` test, ``not``, or
    an ``and``/``or`` operand that is itself only tested)."""
    up = parents.get(node)
    if isinstance(up, (ast.If, ast.While, ast.IfExp, ast.Assert)):
        return up.test is node
    if isinstance(up, ast.UnaryOp) and isinstance(up.op, ast.Not):
        return True
    if isinstance(up, ast.BoolOp):
        return _in_truth_position(up, parents)
    return False


def _names_tested(test: ast.AST, name: str) -> bool:
    if isinstance(test, ast.Name):
        return test.id == name
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_names_tested(v, name) for v in test.values)
    return False


def _behind_own_test(node: ast.Name, parents: dict[ast.AST, ast.AST]) -> bool:
    """A read that runs only when the same name tested true first: ``x and x.f()``,
    or inside ``if x:``. When x is falsy it never runs."""
    child: ast.AST = node
    up = parents.get(node)
    while up is not None:
        if isinstance(up, ast.BoolOp) and isinstance(up.op, ast.And):
            i = next(k for k, v in enumerate(up.values) if v is child)
            if any(_names_tested(v, node.id) for v in up.values[:i]):
                return True
        if isinstance(up, ast.If) and any(child is b for b in up.body):
            if _names_tested(up.test, node.id):
                return True
        if isinstance(up, _FUNCS):
            return False
        child, up = up, parents.get(up)
    return False


def _assigned_once(fn: ast.AST) -> frozenset[str]:
    """Locals stored once in *fn*, never a parameter, and only ever tested for truth:
    folding one that is None off to False is then exact."""
    stores: dict[str, int] = {}
    tested_only: dict[str, bool] = {}
    parents = _parents(fn)
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            stores[node.id] = stores.get(node.id, 0) + 1
        elif isinstance(node, ast.Name):
            ok = _in_truth_position(node, parents) or _behind_own_test(node, parents)
            tested_only[node.id] = tested_only.get(node.id, True) and ok
    params = (
        {a.arg for a in ast.walk(fn.args) if isinstance(a, ast.arg)}
        if isinstance(fn, _FUNCS)
        else set()
    )
    return frozenset(
        n for n, c in stores.items() if c == 1 and n not in params and tested_only.get(n, True)
    )


def _aliases(fn: ast.AST, names: _Names) -> set[str]:
    """Local names every assignment of which is a bare switch read (``fabric = on()``)."""
    assigned: dict[str, bool] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigned[t.id] = assigned.get(t.id, True) and names.is_switch_call(node.value)
        elif isinstance(node, ast.NamedExpr):
            only = names.is_switch_call(node.value)
            assigned[node.target.id] = assigned.get(node.target.id, True) and only
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            t = node.target
            if isinstance(t, ast.Name):
                assigned[t.id] = False
    for arg in ast.walk(fn.args) if isinstance(fn, _FUNCS) else ():
        if isinstance(arg, ast.arg):
            assigned[arg.arg] = False
    return {n for n, only_switch in assigned.items() if only_switch}


def project(
    source: str,
    module: str,
    qual: str,
    copies: frozenset[str] = frozenset(),
    is_package: bool = False,
) -> str:
    """The function's text with the switch folded off; raises KeyError if it is gone,
    :class:`Inexact` for a shape the fold cannot make exact."""
    import copy

    tree = ast.parse(source)
    fn = find_function(tree, qual)
    proxies = _PROXIES
    if fn is None:
        raise KeyError(f"{module}:{qual}")
    names = _Names(tree, module, is_package, proxies)
    fn = copy.deepcopy(fn)
    fold = _Fold(names, copies, _aliases(fn, names), _assigned_once(fn))
    (out,) = fold.stmt(fn) or [ast.Pass()]
    text = ast.unparse(ast.fix_missing_locations(out))
    return Projection(text, canon=_canon(out), lines=_gm.tree_lines(out, _canon))


class Projection(str):
    """The projected function as text (``ast.unparse``, for people to read) carrying
    :func:`_canon` of its tree, which is what the digest is taken over, and its
    statements one :func:`_canon` line each, which is what a ``delta`` is taken over."""

    canon: str
    lines: list[str]

    def __new__(cls, text: str, canon: str, lines: Sequence[str] = ()) -> "Projection":
        obj = super().__new__(cls, text)
        obj.canon = canon
        obj.lines = list(lines)
        return obj


def _canon(node: object) -> str:
    """A version-stable spelling of a tree: node names and the fields that carry a
    value, so a field a later Python adds empty (``type_params``) or a printer change
    (``ast.unparse`` differs across versions) does not move the digest."""
    if isinstance(node, ast.AST):
        parts = [type(node).__name__]
        for field, value in ast.iter_fields(node):
            if field in {"type_comment", "kind"} or value is None or value == []:
                continue
            parts.append(f"{field}={_canon(value)}")
        return "(" + " ".join(parts) + ")"
    if isinstance(node, list):
        return "[" + ",".join(_canon(v) for v in node) + "]"
    return f"{type(node).__name__}:{node!r}"


def digest_of(text: str) -> str:
    """Digest of a projection: over its canonical tree, else over the text itself."""
    body = getattr(text, "canon", text)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _source_at(root: Path | None, rev: str | None, module: str) -> tuple[str, bool] | None:
    """A module's source from a tree on disk (*root*) or from git at *rev*."""
    for rel, pkg in (
        (Path("src", *module.split(".")).with_suffix(".py"), False),
        (Path("src", *module.split("."), "__init__.py"), True),
    ):
        if root is not None:
            if (root / rel).is_file():
                return (root / rel).read_text(encoding="utf-8"), pkg
            continue
        proc = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{rev}:{rel.as_posix()}"],
            env=_git_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        if proc.returncode == 0:
            return proc.stdout, pkg
    return None


def main_projection(rev: str, module: str, qual: str, want: str = "") -> tuple[str, str] | None:
    """Main's function as ``(module:qual, text)``: at the same module, else a module
    at *rev* whose function of that name has the digest *want* (a byte-move)."""
    found = _source_at(None, rev, module)
    if found is not None:
        try:
            return f"{module}:{qual}", project(found[0], module, qual, is_package=found[1])
        except KeyError:
            pass
    last = qual.rsplit(".", 1)[-1]
    # git's own -w ends the name, so the pattern is a plain literal every git matches:
    # \b is a GNU regex extension that Apple's git ERE does not have.
    word = ["-l", "-w", "-E", f"def {last}"]
    proc = subprocess.run(
        ["git", "-C", str(REPO), "grep", *word, rev, "--", "src/kiro_crew"],
        env=_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    if proc.returncode not in (0, 1):  # 1 is "no match"; anything else is a git error
        raise RuntimeError(f"git grep at {rev}: {proc.stderr}")
    hits: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        rel = line.split(":", 1)[1]
        other = module_of(rel)
        src = _source_at(None, rev, other)
        if src is None:
            continue
        try:
            text = project(src[0], other, qual, is_package=src[1])
        except (KeyError, SyntaxError):
            continue
        hits.append((f"{other}:{qual}", text))
    # shortcut: elsewhere only an exact match counts; a changed function that also
    # moved reads as new (the same name in another module is often unrelated).
    exact = [h for h in hits if digest_of(h[1]) == want]
    return exact[0] if exact else None


def copy_seams(root: Path, data: ModuleType) -> set[tuple[str, str]]:
    """Functions that read a stored copy of the switch named in ``SWITCH_COPIES``."""
    out: set[tuple[str, str]] = set()
    for module, copies in getattr(data, "SWITCH_COPIES", {}).items():
        found = _source_at(root, None, module)
        if found is None:
            continue
        tree = ast.parse(found[0])
        parents = _parents(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and _dotted(node) in copies
            ):
                chain = _scope_chain(node, parents)
                if any(isinstance(n, _FUNCS) for n in chain):
                    out.add((module, _qualname(chain)))
    return out


def guard4_seams(root: Path, data: ModuleType) -> set[tuple[str, str]]:
    """What Guard 4 pins: the seams, the readers of a stored copy, the ruled plumbing and
    the main functions this branch edits without a switch read (``ungated`` rows)."""
    ungated = {k for k, row in read_rows().items() if row.kind == "ungated"}
    return set(data.SWITCH_SEAMS) | copy_seams(root, data) | set(data.OFF_PINNED) | ungated


def check_projection(
    seams: Iterable[tuple[str, str]],
    rows: dict[tuple[str, str], Row],
    data: ModuleType,
    root: Path = REPO,
    main_rev: str | None = None,
    merge_rev: str | None = None,
) -> list[Finding]:
    """Guard 4 on the tree at *root*: every seam's off projection has its pinned digest;
    a ``main`` row also equals main's function at *main_rev* (skipped when None). On a
    merge whose first parent *merge_rev* is main, a failed digest that is only main's edit
    merged passes (``rf_switch_guards_merge``)."""
    copies = getattr(data, "SWITCH_COPIES", {})
    out: list[Finding] = []
    seams = set(seams)
    where = "test/runtime_fabric_guard4_rows.tsv"
    for module, qual in sorted(seams | set(rows)):
        rel = f"src/{module.replace('.', '/')}.py"
        row = rows.get((module, qual))
        found = _source_at(root, None, module)
        try:
            text = (
                project(found[0], module, qual, frozenset(copies.get(module, ())), found[1])
                if found
                else None
            )
        except KeyError:
            text = None
        except Inexact as exc:
            out.append(Finding(rel, 0, "G4-inexact", f"{module}:{qual}: {exc}"))
            continue
        if text is None:
            out.append(Finding(where, 0, "G4-stale", f"{module}:{qual}: function not found"))
            continue
        if (module, qual) not in seams:
            out.append(Finding(where, 0, "G4-stale", f"{module}:{qual}: no longer a seam"))
            continue
        if row is None:
            out.append(
                Finding(
                    rel,
                    0,
                    "G4-unpinned",
                    f"{module}:{qual} has no row (off digest {digest_of(text)})",
                )
            )
            continue
        if digest_of(text) != row.digest and not (
            merge_rev and _gm.merged_is_mains(sys.modules[__name__], row, text, merge_rev)
        ):
            out.append(
                Finding(
                    rel,
                    0,
                    "G4-drift",
                    f"{module}:{qual}: off projection {digest_of(text)}, pinned {row.digest}",
                )
            )
        if row.kind == "shaped" and (not row.reason or row.reason.startswith("TODO")):
            out.append(
                Finding(where, 0, "G4-no-reason", f"{module}:{qual}: a shaped row needs a reason")
            )
        if row.kind == "main" and main_rev is not None:
            at = row.main_at or f"{module}:{qual}"
            mod_at, _, qual_at = at.partition(":")
            src = _source_at(None, main_rev, mod_at)
            try:
                main_text = project(src[0], mod_at, qual_at, is_package=src[1]) if src else None
            except KeyError:
                main_text = None
            if main_text is None or digest_of(main_text) != row.digest:
                out.append(
                    Finding(rel, 0, "G4-not-main", f"{module}:{qual}: not {at} at {main_rev}")
                )
    return out


def pin(
    seams: Iterable[tuple[str, str]],
    rows: dict[tuple[str, str], Row],
    data: ModuleType,
    main_rev: str,
    root: Path = REPO,
    lane_of: Callable[[str], str] = lambda m: "?",
) -> tuple[dict[tuple[str, str], Row], list[str]]:
    """Write or refresh a row per seam against main at *main_rev*. Returns the new rows
    and one printed line per change; a shaped row's reason is never rewritten."""
    copies = getattr(data, "SWITCH_COPIES", {})
    new = dict(rows)
    log: list[str] = []
    for module, qual in sorted(set(seams)):
        found = _source_at(root, None, module)
        if found is None:
            log.append(f"skip {module}:{qual}: module not found")
            continue
        try:
            text = project(found[0], module, qual, frozenset(copies.get(module, ())), found[1])
        except KeyError:
            log.append(f"skip {module}:{qual}: function not found")
            continue
        except Inexact as exc:
            log.append(f"skip {module}:{qual}: inexact: {exc}")
            continue
        digest = digest_of(text)
        old = rows.get((module, qual))
        hit = main_projection(main_rev, module, qual, digest)
        is_main = hit is not None and digest_of(hit[1]) == digest
        main_at = hit[0] if hit else ""
        same = hit is not None and hit[0] == f"{module}:{qual}"
        base = (digest_of(hit[1]), _gm.delta_digest(hit[1], text)) if same else ("", "")
        if old is None:
            row = Row(
                module,
                qual,
                digest,
                "main" if is_main else "shaped",
                lane_of(f"src/{module.replace('.', '/')}.py"),
                "" if is_main else (TODO_REASON if hit else "TODO: no main function found"),
                main_at,
                *base,
            )
            log.append(f"new {row.kind} {module}:{qual} {digest}")
        else:
            row = Row(
                old.module,
                old.function,
                digest,
                old.kind,
                old.lane,
                old.reason,
                main_at or old.main_at,
                *base,
            )
            if old.digest != digest:
                log.append(f"digest {module}:{qual} {old.digest} -> {digest}")
            if old.kind == "main" and not is_main:
                row.kind, row.reason = "shaped", TODO_REASON
                log.append(f"main -> shaped {module}:{qual}: no longer main's at {main_rev}")
            elif old.kind == "shaped" and is_main:
                log.append(
                    f"shaped -> main? {module}:{qual} now equals {main_at}; kept shaped, reason kept: {old.reason}"
                )
        new[(module, qual)] = row
    return new, log


def projection_diff(
    module: str, qual: str, data: ModuleType, main_rev: str, root: Path = REPO
) -> str:
    """Head's off projection against main's function, as a unified diff."""
    copies = getattr(data, "SWITCH_COPIES", {})
    found = _source_at(root, None, module)
    if found is None:
        return "module not found"
    text = project(found[0], module, qual, frozenset(copies.get(module, ())), found[1])
    hit = main_projection(main_rev, module, qual, digest_of(text))
    if hit is None:
        return "no main function found"
    return "\n".join(
        difflib.unified_diff(
            hit[1].splitlines(),
            text.splitlines(),
            f"main {hit[0]}",
            f"off {module}:{qual}",
            lineterm="",
            n=1,
        )
    )


# ── CLI ──────────────────────────────────────────────────────────────────────────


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
    )
    return 1 if findings else 0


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
        ],
    )
    parser.add_argument(
        "--main",
        help="off-projection / pin: main's sha (default MAIN_BASE; pin refuses a MAIN_BASE "
        "that is not the main the tree holds)",
    )
    parser.add_argument("--root", help="off-projection / pin: the tree to read (default this repo)")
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
        "-n", dest="workers", default="4", help="main-tests: xdist workers, 0 for none"
    )
    parser.add_argument(
        "pytest_args", nargs="*", help="main-tests: extra pytest arguments after --"
    )
    args = parser.parse_args(argv)
    data = load_data()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import rf_switch_guards_settings as gs

    held = ""
    if gs.reads_tree_main(args.guard, args.against_base):
        found, why = _gm.main_in_tree(REPO, data.MAIN_BASE)
        if found is None:
            print(f"{args.guard}: the main this tree holds is not named here: {why}")
            return 2
        held = found
    rev = gs.needs_main(args.guard, args.main, data.MAIN_BASE)
    if rev is not None and (refused := gs.refuse_without_main(rev, REPO)) is not None:
        return refused
    is_fabric = fabric_predicate(data)
    paths = list(args.paths or []) or (
        _lane_paths(data, args.lane)
        if args.lane and args.guard in {"switch-reads", "fabric-imports"}
        else []
    )
    if args.guard in {"off-projection", "pin"}:
        return _projection_cli(args, data, paths)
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
            [Finding(f"src/{f.path.replace('.', '/')}.py", 0, f.rule, f.detail) for f in found],
            data,
            "Guard 2 off-start",
        )
    if args.guard == "off-settings":
        return gs.off_settings_cli(SRC, REPO, held, data.OFF_SETTINGS_EXTRA, extract_base)
    files = list(args.paths or [])
    if not files:
        files = modified_test_files(held)
        if args.lane:
            mine = {k[0].split("::", 1)[0] for k in data.GUARD3_KNOWN if k[2] == args.lane}
            files = [f for f in files if f in mine]
    files, skipped = runnable_main_tests(files, held)
    for rel, why in skipped:
        print(f"skip {rel}: {why}")
    if not files:
        print("Guard 3 main-tests: no file to run")
        return 0
    failing, code = run_main_tests(files, held, args.workers, args.pytest_args)
    verdict = judge_main_tests(failing, set(files), data.GUARD3_KNOWN, data.MUST_BE_ZERO)
    for key in ("must_be_zero", "new", "allowed", "now_pass"):
        for line in verdict[key]:
            print(f"{key}: {line}")
    print(
        "Guard 3 main-tests: "
        + json.dumps({k: len(v) for k, v in verdict.items()})
        + f" files={len(files)} pytest_exit={code}"
    )
    return 1 if verdict["must_be_zero"] or verdict["new"] else 0


def _projection_cli(args: argparse.Namespace, data: ModuleType, paths: list[str]) -> int:
    root = Path(args.root).resolve() if args.root else REPO
    rev = args.main or data.MAIN_BASE
    seams = guard4_seams(root, data)
    rows = read_rows()
    if paths:
        mods = {module_of(p) for p in paths if p.endswith(".py")}
        dirs = tuple(module_of(p) + "." for p in paths if not p.endswith(".py"))
        keep = lambda m: m in mods or m.startswith(dirs)  # noqa: E731
        seams = {s for s in seams if keep(s[0])}
        rows = {k: r for k, r in rows.items() if keep(k[0])}
    if args.guard == "pin":
        if not args.main and (stale := stale_pin(root, data.MAIN_BASE)) is not None:
            print(stale)
            return 2
        new, log = pin(seams, rows, data, rev, root, lambda rel: data.FILE_LANE.get(rel, "?"))
        for line in log:
            print(line)
        merged = read_rows()
        merged.update(new)
        write_rows(merged)
        print(f"Guard 4 pin: {len(new)} row(s) against {rev}; {len(log)} change(s) printed")
        return 0
    found = check_projection(seams, rows, data, root, rev, _gm.main_past_pin(root, data.MAIN_BASE))
    if args.diff:
        for key, row in sorted(rows.items()):
            if row.kind == "shaped":
                print(f"--- shaped {key[0]}:{key[1]} ({row.reason})")
                print(projection_diff(key[0], key[1], data, rev, root))
    return _report(found, data, "Guard 4 off-projection")


def stale_pin(root: Path, base: str) -> str | None:
    """Why ``pin`` must not write against MAIN_BASE *base*: the tree at *root* holds
    another main, so main's columns would name one main and MAIN_BASE another. None
    when it holds *base*, or when the main it holds cannot be named (pin then reads
    *base*, which ``refuse_without_main`` already found)."""
    held, how = _gm.main_in_tree(root, base)
    if held is None or held == _gm._commit(root, base):
        return None
    return (
        f"pin: this tree holds main {held[:12]} ({how}), not MAIN_BASE {base}: set "
        f'MAIN_BASE = "{held[:12]}" in test/runtime_fabric_guard_data.py, then pin '
        "(or pass --main)"
    )


def _report_lane(data: ModuleType, module: str) -> str:
    rel = f"src/{module.replace('.', '/')}.py"
    return data.FILE_LANE.get(rel) or data.FILE_LANE.get(rel.replace(".py", "/__init__.py"), "?")


if __name__ == "__main__":
    sys.exit(main())
