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
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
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
    return module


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
    """Whether a dotted name is a fabric-only module: listed, or a ``*_fabric`` module
    that exists under *src* (so ``freeze_runtime_fabric``, a function, is not one)."""
    named = set(data.FABRIC_ONLY) | set(data.FABRIC_ONLY_PLANNED)

    def is_fabric(module: str) -> bool:
        if module in named:
            return True
        if not (module.startswith("kiro_crew.") and module.rsplit(".", 1)[-1].endswith("_fabric")):
            return False
        path = src.joinpath(*module.split("."))
        return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()

    tails = sorted({m.rsplit(".", 1)[-1] for m in named})
    is_fabric.pattern = re.compile(r"\b(?:\w+_fabric|" + "|".join(map(re.escape, tails)) + r")\b")  # type: ignore[attr-defined]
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

    def __init__(self, tree: ast.Module, module: str, is_package: bool) -> None:
        self.switch: set[str] = set()
        self.env: set[str] = set()
        self.home: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                src = _resolve_from(module, is_package, node)
                for alias in node.names:
                    bound = alias.asname or alias.name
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
    rel: str, source: str, seams: frozenset[tuple[str, str]], is_fabric: Callable[[str], bool]
) -> list[Finding]:
    module = module_of(rel)
    if module == SWITCH_HOME or is_fabric(module):
        return []
    if SWITCH_NAME not in source and "RUNTIME_FABRIC" not in source:
        return []  # nothing to read: skip the parse
    tree = ast.parse(source, filename=rel)
    parents = _parents(tree)
    names = _Names(tree, module, rel.endswith("__init__.py"))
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
    if names.is_switch_call(test):
        return True
    if isinstance(test, ast.Name) and test.id in on_locals:
        return True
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
    return out


def _exits(body: list[ast.stmt]) -> bool:
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


def _guarded(
    node: ast.AST, parents: dict[ast.AST, ast.AST], tree: ast.Module, names: _Names
) -> str:
    """``""`` when *node* only runs with the switch on (or for type checking), else why not."""
    chain = _scope_chain(node, parents)
    fn = next((n for n in reversed(chain) if isinstance(n, _FUNCS)), None)
    on_locals = _on_locals(fn, tree, names)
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


def scan_fabric_imports(rel: str, source: str, is_fabric: Callable[[str], bool]) -> list[Finding]:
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
            why = _guarded(node, parents, tree, names)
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


