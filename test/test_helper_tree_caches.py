"""Guard: no helper module under ``test/`` keeps a parsed tree past the tests that use it.

A helper (any ``test/**/*.py`` that is not a ``test_*.py`` module or a conftest) stays in
``sys.modules`` for the whole xdist worker, so whatever one of its module-level names
holds lives until the worker exits. A held set of ``ast`` trees is the costly case: every
later full garbage collection walks every node in it. One ``lru_cache`` memo kept 284k
nodes after ``test/metrics/test_metrics_schema.py``; one that cached a whole-repo scan
kept about ten times as many, and the tests after it on that worker spent about a hundred
times longer in full collections.

Two shapes keep trees:

- **A memo**: a ``functools.lru_cache`` or ``functools.cache`` on a module-level function
  that calls ``ast.parse`` (or ``compile`` with ``ast.PyCF_ONLY_AST``), directly or
  through another function of the same module, or whose return annotation names an
  ``ast`` type. It passes when every test module that imports its helper carries a
  ``tree_scan`` xdist group: ``test/conftest_tree_scan.py`` clears a helper's memos when
  the worker leaves such a group.
- **A holder**: a module-level variable that is bound to, or a module-level container
  that is given, a value carrying trees (at import, through ``global``, by subscript or by
  ``append``/``setdefault``/...), or a ``functools.cached_property`` whose method returns
  one. A value carries trees when it is a parse call, a call to a same-module function
  that returns trees (a whole-repo scan built that way included), a local name bound to
  one, or a container or comprehension whose elements are one. Nothing clears a holder,
  so it fails whatever group its importers are in.

Either one passes instead with a row in :data:`RELEASED_ANOTHER_WAY` naming how its trees
are released. Otherwise keep the trees for one call only (see
``metrics_schema_helpers._parse``), or keep what the callers extract instead of the trees.

shortcut: a memo built by calling ``lru_cache(...)(fn)`` rather than decorating, a cache
decorator imported under another name, a helper imported only through another helper, a
method reached through ``self``, and a tree carried inside an object of another class are
not followed; add them when one appears.
"""

from __future__ import annotations

import ast
import importlib
import re
import textwrap
from collections.abc import Callable
from pathlib import Path

import conftest_tree_scan
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_helper_tree_caches")

#: ``(helper path, name)`` -> how that memo's or holder's trees are released, one row per
#: site. A cached property is named ``Class.attribute``.
RELEASED_ANOTHER_WAY: dict[tuple[str, str], str] = {}

_CACHE_DECORATORS = frozenset({"cache", "lru_cache"})
_CONTAINER_STORES = frozenset({"add", "append", "extend", "insert", "setdefault", "update"})
_TREE_SCAN_MARK = re.compile(r"xdist_group\(\s*(?:name\s*=\s*)?[\"']tree_scan")

_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _assigned(node: ast.AST) -> list[ast.expr]:
    """The targets *node* binds when it is an assignment statement."""
    if isinstance(node, ast.Assign):
        return [
            leaf
            for target in node.targets
            for leaf in (target.elts if isinstance(target, ast.Tuple) else [target])
        ]
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
        return [node.target]
    return []


def _value(node: ast.AST) -> ast.expr | None:
    return node.value if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) else None


