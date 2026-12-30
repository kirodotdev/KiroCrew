"""Finds the element a model was shown in the window as it is now.

An index and a point name a control only in the walk that gave them. Before an action the
window is walked again, and :func:`element` answers the record that is the shown one now, at
whatever index, or ``None`` when that cannot be told. :func:`point` does the same for a
screen point, through the element drawn under it. ``service`` is the one caller, and the
action goes ahead on what they answer.

What an element is known by is its role, its subrole and its name. That is not enough
alone: a list sorted anew has the same buttons, and a page can be drawn again with other
content under the same words. So it also has to stand where it stood: from it to the second
**landmark** on each side, and up to that one, the same elements follow each other. A landmark
is a name that occurs once in the window it was shown in and that is no control's: the name of
the person, the file or the order in whose row a button is, and not the "Edit" beside it. Two,
since the nearest can be a caption such as "Actions". With fewer on a side, all of that side
has to be the same.

The rows that are selected have to be the same too, since a button can act on those.

Past them nothing may have been replaced: of the :data:`NEAR` texts from the second on, some
may have come or some gone, but not both.

So a button that now stands in another row, or in a row that shows something else, is not the
one. When several fit, none is.

An element that kept its index may stand beside a percentage or a playing time that went on, if
that is right by a slider or a progress bar (:func:`_ran_back`). Any other number has to be the
same: an order is not another order.

Pure: no I/O, no platform calls. It reads records ``render.cleaned`` has been over.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence

from kiro_crew.computer_use import render
from kiro_crew.computer_use.types import (
    TRAIT_EDITABLE,
    TRAIT_SELECTED,
    UNLISTED_ACTIONS,
    ElementRec,
)

#: Roles whose value is what they say, not a state.
_TEXT_ROLES = frozenset(
    {"AXStaticText", "AXHeading", "Text", "label", "static", "heading", "paragraph"}
)
#: How many landmarks on each side an element has to stand between.
LANDMARKS = 2
#: How many texts are compared from the last of them on.
NEAR = 3
#: What stands by a time or a percentage that goes on by itself.
_RUNNING_ROLES = frozenset(
    {"AXSlider", "Slider", "slider", "AXProgressIndicator", "ProgressBar", "progressbar"}
)
#: How far, in points, two reads of one element's size may lie apart.
_SIZE_TOLERANCE = 1.0
#: How many seconds a playing time may be off the time that passed between two walks.
_CLOCK_TOLERANCE = 2.0

Point = tuple[float, float]
#: What one element says to the comparison: its role, its name, whether it is a text, and what
#: such a text says beside its name.
_Said = tuple[str, str, bool, str]


def element(
    shown: "Sequence[ElementRec]",
    rec: ElementRec,
    now: "Sequence[ElementRec]",
    passed: float = 0.0,
) -> "ElementRec | None":
    """The record of *now* that is *rec* of *shown*, or ``None`` when it cannot be told.

    *passed*: the seconds between the two walks.
    """
    start = next((at for at, one in enumerate(shown) if one.index == rec.index), None)
    if start is None or _selected(shown) != _selected(now):
        return None
    kind = _kind(rec), rec.on
    fits = [_follows(shown, start, step) for step in (-1, 1)]
    said = _said(now)
    here = _ran_back(_said(shown), said, passed)
    found = [
        now[at]
        for at, one in enumerate(now)
        if (_kind(one), one.on) == kind
        and all(side(here if at == start else said, at) for side in fits)
    ]
    if len(found) != 1 or (found[0].index == rec.index and found[0].walk_place != rec.walk_place):
        # A place that changed under one index is a list that was scrolled by a like row.
        return None
    return found[0]


def layout(records: "Sequence[ElementRec]") -> "list[tuple[object, ...]]":
    """Every element of *records*, what it says and where it is: what a picture of them shows."""
    return [
        (_kind(one), _name(one), "" if one.secure else one.value, one.on, one.frame)
        for one in records
    ]


def point(
    shown: "Sequence[ElementRec]",
    now: "Sequence[ElementRec]",
    at: Point,
    passed: float = 0.0,
) -> "tuple[ElementRec | None, Point | None]":
    """The element drawn under the window-local point *at*, and where that point of it is now.

    ``None`` for the point when the element is not recognised, has another size, when other
    controls lie at the point than lay there, or when it moved and several lay there: which of
    them was on top, the walk does not say. With no element under *at*, then and
    now, the point is where it was.
    """
    under = _under(shown, at)
    if under is None:
        return None, None if _holding(now, at) else at
    is_now = element(shown, under, now, passed)
    if is_now is None or is_now.frame is None or under.frame is None:
        return under, None
    if any(abs(a - b) > _SIZE_TOLERANCE for a, b in zip(under.frame[2:], is_now.frame[2:])):
        return under, None
    moved = at[0] + is_now.frame[0] - under.frame[0], at[1] + is_now.frame[1] - under.frame[1]
    lay = [_kind(one) for one in _holding(shown, at) if _pressed(one)]
    lie = [_kind(one) for one in _holding(now, moved) if _pressed(one)]
    same = lay == lie and (moved == at or len(lay) < 2) and _under(now, moved) is is_now
    return under, moved if same else None


def _kind(rec: ElementRec) -> "tuple[str, str, str, str]":
    title, value = render.known_by(rec)
    says = not title and (rec.described or rec.role in _TEXT_ROLES)
    return rec.role, rec.subrole, title, value if says else ""


def is_control(rec: ElementRec) -> bool:
    """Whether *rec* is something to press or to type in, and not a text or a frame."""
    operated = TRAIT_EDITABLE in rec.traits or not UNLISTED_ACTIONS.issuperset(rec.actions)
    return operated and rec.role not in _TEXT_ROLES


def _pressed(rec: ElementRec) -> bool:
    return is_control(rec) and not rec.role.lower().endswith("window")


def _name(rec: ElementRec) -> str:
    """What names *rec* to a reader: its title, else its value, but never what a field holds.

    A text that was cleaned of a credential is told by the key of the one the app gave."""
    if rec.secure or rec.title:
        return "" if rec.secure else rec.identity[0] if rec.identity else rec.title
    return _value(rec)


def _value(rec: ElementRec) -> str:
    if rec.secure or rec.toggles or TRAIT_EDITABLE in rec.traits or not rec.value:
        return ""
    return rec.identity[1] if rec.identity else rec.value


def _said(records: "Sequence[ElementRec]") -> "list[_Said]":
    return [
        (one.role, _name(one), not is_control(one), "" if is_control(one) else _value(one))
        for one in records
    ]


def _selected(records: "Sequence[ElementRec]") -> "list[list[_Said]]":
    """Each selected row with what follows it up to the next row: its name can be in a cell."""
    said, rows = _said(records), []
    for at, one in enumerate(records):
        if TRAIT_SELECTED in one.traits:
            end = next(
                (to for to in range(at + 1, len(records)) if records[to].role == one.role), None
            )
            rows.append(said[at:end])
    return rows


def _follows(
    shown: "Sequence[ElementRec]", start: int, step: int
) -> "Callable[[list[_Said], int], bool]":
    """Whether what follows *start* in *shown*, in the direction *step*, follows a place too."""
    times = Counter(_name(one) for one in shown)
    side = _side(_said(shown), start, step)
    marks = [
        at
        for at, (_role, name, is_text, _value) in enumerate(side, 1)
        if name and is_text and times[name] == 1 and _number(name) is None
    ]
    to = marks[LANDMARKS - 1] if len(marks) >= LANDMARKS else 0
    past = _texts(side[max(to, 1) - 1 :])

    def follows(now: "list[_Said]", at: int) -> bool:
        there = _side(now, at, step)
        if not to:
            return side == there
        if side[:to] != there[:to]:
            return False
        since = _texts(there[to - 1 :])
        return _in_order(past[:NEAR], since) or _in_order(since[:NEAR], past)

    return follows


def _side(said: "list[_Said]", at: int, step: int) -> "list[_Said]":
    return said[at + step :: step] if at + step >= 0 else []


def _texts(said: "list[_Said]") -> "list[str]":
    return [name for _role, name, is_text, _value in said if name and is_text]


def _in_order(few: "list[str]", many: "list[str]") -> bool:
    rest = iter(many)
    return all(one in rest for one in few)


def _ran_back(then: "list[_Said]", now: "list[_Said]", passed: float) -> "list[_Said]":
    """*now* with the numbers that only went on as they were *then*, place by place."""
    running = [at for at, one in enumerate(then) if one[0] in _RUNNING_ROLES]
    if not running:
        return now
    names = {one[1] for one in now}
    back = [
        (
            was
            if was[1] not in names
            and any(abs(at - bar) <= NEAR for bar in running)
            and _runs_on(was[1], one[1], passed)
            else one
        )
        for at, (was, one) in enumerate(zip(then, now))
    ]
    return back + now[len(then) :]


def _runs_on(then: str, now: str, passed: float) -> bool:
    """Whether *now* is the percentage or the playing time *then* later on."""
    was, is_now = _number(then), _number(now)
    if was is None or is_now is None or then.endswith("%") != now.endswith("%"):
        return False
    return then.endswith("%") or abs(abs(is_now - was) - passed) <= _CLOCK_TOLERANCE


def _number(text: str) -> "int | None":
    """What ``45%`` or a time such as ``1:02:31`` or ``-0:31`` says, or ``None`` for another."""
    parts = text.rstrip("%").strip().lstrip("-\u2212").split(":")
    if not all(part.isdecimal() for part in parts) or (len(parts) == 1) != text.endswith("%"):
        return None
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _holding(records: "Sequence[ElementRec]", at: Point) -> "list[ElementRec]":
    return [
        rec
        for rec in records
        if rec.frame is not None
        and rec.frame[0] <= at[0] < rec.frame[0] + rec.frame[2]
        and rec.frame[1] <= at[1] < rec.frame[1] + rec.frame[3]
    ]


def _under(records: "Sequence[ElementRec]", at: Point) -> "ElementRec | None":
    """The smallest element that holds *at*, the last of equals: what is drawn there."""

    def area(rec: ElementRec) -> float:
        _x, _y, width, height = rec.frame or (0.0, 0.0, 0.0, 0.0)
        return width * height

    holding = _holding(records, at)
    return min(reversed(holding), key=area) if holding else None


__all__ = ["NEAR", "element", "is_control", "layout", "point"]
