"""Per-test reset of the woken Bots' record in ``kiro_crew.dashboard.remote_woken``.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers the
fixture as the suite conftest's own; see the import block there. Plain module, never
collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_remote_woken_bots():
    """``remote_woken._woken`` is read from the data home once and then kept, so a later test
    would find the Bots of an earlier one's home limited. Each test reads its own."""

    def clear() -> None:
        woken = sys.modules.get("kiro_crew.dashboard.remote_woken")
        if woken is not None:
            woken._woken = woken._saved = None
            woken._told.clear()

    clear()
    try:
        yield
    finally:
        clear()
