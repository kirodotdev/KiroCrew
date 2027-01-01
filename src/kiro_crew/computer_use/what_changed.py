"""What an action changed in the window it acted on, in few words, for its Effect line.

The window is walked after every action for the reply anyway. :class:`Watch` compares that
walk with the one the model was last shown of the window, so the reply says what is
different without another question to the app: the state of the control that was pressed,
a menu or a dialog that opened or closed, a text that reads otherwise, the focus.

A comparison shows what is different and not why. A clock or a chat goes on by itself, so
the words say what the window shows, never that the action did it.

**An app can apply an action a moment later.** After a press, an action or a key the walk is
made again until what was waited for is there (:meth:`Watch.settled`), for :data:`WAIT_SECS`
at most: the other state of a switch, a menu that goes away once an item of it was picked,
and for anything else any difference. No walk is begun that the last one says would end
later than that.

**No text of a field is quoted**, only that it changed or is empty, and nothing at all of a
password field. What else is quoted has been through ``render.cleaned``, and the caller
redacts the words with the rest of the reply's head.

Platform-free: it reads records and never an app.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from difflib import SequenceMatcher
from itertools import takewhile
from typing import NamedTuple

from kiro_crew.computer_use import point_click, render
from kiro_crew.computer_use.keymap import parse_spec
from kiro_crew.computer_use.types import (
    AX_PICK_ACTION,
    TOOL_CLICK,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    ElementRec,
    KeyParseError,
    Snapshot,
)

#: How long the walk after a press, an action or a key is made again when it does not show
#: yet what was waited for, and how far apart two of them begin.
WAIT_SECS = 0.6
POLL_SECS = 0.1
#: The tools whose outcome is waited for. The others read back what they wrote, or wait
#: in the driver.
WAITING_TOOLS = frozenset({TOOL_CLICK, TOOL_PERFORM_ACTION, TOOL_PRESS_KEY})
#: How many things are said, and how much of a text is quoted.
MOST = 4
LABEL_LIMIT = 48
#: Rows that are compared one by one, as the product of both sides. Past it only that they
#: differ is said.
MAX_COMPARED = 250_000

#: Compact roles of the three drivers.
_MENU_ITEM = "menuitem"
_MENU_ROLES = frozenset({"menu", _MENU_ITEM})
#: The controls whose press opens a menu.
MENU_BUTTONS = frozenset({"popupbutton", "menubutton"})
_CHOOSERS = MENU_BUTTONS | {"combobox"}
_TOGGLES = frozenset({"checkbox", "radiobutton", "togglebutton", "switch"})
#: Controls whose value may be written and is no text that somebody typed.
_NO_FIELDS = _TOGGLES | {"popupbutton", "menubutton", "slider", "incrementor", "scrollbar"}
#: What has another value after a scroll, or by itself, and is typed in by nobody.
_MOVES = frozenset({"scrollbar", "valueindicator", "progressindicator"})
_FIELDS = frozenset(
    {"textfield", "textarea", "combobox", "edit", "editbar", "autocomplete", "spinbutton"}
)
#: What only shows something, so that its value may be quoted. Of any other it can be what a
#: person typed: a cell, a control that an app drew itself.
_SHOWS = frozenset(
    {
        *("statictext", "text", "static", "label", "heading", "paragraph", "statusbar"),
        *("popupbutton", "menubutton", "button", "link", "menuitem", "slider", "scrollbar"),
        *("progressindicator", "progressbar", "levelindicator", "incrementor"),
    }
)
#: Beside a field: what one holds is quoted neither, nor its name, which on Linux can be that
#: too. What is inside is the page or the text with its controls, and read as any other row.
_TEXTS = frozenset({"document", "cell", "tablecell", "dataitem"})
DIALOG_SUBROLES = frozenset(
    {
        "AXDialog",
        "AXSystemDialog",
        "AXApplicationDialog",
        "AXApplicationAlert",
        "AXApplicationAlertDialog",
    }
)

#: Said when a key confirms an item of a menu that has closed by then.
MENU_CLOSED = (
    "{key} was not sent, because the menu that this item was in has closed, as a menu does once "
    "an item is picked. Read below what is chosen now"
)

#: Said when the item's number is already another element's in the state shown last.
ITEM_WAS = (
    "{key} was not sent, because that number was an item of an open menu in the state before and "
    "is not one now, as after an item was picked. Read below what is chosen now; the numbers "
    "below are new"
)

#: Said when the item is the one that a closed list shows as chosen.
LIST_CLOSED = (
    "{key} was not sent, because that item was the choice of a list that is closed: nothing was "
    "left to confirm, and the key would go to what has the focus. To choose another item, press "
    "the list first, if it is not open below. To send a form, press its button"
)

#: The index of a row that the reply does not show.
_UNLISTED = -1

_Pair = tuple[ElementRec, ElementRec]
_Rect = tuple[float, float, float, float]


def state(rec: ElementRec) -> str:
    """``on``, ``off`` or ``mixed`` for a control that a press turns on or off, else ``""``."""
    if rec.on_state:
        return rec.on_state
    if rec.short_role in _TOGGLES and not rec.described:
        # Windows and Linux show it as the control's value.
        return {"1": "on", "0": "off"}.get(rec.value, "")
    return ""


def is_menu_item(rec: "ElementRec | None") -> bool:
    return rec is not None and rec.short_role == _MENU_ITEM


def holds_no_text(rec: ElementRec) -> bool:
    """Whether the value of *rec* is a state or a choice, never what somebody typed."""
    return rec.short_role in _NO_FIELDS


def confirms(key: str) -> bool:
    """Whether *key* is one that picks the item a menu has marked."""
    try:
        spec = parse_spec(key)
    except KeyParseError:
        return False  # refused where it would be sent
    return not spec.modifiers and spec.key in ("return", "keypadenter", "space", "spacebar")


def picks(key: str, rec: "ElementRec | None") -> bool:
    """Whether *key* on *rec* is a press of it: an item of a menu, but not the chosen one of a
    page's own list, where a press takes the choice back."""
    if rec is None or not is_menu_item(rec) or not confirms(key):
        return False
    return AX_PICK_ACTION in rec.actions or TRAIT_SELECTED not in rec.traits


