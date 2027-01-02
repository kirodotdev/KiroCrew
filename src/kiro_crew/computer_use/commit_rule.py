"""Whether a Computer Use call presses what sends, deletes, pays, signs in or the like.

Read by the one rule for it (``desktop_agent/items.py``): by the control's own name and kind,
and for Return by the field and the window it is pressed in. The control is the one the
call's number has in the session's live reading of the window, never the call's words. An app
can have several windows, and the call can meet any of them: one where it commits is enough.
A drag is a click where it starts, and deletes what it takes from a list to the Trash.
Pure: no reading, no wait, but for :func:`may_go_to`, which asks what is at a point, when the call
is judged and again right before it is sent. It alone tells of the Trash.

A click that names no control known here (a button with no name, a window that was not read) is
not told apart, and answers ``False``: who asks keeps the verdict it had. So does a point of which
neither the reading nor the system's hit test tells anything.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace
from itertools import chain, count, islice, takewhile
from typing import Any

from kiro_crew.computer_use import (
    card_control,
    enable_state,
)
from kiro_crew.computer_use import index as snapshot_index
from kiro_crew.computer_use import (
    line_breaks,
    point_click,
    policy,
    render,
    structured,
    what_changed,
)
from kiro_crew.computer_use.atspi_actions import ACTION_SHOWMENU
from kiro_crew.computer_use.backend import platform_id_for_current_os
from kiro_crew.computer_use.desktop_agent import items, never
from kiro_crew.computer_use.service import ComputerUseService, get_shared_service
from kiro_crew.computer_use.tools import (
    ARG_ACTION,
    ARG_APP,
    ARG_ELEMENT_INDEX,
    ARG_FROM_X,
    ARG_FROM_Y,
    ARG_KEY,
    ARG_MOUSE_BUTTON,
    ARG_TEXT,
    ARG_TO_X,
    ARG_TO_Y,
    ARG_X,
    ARG_Y,
)
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    MAX_ANCESTOR_PRESS_HOPS,
    MOUSE_BUTTON_RIGHT,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    UNLISTED_ACTIONS,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    AppRef,
    ElementRec,
    Snapshot,
)

_TOOLBARS = frozenset({"toolbar", "tool bar", "menubar", "menu bar"})
_PAGE = frozenset({"webarea"})
_WEB = frozenset({*_PAGE, "document"})  # what holds a page's links, on Windows too
#: What a part of a page that takes a press is judged as. By its own role its name is content, and a
#: long one can speak of an act without being one, as the name of a link can.
_PART = "AXLink"
#: What a click inside is never a press of. Its name is a title.
_FRAMES = frozenset({"window", "dialog", "sheet", "alert", "document", *_PAGE})
#: What takes a press by its kind.
_BUTTONS = frozenset({*items.PRESSED, "menu button"})
#: What takes a drag on it for itself, so that the entry it is in stays where it is.
_OWN_DRAG = _BUTTONS | frozenset(
    "switch choice combobox disclosuretriangle slider splitter scrollbar thumb spinner spinbutton "
    "incrementor".split()
)
#: What is dragged to the Trash, and what the Trash is: an entry of a list, or a link of a page.
_ENTRIES = frozenset({"item", "link"})
#: A cell of a table. Windows has one name for it and for its row.
_CELLS = frozenset({"cell", "dataitem"})
#: What an entry can be called by, beside its own name.
_SHOWN = frozenset({"item", "text", "static", "heading", "image", "img"})
#: The actions that open a menu, scroll or unfold. Every other one can operate the control.
_NO_PRESS = frozenset(
    name.casefold()
    for name in (
        *UNLISTED_ACTIONS,
        ACTION_SHOWMENU,
        WINDOWS_ACTION_EXPAND,
        WINDOWS_ACTION_COLLAPSE,
    )
)


def _around(records: tuple[ElementRec, ...], at: int) -> "Iterator[ElementRec]":
    """What *records*' element *at* is in, the nearest first."""
    depth = records[at].depth
    for rec in reversed(records[:at]):
        if rec.depth < depth:
            depth = rec.depth
            yield rec


