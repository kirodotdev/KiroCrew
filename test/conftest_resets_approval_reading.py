"""Drop the approval card readings a test left in the gateway."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_approval_readings():
    """The gateway keeps one reading task and one watch per card, process-wide."""

    def clear() -> None:
        gateway = sys.modules.get("kiro_crew.approval_reading.gateway")
        if gateway is not None:
            gateway._kept.clear()
            gateway._watches.clear()

    clear()
    yield
    clear()
