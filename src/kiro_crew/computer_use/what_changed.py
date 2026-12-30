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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from difflib import SequenceMatcher
from itertools import groupby, takewhile
from typing import NamedTuple

from kiro_crew.computer_use import point_click, render, tree_cut
from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.desktop_agent.items import (
    commits_in_mail,
    deletes,
    on_a_mac,
    sends_a_form,
)
from kiro_crew.computer_use.keymap import parse_spec
from kiro_crew.computer_use.types import (
    AX_PICK_ACTION,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    TAB_SUBROLE,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_TYPE_TEXT,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    WINDOWS_ACTION_SELECT,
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
#: The tools that press something, pull it or send it a key. The others write in it or scroll it.
_ACTS = WAITING_TOOLS | {TOOL_DRAG}
#: The tools whose keys go to the caret, or over what is selected there.
_TYPES = frozenset({TOOL_TYPE_TEXT, TOOL_PRESS_KEY})
#: How many things are said, and how much of a text is quoted.
MOST = 4
LABEL_LIMIT = 48
#: Rows that are compared one by one, as the product of both sides. Past it only that they
#: differ is said.
MAX_COMPARED = 250_000
#: How many rows behind a number the driver goes at most (:func:`rows_past`).
PAST = 40
#: How many rows from a box its name can stand (:func:`_ticked`).
BESIDE = 8
#: How to go on, for a refusal (:func:`read_all`).
READ_ALL = (
    " The window was not read to its end, so no key that can send or delete what stands there, as "
    "Return, goes out then, and what sends, deletes or pays, or has no name, is not pressed. Read "
    f"all of it with a larger max_tree_nodes, up to {MAX_TREE_NODES_LIMIT}, or max_tree_depth, up "
    f"to {MAX_TREE_DEPTH_LIMIT}, and press. If that ends short too, try again once they have "
    "stopped for a few seconds, or ask them to press it."
)

#: Compact roles of the three drivers.
_MENU_ITEM = "menuitem"
_MENU_ROLES = frozenset({"menu", _MENU_ITEM})
#: The controls whose press opens a menu.
MENU_BUTTONS = frozenset({"popupbutton", "menubutton"})
_CHOOSERS = MENU_BUTTONS | {"combobox"}
_TOGGLES = frozenset({"checkbox", "radiobutton", "togglebutton", "switch"})
#: What takes a press.
_BUTTONS = _TOGGLES | MENU_BUTTONS | {"button", "link", _MENU_ITEM}
#: What is pressed, or holds what is. Selected is a state of its own there, as of a tab.
_PRESSED = _BUTTONS | {"toolbar"}
#: Controls whose value may be written and is no text that somebody typed.
_NO_FIELDS = _TOGGLES | {"popupbutton", "menubutton", "slider", "incrementor", "scrollbar"}
#: What has another value after a scroll, or by itself, and is typed in by nobody.
_MOVES = frozenset({"scrollbar", "valueindicator", "progressindicator"})
_FIELDS = frozenset(
    {"textfield", "textarea", "combobox", "edit", "editbar", "autocomplete", "spinbutton"}
)
#: Known by their name alone, since they have rows that come and go.
_NAMED = tree_cut.LIST_ROLES | {"scrollarea", "webarea", "document"}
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
    before: Snapshot,
    after: Snapshot,
    points: "tuple[tuple[float, float], ...]",
    tool: str,
    *,
    sure: bool,
    theirs: bool = False,
) -> bool:
    """Whether the window has at each of the screen *points* what it had *before*, to a call of
    *tool*. *sure*, when something was done there since: the same rows hold the point, and the
    innermost says what it is, since a drawing is one row whatever it shows. Else the innermost row
    alone must be the same (:func:`_as_seen`). A name such as Remove says too little, and a button
    can have none, or what stands in a line of a list: what is around it (:func:`_around`), what it
    acts on (:func:`_acts_alike`) and the words that it goes by (:func:`_goes_by`) must be the same
    too, and when *sure* what :func:`still_told` asks. Of a window that was not read to its end each
    row has to be the same in any case (:func:`_resting`). *theirs*, once the person did something
    since: what is :func:`_by_all` is told by the same rows alone."""
    origin = before.window_bounds
    if origin is None or origin != after.window_bounds:
        return False

    part = _cut_short(before) or _cut_short(after)
    for point in points:
        was, now = _under(before, point), _under(after, point)
        if not sure:
            was, now = was[-1:], now[-1:]
        elif not (was and _says_what_it_is(was[-1])):
            return False
        if [_as_seen(rec, sure) for rec in was] != [_as_seen(rec, sure) for rec in now]:
            return False
        if was:
            mine, its = (before, was[-1]), (after, now[-1])
            if not (still_told if sure else _acts_alike)(*mine, *its, tool):
                return False
            if part and not sure and not same_rows(_resting(*mine), _resting(*its)):
                return False
            told = _says_what_it_is(was[-1]) or was[-1].short_role in _PRESSED or _listed(*mine)
            if (told and _around(*mine) != _around(*its)) or not _same_words(*mine, *its, tool):
                return False
            if theirs and not _same_ticks(*mine, after, tool):
                return False
            if theirs and _by_all(*mine):  # A scroll can bring another that reads alike.
                if was[-1].index != now[-1].index or not _all_as_it_was(*mine, *its):
                    return False
    return True


