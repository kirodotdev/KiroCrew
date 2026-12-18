"""Per-test reset of the process-local state ``kiro_crew.metrics.app_present`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_app_present():
    """Start each test as a new process: no pass waits for an export, none counted today."""

    def clear():
        module = sys.modules.get("kiro_crew.metrics.app_present")
        reset = getattr(module, "reset_for_testing", None)
        if reset is not None:
            reset()

    clear()
    try:
        yield
    finally:
        clear()
