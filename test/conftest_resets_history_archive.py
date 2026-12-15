"""Per-test reset of ``kiro_crew.history_archive_text``'s parsed-segment memo.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_history_archive_segment_memo():
    """Start each test with the archive-segment memo empty and its byte count at zero.

    ``history_archive_text`` memoizes parsed ``rotate`` segments in a module-level
    ``_segment_memo`` (a byte-bounded ``_LRUCache``), and the row digests a rotation
    compares against in ``_digest_memo``, so a test that searches or rotates archives
    would otherwise leave its cached segments and spent budget for the next test on the
    same worker.
    """

    def clear():
        module = sys.modules.get("kiro_crew.history_archive_text")
        for name in ("_segment_memo", "_digest_memo"):
            memo = getattr(module, name, None)
            if memo is not None:
                memo.clear()  # the shared LRU cache clears under its own lock

    clear()
    try:
        yield
    finally:
        clear()
