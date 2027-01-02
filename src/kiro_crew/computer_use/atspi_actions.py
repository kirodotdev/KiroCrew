"""Writes to one AT-SPI element: named actions, text, numbers, focus and scrolling.

Every function here acts on an element the caller has just re-read with
:func:`live_check`, which refuses an element that is gone, has changed since the
snapshot the model saw, or is secure when the call writes. Each write is read back
through the same accessible where AT-SPI allows it, and the readback, not the
application's ``True``, is what the caller reports.

Rules that hold in every call here:

- **An action is chosen by name, never by position.** A ladder lists the names that
  mean one gesture, and the first the element advertises is the one sent. Position 0
  is never pressed because it is first: Chromium puts ``clickAncestor`` there.
- **Nothing is re-sent.** A write that is not answered in time may still happen, so
  it raises :data:`ERR_WRITE_UNCONFIRMED` and the caller must re-read before trying
  again. A refused write raises the refusal; nothing falls back to another route.
- **Firefox and web pages get the time to show a write.** Any other app changes the
  control before it answers, so the first read after the answer is final. Firefox and a page
  of Chromium answer first, and the tree follows with the next frame. A control there
  (``late``, from :func:`shows_late`) is read again for up to :data:`READBACK_SETTLE_SECS`,
  and one that still reads as before is no proof that nothing was written.
- **Typing that removed a selection says so.** Once :func:`insert_text` has removed
  a selection to type over it, every failure after that (refused, unanswered, a
  dropped bus, uncounted, none, short or miscounted) names the removed text
  (:data:`ERR_SELECTION_REMOVED`), never a refusal that reads as if the field did
  not change.
- **A secure element is never written.** :func:`live_check` with ``for_write`` refuses
  it with :data:`~kiro_crew.computer_use.types.REFUSAL_SECURE_TARGET`.
- **A focus grab changes no text.** :func:`grab_focus` puts back a selection the grab
  made or changed, and refuses before any key or text when it cannot.

Every call takes the caller's deadline and is bounded by
:data:`~kiro_crew.computer_use.atspi_tree.CALL_TIMEOUT_SECS` inside it.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from kiro_crew.computer_use.atspi_tree import (
    CALL_TIMEOUT_SECS,
    IFACE_ACTION,
    IFACE_COMPONENT,
    IFACE_EDITABLE_TEXT,
    IFACE_TEXT,
    IFACE_VALUE,
    ROLE_DOCUMENT_WEB,
    ROLE_SCROLL_BAR,
    STATE_EDITABLE,
    STATE_ENABLED,
    STATE_EXPANDABLE,
    STATE_EXPANDED,
    STATE_FOCUSED,
    STATE_HORIZONTAL,
    STATE_READ_ONLY,
    STATE_SENSITIVE,
    STATE_VERTICAL,
    AtspiAppUnresponsive,
    AtspiClient,
    AtspiElementGone,
    Node,
    Ref,
    WalkRefs,
)
from kiro_crew.computer_use.disabled_target import ERR_TARGET_DISABLED
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    REFUSAL_SECURE_TARGET,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    SURFACE_WEB,
    ComputerUseError,
)
from kiro_crew.dbus_client import DBusConnectionLost, DBusError, DBusRemoteError, DBusTimeout
from kiro_crew.dbus_wire import Variant

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

ACTION_PRESS = "press"
ACTION_TOGGLE = "toggle"
ACTION_SELECT = "select"
ACTION_EXPAND = "expand"
ACTION_COLLAPSE = "collapse"
ACTION_SHOWMENU = "showmenu"
#: What ``computer_perform_action`` accepts on Linux, in the order it is advertised.
LINUX_ACTIONS: tuple[str, ...] = (
    ACTION_PRESS,
    ACTION_TOGGLE,
    ACTION_SELECT,
    ACTION_EXPAND,
    ACTION_COLLAPSE,
    ACTION_SHOWMENU,
)

#: AT-SPI action names that mean "activate this control", most specific first. The last three
#: are how a browser names the press of a check box, a radio button and a switch.
PRESS_LADDER: tuple[str, ...] = (
    *("click", "press", "activate", "jump", "toggle", "open", "select"),
    *("check", "uncheck", "cycle"),
)
#: AT-SPI action names that open a context menu. A right click is this gesture and
#: never falls back to a press.
MENU_LADDER: tuple[str, ...] = (
    "showcontextmenu",
    "showmenu",
    "show menu",
    "menu",
    "contextmenu",
    "context menu",
)
EXPAND_NAMES: tuple[str, ...] = ("expand", "expand or contract")
COLLAPSE_NAMES: tuple[str, ...] = ("collapse", "expand or contract")
#: Actions Chromium puts on nearly every node. They say nothing about the node, so
#: they are never advertised, though a right click may still use one.
GENERIC_ACTIONS: frozenset[str] = frozenset({"clickancestor", "showcontextmenu", "dodefault"})

_LADDERS: dict[str, tuple[str, ...]] = {
    ACTION_PRESS: PRESS_LADDER,
    ACTION_TOGGLE: ("toggle",),
    ACTION_SELECT: ("select",),
    ACTION_EXPAND: EXPAND_NAMES,
    ACTION_COLLAPSE: COLLAPSE_NAMES,
    ACTION_SHOWMENU: MENU_LADDER,
}

#: The toolkits that say READ_ONLY beside ENABLED and SENSITIVE of a control that is on, so
#: that READ_ONLY without the two does not explain why they are missing.
READ_ONLY_BESIDE: frozenset[str] = frozenset({"gecko", "gtk", "qt"})

# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

#: How long a grabbed focus may take to show as FOCUSED, and the longest pause between two reads.
FOCUS_SETTLE_SECS = 0.6
FOCUS_POLL_SECS = 0.05
#: How long a field of a late tree is left alone once its window got the keyboard from another
#: one. Text that the page selects then shows in the tree after 18 to 44 ms in Firefox and
#: after 2 to 10 ms in Chromium, on a page of 3,000 rows too.
KEYBOARD_SETTLE_SECS = 0.1
#: One page of a scroll bar, as a share of its range. AT-SPI does not say how much of
#: the range is visible, so a page is a fixed share of it.
SCROLL_PAGE_FRACTION = 0.1
#: Bounds on the search for a scroll bar under the addressed element.
SCROLL_SEARCH_DEPTH = 6
SCROLL_SEARCH_CHILDREN = 60
SCROLL_SEARCH_NODES = 300
#: The most named scroll actions one call sends.
MAX_NAMED_SCROLLS = 10
#: Toolkits whose tree follows a write with their next frame, by lowercased name. An app that did
#: not give its name may be one of them.
LATE_TOOLKITS = frozenset({"gecko", ""})
#: How long such an app is asked again for a write that it accepted, and how often. Firefox shows
#: one within 17 ms, and within 350 ms in a page of 3,000 rows. A page whose script runs for longer
#: shows it afterwards, which no call waits for.
READBACK_SETTLE_SECS = 0.5
READBACK_POLL_SECS = 0.005
#: A readback within this of the old value counts as unchanged.
_VALUE_EPSILON = 1e-9
#: How much longer than the requested text a readback may be and still be read.
_READBACK_SLACK = 16
#: The same where a write can show late, and where the text from before it is compared as well.
#: Firefox gives this much in 2 ms, and a D-Bus message holds five times as much.
_LATE_READBACK_SLACK = 1 << 16
#: The error name a reply of the wrong shape is reported under.
_UNEXPECTED_REPLY = "local.UnexpectedReply"

_T = TypeVar("_T")

# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

ERR_ELEMENT_GONE = (
    "element {index} is no longer in {app}'s tree. Call computer_get_state to re-read it"
)
ERR_ELEMENT_CHANGED = (
    "element {index} in {app} changed since the last read. Call computer_get_state to re-read it"
)
ERR_ACTION_REFUSED = "{verb} on element {index} in {app} was refused by the application"
ERR_TEXT_REFUSED = "{app} refused the text for element {index}"
ERR_OUT_OF_RANGE = "element {index} in {app} accepts values from {low:g} to {high:g}"
ERR_NOT_FINITE = "element {index} in {app} takes a finite number"
ERR_WRITE_UNCONFIRMED = (
    "{app} did not answer within {secs:.0f} seconds, so the {verb} may or may not have "
    "happened. Check with computer_get_state before retrying"
)
ERR_TEXT_LENGTH_UNREAD = (
    "element {index} in {app} did not report how much text it holds or what in it is "
    "selected, so nothing was typed"
)
ERR_TEXT_UNITS_UNKNOWN = (
    "Kiro Crew does not know how {app}'s toolkit counts characters, so this text was not "
    "typed into element {index}"
)
ERR_FOCUS_SELECTED_TEXT = (
    "element {index} in {app} selected its text when it was given keyboard focus, and its "
    "caret and selection could not be put back, so nothing more was sent: a key or typed "
    "text would have replaced that text. Check it with computer_get_state, or use "
    "computer_set_value, which needs no focus"
)
ERR_FOCUS_MARKS_UNREAD = (
    "element {index} in {app} did not report where its caret is and what in it is "
    "selected, so Kiro Crew could not check that taking keyboard focus left its text as "
    "it was, and nothing more was sent"
)

ERR_NOT_TYPED = (
    "{app} accepted the text for element {index} but the field did not change, so nothing "
    "was typed"
)
ERR_PARTIAL = (
    "only {inserted} of {expected} characters reached element {index} in {app}; the field "
    "may hold a partial value. Read it with computer_get_state before retrying"
)
ERR_COUNT_MISMATCH = (
    "element {index} in {app} changed by {delta:+d} character(s) where {expected} were typed, "
    "so it holds something other than the typed text. Read it with computer_get_state "
    "before retrying"
)
#: Typing over a selection removes it first, so the field has lost it whatever follows.
#: The removed text is not put back: a second write could land on top of one the app
#: makes in the meantime.
ERR_SELECTION_REMOVED = (
    "{app} removed the {removed} selected character(s) of element {index} to type over "
    "them, and then {outcome}. That text is gone from the field; read the field with "
    "computer_get_state before retrying"
)
REMOVED_THEN_REFUSED = "refused the text"
REMOVED_THEN_UNCONFIRMED = "did not confirm the text, so it may or may not have gone in"
REMOVED_THEN_UNCOUNTED = "accepted the text, but how much of it went in could not be read"
REMOVED_THEN_NONE = "took none of the {expected} typed character(s)"
REMOVED_THEN_SHORT = "took only {inserted} of the {expected} typed character(s)"
REMOVED_THEN_MISMATCH = (
    "changed its length by {delta:+d} character(s) where typing {expected} over the "
    "selection would change it by {want:+d}"
)

VERB_TYPING = "typing"
VERB_TEXT_CHANGE = "text change"
VERB_VALUE_CHANGE = "value change"
VERB_SCROLL = "scroll"

VIA_SCROLL_BAR = "scroll bar"

_EDGES = {SCROLL_UP: "top", SCROLL_DOWN: "bottom", SCROLL_LEFT: "left", SCROLL_RIGHT: "right"}


@dataclass(frozen=True)
class InsertResult:
    """How many characters reached the field, in the toolkit's units, and how many were sent.

    ``removed`` is how many characters of a selection ``DeleteText`` took out first,
    so a result with ``removed`` set changed the field even when nothing went in.
    ``unseen`` is an accepted text that did not show in time: it may be in the field all the
    same.
    """

    inserted: int
    expected: int
    removed: int = 0
    unseen: bool = False


@dataclass(frozen=True)
class ScrollResult:
    """Whether a scroll moved, through which route, and which edge stopped it.

    ``readback`` is what a scroll bar read back after its write, a ``READBACK_*`` code,
    and empty for a named action, which reads nothing back. ``web`` is whether a
    ``document web`` lies on the path from the element down to the scroll bar it wrote.
    """

    moved: bool
    via: str
    edge: str
    readback: str = ""
    web: bool = False


@dataclass(frozen=True)
class _TextMarks:
    """Where a text element's caret is and what in it is selected, as AT-SPI reports it.

    ``caret`` is negative where the toolkit reports none, as Gecko does for a field
    that does not hold focus. ``selected`` is the first selection, start first, and
    ``None`` when nothing is selected; ``more`` says a second one exists.
    """

    caret: int
    selected: tuple[int, int] | None
    more: bool

    def kept_in(self, now: _TextMarks) -> bool:
        """Whether *now* still holds these marks; a caret that was not reported is not compared."""
        same_caret = self.caret < 0 or now.caret == self.caret
        return same_caret and (now.selected, now.more) == (self.selected, self.more)

    def reselected_in(self, now: _TextMarks) -> bool:
        """Whether *now* selects differently, or moved the caret end of a selection.

        A caret that moved with nothing selected before or after replaces no text: it
        is what a terminal's cursor or a log that grows at its caret does between two
        reads, and setting it back would put it before the text that arrived since.
        """
        if (now.selected, now.more) != (self.selected, self.more):
            return True
        return self.selected is not None and self.caret >= 0 and now.caret != self.caret


# ---------------------------------------------------------------------------
# What an element offers
# ---------------------------------------------------------------------------


def ladder_for(action: str, node: Node) -> tuple[str, ...]:
    """The AT-SPI names ``node`` advertises for one vocabulary item, in ladder order.

    Empty when the element does not offer it. Expanding needs EXPANDABLE without
    EXPANDED, and collapsing needs EXPANDED, so a toggle-style name is never sent the
    wrong way.
    """
    ladder = _LADDERS.get(action)
    if ladder is None:
        return ()
    if action == ACTION_EXPAND and (
        STATE_EXPANDABLE not in node.states or STATE_EXPANDED in node.states
    ):
        return ()
    if action == ACTION_COLLAPSE and STATE_EXPANDED not in node.states:
        return ()
    offered = set(node.action_names)
    return tuple(name for name in ladder if name in offered)


def vocabulary(node: Node) -> tuple[str, ...]:
    """The :data:`LINUX_ACTIONS` ``node`` offers through a name that is not generic."""
    return tuple(
        action
        for action in LINUX_ACTIONS
        if any(name not in GENERIC_ACTIONS for name in ladder_for(action, node))
    )


# ---------------------------------------------------------------------------
# Re-checking an element
# ---------------------------------------------------------------------------


def live_check(
    client: AtspiClient,
    refs: WalkRefs,
    index: int,
    *,
    app_label: str,
    for_write: bool,
    deadline: float,
) -> tuple[Ref, Node]:
    """Re-read element ``index`` and refuse it when it is not the one the model saw.

    Refused when the index is out of range or the element is gone, when its role
    number or name differs from the snapshot, and, when ``for_write``, when it is
    secure. A role change is how a field that turned into a password entry shows.
    """
    if index < 0 or index >= len(refs.refs):
        raise ComputerUseError(ERR_ELEMENT_GONE.format(index=index, app=app_label))
    ref = refs.refs[index]
    try:
        node = client.read_node(ref, toolkit=refs.toolkit, deadline=deadline)
    except AtspiElementGone:
        raise ComputerUseError(ERR_ELEMENT_GONE.format(index=index, app=app_label)) from None
    if node.role != refs.roles[index] or node.name != refs.names[index]:
        raise ComputerUseError(ERR_ELEMENT_CHANGED.format(index=index, app=app_label))
    if for_write and node.secure:
        raise ComputerUseError(
            REFUSAL_SECURE_TARGET.format(index=index, app=app_label, subrole=node.secure_reason)
        )
    return ref, node


# ---------------------------------------------------------------------------
# Actions and focus
# ---------------------------------------------------------------------------


def _unconfirmed(app_label: str, verb: str) -> ComputerUseError:
    return ComputerUseError(
        ERR_WRITE_UNCONFIRMED.format(app=app_label, secs=CALL_TIMEOUT_SECS, verb=verb)
    )


def says_disabled(states: frozenset[int], toolkit: tuple[str, str]) -> bool:
    """Whether an element says that it is disabled (:mod:`disabled_target`).

    AT-SPI has no word for it: such an element says neither ENABLED nor SENSITIVE. An empty
    set was not read, which is no evidence, and READ_ONLY in place of the two is none either:
    Chromium says it, and neither of them, of a control that works.
    """
    if not states or not states.isdisjoint((STATE_ENABLED, STATE_SENSITIVE)):
        return False
    return STATE_READ_ONLY not in states or toolkit[0].strip().lower() in READ_ONLY_BESIDE


def refuse_disabled(
    node: Node, *, toolkit: tuple[str, str], verb: str, index: int, app_label: str
) -> None:
    """Refuse when ``node`` says that it is disabled.

    GTK 3 and Firefox answer True to a press that such a control ignores.
    """
    if says_disabled(node.states, toolkit):
        raise ComputerUseError(
            ERR_TARGET_DISABLED.format(
                action=f"the {verb}", target=f"element {index}", app=app_label
            )
        )


def do_ladder(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    ladder: Sequence[str],
    *,
    toolkit: tuple[str, str],
    verb: str,
    index: int,
    app_label: str,
    deadline: float,
) -> str | None:
    """``DoAction`` the first ``ladder`` name ``node`` advertises; return that name.

    ``None`` when the element advertises none of them, and then nothing is sent. Only a
    context menu is asked for on a disabled control: Chromium opens it there too.
    """
    for name in ladder:
        if name not in node.action_names:
            continue
        if name not in MENU_LADDER:
            refuse_disabled(node, toolkit=toolkit, verb=verb, index=index, app_label=app_label)
        position = node.action_names.index(name)
        try:
            reply = client.call(ref, IFACE_ACTION, "DoAction", "i", (position,), deadline=deadline)
        except DBusTimeout:
            raise _unconfirmed(app_label, verb) from None
        except DBusRemoteError:
            raise ComputerUseError(
                ERR_ACTION_REFUSED.format(verb=verb, index=index, app=app_label)
            ) from None
        if reply != (True,):
            raise ComputerUseError(ERR_ACTION_REFUSED.format(verb=verb, index=index, app=app_label))
        return name
    return None


def grab_focus(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    *,
    toolkit: tuple[str, str],
    index: int,
    app_label: str,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    refuse_secure: bool = False,
    late: bool = False,
    take_keyboard: Callable[[], bool] | None = None,
) -> bool:
    """``Component.GrabFocus``, then wait up to :data:`FOCUS_SETTLE_SECS` for FOCUSED.

    True only once a fresh read shows the element FOCUSED; the application's own
    answer to ``GrabFocus`` is not evidence. With ``refuse_secure``, a read that shows
    the element secure is a failure, so keys meant for a plain field never follow a
    field that turned into a password entry. A ``GrabFocus`` that times out raises,
    because focus may still move.

    A grab leaves a text element's selection as it was. A GTK entry selects all its
    text on every ``GrabFocus`` while ``gtk-entry-select-on-focus`` is on, its
    default, even when it already has focus or its window does not, and the next key
    or text would replace all of it. So where ``node`` has Text, its caret and
    selection are read before the grab and again once the wait for FOCUSED ends,
    whether or not it showed; a selection the grab changed, as one does in a page that
    selects a field's text on focus, is put back (:func:`_put_back`) with its caret and
    read again (:func:`_read_back`), and one still there raises
    :data:`ERR_FOCUS_SELECTED_TEXT`. Where that can take a wait, one more read has to show
    the focus after it: a page that took it away meanwhile and gives it back would select
    the text again. Marks that cannot be read raise
    :data:`ERR_FOCUS_MARKS_UNREAD`, before the grab when they are the first ones. A
    selection the user or the model made is kept, so typing still replaces it, and an
    element that vanished or turned secure is not written.

    *take_keyboard* gives the window the keyboard and says whether it was elsewhere just before.
    It runs once the first marks are read, because a page that selects a field's text on focus
    does so again when its window gets the keyboard. Where a tree is *late* (:func:`shows_late`)
    the page does so in its own time too, so the wait for FOCUSED then begins with a pause. Only
    an editable element has text that a key can replace.
    """
    kept = (
        _marks_or_refuse(client, ref, index=index, app_label=app_label, deadline=deadline)
        if IFACE_TEXT in node.interfaces
        else None
    )
    came = take_keyboard is not None and take_keyboard()
    try:
        client.call(ref, IFACE_COMPONENT, "GrabFocus", deadline=deadline)
    except DBusRemoteError:
        return False
    if came and late and kept is not None and STATE_EDITABLE in node.states:
        sleep(KEYBOARD_SETTLE_SECS)

    def shown(wait: float) -> Node | None:
        return _focus_shows(
            client,
            ref,
            toolkit=toolkit,
            deadline=deadline,
            wait=wait,
            late=late,
            clock=clock,
            sleep=sleep,
            refuse_secure=refuse_secure,
        )

    last = shown(FOCUS_SETTLE_SECS)
    if kept is not None and last is not None and not last.secure:
        put_back = _keep_marks(
            client,
            ref,
            kept,
            index=index,
            app_label=app_label,
            deadline=deadline,
            late=late,
            sleep=sleep,
        )
        if put_back and late:
            last = shown(0.0)
    if last is None or (refuse_secure and last.secure):
        return False
    return STATE_FOCUSED in last.states


def _focus_shows(
    client: AtspiClient,
    ref: Ref,
    *,
    toolkit: tuple[str, str],
    deadline: float,
    wait: float,
    late: bool,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    refuse_secure: bool,
) -> Node | None:
    """Read ``ref`` until it shows FOCUSED, for at most ``wait`` seconds and at least once.

    The last read, or ``None`` when the element is gone. With ``refuse_secure`` a read
    that shows it secure ends the wait.

    GTK 3 shows it 2 to 7 ms after the grab, so the first pauses are short. Not where a tree is
    *late*: a page that selects a field's text on focus shows that a moment after the focus, and
    the caret that is read next has to have it.
    """
    settle = min(deadline, clock() + wait)
    pause = FOCUS_POLL_SECS if late else READBACK_POLL_SECS
    while True:
        try:
            node = client.read_node(ref, toolkit=toolkit, deadline=deadline)
        except AtspiElementGone:
            return None
        if (refuse_secure and node.secure) or STATE_FOCUSED in node.states:
            return node
        if clock() + pause > settle:
            return node
        sleep(pause)
        pause = min(2 * pause, FOCUS_POLL_SECS)


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def insert_length(text: str, toolkit_name: str) -> int | None:
    """The ``length`` argument ``InsertText`` needs for ``text`` in this toolkit.

    GTK's bridge hands it to ``gtk_editable_insert_text``, which counts UTF-8 bytes;
    Qt's cuts the string to that many UTF-16 units. For any other toolkit only ASCII
    is safe, where every count agrees; otherwise ``None``.
    """
    name = toolkit_name.strip().lower()
    if name in ("gtk", "gail"):
        return len(text.encode("utf-8"))
    if name == "qt":
        return _utf16_units(text)
    return len(text) if text.isascii() else None


def _expected_count(text: str, toolkit_name: str) -> int:
    """How far ``CharacterCount`` should move: Qt counts UTF-16 units, others code points."""
    return _utf16_units(text) if toolkit_name.strip().lower() == "qt" else len(text)


def _read_property(
    client: AtspiClient, ref: Ref, interface: str, name: str, deadline: float
) -> object:
    """One property, with every failure but a timeout or a drop as a remote error."""
    try:
        return client.get_property(ref, interface, name, deadline=deadline)
    except (DBusTimeout, DBusConnectionLost):
        raise
    except DBusError as exc:
        raise DBusRemoteError(exc.name) from None


def _int_prop(client: AtspiClient, ref: Ref, interface: str, name: str, deadline: float) -> int:
    value = _read_property(client, ref, interface, name, deadline)
    if not isinstance(value, int) or isinstance(value, bool):
        raise DBusRemoteError(_UNEXPECTED_REPLY)
    return value


def _float_prop(client: AtspiClient, ref: Ref, interface: str, name: str, deadline: float) -> float:
    value = _read_property(client, ref, interface, name, deadline)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DBusRemoteError(_UNEXPECTED_REPLY)
    return float(value)


def _text_in(client: AtspiClient, ref: Ref, start: int, end: int, deadline: float) -> str:
    """The characters of a text from *start* to *end*, where -1 is its own end."""
    reply = client.call(ref, IFACE_TEXT, "GetText", "ii", (start, end), deadline=deadline)
    if len(reply) != 1 or not isinstance(reply[0], str):
        raise DBusRemoteError(_UNEXPECTED_REPLY)
    return reply[0]


def shows_late(toolkit: tuple[str, str], surface: str) -> bool:
    """Whether a control can read as before although the app has accepted a write to it.

    In Firefox it can, and in any web page: Chromium's show a caret a moment later, and a script
    can write a field back.
    """
    return surface == SURFACE_WEB or toolkit[0].strip().lower() in LATE_TOOLKITS


def _before(read: Callable[[], _T], app_label: str) -> _T | None:
    """What *read* says before a write, ``None`` when the app refuses to say."""
    try:
        return read()
    except DBusTimeout:
        raise AtspiAppUnresponsive(app_label) from None
    except DBusRemoteError:
        return None


def _read_back(
    client: AtspiClient,
    read: Callable[[], _T],
    fits: Callable[[_T], bool],
    *,
    late: bool,
    deadline: float,
    sleep: Callable[[float], None],
) -> _T:
    """What *read* says after a write: its first answer that *fits*, or the last one.

    A control that can show the write ``late`` is asked again until :data:`READBACK_SETTLE_SECS`
    have passed, and any other one is asked once. An answer that an app takes its time for is
    waited for like any other, which bounds the whole by one call more.
    """
    until = min(deadline, client.clock() + READBACK_SETTLE_SECS)
    now = read()
    while late and not fits(now):
        sleep(READBACK_POLL_SECS)
        if client.clock() >= until:
            break
        now = read()
    return now


def _first_selection(
    client: AtspiClient, ref: Ref, deadline: float
) -> tuple[int, tuple[int, int] | None]:
    """How many selections the element reports, and the first as ``(start, end)``.

    The span is ``None`` when the count is not positive. Raises ``DBusTimeout`` or
    ``DBusRemoteError`` when either cannot be read or a reply is malformed.
    """
    count = client.call(ref, IFACE_TEXT, "GetNSelections", deadline=deadline)
    if len(count) != 1 or type(count[0]) is not int:
        raise DBusRemoteError(_UNEXPECTED_REPLY)
    if count[0] <= 0:
        return count[0], None
    span = client.call(ref, IFACE_TEXT, "GetSelection", "i", (0,), deadline=deadline)
    if len(span) != 2 or type(span[0]) is not int or type(span[1]) is not int:
        raise DBusRemoteError(_UNEXPECTED_REPLY)
    return count[0], (min(span[0], span[1]), max(span[0], span[1]))


def _read_marks(client: AtspiClient, ref: Ref, deadline: float) -> _TextMarks:
    """The element's caret and selection; an empty selection counts as none."""
    caret = _int_prop(client, ref, IFACE_TEXT, "CaretOffset", deadline)
    count, span = _first_selection(client, ref, deadline)
    selected = span if span is not None and span[0] < span[1] else None
    return _TextMarks(caret=caret, selected=selected, more=count > 1)


