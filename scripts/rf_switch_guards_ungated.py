"""Sibling of ``rf_switch_guards.py``: the ungated-edit rows of Guard 4.

A function main owns at ``MAIN_BASE`` whose body the branch changed, but which reads no
switch (so it is no seam), is an ``ungated`` row in ``test/runtime_fabric_guard4_rows.tsv``.
Guard 4 counts each such row as pinned: the tree-only digest test holds its body at any
clone depth. :func:`edited_main_functions` computes the set from main's objects, and the
guard test asserts it equals the rows, so a new edit of a main function goes red.
:func:`edited_main_docstrings` does the same for main's docstrings, against the docstring
rows (``test/runtime_fabric_main_docstrings.tsv``), which only shrink.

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
                    out[qual] = (
                        type(node).__name__
                        + ast.dump(node.args)
                        + "".join(ast.dump(s) for s in inner)
                    )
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


def _changed_main_sources(repo: Path, rev: str) -> dict[str, str]:
    """Main's source at *rev* of each ``src/kiro_crew`` Python file the tree changed since
    *rev* and still holds, by path."""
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
    return _main_sources(repo, rev, here)


def edited_main_functions(
    g: ModuleType, data: ModuleType, repo: Path, rev: str
) -> dict[tuple[str, str], str]:
    """(module, function) -> the head's off-projection digest, for every function main
    binds at *rev* that the head's same module also binds with another projection and
    that Guard 4 does not already pin as a seam, an OFF_PINNED entry or a copy reader."""
    pinned = set(data.SWITCH_SEAMS) | g.copy_seams(repo, data) | set(data.OFF_PINNED)
    copies = getattr(data, "SWITCH_COPIES", {})
    out: dict[tuple[str, str], str] = {}
    for path, theirs in _changed_main_sources(repo, rev).items():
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


#: The docstring rows: each docstring of main's that the tree words otherwise.
DOCSTRING_ROWS_PATH = (
    Path(__file__).resolve().parents[1] / "test" / "runtime_fabric_main_docstrings.tsv"
)
#: The name a module's own docstring goes by in a docstring row.
MODULE_DOC = "<module>"


def _docstrings(source: str) -> dict[str, str | None]:
    """The module's docstring (:data:`MODULE_DOC`) and each class's and function's, by the
    dotted name :func:`_functions` gives it; ``None`` where there is none."""
    tree = ast.parse(source)
    out: dict[str, str | None] = {MODULE_DOC: ast.get_docstring(tree, clean=False)}

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = prefix + node.name
                out[qual] = ast.get_docstring(node, clean=False)
                walk(node.body, qual + ".")
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith)):
                for part in ("body", "orelse", "finalbody"):
                    walk(getattr(node, part, []), prefix)
                for handler in getattr(node, "handlers", []):
                    walk(handler.body, prefix)

    walk(tree.body, "")
    return out


def edited_main_docstrings(repo: Path, rev: str) -> set[tuple[str, str]]:
    """(path, name) of each docstring main has at *rev* (a module's, a class's, a
    function's) that the tree words otherwise where it holds the same name. A note on what
    the switch changes belongs on the fabric side (its twin, its seam's on branch), so
    main's prose stays main's: the docstring rows list what is left, and only shrink."""
    out: set[tuple[str, str]] = set()
    for path, theirs in _changed_main_sources(repo, rev).items():
        mine = _docstrings((repo / path).read_text(encoding="utf-8"))
        out |= {(path, q) for q, doc in _docstrings(theirs).items() if q in mine and mine[q] != doc}
    return out


def read_docstring_rows(path: Path = DOCSTRING_ROWS_PATH) -> set[tuple[str, str]]:
    """The docstring rows: ``path<TAB>name`` lines after the ``#`` header."""
    rows = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            rel, name = line.split("\t")
            rows.add((rel, name))
    return rows
