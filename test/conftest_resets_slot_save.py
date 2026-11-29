"""Per-test resets of process-global ``kiro_crew.dashboard.slot_persistence`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_text_as_written():
    """No saved row's earlier text remembered: ``message_entries._AS_WRITTEN`` is keyed
    by row id, and tests reuse row ids, so an entry an earlier test on the same worker
    left could hand this test's row a text it never held. Cleared in place, only when
    the module is already imported."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.slot_persistence.message_entries")
        kept = getattr(module, "_AS_WRITTEN", None)
        if kept is not None:
            kept.clear()

    clear()
    try:
        yield
    finally:
        clear()
