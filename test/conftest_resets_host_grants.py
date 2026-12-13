"""Per-test resets of process-global ``kiro_crew.apps.builtin_host_grants`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected. The frozen read's own cache is re-filled by the shared adoption-pin
floor (``conftest_floor_restores._ADOPTION_PIN_CACHES``).
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_frozen_host_grants_warning(_floor_monkeypatch):
    """Start every test with the unreadable-frozen-grants warning not yet given.

    ``_frozen_or_none`` logs a frozen read that raised once per process, so a test that
    drives one would otherwise silence it for every later test on the same worker. Set
    only when the module is already imported, and put back by the floor's own patch.
    """
    module = sys.modules.get("kiro_crew.apps.builtin_host_grants")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_unreadable_logged", False)
