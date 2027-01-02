"""Per-test reset of the config snapshots ``KiroCrewConfig.load()`` publishes.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _unset_published_config_timezone(_floor_monkeypatch):
    """Start every test with the config snapshots a fresh process has.

    Every successful ``KiroCrewConfig.load()`` publishes its ``timezone``, its
    agent alias table, the record decoder's member snapshot and its compaction
    threshold to process-wide snapshots (``kiro_crew.config.loader_snapshots``), and
    adds a changed ``timezone`` to the setting's history there. An unset cron zone,
    the agent resolver and the compaction gate read them, so a test that loads a
    config naming a zone, an agent or a threshold would otherwise hand that value to
    every later test on the same worker. Writes go through the ``loader`` facade when
    it is imported, so its mirror reaches every owner that binds the name.
    """
    snapshots = sys.modules.get("kiro_crew.config.loader") or sys.modules.get(
        "kiro_crew.config.loader_snapshots"
    )
    if snapshots is not None:
        _floor_monkeypatch.setattr(snapshots, "_CONFIG_TIMEZONE", "")
        _floor_monkeypatch.setattr(snapshots, "_CONFIG_TIMEZONE_HISTORY", (), raising=False)
        _floor_monkeypatch.setattr(
            snapshots, "_CONFIG_AGENT_ALIAS_SNAPSHOT", (frozenset(), "", False)
        )
        _floor_monkeypatch.setattr(
            snapshots,
            "_DEFAULT_TEMPLATE_MEMBER_RECORD_SNAPSHOT",
            (frozenset(), frozenset(), "", False, 0),
        )
        _floor_monkeypatch.setattr(
            snapshots, "_CONFIG_AUTOCOMPACT_PCT", snapshots.DEFAULT_AUTOCOMPACT_PCT
        )
