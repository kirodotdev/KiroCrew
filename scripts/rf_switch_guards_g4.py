"""Guard 4 of ``rf_switch_guards``: the off projection of every seam, pinned per row.

``off-projection`` folds the switch off in each function that reads it (``_Fold``),
digests what is left and compares it with the row ``pin`` wrote in
``test/runtime_fabric_guard4_rows.tsv``: a ``main`` row must be main's function, a
``shaped`` row names why it is not, an ``ungated`` row is a main function we edited
without a switch read. ``pin`` writes those rows against MAIN_BASE.

This file is one responsibility split out of ``scripts/rf_switch_guards.py`` and is not
loaded on its own: that module runs this body in its own namespace (``_compose``), so the
code here reads its names (``REPO``, ``Finding``, ``_Names``, ``_gm`` ...) as globals and a
patch through ``rf_switch_guards`` -- ``monkeypatch.setattr(g, "main_projection", ...)``,
``g.REPO`` -- reaches it, as when it was one file. Import every name from there.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Callable, Iterable, Sequence

if TYPE_CHECKING:  # the names this body reads from the module that runs it
    from rf_switch_guards import (
        _FUNCS,
        _PROXIES,
        REPO,
        Finding,
        _dotted,
        _git_env,
        _gm,
        _Names,
        _parents,
        _qualname,
        _report,
        _rows,
        _scope_chain,
        module_of,
    )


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
#: The kinds whose ``reason`` a person wrote reading our lines against main's function.
_READ_KINDS = ("shaped", "ungated")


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


def sources_at(rev: str, modules: Iterable[str]) -> dict[str, tuple[str, bool] | None]:
    """:func:`_source_at` at *rev* for each of *modules*, read by one git process."""
    names = list(modules)
    stems = ["/".join(("src", *name.split("."))) for name in names]
    asked = [f"{rev}:{stem}{end}" for stem in stems for end in (".py", "/__init__.py")]
    out = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "--batch"],
        env=_git_env(),
        input="".join(f"{name}\n" for name in asked).encode(),
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    texts: list[str | None] = []
    for name in asked:
        header, _, out = out.partition(b"\n")
        if header == f"{name} missing".encode():
            texts.append(None)
            continue
        size = int(header.split()[2])
        texts.append(out[:size].decode("utf-8").replace("\r\n", "\n"))
        out = out[size + 1 :]
    pairs = zip(names, texts[::2], texts[1::2], strict=True)
    return {
        name: (module, False) if module is not None else (init, True) if init is not None else None
        for name, module, init in pairs
    }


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


def guard4_seams(root: Path, data: ModuleType, rows_path: Path = ROWS_PATH) -> set[tuple[str, str]]:
    """What Guard 4 pins: the seams, the readers of a stored copy, the ruled plumbing and
    the main functions this branch edits without a switch read (``ungated`` rows)."""
    ungated = {k for k, row in read_rows(rows_path).items() if row.kind == "ungated"}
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
                    _rows.guard4_hint(sys.modules[__name__], data, module, qual, root),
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
        if row.kind in _READ_KINDS and (not row.reason or row.reason.startswith("TODO")):
            out.append(
                Finding(
                    where, 0, "G4-no-reason", f"{module}:{qual}: a {row.kind} row needs a reason"
                )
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


def judge_tree(
    root: Path,
    data: ModuleType,
    rows: dict[tuple[str, str], Row],
    seams: Iterable[tuple[str, str]],
    pinned: str,
) -> tuple[list[Finding], list[Finding], str]:
    """Guard 4 on the clone at *root* as its whole-tree test and ``off-projection`` judge
    it: ``(red, set aside, why)``. Main's side is read live where the tree holds a main
    other than *pinned* (MAIN_BASE, ``main_past_pin``); the drift a clone cannot judge, or
    that finds no bug once this PR has landed, is set aside (``drift_aside``). The
    structural findings (inexact, stale, unpinned, no reason) are always judged."""
    merge_rev = _gm.main_past_pin(root, pinned)
    found = check_projection(seams, rows, data, root, None, merge_rev)
    aside, why = _gm.drift_aside(found, rows, root, pinned)
    return [f for f in found if f not in aside], aside, why


def pin(
    seams: Iterable[tuple[str, str]],
    rows: dict[tuple[str, str], Row],
    data: ModuleType,
    main_rev: str,
    root: Path = REPO,
    lane_of: Callable[[str], str] = lambda m: "?",
) -> tuple[dict[tuple[str, str], Row], list[str]]:
    """Write or refresh a row per seam against main at *main_rev*. Returns the new rows
    and one printed line per change. A shaped or ungated row's reason reads our lines
    against main's function, so it is kept while that function keeps the ``main_digest``
    it was read against, and set back to :data:`TODO_REASON` once it does not (D6):
    ``G4-no-reason`` then asks a person to read it again. A row that stores no
    ``main_digest`` (``main_at`` names another function) keeps its reason."""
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
            if old.kind in _READ_KINDS and old.main_digest and base[0] != old.main_digest:
                row.reason = TODO_REASON
                log.append(f"reason reset {module}:{qual}: main's function changed at {main_rev}")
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


# ── CLI: off-projection and pin ─────────────────────────────────────────────────


def _projection_cli(args: argparse.Namespace, data: ModuleType, paths: list[str]) -> int:
    root = Path(args.root).resolve() if args.root else REPO
    rev = args.main or data.MAIN_BASE
    rows_path = root / _gm.ROWS_FILE if args.root else ROWS_PATH
    seams = guard4_seams(root, data, rows_path)
    rows = read_rows(rows_path)
    if paths:
        mods = {module_of(p) for p in paths if p.endswith(".py")}
        dirs = tuple("" if p == "." else f"{p}/" for p in paths if not p.endswith(".py"))
        keep = lambda m: m in mods or f"src/{m.replace('.', '/')}/".startswith(dirs)  # noqa: E731
        seams = {s for s in seams if keep(s[0])}
        rows = {k: r for k, r in rows.items() if keep(k[0])}
    if args.guard == "pin":
        if not args.main and (stale := stale_pin(root, data.MAIN_BASE)) is not None:
            print(stale)
            return 2
        new, log = pin(seams, rows, data, rev, root, lambda rel: data.FILE_LANE.get(rel, "?"))
        for line in log:
            print(line)
        merged = read_rows(rows_path)
        merged.update(new)
        write_rows(merged, rows_path)
        print(f"Guard 4 pin: {len(new)} row(s) against {rev}; {len(log)} change(s) printed")
        return 0
    if not args.main and _gm.landed(root, data.MAIN_BASE) is not None:
        rev = None  # landed: a main row's pin at MAIN_BASE guards nothing (M1)
    found = check_projection(seams, rows, data, root, rev, _gm.main_past_pin(root, data.MAIN_BASE))
    aside, why = _gm.drift_aside(found, rows, root, data.MAIN_BASE)
    for finding in aside:
        print(f"not judged: {finding}")
    if aside:
        print(f"Guard 4 off-projection: {len(aside)} drift finding(s) not judged: {why}")
    if args.diff and rev is not None:
        for key, row in sorted(rows.items()):
            if row.kind == "shaped":
                print(f"--- shaped {key[0]}:{key[1]} ({row.reason})")
                print(projection_diff(key[0], key[1], data, rev, root))
    return _report([f for f in found if f not in aside], data, "Guard 4 off-projection")


def stale_pin(root: Path, base: str) -> str | None:
    """Why ``pin`` must not write against MAIN_BASE *base*: the tree at *root* holds
    another main, so main's columns would name one main and MAIN_BASE another. None
    when it holds *base*, or when the main it holds cannot be named (pin then reads
    *base*, which ``refuse_without_main`` already found)."""
    held, how = _gm.main_in_tree(root, base)
    if held is None or held == _gm._commit(root, base):
        return None
    return (
        f"pin: this tree holds main {held[:12]} ({how}), not MAIN_BASE {base}: run "
        "python3 scripts/rf_switch_guards.py repin, which sets "
        f'MAIN_BASE = "{held[:12]}" in test/runtime_fabric_guard_data.py and pins '
        f"(or pass --main) ({_gm.SPEC})"
    )
