"""Which module caches the test floor names in one statement.

A cache counts as named only when ONE top-level statement of a floor file (a guard, a
helper, one entry of a module table) names both its module and the cache. The name and
the module in two unrelated statements do not count. A fixture a test must request by
name, or one scoped wider than a test, resets nothing per test and is not read.

A statement names a module through any of these spellings:

* a dotted string (``"kiro_crew.dashboard.state"``, ``"kiro_crew.x.y._NAME"``), or a
  name bound to one;
* a ``kiro_crew.`` package prefix joined to a leaf string in the same statement
  (``base + "daemon.session_describe"``, ``f"kiro_crew.apps.registry_pipeline.{leaf}"``);
* an ``import`` of it, in the statement or at the top of the floor file, or its dotted
  path in the code (``kiro_crew.x.y._C.clear()``);
* a top-level tuple of dotted strings the statement iterates (``for name in _MODULES``);
* a facade, which names the modules it serves: a ``_facade_mirror`` facade forwards a
  read or write of a name to the owner in its ``_OWNERS`` that defines it, and a
  ``_facade_compose`` facade runs the functions of the parts it imports ``as _<name>``
  against its own namespace.

Each spelling names the longest module it reaches that has a source file, never the
packages above it, so a statement about ``board.canvas`` does not vouch for
``board/__init__.py``. The cache is named when its name is a word of the statement or
of a floor helper the statement calls.

Plain module, never collected.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterable

_DOTTED = re.compile(r"kiro_crew(?:\.\w+)+")
_PREFIX = re.compile(r"^kiro_crew(?:\.\w+)*\.$")
_LEAF = re.compile(r"^\w+(?:\.\w+)*$")
_WORD = re.compile(r"\w+")


def module_of(rel: str) -> str:
    """``dashboard/state.py`` -> ``kiro_crew.dashboard.state``."""
    parts = rel[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["kiro_crew", *parts])


def _fold(node: ast.AST, consts: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _fold(node.left, consts), _fold(node.right, consts)
        return left + right if left is not None and right is not None else None
    return None


def _words(node: ast.AST, lines: list[str]) -> set[str]:
    return set(_WORD.findall("\n".join(lines[node.lineno - 1 : node.end_lineno])))


def _span_words(node: ast.AST) -> set[str]:
    """The words of *node* itself, not of the lines it shares with its neighbours."""
    return set(_WORD.findall(ast.unparse(node)))


def _runs_per_test(node: ast.AST) -> bool:
    """False for a fixture a test must ask for by name, or one that outlives a test."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return True
    for deco in node.decorator_list:
        call = deco if isinstance(deco, ast.Call) else None
        target = call.func if call is not None else deco
        if ast.unparse(target) not in ("pytest.fixture", "fixture"):
            continue
        keywords = {k.arg: k.value for k in call.keywords} if call is not None else {}
        autouse = keywords.get("autouse")
        scope = keywords.get("scope")
        if not (isinstance(autouse, ast.Constant) and autouse.value is True):
            return False
        if scope is not None and not (
            isinstance(scope, ast.Constant) and scope.value == "function"
        ):
            return False
    return True


