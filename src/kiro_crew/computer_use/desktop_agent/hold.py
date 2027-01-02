"""The hold on the desktop agent's run: one latch, the wait for the person, the pointer rule.

**The latch.** One per gateway (the owner's), in one of four states. A desktop
session's mutating verb runs only while it is ``running`` and the caller belongs to
that run: a run the person started from the panel, with its Stop and its Pause in
reach. The run is the one desktop chat the ask started it for
(:attr:`RunState.session_key`); a caller belongs to it when its desktop root (the
desktop chat it is, or is a sub-agent of; see :mod:`.identity`) is that chat. Every
other desktop session (an earlier desktop chat, its sub-agents, a caller whose root
cannot be named) is refused with :data:`REFUSAL_NOT_RUNNING` in every state, as a
request that has ended. Reads always answer.

* ``running``: the person's ask started a run (:meth:`Hold.start_run`). Nothing is refused.
  Nothing but an ask starts one.
* ``idle``: no run: before the first ask, once the run's work ended, or after a Resume
  that came after it. Every mutating verb is refused with :data:`REFUSAL_NOT_RUNNING`:
  it would act with no Stop on screen.
* ``paused``: the person paused it, and nothing else does. Every mutating verb is refused
  with :data:`REFUSAL_PAUSED` until Resume.
* ``stopped``: the person stopped it, or Computer Use was turned off. Every mutating
  verb is refused with :data:`REFUSAL_STOPPED` until the next ask.

A run lasts as long as its work. When its chat turn ends while sub-agents it started,
or the turn that reports their results, still have work, or while an approval card the turn
went on without is open (:meth:`Hold.turn_left_helpers`), it keeps its state, and an ask on
the same chat joins it. A routine may go before a running run that an open card alone keeps
(:meth:`Hold.start_run`, *past*): that one is set aside (:meth:`Hold.is_aside`), and the next
turn of its chat makes it the run again (``DesktopAgent.goes_on``). A paused one is never gone
before. When nothing is left
(:meth:`Hold.turn_ended`) a running run goes back to ``idle`` with reason ``done``; a
paused or stopped one keeps its state. When nobody could tell, a running or paused one goes
to ``idle`` with reason ``activity_unreadable``. A Stop is over once all it had to end has
ended (:meth:`Hold.stop_done`), and until then ``helpers`` stays set.
Who still works is the dashboard's to read (``dashboard.desktop_run_end``). Every stop
counts (``RunState.stops``), so an ask that started before a stop landed does not set
the run going over it (``start_run(seen=...)``).

**The wait for the person.** Two hands in one window are a conflict, and nothing else is. So
a mutating verb on an app that is in front waits while the person's newest key press, mouse
button or drag (:data:`HANDS_EVENT_TYPES`) is under :data:`HANDS_QUIET_SECS` old, and then goes
on by itself (:meth:`Hold.wait_for_person`). A scroll or a mouse move is no such input: it
changes nothing that the verb is about, unless the verb names a point
(:meth:`Hold.point_refusal`). A verb on an app behind never waits, nor does one that
takes neither the keys nor the pointer on another window than the one with the app's keys
(*beside*). One that has waited :data:`HANDS_WAIT_SECS` is refused
(:data:`REFUSAL_PERSON_THERE`), and so is one whose driver finds the person there right before
it acts, or between two characters. Nothing is remembered: no state but the person's Pause and
Stop outlives the wait. ``RunState.waiting`` names the app meanwhile, for the panel.

The idle times are ``CGEventSourceSecondsSinceLastEventType`` on the HID system state and the
combined session state (a person who controls the Mac over Screen Sharing shows only there),
read once per type and never for any event. A read that fails counts as input made now, and an
app that does not say whether it is in front counts as in front unless it has quit.

**Kiro Crew's own panel.** Showing the panel does not activate Kiro Crew, so the target stays
in front, and a key typed into the panel shows in the same idle times. The panel posts a mark
for each click and key (``POST /api/computer-use/desktop-agent/panel-input``). The newest press
as a mark arrives is the panel's (:meth:`Hold.note_panel_input`), and no other. It hides the
press of its kind before it from the idle times, so the wait does not know of that one. For a
point each read also counts the presses (:func:`count_presses`), and more since then than the
panel marked and the gateway posted are the person's.

**The pointer rule.** A desktop session's verb whose resolved method moves the
pointer is refused while any of the person's input, mouse moves included
(:data:`POINTER_RULE_EVENT_TYPES`), is under :data:`POINTER_IDLE_SECS` old, and while
another pointer-moving call, of any session, is still in flight
(:data:`REFUSAL_POINTER_BUSY`). A failed read refuses.

**The click behind.** A single or double left click with the real pointer on an app that
is not in front is refused (:data:`REFUSAL_CLICK_BEHIND`) until the request has tried
``sky_click`` on that window (:attr:`RunState.sky_clicked`): it would take the person's
mouse and bring the app over what they are doing, and ``sky_click`` does neither. Every
ask starts with none tried.

**The gateway's own input.** A ``global`` click or drag posts real events to the HID
event tap, so its own button downs and drags show in the same idle times (measured: a
posted event's idle time names the moment it was posted). An idle time carries no
field that says who made its event, so the poster tells the hold about each event it
posts, just before and just after (:mod:`kiro_crew.computer_use.hid_witness`). Every
session's pointer-moving call runs inside :meth:`Hold.own_input`, which listens; the
block itself claims nothing. Only an event of a type the gateway posted
(:data:`OWN_INPUT_EVENT_TYPES`) whose time falls between the moment just before that
post and the moment it returned, give or take :data:`OWN_POST_TOLERANCE_SECS`, is the
gateway's. So the
person's own click while the call checks its target, between two of its events, or
while it refreshes the window after posting, is the person's, and so is every click
after the call ended. Just before each post the hold also reads the newest event of
that type: one that is not the gateway's is kept as the person's, since the post is
about to hide it from the idle time. A key down, a scroll and a mouse move are never
posted to the HID tap, so they always count as the person's. A post stays for
:data:`HANDS_QUIET_SECS`, and the newest post and kept input of each kind for good, since a
point is judged by them however old its read is.

Writes are lock-guarded; reads take a frozen :class:`RunState` swapped in one
assignment, so they need no lock. Listeners are called outside the lock. No public
method raises. The idle reader, the frontmost probe, the clock and the sleep are
injected, so tests drive it without a Mac.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Iterator

from kiro_crew import platform_compat
from kiro_crew.computer_use import hid_witness
from kiro_crew.computer_use.types_tools import MUTATING_TOOLS

logger = logging.getLogger(__name__)

RUN_IDLE = "idle"
RUN_RUNNING = "running"
RUN_PAUSED = "paused"
RUN_STOPPED = "stopped"
RUN_STATES: tuple[str, ...] = (RUN_IDLE, RUN_RUNNING, RUN_PAUSED, RUN_STOPPED)

REASON_NONE = ""
REASON_PERSON = "person"
#: The live voice, for them: its "go on" ends only a pause of its own. The panel shows it as theirs.
REASON_VOICE = "voice"
REASON_COMPUTER_USE_OFF = "computer_use_off"
REASON_DONE = "done"
#: The turn is over and whether its sub-agents still work could not be read.
REASON_UNREADABLE = "activity_unreadable"
#: How many of the runs that ended so are told apart from the others.
LOST_KEPT = 16
RUN_REASONS: tuple[str, ...] = (
    REASON_NONE,
    REASON_PERSON,
    REASON_COMPUTER_USE_OFF,
    REASON_DONE,
    REASON_UNREADABLE,
)

REFUSAL_STOPPED = "Stopped by the person."
REFUSAL_PAUSED = "Paused by the person."
#: The id the not-running refusal carries in its text.
REFUSAL_CODE_NOT_RUNNING = "desktop_agent_not_running"
REFUSAL_NOT_RUNNING = (
    f"The desktop request has ended, so nothing was sent ({REFUSAL_CODE_NOT_RUNNING}). "
    "The person can ask again from the Ask Kiro Crew panel."
)
REFUSAL_PERSON_ACTIVE = (
    "The person is using the mouse or keyboard, so this pointer-moving call was not "
    "sent. Use the accessibility or app_post method, or try again in a moment."
)
REFUSAL_PERSON_THERE = (
    "The person is typing or clicking in this app, so nothing more was sent. Read the window "
    "again and go on from what it shows: the next call waits until they stop."
)
POINT_OLD = (
    "The person used this window since you read it, so what you chose, or what is selected there, "
    "may be something else now."
)
REFUSAL_POINT_OLD = f"{POINT_OLD} Nothing was sent. Read the window again and choose anew."
REFUSAL_POINTER_BUSY = (
    "Another call is moving the pointer, so this pointer-moving call was not sent. "
    "Use the accessibility or app_post method, or try again in a moment."
)
REFUSAL_CLICK_BEHIND = (
    "This app is not in front, so the real mouse was not used: it would bring the app over "
    'what the person is doing. Click the same point with click_method "sky_click", which '
    "reaches a window behind others, or use the keyboard: arrow keys, `home` and `end` with "
    "computer_press_key."
)
#: The same when the app did not say.
REFUSAL_CLICK_UNSURE = REFUSAL_CLICK_BEHIND.replace(
    "This app is not in front, so", "Could not tell whether this app is in front, so"
).replace("it would bring", "it could bring")

# ``CGEventType`` values (CoreGraphics ``CGEventTypes.h``).
CG_EVENT_LEFT_MOUSE_DOWN = 1
CG_EVENT_LEFT_MOUSE_UP = 2
CG_EVENT_RIGHT_MOUSE_DOWN = 3
CG_EVENT_RIGHT_MOUSE_UP = 4
CG_EVENT_MOUSE_MOVED = 5
CG_EVENT_LEFT_MOUSE_DRAGGED = 6
CG_EVENT_RIGHT_MOUSE_DRAGGED = 7
CG_EVENT_KEY_DOWN = 10
CG_EVENT_SCROLL_WHEEL = 22
CG_EVENT_OTHER_MOUSE_DOWN = 25
CG_EVENT_OTHER_MOUSE_UP = 26
CG_EVENT_OTHER_MOUSE_DRAGGED = 27

#: A key such as Shift that goes down or up. It is no key-down.
CG_EVENT_FLAGS_CHANGED = 12

#: The button that went down for a drag, and for the release that ends a press.
_DOWN_OF = {
    CG_EVENT_LEFT_MOUSE_DRAGGED: CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_RIGHT_MOUSE_DRAGGED: CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_OTHER_MOUSE_DRAGGED: CG_EVENT_OTHER_MOUSE_DOWN,
    CG_EVENT_LEFT_MOUSE_UP: CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_RIGHT_MOUSE_UP: CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_OTHER_MOUSE_UP: CG_EVENT_OTHER_MOUSE_DOWN,
}
#: A mouse button that goes down or up, or a drag that goes on. A control acts on the release.
MOUSE_EVENT_TYPES: tuple[int, ...] = (
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_OTHER_MOUSE_DOWN,
    *_DOWN_OF,
)
#: The person's hands on an app: a key, or the mouse as above.
HANDS_EVENT_TYPES: tuple[int, ...] = (CG_EVENT_KEY_DOWN, *MOUSE_EVENT_TYPES)
#: A key or a mouse button that goes down.
PRESS_EVENT_TYPES: tuple[int, ...] = (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_OTHER_MOUSE_DOWN,
)
#: What is counted for a point: each press, by its start and by its release.
COUNTED_EVENT_TYPES: tuple[int, ...] = PRESS_EVENT_TYPES + (
    CG_EVENT_LEFT_MOUSE_UP,
    CG_EVENT_RIGHT_MOUSE_UP,
    CG_EVENT_OTHER_MOUSE_UP,
)
#: What refuses a pointer-moving verb: all of the above, a scroll, and the mouse moving.
POINTER_RULE_EVENT_TYPES: tuple[int, ...] = HANDS_EVENT_TYPES + (
    CG_EVENT_SCROLL_WHEEL,
    CG_EVENT_MOUSE_MOVED,
)
#: What a ``global`` click or drag posts to the HID event tap, so the only types an
#: own-input window can claim.
OWN_INPUT_EVENT_TYPES: frozenset[int] = frozenset(MOUSE_EVENT_TYPES)

POLL_INTERVAL_SECS = 0.075
POINTER_IDLE_SECS = 1.0
#: How long the person's hands must have been still before a verb acts where they were.
HANDS_QUIET_SECS = 2.0
#: How long a verb waits for that: well inside the 90 s a tool call has for its answer.
HANDS_WAIT_SECS = 30.0
#: How many verbs wait at once; one more is refused. Each holds one of the four workers that every
#: chat's Computer Use calls share (``dispatch_pool``).
HANDS_WAITERS = 2
#: How far from a post's own moments the time its idle time names may sit: the HID
#: system takes the event in just after ``CGEventPost`` returns (measured on macOS 26:
#: 0.04 to 7 ms after the call began), and a read rounds.
OWN_POST_TOLERANCE_SECS = 0.05
#: How far apart two reads may place one press: an idle time and the clock are read in turn.
PANEL_MARK_SECS = 0.05
#: How long after its press a panel mark may arrive: less than a hand takes from the panel to the
#: app, so that the newest press is still the panel's. A later one marks nothing: the press is the
#: app's then, which costs a wait or a new read and never an act on something else.
PANEL_MARK_LATE_SECS = 0.2
#: How many are kept, and as many presses of the gateway. One that is gone counts as the app's.
PANEL_MARKS_KEPT = 256

IdleReader = Callable[[int], float]
FrontmostProbe = Callable[[int], "bool | None"]
PressCounter = Callable[[], "tuple[int, ...]"]
Clock = Callable[[], float]


@dataclass(frozen=True)
class RunState:
    """One immutable reading of the latch."""

    state: str = RUN_IDLE
    reason: str = REASON_NONE
    target_app: str = ""
    target_pid: int = 0
    #: The session the run was started for.
    session_key: str = ""
    #: Whether the run's work is still open: set by an ask, cleared when its turn ended and
    #: nothing it started still works.
    turn_open: bool = False
    #: Sub-agents of the run, or their report, still work past a turn of its chat, or an
    #: approval card of it is still open. On a run the person stopped: that Stop is still
    #: ending them, so no ask is taken.
    helpers: bool = False
    #: The run ends with its chat's turn, whatever still works.
    ends_with_turn: bool = False
    #: The run's own number: an ask that joins keeps it, every other ask takes the next. A run
    #: that was set aside still has its own when it goes on.
    #: What outlives a call (the watch, a Stop's work) moves only the run it names.
    run_id: int = 0
    #: The verbs that wait for the person, oldest first: each one's own mark, and its app's name.
    waiting: tuple[tuple[object, str], ...] = ()
    #: Bumped by every ask and every Resume, so a call of an older run is told apart.
    generation: int = 0
    #: Bumped by every stop (the person's, or Computer Use turned off), also with no run, so an
    #: ask can tell that one landed before its words' turn started the run.
    stops: int = 0
    #: When the newest Stop was pressed, by this computer's wall clock, also one that came in too
    #: late for the run of now: an ask that was made after it is not ended by it.
    pressed: float = 0.0
    #: The same for every pause.
    pauses: int = 0
    #: The windows (``AppRef.window_key``) this ask has tried a ``sky_click`` on.
    sky_clicked: frozenset[str] = frozenset()

    def as_payload(self) -> dict[str, str | bool | int]:
        """The ``run`` object of the routes' ``State``; ``helpers`` and ``waiting``, an app's
        name, are there while it is so."""
        reason = REASON_PERSON if self.reason == REASON_VOICE else self.reason
        run = {"state": self.state, "reason": reason, "target_app": self.target_app}
        run |= {"waits_in": self.waiting[-1][1]} if self.waiting else {}
        return {**run, "stops": self.stops, **({"helpers": True} if self.helpers else {})}


def _belongs(run: RunState, root_key: "str | None") -> bool:
    """Whether a caller whose desktop root is *root_key* belongs to *run*."""
    return bool(run.session_key) and isinstance(root_key, str) and root_key == run.session_key


def _read_idle(event_type: int) -> float:
    from kiro_crew.computer_use import macos_ffi

    return macos_ffi.seconds_since_input(event_type)


def presses_so_far() -> "int | None":
    """How often a key or a mouse button went down in this login session, or ``None``.

    A key such as Shift counts as it comes up too. The panel compares two answers, to know
    whether anything was pressed in between. A press the gateway posted itself is not told
    apart, so it counts: the panel then takes the keyboard for gone. Never raises.
    """
    from kiro_crew.computer_use import macos_ffi

    try:
        return sum(
            macos_ffi.inputs_so_far(one) for one in (*PRESS_EVENT_TYPES, CG_EVENT_FLAGS_CHANGED)
        )
    except Exception:
        logger.debug("desktop agent press count failed", exc_info=True)
        return None


def count_presses() -> "tuple[int, ...]":
    """How often each of :data:`COUNTED_EVENT_TYPES` has been made so far, in each table of the
    person's input, or ``()`` when that cannot be told. Never raises."""
    from kiro_crew.computer_use import macos_ffi

    try:
        return tuple(
            macos_ffi.inputs_so_far(kind, table)
            for table in macos_ffi.INPUT_SOURCE_STATES
            for kind in COUNTED_EVENT_TYPES
        )
    except Exception:
        logger.debug("press count read failed", exc_info=True)
        return ()