def _under(snap: Snapshot, point: "tuple[float, float]") -> "list[ElementRec]":
    """The rows of *snap* that hold the screen *point*, the innermost last."""
    left, top, *_ = snap.window_bounds or (0.0, 0.0)
    at = (point[0] - left, point[1] - top)
    return [rec for rec in _whole(snap) if point_click.holds(rec.frame, at)]


def around(rec: ElementRec, shown: "Snapshot | None") -> "list[ElementRec]":
    """*rec*, a row of *shown*, and what it stands in, nearest first, up to what takes a press. The
    label of a button takes none, and the driver goes on to what is around it."""
    own = shown and _numbered(shown, rec.index)
    found = [rec]
    for one in _levels(shown, own) if shown and own else ():
        if found[-1].short_role in _BUTTONS:
            break
        found.append(one)
    return found


def means_the_same(
    read: "Snapshot | None",
    newer: "Snapshot | None",
    rec: "ElementRec | None",
    points: "tuple[tuple[float, float], ...]",
    tool: str,
) -> bool:
    """Whether what a call of *tool* named in *read*, the control *rec* or the screen *points*, is
    the same in *newer*, a later reading, whoever did something since."""
    if read is None or newer is None:
        return False
    if rec is None:
        return bool(points) and same_at(read, newer, points, tool, sure=True)
    was, now = _numbered(read, rec.index), _numbered(newer, rec.index)
    if was is None or now is None:
        return False
    return still_told(read, was, newer, now, tool)


def still_meant(read: Snapshot, now: Snapshot, rec: ElementRec, tool: str, key: str = "") -> bool:
    """:func:`means_the_same` for *now*, the window once the person can have done something in it.
    The call is then for the words that it goes by too (:func:`_goes_by`): Return, and a Send, would
    send what they wrote there. What another call wrote for this one counts as theirs too, since no
    app says who wrote a text. And what is :func:`_by_all` is told by the same rows alone. So is
    what :func:`_sends` a form, which can show what was chosen for it as a mere text, as the name of
    a file. But not in an app behind, where a chat gets its messages and a song plays on for as long
    as they work beside it. A *key* that deletes takes what stands at the caret, so it is for that
    place: not for a field that they came to since, and not for one that they left, or that tells no
    caret any more, where it can stand anywhere by the time that the key gets there."""
    was, found = _numbered(read, rec.index), _numbered(now, rec.index)
    if was is None or found is None or not means_the_same(read, now, rec, (), tool):
        return False
    either = (read, now, found), (now, read, was)  # It came there since, or is not there now.
    if deletes(on_a_mac(key)) and any(_goes_over(*one, caret=True) for one in either):
        return False
    sends = now.in_front is not False and _sends(read, [was], tool, key)
    if (sends or _by_all(read, was, key)) and not _all_as_it_was(read, was, now, found):
        return False
    return _same_ticks(read, was, now, tool) and _same_words(read, was, now, found, tool)


def _by_all(snap: Snapshot, rec: ElementRec, key: str = "") -> bool:
    """Whether nothing less than all that the window has tells what a press of *rec*, a row of
    *snap*, is for, once the person did something in it: it is :func:`_hard`, or the label of a
    button that is, or *key* deletes, which takes what the app selected by then. A field is known by
    itself."""
    button = around(rec, snap)[-1]
    labels = button.short_role in _BUTTONS and _hard(button)
    return (_hard(rec) or labels or deletes(on_a_mac(key))) and not _is_written(rec)


def _sends(snap: Snapshot, own: "Sequence[ElementRec]", tool: str, key: str) -> bool:
    """Whether a call of *tool* on *own*, rows of *snap*, can send the form that they stand in: with
    a *key*, as Return, or as an action of a field, which can be its Return."""
    acts = tool == TOOL_PERFORM_ACTION and any(one.short_role in _FIELDS for one in own)
    key = on_a_mac(key)  # Delete has two names there.
    return acts or sends_a_form(key) or commits_in_mail(snap.app.bundle_id, key)


