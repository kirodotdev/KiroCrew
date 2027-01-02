"""Per-test reset of what slot-detail reads keep: rendered rows, and a transcript's rows.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_rendered_rows():
    """Give every test an empty ``wire_render`` memo.

    Every read of a session's newest page keeps the rows it renders, keyed by the row
    and what the render reads. A test that counts renders, or stands in for the render,
    would otherwise be answered with a row an earlier test on the same worker kept.
    """

    def clear() -> None:
        # Only when a test already loaded the module: one loaded later starts empty.
        wire_render = sys.modules.get("kiro_crew.dashboard.wire_render")
        if wire_render is not None:
            wire_render.clear_render_memo()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_kept_rows():
    """Give every test an empty ``slot_kept_rows`` store.

    It is keyed by the sessions folder and the chat, so another test's folder never
    answers. A test that counts the bytes or the chats it holds needs it empty.
    """

    def clear() -> None:
        slot_kept_rows = sys.modules.get("kiro_crew.dashboard.slot_kept_rows")
        if slot_kept_rows is not None:
            slot_kept_rows.clear()

    clear()
    try:
        yield
    finally:
        clear()
