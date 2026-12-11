"""Per-test resets of process-global ``kiro_crew.crew_mode`` and Bot abilities read state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_crew_mode_conductor(_floor_monkeypatch):
    """Every test starts on the shipped conductor, with no configured name marked unusable.

    ``crew_mode.remember`` keeps the ``agent.crew_mode_agent`` of every config a reader
    is handed, and the migration records an unusable name in ``_unusable`` and the name
    it last reported in its own ``_reported_unusable``. All are module values, so a test
    that resolves a custom conductor would otherwise move the Crew Mode lock of
    whichever test runs next on the worker onto that name, or silence its notice. Reset
    only when the module is already imported.
    """
    module = sys.modules.get("kiro_crew.crew_mode")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_configured", module.DEFAULT_CREW_MODE_AGENT)
        _floor_monkeypatch.setattr(module, "_unusable", {})
    migration = sys.modules.get("kiro_crew.dashboard.crew_mode_migration")
    if migration is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(migration, "_reported_unusable", None, raising=False)


@per_test_guard
def _fresh_capability_reads(_floor_monkeypatch):
    """Every test starts with no Bot's capability read counted as in flight.

    ``_bounded_read`` answers a Bot with too many reads not yet done without
    reading again, so held reads a test releases at its end would refuse the next
    test's read of the same Bot until their threads have returned.
    """
    module = sys.modules.get("kiro_crew.dashboard.handlers._bounded_read")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_in_flight", {}, raising=False)


@per_test_guard
def _fresh_abilities_skill_catalog(_floor_monkeypatch):
    """Every test starts with no Abilities skill catalog cached.

    ``agent_capabilities._CATALOG_CACHE`` keeps one walked catalog per project for
    the process, so one test's skill tree would answer a later test's Abilities
    read for the same project path.
    """
    module = sys.modules.get("kiro_crew.dashboard.handlers.agent_capabilities")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_CATALOG_CACHE", {}, raising=False)
