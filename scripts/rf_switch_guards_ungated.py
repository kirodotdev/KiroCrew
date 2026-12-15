"""Sibling of ``rf_switch_guards.py``: the ungated-edit rows of Guard 4.

A function main owns at ``MAIN_BASE`` whose body the branch changed, but which reads no
switch (so it is no seam), is an ``ungated`` row in ``test/runtime_fabric_guard4_rows.tsv``.
Guard 4 counts each such row as pinned: the tree-only digest test holds its body at any
clone depth. :func:`edited_main_functions` computes the set from main's objects, and the
guard test asserts it equals the rows, so a new edit of a main function goes red.

shortcut: NOT pinned here: class-body statements (a class attribute, a nested
assignment), module-level statements, functions the branch removed (S6 holds removed
names), and functions moved to another module and re-bound there; a read covers them
until one needs a pin.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path
from types import ModuleType

UNGATED = "ungated"


def _functions(source: str) -> dict[str, str]:
    """Every function's dotted name in *source* (module level, methods, nested) -> a dump
    of its node without its docstring. The LAST definition of a repeated name wins (an
    ``@overload`` stub comes first, the implementation last); defs under a module- or
    class-level ``if`` / ``try`` / ``with`` are walked too."""
    out: dict[str, str] = {}

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = prefix + node.name
                if not isinstance(node, ast.ClassDef):
                    inner = node.body[1:] if ast.get_docstring(node) is not None else node.body
                    out[qual] = ast.dump(node.args) + "".join(ast.dump(s) for s in inner)
                    out[qual] += "".join(ast.dump(d) for d in node.decorator_list)
                    out[qual] += ast.dump(node.returns) if node.returns else ""
                walk(node.body, qual + ".")
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith)):
                for part in ("body", "orelse", "finalbody"):
                    walk(getattr(node, part, []), prefix)
                for handler in getattr(node, "handlers", []):
                    walk(handler.body, prefix)

    walk(ast.parse(source).body, "")
    return out


def _main_sources(repo: Path, rev: str, paths: list[str]) -> dict[str, str]:
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", "--name-only", rev, "--", "src/kiro_crew"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
        timeout=120,
    ).stdout.split("\0")
    paths = [p for p in paths if p in set(listed)]
    batch = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{rev}:{p}\n" for p in paths).encode(),
        capture_output=True,
        env=env,
        check=True,
        timeout=300,
    ).stdout
    out: dict[str, str] = {}
    for path in paths:
        header, _, batch = batch.partition(b"\n")
        size = int(header.split()[2])  # a missing blob of a listed file raises here
        out[path], batch = batch[:size].decode("utf-8", "replace"), batch[size + 1 :]
    return out


def edited_main_functions(
    g: ModuleType, data: ModuleType, repo: Path, rev: str
) -> dict[tuple[str, str], str]:
    """(module, function) -> the head's off-projection digest, for every function main
    binds at *rev* that the head's same module also binds with another projection and
    that Guard 4 does not already pin as a seam, an OFF_PINNED entry or a copy reader."""
    changed = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "-z", rev, "--", "src/kiro_crew"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        check=True,
        timeout=120,
    ).stdout.split("\0")
    here = [p for p in changed if p.endswith(".py") and (repo / p).is_file()]
    pinned = set(data.SWITCH_SEAMS) | g.copy_seams(repo, data) | set(data.OFF_PINNED)
    copies = getattr(data, "SWITCH_COPIES", {})
    out: dict[tuple[str, str], str] = {}
    for path, theirs in _main_sources(repo, rev, here).items():
        module = g.module_of(path)
        package = path.endswith("/__init__.py")
        ours = (repo / path).read_text(encoding="utf-8")
        mine, mains = _functions(ours), _functions(theirs)
        for qual in sorted(set(mains) & set(mine)):
            if (module, qual) in pinned or mains[qual] == mine[qual]:
                continue
            try:
                head = g.project(ours, module, qual, frozenset(copies.get(module, ())), package)
                main = g.project(theirs, module, qual, frozenset(), package)
            except (KeyError, g.Inexact):
                continue
            if g.digest_of(head) != g.digest_of(main):
                out[(module, qual)] = g.digest_of(head)
    return out