def _at_point(rows: tuple[ElementRec, ...], here: "tuple[float, float]") -> list[int]:
    """The numbers of what *rows* have at the window-local point *here*, without what only holds
    another one there. What lies hidden below another control is among them."""
    under = [at for at, rec in enumerate(rows) if point_click.holds(rec.frame, here)]
    around = {rec.index for at in under for rec in _around(rows, at)}
    return [rows[at].index for at in under if rows[at].index not in around]


def _as_click(tool: str, args: Mapping[str, Any]) -> "tuple[str, Mapping[str, Any]]":
    """A drag as the click that a short one is, where it starts. Any other call as it is."""
    if tool != TOOL_DRAG:
        return tool, args
    return TOOL_CLICK, {ARG_X: args.get(ARG_FROM_X), ARG_Y: args.get(ARG_FROM_Y)}


def _entry(
    rows: tuple[ElementRec, ...], at: int, apart: frozenset[str] = _OWN_DRAG
) -> "ElementRec | None":
    """The nearest entry that *rows*' element *at* is or lies in: of a cell its row. ``None`` for
    what lies in none, or in one of the kinds *apart*, each a thing of its own."""
    found = None
    for rec in chain((rows[at],), _around(rows, at)):
        kind = items.kind_of(rec.short_role)
        found = rec if kind in _ENTRIES else found
        # By its kind a list to choose from is a field, as the name of a file is in Explorer.
        if (found or {kind, rec.short_role} & apart) and rec.short_role not in _CELLS:
            break
    return found


def _names(rows: tuple[ElementRec, ...], at: int) -> "list[str]":
    """What *rows*' entry *at* is called: its own name, and what the texts and the pictures in it
    say. Those of a button or of another entry in it are not its own, and of several cells none
    names their row."""
    inside = takewhile(lambda one: rows[one].depth > rows[at].depth, range(at + 1, len(rows)))
    shown = (one for one in inside if items.kind_of(rows[one].short_role) in _SHOWN)
    own = [one for one in shown if _entry(rows, one) is rows[at]]
    if sum(rows[one].short_role in _CELLS for one in own) > 1:
        own = []
    return [structured.name_of(rows[one]) for one in (at, *own)]


def _to_trash(
    rows: tuple[ElementRec, ...],
    start: "tuple[float, float]",
    end: "tuple[float, float]",
    hit: "point_click.PointHit | str",
) -> bool:
    """Whether a drag between these window-local points takes an entry, as a mail or a file is, to
    the Trash. A splitter, a text or the window itself is no entry, and one that has both points in
    it stays where it is. So does one whose name is being written at the start, where a drag marks
    the text: *hit*, what the hit test has there now, tells of that, or else the reading."""
    stays = None if isinstance(hit, str) else hit.writes
    # The hit test names a button in an entry before the entry. Where it names the entry, one that
    # was read there is gone.
    on_top = ElementRec(0, "" if isinstance(hit, str) else hit.role).short_role
    apart = frozenset() if items.kind_of(on_top) in _ENTRIES else _OWN_DRAG
    if stays is None:
        fields = (rec for rec in rows if rec.focused and rec.short_role in structured.FIELD_ROLES)
        stays = any(point_click.holds(rec.frame, start) for rec in fields)
    place = {rec.index: at for at, rec in enumerate(rows)}

    def entries(point: "tuple[float, float]", apart: frozenset[str]) -> "list[ElementRec]":
        # A button that came since the reading has a number below zero and is in no entry of it.
        found = (
            _entry(rows, place[one], apart if one >= 0 else _OWN_DRAG)
            for one in _at_point(rows, point)
        )
        return [rec for rec in found if rec]

    def table(rec: ElementRec) -> "ElementRec | None":
        """What holds *rec*, a cell of a table that gives its rows no element."""
        return next(_around(rows, place[rec.index]), None) if rec.short_role in _CELLS else None

    moved = [rec for rec in entries(start, apart) if not point_click.holds(rec.frame, end)]
    if stays or not moved:
        return False
    # From cell to cell of one table a drag marks them, but in a tree it moves the entry. What is let
    # go over a button goes to the entry that the button is in.
    marked = [one for one in map(table, moved) if one and not one.short_role.startswith("tree")]
    return any(
        never.is_trash(name)
        for rec in entries(end, frozenset())
        if rec not in moved and table(rec) not in marked
        for name in _names(rows, place[rec.index])
    )