class _Helper:
    """What one helper's source imports and binds, and which functions parse or return trees."""

    def __init__(self, source: str) -> None:
        self.module = ast.parse(source)
        self.ast_aliases: set[str] = set()
        self.ast_names: dict[str, str] = {}
        self.functools_aliases: set[str] = set()
        self.functools_names: dict[str, str] = {}
        for node in self.module.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "ast":
                        self.ast_aliases.add(alias.asname or "ast")
                    elif alias.name == "functools":
                        self.functools_aliases.add(alias.asname or "functools")
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                for alias in node.names:
                    if node.module == "ast":
                        self.ast_names[alias.asname or alias.name] = alias.name
                    elif node.module == "functools":
                        self.functools_names[alias.asname or alias.name] = alias.name
        self.functions = {
            node.name: node for node in self.module.body if isinstance(node, _Function)
        }
        self.variables = {
            target.id
            for node in self.module.body
            for target in _assigned(node)
            if isinstance(target, ast.Name)
        }
        self.parsing = _grow(
            {name for name, func in self.functions.items() if self._parses(func)},
            lambda known: {
                name for name, func in self.functions.items() if _calls_any(func, known)
            },
        )
        self.returning: set[str] = set()
        self.returning = _grow(
            set(),
            lambda known: {
                name for name, func in self.functions.items() if self._returns_trees(func, known)
            },
        )

    def ast_member(self, node: ast.AST) -> str | None:
        """The ``ast`` member *node* names (``ast.parse``, or ``parse`` imported from ``ast``)."""
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in self.ast_aliases:
                return node.attr
            return None
        return self.ast_names.get(node.id) if isinstance(node, ast.Name) else None

    def functools_member(self, node: ast.expr) -> str | None:
        target = node.func if isinstance(node, ast.Call) else node
        if isinstance(target, ast.Attribute):
            if isinstance(target.value, ast.Name) and target.value.id in self.functools_aliases:
                return target.attr
            return None
        return self.functools_names.get(target.id) if isinstance(target, ast.Name) else None

    def is_parse_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        if self.ast_member(node.func) == "parse":
            return True
        return (
            isinstance(node.func, ast.Name)
            and node.func.id == "compile"
            and any(
                self.ast_member(sub) == "PyCF_ONLY_AST"
                for arg in (*node.args, *(k.value for k in node.keywords))
                for sub in ast.walk(arg)
            )
        )

    def _parses(self, node: ast.AST) -> bool:
        return any(self.is_parse_call(n) for n in ast.walk(node))

    def returns_ast(self, func: _Function) -> bool:
        return func.returns is not None and any(
            self.ast_member(sub) for sub in ast.walk(func.returns)
        )

    def carries(self, expr: ast.AST, local: set[str], returning: set[str] | None = None) -> bool:
        """Whether the value of *expr* is, or holds, a parsed tree."""
        returning = self.returning if returning is None else returning
        if self.is_parse_call(expr):
            return True
        if isinstance(expr, ast.Call):
            return isinstance(expr.func, ast.Name) and expr.func.id in returning
        if isinstance(expr, ast.Name):
            return expr.id in local
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            return any(self.carries(e, local, returning) for e in expr.elts)
        if isinstance(expr, ast.Dict):
            return any(self.carries(v, local, returning) for v in expr.values)
        if isinstance(expr, ast.IfExp):
            return self.carries(expr.body, local, returning) or self.carries(
                expr.orelse, local, returning
            )
        if isinstance(expr, (ast.Await, ast.Starred)):
            return self.carries(expr.value, local, returning)
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            bound = set(local)
            for comp in expr.generators:
                if any(
                    self.is_parse_call(sub)
                    or (isinstance(sub, ast.Name) and sub.id in bound)
                    or (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Name)
                        and sub.func.id in returning
                    )
                    for sub in ast.walk(comp.iter)
                ):
                    bound |= {n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name)}
            element = expr.value if isinstance(expr, ast.DictComp) else expr.elt
            return self.carries(element, bound, returning)
        return False

    def locals_carrying(self, func: _Function, returning: set[str] | None = None) -> set[str]:
        """The local names *func* binds to a value carrying trees."""
        return _grow(
            set(),
            lambda known: {
                target.id
                for node in ast.walk(func)
                if (value := _value(node)) is not None and self.carries(value, known, returning)
                for target in _assigned(node)
                if isinstance(target, ast.Name)
            },
        )

    def _returns_trees(self, func: _Function, returning: set[str]) -> bool:
        local = self.locals_carrying(func, returning)
        return any(
            isinstance(node, ast.Return)
            and node.value is not None
            and self.carries(node.value, local, returning)
            for node in ast.walk(func)
        )


def _grow(start: set[str], step: Callable[[set[str]], set[str]]) -> set[str]:
    """*start* grown by *step* until it stops changing."""
    known = set(start)
    while True:
        grown = step(known) | known
        if grown == known:
            return known
        known = grown


def _calls_any(node: ast.AST, names: set[str]) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in names
        for n in ast.walk(node)
    )


def tree_memos(source: str) -> list[str]:
    """The module-level memoised functions in *source* that can hold parsed trees."""
    helper = _Helper(source)
    return [
        name
        for name, func in helper.functions.items()
        if any(helper.functools_member(d) in _CACHE_DECORATORS for d in func.decorator_list)
        and (name in helper.parsing or helper.returns_ast(func))
    ]