def read_all(
    rec: "ElementRec | None",
    points: "tuple[tuple[float, float], ...]",
    tool: str,
    key: str,
    read: "Snapshot | None",
) -> str:
    """:data:`READ_ALL` when *read*, the reading that the call was made from or one since, ended
    before the window did, or would not show one row more (:func:`_is_full`), and the call goes by
    all that is in it, since what they wrote or selected can stand where no read got to: on its
    *rec* or at *points* it is for what is :func:`_by_all`, or it :func:`_sends` the form, or *key*
    is a Delete that is for no field. Else nothing."""
    if read is None or not (_cut_short(read) or _is_full(read)):
        return ""
    own = [rec] if rec else [one for point in points for one in _under(read, point)[-1:]]
    every = _sends(read, own, tool, key) or any(_by_all(read, one, key) for one in own)
    return READ_ALL if every else ""


def _all_as_it_was(before: Snapshot, was: ElementRec, after: Snapshot, now: ElementRec) -> bool:
    """Whether all that the window has is as *before*, as it counts for *was*. Nobody can tell it
    of a window that was not read to its end: what they wrote can stand there."""
    part = _cut_short(before) or _cut_short(after)
    return not part and same_rows(_for(before, was), _for(after, now))


def _goes_by(snap: Snapshot, rec: ElementRec, tool: str) -> "list[ElementRec]":
    """The fields whose words a call of *tool* on *rec*, a row of *snap*, goes by, each with the
    rows that its text can stand in (:func:`_inside`). What is written in a field goes by its own,
    and a click or a drag in one by none. What deletes, sends, pays or the like by its name, or has
    none, a key, and an action of a field can go by any of the window: a Send stands far from its
    draft, and Return in one field of a form sends them all, and what was chosen in it
    (:func:`_is_choice`)."""
    field = _is_written(rec)
    if field and tool not in (TOOL_PRESS_KEY, TOOL_PERFORM_ACTION):
        fields = [] if tool in _ACTS else [rec]
    else:
        sends = field or tool in _TYPES
        every = _whole(snap) if sends or _by_all(snap, rec) else ()
        fields = [one for one in every if _is_field(one) or (sends and _is_choice(one))]
    return [one for field in fields for one in (field, *_inside(snap, field))]


def _is_choice(rec: ElementRec) -> bool:
    """Whether *rec* holds what was chosen in a form: a radio button, a switch, a number that is
    stepped, as one of a page, or a pop-up that shows it. Of a box :func:`_same_ticks` tells more. A
    tab is no part of a form, and what it says goes on by itself, as a slider can."""
    if rec.toggles:
        return (rec.subrole or rec.short_role) not in ("checkbox", TAB_SUBROLE)
    return rec.short_role == "incrementor" or (rec.short_role == "popupbutton" and bool(rec.value))


def _inside(snap: Snapshot, field: ElementRec) -> "Iterator[ElementRec]":
    """The rows inside of *field*, of *snap*, when it is a text box without a text of its own: an
    editor can have it there. What else has the mark of a field can be a browser's whole window."""
    rows = _whole(snap)
    if field.short_role in _FIELDS and not _holds(field):
        yield from _below(rows, next(at for at, one in enumerate(rows) if one is field))


def _same_words(
    before: Snapshot, was: ElementRec, after: Snapshot, now: ElementRec, tool: str
) -> bool:
    """Whether what a call of *tool* on *was*, *now* in *after*, goes by says the same. What is off
    can have come in by itself: it counts only without a name, which can stand beside it."""
    mine, its = (
        [
            (render.known_by(one)[1], one.number) if _is_field(one) else _row(one)
            for one in _goes_by(snap, rec, tool)
            if one.on is not False or not one.title
        ]
        for snap, rec in ((before, was), (after, now))
    )
    return mine == its


def _same_ticks(before: Snapshot, was: ElementRec, after: Snapshot, tool: str) -> bool:
    """Whether a call that can be for all that is ticked, as a press of a Download, or Return in a
    field of a form, finds the same boxes ticked as *before*: a row that is selected does not say
    which of its boxes is. What turns itself is pressed for itself, and a text is for its field."""
    if tool not in _ACTS or was.toggles or not _on_a_choice(before, was, tool):
        return True
    return _ticked(before) == _ticked(after)


def acts_on_a_choice(snap: Snapshot, rec: "ElementRec | None", tool: str) -> bool:
    """Whether a call of *tool*, on the control *rec* of *snap* or on a point of it, acts on what is
    selected, or goes over it."""
    if rec is None:
        return tool in _ACTS | _TYPES
    own = _numbered(snap, rec.index)
    return own is not None and _on_a_choice(snap, own, tool)


