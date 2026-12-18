"""Per-test reset of pinned memory's per-process records.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

_MODULES = (
    "kiro_crew.pinned_memory",
    "kiro_crew.pinned_memory_upkeep",
    "kiro_crew.dashboard.handlers.pinned_memory",
)


@per_test_guard
def _reset_pinned_memory():
    """Clear pinned memory's per-process records before and after each test.

    ``pinned_memory`` keeps, per session key, whether the last prompt build may
    carry the set (``_sessions``), ``pinned_memory_upkeep`` keeps each chat's
    context fill and pending reminders (``_chats``), and the route keeps one lock
    per session key (``_session_locks``). Tests reuse keys, so a later test would
    inherit an earlier one's render gate, reminders or a lock bound to a closed
    loop. Read through ``sys.modules`` so the guard never imports these modules.
    """
    for name in _MODULES:
        mod = sys.modules.get(name)
        if mod is not None:
            mod.reset_for_tests()
    yield
    for name in _MODULES:
        mod = sys.modules.get(name)
        if mod is not None:
            mod.reset_for_tests()
