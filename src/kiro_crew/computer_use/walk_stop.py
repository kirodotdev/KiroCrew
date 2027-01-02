"""Why an accessibility walk stopped short, and the note that says what lifts the cut.

A walk that does not reach the whole window sets ``Snapshot.truncated``, and what the
model should do next depends on why. A full ``max_tree_nodes`` budget is lifted by a
larger one. An app too slow to answer the walk within its time limit is not: a larger
budget only makes the next walk longer. The macOS and Windows walks record one code
from here on ``Snapshot.walk_stop`` through :func:`reason`, and the renderer ends the
tree with :func:`truncated_note`. The Linux walk records :data:`UNSEEN`,
:data:`UNCHECKED`, :data:`NO_PAGE` and :data:`MINIMIZED` alone. A walk that records no code
keeps the plain :data:`TRUNCATED_NOTE`.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

from kiro_crew.computer_use.types import (
    MAX_TREE_NODES_LIMIT,
    TRUNCATED_NOTE,
    TRUNCATED_WINDOW_NOTE,
    Snapshot,
)

#: The node budget was full.
NODES = "nodes"
#: The walk's time limit ran out before the node budget was full.
TIME = "time"
#: One element listed more children than the walk reads from one element.
CHILDREN = "children"
#: The app did not list the children of an element.
UNREAD = "unread"
#: A list that is slow out of its view was read in view only.
ROWS = "rows"
#: Only the depth limit cut the walk, which :data:`DEPTH_NOTE` already says.
DEPTH = "depth"
#: Parts that may be in view were left out of a whole walk, and no password field is among them
#: (``atspi_unseen``): the one code with which the window's picture can be taken.
UNSEEN = "unseen"
#: Not every part of a window that was walked as a whole could be checked for a password field.
UNCHECKED = "unchecked"
#: The page of a browser's window, or a frame in it, is not listed or holds nothing.
NO_PAGE = "no_page"
#: The window is minimized, and its app says of parts of it that they are out of view.
MINIMIZED = "minimized"

_NODES_NOTE = "[tree truncated at {count} nodes: the max_tree_nodes budget is full{remedy}]"
_NODES_REMEDY = ". computer_get_state with a larger max_tree_nodes, up to {limit}, shows more"
#: The remedy when the reply was full as well: a larger walk is cut to the same size, but
#: it can reach a record that is shown ahead of the ones here.
_NODES_REMEDY_CUT = (
    ". A larger max_tree_nodes, up to {limit}, does not make the reply longer, but it can "
    "reach the focus or content that is not here, which is then shown first"
)
_NOTES = {
    TIME: (
        "[tree truncated at {count} nodes: the app did not answer the walk within its "
        "time limit, and {pending} branches of the tree were not read. Read it again "
        "once the app is idle; a larger max_tree_nodes does not help]"
    ),
    CHILDREN: (
        "[tree truncated at {count} nodes: an element lists more children than one "
        "read takes, so the rest of that list is not shown]"
    ),
    UNREAD: (
        "[tree truncated at {count} nodes: the app did not list the children of an "
        "element, so they are not shown. A new read may reach them]"
    ),
    ROWS: "",
    UNSEEN: (
        "[some parts in view may not be listed: the app reports them as out of view, or a list "
        "holds more than one read takes. A screenshot, where one is given, shows them]"
    ),
    UNCHECKED: (
        "[tree truncated at {count} nodes: parts of the window could not be checked for a "
        "password field. A larger max_tree_nodes does not help]"
    ),
    NO_PAGE: (
        "[tree truncated at {count} nodes: the web page of this window, or a frame in it, is not "
        "listed or has nothing in it. It is still loading, or it is empty, or a dialog or the "
        "search bar of the browser is in front of it. Wait a moment, or close what is in front, "
        "and read the window again. If it stays so, go on without a screenshot. A larger "
        "max_tree_nodes does not help]"
    ),
    MINIMIZED: (
        "[not all parts of this window are listed: it is minimized, and its app lists only what "
        "is on the screen. Restore the window and read it again. A larger max_tree_nodes does not "
        "help]"
    ),
}
#: Its note, after that of any other cut.
ROWS_NOTE = (
    "[{rows} list rows that are scrolled out of view are not shown: this app is slow to list "
    "them. They are out of view, not gone. Scroll the list with computer_scroll to read others]"
)
#: The screenshot note for a cut that a larger budget does not lift. The tree's own
#: truncation note says what does.
CUT_WINDOW_NOTE = (
    "Screenshot suppressed: the accessibility tree was truncated, so this window "
    "cannot be confirmed free of a secure (password) field. The tree's truncation "
    "note says why it was cut."
)


def reason(
    *,
    full: bool,
    timed_out: bool,
    capped: bool,
    unread: bool = False,
    rows: bool = False,
    depth: bool = False,
) -> str:
    """The one code for a walk that was cut, or ``""`` for a walk that was not.

    A walk can be cut more than one way. A full node budget comes first: the rows
    the model was shown end there whatever stopped the walk after it, and only the
    macOS walk keeps reading past a full budget (for the secure-field scan), where
    its time limit can also run out. A cut a larger budget does not lift comes
    next, and the depth limit last, since its own note renders regardless.
    """
    if full:
        return NODES
    if timed_out:
        return TIME
    if capped:
        return CHILDREN
    if unread:
        return UNREAD
    if rows:
        return ROWS
    if depth:
        return DEPTH
    return ""


def truncated_note(snap: Snapshot, *, response_cut: bool) -> str:
    """The line a truncated tree ends with, or ``""`` when another note says it.

    *response_cut* is true when the rendered rows already stop short of the walk to
    fit the response size. A larger ``max_tree_nodes`` then shows other rows and not more
    of them, and the node note says so.
    """
    rows = ROWS_NOTE.format(rows=snap.rows_unread) if snap.rows_unread else ""
    return "\n".join(filter(None, (_cut_note(snap, response_cut=response_cut), rows)))


def _cut_note(snap: Snapshot, *, response_cut: bool) -> str:
    count = len(snap.elements)
    if snap.walk_stop == DEPTH:
        return ""
    if snap.walk_stop == NODES:
        remedy = _NODES_REMEDY_CUT if response_cut else _NODES_REMEDY
        remedy = remedy.format(limit=MAX_TREE_NODES_LIMIT) if count < MAX_TREE_NODES_LIMIT else ""
        return _NODES_NOTE.format(count=count, remedy=remedy)
    note = _NOTES.get(snap.walk_stop, TRUNCATED_NOTE)
    return note.format(count=count, pending=snap.walk_pending)


def window_note(snap: Snapshot) -> str:
    """The screenshot note for a truncated walk, by whether a larger budget helps."""
    if snap.walk_stop in _NOTES:
        return CUT_WINDOW_NOTE
    return TRUNCATED_WINDOW_NOTE
