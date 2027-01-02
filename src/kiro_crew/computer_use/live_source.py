"""The Computer Use live stream's rules: when the owner's panel gets a frame, and how often.

The stream shows the owner the window a session drives, while it drives it and while
the owner watches. This module holds every rule that decides that, and nothing that
does it: it takes an injected clock, an injected sink and the facts its caller reads,
does no I/O, starts no thread and imports nothing from the dashboard. The hub
(``dashboard/computer_use_live_hub.py``) runs it on one daemon thread and calls
``ComputerUseService.live_frame`` for each :class:`Tick` it asks for.

Three parts:

* :class:`DrivingRegistry`, fed by ``screencast.frame_scope`` (a dispatch in flight),
  ``service.snapshot`` (the target window, its walk budget, and whether the model's own
  capture returned an image) and the start and end of a turn. It answers whether a
  session drives its target, which belongs to the turn that reached it.
* :class:`LiveFrame`, what one tick produced: a JPEG, or the closed reason it was held.
* :class:`LiveSource`, the start, stop, rate and flow rules. Each watched session that
  drives gets a stream of its own, up to :data:`MAX_LIVE_STREAMS` at once; a session past
  the cap is told ``busy``. The streams share one duty budget, round-robin.

A stream ENDS when a condition that needs no capture fails (Computer Use off, the
setting off, a backend that does not stream, no panel watching, nobody driving, the
macOS capture consent not yet given, a slow call, the stream cap reached). A frame
held by the floor or by the desktop (a password field, an incomplete walk, a denied
window, a locked screen, a window that does not answer) PAUSES the stream: no frame leaves, the next tick runs at the
idle rate, and the first frame that passes resumes it. While one session's tick is held
past the slow-call bound, and when such a tick returns, every other running stream is told
it waits for that window (``another_window``, paused). A stream whose tick yields to
another chat's model call is told the same. Each keeps the wait until its own next tick
returns a frame or a reason of its own.

Nothing here raises into a caller: every public method catches and logs, and a step
that fails waits and tries again.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import secrets
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from kiro_crew.computer_use.types import AppRef, Snapshot, SnapshotRequest
from kiro_crew.live_frames import CARD_ACK_TIMEOUT_S

logger = logging.getLogger(__name__)

# ── The closed reason set ──

REASON_SECURE_FIELD = "secure_field"
REASON_WALK_INCOMPLETE = "walk_incomplete"
REASON_WINDOW_UNAVAILABLE = "window_unavailable"
REASON_MINIMIZED = "minimized"
REASON_BLANK = "blank"
REASON_DENIED_APP = "denied_app"
REASON_OBSERVATION_WITHHELD = "observation_withheld"
REASON_NO_SCREEN_RECORDING = "no_screen_recording"
REASON_CHECK_PENDING = "check_pending"
REASON_NOT_DRIVING = "not_driving"
REASON_NOT_WATCHED = "not_watched"
REASON_CONSENT_PENDING = "consent_pending"
REASON_STALLED = "stalled"
REASON_BUSY = "busy"
REASON_DISABLED = "disabled"
REASON_NOT_ALLOWED = "not_allowed"
REASON_LIVE_OFF = "live_off"
REASON_UNSUPPORTED = "unsupported"
REASON_NO_DESKTOP_SESSION = "no_desktop_session"
REASON_SCREEN_LOCKED = "screen_locked"
#: The lock could not be read, so the frame is held as if the screen were locked.
REASON_LOCK_UNREADABLE = "lock_unreadable"
REASON_NOT_RESPONDING = "not_responding"
REASON_ANOTHER_WINDOW = "another_window"

#: A frame held for one of these pauses the stream; the next passing frame resumes it.
PAUSE_REASONS = frozenset(
    {
        REASON_SECURE_FIELD,
        REASON_WALK_INCOMPLETE,
        REASON_WINDOW_UNAVAILABLE,
        REASON_MINIMIZED,
        REASON_BLANK,
        REASON_DENIED_APP,
        REASON_OBSERVATION_WITHHELD,
        REASON_NO_SCREEN_RECORDING,
        REASON_CHECK_PENDING,
        REASON_NO_DESKTOP_SESSION,
        REASON_SCREEN_LOCKED,
        REASON_LOCK_UNREADABLE,
        REASON_NOT_RESPONDING,
    }
)
#: A stream stops for one of these, and a new stream starts only once it clears.
END_REASONS = frozenset(
    {
        REASON_NOT_DRIVING,
        REASON_NOT_WATCHED,
        REASON_CONSENT_PENDING,
        REASON_STALLED,
        REASON_BUSY,
        REASON_DISABLED,
        REASON_NOT_ALLOWED,
        REASON_LIVE_OFF,
        REASON_UNSUPPORTED,
    }
)
#: Every reason the stream may name. The card renders each from its catalog, and a
#: reason outside this set is never sent. A running stream is told ``another_window``,
#: paused, while another session's tick holds the one thread: its own window is not the
#: slow one. It is never a frame's reason (a frame that names it reads as the window's),
#: and the stream keeps running.
LIVE_REASONS = PAUSE_REASONS | END_REASONS | {REASON_ANOTHER_WINDOW}

#: What keeps every frame of a session from leaving whatever window it drives. The source
#: asks for it between the session's calls and tells it to a watching card with no stream
#: (:data:`Blocked`); a tick that meets one first pauses its stream instead.
BLOCK_REASONS = frozenset(
    {
        REASON_NO_DESKTOP_SESSION,
        REASON_OBSERVATION_WITHHELD,
        REASON_NO_SCREEN_RECORDING,
        REASON_CHECK_PENDING,
    }
)
#: The ends that say a switch, or a policy over it, keeps the view off.
_OFF_REASONS = frozenset({REASON_DISABLED, REASON_NOT_ALLOWED, REASON_LIVE_OFF})

#: What a backend's ``live_frame`` answers, as its refusal text, when a model call holds
#: what the tick needs (the Linux driver's one shared accessibility connection). Not a
#: reason: it is never sent. The stream yields to the model call, is told it waits for
#: another chat's window (``another_window``) unless its own chat's call is the one that
#: runs, and asks again on its next tick.
TICK_YIELDED = "yielded"

#: The card's states.
STATE_LIVE = "live"
STATE_PAUSED = "paused"
STATE_ENDED = "ended"

# ── Rate and flow ──

#: Share of the time a stream may hold the target's accessibility thread: a tick
#: starts no sooner than ``(walk + capture) / LIVE_TARGET_DUTY`` after the last one.
LIVE_TARGET_DUTY = 0.25
#: A session that has had no dispatch in flight for this long has stopped driving.
LIVE_IDLE_STOP_SECS = 10.0
#: A tick that takes longer than this stalls the stream until a model capture of the
#: window returns an image.
LIVE_SLOW_CALL_SECS = 1.5
#: Longest wait for the card's ack before the frame counts as late and the picture
#: steps down one rung: the bound every live view's card shares.
LIVE_ACK_TIMEOUT_SECS = CARD_ACK_TIMEOUT_S
#: A watching panel posts a heartbeat this often; silence for LIVE_WATCH_TIMEOUT_SECS
#: means nobody watches.
LIVE_HEARTBEAT_SECS = 10.0
LIVE_WATCH_TIMEOUT_SECS = 25.0
#: After this long with an unchanged walk the stream drops to LIVE_IDLE_FPS.
LIVE_IDLE_STEP_DOWN_SECS = 2.0
LIVE_IDLE_FPS = 1
#: The longest a step waits before it reads the conditions again.
LIVE_RECHECK_SECS = 1.0
#: How long the next tick is kept for a stream whose own dispatch is in flight, when its
#: last tick is older than that of the stream that would take it. Without it, a stream whose
#: calls run whenever the shared slot opens loses every slot to one whose calls do not.
LIVE_TURN_HOLD_SECS = 1.0
#: Streams that run at once; a watched, driving session past it is told ``busy``. One
#: below ``dispatch_pool.MAX_DISPATCH_WORKERS`` (4), which the capture pool matches: a
#: Windows capture of a window that stopped answering keeps its capture worker until the
#: window answers, so the streams together never name more windows than leave a worker
#: for a model call. Not imported, so this module loads none of the pool's code; a test
#: pins the two together. Every tick runs on the hub's one thread, so the cap bounds how
#: many sessions share the one duty budget, not how many captures run at once.
MAX_LIVE_STREAMS = 3
#: Sessions the registry remembers, the one whose turn is the oldest dropped first unless a
#: call or the runner of it runs, and as many windows a model capture returned an image of, the oldest
#: first. Every chat that starts a turn is one, so many more than those that drive.
MAX_TRACKED_SESSIONS = 1024
#: A tick that answers one of these ends the stream: Computer Use turned off under it, or a
#: backend that cannot stream after all. The session's next dispatch may start one again,
#: and, for Computer Use, so may a panel's post that passes with it back on.
_TICK_END_REASONS = frozenset({REASON_DISABLED, REASON_NOT_ALLOWED, REASON_UNSUPPORTED})


@dataclass(frozen=True)
class LiveRung:
    """One picture step: the longest edge in pixels and the JPEG quality."""

    max_px: int
    quality: int


#: The picture steps, best first. The first is the model's own screenshot default; a
#: late ack steps one down, and a new stream starts at the first.
LIVE_RUNGS = (LiveRung(1280, 55), LiveRung(960, 45), LiveRung(800, 40), LiveRung(640, 30))


def rung_request(budget: SnapshotRequest, rung: LiveRung) -> SnapshotRequest:
    """The walk the session last used, with the picture set to *rung*."""
    return replace(budget, want_image=True, image_max_px=rung.max_px, image_quality=rung.quality)


def walk_fingerprint(snap: Snapshot) -> str:
    """A digest of what one walk read, to tell an unchanged window from a changed one."""
    digest = hashlib.blake2b(digest_size=16)
    digest.update(snap.window_title.encode("utf-8", "replace"))
    for rec in snap.elements:
        digest.update(repr((rec.role, rec.subrole, rec.title, rec.value, rec.frame)).encode())
        digest.update(b"\x01" if rec.focused else b"\x00")
    return digest.hexdigest()


# ── What one tick produced ──


@dataclass(frozen=True)
class LiveFrame:
    """One tick's result: a JPEG to send, or the reason nothing may leave.

    ``reason`` is ``""`` exactly when ``jpeg`` holds a frame that passed every floor.
    ``fingerprint`` is the walk's :func:`walk_fingerprint`, when a walk ran. ``yielded``
    when the backend answered :data:`TICK_YIELDED`: nothing is sent (a capture taken
    before the walk that yielded is dropped), and the stream waits (``another_window``).
    """

    jpeg: bytes = b""
    width: int = 0
    height: int = 0
    reason: str = ""
    fingerprint: str = ""
    yielded: bool = False


def held(reason: str, *, fingerprint: str = "") -> LiveFrame:
    """A frame held for *reason*; a reason outside the closed set reads as the window's."""
    if reason not in LIVE_REASONS:
        reason = REASON_WINDOW_UNAVAILABLE
    return LiveFrame(reason=reason, fingerprint=fingerprint)


