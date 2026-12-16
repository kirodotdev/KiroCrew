"""The rootdir floor imports every mirrored facade before any test can patch a source.

``conftest_floor_facades`` loads every ``kiro_crew._facade_mirror`` facade once per worker
so no facade is first-imported while a test has replaced a name its family imports (see
that part's docstring, and ``docs/system-specs/common/testing-conventions.md`` on a module
first imported while a patch is active). This guards that fix two ways, both merge-safe:
the floor's static list of facades matches the facades that actually exist, named one per
row on a mismatch; and every one of them is imported and installed cleanly once the floor
has run.

A direct patch of a SHARED owner name -- the other way the family can diverge -- stays
refused by ``test_facade_mirror_guards.py::test_no_test_patches_a_shared_name_on_an_owner_directly``.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
import source_corpus
from conftest_floor_facades import mirrored_facade_module_names

from kiro_crew import _facade_mirror

# Reuses ``source_corpus``'s cached repo scan; group with the other corpus scans so a
# worker runs it once, and give it the corpus-scan timeout rather than the suite default.
pytestmark = [
    pytest.mark.xdist_group(name="tree_scan_facade_preimport_floor"),
    pytest.mark.timeout(300),
]


def _dotted(path: Path) -> str:
    root = source_corpus.src_root()
    parts = [root.name, *path.relative_to(root).with_suffix("").parts]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _facades_that_actually_install() -> dict[str, object]:
    """The canonical set: every candidate module that carries a mirror index once imported.

    The same discovery ``test_facade_mirror_guards.py`` uses -- a module is a mirrored
    facade when importing it leaves a :class:`_facade_mirror.MirrorIndex` behind, however
    its body spelled the ``install`` call.
    """
    found: dict[str, object] = {}
    for path, _text in source_corpus.iter_candidate_sources(require_all=("_facade_mirror",)):
        name = _dotted(path)
        if name == _facade_mirror.__name__:
            continue
        module = importlib.import_module(name)
        if isinstance(vars(module).get(_facade_mirror.INDEX_ATTRIBUTE), _facade_mirror.MirrorIndex):
            found[name] = module
    return found


def test_the_floor_list_names_exactly_the_facades_that_install() -> None:
    """The floor's static scan and the canonical import-based discovery name the same set,
    so a facade added or removed is pre-imported, or not, on the commit that changes it."""
    scanned = set(mirrored_facade_module_names())
    installed = set(_facades_that_actually_install())
    missing = sorted(installed - scanned)
    extra = sorted(scanned - installed)
    assert not missing, (
        "the floor does not pre-import these facades, so each can be first-imported during "
        f"a test's patch and crash its install: {missing}"
    )
    assert not extra, f"the floor scan names modules that are not mirrored facades: {extra}"


def test_every_mirrored_facade_is_imported_and_clean_after_the_floor() -> None:
    """Once the floor has run, every facade is loaded, is a mirror, and does not diverge:
    nothing is left for a lazy import under a patch to load for the first time."""
    for name in mirrored_facade_module_names():
        module = sys.modules.get(name)
        assert module is not None, f"the floor did not import {name}"
        assert type(module) is _facade_mirror.MirroredModule, name
        assert vars(module)[_facade_mirror.INDEX_ATTRIBUTE].divergent() == (), name