def chose_another(
    before: Snapshot,
    now: "Snapshot | None",
    rec: "ElementRec | None",
    tool: str = "",
    key: str = "",
) -> "bool | None":
    """Whether what is selected *now*, read alone (``ComputerUseBackend.chosen``), can be another
    thing than *before*: another text, or one in another field, other rows of the list that it was
    read of, or more than that reading has. Where a row stands counts, since one that moved can be
    another that reads alike. A walk of the window says more. ``None`` when it does not tell, and
    the driver, which goes on behind *rec* (:func:`still_numbered`), does not get there: to a box
    that can be ticked, to what is in a list that was not read, or to what the call of *tool* goes
    by (:func:`_goes_by`), or any row for what is :func:`_by_all`. For a point, without a *rec*, the
    window is walked anyway. A *key* that deletes is for the place of the caret too, and the field
    that it is in (:func:`_caret_moved`)."""
    (text, rows), walk = _chosen(before), _whole(before)
    lists: "set[_Rect | None]" = set()
    if now is not None:
        lists = {one.frame for one in _whole(now) if one.short_role in tree_cut.LIST_ROLES}
        text_now, rows_now = _chosen(now)
        if now.truncated or text != text_now or rows_now != {r for r in rows if r[-1] in lists}:
            return True
    if deletes(on_a_mac(key)) and _caret_moved(before, now):
        return True
    if rec is None:
        return False
    # Another can have come in right behind the last row that the driver gets to.
    far, own = rec.index + rows_past(before, rec, key) - 1, _numbered(before, rec.index)
    named, within = _named_at(walk), _lists(walk)
    beyond = [at for at, one in enumerate(walk) if one.index > far]
    unread = [at for at in beyond if walk[within[at]].frame not in lists]
    more = any(at in named or within[at] != at or walk[at].short_role == "row" for at in unread)
    told_by = (walk if _by_all(before, own, key) else _goes_by(before, own, tool)) if own else ()
    named_by = (one.index + BESIDE for one in _all_boxes(before))
    past = any(at > far for at in (*named_by, *(one.index for one in told_by)))
    return None if more or past else False


def _caret_moved(before: Snapshot, now: "Snapshot | None") -> bool:
    """Whether the caret can stand at another place *now* than *before*: of the text, or in another
    field, by its role and place, since the next one can have a caret at the same place of its own
    text. One that is not read any more can stand anywhere."""
    if now is None:
        return before.caret is not None
    then, there = (one and (one.role, one.frame) for one in (_focused(before), _focused(now)))
    if then is None and there not in {(one.role, one.frame) for one in _whole(before)}:
        there = None  # The reading ended ahead of that field, or does not show it.
    return now.caret != before.caret or (before.caret is not None and there != then)


def _chosen(snap: Snapshot) -> "tuple[object, set[tuple[object, ...]]]":
    """The text that is selected, with its place and that of its field, and the rows that the app
    names as selected, each with its place and that of its list."""
    rows, text = _whole(snap), _marked(snap)
    field = next((one for one in rows if text and one.focused), None)
    place = field and (field.role, field.frame)
    within = _lists(rows)
    return (text, place), {
        (_says(rows, at), rows[at].frame, rows[within[at]].frame) for at in _named_at(rows)
    }


def _lists(rows: "tuple[ElementRec, ...]") -> "list[int]":
    """For each of *rows* which of them is the list that it is in: itself when it is in none."""
    found: "list[int]" = []
    above: "list[int]" = []
    for at, one in enumerate(rows):
        while above and rows[above[-1]].depth >= one.depth:
            above.pop()
        found.append(above[-1] if above else at)
        if one.short_role in tree_cut.LIST_ROLES:
            above.append(at)
    return found


def _numbered(snap: Snapshot, number: int) -> "ElementRec | None":
    return next((rec for rec in _whole(snap) if rec.index == number), None)


def rows_past(before: Snapshot, rec: ElementRec, key: str = "") -> int:
    """How many rows behind *rec*, a row of *before*, tell whether its number is still its own. As
    many as there are to the nearest other one with its name, since the name of a line can stand
    behind its button too. :data:`PAST` at most, for the only one, since another can have come in,
    and for what is :func:`_by_all`."""
    if _by_all(before, rec, key):
        return PAST
    name = _identity(rec)
    away = (abs(one.index - rec.index) for one in _whole(before) if _identity(one) == name)
    return min([PAST, *(rows for rows in away if rows)])


