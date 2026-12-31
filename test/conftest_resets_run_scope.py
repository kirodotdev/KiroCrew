"""Per-test reset of the Task Runner's record of run cleanups still going on.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_run_cleanups_in_flight():
    """Start and end each test with no run cleanup recorded as still going on.

    ``run_scope._CLEANUPS_IN_FLIGHT`` drops an entry only in the cleanup's own
    ``finally``, so a test whose loop closes while a cleanup is pending leaves it behind,
    and a later test reusing ``id(sessions)`` and the task id would wait on that dead
    task before freeing its runtime. Read from ``sys.modules`` so a test that never
    imports the Task Runner pays nothing.
    """

    def clear():
        module = sys.modules.get("kiro_crew.taskrunner_parts.run_scope")
        if module is not None:
            module._CLEANUPS_IN_FLIGHT.clear()

    clear()
    try:
        yield
    finally:
        clear()