def _typed_as_keys(args: Mapping[str, Any]) -> bool:
    """Whether a line break inside a typed text goes out as a key, which can count as Return: on
    Windows, and on a Mac into whatever has the focus. A Mac field with a number gets it as
    Option+Return or with its whole text, a Linux field as text."""
    platform = platform_id_for_current_os()
    if platform == PLATFORM_LINUX:
        return False
    return platform == PLATFORM_WINDOWS or args.get(ARG_ELEMENT_INDEX) is None


def _inside(records: tuple[ElementRec, ...], roles: frozenset[str]) -> set[int]:
    """The elements that are in one of these *roles*."""
    out: set[int] = set()
    top: "int | None" = None
    for rec in records:
        if top is not None and rec.depth > top:
            out.add(rec.index)
        else:
            top = rec.depth if rec.short_role in roles else None
    return out


def _lists_a_press(rec: ElementRec) -> bool:
    """Whether the reading says that *rec* takes a press. Each system has its own names for it."""
    if rec.role.startswith("AX"):
        return AX_PRESS_ACTION in rec.actions
    return any(name.casefold() not in _NO_PRESS for name in rec.actions)


def takes_it_itself(rec: ElementRec) -> bool:
    """Whether a click on *rec*, a Mac's, is a press of it alone: a button that lists the press.
    What is around one is not judged, and the driver presses nothing in its place."""
    return items.kind_of(rec.short_role) in _BUTTONS and AX_PRESS_ACTION in rec.actions


def _is_button(rec: ElementRec) -> bool:
    """Whether *rec* takes a press by its kind, although the reading lists none."""
    return items.kind_of(rec.short_role) in items.PRESSED


def _of_a_mac(records: tuple[ElementRec, ...]) -> bool:
    """Whether the window of *records* is a Mac's. For one that nobody read the system tells."""
    if not records:
        return platform_id_for_current_os() == PLATFORM_MACOS
    return records[0].role.startswith("AX")


def _judged(rec: ElementRec, at_point: bool) -> ElementRec:
    """*rec* by what tells what a press of it does. No text in it passes for a name, and a sentence
    beside a sign that only speaks of an act, as a "?" has one, tells no more than the sign. Nor does
    any text beside one for a click *at_point*: :func:`may_go_to` asks each that is there now.
    """
    if rec.beside_sign and (at_point or items.is_headline(rec.value)):
        # A sign that was its value is not kept, so "?" stands for it. With no name at all the press
        # would go by what is around the button.
        rec = replace(rec, title=rec.title or "?", value="", described=False)
    return replace(rec, title=card_control.own_title(rec))


def _is_frame(rec: ElementRec) -> bool:
    return rec.short_role in _FRAMES or rec.subrole in what_changed.DIALOG_SUBROLES


