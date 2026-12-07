r"""Ratchet: a test fake of ``shutil.rmtree`` folds ``\\?\`` before it compares a path.

On Windows ``platform_compat.rmtree_force`` calls ``shutil.rmtree`` with the
extended-length spelling of the tree (``\\?\C:\...``). A fake that tests its path
argument with ``==``, ``in`` or ``startswith`` against a plain path never matches
that spelling, so the fake silently does nothing and the test fails on the
Windows shards alone: ``test_snapshot_replace_db_sidecars.py`` reddened main that
way. ``shutil`` is one module for the whole process, so a fake installed for a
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

shortcut: only fakes of ``rmtree`` are checked, and only comparisons inside the
fake; a recorded path asserted after the run (``seen == [tree]``) is the doc's
rule alone. Widen ``_FAKED`` when another call is found receiving ``\\?\`` paths.
"""

from __future__ import annotations

import ast
import re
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
    {"Path", "PurePath", "PureWindowsPath", "str", "fspath", "abspath", "normpath", "realpath"}
)
_ITERS = frozenset({"sorted", "list", "tuple", "reversed", "set", "frozenset"})
_PATH_METHODS = frozenset(
    {"resolve", "absolute", "rglob", "glob", "iterdir", "joinpath", "with_name", "with_suffix"}
)
_PATH_ATTRS = frozenset({"parent", "parents"})
_PREFIX_SENSITIVE_CALLS = frozenset({"startswith", "is_relative_to", "relative_to"})
_COMPARE_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn)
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
    """The first parameter of *fn* and every name bound to a spelling of it."""
    positional = fn.args.posonlyargs + fn.args.args
    if not positional:
        return set()
    tainted = {positional[0].arg}
    while True:
        before = len(tainted)
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and _path_like(node.value, tainted):
                for target in node.targets:
                    tainted.update(_bound_names(target))
            elif isinstance(node, ast.NamedExpr) and _path_like(node.value, tainted):
                tainted.update(_bound_names(node.target))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if _path_like(node.iter, tainted):
                    tainted.update(_bound_names(node.target))
        if len(tainted) == before:
            return tainted


def _unfolded_compares(fn: _FakeFn) -> list[ast.expr]:
    tainted = _taint(fn)
    if not tainted:
        return []
    found: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            if any(isinstance(op, _COMPARE_OPS) for op in node.ops) and any(
                _path_like(o, tainted) for o in operands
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
    strings = [
        a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)
    ]
    if not strings or strings[0].rsplit(".", 1)[-1] not in _FAKED:
        return None
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    if name == "setattr":
        return call.args[-1] if len(call.args) >= 2 else keywords.get("value")
    if name == "object":
        if len(call.args) >= 3:
            return call.args[2]
        return keywords.get("new") or keywords.get("side_effect")
    if name == "patch":
        if len(call.args) >= 2:
            return call.args[1]
        return keywords.get("new") or keywords.get("side_effect")
    return None


def _fakes(tree: ast.Module, replacement: ast.expr) -> list[_FakeFn]:
    """The function bodies *replacement* names: a lambda, a def, or a factory's inner defs."""
    defs: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(node.name, []).append(node)
    if isinstance(replacement, ast.Lambda):
        return [replacement]
    if isinstance(replacement, ast.Name):
        return list(defs.get(replacement.id, []))
    if isinstance(replacement, ast.Call) and isinstance(replacement.func, ast.Name):
        inner: list[_FakeFn] = []
        for factory in defs.get(replacement.func.id, []):
            inner += [
                n
                for n in ast.walk(factory)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                and n is not factory
            ]
        return inner
    return []


def offenders_in(source: str, label: str) -> list[str]:
    """``<label>:<line>: <compare>`` for every unfolded path compare in an ``rmtree`` fake."""
    if not any(literal in source for literal in _PREFILTER):
        return []
    tree = ast.parse(source)
    lines = source.splitlines()
    seen: set[int] = set()
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        replacement = _replacement(node)
        if replacement is None:
            continue
        for fn in _fakes(tree, replacement):
            for compare in _unfolded_compares(fn):
                if id(compare) in seen or _OK.search(lines[compare.lineno - 1]):
                    continue
                seen.add(id(compare))
                out.append(f"{label}:{compare.lineno}: {ast.unparse(compare)}")
    return sorted(out)


def _test_files() -> list[Path]:
    test_root = repo_root() / "test"
    return [p for p in repo_files_named(".py") if p.is_relative_to(test_root)]


def test_no_rmtree_fake_compares_an_unfolded_path() -> None:
    root = repo_root()
    offenders: list[str] = []
    for path in _test_files():
        source = path.read_text(encoding="utf-8")
        offenders += offenders_in(source, path.relative_to(root).as_posix())
    assert not offenders, (
        "A fake installed as shutil.rmtree compares its path argument as given. On "
        "Windows rmtree_force passes the \\\\?\\ spelling, so this never matches there. "
        "Compare with path_identity.same_path(path, expected), or mark a compare "
        "that cannot meet the prefix with '# path-fold-ok: <reason>':\n" + "\n".join(offenders)
    )


_BAD_DEF = '''
def test_x(monkeypatch, tmp_path):
    real = shutil.rmtree

    def fake(path, *a, **k):
        if Path(path) == tmp_path:
            raise OSError("held")
        return real(path, *a, **k)

    monkeypatch.setattr(shutil, "rmtree", fake)
'''


def test_a_planted_unfolded_compare_is_caught() -> None:
    assert offenders_in(_BAD_DEF, "t.py") == ["t.py:6: Path(path) == tmp_path"]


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
    factory = '''
def _failing_on(tree):
    def rmtree(path, *a, **k):
        if str(path).startswith(str(tree)):
            raise OSError("x")
    return rmtree

monkeypatch.setattr(snap.shutil, "rmtree", _failing_on(home))
'''
    assert offenders_in(factory, "t.py") == ["t.py:4: str(path).startswith(str(tree))"]
    patched = '''
def fake(path, *a, **k):
    for f in sorted(p for p in Path(path).rglob("*") if p.is_file()):
        if f == held:
            raise OSError("x")

with mock.patch.object(shutil, "rmtree", side_effect=fake):
    pass
'''
    assert offenders_in(patched, "t.py") == ["t.py:4: f == held"]


def test_a_compare_the_prefix_cannot_reach_passes() -> None:
    by_name = _BAD_DEF.replace("Path(path) == tmp_path", 'Path(path).name == "memory"')
    assert offenders_in(by_name, "t.py") == []
    other_fake = _BAD_DEF.replace('"rmtree"', '"unlink"')
    assert offenders_in(other_fake, "t.py") == []
