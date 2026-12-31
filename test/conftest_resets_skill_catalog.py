"""Per-test floor for the skill catalog's cold-start wait, its shared walks and skill drafting.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

from kiro_crew.testing.wait import default_timeout


@per_test_guard
def _patient_cold_skill_catalog(_floor_monkeypatch):
    """Let a fresh ``SkillsLoader``'s first enumeration wait for its walk.

    A live turn waits at most ``_COLD_CATALOG_WAIT_SECS`` for the background walk of a
    root with no listed catalog, then serves ``[]`` and marks the scope ``"building"``.
    A test is not a live turn: on a loaded host the walk outlasts that budget, a
    positive assertion reads an empty catalog, and a negative one passes for the
    trivial reason. The floor lifts the budget to a lost-run bound, which only a wedged
    walk reaches. It is patched through the ``kiro_crew.skills`` facade, which the
    catalog reads it from and which mirrors the write into ``skills_discovery``. A test
    of the cold-start budget sets its own value with ``monkeypatch``, which wins.
    """
    import kiro_crew.skills as skills

    _floor_monkeypatch.setattr(skills, "_COLD_CATALOG_WAIT_SECS", default_timeout())


@per_test_guard
def _reset_skill_drafting():
    """No observer, last check or running wait; a wait that outlives its test then ends as a no-op."""

    def reset():
        if module := sys.modules.get("kiro_crew.skills_drafting"):
            module._HOOK = module._CHANGE[0] = module._LAST[0] = None
            module._RUNNING.clear()

    reset()
    yield
    reset()


@per_test_guard
def _forget_shared_skill_walks():
    """No walk an earlier test's stub produced (``skill_runtime.shared_walk._SHARED_WALKS``).

    A loader reuses a walk of its root set that started less than a TTL ago, so a later
    test's loader over a same-named temp tree could serve the rows a stub made up. The
    generation counter stays: a claim compares it only with walks recorded since the clear.
    """

    def forget():
        shared_walk = sys.modules.get("kiro_crew.skill_runtime.shared_walk")
        if shared_walk is not None:
            with shared_walk._LOCK:
                shared_walk._SHARED_WALKS.clear()

    forget()
    try:
        yield
    finally:
        forget()
