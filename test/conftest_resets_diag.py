"""Per-test reset of the thread ledger's on-demand baseline.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_diag_ondemand_baseline():
    """Start and end every test with no on-demand thread reading.

    ``kiro_crew.diag.threads._ondemand_prev`` keeps the per-thread CPU and
    run-queue readings that the last ``mode=now`` read or recorder sample took,
    so a later test's read on the same worker would measure from an earlier
    test's reading.
    """

    def clear() -> None:
        threads = sys.modules.get("kiro_crew.diag.threads")
        if threads is not None:
            with threads._prev_lock:
                threads._ondemand_prev.clear()

    clear()
    try:
        yield
    finally:
        clear()
