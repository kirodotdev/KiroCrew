"""``computer_use.atspi_tree`` keeps every name its errors had, as the same object.

The errors the AT-SPI client raises, and the texts they carry, live in an owner,
``atspi_tree_errors``, and ``atspi_tree`` imports every name it defines: a plain
re-export, because no test patches through ``atspi_tree`` a name that owner reads. These
tests pin that shape for every owner, and the owners are the ``atspi_tree_*.py`` siblings
found on disk: none imports the facade; every name one defines is bound on the facade,
statically and as the owner's object; and no test patches through the facade a name an
owner reads, which a plain re-export could not reach -- the scan behind that answers both
ways. Two tests read ``atspi_tree_errors`` alone: each class it defines names the facade
as its ``__module__``, so a traceback names the class where it was before, and resolves
its type hints there. One more holds ``ComputerUseError``, which the facade imports and
does not use.
"""

from __future__ import annotations

import ast
import functools
import importlib
import typing
from pathlib import Path

import facade_mirror_scan
import owner_import_scan
import pytest
import source_corpus

from kiro_crew.computer_use import atspi_tree
from kiro_crew.computer_use.types import ComputerUseError

pytestmark = pytest.mark.xdist_group(name="tree_scan_atspi_tree_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("corpus_gate",)

FACADE = "kiro_crew.computer_use.atspi_tree"
SRC_DIR = Path(atspi_tree.__file__).resolve().parent
#: The owner that holds the error classes; the two class checks read it alone.
ERRORS = "kiro_crew.computer_use.atspi_tree_errors"
_THIS_FILE = Path(__file__).resolve()


def _owners() -> list[str]:
    """Every ``atspi_tree_*.py`` sibling on disk, as a module name: the facade's owners."""
    owners = sorted(f"kiro_crew.computer_use.{p.stem}" for p in SRC_DIR.glob("atspi_tree_*.py"))
    assert owners, f"no atspi_tree_*.py in {SRC_DIR} -- the reader went blind"
    return owners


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


def test_no_owner_imports_the_facade() -> None:
    for owner in _owners():
        tree = ast.parse(_owner_path(owner).read_text(encoding="utf-8"))
        imported = {
            name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for name in owner_import_scan.imported_modules(node, owner)
        }
        assert FACADE not in imported, owner


def test_every_name_an_owner_defines_is_bound_on_the_facade_as_the_owners_object() -> None:
    """``atspi_tree.AtspiNoFrame`` and the rest keep resolving, keep type-checking (the
    facade imports each name itself) and are the owner's objects."""
    bound = _static_bindings(Path(atspi_tree.__file__))
    for owner in _owners():
        module = importlib.import_module(owner)
        names = sorted(_defined(_owner_path(owner)))
        assert names, f"{owner} defines no name -- the reader went blind"
        assert [n for n in names if bound.get(n) != owner] == [], owner
        for name in names:
            assert vars(atspi_tree)[name] is vars(module)[name], name


def _error_classes() -> "list[type]":
    """Every class ``atspi_tree_errors`` defines, read from its source and taken from the module."""
    module = importlib.import_module(ERRORS)
    names = sorted(n for n in _defined(_owner_path(ERRORS)) if isinstance(vars(module)[n], type))
    assert names, f"{ERRORS} defines no class -- the reader went blind"
    return [vars(module)[name] for name in names]


def test_every_class_atspi_tree_errors_defines_names_the_facade_as_its_module() -> None:
    """A traceback and the class's repr name ``kiro_crew.computer_use.atspi_tree``, as
    they did before the classes moved."""
    assert [cls.__name__ for cls in _error_classes() if cls.__module__ != FACADE] == []


def test_every_class_atspi_tree_errors_defines_resolves_its_type_hints() -> None:
    """``typing.get_type_hints`` resolves a class's annotations in the module its
    ``__module__`` names, which is the facade, so the facade binds every name they use
    (``template: ClassVar[str]``)."""
    for cls in _error_classes():
        typing.get_type_hints(cls)


def test_the_facade_keeps_the_error_base_it_imports_and_does_not_use() -> None:
    """``ComputerUseError`` is unused in ``atspi_tree`` and still resolves on it."""
    assert atspi_tree.ComputerUseError is ComputerUseError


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
        if "atspi_tree" in text:
            found |= _patched_through_facade(text)
    return frozenset(found)


def test_no_test_patches_through_the_facade_a_name_an_owner_reads() -> None:
    """A re-export binds a second name: a patch of ``atspi_tree.<name>`` rebinds the
    facade's binding and never the owner's, so the owner's code would keep the original.
    Until the facade forwards writes, no test may rely on such a patch."""
    owner_reads = set().union(*(_owner_reads(_owner_path(owner)) for owner in _owners()))
    assert sorted(_corpus_patched_names() & owner_reads) == []


def test_the_patch_scan_answers_both_ways() -> None:
    """Non-vacuity for the check above: the scan reads each patch form through the facade,
    finds the facade's own patched names, and ignores a patch of another module."""
    planted = (
        "from unittest import mock\n"
        "from kiro_crew.computer_use import atspi_tree as at\n"
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr(at, "DEFAULT_APP_LABEL", "x")\n'
        '    with mock.patch("kiro_crew.computer_use.atspi_tree.ERR_NO_FRAME"):\n'
        "        pass\n"
        '    monkeypatch.setattr("kiro_crew.computer_use.other.ERR_FRAMES_CUT", None)\n'
    )
    assert _patched_through_facade(planted) == {"DEFAULT_APP_LABEL", "ERR_NO_FRAME"}
    assert "MAX_APPLICATIONS" in _corpus_patched_names()


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked
    assert source_corpus.repo_root() / "test" / "test_computer_use_atspi_tree.py" in walked