def drawn(rec: "ElementRec | None", shown: "Snapshot | None") -> "ElementRec | None":
    """The item of the open menu that is on the screen for *rec*, when that is the same item in
    the page's own list, else *rec*.

    Chrome has an open list twice in its tree: in the page, and as the menu that macOS draws.
    A press on the page's item sets the choice and leaves the menu open, and a second one
    takes the choice back (measured). Only the drawn one is picked as by a person."""
    if rec is None or shown is None or not is_menu_item(rec) or AX_PICK_ACTION in rec.actions:
        return rec
    rows = _whole(shown)  # a reply that is cut can list one of the two in part
    menus = [
        [one for one in _below(rows, at) if is_menu_item(one)]
        for at, menu in enumerate(rows)
        if menu.short_role == "menu"
    ]
    # The same row by its number and its name: a control that is named by its description, or
    # whose name is cut in the reply, has another record in one of the two.
    row = rec.index, _identity(rec)
    places = ((items, at) for items in menus for at in range(len(items)))
    own, at = next(((a, n) for a, n in places if (a[n].index, _identity(a[n])) == row), ([], 0))
    # By the name that a reply shows: the page's items have it as their value, without a title.
    names = [_identity(one)[2] for one in own]
    # Two in all: with a second list of the page like this one, it is not known whose is drawn.
    alike = [items for items in menus if own and [_identity(one)[2] for one in items] == names]
    if len(alike) != 2:
        return rec
    other = next(items for items in alike if items is not own)[at]
    return other if AX_PICK_ACTION in other.actions else rec


def _open_items(snap: Snapshot) -> "Iterator[ElementRec]":
    """The items of the menus that are open. A list of a page that is closed keeps the chosen
    one right under its button."""
    rows = _whole(snap)
    for at, rec in enumerate(rows):
        if is_menu_item(rec) and not _in_closed_list(rows, at):
            yield rec


def _in_closed_list(rows: "tuple[ElementRec, ...]", at: int) -> bool:
    """Whether the row at *at* is right inside of a button that does not show its list."""
    around = next((one for one in reversed(rows[:at]) if one.depth < rows[at].depth), None)
    return (
        around is not None
        and around.short_role in MENU_BUTTONS
        and TRAIT_EXPANDED not in around.traits
    )


def _below(rows: "tuple[ElementRec, ...]", at: int) -> "Iterator[ElementRec]":
    """The rows inside the one at *at*."""
    return takewhile(lambda one: one.depth > rows[at].depth, rows[at + 1 :])


def menu_closed(key: str, rec: "ElementRec | None", shown: "Snapshot | None", now: Snapshot) -> str:
    """What to answer when *key* confirms *rec*, an item of a menu that was in *shown* and is
    not in *now* any more, or ``""`` when that is not so or cannot be told.

    It does not say that the item was picked: another control can show the same words, and a
    combo box what was typed. The window below says what is chosen."""
    if rec is None or shown is None or not is_menu_item(rec) or not confirms(key):
        return ""
    there = any(_identity(one) == _identity(rec) for one in _open_items(now))
    unread = _cut_short(now) or (_shows_page(shown) and not _shows_page(now))
    if there or unread or not _fewer_menus(now, shown) or _is_open(now):
        return ""
    return MENU_CLOSED.format(key=key.strip())


