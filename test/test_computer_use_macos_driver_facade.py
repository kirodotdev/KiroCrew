"""``computer_use.macos_driver`` keeps every name its reply texts had, as the same object.

The macOS driver's reply texts live in one owner, ``macos_driver_texts``, and
``macos_driver`` imports every name it defines: a plain re-export, because no test
patches through ``macos_driver`` a name that owner reads. These tests pin that shape:
the owner is the one ``macos_driver_*.py`` sibling and never imports its facade; every
name it defines is bound on the facade, statically (so a reader type-checks through the
facade path) and as the owner's object; and no test patches through the facade a name the
owner reads, which a plain re-export could not reach -- the scan behind that answers both
ways.
"""

from __future__ import annotations

import ast
import functools
import importlib
from pathlib import Path

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew.computer_use import macos_driver

pytestmark = pytest.mark.xdist_group(name="tree_scan_macos_driver_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("corpus_gate",)

FACADE = "kiro_crew.computer_use.macos_driver"
SRC_DIR = Path(macos_driver.__file__).resolve().parent
#: The owners, lowest layer first.
OWNERS = ("kiro_crew.computer_use.macos_driver_texts",)
_THIS_FILE = Path(__file__).resolve()


def _owner_path(owner: str) -> Path:
    return SRC_DIR / f"{owner.rsplit('.', 1)[1]}.py"


def _defined(path: Path) -> set[str]:
    """Top-level names a module defines (def, class, assignment)."""
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found |= {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return found


def _owner_reads(path: Path) -> set[str]:
    """Every name an owner's code loads: the names a patch would have to reach there."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _static_bindings(path: Path) -> dict[str, str]:
    """Name -> module, for every module-level ``from <module> import`` in *path*."""
    found: dict[str, str] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                found[alias.asname or alias.name] = node.module
    return found


def test_the_owner_is_the_one_macos_driver_sibling_and_never_imports_the_facade() -> None:
    on_disk = sorted(f"kiro_crew.computer_use.{p.stem}" for p in SRC_DIR.glob("macos_driver_*.py"))
    assert on_disk == sorted(OWNERS)
    for owner in OWNERS:
        tree = ast.parse(_owner_path(owner).read_text(encoding="utf-8"))
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert FACADE not in imported, owner
        assert not any(
            isinstance(n, ast.ImportFrom)
            and n.module == "kiro_crew.computer_use"
            and any(a.name == "macos_driver" for a in n.names)
            for n in ast.walk(tree)
        ), owner


def test_every_name_the_owner_defines_is_bound_on_the_facade_as_the_owners_object() -> None:
    """``macos_driver._pressed_text`` and the rest keep resolving, keep type-checking
    (the facade imports each name itself) and are the owner's objects."""
    bound = _static_bindings(Path(macos_driver.__file__))
    missing: dict[str, list[str]] = {}
    for owner in OWNERS:
        module = importlib.import_module(owner)
        names = sorted(_defined(_owner_path(owner)))
        assert names, f"{owner} defines no name -- the reader went blind"
        absent = [n for n in names if bound.get(n) != owner]
        if absent:
            missing[owner] = absent
        for name in names:
            assert vars(macos_driver)[name] is vars(module)[name], name
    assert missing == {}


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    out = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or rel.startswith("test/") or "/tests/" in rel:
            out.append(path)
    return out


def _patched_through_facade(text: str) -> set[str]:
    return facade_mirror_scan.patched_names(text, {FACADE: FACADE}).get(FACADE, set())


@functools.lru_cache(maxsize=1)
def _corpus_patched_names() -> frozenset[str]:
    found: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if "macos_driver" in text:
            found |= _patched_through_facade(text)
    return frozenset(found)


def test_no_test_patches_through_the_facade_a_name_the_owner_reads() -> None:
    """A re-export binds a second name: a patch of ``macos_driver.<name>`` rebinds the
    facade's binding and never the owner's, so the owner's code would keep the original.
    Until the facade forwards writes, no test may rely on such a patch."""
    owner_reads = set().union(*(_owner_reads(_owner_path(owner)) for owner in OWNERS))
    assert sorted(_corpus_patched_names() & owner_reads) == []


def test_the_patch_scan_answers_both_ways() -> None:
    """Non-vacuity for the check above: the scan reads each patch form through the facade,
    finds the facade's own patched names, and ignores a patch of another module."""
    planted = (
        "from unittest import mock\n"
        "from kiro_crew.computer_use import macos_driver as md\n"
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr(md, "_pressed_text", None)\n'
        '    with mock.patch("kiro_crew.computer_use.macos_driver._action_failed"):\n'
        "        pass\n"
        '    monkeypatch.setattr("kiro_crew.computer_use.other._focus_failed", None)\n'
    )
    assert _patched_through_facade(planted) == {"_pressed_text", "_action_failed"}
    assert "_page_area" in _corpus_patched_names()


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked
    assert source_corpus.repo_root() / "test" / "test_computer_use_macos_scroll_effect.py" in walked