def _commits_in(snap: Snapshot, tool: str, args: Mapping[str, Any]) -> bool:
    """Whether the call commits something in this reading. The one judge of a call, both when the
    engine asks about it and when its turn comes."""
    tool, args = _as_click(tool, args)
    # The whole window, also what the reply had no room for.
    at_point = args.get(ARG_X) is not None
    records = tuple(_judged(rec, at_point) for rec in snap.walked or snap.elements)
    window = structured.export(replace(snap, elements=records, walked=()))
    if tool in (TOOL_CLICK, TOOL_PERFORM_ACTION) and args.get(ARG_ELEMENT_INDEX) is None:
        x, y, bounds = args.get(ARG_X), args.get(ARG_Y), snap.window_bounds
        if x is None or y is None or bounds is None:
            return False
        # The label of a button can lie deep in it, and at a point the button takes the press.
        here = _at_point(records, (x - bounds[0], y - bounds[1]))
        there = ({**args, ARG_ELEMENT_INDEX: one} for one in here)
        return any(_commits_on(records, window, tool, one, len(records)) for one in there)
    return _commits_on(records, window, tool, args, MAX_ANCESTOR_PRESS_HOPS)


def _commits_on(
    records: tuple[ElementRec, ...],
    window: structured.Window,
    tool: str,
    args: Mapping[str, Any],
    hops: int,
) -> bool:
    """The same for a number, or for what has the focus. *window* is the one of *records*, and a
    click goes on to *hops* of what is around its element."""
    number = args.get(ARG_ELEMENT_INDEX)
    clicks, key = tool in (TOOL_CLICK, TOOL_PERFORM_ACTION), str(args.get(ARG_KEY) or "")
    if items.has_logo_key(key) and platform_id_for_current_os() in (
        PLATFORM_LINUX,
        PLATFORM_WINDOWS,
    ):
        return False  # the system's own, but on a Mac the command key
    key = items.on_a_mac(key) if _of_a_mac(records) else key
    if items.commits_in_mail(window.bundle_id, key):
        return True
    meant = (
        n
        for n, rec in enumerate(records)
        if (rec.focused and not clicks if number is None else rec.index == number)
    )
    at = next(meant, None)
    # The name of the dialog it is in tells what an "OK" there agrees to.
    dialogs = () if at is None else _around(records, at)
    shown = items.of_window(window)
    shown += [items.Item(str(rec.index), "group", name=rec.title) for rec in dialogs if rec.title]

    def item_of(rec: ElementRec) -> "items.Item | None":
        rows = tuple(row for row in window.rows if row.index == rec.index)
        return next(iter(items.of_window(replace(window, rows=rows))), None)

    signs = {str(rec.index) for rec in records if rec.beside_sign}

    def commits_pressed(item: "items.Item | None") -> bool:
        if item and item.key in signs:  # by the text beside it, where that begins with the act
            return never.begins_with_an_act(item.name)
        # No other button agrees to what such a text says.
        others = [one for one in shown if item and one.key != item.key and one.key not in signs]
        return item is not None and items.waits_for_a_click(item, others, window.title)

    rec = None if at is None else records[at]
    item = None if rec is None else item_of(rec)
    # A page or a list that has the focus is known. A button with no name can be any, and a field
    # whose name can be its text can be one that sends.
    known = rec is not None and not rec.unread and (item is not None or not _is_button(rec))
    page = _inside(records, _PAGE)
    mac = rec is not None and rec.role.startswith("AX")
    if tool == TOOL_PERFORM_ACTION and item and item.types:
        # An action of a field ("AXConfirm", or "press" on Linux) can do what Return does there.
        clicks, key = False, "return"
    if clicks:
        if at is None or rec is None:
            return False
        # The Mac driver goes on to what is around an element that takes no press after all, and a
        # text's own action can press what it is in. A button that lists the press takes it itself.
        # The name of a window or a dialog is a title. In a page only what lists the press gets it,
        # but Chrome on a Mac lists none before the driver's first press, which makes it do so.
        alone = item is not None and item.kind in _BUTTONS and bool(rec.actions)
        alone = alone and (not mac or takes_it_itself(rec))
        outer = () if alone else islice(_around(records, at), hops)
        lists = {one.index for one in records if _lists_a_press(one)}

        def can_press(one: ElementRec) -> bool:
            if one.index in lists or one.index not in page or (mac and not lists & page):
                return True
            return _is_button(one)

        pressed = (one for one in (rec, *filter(can_press, outer)) if not _is_frame(one))
        return any(commits_pressed(item_of(one)) for one in pressed)
    chat = items.is_chat(window.bundle_id)
    if rec and tool == TOOL_PRESS_KEY and items.presses_focus(key) and not (item and item.types):
        kind = item.kind if item else items.kind_of(rec.short_role)
        if kind == "link" and items.is_space(key) and rec.index in _inside(records, _WEB):
            return False  # it scrolls the page
        if kind in _BUTTONS:  # also one with no name, as a click on it
            # On a Mac Return presses the window's own button, whichever has the focus. In a page
            # it presses the one focused, but on a closed list it sends the form. In a menu it
            # takes the item.
            own = mac and kind != "menu item"
            own = own and (rec.index not in page or kind == "menu button")
            if commits_pressed(item) or not (own and items.presses_default(key)):
                return commits_pressed(item)
            item, chat = None, False
    key = "return" if tool == TOOL_TYPE_TEXT else key
    bars = _inside(records, _TOOLBARS)
    # Return presses no button of a toolbar, but a text of several lines can have its Send there,
    # and a shortcut that sends reaches it. Only the Mac tells such a text from a field of one line.
    lines = item and item.types and (item.kind == "text area" or not mac)
    lines = lines or not items.presses_default(key)
    beside = [one for one in shown if int(one.key) not in bars or (lines and never.sends(one.name))]
    if known and items.presses_default(key):  # Return takes a button with a sign only for a Send
        beside = [
            one for one in beside if one.key not in signs or never.begins_with_a_sending(one.name)
        ]
    if tool == TOOL_TYPE_TEXT:  # what it writes before the line break can switch a button on
        beside = [replace(one, off=False) for one in beside]
    return items.key_waits(key, item, beside, window.title, chat=chat)


