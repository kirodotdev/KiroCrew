"""Per-test reset of the memory.send notices a bot has not heard yet.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_memory_send_notices():
    """Start and end every test with no memory.send block waiting for a bot's turn.

    ``dashboard.memory_send_notice`` keeps the unheard sets per chat key, process-wide,
    so one test's copy would add a ``[MEMORY RECEIVED`` block to a later test's turn
    on the same key.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.memory_send_notice")
        if module is not None:
            module.reset()

    clear()
    try:
        yield
    finally:
        clear()
