"""Per-test resets of process-global ``kiro_crew.apps.chat_slot_crew_log`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_chat_slot_crew_log_budgets():
    """Start and end each test with every app's crew log append budget full.

    ``chat_slot_crew_log._budgets`` keeps one byte budget per app name for the process
    lifetime, stamped with the clock it was last refilled at, so an append one test made
    under an app name would leave a later test on the same worker a partly spent budget
    and a different ``retry_after``. Read from ``sys.modules`` so a test that never
    imports the seam pays nothing, and a module without the reset is left alone.
    """

    def clear():
        module = sys.modules.get("kiro_crew.apps.chat_slot_crew_log")
        reset = getattr(module, "reset_budgets_for_tests", None)
        if reset is not None:
            reset()

    clear()
    try:
        yield
    finally:
        clear()