def menu_was(before: "Snapshot | None", now: Snapshot, *, acted: bool) -> "frozenset[int]":
    """What :attr:`Snapshot.menu_was` is of *now*, read after *before*, by an action or not."""
    if before is None:
        return frozenset()
    if _fewer_menus(now, before) and not _is_open(now) and not _asked_less(now, before):
        shown = {rec.index for rec in before.elements}  # no other number was given out
        return frozenset(rec.index for rec in _open_items(before) if rec.index in shown)
    return frozenset() if acted else before.menu_was


def _asked_less(one: Snapshot, other: Snapshot) -> bool:
    """Whether the walk of *one* was to go less deep than that of *other*, or to fewer rows."""
    had, given = other.walk_budget, one.walk_budget
    if had is None or given is None:
        return False
    return given.max_depth < had.max_depth or given.max_nodes < had.max_nodes


def was_item(key: str, number: object, shown: "Snapshot | None") -> str:
    """What to answer when *key* confirms *number*, which was an item of a menu before *shown*
    and is another element in it, or ``""``.

    A model that picked an item often sends Return on it too. The key would go to what has the
    focus by then, and in a form that sends it off (measured)."""
    if shown is None or number not in shown.menu_was or not confirms(key):
        return ""
    if any(rec.index == number for rec in _open_items(shown)):
        return ""
    return ITEM_WAS.format(key=key.strip())


def of_closed_list(key: str, rec: "ElementRec | None", shown: "Snapshot | None") -> str:
    """What to answer when *key* confirms *rec*, the item that a closed list of a page keeps in
    the tree, or ``""``.

    That item is on no screen and takes no key. The list has the focus after a pick, and there
    Return sends the form off (measured)."""
    if rec is None or shown is None or not is_menu_item(rec) or not confirms(key):
        return ""
    rows = _whole(shown)
    if rec not in rows or not _in_closed_list(rows, rows.index(rec)):
        return ""
    return LIST_CLOSED.format(key=key.strip())


def _shows_page(snap: Snapshot) -> bool:
    """Whether the walk has a page: its root is a web area, and on Windows a document."""
    return any(rec.short_role in ("webarea", "document") for rec in _whole(snap))


def _whole(snap: Snapshot) -> "tuple[ElementRec, ...]":
    return snap.walked or snap.elements


def same_at(
    before: Snapshot, after: Snapshot, points: "tuple[tuple[float, float], ...]", *, sure: bool
) -> bool:
    """Whether the window has at each of the screen *points* what it had *before*. *sure*, when
    the person did something there: the same rows hold the point, and the innermost says what it
    is, since a drawing is one row whatever it shows. Else the innermost row alone must be the
    same, and only one that says what it is by its words: a log goes on by itself. A name such as
    Remove says too little: what stands around it (:func:`_around`) must be the same too."""
    origin = before.window_bounds
    if origin is None or origin != after.window_bounds:
        return False

    def under(snap: Snapshot, x: float, y: float) -> "list[ElementRec]":
        at = (x - origin[0], y - origin[1])
        return [rec for rec in _whole(snap) if point_click.holds(rec.frame, at)]

    for x, y in points:
        was, now = under(before, x, y), under(after, x, y)
        if not sure:
            was, now = was[-1:], now[-1:]
        elif not (was and _says_what_it_is(was[-1])):
            return False
        if [_as_seen(rec, sure) for rec in was] != [_as_seen(rec, sure) for rec in now]:
            return False
        if was and _says_what_it_is(was[-1]):
            if _around(before, was[-1], sure) != _around(after, now[-1], sure):
                return False
    return True


def one_of_several(snap: Snapshot, rec: ElementRec) -> bool:
    """Whether *snap* has another row with the role and the name of *rec*."""
    return sum(_identity(one) == _identity(rec) for one in _whole(snap)) > 1


def same_control(rec: ElementRec, after: Snapshot) -> bool:
    """Whether *after* has *rec* at its number: a control of its role and name."""
    there = (one for one in _whole(after) if one.index == rec.index)
    return any(render.fingerprint(one) == render.fingerprint(rec) for one in there)


def same_rows(before: Snapshot, after: Snapshot) -> bool:
    """Whether the window has the rows it had *before*, in that order, so that each number names
    what it did: their roles, names, texts, numbers and states, and how deep each stands. Not
    where they are, since a scroll moves them all, and not which is selected or has the focus.
    Of a list read in part it must be the same part, as the driver finds a number in that one."""
    rows = [*map(_row, _whole(before))]
    return before.rows == after.rows and rows == [*map(_row, _whole(after))]


