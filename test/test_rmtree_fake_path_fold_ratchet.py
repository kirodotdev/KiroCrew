r"""Ratchet: a test fake of ``shutil.rmtree`` folds ``\\?\`` before it compares a path.

On Windows ``platform_compat.rmtree_force`` calls ``shutil.rmtree`` with the
extended-length spelling of the tree (``\\?\C:\...``). A fake that tests its path
argument with ``==``, ``in`` or ``startswith`` against a plain path never matches
that spelling, so the fake silently does nothing and the test fails on the
Windows shards alone. ``shutil`` is one module for the whole process, so a fake installed for a
plain ``shutil.rmtree`` caller is also what ``rmtree_force`` reaches, today or
after a later change routes the caller through it.

So every function installed as ``rmtree`` (``monkeypatch.setattr``,
``mock.patch``, ``mock.patch.object``) under ``test/`` compares its path argument
only through ``path_identity.same_path`` or
``platform_compat.strip_extended_length_prefix``. The check follows the argument
through ``Path()``, ``str()``, ``os.fspath``, ``/``, ``.parent``, ``.parents``,
``.resolve()`` and the entries of ``.rglob()``/``.glob()``/``.iterdir()``. A
comparison that cannot meet the prefix says so on its line with
``# path-fold-ok: <reason>``. The rule and its reason:
``docs/system-specs/common/testing-conventions.md``, "A path a Windows helper
hands to a fake".

A fake is a lambda, a ``def`` the install names in its own scope (``self.<name>``
for a method), or the inner ``def`` of a factory the install calls.

shortcut: only fakes of ``rmtree`` are checked, and only comparisons inside the
fake. A recorded path asserted after the run (``seen == [tree]``), a fake bound
through ``functools.partial`` and a module swapped whole
(``SimpleNamespace(rmtree=f)``) are the doc's rule alone. Widen ``_FAKED`` when
another call is found receiving ``\\?\`` paths.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Union

from source_corpus import repo_files_named, repo_root

#: The faked callables whose first argument may arrive as ``\\?\...`` on Windows.
_FAKED = frozenset({"rmtree"})
#: Text a file must hold for any install of a fake above to exist in it: the quoted
#: target name. Plain substring tests, because a regex search over every test file
#: costs seconds.
_PREFILTER = tuple(f"{name}{quote}" for name in sorted(_FAKED) for quote in "\"'")
_FOLDS = frozenset({"same_path", "strip_extended_length_prefix"})
_OK = re.compile(r"#\s*path-fold-ok:\s*\S")
_WRAPS = frozenset(
    {
        "Path",
        "PurePath",
        "PureWindowsPath",
        "str",
        "fspath",
        "abspath",
        "normpath",
        "realpath",
        "normcase",
        "dirname",
        "join",
    }
)
_ITERS = frozenset({"sorted", "list", "tuple", "reversed", "set", "frozenset"})
_PATH_METHODS = frozenset(
    {
        "resolve",
        "absolute",
        "rglob",
        "glob",
        "iterdir",
        "joinpath",
        "with_name",
        "with_suffix",
        "lower",
        "casefold",
        "replace",
    }
)
_PATH_ATTRS = frozenset({"parent", "parents"})
_PREFIX_SENSITIVE_CALLS = frozenset({"startswith", "is_relative_to", "relative_to"})
#: Calls that turn a path into its text, so `x in <call>` is a substring test.
_TEXT_CALLS = frozenset({"str", "fspath", "lower", "casefold", "replace", "normcase"})
_FakeFn = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _path_like(node: ast.AST, tainted: set[str]) -> bool:
    """Whether *node* still spells the fake's path argument, prefix and all."""
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in _FOLDS:
            return False
        if isinstance(node.func, ast.Attribute) and name in _PATH_METHODS:
            return _path_like(node.func.value, tainted)
        if name in _WRAPS | _ITERS:
            return bool(node.args) and _path_like(node.args[0], tainted)
        return False
    if isinstance(node, ast.Attribute):
        return node.attr in _PATH_ATTRS and _path_like(node.value, tainted)
    if isinstance(node, ast.Subscript):
        return _path_like(node.value, tainted)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_like(node.left, tainted)
    if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        return _path_like(node.elt, tainted)
    return False