def _marks_or_refuse(
    client: AtspiClient, ref: Ref, *, index: int, app_label: str, deadline: float
) -> _TextMarks:
    """:func:`_read_marks`, with a refused or malformed read as the focus refusal."""
    try:
        return _read_marks(client, ref, deadline)
    except DBusRemoteError:
        raise ComputerUseError(ERR_FOCUS_MARKS_UNREAD.format(index=index, app=app_label)) from None


def _put_back(
    client: AtspiClient, ref: Ref, kept: _TextMarks, now: _TextMarks, deadline: float
) -> None:
    """One call that asks for *kept* back over *now*; the read after it is what counts.

    A selection is set again with its caret end last, which is where GTK and Qt both
    put the caret (``SetSelection``). Without one, the caret is set where it was, or,
    where the toolkit reported none, where the grab left it (``SetCaretOffset``); both
    toolkits drop a selection when the caret is set. With no caret to set at all,
    nothing is sent and the read after it refuses.
    """
    if kept.selected is not None:
        start, end = kept.selected
        anchor, caret = (end, start) if kept.caret == start else (start, end)
        client.call(ref, IFACE_TEXT, "SetSelection", "iii", (0, anchor, caret), deadline=deadline)
        return
    caret = kept.caret if kept.caret >= 0 else now.caret
    if caret >= 0:
        client.call(ref, IFACE_TEXT, "SetCaretOffset", "i", (caret,), deadline=deadline)


