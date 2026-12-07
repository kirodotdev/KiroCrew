"""Per-test reset of ``kiro_crew.recall_pool``'s buffered recall uses.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _drop_buffered_recall_uses():
    """Drop the uses a V2 read buffered, and the flush timer, after each test.

    Every V2 recall buffers its ids against the store until a 300 s timer flushes them.
    Left in place, the buffer keeps one test's closed store alive and the timer would
    write into a later test's files. Dropped, not flushed: a test that wants the write
    calls ``flush_touches`` itself.
    """
    yield
    recall_pool = sys.modules.get("kiro_crew.recall_pool")
    if recall_pool is None:
        return
    with recall_pool._touch_lock:
        recall_pool._pending_touches.clear()
        timer, recall_pool._touch_timer = recall_pool._touch_timer, None
    if timer is not None:
        timer.cancel()