# ── Who drives what ──


@dataclass(frozen=True)
class DrivingView:
    """One session's driving state, as the registry last recorded it."""

    session_key: str
    in_flight: int
    started_at: float
    ended_at: float
    turn_open: bool
    #: The window the running turn, or the last one while none runs, reached last;
    #: ``None`` from a turn's start until one of its calls reaches a window.
    target: "AppRef | None"
    budget: "SnapshotRequest | None"
    #: Counts the session's turns: a target is kept only from a call of this one.
    turn: int
    agent: str
    scope_app: str
    #: The session key the last dispatch named, before the registry folded it: the
    #: key the model's own screenshot was governed by.
    scope_key: str
    #: Whether the transport attested that key for the last dispatch.
    attested: bool
    #: The sub-agent's run that made that dispatch, ``""`` for a chat's own.
    run: str

    def driving(self, now: float) -> bool:
        """True while a dispatch runs, or the last one returned under LIVE_IDLE_STOP_SECS ago."""
        if not self.turn_open or self.target is None:
            return False
        return self.in_flight > 0 or now - self.ended_at < LIVE_IDLE_STOP_SECS


@dataclass
class _Driving:
    in_flight: int = 0
    started_at: float = 0.0
    ended_at: float = 0.0
    turn_open: bool = True
    target: "AppRef | None" = None
    budget: "SnapshotRequest | None" = None
    turn: int = 0
    agent: str = ""
    scope_app: str = ""
    scope_key: str = ""
    attested: bool = True
    run: str = ""


