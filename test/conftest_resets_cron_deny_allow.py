"""Per-test reset of the allow-once keys and session launches ``kiro_crew.dashboard.cron_deny_allow`` holds.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_cron_deny_allow_once():
    """No job's next run takes an allow-once an earlier test left in this process."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.cron_deny_allow")
        if module is not None:
            # By name, so the process-cache ratchet sees each one is reset.
            with module._ONCE_LOCK:
                module._ONCE.clear()
                module._POSTED.clear()
                module._SESSION_LAUNCH.clear()
                module._TELLING.clear()

    clear()
    try:
        yield
    finally:
        clear()
