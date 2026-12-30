"""The control an approval card names, and the one reading an allowed call may act on.

A Computer Use call names its control by number only (``element_index``), so its card could
not say what an Allow presses. The number is of the last reading of the window this session
was shown, which the snapshot cache holds in this process (:mod:`index`). So
:func:`name_for` reads the control's own name there: no new reading, no wait, and never the
call's words.

A window can be read again while the card is open, and the number can be another control's
then, also one of the same name. So each call the person allowed is held to the very reading
its card named (:func:`hold`), and :func:`release` hands that to the dispatcher, which acts on
no other reading. A click at a point has no number: its control is looked up as the card is made,
as the click itself will (``tools.control_at_point``), and the yes is then for that control of that
reading (:func:`name_at`). A click whose card named only the app is held to that reading too, and
so is a drag. A press that asks nobody, since by its control it commits nothing, takes along what it
was judged by (:class:`Judged`), and is judged again when its window was read again meanwhile. Not
every engine sends an id of the call with it, so the gateway finds it by the tool and the arguments,
in the turn it takes the call in; of two alike, the one allowed last, whose reading is the newer.

An allowed call can come late, or never. So it stays known until it comes in its own turn or the
engine that had it is surely gone (:func:`engine_gone`). That the engine reports it as cancelled is
no sign: its server runs a call it has taken to its end. After its turn it may act on no reading,
and since nothing tells it from another call just like it, only a yes of the turn that runs lets
one through (:data:`EARLIER`). A call that the gateway lets through without a card gets one too then
(:func:`waits_since_before`): one yes, one run, whichever of the two comes. No time and no other
call takes that back: with no room left, the next yes is refused instead (:data:`MAX_WAITING`).

The card and the call meet in this process's memory: the gateway both answers the engine and
serves the call. A dispatch in another process would find nothing here and check nothing.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import weakref
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.computer_use import credential_fields
from kiro_crew.computer_use import index as snapshot_index
from kiro_crew.computer_use import live_source, render, what_changed
from kiro_crew.computer_use.types import ClickRequest, ElementRec, Snapshot, StaleIndex
from kiro_crew.validation import (
    MCP_COMPUTER_SCHEMAS,
    ValidationError,
    coerce_mcp_tool_args,
    validate_tool_args,
)

#: The longest name a card shows of a control.
MAX_NAME = 60
#: What has its words as its value and no title: an item of a list that Chrome opened on a Mac.
#: Elsewhere the value of such an item is its state.
_LIST_ITEM = "AXMenuItem"
#: The refusals of an allowed call whose window was read again meanwhile, or whose reading was
#: dropped, of a click at a point where a control is by then that nobody judged, and of a call
#: that is for another window or comes after its turn.
READ_AGAIN = "the window of {app} was read again while this call waited."
READING_GONE = "the reading of the window of {app} that this call was for is not kept any more."
OTHER_CONTROL = (
    "what is at this point of {app} now needs the person's yes, and nobody was asked about it. "
    "If you mean it, send the call again: then a card asks the person."
)
OTHER_WINDOW = "what the person allowed was not about this window of {app} in this turn."
#: The refusal of an allowed click at a point, whose card named the control that was there.
CONTROL_GONE = "the control the person allowed to press is not at that point of {app} any more."
DISABLED_NOW = "the control at that point of {app} is disabled now."
#: The same, where one that is just like it stands in its place. A page can make its controls anew
#: again and again, and each card for the point would end here, so the next step goes by the number.
MADE_ANEW = (
    "another control of the same name came to that point of {app} after the person was asked. "
    "If it is the one you mean, click it by its element_index, not at the point."
)
#: The refusal of a call that can be one of an earlier turn, with the ways that stay open.
EARLIER_TURN = (
    "a call just like this one was allowed in an earlier turn and did not run then, so this can be"
    " that one. Act on {app} by another call, such as a click at a point, or ask the person to go"
    " on in a new chat."
)

#: The most allowed calls of one session that did not come yet. The next yes is refused.
MAX_WAITING = 64

#: One reading of one window: the window's key and the number of the walk.
Reading = tuple[str, int]
Control = tuple[int, str]


@dataclass(frozen=True)
class Judged:
    """What a press that asks nobody was let through on (``commit_rule.judged``)."""

    #: The readings, each with what has the call's number there, and for a key with what has the
    #: focus: a number and an identity (``render.fingerprint``), or ``None`` for nothing.
    controls: Mapping[Reading, "tuple[Control | None, Control | None]"]


@dataclass(frozen=True)
class NamedControl:
    """A control as a card names it, and what a yes to that card is for."""

    #: ``""`` when it is not known.
    name: str
    #: ``""`` when the call's name fits several apps.
    app: str
    #: The readings that the call's number can be of, or a point was shown in.
    readings: frozenset[Reading]
    #: The number of the control that was found at the point of a click. The click is then for it
    #: alone, in that very reading.
    at: "int | None" = None
    #: That control itself, which one just like it in its place is not (``PointHit.itself``).
    itself: "int | tuple[int, ...] | None" = None


#: What :func:`release` gives for a call that can be one of an earlier turn: no window's reading.
EARLIER = NamedControl("", "", frozenset({("", 0)}))


@dataclass(frozen=True, eq=False)
class Held:
    """One allowed call that did not run yet: what it asks for, and what its yes is for."""

    call: str
    #: ``None`` for a yes without a card, which is for the window as it is when the call comes.
    named: "NamedControl | Judged | None"
    #: The number of the turn it was allowed in, and runs in. A later turn has a higher one.
    turn: int
    #: The provider that was answered: only its engine can send the call.
    engine: "weakref.ref[Any] | None"


_lock = threading.RLock()
_held: dict[str, list[Held]] = {}


def _spelled(tool: str, args: Mapping[str, Any]) -> str:
    """A digest of the call, since *args* can hold what is typed. Raises for one that the
    dispatcher refuses."""
    schema = MCP_COMPUTER_SCHEMAS[tool]
    clean = validate_tool_args(coerce_mcp_tool_args(dict(args), schema), schema)
    spelled = json.dumps([tool, clean], sort_keys=True, default=repr)
    return hashlib.sha256(spelled.encode("utf-8", "surrogatepass")).hexdigest()


def reading_of(snap: Snapshot) -> Reading:
    """What tells *snap* from every other reading. Cut to what was shown, it is still it."""
    return snap.key, snap.walk


def same_reading(readings: Collection[Reading], now: "Snapshot | None") -> bool:
    """Whether *now*, what the index holds of a window (``SnapshotIndex.held``), is still one of
    *readings*. The one judge of that.

    Only another call makes it another one: it reads the window again, or drops what was read of
    it. That it expired does not. The index empties it then and keeps its walk."""
    return now is not None and reading_of(now) in readings


def still_for(
    ask: "Callable[[], str | None]",
    require: "Callable[[], object]",
    kept_back: "list[str | snapshot_index.ReadAgain]",
) -> "str | None":
    """*ask*, then whether the yes is still for the last reading of the window, which *require*
    raises for: asked once the call has its turn with the pointer, and where a driver waits itself,
    since another call of the chat can have read the window by then. After a Stop nothing is read
    again. *kept_back* gets the reason."""
    why = ask()
    if not why:
        try:
            require()
        except snapshot_index.ReadAgain as gone:
            kept_back.append(gone)
            return str(gone)
    return why


def own_title(rec: ElementRec) -> str:
    """*rec*'s title, or ``""`` when it is what *rec* holds, or can be: some Linux fields give
    their text as their name too. Nor is it one as a sign, where *rec* says more
    (``ElementRec.iconic``)."""
    same = rec.title.strip()[:MAX_NAME] == rec.value.strip()[:MAX_NAME]
    held = rec.unread or rec.iconic or (same and not what_changed.holds_no_text(rec))
    return "" if held else rec.title


def _name_of(rec: ElementRec) -> str:
    """What the app calls *rec*, cut, or ``""``.

    A field's value is its content and names nothing. A cell of a list is known by what it
    shows, which some apps give as its title. Of a password field nothing is said, as in
    every reading of one (``render``).
    """
    if rec.secure:
        return ""
    title, value = own_title(rec).strip(), rec.value.strip()
    name = title or (value if rec.described or rec.iconic or rec.role == _LIST_ITEM else "")
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1].rstrip() + "…"


def name_for(session_key: str, app: object, number: object) -> "NamedControl | None":
    """The control with the index *number* in *app*, or ``None`` when no window of it was read
    and the call has no number. One with a number is then for no reading taken from now on.

    The control's name is ``""`` when the call names a point, when no control or none with a
    name has the number, and when the reading expired. Where *app* can mean several windows,
    it is the one this session read last, whose numbers it was shown last, and none when they
    are of several apps. The app is named as a reply to the agent names it
    (``Snapshot.heading``), with no credential in it.
    """
    if not isinstance(app, str) or not app.strip():
        return None
    cache = snapshot_index.get_shared_index()
    index = number if isinstance(number, int) and not isinstance(number, bool) else None
    read = sorted(cache.windows_named(app, session_key=session_key), key=lambda w: w.walk)
    if not read and index is None:
        return None
    if not read:
        # Its window's reading is gone, or the driver knows the app by a name that it is not
        # here by: then it is among the others.
        others = cache.windows_named("", session_key=session_key)
        return NamedControl("", "", frozenset(map(reading_of, others)))
    newest = {window.app.key: window for window in read}
    readings, window = frozenset(map(reading_of, newest.values())), read[-1]
    if len(newest) > 1 or window.heading is None:
        return NamedControl("", "", readings)
    name = ""
    if index is not None and cache.live(window):
        with contextlib.suppress(StaleIndex):
            name = _name_of(cache.resolve(window, index))
    return NamedControl(name, window.heading[0], readings)


def in_window(snap: Snapshot) -> NamedControl:
    """No control: the yes is for the window as *snap* has it."""
    app = snap.heading[0] if snap.heading is not None else ""
    return NamedControl("", app, frozenset({reading_of(snap)}))


def name_at(snap: Snapshot, rec: ElementRec, click: ClickRequest) -> NamedControl:
    """*rec* of *snap*, which *click* presses by its point: the yes is for it alone, also when it
    or the app has no name to show. One without a title was found by its place, so it has the
    name it was read with only when the app gave that again at the lookup."""
    said = render.known_by(rec)[1] == credential_fields.text_key(click.resolved_text)
    named = in_window(snap)
    name = _name_of(rec) if named.app and (rec.title.strip() or said) else ""
    return replace(named, name=name, at=rec.index, itself=click.resolved_to)


def has_room(session_key: str) -> bool:
    """Whether what one more yes in this session is for can be kept."""
    with _lock:
        waiting = len(_held.get(session_key, ()))
        return waiting < MAX_WAITING and (
            waiting > 0 or len(_held) < live_source.MAX_TRACKED_SESSIONS
        )


def hold(
    session_key: str,
    tool: str,
    args: Mapping[str, Any],
    named: "NamedControl | Judged | None",
    engine: Any = None,
) -> "Held | None":
    """This call of *engine*, the provider that is answered, is allowed on a card, or by a rule,
    that was about *named*. ``None`` when there is no room to keep that: then it must not go out.
    *named* is ``None`` for a yes without a card. Without an *engine* only the call ends it."""
    turn = live_source.driving().turn_of(session_key)
    sender = None if engine is None else weakref.ref(engine)
    held = Held(_spelled(tool, args), named, turn, sender)
    with _lock:
        if not has_room(session_key):
            return None
        _held[session_key] = [*_held.get(session_key, ()), held]
    return held


def waits_since_before(session_key: str, tool: str, args: Mapping[str, Any]) -> bool:
    """Whether a call just like this one was allowed in an earlier turn and did not come yet."""
    with _lock:
        waiting = _held.get(session_key)
        if not waiting:
            return False
        call, turn = _spelled(tool, args), live_source.driving().turn_of(session_key)
        return any(one.call == call and one.turn != turn for one in waiting)


def drop(session_key: str, held: Held) -> None:
    """*held* is over: it was not sent, it came in its turn, or its engine is gone."""
    with _lock:
        rest = [one for one in _held.pop(session_key, ()) if one is not held]
        if rest:
            _held[session_key] = rest


def release(
    session_key: str, tool: str, args: Mapping[str, Any], turn: int
) -> "NamedControl | Judged | None":
    """What this call may act on, once, or ``None`` when it is held to nothing.

    For the gateway as it takes the call, in *turn*: it can wait for a worker past the turn's
    end. Only a yes of that turn is used up. While one of an earlier turn is known, a call just
    like it with no yes of its own turn gets :data:`EARLIER` each time, whichever of the two it
    is: nothing tells them apart, and the late one must never run on what is there now.
    """
    with _lock:
        waiting = _held.get(session_key)
        if not waiting:
            return None
        try:
            call = _spelled(tool, args)
        except (KeyError, ValidationError):
            return None
        # The last first: an engine can cancel a call that was allowed, and it never comes.
        # Whichever comes, it acts only on a control that a card named and the person allowed.
        alike = [one for one in reversed(waiting) if one.call == call]
        held = next((one for one in alike if one.turn == turn), None)
        if held is None:
            return EARLIER if alike else None
        drop(session_key, held)
        return held.named


def engine_gone(engine: Any) -> None:
    """The engine of the provider *engine* surely ended: no call of it can come any more."""
    with _lock:
        for session_key, waiting in list(_held.items()):
            for held in waiting:
                if held.engine is not None and held.engine() is engine:
                    drop(session_key, held)
