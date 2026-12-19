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
    compares against in ``_digest_memo``; ``history_archive_rows`` holds each segment's
    row offsets in ``_offsets_memo``; ``history_archive_tail`` remembers which chats own a
    segment in ``_OWNERS``; ``history_projection_reads`` holds each
    segment's file-change rows in ``_segment_file_changes``. So a test that searches or rotates archives
    would otherwise leave its cached segments and spent budget for the next test on the
    same worker.
    """

    def clear():
        for module_name, name in (
            ("kiro_crew.history_archive_text", "_segment_memo"),
            ("kiro_crew.history_archive_text", "_digest_memo"),
            ("kiro_crew.history_archive_rows", "_offsets_memo"),
            ("kiro_crew.history_archive_tail", "_OWNERS"),
            ("kiro_crew.history_projection_reads", "_segment_file_changes"),
        ):
            memo = getattr(sys.modules.get(module_name), name, None)
            if memo is not None:
                memo.clear()  # the shared LRU cache clears under its own lock

    clear()
    try:
        yield
    finally:
        clear()