def _keep_marks(
    client: AtspiClient,
    ref: Ref,
    kept: _TextMarks,
    *,
    index: int,
    app_label: str,
    deadline: float,
    late: bool,
    sleep: Callable[[float], None],
) -> bool:
    """Put back a selection the focus grab changed, with its caret, or refuse before any key.

    Whether there was one to put back.
    """
    now = _marks_or_refuse(client, ref, index=index, app_label=app_label, deadline=deadline)
    if not kept.reselected_in(now):
        return False
    try:
        _put_back(client, ref, kept, now, deadline)
        again: _TextMarks | None = _read_back(
            client,
            lambda: _read_marks(client, ref, deadline),
            kept.kept_in,
            late=late,
            deadline=deadline,
            sleep=sleep,
        )
    except DBusRemoteError:
        again = None
    if again is None or not kept.kept_in(again):
        raise ComputerUseError(ERR_FOCUS_SELECTED_TEXT.format(index=index, app=app_label))
    return True


def _untyped_break(text: str, there: str, kept: bool) -> bool:
    """Whether *there*, a field from where *text* goes in to its end, has a line break not typed.

    An editable box of a page shows one of its own while it is empty and behind a last one, and
    the first text that is typed at it takes its place. A plain field adds none and keeps the one
    that stood at its end (*kept*), before the text or behind it. A page can write other letters
    than were typed, so only the places of the line breaks are compared.
    """
    text, there = ("".join("\n" if char == "\n" else "x" for char in s) for s in (text, there))
    if kept:
        return there.endswith("\n") or there == "\n" + text[: len(there) - 1]
    return f"\n{there}".endswith("\n\n") and not text.startswith(there)