def off_start_modules(
    src: Path, entries: Sequence[str], home: Path, timeout: float = 180.0
) -> list[str]:
    """``kiro_crew`` modules a fresh switch-off interpreter holds after importing *entries*."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(
        {
            "KIROCREW_HOME": str(home),
            ENV_LITERAL: "0",
            "PYTHONPATH": str(src),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE, *entries],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(home),
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"off-start probe exited {proc.returncode}: {proc.stderr[-2000:]}")
    return list(json.loads(proc.stdout.strip().splitlines()[-1]))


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
        capture_output=True,
        check=True,
        timeout=300,
    )
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True, timeout=300)


# ── Guard 3 ──────────────────────────────────────────────────────────────────────

MAIN_COPY_SUFFIX = "__on_main"


def modified_test_files(base: str) -> list[str]:
    """Python ``test_*.py`` files the branch modified (status M) since *base*."""
    out = subprocess.run(
        ["git", "-C", str(REPO), "diff", "--name-status", base, "HEAD", "--", "test"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,
    ).stdout
    files = []
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        if status == "M" and path.endswith(".py") and Path(path).name.startswith("test_"):
            files.append(path)
    return sorted(files)


def main_copy_name(rel: str) -> str:
    p = Path(rel)
    return (p.parent / f"{p.stem}{MAIN_COPY_SUFFIX}.py").as_posix()


def original_id(test_id: str) -> str:
    path, sep, rest = test_id.partition("::")
    return path.replace(f"{MAIN_COPY_SUFFIX}.py", ".py") + sep + rest


def failed_ids(junit: Path, root: Path = REPO) -> set[str]:
    """Failed or errored ids from pytest's junit xml, as ``path::Class::name``."""
    out: set[str] = set()
    for case in ET.parse(junit).getroot().iter("testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        classname, name = case.get("classname", ""), case.get("name", "")
        # ``--dist loadgroup`` appends ``@<xdist group>`` to the reported name.
        head, bracket, tail = name.rpartition("]")
        name = head + bracket + tail.split("@", 1)[0]
        parts = classname.split(".")
        # classname is ``test.dir.test_file[.Class]``; find where the file part ends.
        for cut in range(len(parts), 0, -1):
            if (root / Path(*parts[:cut])).with_suffix(".py").is_file():
                rel = "/".join(parts[:cut]) + ".py"
                out.add("::".join([rel, *parts[cut:], name]))
                break
    return {original_id(i) for i in out}


def judge_main_tests(
    failing: set[str],
    ran_files: set[str],
    known: Sequence[tuple[str, str, str, str]],
    must_be_zero: frozenset[str],
) -> dict[str, list[str]]:
    """Sort the failing ids of the files that ran against the reviewed list."""
    by_id = {k[0]: k for k in known}
    out: dict[str, list[str]] = {"must_be_zero": [], "new": [], "allowed": [], "now_pass": []}
    for tid in sorted(failing):
        row = by_id.get(tid)
        if row is None:
            out["new"].append(tid)
        elif row[1] in must_be_zero:
            out["must_be_zero"].append(f"{tid} [{row[2]} {row[1]}]")
        else:
            out["allowed"].append(f"{tid} [{row[2]} {row[1]}: {row[3]}]")
    for tid, _cls, lane, _why in known:
        if tid.split("::", 1)[0] in ran_files and tid not in failing:
            out["now_pass"].append(f"{tid} [{lane}]")
    return out


def run_main_tests(
    files: Sequence[str], workers: str, extra: Sequence[str]
) -> tuple[set[str], int]:
    """Write main's copy beside each file, run only the copies switch off, remove them.

    Main's copy sits next to the head's file under a new name, so the head's
    conftest and helpers apply and no file a lane edits is overwritten."""
    data = load_data()
    created: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="rf-guard3-") as tmp:
        base = Path(tmp)
        extract_base(data.MAIN_BASE, base, list(files))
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
            return (failed_ids(junit) if junit.is_file() else set()), proc.returncode
        finally:
            for dest in created:
                dest.unlink(missing_ok=True)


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
        "guard", choices=["switch-reads", "fabric-imports", "off-start", "main-tests"]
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
    is_fabric = fabric_predicate(data)
    paths = list(args.paths or []) or (
        _lane_paths(data, args.lane)
        if args.lane and args.guard in {"switch-reads", "fabric-imports"}
        else []
    )
    if args.guard == "switch-reads":
        found = [
            f
            for rel, src in iter_sources(paths or None)
            for f in scan_switch_reads(rel, src, data.SWITCH_SEAMS, is_fabric)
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
            for f in scan_fabric_imports(rel, src, is_fabric)
        ]
        return _report(found, data, "Guard 2 fabric-imports")
    if args.guard == "off-start":
        with tempfile.TemporaryDirectory(prefix="rf-guard2-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            loaded = off_start_modules(SRC, data.OFF_START_ENTRIES, home)
            base_loaded = None
            if args.against_base:
                extract_base(data.MAIN_BASE, Path(tmp), ["src"])
                base_loaded = off_start_modules(Path(tmp) / "src", data.OFF_START_ENTRIES, home)
        found = judge_off_start(loaded, is_fabric, base_loaded, data.OFF_LOAD_ALLOWED)
        if args.lane:
            found = [f for f in found if _report_lane(data, f.path) == args.lane]
        return _report(
            [Finding(f"src/{f.path.replace('.', '/')}.py", 0, f.rule, f.detail) for f in found],
            data,
            "Guard 2 off-start",
        )
    files = list(args.paths or [])
    if not files:
        files = modified_test_files(data.MAIN_BASE)
        if args.lane:
            mine = {k[0].split("::", 1)[0] for k in data.GUARD3_KNOWN if k[2] == args.lane}
            files = [f for f in files if f in mine]
    if not files:
        print("Guard 3 main-tests: no file to run")
        return 0
    failing, code = run_main_tests(files, args.workers, args.pytest_args)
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


def _report_lane(data: ModuleType, module: str) -> str:
    rel = f"src/{module.replace('.', '/')}.py"
    return data.FILE_LANE.get(rel) or data.FILE_LANE.get(rel.replace(".py", "/__init__.py"), "?")


if __name__ == "__main__":
    sys.exit(main())