def _row(rec: ElementRec) -> "tuple[object, ...]":
    title, value = render.known_by(rec)
    holds = () if rec.short_role in _MOVES else (value, rec.number, rec.on, rec.mixed)
    return (rec.role, rec.subrole, rec.depth, title, *holds)


def _around(snap: Snapshot, rec: ElementRec, sure: bool) -> "list[tuple[object, ...]]":
    """What tells *rec* from another with its name: in the nearest thing that holds both, such
    as a list, what is beside it and not beside the other, when words are there that stand
    nowhere else, and what is nearer to it in the tree than the other, as the name of a card
    stands above its button; else all of it. The only one with its name is told, when *sure*, by the
    nearest thing with such words that it is in: the next entry can be in the place of this one.
    Else by nothing, as a clock beside it would make it another for good."""
    rows, name, depth = _whole(snap), _identity(rec), rec.depth
    said = Counter((_identity(one), one.value) for one in rows)

    def tells(one: ElementRec) -> bool:
        own = _identity(one)
        return bool(one.title or one.value) and own[2] != name[2] and said[own, one.value] == 1

    found: "list[ElementRec]" = []
    for start in range(next(n for n, one in enumerate(rows) if one is rec) - 1, -1, -1):
        if rows[start].depth >= depth:
            continue
        depth, inside = rows[start].depth, list(_below(rows, start))
        named = [n for n, one in enumerate(inside) if _identity(one) == name]
        at = next(n for n in named if inside[n] is rec)
        others = [n for n in named if n != at]
        if others:
            line = [one for one in inside if _beside(one, rec)]
            line = [one for one in line if not any(_beside(one, inside[n]) for n in others)]
            near = min(abs(n - at) for n in others)
            close = inside[max(0, at - near + 1) : at + near]
            found = [*line, *close] if any(map(tells, line)) else inside
            break
        if sure and not found and any(map(tells, inside)):
            found = inside
    return [(_identity(one), one.value, one.frame, one.on, one.mixed) for one in found]


def _beside(one: ElementRec, other: ElementRec) -> bool:
    """Whether the two are at one height on the screen."""
    if one.frame is None or other.frame is None:
        return False
    (_, top, _, high), (_, other_top, _, other_high) = one.frame, other.frame
    return max(top, other_top) < min(top + high, other_top + other_high)


def _as_seen(rec: ElementRec, words: bool) -> "tuple[object, ...]":
    """What a row is and where; a switch that was flipped is another. With *words*, and for one
    that says what it is, also its name and what it shows."""
    said = (_identity(rec), rec.value) if words or _says_what_it_is(rec) else ()
    state = (rec.on, rec.mixed, rec.enabled, rec.traits)
    return (rec.role, rec.subrole, rec.frame, *state, *said)


def _says_what_it_is(rec: ElementRec) -> bool:
    return bool(rec.title or rec.value) and rec.short_role in _SHOWS | _TOGGLES


def _plain(snap: Snapshot) -> Snapshot:
    """*snap* without the mark of a field on what a browser draws around its page. Chrome sets
    it on its whole window and on each group and button there, and not so in the page."""
    rows, page = list(_whole(snap)), -1
    if not any(rec.short_role == "webarea" for rec in rows):
        return snap
    for at, rec in enumerate(rows):
        if page < 0 or rec.depth <= page:
            page = rec.depth if rec.short_role == "webarea" else -1
        if page < 0 and TRAIT_EDITABLE in rec.traits:
            traits = tuple(one for one in rec.traits if one != TRAIT_EDITABLE)
            rows[at] = replace(rec, traits=traits)
    return replace(snap, walked=tuple(rows))


def _above(rows: "list[ElementRec]", at: int) -> "list[ElementRec]":
    """The rows that the one at *at* is inside of, nearest first."""
    found, depth = [], rows[at].depth
    for one in reversed(rows[:at]):
        if one.depth < depth:
            depth = one.depth
            found.append(one)
    return found


