"""Every real link the file-diff tests create is behind a capability gate.

Creating a file symlink on Windows needs a privilege an unelevated shell lacks,
so a test that creates one is listed in ``test/requires-real-symlinks.txt``,
which the root conftest skips only on a host whose probe cannot create one. A
blanket Windows skip is not a gate: a directory link the test needs comes from
``make_dir_link``, which is a junction there. A fixture that creates a link
gates every test that takes it. Read from the source, so a new unlisted link
fails here on every host, not only on the Windows shard.
"""

from __future__ import annotations

import ast
from pathlib import Path

_TEST_DIR = Path(__file__).resolve().parent
_GLOBS = ("test_file_diff_*.py", "test_file_snapshot_store*.py")
_LINK_CALLS = {"symlink_to", "symlink"}


def _creates_link(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
            if sub.func.attr in _LINK_CALLS:
                return True
    return False


def _decorator_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        names.add(ast.unparse(target))
    return names


def _is_fixture(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(name.endswith("fixture") for name in _decorator_names(fn))


def _listed() -> set[str]:
    text = (_TEST_DIR / "requires-real-symlinks.txt").read_text(encoding="utf-8")
    return {line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")}


def _functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    out: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((f"{node.name}::{item.name}", item))
    return out


def ungated_link_tests() -> list[str]:
    listed = _listed()
    missing: list[str] = []
    for path in sorted(p for g in _GLOBS for p in _TEST_DIR.glob(g)):
        if path.name == Path(__file__).name:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = _functions(tree)
        linking_fixtures = {fn.name for _, fn in functions if _is_fixture(fn) and _creates_link(fn)}
        for qual, fn in functions:
            if not fn.name.startswith("test_"):
                continue
            uses_fixture = any(a.arg in linking_fixtures for a in fn.args.args)
            if not (_creates_link(fn) or uses_fixture):
                continue
            nodeid = f"test/{path.name}::{qual}"
            if nodeid in listed:
                continue
            missing.append(nodeid)
    return missing


def test_every_file_diff_test_that_creates_a_link_is_gated() -> None:
    assert ungated_link_tests() == []