def still_numbered(
    before: Snapshot, rec: ElementRec, met: "Sequence[ElementRec]", tool: str, key: str = ""
) -> bool:
    """Whether the number that *rec* had in *before* is still its own, by the rows that the driver
    *met* on its way there and :func:`rows_past` it: for a window that was not looked at again
    though the person can have changed it. It is :func:`still_meant`, with the rows behind those as
    they were: a window that ends ahead of them has less than it had. So each row that was met has
    to be the same for one of several with its name, and for any of a window that was not read to
    its end (:func:`_resting`)."""
    rows, last = _whole(before), rec.index + rows_past(before, rec, key)
    read = replace(before, selected_text="", caret=None, in_front=False)
    seen = (*map(_as_read, rows, met), *met[len(rows) :], *rows[last + 1 :])
    now = replace(read, walked=seen)
    if _cut_short(before):
        read, now = _resting(read, rec), _resting(now, rec)
    return still_meant(read, now, rec, tool, key)


def _resting(snap: Snapshot, rec: ElementRec) -> Snapshot:
    """*snap*, a window that was not read to its end, as its rows count for *rec* when they did
    something and nothing says that it was in this app: without what goes on by itself
    (:func:`_rest_for`), since a song that plays would keep its Pause back for as long as they work
    in another app. A field, what is inside of it, and a choice do not go on (:func:`_goes_by`), and
    *rec* itself is what it says. And a time can be all that tells one of several with one name from
    the next, so for these each word counts."""
    rows, rest = _whole(snap), _rest_for(rec)
    if sum(_identity(one) == _identity(rec) for one in rows) > 1:
        return snap
    kept = {rec.index, *(one.index for one in _goes_by(snap, rec, TOOL_PRESS_KEY))}
    quiet = (one if one.index in kept else rest(one) for one in rows)
    return replace(snap, walked=tuple(quiet))


def _as_read(was: ElementRec, one: ElementRec) -> ElementRec:
    """*one*, a row that the driver met where *was* stood, as the reading has it if it says the
    same: a text that no reply shows is kept there by its keys alone."""
    if was.identity is None or was.identity != render.known_by(one):
        return one
    return replace(one, title=was.title, value=was.value, identity=was.identity)


def still_told(
    before: Snapshot, was: ElementRec, after: Snapshot, now: ElementRec, tool: str
) -> bool:
    """Whether *now* in *after* is surely what a call of *tool* named in *before*, *was*, and acts
    on the same (:func:`_acts_alike`). It has the role and the name of it, and the window has the
    same rows. With other rows it has to be the only one with them in both, since a new first line
    brings a second Remove, which has the number and the place of the one there was. And the words
    nearest to it have to be the same, since the line of the only one can have given way to another
    (:func:`_around`). What is written in is held to them only in a list, else known by its name.

    When one of the two readings ended before the window did, another with its name can stand where
    that did not get to, and has its number once the entry ahead of it is gone. No row says for sure
    whose it is, so each that was read has to be the same. A scroll harms none.

    One rule, whoever changed the window and wherever they are: the person, another call of the
    agent, or an app behind by itself. Once the person did something, :func:`_by_all` asks more."""
    if _identity(was) != _identity(now) or not _acts_alike(before, was, after, now, tool):
        return False
    if _cut_short(before) or _cut_short(after):
        return tool == TOOL_SCROLL or same_rows(before, after)
    if same_rows(_for(before, was), _for(after, now)):
        return True
    if not only_one(was, before, after):
        return False
    if was.short_role in _NAMED:
        return True
    if was.short_role in _FIELDS or tool not in _ACTS:  # It is written in.
        if not _listed(before, was):
            return True
    return _words(before, was) == _words(after, now)


def _words(snap: Snapshot, rec: ElementRec) -> "list[object]":
    """What the words beside *rec* say, wherever they are (:func:`_around`), without what a field
    holds itself."""
    own = _empty(rec) if rec.short_role in _FIELDS else rec
    rows = tuple(own if one is rec else one for one in _whole(snap))
    return [row for row, _ in _around(replace(snap, walked=rows), own)]


def _for(snap: Snapshot, rec: ElementRec) -> Snapshot:
    """*snap* with the rows as they count for *rec*, one of them. A press turns a switch or a box
    alone, so for one of these what the others are at is left out: three of them can be turned."""
    if not rec.toggles:
        return snap
    rows = (
        replace(one, on=None, mixed=False, number=None) if one.toggles and one is not rec else one
        for one in _whole(snap)
    )
    return replace(snap, walked=tuple(rows))


def only_one(rec: ElementRec, *snaps: Snapshot) -> bool:
    """Whether each of *snaps* has one row at most with the role and the name of *rec*. A walk that
    ended before the window did can have left out another."""
    name = _identity(rec)
    return not any(
        _cut_short(snap) or sum(_identity(one) == name for one in _whole(snap)) > 1
        for snap in snaps
    )


