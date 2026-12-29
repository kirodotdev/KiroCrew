"""Per-test reset of the app boot latch (split out of ``conftest_resets``)."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_app_boot_latch():
    """One process is one boot to ``apps.boot_latch``; each test starts a new one."""

    def forget() -> None:
        if (latch := sys.modules.get("kiro_crew.apps.boot_latch")) is not None:
            latch.reset()

    forget()
    yield
    forget()
