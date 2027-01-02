"""Per-test reset of the run directories whose reclaim a shutdown deferred.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_deferred_work_dir_reclaims():
    """Start each test with no run directory whose reclaim a shutdown deferred.

    A shutdown whose process tree is not confirmed dead keeps its path and a retry
    in ``session_work_dir._DEFERRED_RECLAIMS``; left there, a later test's hourly
    retry would run against another test's temporary path.
    """

    def clear():
        module = sys.modules.get("kiro_crew.session_work_dir")
        getattr(module, "_DEFERRED_RECLAIMS", {}).clear()

    clear()
    try:
        yield
    finally:
        clear()