def _bound_names(target: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def _taint(fn: _FakeFn) -> set[str]:
    """The path parameter of *fn* and every name bound to a spelling of it."""
    positional = fn.args.posonlyargs + fn.args.args
    if positional and positional[0].arg in ("self", "cls"):
        positional = positional[1:]
    if positional:
        tainted = {positional[0].arg}
    elif fn.args.vararg is not None:
        tainted = {fn.args.vararg.arg}  # ``args[0]`` is then a subscript of it
    else:
        return set()
    while True:
        before = len(tainted)
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and _path_like(node.value, tainted):
                for target in node.targets:
                    tainted.update(_bound_names(target))
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if _path_like(node.value, tainted):
                    tainted.update(_bound_names(node.target))
            elif isinstance(node, ast.NamedExpr) and _path_like(node.value, tainted):
                tainted.update(_bound_names(node.target))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if _path_like(node.iter, tainted):
                    tainted.update(_bound_names(node.target))
        if len(tainted) == before:
            return tainted


def _prefix_sensitive(op: ast.cmpop, left: ast.expr, right: ast.expr, tainted: set[str]) -> bool:
    r"""Whether ``left <op> right`` answers differently once the path carries ``\\?\``.

    ``in`` against a path's TEXT is a substring test, which the prefix cannot
    break; ``in`` against a container of paths (``.parents``, a set) and ``==``
    can.
    """
    if isinstance(op, (ast.Eq, ast.NotEq)):
        return _path_like(left, tainted) or _path_like(right, tainted)
    if isinstance(op, (ast.In, ast.NotIn)):
        if _path_like(left, tainted):
            return True
        text = isinstance(right, ast.Call) and _call_name(right) in _TEXT_CALLS
        return _path_like(right, tainted) and not text
    return False


def _unfolded_compares(fn: _FakeFn) -> list[ast.expr]:
    tainted = _taint(fn)
    if not tainted:
        return []
    found: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            if any(
                _prefix_sensitive(op, left, right, tainted)
                for op, left, right in zip(node.ops, operands, operands[1:])
            ):
                found.append(node)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in _PREFIX_SENSITIVE_CALLS and (
                _path_like(node.func.value, tainted)
                or any(_path_like(a, tainted) for a in node.args)
            ):
                found.append(node)
    return found


def _replacement(call: ast.Call) -> ast.expr | None:
    """The fake a ``setattr`` / ``patch`` / ``patch.object`` call installs for ``rmtree``."""
    name = _call_name(call)
    args = call.args
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    if name == "setattr":
        dotted = bool(args) and isinstance(args[0], ast.Constant)
        target, value = (
            (args[0] if args else None, args[1] if len(args) > 1 else keywords.get("value"))
            if dotted
            else (
                args[1] if len(args) > 1 else keywords.get("name"),
                args[2] if len(args) > 2 else keywords.get("value"),
            )
        )
    elif name in ("object", "patch"):
        at = 1 if name == "object" else 0
        target = args[at] if len(args) > at else keywords.get("attribute" if at else "target")
        value = args[at + 1] if len(args) > at + 1 else None
        value = keywords.get("new", keywords.get("side_effect", value))
    else:
        return None
    if not (isinstance(target, ast.Constant) and isinstance(target.value, str)):
        return None
    return value if target.value.rsplit(".", 1)[-1] in _FAKED else None


_SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class _Bindings:
    """Which ``def`` a name means where it is used, scope by scope as Python resolves it."""

    def __init__(self, tree: ast.Module) -> None:
        self.parent: dict[int, ast.AST] = {}
        self.defs: dict[int, dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]]] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parent[id(child)] = node
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = self._scope_of(node)
                self.defs.setdefault(id(scope), {}).setdefault(node.name, []).append(node)

    def _scope_of(self, node: ast.AST) -> ast.AST:
        current = self.parent.get(id(node))
        while current is not None and not isinstance(current, _SCOPES):
            current = self.parent.get(id(current))
        assert current is not None, "every node below the module has a scope"
        return current

    def lookup(self, callee: ast.expr, at: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
        scope: ast.AST | None = self._scope_of(at)
        if isinstance(callee, ast.Attribute) and isinstance(callee.value, ast.Name):
            if callee.value.id not in ("self", "cls"):
                return []
            while scope is not None and not isinstance(scope, ast.ClassDef):
                scope = self.parent.get(id(scope))
            return list(self.defs.get(id(scope), {}).get(callee.attr, [])) if scope else []
        if not isinstance(callee, ast.Name):
            return []
        while scope is not None:
            if not isinstance(scope, ast.ClassDef):
                found = self.defs.get(id(scope), {}).get(callee.id)
                if found:
                    return list(found)
            scope = self.parent.get(id(scope))
        return []


def _fakes(bindings: _Bindings, replacement: ast.expr, at: ast.Call) -> list[_FakeFn]:
    """The function bodies *replacement* names: a lambda, a def, or a factory's inner defs."""
    if isinstance(replacement, ast.Lambda):
        return [replacement]
    if isinstance(replacement, ast.Call):
        inner: list[_FakeFn] = []
        for factory in bindings.lookup(replacement.func, at):
            inner += [
                n
                for n in ast.walk(factory)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                and n is not factory
            ]
        return inner
    return list(bindings.lookup(replacement, at))


def offenders_in(source: str, label: str) -> list[str]:
    """``<label>:<line>: <compare>`` for every unfolded path compare in an ``rmtree`` fake."""
    if not any(literal in source for literal in _PREFILTER):
        return []
    tree = ast.parse(source)
    bindings = _Bindings(tree)
    lines = source.splitlines()
    seen: set[int] = set()
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        replacement = _replacement(node)
        if replacement is None:
            continue
        for fn in _fakes(bindings, replacement, node):
            for compare in _unfolded_compares(fn):
                span = lines[compare.lineno - 1 : (compare.end_lineno or compare.lineno) + 1]
                if id(compare) in seen or any(_OK.search(line) for line in span):
                    continue
                seen.add(id(compare))
                out.append(f"{label}:{compare.lineno}: {ast.unparse(compare)}")
    return sorted(out)


def _candidate_files() -> list[Path]:
    """The test files holding a :data:`_PREFILTER` literal.

    ``git grep`` answers in well under a second; reading every one of the ~10k
    test files in Python costs seconds more on a Windows runner. It reads the same
    tracked and not-ignored files :func:`source_corpus.repo_files` lists, which is
    the fallback when git cannot answer.
    """
    root = repo_root()
    patterns = [arg for literal in _PREFILTER for arg in ("-e", literal)]
    argv = ["git", "-C", str(root), "grep", "--untracked", "-l", "-z", "-F", *patterns]
    try:
        out = subprocess.run(
            [*argv, "--", "test/*.py"],
            capture_output=True,
            timeout=60,  # flake-ok: bounds a git subprocess, not a wait on a condition
            cwd=str(root),
        )
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode in (0, 1):  # 1: no file matched
        names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
        return sorted(root / name for name in names if name)
    test_root = root / "test"
    return [p for p in repo_files_named(".py") if p.is_relative_to(test_root)]


def test_no_rmtree_fake_compares_an_unfolded_path() -> None:
    root = repo_root()
    offenders: list[str] = []
    for path in _candidate_files():
        source = path.read_text(encoding="utf-8")
        offenders += offenders_in(source, path.relative_to(root).as_posix())
    assert not offenders, (
        "A fake installed as shutil.rmtree compares its path argument as given. On "
        "Windows rmtree_force passes the \\\\?\\ spelling, so this never matches there. "
        "Compare with path_identity.same_path(path, expected), or mark a compare "
        "that cannot meet the prefix with '# path-fold-ok: <reason>':\n" + "\n".join(offenders)
    )


_BAD_DEF = """
def test_x(monkeypatch, tmp_path):
    real = shutil.rmtree

    def fake(path, *a, **k):
        if Path(path) == tmp_path:
            raise OSError("held")
        return real(path, *a, **k)

    monkeypatch.setattr(shutil, "rmtree", fake)
"""


def test_a_planted_unfolded_compare_is_caught() -> None:
    assert offenders_in(_BAD_DEF, "t.py") == ["t.py:6: Path(path) == tmp_path"]
    in_parents = _BAD_DEF.replace("Path(path) == tmp_path", "tmp_path in Path(path).parents")
    assert offenders_in(in_parents, "t.py") == ["t.py:6: tmp_path in Path(path).parents"]


def test_a_folded_compare_passes() -> None:
    folded = _BAD_DEF.replace("Path(path) == tmp_path", "same_path(path, tmp_path)")
    assert offenders_in(folded, "t.py") == []
    stripped = _BAD_DEF.replace(
        "Path(path) == tmp_path", "Path(strip_extended_length_prefix(path)) == tmp_path"
    )
    assert offenders_in(stripped, "t.py") == []


def test_a_marked_compare_passes() -> None:
    marked = _BAD_DEF.replace(
        "== tmp_path:", "== tmp_path:  # path-fold-ok: the caller never reaches rmtree_force"
    )
    assert offenders_in(marked, "t.py") == []


def test_lambda_factory_and_patch_installs_are_followed() -> None:
    lam = 'monkeypatch.setattr("kiro_crew.x.shutil.rmtree", lambda p, **k: str(p) in held)\n'
    assert offenders_in(lam, "t.py") == ["t.py:1: str(p) in held"]
    factory = """
def _failing_on(tree):
    def rmtree(path, *a, **k):
        if str(path).startswith(str(tree)):
            raise OSError("x")
    return rmtree

monkeypatch.setattr(snap.shutil, "rmtree", _failing_on(home))
"""
    assert offenders_in(factory, "t.py") == ["t.py:4: str(path).startswith(str(tree))"]
    patched = """
def fake(path, *a, **k):
    for f in sorted(p for p in Path(path).rglob("*") if p.is_file()):
        if f == held:
            raise OSError("x")

with mock.patch.object(shutil, "rmtree", side_effect=fake):
    pass
"""
    assert offenders_in(patched, "t.py") == ["t.py:4: f == held"]


def test_keyword_installs_bound_methods_and_annotations_are_followed() -> None:
    by_keyword = _BAD_DEF.replace('"rmtree", fake)', '"rmtree", value=fake)')
    assert offenders_in(by_keyword, "t.py") == ["t.py:6: Path(path) == tmp_path"]
    method = """
class TestX:
    def fake(self, path, *a, **k):
        here: Path = Path(path)
        if here == self.tree:
            raise OSError("x")

    def test_x(self, monkeypatch):
        monkeypatch.setattr(shutil, "rmtree", self.fake)
"""
    # A bound method's first positional parameter is ``self``; the path is the next one.
    assert offenders_in(method, "t.py") == ["t.py:5: here == self.tree"]
    varargs = 'monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: Path(a[0]) == home)\n'
    assert offenders_in(varargs, "t.py") == ["t.py:1: Path(a[0]) == home"]
    spelled = _BAD_DEF.replace("Path(path) == tmp_path", "str(path).lower() == low")
    assert offenders_in(spelled, "t.py") == ["t.py:6: str(path).lower() == low"]
    parent = _BAD_DEF.replace("Path(path) == tmp_path", "os.path.dirname(path) == top")
    assert offenders_in(parent, "t.py") == ["t.py:6: os.path.dirname(path) == top"]


def test_a_marker_on_the_closing_line_of_a_split_compare_counts() -> None:
    split = _BAD_DEF.replace(
        "        if Path(path) == tmp_path:\n",
        "        if (\n            Path(path) == tmp_path\n        ):  # path-fold-ok: built by the fake\n",
    )
    assert offenders_in(split, "t.py") == []


def test_a_same_named_def_in_another_test_is_not_the_fake() -> None:
    source = """
def test_a(monkeypatch):
    def fake(path, *a, **k):
        return None

    monkeypatch.setattr(shutil, "rmtree", fake)


def test_b(monkeypatch):
    def fake(path):
        return Path(path) == tree

    monkeypatch.setattr(os, "rename", fake)
"""
    assert offenders_in(source, "t.py") == []


def test_a_compare_the_prefix_cannot_reach_passes() -> None:
    by_name = _BAD_DEF.replace("Path(path) == tmp_path", 'Path(path).name == "memory"')
    assert offenders_in(by_name, "t.py") == []
    substring = _BAD_DEF.replace("Path(path) == tmp_path", '"memory" in str(path)')
    assert offenders_in(substring, "t.py") == []
    other_fake = _BAD_DEF.replace('"rmtree"', '"unlink"')
    assert offenders_in(other_fake, "t.py") == []