def _acts_alike(
    before: Snapshot, was: ElementRec, after: Snapshot, now: ElementRec, tool: str
) -> bool:
    """Whether a call of *tool* on *was*, *now* in *after*, acts on the same as before. A key, a
    text or a drag that is for no field can be for all that are ticked. And keys for a text that
    was selected go to the caret once it is not. What went over it left another text there."""
    if _on_a_choice(before, was, tool) and not _same_choice(before, was, after, now):
        return False
    boxes = tool in (*_TYPES, TOOL_DRAG) and not _is_written(was)
    if boxes and _ticked(before) != _ticked(after):
        return False
    gone = _row(was) == _row(now) and _goes_over(after, before, was)
    return tool not in _TYPES or not (gone or _goes_over(before, after, now))


def _ticked(snap: Snapshot) -> "list[object]":
    """Which of the boxes of the window are ticked: each by its place among them, and by the names
    up to the next one on both sides (:data:`BESIDE`), since a box can have its name beside it, and
    they can have sorted them."""
    rows, boxes = _whole(snap), {one.index for one in _all_boxes(snap)}
    at = [n for n, one in enumerate(rows) if one.index in boxes]
    found: "list[object]" = []
    for n, (last, own, then) in enumerate(zip([-1, *at], at, [*at[1:], len(rows)])):
        if rows[own].on:
            near = rows[max(last + 1, own - BESIDE) : min(then, own + BESIDE + 1)]
            found.append((n, [_identity(_at_rest(one)) for one in near]))
    return found


def _all_boxes(snap: Snapshot) -> "list[ElementRec]":
    """The boxes that can tick something, also in a list without rows (:func:`_boxes`)."""
    return [one for one in _whole(snap) if one.short_role == "checkbox" and not one.subrole]


def _on_a_choice(snap: Snapshot, rec: ElementRec, tool: str) -> bool:
    """Whether *tool* on *rec* acts on what is open or selected: a key, a drag, what is written,
    since the next contact has a field of the same name, an action of a field, which can be its
    Return, and a press of a button, of an item of a menu, in a toolbar, or of a text that deletes,
    sends or the like by its name, since an app can draw its buttons itself. To scroll, to click in
    a field and to select a row itself do not."""
    if tool not in (TOOL_CLICK, TOOL_PERFORM_ACTION):
        return tool != TOOL_SCROLL
    if rec.short_role in _FIELDS:
        return tool != TOOL_CLICK
    named = bool(rec.title or rec.value) and _hard(rec)
    return named or any(one.short_role in _PRESSED for one in (rec, *_levels(snap, rec)))


def _same_choice(before: Snapshot, was: ElementRec, after: Snapshot, now: ElementRec) -> bool:
    """Whether a call on *was*, *now* in *after*, acts on the same as before: what it stands in has
    the same titles, and the same rows are selected (:func:`_rest_for`), and for what is no field
    the same text in the same field. A box is not for the rows that other boxes tick
    (:func:`_for`). A title that one of the two walks did not read tells nothing, and neither does a
    text that the later one did not."""
    rest = _rest_for(was)
    levels = zip(*(map(rest, _levels(*one)[::-1]) for one in ((before, was), (after, now))))
    for titles in ([render.known_by(one)[0] for one in pair] for pair in levels):
        if all(titles) and titles[0] != titles[1]:
            return False
    if _selected(_for(before, was), rest) != _selected(_for(after, now), rest):
        return False
    if was.short_role in _FIELDS:
        return True  # A text in another one stays as it is, and its own has _goes_over.
    text, now_text = before.selected_text, after.selected_text
    # A caret alone selects nothing, wherever it is.
    spans = [at if at is None or at[1] else (0, 0) for at in (before.caret, after.caret)]
    if None not in spans and spans[0] != spans[1]:
        return False
    if now_text and text != now_text and (text or None in spans):
        return False  # Without a text before, the same place says that it was not read.
    fields = [one and (_identity(one), one.index) for one in map(_focused, (before, after))]
    return fields[0] == fields[1] or not (_marked(before) and _marked(after))


def _marked(snap: Snapshot) -> "tuple[object, ...]":
    """The text that is selected, and where: nothing for a caret alone."""
    span = snap.caret if snap.caret and snap.caret[1] else None
    return (snap.selected_text, span) if snap.selected_text or span else ()


def _goes_over(before: Snapshot, after: Snapshot, now: ElementRec, *, caret: bool = False) -> bool:
    """Whether keys for *now*, a row of *after*, would go over a text that is selected there and
    was not *before*, or was not read, or with *caret* to another place of the text. What is
    selected in another field, or in another window of the app, stays."""
    has, had = _focused(after), _focused(before)
    there, then = (
        (snap.selected_text, snap.caret, one and one.index)
        for snap, one in ((after, has), (before, had))
    )
    if there == then or not (after.selected_text or (after.caret and (caret or after.caret[1]))):
        return False
    if has is None:
        return after.caret is not None  # known only of a focus in this window
    return has is now or has in _levels(after, now) or now in _levels(after, has)