def _presses(tool: str, args: Mapping[str, Any]) -> bool:
    """Whether the call can press anything, whatever its control is. The right button only opens
    a menu."""
    if tool in (TOOL_CLICK, TOOL_DRAG):
        return args.get(ARG_MOUSE_BUTTON) != MOUSE_BUTTON_RIGHT
    if tool == TOOL_PERFORM_ACTION:
        return str(args.get(ARG_ACTION) or "").casefold() not in _NO_PRESS
    # One at an end of the text never counts as Return.
    text = line_breaks.typed(str(args.get(ARG_TEXT) or "")).strip()
    breaks = tool == TOOL_TYPE_TEXT and "\n" in text and _typed_as_keys(args)
    return tool == TOOL_PRESS_KEY or breaks


def _windows(session_key: str, args: Mapping[str, Any]) -> tuple[Snapshot, ...]:
    """The live readings of the windows that the call's app can mean."""
    cache = snapshot_index.get_shared_index()
    # A name only the platform's driver can read can mean any of them.
    for name in (str(args.get(ARG_APP) or ""), ""):
        read = tuple(filter(cache.live, cache.windows_named(name, session_key=session_key)))
        if read:
            return read
    return ()


def meant(
    snap: Snapshot, tool: str, args: Mapping[str, Any]
) -> "tuple[card_control.Control | None, card_control.Control | None]":
    """What has the call's number in *snap*, and for a key what has the focus: its number, and its
    identity by the rule that every action goes by right before it acts."""
    key, number = tool == TOOL_PRESS_KEY, args.get(ARG_ELEMENT_INDEX)
    records = snap.walked or snap.elements

    def known(found: "Iterator[ElementRec]") -> "card_control.Control | None":
        return next(((rec.index, render.fingerprint(rec)) for rec in found), None)

    return (
        known(rec for rec in records if rec.index == number),
        known(rec for rec in records if key and rec.focused),
    )