def _holders_in_function(helper: _Helper, func: _Function) -> set[str]:
    """The module-level variables *func* stores a value carrying trees in."""
    declared = {
        name for node in ast.walk(func) if isinstance(node, ast.Global) for name in node.names
    }
    local = helper.locals_carrying(func)
    found = set()
    for node in ast.walk(func):
        value = _value(node)
        if value is not None and helper.carries(value, local):
            for target in _assigned(node):
                if isinstance(target, ast.Name) and target.id in declared:
                    found.add(target.id)
                elif (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in helper.variables
                ):
                    found.add(target.value.id)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CONTAINER_STORES
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in helper.variables
            and any(
                helper.carries(arg, local)
                for arg in (*node.args, *(k.value for k in node.keywords))
            )
        ):
            found.add(node.func.value.id)
    return found


def tree_holders(source: str) -> list[str]:
    """The module-level variables and cached properties in *source* that keep parsed trees."""
    helper = _Helper(source)
    found: set[str] = set()
    for node in helper.module.body:
        value = _value(node)
        if value is not None and helper.carries(value, set()):
            found.update(t.id for t in _assigned(node) if isinstance(t, ast.Name))
        elif isinstance(node, _Function):
            found |= _holders_in_function(helper, node)
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if not isinstance(member, _Function):
                    continue
                cached = any(
                    helper.functools_member(d) == "cached_property" for d in member.decorator_list
                )
                if cached and (
                    helper._returns_trees(member, helper.returning) or helper.returns_ast(member)
                ):
                    found.add(f"{node.name}.{member.name}")
                found |= _holders_in_function(helper, member)
    return sorted(found)