def insert_text(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    text: str,
    *,
    toolkit: tuple[str, str],
    index: int,
    app_label: str,
    deadline: float,
    late: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> InsertResult:
    """Type ``text`` through EditableText as a key press would; count what arrived.

    A selection is replaced: ``DeleteText`` removes it and the text goes in at its
    start. With no selection the text goes in at ``CaretOffset`` when that is inside
    the text, else at the end. ``CharacterCount`` is read before and after, and the
    difference plus what the selection held is what reached the field. One that can show it
    ``late`` is read until all of it has (:func:`_read_back`), and where the text goes to the
    end of such a field, a line break that was not typed is not counted
    (:func:`_untyped_break`). Nothing is typed when the count, the selection or a text that
    the count depends on cannot be read first.

    Once ``DeleteText`` has removed a selection, the field has changed: an insert
    that is then refused, unanswered, cut by a dropped bus, uncounted or unseen raises
    a refusal naming the removal (:data:`ERR_SELECTION_REMOVED`), and the result
    carries ``removed`` for :func:`short_insert_refusal`. The removed text is not put
    back.
    """
    length = insert_length(text, toolkit[0])
    if length is None:
        raise ComputerUseError(ERR_TEXT_UNITS_UNKNOWN.format(app=app_label, index=index))

    def count() -> int:
        return _int_prop(client, ref, IFACE_TEXT, "CharacterCount", deadline)

    def shown(start: int, end: int) -> str:
        return _text_in(client, ref, start, end, deadline)

    try:
        before = count()
        caret = _int_prop(client, ref, IFACE_TEXT, "CaretOffset", deadline)
        marked = _first_selection(client, ref, deadline)[1]
        start, end = (min(max(at, 0), before) for at in marked or (0, 0))
        selected = (start, end) if start < end else None
        if selected is not None:
            position = start
        elif 0 <= caret <= before:
            position = caret
        else:
            position = before
        removed = end - start
        expected, left = _expected_count(text, toolkit[0]), before - removed
        behind = left - position
        # A last line break that stays right before or behind the text. It is left out of the
        # count before and after, since in a box of a page it can be the box's own, which the
        # text takes the place of.
        beside = behind == 1 or (behind == 0 and not removed)
        kept = late and before > 0 and beside and shown(before - 1, before) == "\n"
        # What the field shows where the text goes, until it shows the text.
        place = (position, min(before, position + expected))
        old = shown(*place) if late and removed else ""
    except (DBusTimeout, DBusRemoteError):
        raise ComputerUseError(ERR_TEXT_LENGTH_UNREAD.format(index=index, app=app_label)) from None
    to_the_end = late and behind <= kept
    if kept:
        left -= 1

    def arrived() -> int:
        """How many of the typed characters the field shows."""
        # A page shows its new text before it shows the selection gone, and one that selects its
        # text after each edit can show a selection with the same ends for good. So the text in
        # its place has to read as before too, and the count. The count is asked last, so that a
        # change which was seen in the other two is in it.
        same = (
            late
            and removed > 0
            and _first_selection(client, ref, deadline)[1] == marked
            and shown(*place) == old
        )
        now = count()
        if same and now == before:
            return 0
        if to_the_end and _untyped_break(text, shown(left, now), kept):
            now -= 1
        return now - left

    if selected is not None:
        try:
            reply = client.call(
                ref, IFACE_EDITABLE_TEXT, "DeleteText", "ii", selected, deadline=deadline
            )
        except DBusTimeout:
            raise _unconfirmed(app_label, VERB_TYPING) from None
        except DBusRemoteError:
            raise ComputerUseError(ERR_TEXT_REFUSED.format(app=app_label, index=index)) from None
        if reply != (True,):
            raise ComputerUseError(ERR_TEXT_REFUSED.format(app=app_label, index=index))
    try:
        accepted = _insert(client, ref, position, text, length, deadline)
    except (DBusTimeout, DBusConnectionLost) as exc:
        # The insert may or may not have gone in; a removal already did.
        if removed:
            raise _removed(app_label, index, removed, REMOVED_THEN_UNCONFIRMED) from None
        if isinstance(exc, DBusTimeout):
            raise _unconfirmed(app_label, VERB_TYPING) from None
        raise
    if not accepted:
        if removed:
            raise _removed(app_label, index, removed, REMOVED_THEN_REFUSED)
        raise ComputerUseError(ERR_TEXT_REFUSED.format(app=app_label, index=index))
    try:
        inserted = _read_back(
            client,
            arrived,
            lambda now: now == expected,
            late=late,
            deadline=deadline,
            sleep=sleep,
        )
    except (DBusTimeout, DBusRemoteError, DBusConnectionLost) as exc:
        if removed:
            raise _removed(app_label, index, removed, REMOVED_THEN_UNCOUNTED) from None
        if isinstance(exc, DBusConnectionLost):
            raise
        raise _unconfirmed(app_label, VERB_TYPING) from None
    unseen = late and inserted == 0
    if unseen and removed:
        raise _removed(app_label, index, removed, REMOVED_THEN_UNCONFIRMED)
    return InsertResult(inserted, expected, removed, unseen)


def _insert(
    client: AtspiClient, ref: Ref, position: int, text: str, length: int, deadline: float
) -> bool:
    """``InsertText`` at ``position``; whether the app answered ``True``.

    A refusal is ``False``. An unanswered call raises ``DBusTimeout`` and a dropped
    bus ``DBusConnectionLost``: either leaves the insert unknown.
    """
    try:
        reply = client.call(
            ref,
            IFACE_EDITABLE_TEXT,
            "InsertText",
            "isi",
            (position, text, length),
            deadline=deadline,
        )
    except DBusRemoteError:
        return False
    return reply == (True,)


def _removed(app_label: str, index: int, removed: int, outcome: str) -> ComputerUseError:
    return ComputerUseError(
        ERR_SELECTION_REMOVED.format(app=app_label, index=index, removed=removed, outcome=outcome)
    )


def short_insert_refusal(result: InsertResult, *, index: int, app_label: str) -> ComputerUseError:
    """The refusal for an insert that did not leave exactly the typed text.

    A removed selection is named first, whatever went in after it. Only a field
    that shows no change at all gets the "did not change" refusal.
    """
    inserted, expected, removed = result.inserted, result.expected, result.removed
    if removed:
        if inserted == 0:
            outcome = REMOVED_THEN_NONE.format(expected=expected)
        elif 0 < inserted < expected:
            outcome = REMOVED_THEN_SHORT.format(inserted=inserted, expected=expected)
        else:
            outcome = REMOVED_THEN_MISMATCH.format(
                delta=inserted - removed, expected=expected, want=expected - removed
            )
        return _removed(app_label, index, removed, outcome)
    if inserted == 0:
        return ComputerUseError(ERR_NOT_TYPED.format(app=app_label, index=index))
    if 0 < inserted < expected:
        return ComputerUseError(
            ERR_PARTIAL.format(inserted=inserted, expected=expected, index=index, app=app_label)
        )
    return ComputerUseError(
        ERR_COUNT_MISMATCH.format(delta=inserted, expected=expected, index=index, app=app_label)
    )


def _box_shows(there: str, value: str) -> bool:
    """Whether *there* is how an editable box of a page shows *value*.

    It has a line break of its own behind a last one, and a no-break space where a plain one
    would not show, such as at the end of a line and behind another one.
    """
    there, value = there.replace("\xa0", " "), value.replace("\xa0", " ")
    return there == value or (value.endswith("\n") and there == value + "\n")


def set_text(
    client: AtspiClient,
    ref: Ref,
    value: str,
    *,
    index: int,
    app_label: str,
    deadline: float,
    late: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> bool | None:
    """``SetTextContents(value)``, then whether the field reads back exactly ``value``.

    One that can show it ``late`` may have it in the form of a box too (:func:`_box_shows`),
    unless it held that form before. ``None`` when such a one read as before in the end, or did
    not say what it held before or after.
    """
    most = _utf16_units(value) + (_LATE_READBACK_SLACK if late else _READBACK_SLACK)

    def held() -> str | int:
        """The text of the field, or its length alone when that is far too long."""
        count = _int_prop(client, ref, IFACE_TEXT, "CharacterCount", deadline)
        if not 0 <= count <= most:
            return count
        # A page can write a longer text between the two questions. Its first characters alone
        # can be the text asked for, so the end is left open.
        return _text_in(client, ref, 0, -1 if late else count, deadline)

    before = _before(held, app_label) if late else None

    def fits(now: str | int) -> bool:
        if now == value:
            return True
        # What it held before can look like the form of a box, and still shows for a moment.
        return before not in (None, now) and isinstance(now, str) and _box_shows(now, value)

    try:
        reply = client.call(
            ref, IFACE_EDITABLE_TEXT, "SetTextContents", "s", (value,), deadline=deadline
        )
    except DBusTimeout:
        raise _unconfirmed(app_label, VERB_TEXT_CHANGE) from None
    except DBusRemoteError:
        raise ComputerUseError(ERR_TEXT_REFUSED.format(app=app_label, index=index)) from None
    if reply != (True,):
        raise ComputerUseError(ERR_TEXT_REFUSED.format(app=app_label, index=index))
    try:
        now = _read_back(
            client,
            held,
            fits,
            late=late,
            deadline=deadline,
            sleep=sleep,
        )
    except DBusTimeout:
        raise _unconfirmed(app_label, VERB_TEXT_CHANGE) from None
    except DBusRemoteError:
        return None if late else False
    if fits(now):
        return True
    return None if late and before in (None, now) else False


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def set_number(
    client: AtspiClient,
    ref: Ref,
    value: float,
    *,
    index: int,
    app_label: str,
    deadline: float,
    late: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> float | None:
    """Set ``CurrentValue`` through ``Properties.Set`` and return what it reads back.

    ``None`` when one that can show it ``late`` read as before in the end, or did not say what
    it held before.

    A value outside ``MinimumValue`` to ``MaximumValue`` is refused before anything is
    written, rather than left for the application to clamp silently. A range the
    application refuses to report is not checked; one it does not answer for raises
    :class:`AtspiAppUnresponsive` with nothing written.
    """
    if not math.isfinite(value):
        raise ComputerUseError(ERR_NOT_FINITE.format(index=index, app=app_label))
    try:
        low = _float_prop(client, ref, IFACE_VALUE, "MinimumValue", deadline)
        high = _float_prop(client, ref, IFACE_VALUE, "MaximumValue", deadline)
    except DBusRemoteError:
        low = high = math.nan
    except DBusTimeout:
        raise AtspiAppUnresponsive(app_label) from None
    if math.isfinite(low) and math.isfinite(high) and low <= high and not low <= value <= high:
        raise ComputerUseError(
            ERR_OUT_OF_RANGE.format(index=index, app=app_label, low=low, high=high)
        )

    def current() -> float:
        return _float_prop(client, ref, IFACE_VALUE, "CurrentValue", deadline)

    before = _before(current, app_label) if late else None
    actual = _write_value(
        client,
        ref,
        value,
        verb=VERB_VALUE_CHANGE,
        index=index,
        app_label=app_label,
        deadline=deadline,
        fits=lambda now: now == value or before not in (None, now),
        late=late,
        sleep=sleep,
    )
    return None if late and actual != value and before in (None, actual) else actual


def _write_value(
    client: AtspiClient,
    ref: Ref,
    value: float,
    *,
    verb: str,
    index: int,
    app_label: str,
    deadline: float,
    fits: Callable[[float], bool] = lambda _now: True,
    late: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> float:
    try:
        client.set_property(
            ref, IFACE_VALUE, "CurrentValue", Variant("d", float(value)), deadline=deadline
        )
    except DBusTimeout:
        raise _unconfirmed(app_label, verb) from None
    except DBusRemoteError:
        raise ComputerUseError(
            ERR_ACTION_REFUSED.format(verb=verb, index=index, app=app_label)
        ) from None
    try:
        return _read_back(
            client,
            lambda: _float_prop(client, ref, IFACE_VALUE, "CurrentValue", deadline),
            fits,
            late=late,
            deadline=deadline,
            sleep=sleep,
        )
    except (DBusTimeout, DBusRemoteError):
        raise _unconfirmed(app_label, verb) from None


# ---------------------------------------------------------------------------
# Scrolling
# ---------------------------------------------------------------------------


def _named_scroll(node: Node, direction: str) -> str | None:
    for name in (f"scroll{direction}", f"scroll {direction}"):
        if name in node.action_names:
            return name
    return None


def _is_scroll_bar(node: Node, direction: str) -> bool:
    axis = STATE_VERTICAL if direction in (SCROLL_UP, SCROLL_DOWN) else STATE_HORIZONTAL
    return node.role == ROLE_SCROLL_BAR and IFACE_VALUE in node.interfaces and axis in node.states


def _find_scroll_bar(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    direction: str,
    *,
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[Ref, bool] | None:
    """The scroll bar to write, and whether a ``document web`` lies on the way to it."""
    if node.role == ROLE_SCROLL_BAR:
        return (ref, False) if _is_scroll_bar(node, direction) else None
    found = client.scan(
        ref,
        max_nodes=SCROLL_SEARCH_NODES,
        max_depth=SCROLL_SEARCH_DEPTH,
        max_children=SCROLL_SEARCH_CHILDREN,
        toolkit=toolkit,
        deadline=deadline,
    )
    webs: list[bool] = []
    for i, candidate in enumerate(found):
        parent = candidate.parent
        webs.append(candidate.role == ROLE_DOCUMENT_WEB or (0 <= parent < i and webs[parent]))
        if i and _is_scroll_bar(candidate, direction):
            return candidate.ref, webs[i]
    return None


def scroll(
    client: AtspiClient,
    ref: Ref,
    node: Node,
    direction: str,
    pages: float,
    *,
    toolkit: tuple[str, str],
    deadline: float,
    index: int = -1,
    app_label: str = "",
) -> ScrollResult | None:
    """Scroll ``node`` by its named scroll action, else by a scroll bar's value.

    ``None`` means the element offers no route on that axis. A named action is sent
    ``round(pages)`` times, at least once and at most :data:`MAX_NAMED_SCROLLS`. A
    scroll bar (the element itself, or the first one on the axis among its showing
    descendants) moves :data:`SCROLL_PAGE_FRACTION` of its range per page, clamped;
    one already at that edge is not written and reports the edge. A bar that does not
    answer its reads raises :class:`AtspiAppUnresponsive` with nothing written.
    """
    named = _named_scroll(node, direction)
    if named is not None:
        position = node.action_names.index(named)
        for _ in range(max(1, min(MAX_NAMED_SCROLLS, round(pages)))):
            try:
                reply = client.call(
                    ref, IFACE_ACTION, "DoAction", "i", (position,), deadline=deadline
                )
            except DBusTimeout:
                raise _unconfirmed(app_label, VERB_SCROLL) from None
            except DBusRemoteError:
                reply = ()
            if reply != (True,):
                raise ComputerUseError(
                    ERR_ACTION_REFUSED.format(verb=VERB_SCROLL, index=index, app=app_label)
                )
        return ScrollResult(moved=True, via=named, edge="")
    found = _find_scroll_bar(client, ref, node, direction, toolkit=toolkit, deadline=deadline)
    if found is None:
        return None
    bar, web = found
    try:
        low = _float_prop(client, bar, IFACE_VALUE, "MinimumValue", deadline)
        high = _float_prop(client, bar, IFACE_VALUE, "MaximumValue", deadline)
        current = _float_prop(client, bar, IFACE_VALUE, "CurrentValue", deadline)
    except DBusRemoteError:
        return None
    except DBusTimeout:
        raise AtspiAppUnresponsive(app_label) from None
    if not (math.isfinite(low) and math.isfinite(high) and math.isfinite(current)) or high <= low:
        return None
    backward = direction in (SCROLL_UP, SCROLL_LEFT)
    if (backward and current <= low) or (not backward and current >= high):
        return ScrollResult(moved=False, via=VIA_SCROLL_BAR, edge=_EDGES[direction])
    step = (high - low) * SCROLL_PAGE_FRACTION * max(pages, 0.0)
    target = min(high, max(low, current - step if backward else current + step))
    actual = _write_value(
        client, bar, target, verb=VERB_SCROLL, index=index, app_label=app_label, deadline=deadline
    )
    if abs(actual - current) <= _VALUE_EPSILON:
        raise ComputerUseError(
            ERR_ACTION_REFUSED.format(verb=VERB_SCROLL, index=index, app=app_label)
        )
    toward = actual < current if backward else actual > current
    readback = READBACK_MATCHED if toward else READBACK_INCONCLUSIVE
    return ScrollResult(moved=True, via=VIA_SCROLL_BAR, edge="", readback=readback, web=web)