class DrivingRegistry:
    """Which session drives which window, fed from the dispatch path. Thread-safe.

    Each method takes its time from the injected clock, holds one lock briefly, and
    calls its listeners after the lock is released, so a listener may call back in.

    Sessions are kept under a folded key (:meth:`set_key_fold`): the dispatch path
    names a session the way the agent's shim resolved it, and the owner's panel names
    it by its dashboard slot, so both must meet on one key.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._fold: Callable[[str], str] = _same_key
        self._lock = threading.Lock()
        self._sessions: dict[str, _Driving] = {}
        #: Numbers every session's turns, so none comes back for a session that was let go.
        self._turns = itertools.count(1)
        #: The sessions whose turn has a runner that has not finished.
        self._running: set[str] = set()
        #: window_key -> when a model capture of it last returned an image.
        self._model_images: dict[str, float] = {}
        self._listeners: list[Callable[[], None]] = []

    def add_listener(self, listener: Callable[[], None]) -> None:
        """Call *listener* after every change; it must not block."""
        with self._lock:
            self._listeners.append(listener)

    def set_key_fold(self, fold: Callable[[str], str]) -> None:
        """Keep every session under ``fold(session_key)`` from now on.

        A fold that raises or returns nothing keeps the key as it was named.
        """
        with self._lock:
            self._fold = fold

    def turn_began(self, session_key: str) -> int:
        """A turn of *session_key* starts: its number, which its own records carry.

        The one place a number is made (:func:`prompt_began`, :func:`wake_began`), rising
        across all sessions and never made again. The last turn's window goes here, however
        that turn ended, also when nobody saw it end.
        """
        with self._lock:
            turn = self._renew(self._key(session_key))
        self._notify()
        return turn

    def _renew(self, key: str) -> int:
        """Give *key* a new number and nothing of the last one. The caller holds the lock."""
        entry = self._entry(key)
        self._running.discard(key)
        entry.turn = next(self._turns)
        entry.target = entry.budget = None
        # It has not acted yet, so nothing keeps its frames back either.
        entry.turn_open = False
        # A call that never returned is the last turn's, and holds up no tick now.
        entry.in_flight = 0
        return entry.turn

    def turn_of(self, session_key: str) -> int:
        """The turn a call of *session_key* belongs to, for the gateway as it accepts the call."""
        if not session_key:
            return 0
        with self._lock:
            return self._entry(self._key(session_key)).turn

    def dispatch_started(
        self,
        session_key: str,
        *,
        agent: str = "",
        scope_app: str = "",
        attested: bool = True,
        withheld: bool = False,
        turn: int | None = None,
        run: str = "",
    ) -> int:
        """A dispatch for *session_key* began; a new dispatch also reopens its turn.

        *turn* is the one the call was accepted in (:meth:`turn_of`): it may have waited for
        a worker while the next turn started, which it neither opens nor names itself in.
        One whose screenshots are *withheld* leaves no window to stream, an earlier one
        included, until a later call publishes one. Returns the turn it belongs to, for
        :meth:`target_published`.
        """
        if not session_key:
            return 0
        with self._lock:
            entry = self._entry(self._key(session_key))
            if turn is not None and turn != entry.turn:
                return turn
            entry.in_flight += 1
            entry.started_at = self._clock()
            entry.turn_open = True
            entry.agent, entry.scope_app, entry.scope_key = agent, scope_app, session_key
            entry.attested, entry.run = attested, run
            if withheld:
                entry.target = None
            turn = entry.turn
        self._notify()
        return turn

    def dispatch_ended(self, session_key: str, *, turn: int | None = None) -> None:
        """A dispatch for *session_key* returned; one of an earlier *turn* says nothing."""
        if not session_key:
            return
        with self._lock:
            entry = self._sessions.get(self._key(session_key))
            if entry is None or turn not in (None, entry.turn):
                return
            entry.in_flight = max(0, entry.in_flight - 1)
            entry.ended_at = self._clock()
        self._notify()

    def target_published(
        self,
        session_key: str,
        app: AppRef,
        budget: SnapshotRequest,
        *,
        had_image: bool,
        turn: int | None = None,
    ) -> None:
        """The model's walk of *app* at *budget*; *had_image* when its capture returned one.

        *turn* is the walk's own, from :meth:`dispatch_started`: one that returns in a
        later turn leaves that one no window.
        """
        if not session_key:
            return
        with self._lock:
            entry = self._entry(self._key(session_key))
            if turn is None or turn == entry.turn:
                entry.target, entry.budget = app, budget
            if had_image:
                images = self._model_images
                images[app.window_key] = self._clock()
                if len(images) > MAX_TRACKED_SESSIONS:
                    del images[min(images, key=images.__getitem__)]
        self._notify()

    def turn_ended(self, session_key: str, *, turn: int | None = None, final: bool = False) -> None:
        """The session's turn ended, or it ran ``computer_end_turn``: it drives no more.

        *turn* is the one that ended: nothing changes once a later one began. Its next call
        opens it again, unless the end is *final*, the runner's own: the number is then used
        up, so a call that was accepted before that end belongs to a turn that is over.
        """
        with self._lock:
            key = self._key(session_key)
            entry = self._sessions.get(key)
            if entry is None or turn not in (None, entry.turn):
                return
            entry.turn_open = False
            if final:
                self._renew(key)
        self._notify()

    def runs(self, runner_key: str, session_key: str, turn: int) -> bool:
        """The runner of *runner_key* runs *turn* of *session_key*, if both name one session:
        its number is kept until that runner ends it."""
        with self._lock:
            key = self._key(session_key)
            if self._key(runner_key) != key:
                return False
            entry = self._sessions.get(key)
            if entry is not None and entry.turn == turn:
                self._running.add(key)
            return True

    def in_turn(self, session_key: str, turn: int) -> bool:
        """Whether *turn* is still the one *session_key* drives in: it has not ended, and no
        later one has started."""
        with self._lock:
            return self._in_turn(session_key, turn)

    def keep_in_turn(self, session_key: str, turn: int, keep: Callable[[], None]) -> None:
        """Call *keep* if *turn* is still that one, which neither ends nor is followed until
        *keep* returns. It must not call back into the registry."""
        with self._lock:
            if self._in_turn(session_key, turn):
                keep()

    def _in_turn(self, session_key: str, turn: int) -> bool:
        entry = self._sessions.get(self._key(session_key))
        return entry is not None and entry.turn_open and entry.turn == turn

    def view(self, session_key: str) -> "DrivingView | None":
        with self._lock:
            key = self._key(session_key)
            entry = self._sessions.get(key)
            if entry is None:
                return None
            return DrivingView(session_key=key, **vars(entry))

    def model_image_since(self, window_key: str, since: float) -> bool:
        """True when a model capture of *window_key* returned an image after *since*."""
        with self._lock:
            return self._model_images.get(window_key, -1.0) > since

    def any_model_image(self) -> bool:
        """True once any model capture in this run returned an image."""
        with self._lock:
            return bool(self._model_images)

    def _key(self, session_key: str) -> str:
        try:
            folded = self._fold(session_key)
        except Exception:
            logger.debug("live session key could not be folded", exc_info=True)
            return session_key
        return folded if isinstance(folded, str) and folded else session_key

    def _entry(self, session_key: str) -> _Driving:
        entry = self._sessions.get(session_key)
        if entry is None:
            if len(self._sessions) >= MAX_TRACKED_SESSIONS:
                idle = [
                    k
                    for k, v in self._sessions.items()
                    if v.in_flight == 0 and k not in self._running
                ]
                if idle:
                    del self._sessions[min(idle, key=lambda k: self._sessions[k].turn)]
            entry = self._sessions[session_key] = _Driving(turn=next(self._turns))
        return entry

    def _notify(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                logger.debug("live driving listener failed", exc_info=True)


def _same_key(session_key: str) -> str:
    return session_key


_shared_driving = DrivingRegistry()


def driving() -> DrivingRegistry:
    """The registry the dispatch path feeds in this process."""
    return _shared_driving


@dataclass
class TurnRecord:
    """The number of the turn a runner runs, written as that turn starts."""

    session_key: str
    turn: int | None = None


#: The record of the runner this task runs in. A prompt is written in its runner's own
#: context, whatever provider stands between them, so the number needs no other way back.
_runner_turn: ContextVar[TurnRecord | None] = ContextVar("computer_use_runner_turn", default=None)


def track_turn(session_key: str) -> TurnRecord:
    """A record for the runner of this task, for *session_key*: its turns' numbers land there."""
    record = TurnRecord(session_key)
    _runner_turn.set(record)
    return record


