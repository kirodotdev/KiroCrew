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

    The V2 recall pool is turned off for the test, so a recall never starts real
    children; a test of the pool turns it on itself. Whatever it started is stopped.
    """
    from kiro_crew import recall_pool_v2

    def fresh_pool_v2() -> None:
        recall_pool_v2.ENABLED = False
        recall_pool_v2._bound.clear()
        recall_pool_v2._backoffs.clear()
        recall_pool_v2._budget = recall_pool_v2._Budget()

    fresh_pool_v2()
    yield
    recall_pool_v2.shutdown()
    fresh_pool_v2()
    recall_pool = sys.modules.get("kiro_crew.recall_pool")
    if recall_pool is None:
        return
    with recall_pool._touch_lock:
        recall_pool._pending_touches.clear()
        timer, recall_pool._touch_timer = recall_pool._touch_timer, None
    if timer is not None:
        timer.cancel()