class FloorStatements:
    """Module -> the words of each per-test floor statement that names it."""

    def __init__(self, sources: Iterable[str], src_root: Path) -> None:
        self._src_root = src_root
        self._is_module: dict[str, bool] = {}
        self._owners: dict[str, tuple[str, ...]] = {}
        self._units: dict[str, list[frozenset[str]]] = {}
        for text in sources:
            self._read(text)

    def _module(self, dotted: str) -> str | None:
        """The longest prefix of *dotted* that has a source file under the source root."""
        segs = dotted.split(".")
        for end in range(len(segs), 1, -1):
            candidate = ".".join(segs[:end])
            if candidate not in self._is_module:
                leaf = self._src_root.joinpath(*segs[1:end])
                self._is_module[candidate] = (
                    leaf.with_suffix(".py").is_file() or (leaf / "__init__.py").is_file()
                )
            if self._is_module[candidate]:
                return candidate
        return None

    def _mirrored(self, module: str) -> tuple[str, ...]:
        """The modules a facade *module* serves; ``()`` when it is not one."""
        if module not in self._owners:
            leaf = self._src_root.joinpath(*module.split(".")[1:])
            owners: tuple[str, ...] = ()
            for path in (leaf.with_suffix(".py"), leaf / "__init__.py"):
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                listed = re.search(r"_OWNERS\s*(?::[^=]*)?=\s*\(([^)]*)\)", text, re.S)
                if "_facade_mirror" in text and listed:
                    owners = tuple(_DOTTED.findall(listed.group(1)))
                elif "_facade_compose" in text:
                    parts = re.findall(
                        r"^from (kiro_crew(?:\.\w+)*) import (\w+) as _\w+", text, re.M
                    )
                    owners = tuple(
                        m
                        for m in (self._module(f"{pkg}.{leaf}") for pkg, leaf in parts)
                        if m is not None and m != module
                    )
                break
            self._owners[module] = owners
        return self._owners[module]

    def _read(self, text: str) -> None:
        tree = ast.parse(text)
        lines = text.splitlines()
        consts: dict[str, str] = {}
        tuples: dict[str, list[str]] = {}
        tables: dict[str, ast.Dict] = {}
        imported: dict[str, str] = {}
        helpers: dict[str, ast.AST] = {}
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                for target in targets:
                    if not isinstance(target, ast.Name) or value is None:
                        continue
                    folded = _fold(value, consts)
                    if folded is not None:
                        consts[target.id] = folded
                    if isinstance(value, ast.Dict):
                        tables[target.id] = value
                    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
                        tuples[target.id] = [
                            e.value
                            for e in value.elts
                            if isinstance(e, ast.Constant) and isinstance(e.value, str)
                        ]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    imported[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported[alias.asname or alias.name] = alias.name
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                helpers[node.name] = node

        def modules(node: ast.AST) -> set[str]:
            spelled: set[str] = set()
            prefixes: set[str] = set()
            leaves: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.JoinedStr) and sub.values:
                    head = sub.values[0]
                    if isinstance(head, ast.Constant) and _PREFIX.match(str(head.value)):
                        prefixes.add(head.value)
                    continue
                if isinstance(sub, ast.ImportFrom) and sub.module and sub.level == 0:
                    spelled.update(f"{sub.module}.{alias.name}" for alias in sub.names)
                elif isinstance(sub, ast.Import):
                    spelled.update(alias.name for alias in sub.names)
                elif isinstance(sub, ast.Attribute):
                    spelled.update(_DOTTED.findall(ast.unparse(sub)))
                elif isinstance(sub, ast.Name):
                    if sub.id in imported:
                        spelled.add(imported[sub.id])
                    for entry in tuples.get(sub.id, ()):
                        spelled.update(_DOTTED.findall(entry))
                text = (
                    _fold(sub, consts)
                    if isinstance(sub, (ast.Constant, ast.Name, ast.BinOp))
                    else None
                )
                if text is None:
                    continue
                spelled.update(_DOTTED.findall(text))
                if _PREFIX.match(text):
                    prefixes.add(text)
                elif _LEAF.match(text):
                    leaves.add(text)
            spelled.update(p + leaf for p in prefixes for leaf in leaves)
            found = {m for m in map(self._module, spelled) if m is not None}
            for module in list(found):
                found.update(self._mirrored(module))
            return found

        for node in tree.body:
            value = getattr(node, "value", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(value, ast.Dict):
                # One unit per table entry, so one module's entry cannot vouch for another's.
                for key, entry in zip(value.keys, value.values):
                    if key is None:
                        continue
                    words = _span_words(entry)
                    if isinstance(entry, ast.Name) and entry.id in tables:
                        words |= _span_words(tables[entry.id])
                    self._add(modules(key), words)
                continue
            if not _runs_per_test(node):
                continue
            named = modules(node)
            if not named:
                continue
            words = _words(node, lines)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    helper = helpers.get(sub.func.id)
                    if helper is not None and helper is not node:
                        words |= _words(helper, lines)
            self._add(named, words)

    def _add(self, modules: set[str], words: set[str]) -> None:
        frozen = frozenset(words)
        for module in modules:
            self._units.setdefault(module, []).append(frozen)

    def names(self, rel: str, name: str) -> bool:
        """Whether one per-test floor statement names *rel*'s module and its cache *name*."""
        return any(name in words for words in self._units.get(module_of(rel), ()))
