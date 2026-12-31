"""Per-test reset of the process-local state ``kiro_crew.dashboard.crew_api_bot_wake`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_grant_wake_slots():
    """Start each test with no grant wake session known to this process, and no
    wake record the Bot page lists (``crew_api_bot_wake_view``: ``_LIVE``, ``_ENDED``
    and ``_EVICTED``, cleared by its ``_reset_for_tests``)."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_bot_wake")
        slots = getattr(module, "_GRANT_WAKE_SLOTS", None)
        if slots is not None:
            slots.clear()
        view = sys.modules.get("kiro_crew.dashboard.crew_api_bot_wake_view")
        if view is not None:
            view._reset_for_tests()

    clear()
    try:
        yield
    finally:
        clear()