def prompt_began(session_key: "str | None") -> None:
    """A prompt of *session_key* goes out now, under the write lock. Never raises.

    The two functions that send one do it (:class:`PromptStart`), whoever asked for the turn:
    a person, a schedule, a sub-agent's run or its follow-up, a channel, a retry.
    """
    try:
        if session_key:
            _note(session_key, _shared_driving.turn_began(session_key))
    except Exception:
        logger.debug("a turn's start was not recorded for the live view", exc_info=True)


def wake_began(session_key: "str | None", frame: Any) -> None:
    """*frame* starts a turn the engine or the agent began by itself. Never raises.

    Told as the frame is taken from the wire (:class:`WireTurns`), not as somebody comes to
    read the turn, whose calls may have run by then: the frame keeps the number until its
    reader takes it (:func:`own_turn`).
    """
    try:
        if session_key:
            frame.live_turn = _shared_driving.turn_began(session_key)
    except Exception:
        logger.debug("a turn's start was not recorded for the live view", exc_info=True)


def own_turn(session_key: "str | None", frame: Any) -> None:
    """A runner opened for a wake reads *frame*: a turn it starts is that runner's own.

    Never asked for a runner that wrote a prompt, whose turn is the one that write began.
    """
    turn = getattr(frame, "live_turn", None)
    if turn and session_key:
        _note(session_key, turn)


class WireTurns:
    """Finds the turns an agent starts by itself in the frames of one session's wire.

    Told each frame once, as it is taken from the wire, so a turn has its number whatever the
    session's reader does then: it may read another turn, wait for a control reply, or be
    gone. A prompt's frames are its own from its write to its answer. Used for an agent whose
    wakes have no start frame of their own; KAS sends one (``note_engine_turn``).
    """

    __slots__ = ("_prompt", "_wake")

    def __init__(self) -> None:
        #: The turn the next frame belongs to: a prompt's request id, a wake's number, or none.
        self._prompt: int | None = None
        self._wake: int | None = None

    def prompt_began(self, request_id: int) -> None:
        """The prompt *request_id* goes out now, under the write lock."""
        self._prompt, self._wake = request_id, None

    def reader_left(self, *, prompt: int | None = None, wake: int | None = None) -> None:
        """The reader of that turn is gone, so it is over; one that began since goes on.

        A wake may send no closing frame, and a prompt that was given up may get no answer.
        """
        if prompt is not None and prompt == self._prompt:
            self._prompt = None
        if wake is not None and wake == self._wake:
            self._wake = None

    def frame(self, session_key: "str | None", frame: Any, *, starts: bool, ends: bool) -> None:
        """*frame* came off the wire; *starts* when it is a turn's work, *ends* when it
        closes a turn the agent started, a reply nobody waits for included."""
        if frame.method is None and frame.id == self._prompt:
            # An error is an answer too.
            self._prompt = None
        elif ends:
            self._wake = None
        elif starts and self._prompt is None and self._wake is None:
            wake_began(session_key, frame)
            self._wake = frame.live_turn or 0


class PromptStart:
    """What the write of one prompt tells: its request id, then that it goes out.

    *session* is the ACP client or handle that writes it. *gate*, when given, is asked first
    and may raise, which stops the write; then *refused* runs, and no turn began.
    """

    def __init__(
        self,
        session: Any,
        gate: Callable[[], None] | None,
        *,
        refused: Callable[[], None] = lambda: None,
    ) -> None:
        self._session, self._gate, self._refused = session, gate, refused
        self._request_id: int | None = None

    def reserved(self, request_id: int) -> None:
        """Told before the write, so before any answer can arrive."""
        self._request_id = request_id

    def under_lock(self) -> None:
        """Runs under the write lock, right before the frame goes out."""
        if self._gate is not None:
            try:
                self._gate()
            except BaseException:
                self._refused()
                raise
        prompt_began(getattr(self._session, "_session_key", ""))
        wire = getattr(self._session, "_live_wire", None)
        if wire is not None and self._request_id is not None:
            wire.prompt_began(self._request_id)


def _note(session_key: str, turn: int) -> None:
    record = _runner_turn.get()
    if record is not None and _shared_driving.runs(record.session_key, session_key, turn):
        record.turn = max(turn, record.turn or 0)


# ── The stream ──


@dataclass(frozen=True)
class LiveFacts:
    """What the hub reads for the source; the hub reads them again once a LIVE_RECHECK_SECS."""

    computer_use_enabled: bool
    live_enabled: bool
    max_fps: int
    #: The macOS capture consent: a model capture returned an image in this run, or
    #: the backend needs no consent. Always true where the backend asks none.
    consent_ready: bool
    #: The backend has its own ``live_frame``; one that keeps the seam's never streams.
    backend_streams: bool
    #: Computer Use is off and its switch cannot turn it on: a policy or this edition.
    computer_use_locked: bool = False


@dataclass(frozen=True)
class Tick:
    """Walk and capture *app* once at *request*, for *stream*."""

    session_key: str
    stream: str
    app: AppRef
    request: SnapshotRequest
    agent: str = ""
    scope_app: str = ""
    #: The key the frame is governed by: the one the session's dispatch named.
    scope_key: str = ""
    #: Whether the transport attested that key for it.
    attested: bool = True


@dataclass(frozen=True)
class Wait:
    """Nothing to do for up to *seconds*, or until :attr:`LiveSource.woken` is set."""

    seconds: float


@dataclass(frozen=True)
class OutFrame:
    """One frame for the sink to encode and send to host-owner sockets."""

    session_key: str
    stream: str
    seq: int
    width: int
    height: int
    app_name: str
    jpeg: bytes
    #: The sub-agent's run it shows, ``""`` for a chat's own window.
    run: str = ""


class LiveSink(Protocol):
    """Where the source's frames, states and audit records go. Must not block."""

    def frame(self, out: OutFrame) -> None: ...

    def state(self, session_key: str, stream: str, state: str, reason: str) -> None: ...

    def audit(self, event: str, record: dict[str, object]) -> None: ...


@dataclass
class _Stream:
    stream: str
    session_key: str
    started_at: float
    #: The turn it shows. A later one has a stream of its own.
    turn: int = 0
    #: The sub-agent's run it shows: the turn's own.
    run: str = ""
    frames: int = 0
    seq: int = 0
    rung: int = 0
    in_flight: "tuple[int, float] | None" = None
    digest: str = ""
    fingerprint: str = ""
    fingerprint_changed_at: float = 0.0
    paused: str = ""
    #: When this stream's last tick began; None before its first.
    last_tick: "float | None" = None
    #: Since when the next tick has been kept for this stream while its own dispatch runs.
    turn_held_since: "float | None" = None