def _selected(
    snap: Snapshot, rest: "Callable[[ElementRec], ElementRec]"
) -> "set[tuple[object, int]]":
    """The rows that are selected, each by what it and what is in it say with *rest*, and by which
    it is of those that read alike."""
    rows, alike = tuple(map(rest, _whole(snap))), Counter[object]()
    chosen = _selected_at(rows)
    roles = {rows[at].role for at in chosen}
    found: "set[tuple[object, int]]" = set()
    for at, rec in enumerate(rows):
        if rec.role not in roles:
            continue
        says = _says(rows, at)
        alike[says] += 1
        if at in chosen:
            found.add((says, alike[says]))
    return found


def _selected_at(rows: "tuple[ElementRec, ...]") -> "set[int]":
    """Which of *rows* are selected: a page ticks a box on its row instead."""
    ticked = {at for at in range(len(rows)) if any(one.on for one in _boxes(rows, at))}
    return _named_at(rows) | ticked


def _named_at(rows: "tuple[ElementRec, ...]") -> "set[int]":
    """Which of *rows* the app names as selected."""
    pairs = enumerate(rows)
    return {n for n, r in pairs if TRAIT_SELECTED in r.traits and r.short_role not in _PRESSED}


def _boxes(rows: "tuple[ElementRec, ...]", at: int) -> "Iterator[ElementRec]":
    """The boxes that tick the one of *rows* at *at*, if it is a row. A switch's state says nothing
    of it."""
    inside = _below(rows, at) if rows[at].short_role == "row" else ()
    return (one for one in inside if one.short_role == "checkbox" and not one.subrole)


def _says(rows: "tuple[ElementRec, ...]", at: int) -> "tuple[object, ...]":
    """What the row at *at* and what is in it say."""
    return tuple(
        (one.role, *render.known_by(one)[: 1 if one.toggles else 2], one.toggles or one.number)
        for one in (rows[at], *_below(rows, at))
    )


def same_rows(before: Snapshot, after: Snapshot) -> bool:
    """Whether the window has the rows it had *before*, in that order, so that each number names
    what it did: their roles, names, texts, numbers and states, and how deep each stands. Not
    where they are, since a scroll moves them all, and not which is selected or has the focus.
    Of a list read in part it must be the same part, as the driver finds a number in that one."""
    rows = [*map(_row, _whole(before))]
    return before.rows == after.rows and rows == [*map(_row, _whole(after))]


def _row(rec: ElementRec) -> "tuple[object, ...]":
    """What a row is and says, for a number and for a point."""
    title, value = render.known_by(rec)
    holds = () if rec.short_role in _MOVES else (value, rec.number, rec.on, rec.mixed)
    return (rec.role, rec.subrole, rec.depth, title, *holds)


def _around(snap: Snapshot, rec: ElementRec) -> "list[tuple[object, ...]]":
    """What tells *rec* from another with its name: in the nearest thing that holds both, such
    as a list, what is beside it and not beside the other, when words are there that stand
    nowhere else, and what is nearer to it in the tree than the other, as the name of a card
    stands above its button; else all of it. The only one with its name is told by the nearest thing
    with such words that it is in, since the next entry can be in the place of this one: in a list
    by all of its line, the outermost, since a cell of it can say the same in each. With no such
    words it is told by all that the window has. Each counts as :func:`_rest_for` has it."""
    rows, name, depth = _whole(_for(snap, rec)), _identity(rec), rec.depth
    said = Counter((_identity(one), one.value) for one in rows)

    def tells(one: ElementRec) -> bool:
        own = _identity(one)
        return bool(one.title or one.value) and own[2] != name[2] and said[own, one.value] == 1

    found: "list[ElementRec]" = []
    within = found  # what is in the level before
    for start in range(next(n for n, one in enumerate(rows) if one is rec) - 1, -1, -1):
        if rows[start].depth >= depth:
            continue
        role, depth = rows[start].short_role, rows[start].depth
        inside = list(_below(rows, start))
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
        own = [rows[start], *inside]  # A line, or a cell, can have its name on itself.
        inside = own if role in tree_cut.SELECTABLE_ROLES else inside
        if found and role in ("row", "list"):  # A line is a row, or what is right in a list.
            found = inside if role == "row" else within
        elif not found and any(map(tells, inside)):
            found = inside
        within = own
    else:
        found = [*map(_rest_for(rec), found or within[1:] or [rec])]
    return [(_row(one), one.frame) for one in found]


