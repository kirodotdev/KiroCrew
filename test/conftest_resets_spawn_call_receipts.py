"""Per-test reset of the ``spawn_sub_agents`` receipts ``kiro_crew.spawn_call_receipts`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_spawn_call_receipts():
    """Start and end each test with no noted receipt: the set is process-wide."""

    def clear():
        module = sys.modules.get("kiro_crew.spawn_call_receipts")
        if module is not None:
            module._receipts.clear()
            module._calls.clear()
            module._dropped_replies = 0
            module._dropped_calls = 0

    clear()
    try:
        yield
    finally:
        clear()
