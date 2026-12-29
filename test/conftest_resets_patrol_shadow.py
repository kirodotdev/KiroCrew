"""Per-test reset of the patrol shadow and the charge observers ``ledger_wake`` tells.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear() -> None:
    shadow = sys.modules.get("kiro_crew.dashboard.patrol_shadow")
    stop = getattr(shadow, "stop", None)
    if callable(stop):
        stop()
    wake = sys.modules.get("kiro_crew.ledger_wake")
    observers = getattr(wake, "_CHARGE_OBSERVERS", None)
    if observers is not None:
        observers.clear()


@per_test_guard
def _no_patrol_shadow_left_running():
    """Start and end each test with no patrol shadow and no charge observer.

    ``dashboard.patrol_shadow._ACTIVE`` holds the running shadow and
    ``ledger_wake._CHARGE_OBSERVERS`` the callbacks it registered, so a test that
    started one would hand a later test's AutoNudge turns and charges to its store.
    Only when already imported, and read with ``getattr`` so a tree without them still
    runs its tests.
    """
    _clear()
    yield
    _clear()