def judged(session_key: str, tool: str, args: Mapping[str, Any]) -> "card_control.Judged | None":
    """What :func:`commits` goes by for this call now, for who lets it through on its word, or
    ``None`` for a call that presses nothing. Asked before it, so that a window read in between
    counts as read since (:func:`passes_in`)."""
    if not _presses(tool, args):
        return None
    read = _windows(session_key, args)
    return card_control.Judged({card_control.reading_of(o): meant(o, tool, args) for o in read})


def passes_in(
    was: card_control.Judged,
    window: str,
    snap: "Snapshot | None",
    tool: str,
    args: Mapping[str, Any],
) -> bool:
    """Whether the press that was let through on *was* may run now that its turn has come and
    *snap* is the last reading of its *window*.

    Another call can have read the window since, as the reply to each press does. Then this one is
    judged again in that reading, and what has its number must be the same control. A key is not for
    that one alone: when the focus moved, as with a click in a field, it is judged there too, since
    an app can leave the focus where it is although the driver gives it to the key's element.
    """
    before = {key: control for (key, _walk), control in was.controls.items()}
    if snap is None:
        return window not in before
    if card_control.same_reading(was.controls, snap):
        return True
    (named, focused), (was_named, was_focused) = (
        meant(snap, tool, args),
        before.get(window, (None, None)),
    )
    if args.get(ARG_ELEMENT_INDEX) is not None and (named is None or named != was_named):
        return False
    if focused and focused != was_focused:
        if _commits_in(snap, tool, {**args, ARG_ELEMENT_INDEX: focused[0]}):
            return False
    return not _commits_in(snap, tool, args)


def _with_now(
    snap: Snapshot, here: "tuple[float, float]", role: str, texts: "list[str]"
) -> Snapshot:
    """*snap* with a control of *role* called by each of *texts* at the window-local point *here*,
    in what the reading has there, or in the window when it has nothing there."""
    rows = snap.walked or snap.elements
    free = count(min((0, *(rec.index for rec in rows))) - 1, -1)  # numbers that no element has
    inside = _at_point(rows, here)

    def called(depth: int) -> "list[ElementRec]":
        new = ElementRec(0, role, depth=depth, frame=(*here, 1, 1), actions=(AX_PRESS_ACTION,))
        return [replace(new, index=next(free), title=text) for text in texts]

    out = [] if inside else called(0)
    for rec in rows:
        out += [rec, *(called(rec.depth + 1) if rec.index in inside else ())]
    return replace(snap, elements=tuple(out), walked=())


def _with_texts_now(
    snap: Snapshot,
    known: tuple[ElementRec, ...],
    here: "tuple[float, float]",
    texts: tuple[str, ...],
) -> Snapshot:
    """*snap* with *texts*, which its controls *known* have at the window-local point *here* now,
    each as a text in them, since *snap* can have one behind a title, where no name is read. A Mac
    tells all that is written there, so with a new one, what *snap* has in them at that point is
    gone. Windows tells what a control says of itself, and no text in it."""
    rows = snap.walked or snap.elements
    mine = {rec.index for rec in known}
    there = {
        rec.index
        for at, rec in enumerate(rows)
        if _of_a_mac(rows)
        and point_click.holds(rec.frame, here)
        and not mine.isdisjoint(one.index for one in (rec, *_around(rows, at)))
    }
    had = {text for rec in rows if rec.index in there for text in (rec.title, rec.value)}
    gone = set() if had.issuperset(texts) else there
    new = ElementRec(min((0, *(rec.index for rec in rows))) - 1, "AXStaticText")
    out: "list[ElementRec]" = []
    for rec in rows:
        out.append(replace(rec, title="", value="") if rec.index in gone else rec)
        if rec.index in mine:
            out += [replace(new, title=text, depth=rec.depth + 1) for text in texts]
    return replace(snap, elements=tuple(out), walked=())


