"""Per-test reset of the Wrapped year totals' in-memory shard subtotals.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_wrapped_subtotals():
    """Start each test with no usage shard subtotal remembered.

    ``usage_wrapped._memo`` and ``usage_wrapped._on_disk`` are keyed by the shard
    directory, and tests reuse ``tmp_path`` names, so a subtotal one test read
    could otherwise answer the next test's shard of the same name and stamp;
    ``usage_wrapped._classified``, ``_folds`` and ``_classes_on_disk`` hold what a
    test's stand-ins answered and wrote.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.handlers.usage_wrapped")
        if module is not None:
            module._memo.clear()
            module._on_disk.clear()
            module._classified.clear()
            module._folds.clear()
            module._classes_on_disk.clear()

    clear()
    try:
        yield
    finally:
        clear()