def _rest_for(rec: ElementRec) -> "Callable[[ElementRec], ElementRec]":
    """How another row counts for *rec*: without what goes on by itself (:func:`_at_rest`), which
    would make *rec* another one for good. For one that is :func:`_hard` each word counts."""
    return (lambda one: one) if _hard(rec) else _at_rest


def _hard(rec: ElementRec) -> bool:
    """Whether *rec* deletes, sends, pays or the like by its name, or has none: a sign alone, as an
    arrow, says no more."""
    label = rec.value if rec.iconic else rec.title or rec.value
    named = any(map(str.isalnum, label))
    return not named or never.names_hard_act(label) or never.commits(label)


def _at_rest(rec: ElementRec) -> ElementRec:
    """*rec* without a time, a percentage, and where a slider stands. Any other number can be all
    that tells an entry from the next: "Invoice 12"."""
    if rec.short_role == "slider":
        return _empty(rec)
    said = rec.title + rec.value
    if rec.identity or not (":" in said or "%" in said):
        return rec  # The first is not shown, and known by its keys alone.
    return replace(rec, title=_timeless(rec.title), value=_timeless(rec.value))


def _empty(rec: ElementRec) -> ElementRec:
    """*rec* without what it holds."""
    return replace(rec, value="", number=None, identity=None)


def _timeless(text: str) -> str:
    """*text* with one sign for each time and each percentage in it, "45 %" and "%45" too."""

    def goes_on(run: str) -> bool:
        run = run.strip(":.,")
        parts = [run.strip("%")[:1]] if "%" in run else run.split(":")
        return not run.isdigit() and all(map(str.isdigit, parts))

    text = "%".join(map(str.rstrip, text.split("%")))
    runs = ("".join(run) for _, run in groupby(text, lambda c: c.isdigit() or c in ":.,%"))
    return "".join("%" if goes_on(run) else run for run in runs)


def _beside(one: ElementRec, other: ElementRec) -> bool:
    """Whether the two are at one height on the screen."""
    if one.frame is None or other.frame is None:
        return False
    (_, top, _, high), (_, other_top, _, other_high) = one.frame, other.frame
    return max(top, other_top) < min(top + high, other_top + other_high)


def _as_seen(rec: ElementRec, words: bool) -> "tuple[object, ...]":
    """What a row is and where; a switch that was flipped is another. With *words*, and for one
    that says what it is, also its name and what it shows. Any other has its name alone, as a card,
    and the window and a page have none: that, and what a log shows, goes on by itself."""
    said: "tuple[object, ...]" = ()
    if words or _says_what_it_is(rec):
        said = _row(rec)
    elif rec.depth and rec.short_role not in _NAMED:
        said = render.known_by(_at_rest(rec))[:1]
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


def _listed(snap: Snapshot, rec: ElementRec) -> bool:
    """Whether *rec*, a row of *snap*, stands in a list."""
    return any(one.short_role in tree_cut.LIST_ROLES for one in _levels(snap, rec))


def _levels(snap: Snapshot, rec: ElementRec) -> "list[ElementRec]":
    """What *rec*, a row of *snap*, stands in, nearest first."""
    rows = list(_whole(snap))
    return _above(rows, next(at for at, one in enumerate(rows) if one is rec))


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
    in a password field that shows it for a moment. A check box in an editor stays, and on
    Windows an entry in the open list of a combo box, both unnamed."""
    rows: list[ElementRec] = []
    inside, secret = -1, False
    for rec in _whole(snap):
        if 0 <= inside < rec.depth:
            if (state(rec) or _is_windows_entry(rec)) and not secret:
                says = rec.value if state(rec) and not rec.on_state else ""
                rows.append(replace(rec, title="", value=says))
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


def _is_full(snap: Snapshot) -> bool:
    """Whether a walk like this one would not show one row more: it has as many as it may have, or
    goes as deep as it may."""
    most, rows = snap.walk_budget, _whole(snap)
    deepest = max((one.depth for one in rows), default=0)
    return most is not None and (len(rows) >= most.max_nodes or deepest >= most.max_depth)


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


def _is_windows_entry(rec: ElementRec) -> bool:
    """Whether *rec* is an entry to pick from a list, on Windows: Linux has the role in small
    letters. Windows has those of a combo box in the tree only while its list is open."""
    return rec.role == "ListItem" and WINDOWS_ACTION_SELECT in rec.actions


def _is_written(rec: ElementRec) -> bool:
    """Whether *rec* is a field that a call writes in. What is pressed is none, whatever mark it
    has: Chrome gives that of a field to each button around its page."""
    return _is_field(rec) and rec.short_role not in _PRESSED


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