def may_go_to(
    svc: ComputerUseService,
    app: AppRef,
    point: "tuple[float, float]",
    snap: Snapshot,
    end: "tuple[float, float] | None" = None,
) -> bool:
    """Whether a press at the screen *point* may be sent with nobody asked, by what is under the
    point now: a click, single or double, or the start of a drag to *end*, which goes by what is at
    both, and by the reading where nothing tells. *snap* is the reading it is judged in.

    Only what is known to commit is held back: what is there by all that is written in it now, in
    the place that it has in the reading, so that a "Yes" in "Delete project" counts and one in
    "Update finished" does not; and by its number in the reading. With no answer, as always where
    there is no hit test, or with nothing written in it, nothing tells of an act.

    Another window on top is the driver's to refuse, right before each press.
    """
    if snap.window_bounds is None:
        return True
    left, top, *_size = snap.window_bounds
    here = (point[0] - left, point[1] - top)
    onto = "" if end is None else svc.point_target(app, end, origin=snap.window_bounds)
    hit = svc.point_target(app, point, origin=snap.window_bounds)
    if end is not None:
        there, rows, now = (end[0] - left, end[1] - top), snap.walked or snap.elements, snap
        for one, spot in ((onto, there), (hit, here)):
            if isinstance(one, str):
                continue
            # The reading tells more of a control that it has: the texts beside the point, which can
            # be its name, and the entry that it is in. One that it does not have is put in there.
            known = point_click.matches(rows, one)
            if not known and point_click.holds(one.frame, spot):
                now = _with_now(now, spot, one.role, [one.title])
                known = point_click.matches(now.elements, replace(one, frame=(*spot, 1, 1)))
            now = _with_texts_now(now, known, spot, one.texts)
        if _to_trash(now.walked or now.elements, here, there, hit):
            return False
    # A tab is around its page too, and a click on the page does not press it.
    if isinstance(hit, str) or hit.frame and not point_click.holds(hit.frame, here):
        return True
    role = hit.role if hit.role in svc.point_click_roles() else _PART
    texts = [text for text in dict.fromkeys((hit.title, *hit.texts)) if text]
    now = _with_now(snap, here, role, texts)
    known = point_click.matches(snap.walked or snap.elements, hit)
    at = {ARG_X: point[0], ARG_Y: point[1]}
    return not (
        _commits_in(now, TOOL_CLICK, at)
        or any(_commits_in(snap, TOOL_CLICK, {**at, ARG_ELEMENT_INDEX: rec.index}) for rec in known)
    )


def _may_look(app: AppRef) -> bool:
    """Whether *app* may be read now: Computer Use is on, and the operator's lists allow the app.
    Right before the press the dispatch has asked both, but nobody has when a call is judged."""
    state = enable_state.load_state()
    if not enable_state.is_enabled(state):
        return False
    lists, verify = enable_state.load_policy_config(state), get_shared_service().anchor_verifier()
    return policy.check_app(app, lists, verify_anchor=verify) is None


def commits(session_key: str, tool: str, args: Mapping[str, Any]) -> bool:
    """Whether *tool* with *args*, as validated, commits something for the person, by the reading
    or by what is at its point now: its own last check would stop it there again and again. Where
    that may not be looked at, the reading alone tells, and the call is refused when it comes.
    """
    if not _presses(tool, args):
        return False
    # Of a window that was not read the app's name is known, which can be one of a chat.
    not_read = AppRef(name="", pid=0, bundle_id=str(args.get(ARG_APP) or ""))
    read = _windows(session_key, args) or (Snapshot(app=not_read),)
    _tool, start = _as_click(tool, args)
    x, y = start.get(ARG_X), start.get(ARG_Y)
    at = None if x is None or y is None else (x, y)
    end = (args[ARG_TO_X], args[ARG_TO_Y]) if tool == TOOL_DRAG else None
    return any(
        _commits_in(snap, tool, args)
        or (
            at is not None
            and _may_look(snap.app)
            and not may_go_to(get_shared_service(), snap.app, at, snap, end)
        )
        for snap in read
    )


__all__ = ["commits", "judged", "may_go_to", "meant", "passes_in"]
