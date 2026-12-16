"""Per-test reset of ``kiro_crew.channel_host.boot.started_with_preview``.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_channel_host_start():
    """Each test starts as a gateway that has not started the channel host yet.

    ``start_channel_host`` records the switch it read at start for ``/api/status``,
    so one test's start would otherwise be what a later test's status reports.
    """

    def clear():
        boot = sys.modules.get("kiro_crew.channel_host.boot")
        if boot is not None:
            boot.started_with_preview = False

    clear()
    try:
        yield
    finally:
        clear()