@dataclass
class _Watch:
    """The owner's panels that watch one session, each under its own client id."""

    since: float
    changed_at: float
    #: client id -> that panel's last visible post.
    beats: dict[str, float] = field(default_factory=dict)
    #: client id -> the sub-agent run that panel shows, "" for a chat's own.
    runs: dict[str, str] = field(default_factory=dict)

    def prune(self, now: float) -> None:
        self.beats = {
            client: beat
            for client, beat in self.beats.items()
            if now - beat <= LIVE_WATCH_TIMEOUT_SECS
        }
        self.runs = {client: run for client, run in self.runs.items() if client in self.beats}


@dataclass
class _Sticky:
    """An end reason that holds until the session's next dispatch clears it."""

    reason: str
    at: float


@dataclass
class _Report:
    stream: str
    state: str
    reason: str


#: One of :data:`BLOCK_REASONS` for a session, or ``""``. A read that captures nothing.
Blocked = Callable[[DrivingView], str]


class LiveSource:
    """The start, stop, rate and flow rules of the streams a gateway runs.

    Each watched session that drives its target gets a stream of its own, up to
    :data:`MAX_LIVE_STREAMS` at once; a session past the cap is told ``busy``. No tick is
    handed out while one is out, so at most one runs at a time, and the streams share one
    duty budget: of the streams that are due, the one whose last tick is the oldest goes
    next. A stream whose own dispatch is in flight keeps its turn for up to
    :data:`LIVE_TURN_HOLD_SECS` before a stream that ticked after it takes it.

    Thread-safe: the hub thread calls :meth:`step` and :meth:`tick_done`, and the routes
    call :meth:`set_visible` and :meth:`ack` from the event loop. The sink is called
    after the lock is released.
    """

    def __init__(
        self,
        *,
        sink: LiveSink,
        facts: Callable[[], LiveFacts],
        registry: DrivingRegistry,
        clock: Callable[[], float] = time.monotonic,
        new_stream_id: Callable[[], str] = lambda: secrets.token_hex(6),
        blocked: Blocked = lambda _view: "",
    ) -> None:
        self._sink = sink
        self._blocked = blocked
        #: session key -> when it was last asked, and what keeps its frames back.
        self._blocks: dict[str, tuple[float, str]] = {}
        self._facts_reader = facts
        self._registry = registry
        self._clock = clock
        self._new_stream_id = new_stream_id
        self._lock = threading.Lock()
        #: session key -> its running stream, at most MAX_LIVE_STREAMS of them.
        self._streams: dict[str, _Stream] = {}
        self._watch: dict[str, _Watch] = {}
        self._sticky: dict[str, _Sticky] = {}
        #: ``(session, window_key)`` -> when a slow tick of that window returned.
        self._stalls: dict[tuple[str, str], float] = {}
        self._reported: dict[str, _Report] = {}
        self._tick_started_at: "float | None" = None
        #: The session whose tick is out, while one is.
        self._tick_owner = ""
        self._tick_turn = 0
        #: When the last tick of any stream began, and the gap the duty cap leaves after
        #: it: the next tick of every stream keeps both, so all of them together hold the
        #: windows' threads for at most LIVE_TARGET_DUTY of the time.
        self._last_tick_start: "float | None" = None
        self._duty_gap = 0.0
        self._outbox: list[Callable[[], None]] = []
        #: Set when something changed that a waiting step should see at once.
        self.woken = threading.Event()
        registry.add_listener(self.woken.set)

    # ── the routes' side ──

    def set_visible(self, session_key: str, visible: bool, client: str = "", run: str = "") -> None:
        """The owner's panel *client* for *session_key* opened or beat (visible), or closed.

        A visible post is also that panel's heartbeat. Each panel (a card in a tab) watches
        under its own *client* id, so one closing leaves the others watching, and one
        that joins is told the session's current state, and the next frame that passes the
        floors reaches it even when the window has not changed. A beat while a tick has
        been held past LIVE_SLOW_CALL_SECS tells the watching panels so (:meth:`held_check`).
        The route lets a visible post through only while Computer Use and the live view are
        on, so an end that named either as off is over. *run* is the sub-agent run the
        panel shows: a session outlives its run, and the watch does not (:meth:`run_over`).
        """
        try:
            with self._lock:
                now = self._clock()
                watch = self._watch.get(session_key)
                if watch is not None:
                    watch.prune(now)
                stream = self._streams.get(session_key)
                if visible:
                    if watch is None:
                        watch = self._watch[session_key] = _Watch(since=now, changed_at=now)
                    self._forget_switch_off(session_key)
                    if client not in watch.beats:
                        watch.changed_at = now
                        self._retell(session_key)
                        if stream is not None:
                            # This panel holds no frame of the window: send the next one.
                            stream.digest = ""
                    watch.beats[client] = now
                    watch.runs[client] = run
                    self._tell_held(now)
                else:
                    # A late leave of the run before must not end the watch of this one.
                    if watch is not None and watch.runs.get(client, "") == run:
                        watch.beats.pop(client, None)
                    self._leave(session_key, now)
            self.woken.set()
        except Exception:
            logger.debug("live visibility could not be recorded", exc_info=True)
        self._flush()

    def run_over(self, session_key: str, run: str) -> None:
        """*run*, which drove *session_key*, is over: its panels watch no more. Never raises.

        A follow-up runs on the same session. A panel that went away without saying so
        would keep watching until its last beat lapses, and the follow-up's window would be
        captured with nobody there. A panel of the follow-up's own keeps its watch.
        """
        try:
            with self._lock:
                watch = self._watch.get(session_key)
                if watch is None:
                    return
                for client in [c for c, r in watch.runs.items() if r == run]:
                    watch.beats.pop(client, None)
                    watch.runs.pop(client, None)
                self._leave(session_key, self._clock())
            self.woken.set()
        except Exception:
            logger.debug("a run's watches could not be dropped", exc_info=True)
        self._flush()

    def ack(self, session_key: str, stream: str, seq: int) -> bool:
        """The card painted *seq* of *stream*. Late, the picture steps down one rung."""
        try:
            with self._lock:
                current = self._streams.get(session_key)
                if (
                    current is None
                    or current.stream != stream
                    or current.in_flight is None
                    or current.in_flight[0] != seq
                ):
                    return False
                if self._clock() - current.in_flight[1] >= LIVE_ACK_TIMEOUT_SECS:
                    current.rung = min(current.rung + 1, len(LIVE_RUNGS) - 1)
                current.in_flight = None
            self.woken.set()
            return True
        except Exception:
            logger.debug("live ack could not be recorded", exc_info=True)
            return False

    def held_check(self) -> None:
        """Tell the watching panels that a tick is held past LIVE_SLOW_CALL_SECS, if one is.

        The session whose tick it is is told ``stalled``. Every other running stream is
        told ``another_window``, paused: its window is not the slow one, and its next tick
        waits for the held one, so its picture does not change meanwhile. Each gets its own
        state back once its own next tick returns a frame or a reason of its own, not when
        the held one returns. The hub asks this just past the bound after it hands a tick
        out, and each panel's beat asks it too; a tick that returns past the bound tells the
        same from its result, also when it returns before the check runs. Never raises.
        """
        try:
            with self._lock:
                self._tell_held(self._clock())
        except Exception:
            logger.debug("live held check failed", exc_info=True)
        self._flush()

    def idle(self) -> bool:
        """True when nobody watches and no stream runs, so the hub thread may stop."""
        with self._lock:
            now = self._clock()
            return not self._streams and not any(self._is_watched(key, now) for key in self._watch)

    # ── the hub thread's side ──

    def step(self) -> "Tick | Wait":
        """What the hub thread should do next. Never raises."""
        self.woken.clear()
        try:
            # Read outside the lock: the facts touch files, and the routes take the lock
            # on the event loop. The reader bounds how often it reads them again.
            facts = self._facts_reader()
            if facts.computer_use_enabled and facts.live_enabled:
                self._read_blocks()
            else:
                # Off is the reason, so no desktop is looked for; asked again once on.
                self._blocks = {k: (float("-inf"), v[1]) for k, v in self._blocks.items()}
            with self._lock:
                result = self._step(self._clock(), facts)
        except Exception:
            logger.debug("live step failed", exc_info=True)
            result = Wait(LIVE_RECHECK_SECS)
        self._flush()
        return result

    def tick_done(self, tick: Tick, frame: LiveFrame, elapsed: float) -> None:
        """Record what *tick* produced, *elapsed* seconds after it started. Never raises."""
        try:
            with self._lock:
                now = self._clock()
                # Held from the step that handed it out, which is what a panel's beat
                # was answered by, and never shorter than the call itself.
                if self._tick_started_at is not None:
                    elapsed = max(elapsed, now - self._tick_started_at)
                self._tick_started_at = None
                self._tick_owner = ""
                self._tick_done(tick, frame, elapsed, now)
        except Exception:
            logger.debug("live tick could not be recorded", exc_info=True)
        self._flush()

    def close(self) -> None:
        """End every running stream, for a gateway that is stopping."""
        try:
            with self._lock:
                now = self._clock()
                # A tick handed out that is never done (its thread stopped) must not hold
                # the streams that start after the close.
                self._tick_started_at = None
                self._tick_owner = ""
                for stream in list(self._streams.values()):
                    self._end(stream, REASON_NOT_WATCHED, now)
        except Exception:
            logger.debug("live stream could not be closed", exc_info=True)
        self._flush()

    def _read_blocks(self) -> None:
        """Ask what keeps each watched session's frames back, outside the lock.

        Asked once the session acts in its turn, also when that call is refused or reaches
        no window, and again each LIVE_RECHECK_SECS, so a card hears it with no stream and
        hears when it is over. "No desktop session" counts only once no call runs: that
        call may be what starts the desktop.
        """
        with self._lock:
            keys = list(self._watch)
            self._blocks = {k: v for k, v in self._blocks.items() if k in self._watch}
        for key in keys:
            view = self._registry.view(key)
            asked_at, before = self._blocks.get(key, (float("-inf"), ""))
            if view is None or not view.turn_open:
                self._blocks.pop(key, None)
            elif (
                max(view.started_at, view.ended_at) > asked_at
                or self._clock() - asked_at >= LIVE_RECHECK_SECS
            ):
                reason = self._blocked(view)
                if view.in_flight and reason == REASON_NO_DESKTOP_SESSION:
                    reason = before
                self._blocks[key] = (self._clock(), reason if reason in BLOCK_REASONS else "")

    # ── rules, called under the lock ──

    def _step(self, now: float, facts: LiveFacts) -> "Tick | Wait":
        for stream in list(self._streams.values()):
            reason = self._stop_reason(stream.session_key, now, facts)
            if not reason and not self._registry.in_turn(stream.session_key, stream.turn):
                reason = REASON_NOT_DRIVING
            if not reason and self._stalled(stream.session_key):
                reason = REASON_STALLED
            if reason:
                self._end(stream, reason, now)
        self._start(now, facts)
        if self._tick_started_at is not None:
            # One tick at a time across every stream: a model call waits for one at most.
            return Wait(LIVE_RECHECK_SECS)
        chosen: "tuple[_Stream, DrivingView, AppRef] | None" = None
        #: The stream with the oldest last tick that its own dispatch holds.
        held: "_Stream | None" = None
        soonest = LIVE_RECHECK_SECS
        for stream in self._streams.values():
            if stream.in_flight is not None:
                waited = now - stream.in_flight[1]
                if waited < LIVE_ACK_TIMEOUT_SECS:
                    soonest = min(soonest, LIVE_ACK_TIMEOUT_SECS - waited)
                    continue
                stream.rung = min(stream.rung + 1, len(LIVE_RUNGS) - 1)
                stream.in_flight = None
            view = self._registry.view(stream.session_key)
            target = view.target if view is not None else None
            # A turn that starts on another thread since the check above has its own stream.
            if view is None or target is None or view.turn != stream.turn:
                continue
            if self._stalled(stream.session_key, view):
                # A call came back to a window that stalled since that check: the next step
                # ends the stream.
                soonest = 0.0
                continue
            if view.in_flight > 0:
                # A model walk or capture of this window may be running: skip, never queue.
                if held is None or _ticked_before(stream, held):
                    held = stream
                continue
            due = self._next_due(stream, view, now, facts)
            if due > now:
                soonest = min(soonest, due - now)
                continue
            if chosen is None or _ticked_before(stream, chosen[0]):
                chosen = (stream, view, target)
        if chosen is None:
            return Wait(soonest)
        if held is not None and _ticked_before(held, chosen[0]):
            # Its turn: keep the slot for it a while. The end of its dispatch wakes the step.
            if held.turn_held_since is None:
                held.turn_held_since = now
            left = held.turn_held_since + LIVE_TURN_HOLD_SECS - now
            if left > 0:
                return Wait(min(soonest, left))
        for running in self._streams.values():
            running.turn_held_since = None
        stream, view, target = chosen
        stream.last_tick = now
        self._last_tick_start = now
        self._tick_started_at = now
        self._tick_owner, self._tick_turn = stream.session_key, stream.turn
        budget = view.budget if view.budget is not None else SnapshotRequest()
        return Tick(
            session_key=stream.session_key,
            stream=stream.stream,
            app=target,
            request=rung_request(budget, LIVE_RUNGS[stream.rung]),
            agent=view.agent,
            scope_app=view.scope_app,
            scope_key=view.scope_key or stream.session_key,
            attested=view.attested,
        )

    def _tick_done(self, tick: Tick, frame: LiveFrame, elapsed: float, now: float) -> None:
        stream = self._streams.get(tick.session_key)
        current = stream is not None and stream.stream == tick.stream
        # The window's thread was held whether or not the tick's stream still runs. A
        # stalled tick leaves at most the gap of one that did not stall: the stall
        # itself holds the stream until a model capture of the window returns an image.
        self._duty_gap = min(max(0.0, elapsed), LIVE_SLOW_CALL_SECS) / LIVE_TARGET_DUTY
        if elapsed > LIVE_SLOW_CALL_SECS:
            # The window holds a slow call whether or not its stream still runs.
            stall = (tick.session_key, tick.app.window_key)
            self._stalls.pop(stall, None)
            self._stalls[stall] = now
            if len(self._stalls) > MAX_TRACKED_SESSIONS:
                del self._stalls[next(iter(self._stalls))]
            if stream is not None and current:
                # A turn that began meanwhile has not driven the slow window.
                own = self._registry.in_turn(stream.session_key, stream.turn)
                self._end(stream, REASON_STALLED if own else REASON_NOT_DRIVING, now)
            # The others' next ticks wait out the gap it leaves. Told from the tick's own
            # result: one that returns at its deadline, before the held check runs, has
            # held the thread past the bound all the same.
            self._tell_waiting(tick.session_key)
            return
        if stream is None or not current:
            return
        if not self._registry.in_turn(stream.session_key, stream.turn):
            # The turn ended, or the next one began, while the window was captured: the
            # picture is not that one's to show. The next step ends the stream.
            return
        if frame.yielded:
            view = self._registry.view(stream.session_key)
            if view is None or view.in_flight == 0:
                # Another chat's model call holds what the tick needs. The wait lasts until
                # a tick of this stream returns a frame or a reason of its own.
                self._report(stream.session_key, stream.stream, STATE_PAUSED, REASON_ANOTHER_WINDOW)
            return
        if frame.fingerprint and frame.fingerprint != stream.fingerprint:
            stream.fingerprint = frame.fingerprint
            stream.fingerprint_changed_at = now
        if frame.reason or not frame.jpeg:
            reason = frame.reason or REASON_WINDOW_UNAVAILABLE
            if reason in _TICK_END_REASONS:
                self._sticky[tick.session_key] = _Sticky(reason, now)
                self._end(stream, reason, now)
                return
            if reason not in PAUSE_REASONS:
                reason = REASON_WINDOW_UNAVAILABLE
            stream.paused = reason
            self._report(stream.session_key, stream.stream, STATE_PAUSED, reason)
            return
        stream.paused = ""
        # Deduplicated: a stream already live says nothing.
        self._report(stream.session_key, stream.stream, STATE_LIVE, "")
        digest = hashlib.blake2b(frame.jpeg, digest_size=16).hexdigest()
        if digest == stream.digest:
            return
        stream.digest = digest
        stream.seq += 1
        stream.frames += 1
        stream.in_flight = (stream.seq, now)
        out = OutFrame(
            session_key=stream.session_key,
            stream=stream.stream,
            seq=stream.seq,
            width=frame.width,
            height=frame.height,
            app_name=tick.app.name,
            jpeg=frame.jpeg,
            run=stream.run,
        )
        self._outbox.append(lambda: self._sink.frame(out))

    def _leave(self, session_key: str, now: float) -> None:
        """Drop all of *session_key* once no panel watches it: its stream, and what it said."""
        if self._is_watched(session_key, now):
            return
        self._watch.pop(session_key, None)
        stream = self._streams.get(session_key)
        if stream is not None:
            self._end(stream, REASON_NOT_WATCHED, now)
        self._forget_report(session_key)

    def _is_watched(self, session_key: str, now: float) -> bool:
        watch = self._watch.get(session_key)
        return watch is not None and any(
            now - beat <= LIVE_WATCH_TIMEOUT_SECS for beat in watch.beats.values()
        )

    def _stop_reason(self, session_key: str, now: float, facts: LiveFacts) -> str:
        if not facts.computer_use_enabled:
            return REASON_NOT_ALLOWED if facts.computer_use_locked else REASON_DISABLED
        if not facts.live_enabled:
            return REASON_LIVE_OFF
        _at, block = self._blocks.get(session_key, (0.0, ""))
        if not facts.backend_streams and block != REASON_NO_DESKTOP_SESSION:
            return REASON_UNSUPPORTED
        if not self._is_watched(session_key, now):
            return REASON_NOT_WATCHED
        if block:
            return block
        view = self._registry.view(session_key)
        if view is None or not view.driving(now):
            return REASON_NOT_DRIVING
        if not facts.consent_ready:
            return REASON_CONSENT_PENDING
        return ""

    def _stalled(self, session_key: str, view: "DrivingView | None" = None) -> bool:
        """Whether the window *session_key* drives now, or in *view*, is the one a slow tick
        stalled.

        Another window of the session streams meanwhile. The stall is over once a model
        capture of its own window returned an image.
        """
        view = view or self._registry.view(session_key)
        if view is None or view.target is None:
            return False
        stall = (session_key, view.target.window_key)
        at = self._stalls.get(stall)
        if at is not None and self._registry.model_image_since(stall[1], at):
            del self._stalls[stall]
            return False
        return at is not None

    def _start_block(self, session_key: str, now: float, facts: LiveFacts) -> str:
        reason = self._stop_reason(session_key, now, facts)
        if reason:
            return reason
        if self._stalled(session_key):
            return REASON_STALLED
        sticky = self._sticky.get(session_key)
        if sticky is None:
            return ""
        view = self._registry.view(session_key)
        if view is not None and view.started_at > sticky.at:
            del self._sticky[session_key]
            return ""
        return sticky.reason

    def _start(self, now: float, facts: LiveFacts) -> None:
        """Start a stream for each watched, driving session, in watch order, up to the cap.

        A session the cap leaves out is told ``busy`` and starts once a stream ends.
        """
        for session_key in list(self._watch):
            if not self._is_watched(session_key, now):
                del self._watch[session_key]
                self._forget_report(session_key)
        for session_key in list(self._sticky):
            if self._registry.view(session_key) is None:
                del self._sticky[session_key]
        for stall in list(self._stalls):
            if self._registry.view(stall[0]) is None:
                del self._stalls[stall]
        for session_key in sorted(self._watch, key=lambda key: self._watch[key].since):
            if session_key in self._streams:
                continue
            view = self._registry.view(session_key)
            if view is None or not (view.driving(now) or self._blocks.get(session_key, (0, ""))[1]):
                last = self._reported.get(session_key)
                if last is not None and last.reason in BLOCK_REASONS:
                    # What kept its frames back is over, and it drives nothing now.
                    self._report(session_key, "", STATE_ENDED, REASON_NOT_DRIVING)
                continue
            reason = self._start_block(session_key, now, facts)
            if reason:
                self._report(session_key, "", STATE_ENDED, reason)
                continue
            if len(self._streams) >= MAX_LIVE_STREAMS:
                self._report(session_key, "", STATE_ENDED, REASON_BUSY)
                continue
            stream = _Stream(
                stream=self._new_stream_id(),
                session_key=session_key,
                started_at=now,
                turn=view.turn,
                run=view.run,
                fingerprint_changed_at=now,
            )
            self._streams[session_key] = stream
            self._report(session_key, stream.stream, STATE_LIVE, "")
            self._audit("start", {"stream": stream.stream})

    def _end(self, stream: _Stream, reason: str, now: float) -> None:
        if self._streams.get(stream.session_key) is not stream:
            return
        del self._streams[stream.session_key]
        self._report(stream.session_key, stream.stream, STATE_ENDED, reason)
        record: dict[str, object] = {
            "stream": stream.stream,
            "frames": stream.frames,
            "duration_s": round(max(0.0, now - stream.started_at), 3),
            "reason": reason,
        }
        self._audit("stop", record)

    def _audit(self, event: str, record: dict[str, object]) -> None:
        """Queue one audit record; the sink gets it once the lock is released."""
        self._outbox.append(lambda: self._sink.audit(event, record))

    def _next_due(self, stream: _Stream, view: DrivingView, now: float, facts: LiveFacts) -> float:
        """When *stream* may tick next: the shared duty gap, and its own frame-rate ceiling.

        The duty gap runs from the gateway's last tick, whichever stream it was, so the
        streams together keep LIVE_TARGET_DUTY. The ceiling runs from this stream's own
        last tick, so a stream's first tick waits for the duty gap alone: counted from the
        gateway's last tick, the ceiling would move with each tick of the other streams
        and could keep the first one from ever being due.
        """
        last = self._last_tick_start
        if last is None:
            return now
        duty_due = last + self._duty_gap
        own = stream.last_tick
        if own is None:
            return duty_due
        watch = self._watch.get(stream.session_key)
        changed = max(
            stream.fingerprint_changed_at,
            view.started_at,
            view.ended_at,
            watch.changed_at if watch is not None else 0.0,
        )
        idle = bool(stream.paused) or now - changed >= LIVE_IDLE_STEP_DOWN_SECS
        full = max(1, facts.max_fps)
        # The end of a dispatch asks for the next frame at the full rate, also while
        # paused or idle: never sooner than 1 / max_fps, and within the duty cap.
        fps = full if view.ended_at > own or not idle else LIVE_IDLE_FPS
        return max(duty_due, own + 1.0 / fps)

    def _tell_held(self, now: float) -> None:
        """:meth:`held_check`'s rule, under the lock."""
        held_since = self._tick_started_at
        if held_since is None or now - held_since <= LIVE_SLOW_CALL_SECS:
            return
        owner = self._tick_owner
        view = self._registry.view(owner)
        # A turn that began meanwhile has not driven the slow window.
        own = view is None or view.turn == self._tick_turn
        if own and self._is_watched(owner, now):
            mine = self._streams.get(owner)
            self._report(
                owner, mine.stream if mine is not None else "", STATE_ENDED, REASON_STALLED
            )
        self._tell_waiting(owner)

    def _tell_waiting(self, owner: str) -> None:
        """Every running stream but *owner*'s waits for *owner*'s window (``another_window``).

        Only a stream's own tick ends the wait: the held tick's return does not, as the
        shared duty gap still holds the next tick, so the picture does not change before
        then. A tick that sends a frame, finds the picture unchanged, holds its frame or ends
        the stream says so; one that yields keeps the wait.
        """
        for stream in self._streams.values():
            if stream.session_key != owner:
                self._report(stream.session_key, stream.stream, STATE_PAUSED, REASON_ANOTHER_WINDOW)

    def _report(self, session_key: str, stream: str, state: str, reason: str) -> None:
        report = _Report(stream, state, reason)
        if self._reported.get(session_key) == report:
            return
        self._reported[session_key] = report
        self._outbox.append(lambda: self._sink.state(session_key, stream, state, reason))

    def _forget_switch_off(self, session_key: str) -> None:
        """Drop an end that says a switch is off: this visible post passed both switches.

        The switches it passed on are no older than any tick that found one off, since such
        a tick outdates what was cached (``computer_use_live_hub``).
        """
        sticky = self._sticky.get(session_key)
        if sticky is not None and sticky.reason in _OFF_REASONS:
            del self._sticky[session_key]
        last = self._reported.get(session_key)
        if last is not None and last.reason in _OFF_REASONS:
            del self._reported[session_key]

    def _forget_report(self, session_key: str) -> None:
        """Nobody watches *session_key* any more: what it was last told is dropped.

        What kept its frames back is taken back first, as the end of a stream is told: the
        page keeps a state across a card's leaving, and may come back after it is over.
        """
        last = self._reported.get(session_key)
        if last is not None and last.reason in BLOCK_REASONS:
            self._report(session_key, last.stream, STATE_ENDED, REASON_NOT_WATCHED)
        self._reported.pop(session_key, None)

    def _retell(self, session_key: str) -> None:
        """Send *session_key*'s last state again, for a panel that just joined."""
        last = self._reported.get(session_key)
        if last is not None:
            self._outbox.append(
                lambda: self._sink.state(session_key, last.stream, last.state, last.reason)
            )

    def _flush(self) -> None:
        with self._lock:
            pending, self._outbox = self._outbox, []
        for send in pending:
            try:
                send()
            except Exception:
                logger.debug("live sink failed", exc_info=True)


