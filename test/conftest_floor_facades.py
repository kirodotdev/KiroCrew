"""Import every ``kiro_crew._facade_mirror`` facade once per worker, before any test.

A mirrored facade and its owners each bind a name they share with ``from <source> import
name``, which copies the object. A module that runs its body for the FIRST time while a
test has replaced that source -- a lazy import of the facade inside the code under test,
say -- binds the replacement, and the source patch's undo restores the source alone, so
the copied binding keeps the stand-in. When one member of a family captures a patch this
way and another holds the original, the family's ``install`` refuses with "names bound to
different objects across the family", which surfaces as a crash in whichever test imports
the facade first on that xdist worker, not in the test that left the stand-in.

MEASURED on this suite: ``test/test_mcp_body_fields.py`` patches ``kiro_crew.sel.sel`` while
the tool gate runs; the gate's first import of ``kiro_crew.slack.gateway`` loads the
``kiro_crew.dashboard.handlers_instances`` facade under that patch, while the owner
``handlers_instances_gate`` imported earlier holds the real ``sel`` -- so the facade's
install raises, and seven tests in that file fail "the safety check crashed" on a Windows
shard whose diff never touched them. The same shape has hit ``kiro_crew.mcp_cron`` and
``kiro_crew.apps.routes``.

The fix for one such family is to import the module before any patch, so the name it binds
is the real object. This floor does it for every family at once. Importing a facade
imports its owners, so
importing every facade imports every family member; once a member is in ``sys.modules`` a
later ``from <source> import name`` is a lookup, not a fresh bind, so no patch can be
captured and no install can disagree. The imports are pure -- importing every facade with
no data home configured creates nothing on disk -- so this runs at session scope, before
the per-test home pin, and costs one import of the ~30 facades a worker's collection did
not already load.

This does not touch ``kiro_crew._facade_mirror``: the install still refuses a genuine
divergence loudly, here and at collection. It removes the one way a transient test patch
could be read as that divergence.

Part of the rootdir ``conftest.py``, which loads it by path and binds its fixture and the
discovery into its own namespace. Plain module, never collected.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path

import pytest

#: ``src`` under the repo root: this file is ``<repo>/test/conftest_floor_facades.py``.
_SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

#: The marker a facade's body carries. Discovery is by this call, not a name list, so a
#: facade added or removed is covered on the commit that adds or removes it.
_INSTALL_MARKER = "_facade_mirror.install("

_DISCOVERED: tuple[str, ...] | None = None


def mirrored_facade_module_names() -> tuple[str, ...]:
    """Every ``src/kiro_crew`` module whose body calls ``_facade_mirror.install``, dotted.

    Found by scanning the source for the install call rather than importing, so it names
    the facades without loading them, and excludes ``_facade_mirror`` itself. Computed
    once per process.
    """
    global _DISCOVERED
    if _DISCOVERED is not None:
        return _DISCOVERED
    names: list[str] = []
    for path in _SRC_ROOT.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if _INSTALL_MARKER not in text:
            continue
        parts = path.relative_to(_SRC_ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        dotted = ".".join(parts)
        if dotted != "kiro_crew._facade_mirror":
            names.append(dotted)
    _DISCOVERED = tuple(sorted(names))
    return _DISCOVERED


def import_every_mirrored_facade() -> None:
    """Import every facade not yet loaded, so its whole family is bound before any patch.

    Best effort: a facade that cannot import (a partial checkout) or whose clean install
    genuinely refuses is left to ``test_facade_preimport_floor.py`` and
    ``test_facade_mirror_guards.py``, which import the same set and assert on it. Swallowing
    here keeps one odd module from erroring every test on the worker; it does not hide the
    problem, because those guards do not swallow.
    """
    for name in mirrored_facade_module_names():
        if name in sys.modules:
            continue
        try:
            import_module(name)
        except Exception:  # noqa: BLE001 -- see the docstring; the guards are the real check
            pass


@pytest.fixture(autouse=True, scope="session")
def _preimport_mirrored_facades() -> Iterator[None]:
    """Load every mirrored facade once per worker, before the first test can patch a source."""
    import_every_mirrored_facade()
    yield