class Watch:
    """One action's window: as it was shown before, and what is waited for after it.

    *rec* is the control the action was on, ``None`` for a point. *waits* is False for an
    action whose outcome is there already, or shows in another window, and *presses* False for
    one that does not press *rec*: an arrow key goes on from it, a right click opens a menu.
    """

    def __init__(
        self,
        before: Snapshot,
        rec: "ElementRec | None",
        *,
        waits: bool,
        presses: bool = True,
    ) -> None:
        self.before, self.waits = _plain(before), waits
        own = (one for one in _whole(self.before) if rec is not None and one.index == rec.index)
        self.rec = next(own, rec)
        self._pressed = self.rec if presses else None
        #: The time ended in the last walk, so what the window came to is not known.
        self.cut = False
        self._ends = time.monotonic() + WAIT_SECS

    def settled(self, after: Snapshot, took: float) -> bool:
        """Whether *after*, a walk that took *took* seconds, is the one to show."""
        if not self.waits or time.monotonic() + POLL_SECS + took >= self._ends:
            return True
        if self._no_page(after):
            return False
        after = _plain(after)
        rec = self._pressed
        if rec is not None and is_menu_item(rec):
            # Looked for in the whole walk: the items of a combo box stand inside a field.
            there = any(_identity(one) == _identity(rec) for one in _open_items(after))
            return not there and not _cut_short(after)
        if rec is not None and state(rec):
            now = next(
                (b for a, b in _compared(self.before, after).pairs if a.index == rec.index), None
            )
            if now is None:
                # Gone, and not only one of several with its name.
                left = any(_identity(one) == _identity(rec) for one in _whole(after))
                return not left and not _cut_short(after)
            return state(now) not in ("", state(rec))
        if _marks(self.before) != _marks(after) or _selection(self.before, after):
            return True
        if _window(self.before, after) or _caret(self.before, after):
            return True
        return _moved(_compared(self.before, after).pairs)

    def _no_page(self, after: Snapshot) -> bool:
        """Whether the page of the window is not there. One that is loading comes back, so its
        rows are not gone."""
        return _shows_page(self.before) and not _shows_page(after)

    def unsure(self, after: Snapshot) -> bool:
        """Whether *after*, of which :meth:`words` says no difference, cannot say that nothing
        changed. A selection that is not there can be one that the app did not give, and what is
        different in a walk that was cut can come from the cut. A page that is off the screen is
        drawn late, so its tree can be from before."""
        if after.page_unseen or (self.before.selected_text and not after.selected_text):
            return True
        return _marks(self.before) != _marks(_plain(after))

    def unknown(self, after: Snapshot) -> bool:
        """Whether nothing can be said of the window, whatever is different in *after*."""
        return self.cut or self._no_page(after)

    def left(self) -> float:
        """How many seconds a walk that is made again may take."""
        return max(0.0, self._ends - time.monotonic())

    def words(self, after: Snapshot, listed: "frozenset[int] | None" = None) -> "tuple[bool, str]":
        """Whether *after* shows a difference, and the few words about it.

        Without one the words are the state a switch still has, or ``""``. A row that is not
        among the *listed* ones, which the reply shows, is named without its number, since the
        next call may not use that.
        """
        after = _plain(after)
        if listed is not None:
            rows = (r if r.index in listed else replace(r, index=_UNLISTED) for r in _whole(after))
            after = replace(after, walked=tuple(rows))
        found = _compared(self.before, after)
        # What a walk did not reach is not gone, nor new when the walk before did not.
        pairs = found.pairs
        new = [] if _cut_short(self.before) else found.new
        gone = [] if _cut_short(after) else found.gone
        own = [pair for pair in pairs if self.rec and pair[0].index == self.rec.index]
        said = [text for pair in own for text in _differences(*pair)]
        left = {_identity(one) for one in _whole(after)}
        if is_menu_item(self.rec) and self.rec is not None:
            left.add(_identity(self.rec))  # its menu closed, which is said
        if self.rec in gone and self.rec is not None and _identity(self.rec) not in left:
            said.append(f"{_who(self.rec, numbered=False)} is not there any more")
        said += _window(self.before, after)
        said += _menus(self.before, after) + _dialog(new, "opened") + _dialog(gone, "closed")
        said += [text for pair in pairs if pair not in own for text in _differences(*pair)]
        said += _rows(new, gone)
        said += ["some rows are different"] if found.too_many else []
        said += ["some rows are in another order"] if found.moved else []
        said += _selection(self.before, after)
        said += _focus(self.before, after, pairs)
        cut = _cut_short(self.before) or _cut_short(after)
        if not said and not cut and _picked(self.before) != _picked(after):
            said = [f"{'another' if _picked(after) else 'no'} entry is selected"]
        if not said and not cut and _typed(self.before) != _typed(after):
            said = ["a text inside a field changed"]
        said = said or _caret(self.before, after)
        if not said and _moved(pairs):
            said = ["what is shown moved to another place"]
        other = any(a.actions != b.actions for a, b in pairs)
        if not said and (other or (not cut and _marks(self.before) != _marks(after))):
            said = ["a small thing is different"]
        if not said:
            still = state(own[0][1]) if own else ""
            return False, f"{_who(own[0][1])} is still {still}" if still else ""
        rest = len(said) - MOST
        more = [f"and {rest} more"] if rest > 0 else []
        return True, "; ".join(said[:MOST] + more)


