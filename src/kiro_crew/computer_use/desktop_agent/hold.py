"""The hold on the desktop agent's run: one latch, the takeover poll, the pointer rule.

**The latch.** One per gateway (the owner's), in one of four states. A desktop
session's mutating verb runs only while it is ``running`` and the caller belongs to
that run: a run the person started from the panel, with its Stop and its takeover
pause in reach. The run is the one desktop chat the ask started it for
(:attr:`RunState.session_key`); a caller belongs to it when its desktop root (the
desktop chat it is, or is a sub-agent of; see :mod:`.identity`) is that chat. Every
other desktop session (an earlier desktop chat, its sub-agents, a caller whose root
cannot be named) is refused with :data:`REFUSAL_NOT_RUNNING` in every state, as a
request that has ended. Reads always answer.

* ``running``: the person's ask started a run (:meth:`Hold.start_run`). Nothing is refused,
  and the takeover poll runs. Nothing but an ask starts one.
* ``idle``: no run: before the first ask, once the run's work ended, or after a Resume
  that came after it. Every mutating verb is refused with :data:`REFUSAL_NOT_RUNNING`:
  it would act with no Stop on screen and no takeover pause.
* ``paused``: the person paused it, or took an app it drove back (reason
  ``takeover``). Every mutating verb is refused with :data:`REFUSAL_PAUSED` until
  Resume.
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

**The takeover poll.** While the latch is ``running``, a daemon thread reads
``CGEventSourceSecondsSinceLastEventType`` on the HID system state and the combined
session state (a person who controls the Mac over Screen Sharing shows only there) every
:data:`POLL_INTERVAL_SECS`, once per type in :data:`TAKEOVER_EVENT_TYPES` (key down,
the three mouse-button downs, scroll wheel). It never reads the any-event type, and
mouse moves never pause. Every app the run has driven is watched, not only the latest
(:attr:`RunState.driven`). Input newer than the run's start, its last Resume, the
moment the first of those apps was named and every input already decided is first
noticed at a poll, and decided once
:data:`PANEL_INPUT_SETTLE_SECS` have passed since then. It is the panel's when a panel
mark (:meth:`Hold.note_panel_input`) arrived after it, or at most
``PANEL_INPUT_SETTLE_SECS`` before it: it is passed over and nothing pauses. Otherwise,
while an app the run drove, and named before that input, is frontmost, it pauses the
whole run with reason ``takeover``, naming the app known to be in front before one nobody
can tell about; the pause is sticky. Input decided while another app
is frontmost is passed over too. A frontmost answer of ``None`` counts as
frontmost unless the app has quit, and a read that fails counts as input made now. Before any mutating verb
has named a target, nothing pauses. The thread stops when the latch leaves
``running``, so nothing polls while idle.

**Kiro Crew's own panel.** Showing the panel does not activate Kiro Crew, so the
target stays frontmost and a key down typed into the panel shows in the same idle
times as the person's own. A click in the panel does activate Kiro Crew, as a rule:
the target is then not frontmost, so the click is passed over like any input
made while another app is in front. For a key down, and a click that leaves the
target frontmost (one on a panel that was not the key window), the panel posts a mark
(``POST /api/computer-use/desktop-agent/panel-input``), and only a mark tells its
input from the person's: no mark, or one that arrives too late, means a pause. A mutating verb
never slips through while input is still settling: :meth:`Hold.refusal_for` notices
new input itself, waits at most what is left of the settle time for the poll to
decide it, and then decides it itself before it answers. A decision that breaks
there pauses the run.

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
posted to the HID tap, so they always count as the person's. A post and a kept input
stay while a read can still need them (:meth:`Hold._input_floor_locked`), however many
calls came after, because an idle time names the last event of its type however old.

Writes are lock-guarded; reads take a frozen :class:`RunState` swapped in one
assignment, so they need no lock. Listeners are called outside the lock. No public
method raises. The idle reader, the frontmost probe, the clock and the settle wait are
injected, so tests drive it without a Mac.
"""

from __future__ import annotations

