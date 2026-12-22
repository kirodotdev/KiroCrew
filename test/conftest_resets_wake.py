"""Per-test reset of the chats ``deny_override`` marked since this process started.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_chats_marked_since_boot():
    """Start each test with no chat marked in this process (``deny_override._FOREIGN_SINCE_BOOT``).

    Tests reuse slot keys, so one test's mark would keep a later test's restored
    creator from vouching (``background_tasks.creator_vouches``).
    """

    def clear():
        marked = getattr(
            sys.modules.get("kiro_crew.dashboard.deny_override"), "_FOREIGN_SINCE_BOOT", None
        )
        if marked is not None:
            marked.clear()

    clear()
    try:
        yield
    finally:
        clear()
