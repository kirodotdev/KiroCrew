"""What is selected in a macOS app, read alone, with no walk of its window.

A button in a toolbar acts on the selected row. While a desktop agent works in an app behind, the
person can come to it, select something else and go back to their own app, and the front says
nothing of that by the time of the press. To walk the window before each press would make the agent
slow for as long as they work beside it. So only this is read before an act on what is selected, and
when it is something else the window is walked (``service.chose_another``).

The app's focused element tells where to look: its own text is selected, or it is a list with
selected rows, or stands in one. A row is read by the walk of the window itself
(``snapshot_macos._walk``), so the two readings say the same of one that did not change. Where that
element and the list stand comes along, without their texts: the same words can be selected in the
next field, and a row that is missing counts for its own list alone. Which rows have a ticked box,
as in a page, a list does not say: only a walk tells that.

Only a window that may be driven is read, no text of a password field, and nothing is kept.
"""

from __future__ import annotations

import time
from dataclasses import replace

from kiro_crew.computer_use import macos_ffi, other_space_macos, snapshot_macos
from kiro_crew.computer_use.types import (
    AX_ROLE,
    ROW_BEARING_ROLES,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)

#: The most seconds it takes, since an act waits for it. Past it the window is to be walked.
MAX_SECS = 0.15
#: The most selected rows that are read, and the most elements of one.
MAX_ROWS = 4
MAX_IN_ROW = 200
#: How many parents up from the focused element a list is looked for.
MAX_UP = 6
#: What a list names its selected rows in: a table or an outline, a list, and a table of cells.
_SELECTED = ("AXSelectedRows", "AXSelectedChildren", "AXSelectedCells")


def chosen(app: AppRef, read: Snapshot) -> "Snapshot | None":
    """What is selected in *app*'s window now, to be compared with *read*, a walk of it
    (:meth:`~.backend.ComputerUseBackend.chosen`). ``None`` when the focus is in no such window."""
    with (
        macos_ffi.ax_read_scope(time.monotonic() + MAX_SECS),
        macos_ffi.ax_application(app.pid) as app_elem,
        snapshot_macos._focused_element(app_elem) as focused,
    ):
        here = focused and app.window_id and macos_ffi._hit_window_id(focused) == app.window_id
        here = here and other_space_macos.owner_may_be_read(focused, app)
        _in_time()
        if not here:
            return None
        text = snapshot_macos._selected_text(focused)
        around = snapshot_macos._text_around(focused, text)
        caret = snapshot_macos._caret(focused, app.window_id)
        rows, more, listed = _rows(focused, read)
        found = [replace(_place(focused, read), focused=True), *listed]
        try:
            budget = read.walk_budget or SnapshotRequest()
            budget = replace(budget, max_nodes=MAX_IN_ROW, want_image=False, rows=None)
            for row in rows:
                own, stats, _ = snapshot_macos._walk(row, budget, window_bounds=read.window_bounds)
                start, more = len(found), more or stats.truncated
                found += [replace(rec, index=start + rec.index, depth=1 + rec.depth) for rec in own]
        finally:
            macos_ffi.release_all(rows)
        _in_time()
        return Snapshot(
            app=app,
            elements=tuple(found),
            selected_text="" if around is None else text,
            selected_from=around or "",
            caret=caret,
            truncated=more,
        )


def _in_time() -> None:
    """Raise when the app took too long: what was read by then can be a part of it."""
    if macos_ffi.ax_read_timed_out():
        raise TimeoutError("the app did not say in time what is selected")


def _place(element: object, read: Snapshot) -> ElementRec:
    """*element*, by its role and where it stands in the window of *read* alone."""
    role = macos_ffi.ax_str(element, AX_ROLE)
    return ElementRec(0, role, frame=snapshot_macos._local_frame(element, read.window_bounds))


def _rows(focused: object, read: Snapshot) -> "tuple[list, bool, list[ElementRec]]":
    """The selected rows of the list that *focused* is or stands in, as +1 references, whether
    there are more, and the list."""
    above: list = []
    at, role = focused, macos_ffi.ax_str(focused, AX_ROLE)
    try:
        while role not in ROW_BEARING_ROLES:
            at = macos_ffi.ax_parent(at) if len(above) < MAX_UP else None
            if at is None:
                return [], False, []
            above.append(at)
            role = macos_ffi.ax_str(at, AX_ROLE)
        rows: list = []
        for name in _SELECTED:
            rows = rows or macos_ffi.ax_retained_elements(at, name, limit=MAX_ROWS + 1)
        macos_ffi.release_all(rows[MAX_ROWS:])
        return rows[:MAX_ROWS], len(rows) > MAX_ROWS, [_place(at, read)]
    finally:
        macos_ffi.release_all(above)


__all__ = ["MAX_IN_ROW", "MAX_ROWS", "MAX_SECS", "MAX_UP", "chosen"]