def _holds_button() -> bool:
    """Whether a mouse button is held down now. With no answer the idle times alone decide."""
    from kiro_crew.computer_use import macos_ffi

    try:
        return macos_ffi.mouse_button_down()
    except Exception:
        logger.debug("mouse button read failed", exc_info=True)
        return False


def _probe_frontmost(pid: int) -> "bool | None":
    from kiro_crew.computer_use import apps_macos

    answer = apps_macos.is_frontmost(pid)
    if answer is None and pid > 0 and not platform_compat.pid_exists(pid):
        return False  # an app that quit is in front of nothing
    return answer


class _OwnPosts:
    """The hold's witness of one pointer-moving call's HID posts (:mod:`.hid_witness`)."""

    def __init__(self, hold: "Hold") -> None:
        self._hold = hold
        self._before: "float | None" = None

    def before_post(self, event_type: int) -> None:
        self._before = self._hold._before_post(event_type)

    def posted(self, event_type: int) -> None:
        before, self._before = self._before, None
        if before is not None:
            self._hold._posted(event_type, before)


class Hold:
    """The latch, its listener, the person's input and the gateway's own posts."""

    def __init__(
        self,
        *,
        idle_reader: "IdleReader | None" = None,
        press_counter: "PressCounter | None" = None,
        frontmost: "FrontmostProbe | None" = None,
        clock: "Clock | None" = None,
        wait: "Callable[[float], None]" = time.sleep,
    ) -> None:
        self._idle_reader: IdleReader = idle_reader or _read_idle
        # One source of input: a hold on given idle times asks this Mac nothing.
        given = idle_reader is not None
        self._holds_button = (lambda: False) if given else _holds_button
        self.count_presses: PressCounter = press_counter or (tuple if given else count_presses)
        self._frontmost: FrontmostProbe = frontmost or _probe_frontmost
        self._clock: Clock = clock or time.monotonic
        self._wait = wait
        self._lock = threading.Lock()
        self._state = RunState()
        #: The runs set aside at their open card (:meth:`start_run`), oldest first.
        self._aside: tuple[RunState, ...] = ()
        #: The numbers of the last :data:`LOST_KEPT` runs that ended since nobody could tell of
        #: their sub-agents.
        self._lost: tuple[int, ...] = ()
        #: The number of the newest run.
        self._newest = 0
        self._listener: "Callable[[RunState], None] | None" = None
        #: Each HID event the gateway posted: ``(event_type, from, to)``, the moments
        #: just before the post and when it returned, widened by
        #: :data:`OWN_POST_TOLERANCE_SECS` each way.
        self._own_posts: tuple[tuple[int, float, float], ...] = ()
        #: The person's events read just before a post that hid them: ``(event_type, at)``.
        self._seen_person: tuple[tuple[int, float], ...] = ()
        #: One token per pointer-moving call still in flight.
        self._own_open: frozenset[object] = frozenset()
        #: The presses that a panel mark came with, oldest first: ``(event_type, at)``.
        self._marks: "tuple[tuple[int, float], ...]" = ()
        #: The same of the presses the gateway posted, each by the moment before its post.
        self._own_presses: "tuple[tuple[int, float], ...]" = ()

    # ── reads ──

    def snapshot(self) -> RunState:
        """The current latch. Lock-free."""
        return self._state

    def is_aside(self, root_key: "str | None") -> bool:
        """Whether the run of the desktop chat *root_key* is set aside. Its card can be answered
        and what it asks next draws a card; its mutating verbs are refused. Lock-free."""
        return any(_belongs(run, root_key) for run in self._aside)

    def aside(self) -> tuple[RunState, ...]:
        """The runs that are set aside, oldest first. Lock-free."""
        return self._aside

    def is_open(self, run_id: int) -> bool:
        """Whether run *run_id* is not over: it is the run, or it is set aside."""
        run = self._state
        return (run.turn_open and run.run_id == run_id) or any(
            aside.run_id == run_id for aside in self._aside
        )

    def was_lost(self, run_id: int) -> bool:
        """Whether run *run_id* ended with :data:`REASON_UNREADABLE`, also when it was set aside
        or another run came since."""
        return run_id in self._lost

    def refusal_for(self, tool_name: str, root_key: "str | None") -> "str | None":
        """The latch's refusal for a desktop session's *tool_name*, or ``None``.

        *root_key* is the caller's desktop root (:func:`.identity.desktop_root`):
        ``None`` or ``""`` when it has none that can be named.

        Reads always answer. A mutating verb answers only while the run is
        ``running`` and *root_key* is the session it was started for; any other root
        is refused as a request that has ended, whatever the state. Never raises.
        """
        return self.run_refusal(root_key) if tool_name in MUTATING_TOOLS else None

    def run_refusal(self, root_key: "str | None") -> "str | None":
        """The latch's refusal for an act of *root_key*'s run, or ``None``. Never raises."""
        run = self._state
        if not _belongs(run, root_key):
            return REFUSAL_NOT_RUNNING
        state = run.state
        if state == RUN_STOPPED:
            return REFUSAL_STOPPED
        if state == RUN_PAUSED:
            return REFUSAL_PAUSED
        if state != RUN_RUNNING:
            return REFUSAL_NOT_RUNNING
        return None

    def input_readable(self) -> bool:
        """Whether the person's input can be read, so that a run would wait for them. Never
        raises."""
        try:
            idle = [float(self._idle_reader(event_type)) for event_type in HANDS_EVENT_TYPES]
        except Exception:
            return False
        return all(0 <= seconds < float("inf") for seconds in idle)

    def _hands(self, now: float) -> "tuple[dict[int, float], set[int]]":
        """When the person's newest input of each kind of :data:`HANDS_EVENT_TYPES` was, and the
        kinds whose newest is the panel's."""
        made, press = self._presses(now)
        panels = dict(self._marks)  # the newest of each kind
        marked = {
            down
            for down in set(press.values()) & panels.keys()
            if abs(made[down] - panels[down]) <= PANEL_MARK_SECS
        }
        return made, {kind for kind, down in press.items() if down in marked}

    def _presses(self, now: float) -> "tuple[dict[int, float], dict[int, int]]":
        """When the person's newest input of each kind was, and the kind of the press it belongs
        to: a drag goes with the button that went down before it."""
        made: "dict[int, float]" = {}
        for kind in HANDS_EVENT_TYPES:
            at = self._newest_person_input((kind,), now)
            if at is not None:
                made[kind] = at
        press = {kind: _DOWN_OF.get(kind, kind) for kind in made}
        for kind, down in press.items():
            if made.get(down, now + 1) > made[kind]:
                press[kind] = kind  # its button went down again since
        return made, press

    def person_there(self, pid: int, beside: "Callable[[], bool]" = lambda: False) -> bool:
        """Whether the person's hands were on the app *pid*, which is in front, under
        :data:`HANDS_QUIET_SECS` ago, or still hold a mouse button, as in a selection. *beside*:
        asked last, whether the verb is for another window than the one that has the keys and
        needs neither the keys nor the pointer. It says nothing of the mouse, which can be in a
        window that has not the keys, so it excuses typing alone."""
        now = self._clock()
        made, panels = self._hands(now)
        lately = {
            kind for kind, at in made.items() if kind not in panels and now - at < HANDS_QUIET_SECS
        }
        mouse = [kind for kind in MOUSE_EVENT_TYPES if kind in made]
        # A button held down on the panel is no hand in the app.
        holds = self._holds_button() and not (mouse and max(mouse, key=made.__getitem__) in panels)
        if not lately and not holds:
            return False  # most calls end here, with no word to the app
        if self._app_frontmost(pid) is False:
            return False
        return holds or not lately.isdisjoint(MOUSE_EVENT_TYPES) or not beside()

    def point_refusal(
        self,
        pid: int,
        read_at: float,
        in_front: bool = False,
        presses: "tuple[int, ...] | None" = None,
        beside: "Callable[[], bool]" = lambda: False,
        came: "Callable[[], bool]" = lambda: False,
    ) -> "str | None":
        """:data:`REFUSAL_POINT_OLD` when the person did anything in the app *pid* since
        *read_at*, a scroll too: a point chosen from that read can be on something else now.
        Input made while another app is in front counts too when *pid* was *in_front* as that
        read began: they may have changed it before they went. *presses*: what that read
        counted (:func:`count_presses`); with ``None`` the idle times alone say it. *came*: asked of
        an app that is behind, then and now, whether they were in it meanwhile. *beside* excuses
        typing alone, as in :meth:`person_there`."""
        now = self._clock()
        made, panels = self._hands(now)
        lately = {kind for kind, at in made.items() if kind not in panels and at > read_at}
        scrolled = self._newest_person_input((CG_EVENT_SCROLL_WHEEL,), now)  # it has no mark
        if scrolled is not None and scrolled > read_at:
            lately.add(CG_EVENT_SCROLL_WHEEL)
        lately |= self._pressed_since(presses, read_at)
        if not lately:
            return None
        if not in_front and self._app_frontmost(pid) is False and not came():
            return None
        return None if lately == {CG_EVENT_KEY_DOWN} and beside() else REFUSAL_POINT_OLD

    def _pressed_since(self, presses: "tuple[int, ...] | None", read_at: float) -> "set[int]":
        """The kinds of which there were more presses since a read that counted *presses* than
        those on the panel and the gateway's own. A click on the panel hides the one before it
        from the idle times, but not from the count. A count that is not there, and a press that
        may be from before the read, are taken for the person's."""
        if presses is None:
            return set()
        now = self.count_presses()
        if not presses or len(now) != len(presses):
            return set(COUNTED_EVENT_TYPES)
        ours = Counter(kind for kind, at in self._marks if at > read_at + PANEL_MARK_SECS)
        ours += Counter(kind for kind, at in self._own_presses if at > read_at)
        kinds = [_DOWN_OF.get(kind, kind) for kind in COUNTED_EVENT_TYPES]
        kinds *= len(presses) // len(kinds)
        counts = zip(kinds, presses, now)
        return {kind for kind, old, new in counts if new - old > ours[kind] or new < old}

    def wait_for_person(
        self,
        app: str,
        pid: int,
        refusal: "Callable[[], str | None]",
        beside: "Callable[[], bool]" = lambda: False,
    ) -> "str | None":
        """BLOCKING, for :data:`HANDS_WAIT_SECS` at most. ``None`` once the person's hands are
        off the app (:meth:`person_there`), or why the verb may not act: *refusal*'s answer,
        which is asked again all the while, or that they are still there."""
        mine = (object(), app)
        ends: "float | None" = None
        try:
            while (why := refusal()) is None and self.person_there(pid, beside):
                if ends is None:
                    if not self._add_waiting(mine):
                        return REFUSAL_PERSON_THERE
                    ends = self._clock() + HANDS_WAIT_SECS
                elif self._clock() >= ends:
                    return REFUSAL_PERSON_THERE
                self._wait(POLL_INTERVAL_SECS)
            return why
        finally:
            if ends is not None:
                with self._lock:
                    before = self._state
                    left = tuple(one for one in before.waiting if one is not mine)
                    after = self._state = replace(before, waiting=left)
                self._changed(before, after)

    def _add_waiting(self, mine: tuple[object, str]) -> bool:
        with self._lock:
            before = self._state
            if len(before.waiting) >= HANDS_WAITERS:
                return False
            after = self._state = replace(before, waiting=(*before.waiting, mine))
        self._changed(before, after)
        return True

    def pointer_refusal(self, *, mine: bool = False) -> "str | None":
        """:data:`REFUSAL_PERSON_ACTIVE` while the person's input is under a second old.

        :data:`REFUSAL_POINTER_BUSY` while another pointer-moving call is in flight:
        two calls would move the one pointer at once. *mine*: the call that asks is in flight.
        """
        try:
            if len(self._own_open) > mine:
                return REFUSAL_POINTER_BUSY
            now = self._clock()
            newest = self._newest_person_input(POINTER_RULE_EVENT_TYPES, now)
            if newest is not None and now - newest < POINTER_IDLE_SECS:
                return REFUSAL_PERSON_ACTIVE
            return None
        except Exception:
            logger.debug("desktop agent pointer rule read failed", exc_info=True)
            return REFUSAL_PERSON_ACTIVE

    def sky_click_tried(self, window: str) -> bool:
        """Whether this ask has tried ``sky_click`` on *window*."""
        return window in self._state.sky_clicked

    # ── transitions ──

    def set_listener(self, listener: "Callable[[RunState], None] | None") -> None:
        """Call *listener* with the new :class:`RunState` after every change."""
        self._listener = listener

    def start_run(
        self,
        session_key: str,
        *,
        seen: "tuple[int, int] | None" = None,
        ends_with_turn: bool = False,
        past: int = 0,
        asked: bool = True,
    ) -> RunState:
        """An ask: the run is ``running`` for *session_key*.

        On the chat whose run still works, the ask joins that run: its sub-agents stay
        known, and one the person had paused goes on.

        *seen*: :attr:`RunState.stops` and :attr:`RunState.pauses` when the ask arrived. One
        since then wins: nothing changes, and the latch is answered as it is. So does a run
        whose sub-agents still work for another chat, or that a Stop is still ending.
        *ends_with_turn*: the panel that asked shows no Stop past the chat's turn. *past*: the
        running run that an open card alone keeps, which this one goes before: it is set aside.
        Not *asked*: the run that was set aside for this chat goes on under its own number, and
        a pause that is on stays on.
        """
        with self._lock:
            before = self._state
            if seen is not None and (before.stops, before.pauses) != seen:
                return before
            others = before.helpers and not _belongs(before, session_key)
            goes_past = others and before.run_id == past and before.state == RUN_RUNNING
            if before.helpers and before.state == RUN_STOPPED or others and not goes_past:
                return before
            own = [run.run_id for run in self._aside if _belongs(run, session_key) and not asked]
            aside = (*self._aside, before) if goes_past else self._aside
            self._aside = tuple(run for run in aside if not _belongs(run, session_key))
            joins = (
                before.turn_open
                and before.state in (RUN_RUNNING, RUN_PAUSED)
                and _belongs(before, session_key)
            )
            number = before.run_id if joins else own[0] if own else self._newest + 1
            self._newest = max(self._newest, number)
            stays_paused = not asked and before.state == RUN_PAUSED
            self._state = RunState(
                state=RUN_PAUSED if stays_paused else RUN_RUNNING,
                reason=before.reason if stays_paused else REASON_NONE,
                session_key=str(session_key or ""),
                turn_open=True,
                helpers=before.helpers and joins,
                run_id=number,
                generation=before.generation + 1,
                stops=before.stops,
                pressed=before.pressed,
                pauses=before.pauses,
                ends_with_turn=ends_with_turn,
            )
            after = self._state
        return self._changed(before, after)

    def stop(
        self, reason: str = REASON_PERSON, *, ending: bool = False, pressed: "float | None" = None
    ) -> RunState:
        """Stop the run: every mutating verb is refused until the next ask. *ending*: the
        caller ends the run's work and says when it is done (:meth:`stop_done`). *pressed*: when
        the person pressed it, now where it does not say."""
        at = time.time() if pressed is None else pressed
        with self._lock:
            before = self._state
            self._state = replace(
                before,
                state=RUN_STOPPED,
                reason=reason,
                helpers=ending,
                stops=before.stops + 1,
                pressed=max(before.pressed, at),
            )
            after = self._state
        return self._changed(before, after)

    def stop_pressed(self, at: float) -> None:
        """A Stop was pressed at *at*, before the run of now was asked for: that one goes on, and
        an ask from before the press that is still being read does not start."""
        with self._lock:
            self._state = replace(self._state, pressed=max(self._state.pressed, at))

    def pause(self, reason: str = REASON_PERSON, *, waits: bool = False) -> RunState:
        """Pause a running run. Any other state is left as it is, and an ask whose run has
        not started does not start one. *waits*: requests wait behind the run, and the pause is
        theirs too where that run is over."""
        with self._lock:
            before = self._state
            self._state = replace(before, pauses=before.pauses + 1)
            over = not (before.turn_open or before.helpers) and before.state != RUN_PAUSED
            if before.state == RUN_RUNNING or waits and over:
                self._state = replace(self._state, state=RUN_PAUSED, reason=reason)
            after = self._state
        return self._changed(before, after)

    def resume(self) -> RunState:
        """Resume a paused run: running while its turn is open, else idle."""
        with self._lock:
            before = self._state
            if before.state == RUN_PAUSED:
                if before.turn_open:
                    self._state = replace(
                        before,
                        state=RUN_RUNNING,
                        reason=REASON_NONE,
                        generation=before.generation + 1,
                    )
                else:
                    self._state = replace(before, state=RUN_IDLE, reason=REASON_NONE)
            after = self._state
        return self._changed(before, after)

    def stop_done(self, run_id: int) -> RunState:
        """What the person's Stop of run *run_id* had to end has ended: asks are taken again."""
        with self._lock:
            before = self._state
            if before.state == RUN_STOPPED and before.run_id == run_id:
                self._state = replace(before, turn_open=False, helpers=False)
            after = self._state
        return self._changed(before, after)

    def turn_left_helpers(self, run_id: int) -> RunState:
        """A turn of run *run_id*'s chat ended and its helpers still work: the run stays as
        it is."""
        with self._lock:
            before = self._state
            if before.run_id == run_id and before.state in (RUN_RUNNING, RUN_PAUSED):
                self._state = replace(before, helpers=True)
            after = self._state
        return self._changed(before, after)

    def turn_ended(
        self, session_key: str, *, reason: str = REASON_DONE, run_id: "int | None" = None
    ) -> RunState:
        """The run's work ended: a running run is over for *reason*, and a paused one too when
        nobody could tell; else paused or stopped stay. *run_id*: only that run. One that is set
        aside is over too."""
        with self._lock:
            before = self._state
            ends = {
                run.run_id
                for run in (*self._aside, before)
                if run.turn_open and _belongs(run, session_key) and run_id in (None, run.run_id)
            }
            self._aside = tuple(run for run in self._aside if run.run_id not in ends)
            if reason == REASON_UNREADABLE:
                self._lost = (*self._lost, *ends)[-LOST_KEPT:]
            if not before.session_key or session_key != before.session_key:
                return before
            if run_id is not None and run_id != before.run_id:
                return before
            if before.state == RUN_STOPPED and before.helpers:
                return before  # the Stop that is ending it says when
            over = replace(before, turn_open=False, helpers=False)
            if before.state == RUN_RUNNING or (
                before.state == RUN_PAUSED and reason == REASON_UNREADABLE
            ):
                over = replace(over, state=RUN_IDLE, reason=reason)
            self._state = over
            after = self._state
        return self._changed(before, after)

    def computer_use_off(self) -> RunState:
        """Computer Use was turned off: a running or paused run is stopped. It counts as a
        stop with no run too, for an ask whose run has not started. None is set aside any more."""
        now = time.time()
        with self._lock:
            before = self._state
            self._aside = ()
            self._state = replace(before, stops=before.stops + 1, pressed=max(before.pressed, now))
            if before.state in (RUN_RUNNING, RUN_PAUSED):
                self._state = replace(
                    self._state,
                    state=RUN_STOPPED,
                    reason=REASON_COMPUTER_USE_OFF,
                    helpers=False,
                )
            after = self._state
        return self._changed(before, after)

    def note_target(self, name: str, pid: int) -> RunState:
        """Record the app a desktop session's mutating verb is about to act on."""
        with self._lock:
            before = self._state
            self._state = replace(before, target_app=str(name or ""), target_pid=int(pid or 0))
            after = self._state
        return self._changed(before, after)

    def note_sky_click(self, window: str, generation: int) -> None:
        """A ``sky_click`` on *window*, let through in *generation*, was sent or cannot be."""
        with self._lock:
            run = self._state
            if run.generation == generation:
                self._state = replace(run, sky_clicked=run.sky_clicked | {window})

    def now(self) -> float:
        """The moment by the clock of the hold."""
        return self._clock()

    def note_panel_input(self, arrived: "float | None" = None) -> None:
        """A click or key down on Kiro Crew's own panel: the newest press is that one. Keep it,
        so that :meth:`person_there` tells it from input to the app. *arrived*: :meth:`now` as
        its mark came in, where a thread asks macOS later; a press since is not the panel's.
        Never raises."""
        try:
            now = self._clock()
            arrived = now if arrived is None else arrived
            made, press = self._presses(now)
            known = (kind for kind, at in made.items() if at <= arrived + PANEL_MARK_SECS)
            newest = max(known, key=made.__getitem__, default=None)
            if newest is not None and arrived - made[newest] <= PANEL_MARK_LATE_SECS:
                kind = press[newest]
                with self._lock:
                    before = dict(self._marks).get(kind)
                    if before is None or abs(made[kind] - before) > PANEL_MARK_SECS:
                        self._marks = (*self._marks, (kind, made[kind]))[-PANEL_MARKS_KEPT:]
        except Exception:
            logger.debug("desktop agent panel mark failed", exc_info=True)

    def reset(self) -> None:
        """Back to a fresh idle latch with no listener (tests, teardown)."""
        with self._lock:
            self._state = RunState()
            self._aside = ()
            self._lost = ()
            self._newest = 0
            self._own_posts = ()
            self._seen_person = ()
            self._own_open = frozenset()
            self._marks = self._own_presses = ()
        self._listener = None

    # ── the gateway's own input ──

    @contextmanager
    def own_input(self) -> Iterator[None]:
        """Count as the gateway's own the HID events posted inside this block, and only those.

        Opened around every pointer-moving call (a ``global`` click or drag). The
        block claims nothing by itself: the poster tells the hold each event just
        before and just after it goes out (:mod:`kiro_crew.computer_use.hid_witness`),
        and only those events are the gateway's. While the block is open another
        pointer-moving call is refused (:meth:`pointer_refusal`).
        """
        token = object()
        try:
            with self._lock:
                self._own_open = self._own_open | {token}
        except Exception:
            logger.debug("desktop agent own-input mark failed", exc_info=True)
        try:
            with hid_witness.witnessing(_OwnPosts(self)):
                yield
        finally:
            try:
                with self._lock:
                    self._own_open = self._own_open - {token}
            except Exception:
                logger.debug("desktop agent own-input close failed", exc_info=True)

    def _before_post(self, event_type: int) -> float:
        """Just before the gateway posts *event_type*: keep the person's newest one.

        The post is about to hide it from the idle time, which names only the newest
        event of a type. Answers the moment the post's own window starts. A read that
        fails keeps an input made now, as every failed read counts.
        """
        now = self._clock()
        try:
            idle = float(self._idle_reader(event_type))
            at = now - idle if idle == idle and 0 <= idle < float("inf") else now
        except Exception:
            at = now
        with self._lock:
            if not self._is_own(event_type, at):
                kept = self._prune_own_locked(now)
                self._seen_person = kept + ((int(event_type), at),)
        return now

    def _posted(self, event_type: int, before: float) -> None:
        """The gateway's post of *event_type*, begun at *before*, returned now."""
        now = self._clock()
        with self._lock:
            self._own_posts = self._own_posts + (
                (
                    int(event_type),
                    min(before, now) - OWN_POST_TOLERANCE_SECS,
                    now + OWN_POST_TOLERANCE_SECS,
                ),
            )
            self._prune_own_locked(now)
            if event_type in _DOWN_OF.values():
                self._own_presses = (*self._own_presses, (event_type, before))[-PANEL_MARKS_KEPT:]

    def _prune_own_locked(self, now: float) -> tuple[tuple[int, float], ...]:
        """Drop the posts and kept inputs no read can need; answers the kept inputs."""
        floor = now - HANDS_QUIET_SECS
        # The newest of each kind, however old: a point is judged by them (:meth:`point_refusal`).
        last = {post[0]: post for post in self._own_posts}
        self._own_posts = tuple(
            post for post in self._own_posts if post[2] >= floor or last[post[0]] is post
        )
        newest: dict[int, float] = {}
        for kind, at in self._seen_person:
            newest[kind] = max(at, newest.get(kind, at))
        self._seen_person = tuple(newest.items())
        return self._seen_person

    def _is_own(self, event_type: int, at: float) -> bool:
        """Whether an event of *event_type* at *at* is one the gateway posted."""
        if event_type not in OWN_INPUT_EVENT_TYPES:
            return False
        return any(
            posted == event_type and before <= at <= after
            for posted, before, after in self._own_posts
        )

    def _app_frontmost(self, pid: int) -> "bool | None":
        if pid <= 0:
            return None
        try:
            answer = self._frontmost(pid)
        except Exception:
            return None
        return answer if isinstance(answer, bool) else None

    def _newest_person_input(self, types: tuple[int, ...], now: float) -> "float | None":
        """When the person's newest input of *types* happened, or ``None`` for none.

        A read that raises or answers anything but a finite, non-negative number of
        seconds counts as input made *now*. An event the gateway posted is not the
        person's; an event of theirs a post hid from the idle time still is.
        """
        newest: "float | None" = None
        for event_type in types:
            try:
                idle = float(self._idle_reader(event_type))
            except Exception:
                return now
            if idle != idle or idle in (float("inf"), float("-inf")) or idle < 0:
                return now
            at = now - idle
            if not self._is_own(event_type, at) and (newest is None or at > newest):
                newest = at
        for event_type, at in self._seen_person:
            if event_type in types and (newest is None or at > newest):
                newest = at
        return newest

    # ── helpers ──

    def _changed(self, before: RunState, after: RunState) -> RunState:
        if after.as_payload() == before.as_payload() and after.session_key == before.session_key:
            return after
        listener = self._listener
        if listener is not None:
            try:
                listener(after)
            except Exception:
                logger.debug("desktop agent hold listener failed", exc_info=True)
        return after


