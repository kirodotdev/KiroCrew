"""Which records of a walk a reply shows when it has no room for all of them.

A long window's walk lists its sidebar first and its content last, so keeping the rows
from the top would show a mail program's folders and drop the open message.
:func:`wanted` ranks the records instead, and :func:`shown_lines` writes the chosen ones
in the walk's order with a line in place of what was left out between them.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

from collections import Counter
from typing import Sequence

from kiro_crew.computer_use.types import (
    TRAIT_SELECTED,
    TREE_INDENT,
    UNLISTED_ACTIONS,
    ElementRec,
    Snapshot,
)

#: How many records one list gives before every other list has its turn, so one long list
#: cannot take the room of the content beside it. A row's cells count as its list's.
LIST_TURN = 10
#: How long the records of one turn are together, by ``render.reply_length``: a few long
#: ones end it before :data:`LIST_TURN` does.
LIST_LENGTH = 4_000
#: What ``ElementRec.short_role`` is for a container of rows, on each platform.
LIST_ROLES: frozenset[str] = frozenset(
    {"table", "outline", "list", "browser", "tree", "datagrid", "treetable"}
)
#: Rows a click selects without an advertised action (``ax_select_macos``).
SELECTABLE_ROLES: frozenset[str] = frozenset({"row", "cell"})
#: Stands where records that say something were left out.
LEFT_OUT = "… {count} more elements"

_FIRST, _IN_VIEW, _OUT_OF_VIEW, _SILENT = range(4)
_Rect = tuple[float, float, float, float]


def wanted(snap: Snapshot, costs: Sequence[int]) -> list[int]:
    """The positions of *snap*'s records, the most wanted first.

    The focused record comes first, then everything above it, password fields and
    selected rows, then what can be seen inside the window and the scroll areas and lists
    around it, then the rest, and last the records
    that say nothing. Within each, every list gives :data:`LIST_TURN` records a turn, or
    :data:`LIST_LENGTH` of them by their *costs*, in
    the walk's order, counted among the records of that kind alone: the first visible row
    of a scrolled list is in the first turn.
    """
    elements = snap.elements
    above: list[int] = []
    parents: list[int] = []
    children: Counter[int] = Counter()
    for at, rec in enumerate(elements):
        while above and elements[above[-1]].depth >= rec.depth:
            above.pop()
        parents.append(above[-1] if above else -1)
        children[parents[at]] += 1
        above.append(at)
    # Where each record's children can be seen: in the window, and in every scroll area and
    # list around them.
    views: list[_Rect | None] = []
    ranks: list[int] = []
    window = snap.window_bounds and (0.0, 0.0, *snap.window_bounds[2:])
    for at, rec in enumerate(elements):
        view = views[parents[at]] if parents[at] >= 0 else window
        ranks.append(_rank(rec, view))
        scrolls = rec.short_role == "scrollarea" or rec.short_role in LIST_ROLES
        if scrolls and rec.frame:
            view = _overlap(view, rec.frame) if view else rec.frame
        views.append(view)
    focused = next((at for at, rec in enumerate(elements) if rec.focused), -1)
    at = focused
    while at >= 0:
        ranks[at] = _FIRST
        at = parents[at]
    # The list each record's children count for: the nearest container of rows, or else
    # the nearest record with many children, which a web page lists its rows under.
    lists: list[int] = []
    taken: Counter[tuple[int, int]] = Counter()
    spent: Counter[tuple[int, int]] = Counter()
    keys: list[tuple[int, int, int]] = []
    for at, rec in enumerate(elements):
        own = lists[parents[at]] if parents[at] >= 0 else -1
        mine = ranks[at], own
        turn = max(taken[mine] // LIST_TURN, spent[mine] // LIST_LENGTH)
        keys.append((ranks[at], turn, at))
        taken[mine] += 1
        spent[mine] += costs[at]
        in_rows = own >= 0 and elements[own].short_role in LIST_ROLES
        if rec.short_role in LIST_ROLES or (children[at] > LIST_TURN and not in_rows):
            own = at
        lists.append(own)
    if focused >= 0:
        keys[focused] = (-1, 0, focused)
    return sorted(range(len(elements)), key=keys.__getitem__)


def pack(order: Sequence[int], costs: Sequence[int], room: int) -> list[int]:
    """The positions of *order* whose *costs* fit in *room*, ascending.

    The first is taken whatever it costs. One that does not fit is passed over, and the
    ones after it still get the room that is left.
    """
    shown: list[int] = []
    for at in order:
        if costs[at] <= room or not shown:
            shown.append(at)
            room -= costs[at]
    return sorted(shown)


def shown_lines(
    elements: Sequence[ElementRec], rows: Sequence[str], shown: Sequence[int]
) -> list[str]:
    """The *rows* at the positions *shown* (ascending), and a line for each gap.

    A gap that held only records that say nothing gets no line.
    """
    lines: list[str] = []
    start = 0
    for at in (*shown, len(elements)):
        gap = [rec for rec in elements[start:at] if not _silent(rec)]
        if gap:
            indent = TREE_INDENT * min(rec.depth for rec in gap)
            lines.append(indent + LEFT_OUT.format(count=at - start))
        if at < len(elements):
            lines.append(rows[at])
        start = at + 1
    return lines


def _rank(rec: ElementRec, view: "_Rect | None") -> int:
    if rec.secure or TRAIT_SELECTED in rec.traits:
        return _FIRST
    if _silent(rec):
        return _SILENT
    return _IN_VIEW if _in_view(rec, view) else _OUT_OF_VIEW


def _silent(rec: ElementRec) -> bool:
    """Whether *rec*'s row has nothing to read or press: an unnamed group, a separator.

    A list row or a cell can be selected by its index though it advertises no action.
    """
    if rec.short_role in SELECTABLE_ROLES:
        return False
    named = rec.title.strip() or rec.value.strip() or rec.traits or rec.secure or rec.focused
    return not named and UNLISTED_ACTIONS.issuperset(rec.actions)


def _in_view(rec: ElementRec, view: "_Rect | None") -> bool:
    """Whether *rec* lies at least partly in *view*. True when no rect is known."""
    if view is None:
        return True
    if rec.frame is None:
        return False
    _, _, width, height = _overlap(view, rec.frame)
    return width > 0 and height > 0


def _overlap(one: "_Rect", other: "_Rect") -> "_Rect":
    """What two rects ``(x, y, width, height)`` share; not positive in size for nothing."""
    x, y = max(one[0], other[0]), max(one[1], other[1])
    right = min(one[0] + one[2], other[0] + other[2])
    bottom = min(one[1] + one[3], other[1] + other[3])
    return x, y, right - x, bottom - y
