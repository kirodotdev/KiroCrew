"""Per-test reset of the ``kirocrew-work`` call lanes.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

_LANES = "kiro_crew.mcp_work_lanes"


@per_test_guard
def _forget_work_lanes():
    """Every test starts with no call waiting in any lane and no long call running.

    ``mcp_work_lanes`` keeps each session's unfinished calls in ``_lanes`` and the
    count of running ``accept_eval`` calls in ``_long_running``. A call a test left
    unfinished would hold the next test's calls from the same session back. The
    module is looked up in ``sys.modules`` so a test that never runs a work call
    does not import it here.
    """

    def forget() -> None:
        lanes = sys.modules.get(_LANES)
        if lanes is not None:
            with lanes._lock:
                lanes._lanes.clear()
                lanes._long_running = 0

    forget()
    try:
        yield
    finally:
        forget()
