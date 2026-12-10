"""Per-test reset of the process-local state the lesson-trigger modules keep.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_lesson_triggers():
    """Start each test with no cached triggered lessons and no warn already shown."""

    def clear():
        runtime = sys.modules.get("kiro_crew.lesson_triggers_runtime")
        if runtime is not None:
            runtime.invalidate()
        pure = sys.modules.get("kiro_crew.lesson_triggers")
        ledger = getattr(pure, "WARN_LEDGER", None)
        if ledger is not None:
            ledger.clear()

    clear()
    try:
        yield
    finally:
        clear()