import logging
import threading
import time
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
REASON_TAKEOVER = "takeover"
REASON_COMPUTER_USE_OFF = "computer_use_off"
REASON_DONE = "done"
#: The turn is over and whether its sub-agents still work could not be read.
REASON_UNREADABLE = "activity_unreadable"
#: How many of the runs that ended so are told apart from the others.
LOST_KEPT = 16
RUN_REASONS: tuple[str, ...] = (
    REASON_NONE,
    REASON_PERSON,
    REASON_TAKEOVER,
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
CG_EVENT_RIGHT_MOUSE_DOWN = 3
CG_EVENT_MOUSE_MOVED = 5
CG_EVENT_LEFT_MOUSE_DRAGGED = 6
CG_EVENT_RIGHT_MOUSE_DRAGGED = 7
CG_EVENT_KEY_DOWN = 10
CG_EVENT_SCROLL_WHEEL = 22
CG_EVENT_OTHER_MOUSE_DOWN = 25
CG_EVENT_OTHER_MOUSE_DRAGGED = 27

#: A key such as Shift that goes down or up. It is no key-down.
CG_EVENT_FLAGS_CHANGED = 12

#: A key or a mouse button that goes down.
PRESS_EVENT_TYPES: tuple[int, ...] = (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_OTHER_MOUSE_DOWN,
)
#: What pauses a run: the person pressing a key, a mouse button, or scrolling.
TAKEOVER_EVENT_TYPES: tuple[int, ...] = PRESS_EVENT_TYPES + (CG_EVENT_SCROLL_WHEEL,)
#: What refuses a pointer-moving verb: all of the above, and the mouse moving.
POINTER_RULE_EVENT_TYPES: tuple[int, ...] = TAKEOVER_EVENT_TYPES + (
    CG_EVENT_MOUSE_MOVED,
    CG_EVENT_LEFT_MOUSE_DRAGGED,
    CG_EVENT_RIGHT_MOUSE_DRAGGED,
    CG_EVENT_OTHER_MOUSE_DRAGGED,
)
#: What a ``global`` click or drag posts to the HID event tap, so the only types an
#: own-input window can claim: the three button downs and the three drags.
OWN_INPUT_EVENT_TYPES: frozenset[int] = frozenset(
    {
        CG_EVENT_LEFT_MOUSE_DOWN,
        CG_EVENT_RIGHT_MOUSE_DOWN,
        CG_EVENT_OTHER_MOUSE_DOWN,
        CG_EVENT_LEFT_MOUSE_DRAGGED,
        CG_EVENT_RIGHT_MOUSE_DRAGGED,
        CG_EVENT_OTHER_MOUSE_DRAGGED,
    }
)

POLL_INTERVAL_SECS = 0.075
POINTER_IDLE_SECS = 1.0
#: How far from a post's own moments the time its idle time names may sit: the HID
#: system takes the event in just after ``CGEventPost`` returns (measured on macOS 26:
#: 0.04 to 7 ms after the call began), and a read rounds.
OWN_POST_TOLERANCE_SECS = 0.05
#: How long new input waits, from when it is first noticed, for the panel's mark
#: before it is decided; and how much older than the input a mark may be and still
#: claim it. The panel posts its mark over loopback as the event fires, well inside it.
PANEL_INPUT_SETTLE_SECS = 0.3

IdleReader = Callable[[int], float]
FrontmostProbe = Callable[[int], "bool | None"]
Clock = Callable[[], float]
#: Waits at most the given seconds for settling input to be decided.
SettleWait = Callable[[float], None]


@dataclass(frozen=True)
class Driven:
    """An app the run acted on, and when (the hold's clock) it first named it. Input from
    before that was not made on the run's app, so it never pauses the run."""

    app: str
    pid: int
    named_at: float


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
    started_at: float = 0.0
    resumed_at: float = 0.0
    #: Every app the run has driven, oldest first; the target is one of them.
    driven: tuple[Driven, ...] = ()
    #: Bumped by every ask and every Resume, so a poll that read an older run cannot
    #: pause a newer one.
    generation: int = 0
    #: Bumped by every stop (the person's, or Computer Use turned off), also with no run, so an
    #: ask can tell that one landed before its words' turn started the run.
    stops: int = 0
    #: When the newest Stop was pressed, by this computer's wall clock, also one that came in too
    #: late for the run of now: an ask that was made after it is not ended by it.
    pressed: float = 0.0
    #: The same for every pause, the person's or a takeover.
    pauses: int = 0
    #: The windows (``AppRef.window_key``) this ask has tried a ``sky_click`` on.
    sky_clicked: frozenset[str] = frozenset()

    def as_payload(self) -> dict[str, str | bool | int]:
        """The ``run`` object of the routes' ``State``; ``helpers`` is there while it is so."""
        reason = REASON_PERSON if self.reason == REASON_VOICE else self.reason
        run = {"state": self.state, "reason": reason, "target_app": self.target_app}
        return {**run, "stops": self.stops, **({"helpers": True} if self.helpers else {})}


def _belongs(run: RunState, root_key: "str | None") -> bool:
    """Whether a caller whose desktop root is *root_key* belongs to *run*."""
    return bool(run.session_key) and isinstance(root_key, str) and root_key == run.session_key


def _takeover_floor(run: RunState) -> float:
    """Input at or before this time cannot be the person taking an app of the run back."""
    first = min((app.named_at for app in run.driven), default=0.0)
    return max(run.started_at, run.resumed_at, first)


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
    """The latch, its listeners, the takeover poller and the gateway's own posts."""

    def __init__(
        self,
        *,
        idle_reader: "IdleReader | None" = None,
        frontmost: "FrontmostProbe | None" = None,
        clock: "Clock | None" = None,
        interval: float = POLL_INTERVAL_SECS,
        settle_wait: "SettleWait | None" = None,
    ) -> None:
        self._idle_reader: IdleReader = idle_reader or _read_idle
        self._frontmost: FrontmostProbe = frontmost or _probe_frontmost
        self._clock: Clock = clock or time.monotonic
        self._interval = interval
        self._lock = threading.Lock()
        #: Notified whenever settling input is decided or the run leaves ``running``.
        self._decided = threading.Condition(self._lock)
        self._settle_wait: SettleWait = settle_wait or self._wait_for_decision
        self._state = RunState()
        #: The runs set aside at their open card (:meth:`start_run`), oldest first.
        self._aside: tuple[RunState, ...] = ()
        #: The numbers of the last :data:`LOST_KEPT` runs that ended since nobody could tell of
        #: their sub-agents.
        self._lost: tuple[int, ...] = ()
        #: The number of the newest run.
        self._newest = 0
        self._listener: "Callable[[RunState], None] | None" = None
        self._poll_stop: "threading.Event | None" = None
        self._poll_thread: "threading.Thread | None" = None
        #: Each HID event the gateway posted: ``(event_type, from, to)``, the moments
        #: just before the post and when it returned, widened by
        #: :data:`OWN_POST_TOLERANCE_SECS` each way.
        self._own_posts: tuple[tuple[int, float, float], ...] = ()
        #: The person's events read just before a post that hid them: ``(event_type, at)``.
        self._seen_person: tuple[tuple[int, float], ...] = ()
        #: One token per pointer-moving call still in flight.
        self._own_open: frozenset[object] = frozenset()
        #: When the newest panel mark arrived, or ``None`` for none.
        self._panel_mark_at: "float | None" = None
        #: Input at or before this time is decided: the panel's, or not on the target.
        self._decided_until = 0.0
        #: When undecided input was first noticed, or ``None`` while there is none.
        self._pending_since: "float | None" = None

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
        """The latch's refusal for an act of *root_key*'s run, or ``None``.

        For the run's own root it first decides any input still settling, waiting at
        most :data:`PANEL_INPUT_SETTLE_SECS`, so a takeover pauses the run before the
        act is answered. Never raises.
        """
        if not _belongs(self._state, root_key):
            return REFUSAL_NOT_RUNNING
        self._settle_takeover()
        run = self._state
        if not _belongs(run, root_key):
            # A newer ask started another chat's run while the input settled.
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
        """Whether the person's input can be read, so that taking an app back would pause a
        run. Never raises."""
        try:
            idle = [float(self._idle_reader(event_type)) for event_type in TAKEOVER_EVENT_TYPES]
        except Exception:
            return False
        return all(0 <= seconds < float("inf") for seconds in idle)

    def pointer_refusal(self) -> "str | None":
        """:data:`REFUSAL_PERSON_ACTIVE` while the person's input is under a second old.

        :data:`REFUSAL_POINTER_BUSY` while another pointer-moving call is in flight:
        two calls would move the one pointer at once.
        """
        try:
            if self._own_open:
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
        """An ask: the run is ``running`` for *session_key*, and the poll starts.

        On the chat whose run still works, the ask joins that run: its sub-agents stay
        known, the apps it has driven stay watched, and one the person had paused goes on.

        *seen*: :attr:`RunState.stops` and :attr:`RunState.pauses` when the ask arrived. One
        since then wins: nothing changes, and the latch is answered as it is. So does a run
        whose sub-agents still work for another chat, or that a Stop is still ending.
        *ends_with_turn*: the panel that asked shows no Stop past the chat's turn. *past*: the
        running run that an open card alone keeps, which this one goes before: it is set aside.
        Not *asked*: the run that was set aside for this chat goes on under its own number, and
        a pause that is on stays on.
        """
        now = self._now()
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
                driven=before.driven if joins else (),
                helpers=before.helpers and joins,
                run_id=number,
                started_at=now,
                resumed_at=now,
                generation=before.generation + 1,
                stops=before.stops,
                pressed=before.pressed,
                pauses=before.pauses,
                ends_with_turn=ends_with_turn,
            )
            after = self._state
            self._prune_own_locked(now)
            self._decided_until = 0.0
            self._clear_pending_locked()
            if not stays_paused:
                self._start_poller_locked()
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
            self._clear_pending_locked()
            self._stop_poller_locked()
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
                self._clear_pending_locked()
                self._stop_poller_locked()
            after = self._state
        return self._changed(before, after)

    def resume(self) -> RunState:
        """Resume a paused run: running while its turn is open, else idle."""
        now = self._now()
        with self._lock:
            before = self._state
            if before.state == RUN_PAUSED:
                if before.turn_open:
                    self._state = replace(
                        before,
                        state=RUN_RUNNING,
                        reason=REASON_NONE,
                        resumed_at=now,
                        generation=before.generation + 1,
                    )
                    self._prune_own_locked(now)
                    self._clear_pending_locked()
                    self._start_poller_locked()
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
                self._clear_pending_locked()
                self._stop_poller_locked()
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
                self._clear_pending_locked()
                self._stop_poller_locked()
            after = self._state
        return self._changed(before, after)

    def note_target(self, name: str, pid: int, *, since_ask: bool = False) -> RunState:
        """Record the app a desktop session's mutating verb is about to act on.

        An app the run had not driven yet is named now: only input newer than that can
        take it back. Naming one again changes nothing, so input still settling on it is
        decided as before. *since_ask*: for a run whose first window takes a moment to
        read; input since the ask counts for its first target.
        """
        now = self._now()
        target = (str(name or ""), int(pid or 0))
        with self._lock:
            before = self._state
            driven = before.driven
            if any(target) and target not in ((app.app, app.pid) for app in driven):
                first = since_ask and not (before.target_app or before.target_pid)
                driven += (Driven(*target, before.started_at if first else now),)
            self._state = replace(before, target_app=target[0], target_pid=target[1], driven=driven)
            after = self._state
        return self._changed(before, after)

    def note_sky_click(self, window: str, generation: int) -> None:
        """A ``sky_click`` on *window*, let through in *generation*, was sent or cannot be."""
        with self._lock:
            run = self._state
            if run.generation == generation:
                self._state = replace(run, sky_clicked=run.sky_clicked | {window})

    def note_panel_input(self) -> None:
        """A click or key down on Kiro Crew's own panel: keep when its mark arrived.

        Input the takeover check decides while a mark this recent is on hand is the
        panel's, not the person taking the target back. Never raises.
        """
        try:
            now = self._clock()
            with self._lock:
                self._panel_mark_at = now
        except Exception:
            logger.debug("desktop agent panel mark failed", exc_info=True)

    def reset(self) -> None:
        """Back to a fresh idle latch with no listener and no poller (tests, teardown)."""
        with self._lock:
            self._stop_poller_locked()
            self._state = RunState()
            self._aside = ()
            self._lost = ()
            self._newest = 0
            self._own_posts = ()
            self._seen_person = ()
            self._own_open = frozenset()
            self._panel_mark_at = None
            self._decided_until = 0.0
            self._clear_pending_locked()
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
            self._prune_own_locked(now)
            self._own_posts = self._own_posts + (
                (
                    int(event_type),
                    min(before, now) - OWN_POST_TOLERANCE_SECS,
                    now + OWN_POST_TOLERANCE_SECS,
                ),
            )

    def _input_floor_locked(self, now: float) -> float:
        """Input before this time is in no read: posts and kept inputs older than it go.

        The pointer rule reads input under :data:`POINTER_IDLE_SECS` old, and the
        takeover poll reads input newer than the running run's start and last Resume,
        and every later run starts after *now*.
        """
        floor = now - POINTER_IDLE_SECS
        run = self._state
        if run.state == RUN_RUNNING:
            floor = min(floor, _takeover_floor(run))
        return floor

    def _prune_own_locked(self, now: float) -> tuple[tuple[int, float], ...]:
        """Drop the posts and kept inputs no read can need; answers the kept inputs."""
        floor = self._input_floor_locked(now)
        self._own_posts = tuple(post for post in self._own_posts if post[2] >= floor)
        self._seen_person = tuple(seen for seen in self._seen_person if seen[1] >= floor)
        return self._seen_person

    def _is_own(self, event_type: int, at: float) -> bool:
        """Whether an event of *event_type* at *at* is one the gateway posted."""
        if event_type not in OWN_INPUT_EVENT_TYPES:
            return False
        return any(
            posted == event_type and before <= at <= after
            for posted, before, after in self._own_posts
        )

    # ── the takeover poll ──

    def poll_once(self) -> bool:
        """One takeover check. ``True`` when it paused the run. Never raises."""
        try:
            return self._poll_once()
        except Exception:
            logger.debug("desktop agent takeover poll failed", exc_info=True)
            return False

    def _poll_once(self) -> bool:
        return self._takeover_check(force=False)

    def _takeover_check(self, *, force: bool) -> bool:
        """Notice new input and decide it once it has settled. ``True`` when it paused.

        *force* decides input that is still settling: the caller already waited for it.
        """
        seen = self._state
        if seen.state != RUN_RUNNING or not seen.driven:
            return False
        now = self._clock()
        newest = self._newest_person_input(TAKEOVER_EVENT_TYPES, now)
        with self._lock:
            if not self._same_run_locked(seen):
                return False
            seen = self._state
            floor = max(_takeover_floor(seen), self._decided_until)
            if newest is None or newest <= floor:
                self._clear_pending_locked()
                return False
            if self._pending_since is None:
                self._pending_since = now
            settled = now >= self._pending_since + PANEL_INPUT_SETTLE_SECS
            mark = self._panel_mark_at
        if not (settled or force):
            return False
        if mark is not None and mark >= newest - PANEL_INPUT_SETTLE_SECS:
            # The panel's own click or key down.
            return self._pass_over(seen, newest)
        # The app known to be in front; else the first one nobody can tell about. A probe can
        # take long, so the first yes is the last one asked.
        taken = None
        for app in (app for app in seen.driven if app.named_at < newest):
            front = self._app_frontmost(app.pid)
            if front or (front is None and taken is None):
                taken = app
            if front:
                break
        if taken is None:
            # Made in another app: none of the run's taken back.
            return self._pass_over(seen, newest)
        with self._lock:
            before = self._state
            if not self._same_run_locked(seen) or newest <= max(
                _takeover_floor(before), self._decided_until
            ):
                return False
            # The app taken back is the one the pause names.
            self._state = replace(
                before,
                state=RUN_PAUSED,
                reason=REASON_TAKEOVER,
                pauses=before.pauses + 1,
                target_app=taken.app,
                target_pid=taken.pid,
            )
            after = self._state
            self._clear_pending_locked()
            self._stop_poller_locked()
        self._changed(before, after)
        return True

    def _pass_over(self, seen: RunState, newest: float) -> bool:
        """Decide input up to *newest* as not a takeover. Always ``False``: nothing paused."""
        with self._lock:
            if self._same_run_locked(seen):
                self._decided_until = max(self._decided_until, newest)
                self._clear_pending_locked()
        return False

    def _same_run_locked(self, seen: RunState) -> bool:
        current = self._state
        return current.state == RUN_RUNNING and current.generation == seen.generation

    def _clear_pending_locked(self) -> None:
        self._pending_since = None
        self._decided.notify_all()

    def _settle_takeover(self) -> None:
        """Decide input still settling before a mutating verb is answered. Never raises.

        Input the poll has not noticed yet is noticed here. While it settles, this waits
        at most what is left of :data:`PANEL_INPUT_SETTLE_SECS` for the poll to decide
        it, then decides it itself. A check that breaks pauses the run.
        """
        try:
            if self._takeover_check(force=False):
                return
            pending = self._pending_since
            if pending is None or self._state.state != RUN_RUNNING:
                return
            remaining = pending + PANEL_INPUT_SETTLE_SECS - self._clock()
            if remaining > 0:
                self._settle_wait(min(remaining, PANEL_INPUT_SETTLE_SECS))
            self._takeover_check(force=True)
        except Exception:
            logger.debug("desktop agent takeover check failed", exc_info=True)
            try:
                self.pause(REASON_TAKEOVER)
            except Exception:
                logger.debug("desktop agent takeover pause failed", exc_info=True)

    def _wait_for_decision(self, timeout: float) -> None:
        with self._decided:
            if self._pending_since is not None:
                self._decided.wait(timeout)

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

    def _start_poller_locked(self) -> None:
        self._stop_poller_locked()
        stop = threading.Event()
        thread = threading.Thread(
            target=self._poll_loop,
            args=(stop,),
            name="desktop-agent-takeover",
            daemon=True,
        )
        self._poll_stop, self._poll_thread = stop, thread
        try:
            thread.start()
        except Exception:
            logger.debug("desktop agent takeover poller did not start", exc_info=True)
            self._poll_stop, self._poll_thread = None, None

    def _stop_poller_locked(self) -> None:
        if self._poll_stop is not None:
            self._poll_stop.set()
        self._poll_stop, self._poll_thread = None, None

    def poller_thread(self) -> "threading.Thread | None":
        """The running poll thread, or ``None`` when nothing polls."""
        return self._poll_thread

    def _poll_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self._interval):
            if self.poll_once():
                return

    # ── helpers ──

    def _now(self) -> float:
        try:
            return self._clock()
        except Exception:
            return time.monotonic()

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
    "OWN_INPUT_EVENT_TYPES",
    "OWN_POST_TOLERANCE_SECS",
    "PANEL_INPUT_SETTLE_SECS",
    "POINTER_IDLE_SECS",
    "POINTER_RULE_EVENT_TYPES",
    "POLL_INTERVAL_SECS",
    "PRESS_EVENT_TYPES",
    "REASON_COMPUTER_USE_OFF",
    "REASON_DONE",
    "REASON_NONE",
    "REASON_PERSON",
    "REASON_TAKEOVER",
    "REASON_UNREADABLE",
    "REFUSAL_CLICK_BEHIND",
    "REFUSAL_CLICK_UNSURE",
    "REFUSAL_CODE_NOT_RUNNING",
    "REFUSAL_NOT_RUNNING",
    "REFUSAL_PAUSED",
    "REFUSAL_PERSON_ACTIVE",
    "REFUSAL_POINTER_BUSY",
    "REFUSAL_STOPPED",
    "RUN_IDLE",
    "RUN_PAUSED",
    "RUN_REASONS",
    "RUN_RUNNING",
    "RUN_STATES",
    "RUN_STOPPED",
    "TAKEOVER_EVENT_TYPES",
    "Driven",
    "Hold",
    "RunState",
    "get_hold",
    "presses_so_far",
]