def _ticked_before(stream: _Stream, other: _Stream) -> bool:
    """Whether *stream*'s last tick began before *other*'s: round-robin among due streams.

    A stream that has not ticked yet goes first; two that have not go in start order.
    """
    if stream.last_tick is None or other.last_tick is None:
        if stream.last_tick is None and other.last_tick is None:
            return stream.started_at < other.started_at
        return stream.last_tick is None
    return stream.last_tick < other.last_tick


def publish_target(snap: Snapshot, req: SnapshotRequest) -> None:
    """Record the model's walk of *snap* for the dispatch scope on this thread. Never raises.

    Called by ``service.snapshot`` beside ``emit_live_frame``. A walk with no published
    scope (a CLI probe) records nothing, as the relay sends nothing for it.
    """
    try:
        from kiro_crew.computer_use.screencast import active_scope

        scope = active_scope()
        if scope is None or not scope.session_key:
            return
        driving().target_published(
            scope.session_key, snap.app, req, had_image=bool(snap.image_path), turn=scope.turn
        )
    except Exception:
        logger.debug("live target could not be published", exc_info=True)


__all__ = [
    "BLOCK_REASONS",
    "END_REASONS",
    "LIVE_ACK_TIMEOUT_SECS",
    "LIVE_HEARTBEAT_SECS",
    "LIVE_IDLE_FPS",
    "LIVE_IDLE_STEP_DOWN_SECS",
    "LIVE_IDLE_STOP_SECS",
    "LIVE_REASONS",
    "LIVE_RECHECK_SECS",
    "LIVE_RUNGS",
    "LIVE_SLOW_CALL_SECS",
    "LIVE_TARGET_DUTY",
    "LIVE_WATCH_TIMEOUT_SECS",
    "MAX_LIVE_STREAMS",
    "PAUSE_REASONS",
    "STATE_ENDED",
    "STATE_LIVE",
    "STATE_PAUSED",
    "TICK_YIELDED",
    "DrivingRegistry",
    "DrivingView",
    "LiveFacts",
    "LiveFrame",
    "LiveRung",
    "LiveSink",
    "LiveSource",
    "OutFrame",
    "Tick",
    "Wait",
    "driving",
    "held",
    "publish_target",
    "rung_request",
    "own_turn",
    "prompt_began",
    "track_turn",
    "wake_began",
    "walk_fingerprint",
]