def _elements(snap: Snapshot) -> "list[ElementRec]":
    """Every record of the walk, the ones the reply had no room for too, but no password field
    and nothing inside a field: a web page has what was typed there as a text of its own, also
    in a password field that shows it for a moment. A check box in an editor stays, unnamed."""
    rows: list[ElementRec] = []
    inside, secret = -1, False
    for rec in _whole(snap):
        if 0 <= inside < rec.depth:
            if state(rec) and not secret:
                rows.append(replace(rec, title="", value="" if rec.on_state else rec.value))
            continue
        secret = rec.secure
        inside = rec.depth if rec.secure or _is_field(rec) else -1
        if not rec.secure:
            rows.append(rec)
    return rows


def _marks(snap: Snapshot) -> "tuple[object, ...]":
    """All that makes one walk another one than the last."""
    rows = [
        (
            _identity(rec),
            render.known_by(rec),
            state(rec),
            rec.enabled,
            rec.traits,
            rec.actions,
        )
        for rec in _elements(snap)
    ]
    focus = next((rec.index for rec in snap.elements if rec.focused), None)
    menus = _menu_count(snap)
    inside = _picked(snap), _typed(snap)
    return snap.window_title, rows, focus, menus, inside


def _typed(snap: Snapshot) -> "list[tuple[str, str]]":
    """The texts inside the fields, but no password field, by what tells them apart."""
    texts: list[tuple[str, str]] = []
    inside, secret = -1, False
    for rec in _whole(snap):
        if 0 <= inside < rec.depth:
            if not (secret or rec.secure):
                texts.append(render.known_by(rec))
            continue
        secret = rec.secure
        inside = rec.depth if secret or _is_field(rec) else -1
    return texts


def _picked(snap: Snapshot) -> "list[tuple[str, str]]":
    """The selected rows, those of a combo box too, by what tells them apart."""
    return [render.known_by(rec) for rec in _whole(snap) if TRAIT_SELECTED in rec.traits]


def _identity(rec: ElementRec) -> "tuple[str, str, str]":
    """What a row is matched by: its role and its name, for a text without one what it says."""
    title, value = render.known_by(rec)
    held = _has_text(rec) or (rec.short_role in _NO_FIELDS and not rec.described)
    return rec.role, rec.subrole, title or ("" if held else value)


class _Found(NamedTuple):
    """The rows of two walks: the same ones, the new ones and the gone ones."""

    pairs: "list[_Pair]"
    new: "list[ElementRec]"
    gone: "list[ElementRec]"
    #: So many rows lay between two differences that they were not compared: none is counted.
    too_many: bool = False
    #: Some of *pairs* stand in another order.
    moved: bool = False


def _compared(before: Snapshot, after: Snapshot) -> _Found:
    """Which rows of both walks are the same.

    Where as many rows of the same roles stand in the place of others, they are the same
    rows with another text: the display of a calculator, a Play button that says Pause.
    """
    old, now = _elements(before), _elements(after)
    was, is_now = [_identity(rec) for rec in old], [_identity(rec) for rec in now]
    head = next((i for i, (a, b) in enumerate(zip(was, is_now)) if a != b), None)
    head = min(len(was), len(is_now)) if head is None else head
    tail = 0
    while tail < min(len(was), len(is_now)) - head and was[-1 - tail] == is_now[-1 - tail]:
        tail += 1
    pairs = list(zip(old[:head], now[:head]))
    new: list[ElementRec] = []
    gone: list[ElementRec] = []
    old_end, now_end = len(old) - tail, len(now) - tail
    ends = list(zip(old[old_end:], now[now_end:]))
    if (old_end - head) * (now_end - head) > MAX_COMPARED:
        had, has = Counter(was), Counter(is_now)
        one = {key for key in had if had[key] == has[key] == 1}
        at = {_identity(rec): rec for rec in now}
        sure = [(rec, at[_identity(rec)]) for rec in old if _identity(rec) in one]
        return _Found(sure, new, gone, too_many=True)
    blocks = SequenceMatcher(None, was[head:old_end], is_now[head:now_end]).get_opcodes()
    for tag, a, a_end, b, b_end in blocks:
        ours, theirs = old[head + a : head + a_end], now[head + b : head + b_end]
        alike = [rec.role for rec in ours] == [rec.role for rec in theirs]
        if tag == "equal":
            pairs += zip(ours, theirs)
        elif tag == "replace" and alike:
            for a_row, b_row in zip(ours, theirs):
                if state(a_row) or state(b_row):
                    # A switch with another name is another switch, as on the next page.
                    gone.append(a_row)
                    new.append(b_row)
                else:
                    pairs.append((a_row, b_row))
        else:
            gone += ours
            new += theirs
    # A row whose name occurs once on both sides was moved, as by a sort.
    came, went = Counter(map(_identity, new)), Counter(map(_identity, gone))
    once = {key for key in came if came[key] == went.get(key) == 1}
    at = {_identity(rec): rec for rec in new}
    pairs += [(rec, at[_identity(rec)]) for rec in gone if _identity(rec) in once]
    new = [rec for rec in new if _identity(rec) not in once]
    gone = [rec for rec in gone if _identity(rec) not in once]
    # Of rows with one name it is not known which is which once rows came, went or moved.
    had, has = Counter(was), Counter(is_now)
    still = not (new or gone or once)
    clear = [
        (a, b)
        for a, b in pairs + ends
        if still or _identity(a) != _identity(b) or had[_identity(a)] == has[_identity(a)] == 1
    ]
    return _Found(clear, new, gone, moved=bool(once))


