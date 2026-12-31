"""Per-test reset of the process-local state ``kiro_crew.dashboard.slot_close_handoff`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_closing_chat_carried():
    """No chat marked as closing: ``slot_close_handoff._closing_chats`` is keyed by chat,
    and tests reuse chat keys, so the mark of a close that a test cut short would keep the
    webhook inbox from ever handing over a message for a later test's chat."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.slot_close_handoff")
        closing = getattr(module, "_closing_chats", None)
        if closing is not None:
            closing.clear()

    clear()
    try:
        yield
    finally:
        clear()
