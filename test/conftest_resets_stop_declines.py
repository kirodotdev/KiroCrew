"""Per-test reset of the stop declines still being sent.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_stop_declines_in_flight():
    """Start each test with no decline warning recorded as still being sent.

    ``session_lifecycle_parts.stop_decline`` keeps one entry per warning send in
    flight, process-wide. A test that abandons a send mid-flight would leave its
    entry for the next test to find.
    """

    def clear():
        module = sys.modules.get("kiro_crew.session_lifecycle_parts.stop_decline")
        if module is not None:
            module._stop_declines_sending.clear()

    clear()
    try:
        yield
    finally:
        clear()