def _differences(was: ElementRec, now: ElementRec) -> "Iterator[str]":
    """What is said of one row that both walks have."""
    who = _who(now)
    if state(was) != state(now):
        if state(now) and not (now.short_role == "radiobutton" and now.on is False):
            yield f"{who} is {state(now)} now"  # of two radio buttons, the one that is on
    elif _has_text(now) or _has_text(was):
        (name, held), (name_now, holds) = render.known_by(was), render.known_by(now)
        if (name, held) != (name_now, holds):
            empty = name == name_now and _holds(was) and not _holds(now)
            # Of another name it is not known whether it is a label or what the field holds.
            what = who if held == holds else f"the text in {who}"
            yield f"{what} {'is empty now' if empty else 'changed'}"
    elif _label(was) != _label(now):
        yield f'{_who(now, named=False)} was "{_label(was)}" and is "{_label(now)}" now'
    elif not state(now) and render.known_by(was)[1] != render.known_by(now)[1]:
        shows = f'shows "{_cut(now.value)}"' if now.value else "shows nothing"
        yield f"{who} {shows if now.short_role in _SHOWS else 'has another value'} now"
    if was.enabled != now.enabled:
        yield f"{who} {'can be used' if now.enabled else 'is disabled'} now"
    writes = now.short_role not in _NO_FIELDS  # Chrome marks the tabs that are not open
    if writes and (TRAIT_EDITABLE in was.traits) != (TRAIT_EDITABLE in now.traits):
        yield f"{who} {'can' if TRAIT_EDITABLE in now.traits else 'can not'} be edited now"
    for trait in (TRAIT_SELECTED, TRAIT_EXPANDED):
        said = trait in (state(was), state(now))  # of an open tab it is the state
        if not said and (trait in was.traits) != (trait in now.traits):
            yield f"{who} is {'' if trait in now.traits else 'not '}{trait} now"


def _elsewhere(was: "_Rect | None", now: "_Rect | None") -> bool:
    """Whether a place is another one. One that was not given says nothing."""
    return was is not None and now is not None and was != now


def _moved(pairs: "list[_Pair]") -> bool:
    return any(_elsewhere(a.frame, b.frame) for a, b in pairs)


def _window(before: Snapshot, after: Snapshot) -> "list[str]":
    said = []
    if before.window_title != after.window_title and after.heading is not None:
        said.append(f'the window is "{_cut(after.heading[2])}" now')
    if _elsewhere(before.window_bounds, after.window_bounds):
        said.append("the window moved or has another size")
    return said


def _menu_count(snap: Snapshot) -> "tuple[int, bool]":
    """How many menus are in the whole walk, those inside a field too, and is there an item."""
    rows = _whole(snap)
    return sum(rec.short_role == "menu" for rec in rows), any(map(is_menu_item, rows))


def _fewer_menus(one: Snapshot, other: Snapshot) -> bool:
    """Whether *one* has fewer menus than *other*, by their items only where neither has one: a
    menu that is searched can be open and empty."""
    (here, items), (there, others) = _menu_count(one), _menu_count(other)
    return here < there if here or there else others and not items


def _is_open(snap: Snapshot) -> bool:
    """Whether a control says itself that its menu is open."""
    return any(rec.short_role in _CHOOSERS and TRAIT_EXPANDED in rec.traits for rec in _whole(snap))


