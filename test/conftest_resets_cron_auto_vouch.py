"""Per-test reset of process-global ``kiro_crew.cron_service.auto_vouch`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _isolate_cron_auto_vouch_state(_floor_monkeypatch):
    """Start each test with the cron approval record's process state cold.

    A load that could not read the record remembers the grants it could not check
    (``_unchecked``, ``_unchecked_jobs``) and a failed record write sets
    ``_auto_withheld`` and ``_stale_grants``; a later test must not inherit any of them. Only when
    the module is already imported.
    """
    auto_vouch = sys.modules.get("kiro_crew.cron_service.auto_vouch")
    if auto_vouch is None:
        return
    _floor_monkeypatch.setattr(auto_vouch, "_auto_withheld", set())
    _floor_monkeypatch.setattr(auto_vouch, "_stale_grants", {})
    _floor_monkeypatch.setattr(auto_vouch, "_unchecked", {})
    _floor_monkeypatch.setattr(auto_vouch, "_unchecked_jobs", {}, raising=False)
