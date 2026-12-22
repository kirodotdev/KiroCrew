"""Per-test reset of the process-global chat sandbox floors (``kiro_crew.chat_sandbox_floor``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_chat_sandbox_floors():
    """No chat's floor outlives its test: ``chat_sandbox_floor._FLOORS`` is keyed by
    session key and tests reuse keys, so a floor an earlier test noted would start a
    later test's session at that tier. Cleared in place, only when the module is
    already imported."""

    def clear():
        module = sys.modules.get("kiro_crew.chat_sandbox_floor")
        for name in ("_FLOORS", "_PARENTS", "_STATES", "_OPENING", "_OPEN_CLAIMS"):
            entries = getattr(module, name, None)
            if entries is not None:
                entries.clear()

    clear()
    try:
        yield
    finally:
        clear()
