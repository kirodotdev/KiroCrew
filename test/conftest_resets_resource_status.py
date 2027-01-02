"""Per-test reset of the process-local state ``kiro_crew.resource_status`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_pending_wsl_drive_read():
    """No test inherits a Windows drive read an earlier test left pending
    (``kiro_crew.resource_status._wsl_drive_read``)."""

    def clear():
        module = sys.modules.get("kiro_crew.resource_status")
        if module is not None:
            module._wsl_drive_read = None

    clear()
    try:
        yield
    finally:
        clear()
