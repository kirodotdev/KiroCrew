"""Per-test reset of the background agent spec's drift warning state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_lite_drift_warning(_floor_monkeypatch):
    """Start every test as a process that has logged no ``kirocrew-lite.json`` drift.

    ``service_agents.note_lite_file_drift`` logs once per change and remembers the last
    drift in ``_lite_drift_logged``, so a test whose file drifted the same way as an
    earlier test's on the worker would see no warning.
    """
    agents = sys.modules.get("kiro_crew.agent_materialization.service_agents")
    if agents is not None:
        _floor_monkeypatch.setattr(agents, "_lite_drift_logged", {"drift": None})