_HOLD = Hold()


def get_hold() -> Hold:
    """The gateway's one hold."""
    return _HOLD


__all__ = [
    "COUNTED_EVENT_TYPES",
    "HANDS_EVENT_TYPES",
    "HANDS_QUIET_SECS",
    "HANDS_WAITERS",
    "HANDS_WAIT_SECS",
    "OWN_INPUT_EVENT_TYPES",
    "OWN_POST_TOLERANCE_SECS",
    "PANEL_MARK_SECS",
    "POINTER_IDLE_SECS",
    "POINTER_RULE_EVENT_TYPES",
    "POLL_INTERVAL_SECS",
    "PRESS_EVENT_TYPES",
    "REASON_COMPUTER_USE_OFF",
    "REASON_DONE",
    "REASON_NONE",
    "REASON_PERSON",
    "REASON_UNREADABLE",
    "REFUSAL_CLICK_BEHIND",
    "REFUSAL_CLICK_UNSURE",
    "REFUSAL_CODE_NOT_RUNNING",
    "REFUSAL_NOT_RUNNING",
    "REFUSAL_PAUSED",
    "REFUSAL_PERSON_ACTIVE",
    "REFUSAL_PERSON_THERE",
    "REFUSAL_POINTER_BUSY",
    "REFUSAL_POINT_OLD",
    "REFUSAL_STOPPED",
    "RUN_IDLE",
    "RUN_PAUSED",
    "RUN_REASONS",
    "RUN_RUNNING",
    "RUN_STATES",
    "RUN_STOPPED",
    "Hold",
    "RunState",
    "get_hold",
    "presses_so_far",
]