def _imports_module(source: str, stem: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            if any(alias.name.rpartition(".")[2] == stem for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.rpartition(".")[2] == stem:
                return True
    return False


def _helper_and_test_files() -> tuple[list[Path], list[Path]]:
    test_dir = source_corpus.repo_root() / "test"
    helpers, tests = [], []
    for path in source_corpus.repo_files_named(".py"):
        if not path.is_relative_to(test_dir):
            continue
        if path.name.startswith("test_"):
            tests.append(path)
        elif not path.name.startswith("conftest"):
            helpers.append(path)
    return helpers, tests


def _importers_outside_tree_scan(stem: str, tests: list[Path]) -> list[str]:
    """Why nothing releases helper *stem*'s memos: each test module importing it that
    carries no ``tree_scan`` group, or that no test module imports it at all."""
    importers, outside = 0, []
    pattern = re.compile(rf"\b{re.escape(stem)}\b")
    for path in tests:
        text = path.read_text(encoding="utf-8")
        if not pattern.search(text) or not _imports_module(text, stem):
            continue
        importers += 1
        if not _TREE_SCAN_MARK.search(text):
            rel = path.relative_to(source_corpus.repo_root()).as_posix()
            outside.append(f"{rel} imports it outside a tree_scan xdist group")
    return outside if importers else ["no test module imports it"]


def test_no_helper_keeps_parsed_trees_past_its_tests() -> None:
    helpers, tests = _helper_and_test_files()
    assert helpers, "found no helper module under test/, so this guard checked nothing"
    root = source_corpus.repo_root()
    problems, seen = [], set()
    for path in helpers:
        text = path.read_text(encoding="utf-8")
        if "ast" not in text:
            continue
        rel = path.relative_to(root).as_posix()
        for name in tree_holders(text):
            seen.add((rel, name))
            if (rel, name) not in RELEASED_ANOTHER_WAY:
                problems.append(
                    f"{rel}:{name} keeps parsed trees in a module-level variable or a "
                    "cached_property, which no tree_scan release clears"
                )
        memos = tree_memos(text)
        if not memos:
            continue
        outside = _importers_outside_tree_scan(path.stem, tests)
        for name in memos:
            seen.add((rel, name))
            if outside and (rel, name) not in RELEASED_ANOTHER_WAY:
                problems.append(f"{rel}:{name} memoises parsed trees; {'; '.join(outside)}")
    stale = sorted(set(RELEASED_ANOTHER_WAY) - seen)
    assert not stale, f"rows with no such memo or holder any more, delete them: {stale}"
    assert not problems, (
        "Keep the trees for one call, keep what callers extract instead, or put every "
        "importer of a memo in a tree_scan group (testing-conventions.md, Writing a test "
        "that is cheap on memory):\n" + "\n".join(problems)
    )


@pytest.mark.parametrize("kept", sorted(conftest_tree_scan.KEPT_ACROSS_GROUPS), ids=".".join)
def test_no_memo_kept_across_tree_scan_groups_keeps_parsed_trees(kept: tuple[str, str]) -> None:
    """A memo ``KEPT_ACROSS_GROUPS`` names is never emptied, so one that kept trees would
    hold them for the rest of the worker whichever group its importers are in."""
    module_name, name = kept
    source = Path(importlib.import_module(module_name).__file__ or "").read_text(encoding="utf-8")
    assert name not in tree_memos(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            """
            import ast, functools
            @functools.lru_cache(maxsize=None)
            def parse(path):
                return ast.parse(open(path).read())
            """,
            ["parse"],
        ),
        (
            """
            from ast import parse as read_tree
            from functools import cache
            @cache
            def index(path):
                return read_tree(path)
            """,
            ["index"],
        ),
        (
            """
            import ast
            import functools
            def _read(path):
                return ast.parse(path)
            @functools.cache
            def sites():
                return [node for node in ast.walk(_read("x"))]
            """,
            ["sites"],
        ),
        (
            """
            import ast, functools
            @functools.lru_cache(maxsize=1)
            def tree(text) -> ast.Module:
                return compile(text, "x", "exec", ast.PyCF_ONLY_AST)
            """,
            ["tree"],
        ),
        (
            """
            import ast, functools
            def parse(path):
                return ast.parse(path)
            @functools.lru_cache(maxsize=None)
            def text(path) -> str:
                return open(path).read()
            """,
            [],
        ),
    ],
    ids=["decorated-parse", "aliased-imports", "through-a-same-module-call", "compile", "none"],
)
def test_tree_memos_finds_each_spelling(source: str, expected: list[str]) -> None:
    assert tree_memos(textwrap.dedent(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            """
            import ast
            TREE = ast.parse(open(__file__).read())
            """,
            ["TREE"],
        ),
        (
            """
            import ast
            def _scan_repo(paths):
                return {path: ast.parse(open(path).read()) for path in paths}
            SCAN = _scan_repo(["a.py", "b.py"])
            """,
            ["SCAN"],
        ),
        (
            """
            import ast
            _SCAN = None
            def _build():
                return [ast.parse(text) for text in ("a", "b")]
            def repository_scan():
                global _SCAN
                if _SCAN is None:
                    _SCAN = _build()
                return _SCAN
            """,
            ["_SCAN"],
        ),
        (
            """
            import ast
            _TREES = {}
            def tree(path):
                if path not in _TREES:
                    _TREES[path] = ast.parse(open(path).read())
                return _TREES[path]
            """,
            ["_TREES"],
        ),
        (
            """
            from ast import parse
            _TREES: dict = {}
            def tree(path):
                parsed = parse(open(path).read())
                return _TREES.setdefault(path, parsed)
            """,
            ["_TREES"],
        ),
        (
            """
            import ast
            _NODES = []
            def collect(text):
                _NODES.extend(node for node in ast.walk(ast.parse(text)))
            """,
            ["_NODES"],
        ),
        (
            """
            import ast
            from functools import cached_property
            class Corpus:
                @cached_property
                def trees(self):
                    return [ast.parse(text) for text in ("a", "b")]
            CORPUS = Corpus()
            """,
            ["Corpus.trees"],
        ),
        (
            """
            import ast, functools
            _NAMES = {}
            _TEXTS = {}
            def names(path):
                tree = ast.parse(open(path).read())
                _NAMES[path] = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
                _TEXTS[path] = ast.dump(tree)
                return _NAMES[path]
            def _sites(paths):
                return sorted(n.lineno for p in paths for n in ast.walk(ast.parse(p)))
            SITES = _sites(["a.py"])
            class Corpus:
                @functools.cached_property
                def files(self):
                    return sorted(_TEXTS)
            """,
            [],
        ),
    ],
    ids=[
        "variable-bound-at-import",
        "whole-repo-scan-at-import",
        "global-rebound-lazily",
        "container-subscript-store",
        "container-method-store",
        "nodes-of-a-tree-stored",
        "cached-property",
        "only-what-callers-extract",
    ],
)
def test_tree_holders_finds_each_shape(source: str, expected: list[str]) -> None:
    assert tree_holders(textwrap.dedent(source)) == expected
