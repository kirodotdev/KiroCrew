"""Per-test reset of the not-saving cause ``kiro_crew.dashboard.persistence_watchdog`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _data_home_saving(_floor_monkeypatch):
    """Start every test with no data-home failure on the status frame.

    A test that runs the persistence watchdog into a full disk sets the cause the
    page reads; left in place, a later test's status snapshot would name it.
    Patched only when the module is already imported.
    """
    watchdog = sys.modules.get("kiro_crew.dashboard.persistence_watchdog")
    if watchdog is not None:
        _floor_monkeypatch.setattr(watchdog, "_not_saving", None, raising=False)
