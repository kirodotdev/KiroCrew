"""Per-test reset of the process-local state ``kiro_crew.feature_days`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_feature_days():
    """Start each test as a new process: no home reading, nothing counted today.

    ``feature_days`` reads once per process whether the home is new
    (``_home_new_at_start``), and keeps the features it already counted today
    (``_counted``, ``_counted_day``) and the retry pause (``_paused_until``). A test
    that counts a feature, or reads ``milestones.json``, would otherwise leave them
    set for the next test's home. ``reset_for_testing`` clears all four.
    """

    def clear():
        module = sys.modules.get("kiro_crew.feature_days")
        if module is not None:
            module.reset_for_testing()

    clear()
    try:
        yield
    finally:
        clear()
