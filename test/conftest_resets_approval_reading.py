"""Drop the approval card readings a test left in the gateway."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_approval_readings():
    """The gateway keeps card readings in memory for the life of the process."""
    gateway = sys.modules.get("kiro_crew.approval_reading.gateway")
    if gateway is not None:
        gateway._kept.clear()
    yield
    gateway = sys.modules.get("kiro_crew.approval_reading.gateway")
    if gateway is not None:
        gateway._kept.clear()
