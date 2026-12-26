"""Which module caches the test floor resets, read one floor statement at a time.

A cache counts as reset only when ONE top-level statement of a floor file (a guard, a
helper, one entry of a module table) names both its module and the cache. A word match
over the whole floor text would also accept a cache whose name and module stem appear
in unrelated statements (``crew_log/lease.py::_held`` matched "lease" in a comment and
another module's ``_held``), and the ratchet would then let it ship with no reset.

A statement names a module through any of these spellings:

* a dotted string (``"kiro_crew.dashboard.state"``), or a name bound to one;
* a ``kiro_crew.`` package prefix joined to a leaf string in the same statement
  (``base + "daemon.session_describe"``, ``f"kiro_crew.apps.registry_pipeline.{leaf}"``);
* an ``import`` of it, in the statement or at the top of the floor file;
* a top-level tuple of dotted strings the statement iterates (``for name in _MODULES``);
* a facade that serves it: a ``_facade_mirror`` module's ``_OWNERS``, or the parts a
  ``_facade_compose`` module imports ``as _<name>``.

It names the cache when the cache's name is a word of the statement, of a floor helper
the statement calls, or of a top-level function of the cache's own module the statement
calls by name or by string (``module.reset_for_testing()``,
``getattr(module, "reset_for_testing")``), or of a function that one calls in turn.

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
_CALLED = "\0call:"
#: A module function the floor calls counts as its reset only under a name that says so.
_RESETTER = re.compile(r"reset|clear|forget|drop|wipe|purge|shutdown|for_tests?\b", re.I)


def module_of(rel: str) -> str:
    """``dashboard/state.py`` -> ``kiro_crew.dashboard.state``."""
    parts = rel[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["kiro_crew", *parts])


def _with_parents(dotted: str) -> set[str]:
    segs = dotted.split(".")
    return {".".join(segs[:i]) for i in range(2, len(segs) + 1)}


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


def _facade_parts(src_root: Path) -> dict[str, tuple[str, ...]]:
    """Facade module -> the modules whose names it serves."""
    parts: dict[str, tuple[str, ...]] = {}
    for path in src_root.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        module = module_of(path.relative_to(src_root).as_posix())
        if "_facade_compose" in text:
            found = []
            for hit in re.finditer(r"^from (kiro_crew(?:\.\w+)*) import (\w+) as _\w+", text, re.M):
                dotted = f"{hit.group(1)}.{hit.group(2)}"
                if (src_root / (dotted[len("kiro_crew.") :].replace(".", "/") + ".py")).exists():
                    found.append(dotted)
            parts[module] = tuple(found)
        elif "_facade_mirror" in text:
            owners = re.search(r"_OWNERS\s*(?::[^=]*)?=\s*\(([^)]*)\)", text, re.S)
            if owners:
                parts[module] = tuple(_DOTTED.findall(owners.group(1)))
    return parts


class FloorStatements:
    """The (modules named, words) of every top-level statement of the floor sources."""

    def __init__(self, sources: Iterable[str], src_root: Path) -> None:
        self._src_root = src_root
        self._facades = _facade_parts(src_root)
        self._units: list[tuple[frozenset[str], frozenset[str]]] = []
        self._functions: dict[str, dict[str, frozenset[str]]] = {}
        for text in sources:
            self._read(text)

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
            found: set[str] = set()
            prefixes: set[str] = set()
            leaves: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.JoinedStr) and sub.values:
                    head = sub.values[0]
                    if isinstance(head, ast.Constant) and _PREFIX.match(str(head.value)):
                        prefixes.add(head.value)
                    continue
                if isinstance(sub, ast.ImportFrom) and sub.module and sub.level == 0:
                    found.add(sub.module)
                    found.update(f"{sub.module}.{alias.name}" for alias in sub.names)
                elif isinstance(sub, ast.Import):
                    found.update(alias.name for alias in sub.names)
                elif isinstance(sub, ast.Name):
                    if sub.id in imported:
                        found.add(imported[sub.id])
                    for entry in tuples.get(sub.id, ()):
                        for hit in _DOTTED.findall(entry):
                            found |= _with_parents(hit)
                text = _fold(sub, consts) if isinstance(sub, (ast.Constant, ast.Name, ast.BinOp)) else None
                if text is None:
                    continue
                for hit in _DOTTED.findall(text):
                    found |= _with_parents(hit)
                if _PREFIX.match(text):
                    prefixes.add(text)
                elif _LEAF.match(text):
                    leaves.add(text)
            found.update(p + leaf for p in prefixes for leaf in leaves)
            for module in list(found):
                found.update(self._facades.get(module, ()))
            return found

        def called(node: ast.AST) -> set[str]:
            names = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Attribute):
                        names.add(sub.func.attr)
                    elif isinstance(sub.func, ast.Name):
                        names.add(sub.func.id)
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    if sub.value.isidentifier():
                        names.add(sub.value)
            return {_CALLED + n for n in names if _RESETTER.search(n)}

        for node in tree.body:
            value = getattr(node, "value", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(value, ast.Dict):
                # One unit per table entry, so one module's entry cannot vouch for another's.
                for key, entry in zip(value.keys, value.values):
                    if key is None:
                        continue
                    words = _words(entry, lines)
                    if isinstance(entry, ast.Name) and entry.id in tables:
                        words |= _words(tables[entry.id], lines)
                    self._add(modules(key), words)
                continue
            named = modules(node)
            if not named:
                continue
            words = _words(node, lines) | called(node)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    helper = helpers.get(sub.func.id)
                    if helper is not None and helper is not node:
                        words |= _words(helper, lines) | called(helper)
            self._add(named, words)

    def _add(self, modules: set[str], words: set[str]) -> None:
        if modules:
            self._units.append((frozenset(modules), frozenset(words)))

    def _module_functions(self, rel: str) -> dict[str, frozenset[str]]:
        """Each top-level function of *rel* -> its words, with those of the functions it names."""
        if rel in self._functions:
            return self._functions[rel]
        text = (self._src_root / rel).read_text(encoding="utf-8")
        lines = text.splitlines()
        own = {
            n.name: _words(n, lines)
            for n in ast.parse(text).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self._functions[rel] = {
            name: frozenset(words.union(*(own[w] for w in words if w in own and w != name)))
            for name, words in own.items()
        }
        return self._functions[rel]

    def resets(self, rel: str, name: str) -> bool:
        """Whether one floor statement names *rel*'s module and its cache *name*."""
        module = module_of(rel)
        for modules, words in self._units:
            if module not in modules:
                continue
            if name in words:
                return True
            functions = self._module_functions(rel)
            if any(
                name in functions.get(word[len(_CALLED) :], ())
                for word in words
                if word.startswith(_CALLED)
            ):
                return True
        return False
