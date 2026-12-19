"""``kiro_crew.runtime_ownership`` keeps the patch seams and the surface the one module had.

``kiro_crew.runtime_ownership`` is a mirror facade (:mod:`kiro_crew._facade_mirror`) that
keeps the tenancy half and the module-level API in its own body and serves the lease
table from ``runtime_ownership_leases``. Callers, tests and documents still reach every
name as ``kiro_crew.runtime_ownership.<name>``, and the moved code reads its names as
plain globals of its owner, so a patch through the facade reaches that code only because
the mirror writes it into every module holding the name.

``test/test_facade_mirror_guards.py`` holds every mirror facade to the shared contract.
These tests pin what is particular to this one: every name the test trees patch through
it reaches every module holding it, the owners are exactly the ``runtime_ownership_*.py``
siblings, and the family logs through one logger named for the facade.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror, runtime_ownership

pytestmark = pytest.mark.xdist_group(name="tree_scan_runtime_ownership_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("known_seams",)

FACADE = "kiro_crew.runtime_ownership"
SRC_DIR = Path(runtime_ownership.__file__).resolve().parent

#: Names the test trees are known to patch through the facade: a function the facade
#: keeps. The fabric's placement names are patched on its own module. The scan must find
#: it, so a scanner that stops matching goes red instead of passing over nothing.
_KNOWN_SEAMS = frozenset({"authorize_runtime_kill"})


def _index() -> _facade_mirror.MirrorIndex:
    return runtime_ownership.__dict__[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [runtime_ownership, *(sys.modules[name] for name in _index().owners)]


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    found = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or rel.startswith("test/"):
            found.append(path)
        elif rel.startswith("src/kiro_crew/apps/builtins/") and (
            "/tests/" in rel or path.name.startswith("test_") or path.name == "conftest.py"
        ):
            found.append(path)
    return found


def _corpus_patched_names() -> set[str]:
    spellings = {FACADE: FACADE}
    names: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if not facade_mirror_scan._mentions(text, spellings):
            continue
        names |= facade_mirror_scan.text_patched_names(text, spellings).get(FACADE, set())
        if facade_mirror_scan.needs_syntax_tree(text, spellings):
            try:
                events = facade_mirror_scan.patch_events(text, spellings)
            except SyntaxError:
                continue
            names |= facade_mirror_scan.names_by_target(events, {FACADE}).get(FACADE, set())
    return names


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the one module had: a write to ``runtime_ownership.<name>`` was what every
    reader of the name read. Every member of the family that binds a patched name sees the
    patched object, and the undo leaves the family one object per name again."""
    family = _family()
    missed: dict[str, list[str]] = {}
    checked = 0
    for name in sorted(_corpus_patched_names()):
        if not hasattr(runtime_ownership, name):
            continue  # a test that creates the name with raising=False
        holders = [module for module in family if name in vars(module)]
        sentinel = object()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(runtime_ownership, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(runtime_ownership, name) is not sentinel:
                stale.append(FACADE)
        checked += 1
        if stale:
            missed[name] = stale
    assert missed == {}
    assert checked >= len(_KNOWN_SEAMS)
    assert _index().divergent() == ()


def test_the_owners_are_the_runtime_ownership_siblings_in_layer_order() -> None:
    """``_OWNERS`` names every main ``runtime_ownership_*.py`` owner beside the facade, and each
    owner imports only owners listed before it and never the facade."""
    owners = list(_index().owners)
    on_disk = {
        f"kiro_crew.{p.stem}": p
        for p in SRC_DIR.glob("runtime_ownership_*.py")
        if not p.stem.endswith("_fabric")  # loads only with the switch on, never a facade owner
    }
    assert sorted(owners) == sorted(on_disk)
    late: dict[str, list[str]] = {}
    for position, owner in enumerate(owners):
        tree = ast.parse(on_disk[owner].read_text(encoding="utf-8"))
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        later = sorted(m for m in imported if m in owners and owners.index(m) >= position)
        if FACADE in imported:
            later.append(FACADE)
        if later:
            late[owner] = later
    assert late == {}


def test_the_facade_keeps_the_default_read_path_and_forwards_no_table() -> None:
    """``runtime_ownership.py`` was a plain module: the facade forwards no legacy table and
    keeps the default ``forward_reads``."""
    index = _index()
    assert index.forward_reads == "sys_modules_first"
    assert dict(index.forwards) == {}


def test_the_family_logs_through_one_logger_named_for_the_facade() -> None:
    """``caplog`` filters keyed on ``kiro_crew.runtime_ownership`` keep seeing the moved code."""
    assert runtime_ownership.logger.name == FACADE
    loggers = [m for m in _family() if "logger" in vars(m)]
    assert len(loggers) == len(_family())
    assert [m.__name__ for m in loggers if vars(m)["logger"] is not runtime_ownership.logger] == []


def test_every_name_in_all_resolves_on_the_facade() -> None:
    """``__all__`` is the list the one module had; a star import still binds each name."""
    assert [
        name for name in runtime_ownership.__all__ if not hasattr(runtime_ownership, name)
    ] == []