def _menus(before: Snapshot, after: Snapshot) -> "list[str]":
    """That a menu opened or closed. An item alone is one only when the other walk has none: an
    open menu can be filtered, and a menu bar stays."""
    if _fewer_menus(before, after) and not _cut_short(before) and not _is_open(before):
        return ["a menu opened"]
    closed = _fewer_menus(after, before) and not _cut_short(after) and not _is_open(after)
    return ["a menu closed"] if closed else []


def _dialog(rows: "list[ElementRec]", word: str) -> "list[str]":
    for rec in rows:
        if rec.role in ("AXSheet", "dialog") or rec.subrole in DIALOG_SUBROLES:
            return [f"a dialog {word}" + (f': "{_cut(rec.title)}"' if rec.title else "")]
    return []


def _rows(new: "list[ElementRec]", gone: "list[ElementRec]") -> "list[str]":
    """New rows by the first text among them, and how many are gone."""
    came = [rec for rec in new if rec.short_role not in _MENU_ROLES]
    went = [rec for rec in gone if rec.short_role not in _MENU_ROLES]
    said = []
    if came:
        text = next((label for rec in came if (label := _label(rec))), "")
        said.append(f"{_count(came)} new" + (f', "{text}" first' if text else ""))
    if went:
        said.append(f"{_count(went)} gone")
    return said


def _count(rows: "list[ElementRec]") -> str:
    return "1 row is" if len(rows) == 1 else f"{len(rows)} rows are"


def _selection(before: Snapshot, after: Snapshot) -> "list[str]":
    """That the selected text is another one, without a word of it."""
    now = after.selected_text
    return ["the selected text changed"] if now and now != before.selected_text else []


def _caret(before: Snapshot, after: Snapshot) -> "list[str]":
    """That the caret, or a selection of the same words, is at another place in the text."""
    was, now = before.caret, after.caret
    if was is None or now is None or was == now:
        return []
    return ["the selection moved" if now[1] else "the caret moved"]


def _cut_short(snap: Snapshot) -> bool:
    """Whether the walk ended before the window did."""
    return snap.truncated or snap.depth_truncated


def _focus(before: Snapshot, after: Snapshot, pairs: "list[_Pair]") -> "list[str]":
    was, now = _focused(before), _focused(after)
    if now is None:
        return []
    if now.secure:
        same = was is not None and was.secure
        return [] if same else ["the focus is in a password field now"]
    if was is not None and any(a is was and b is now for a, b in pairs):
        return []
    return [f"the focus is on {_who(now)} now"]


def _focused(snap: Snapshot) -> "ElementRec | None":
    """What has the focus, or the field that it is inside of: a link there is its text."""
    rows = list(_whole(snap))
    at = next((n for n, rec in enumerate(rows) if rec.focused), None)
    if at is None:
        return None
    around = [rec for rec in _above(rows, at) if rec.secure or _is_field(rec)]
    return around[-1] if around else rows[at]


def _is_field(rec: ElementRec) -> bool:
    """Whether what *rec* holds may be what somebody typed."""
    if rec.short_role in _FIELDS:
        return True
    return TRAIT_EDITABLE in rec.traits and rec.short_role not in _NO_FIELDS | _MENU_ROLES


def _has_text(rec: ElementRec) -> bool:
    """Whether what *rec* holds is a person's text, a document that is only shown too."""
    return _is_field(rec) or rec.short_role in _TEXTS


def _label(rec: ElementRec) -> str:
    """What *rec* says in few words, never the state of a switch. A field says nothing: some
    apps name one by what somebody typed there."""
    if _has_text(rec):
        return ""
    says = rec.described or rec.short_role in _SHOWS
    return _cut(rec.title or (rec.value if says else ""))


def _who(rec: ElementRec, *, named: bool = True, numbered: bool = True) -> str:
    known = rec.title or rec.described or is_menu_item(rec)  # by its value too, in a page
    label = _label(rec) if named and known else ""
    index = f" {rec.index}" if numbered and rec.index != _UNLISTED else ""
    return f"{render._role(rec)}{index}" + (f' "{label}"' if label else "")


def _holds(rec: ElementRec) -> bool:
    """Whether the field *rec* has a text: an empty one can show its description as its value."""
    return bool(rec.value) and not rec.described


def _cut(text: str) -> str:
    """*text* to stand between double quotes: with one of its own, what follows it would read as
    words of the tool."""
    return render._clip(text, LABEL_LIMIT).replace('"', "'")


__all__ = [
    "WAITING_TOOLS",
    "WAIT_SECS",
    "Watch",
    "confirms",
    "drawn",
    "is_menu_item",
    "menu_closed",
    "menu_was",
    "of_closed_list",
    "picks",
    "state",
    "was_item",
]
