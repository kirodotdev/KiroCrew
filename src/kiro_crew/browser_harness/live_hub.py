"""The live hub: per-session state behind the chat's browser card.

One :class:`LiveHub` per gateway holds a :class:`LiveSession` per session key: the
turn it belongs to, the step strip, the card's state, the stream and the input
lock. The ``browser`` tool reports through :meth:`LiveHub.turn_started`,
:meth:`LiveHub.step` and :meth:`LiveHub.turn_ended`, asks
:meth:`LiveHub.in_control` before every op and holds on
:meth:`LiveHub.wait_for_release` while the person has the browser; the card's
routes (``dashboard/handlers/browser_live.py``) call the rest.

Two things leave the hub, both to OWNER websockets only, through the two senders
:meth:`LiveHub.bind` installs: the ``browser_live`` JSON event
(:func:`live_event`) on every state change, and the binary frame the stream
built. The hub imports nothing from the dashboard; the dashboard binds itself in.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.browser_harness import page_edit
from kiro_crew.browser_harness.budgets import HOLD_TIMEOUT_S, TAKEOVER_IDLE_S
from kiro_crew.browser_harness.live_hub_wheel import (  # noqa: F401 - live_hub is their import path
    MOVES_IN_FLIGHT,
    WHEEL_MIN_GAP_S,
    WHEEL_SNAP_PX,
    WHEEL_TAU_S,
    WHEELS_IN_FLIGHT,
    _add_turn,
    _settle,
    _wheel_curve,
    _wheel_glide,
    _wheel_settle,
    _wheel_target,
)
from kiro_crew.browser_harness.ops import _URL_MAX
from kiro_crew.browser_harness.run_budget import RunCount
from kiro_crew.browser_harness.screencast import (
    LiveConfig,
    LiveStream,
    Relay,
    TickStats,
)
from kiro_crew.browser_harness.takeover import (
    USER,
    HeldInput,
    InputLock,
    cdp_calls,
    dispatch_input,
    focused_field,
    frame_scale,
    parse_input_event,
)
from kiro_crew.platform.context import redact_via_context

if TYPE_CHECKING:
    from kiro_crew.browser_harness.recording import LiveRecorder

logger = logging.getLogger(__name__)

#: How long a read of the person's selection may hold the input behind it (the card's
#: ``COPY_WAIT_MS``).
SELECTION_TIMEOUT_S = 3.0

#: Owner-websocket event name for a card state change.
LIVE_EVENT = "browser_live"

#: The card states, in the Wire contract's words.
STATE_WAITING_ALLOW = "waiting_allow"
STATE_LIVE = "live"
STATE_IN_CONTROL = "in_control"
STATE_DONE = "done"
STATE_LOGIN_NEEDED = "login_needed"
STATE_ERROR = "error"
STATES = frozenset(
    {
        STATE_WAITING_ALLOW,
        STATE_LIVE,
        STATE_IN_CONTROL,
        STATE_DONE,
        STATE_LOGIN_NEEDED,
        STATE_ERROR,
    }
)

#: Longest step label kept; the tool's labels are a few words.
MAX_STEP_LABEL = 120
#: Longest label on the cursor an app draws over the live view (:meth:`LiveHub.aim`).
MAX_AIM_LABEL = 48
#: Steps kept per turn; older ones fold into the count.
MAX_STEPS = 200
#: The whole budget for releasing what the person held when control goes back:
#: waiting for the event in flight plus every release sent. The input lock stays
#: shut meanwhile, so a slow page delays the agent by this much at most.
HELD_RELEASE_DEADLINE_S = 2.0


#: How many dashboard tabs one session remembers as showing its card.
VISIBLE_TABS_CAP = 32

Publish = Callable[[str, Mapping[str, Any]], Awaitable[Any]]
SendFrame = Callable[[bytes], Awaitable[Any]]


def _never() -> bool:
    return False


def _set_event() -> asyncio.Event:
    ev = asyncio.Event()
    ev.set()
    return ev


@dataclass
class Step:
    label: str
    status: Literal["done", "active", "pending"] = "active"
    #: Reported while a loop op (``reflex``) ran: the card may fold a run of these.
    loop: bool = False


#: The numbers of :attr:`LiveSession.acts`.
_ACTS = itertools.count(1)


@dataclass
class LiveSession:
    """Everything the card shows for one session, plus the stream feeding it."""

    session_key: str
    turn_id: str = ""
    state: str = ""
    url: str = ""
    title: str = ""
    browser: str = ""
    headless: bool = False
    steps: list[Step] = field(default_factory=list)
    lock: InputLock = field(default_factory=InputLock)
    stream: LiveStream | None = None
    visible: bool = True
    #: Dashboard tabs that last reported this session's card as visible. Frames are
    #: sent while any of them is; one tab's "not visible" cannot stop another's.
    visible_tabs: set[str] = field(default_factory=set)
    rung: int = 0
    fps: float = 0.0
    started_at: float = 0.0
    ended_at: float = 0.0
    #: The same two moments on the wall clock (epoch ms; 0 = not yet), sent so a
    #: reloaded tab restores the turn's own times, not the time it reconnected.
    started_ms: int = 0
    ended_ms: int = 0
    #: Another number once anything used this session's browser: the agent, an app or
    #: the person (:meth:`LiveHub.page_used`). No two sessions ever share one.
    acts: int = field(default_factory=lambda: next(_ACTS))
    #: The turn ended while the person held the browser: ``release`` folds the card.
    fold_on_release: bool = False
    #: The turn the person's claim was taken in, and when the card last showed it
    #: is open (claim, input, ack, scrolled into view). Together they bound a
    #: takeover that outlived its turn (:meth:`LiveHub._expire_stale_claim`).
    claim_turn: str = ""
    seen_at: float = 0.0
    #: The card's turn folded (:meth:`LiveHub._fold`); cleared by the next turn.
    ended: bool = False
    #: The agent tab this session's ops run on, and every tab it has owned. The op
    #: route binds before each op (``browser_ops._bind_target``) in the chat's own
    #: window (``browser_harness.windows``), so two chats never drive one tab and a
    #: takeover in one chat fences exactly that chat's tab.
    target_id: str = ""
    targets: set[str] = field(default_factory=set)
    #: The browser context the last bind put this session in ("" is the default):
    #: the op that follows reads the setting's answer from here, not again.
    context: str = ""
    #: The relay an isolated op is bound to (``None`` under ``shared``): every helper
    #: the op runs is checked against it, so a daemon restart mid-op cannot carry the
    #: op onto a browser that has no such context.
    bound_relay: Any = None
    #: A popup moved ``target_id`` (followed it, or went back to its opener) and no
    #: answer has told the agent yet. Page-targeted ops are refused while it is set;
    #: the next answer the route returns carries it and clears it.
    tab_moved: dict[str, Any] | None = None
    #: The same move, kept apart for the slot's app (``PagePort``): each side is told
    #: once, and telling one never clears the other's.
    app_tab_moved: dict[str, Any] | None = None
    #: The relay the last stream ran on, kept after the stream stops so the finished
    #: card's "Open in Chrome" can still activate the retained tab.
    last_relay: Relay | None = None
    #: The tab the last stream showed: what the finished card's "Open live" reopens.
    shown_target: str = ""
    #: A reopen found ``shown_target`` gone; cleared when a stream starts again.
    tab_closed: bool = False
    #: The op fence (see :meth:`LiveHub.op_fence`): held by the op route for the
    #: whole of bind + op, taken by :meth:`LiveHub.claim` so a takeover lands
    #: between ops, never inside one.
    op_fence: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: Set by :meth:`LiveHub.window_closing` under the fence, cleared by the next
    #: :meth:`LiveHub.bind_target`: a claim that waited on the fence is refused.
    window_gone: bool = False
    #: How many times :meth:`LiveHub.window_closing` closed this session's window: a
    #: tab claim taken before a close is refused, one taken after it is not.
    window_closes: int = 0
    #: The op running under the fence right now, so a claim can cancel it.
    op_task: asyncio.Task[Any] | None = None
    #: Set by :meth:`LiveHub.claim` before it cancels ``op_task``: the route reads it
    #: to answer ``user_in_control`` instead of propagating the cancellation.
    op_interrupted: bool = False
    #: Set while the person does NOT hold the input lock; cleared by a claim and set
    #: again by a release or the turn's end. :meth:`LiveHub.wait_for_release` awaits
    #: it, which is how an agent op holds until the hand-back instead of failing.
    released: asyncio.Event = field(default_factory=_set_event)
    #: Steps reported so far (never reset) and the latest label: an op's replay
    #: event takes the label of the step it reported (:meth:`LiveHub.record_op`).
    step_seq: int = 0
    last_step: str = ""
    #: The ops run and the current repeat run, against ``browser.run``. Starts again on a
    #: takeover (:meth:`LiveHub.claim`) and when the chat's session ends (:meth:`LiveHub.reset_run`).
    run: RunCount = field(default_factory=RunCount)
    #: The loop op's counters for the card's loop line (:meth:`LiveHub.loop`), or
    #: ``None``. Kept after the loop stops, so the card says why, until the next op.
    loop: dict[str, Any] | None = None
    #: Actions a loop op recorded for the replay itself (never reset): its own
    #: outer op then records no summary event of its own (:meth:`LiveHub.record_op`).
    inner_seq: int = 0
    #: What the person said when they handed back (:meth:`LiveHub.release`), until
    #: the agent's parked op takes it (:meth:`LiveHub.take_handback`).
    handback: dict[str, str] | None = None
    #: An agent op of this turn was answered ``hold`` (:meth:`LiveHub.park`) and
    #: waits for the hand-back: its poll will take a note. Cleared by the hand-back
    #: and at the turn's start and end, so a note goes to the agent only while an
    #: op is there to take it.
    parked: bool = False
    #: When the parked op's hold ends (``HOLD_TIMEOUT_S`` after :meth:`LiveHub.park`;
    #: ``0.0`` at a turn's start). The hub
    #: owns this end: past it a hand-back goes to chat and, unless one inside it
    #: still stands (``hold_handed_back``), the op's poll is told the hold is over
    #: (:meth:`LiveHub.hold_over`), so the two never disagree.
    parked_until: float = 0.0
    #: The hand-back came while the op was still parked and no poll has seen it
    #: yet: a claim before one does parks the op again (:meth:`LiveHub.claim`).
    park_resumed: bool = False
    #: A hand-back found the op parked inside this hold and sent no words to chat:
    #: every call parked on it resumes, one polling after the end too
    #: (:meth:`LiveHub.hold_over`). A poll leaves it; the next claim or turn, or a
    #: hand-back whose words go to chat, clears it.
    hold_handed_back: bool = False
    #: The hold (its ``parked_until``) that has started its follow-up turn, or whose
    #: follow-up was called off, so a late poll starts none (``browser_continue``).
    hold_settled: float = 0.0
    #: The turn that starts in this chat by itself (``browser_continue._Owed``), or ``None``.
    owed: Any = None
    #: Until when the window stays with nobody at it (:meth:`LiveHub.keep`).
    kept_until: float = 0.0
    #: A supervisor state (:meth:`LiveHub.set_state`) reported while the person held
    #: the browser, or ``""``. The card stays ``in_control`` until the hand-back,
    #: which publishes this instead of ``live``: only a lock release leaves
    #: ``in_control``.
    queued_state: str = ""
    #: The hand-back choices the agent's parked op offered, or ``[]``: the card then
    #: shows its own defaults (:meth:`LiveHub.set_handback_options`).
    handback_options: list[str] = field(default_factory=list)
    #: The pending quick ask (``browser_harness.quick_ask.QuickAsk``), or ``None``.
    ask: Any = None
    #: The futures of a step's own cards that wait for the person
    #: (``handlers/browser_card_ask.py``): the window stays while one does.
    cards: set[Any] = field(default_factory=set)
    #: What ran out before the person answered, ``{"id", "kind"}``, or ``None``: the card
    #: offers to open it again (``dashboard/browser_continue.py``). ``kind`` is an ask's,
    #: or the op of a step's own card. Set by :meth:`offer_again` alone, so the card, the
    #: agent and the press agree. Dropped by the next ask and the next browser turn.
    ask_lapsed: dict[str, str] | None = None
    #: Whether the turn that browses takes its chat's own approval mode, as the turn that
    #: goes on by itself would (``browser_continue._Source``). Asked as something runs out
    #: and again before such a turn starts. Unknown is no.
    goes_on: Callable[[], bool] = _never
    #: How many hand-backs sent the person's words to chat (:data:`DELIVERED_CHAT`).
    chat_words: int = 0
    #: :attr:`chat_words` when the parked op's hold began.
    hold_words: int = 0
    #: A scoped takeover's rect (x, y, w, h) in viewport CSS pixels: while set, card
    #: input outside it is dropped (:meth:`LiveHub.input_event`). Cleared on release.
    input_rect: tuple[float, float, float, float] | None = None
    #: Keys and buttons the person's events left down (:meth:`LiveHub.input_event`);
    #: every way the lock opens releases them on the page first. A release takes
    #: this object as its own and puts a fresh one here for the next takeover.
    held: HeldInput = field(default_factory=HeldInput)
    #: Held around each forwarded event, so a release waits for the event in
    #: flight before it reads what that event left down.
    input_fence: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: Pointer moves sent to the page and not yet acknowledged (at most
    #: ``MOVES_IN_FLIGHT``): every other event, and a release, waits for them.
    moves: list[asyncio.Task[int]] = field(default_factory=list)
    #: Wheel turns still gliding ``(loop time it came, dx, dy)`` (frame px), how much
    #: of them is sent ``[dx, dy]``, the latest wheel event the steps go out as, the
    #: task sending them, and whether the rest goes in one step.
    wheel_marks: list[tuple[float, int, int]] = field(default_factory=list)
    wheel_sent: list[int] = field(default_factory=lambda: [0, 0])
    wheel_at: dict[str, Any] = field(default_factory=dict)
    wheel_task: asyncio.Task[None] | None = None
    wheel_now: bool = False
    #: A release of control is sending the held input's releases: the lock is still
    #: shut, but no card event is forwarded and no new release starts.
    releasing: bool = False
    #: Where the cursor drawn over the live view points (:meth:`LiveHub.aim`):
    #: ``{"x", "y", "label", "seq"}`` in viewport CSS px, or ``None`` before any aim.
    aim: dict[str, Any] | None = None
    #: The chat is a read-only app's own (``permissions.browserReadOnly``): the card
    #: offers no control that hands the tab to the person (the routes refuse them).
    read_only: bool = False

    def offer_again(self, ask_id: str, kind: str) -> None:
        """*kind* ran out: the card offers it again where the chat may go on by itself."""
        self.ask_lapsed = {"id": ask_id, "kind": kind} if self.goes_on() else None

    @property
    def relay(self) -> Relay | None:
        return self.stream.relay if self.stream is not None else self.last_relay

    @property
    def turn_over(self) -> bool:
        """The turn this card belongs to has ended (folded, or held by the person past it).

        A stream running on a session whose turn is over is a REOPENED view: the
        person's own look at the tab, which no turn will fold (see
        :meth:`LiveHub.reopen`).
        """
        return self.ended or self.fold_on_release

    @property
    def tab(self) -> str:
        """``open`` / ``closed`` for the tab the card showed, ``""`` when it showed none.

        ``open`` is the relay's ledger still listing the tab (a relay with no ledger
        is taken at its word); a reopen that found it gone sets ``closed`` for good.
        """
        if not self.shown_target:
            return ""
        if self.stream is not None:
            return TAB_OPEN
        return (
            TAB_OPEN
            if not self.tab_closed and tab_alive(self.last_relay, self.shown_target)
            else TAB_CLOSED
        )


#: ``LiveSession.tab`` values, on the wire as the event's ``tab`` field.
TAB_OPEN = "open"
TAB_CLOSED = "closed"

#: :meth:`LiveHub.reopen` outcomes.
REOPEN_LIVE = "live"
REOPEN_TAB_GONE = "tab_gone"
REOPEN_LIVE_OFF = "live_off"


def tab_alive(relay: Relay | None, target_id: str) -> bool:
    """Whether *relay* can still reach *target_id*: connected, and the tab in its ledger.

    The ledger (``CdpRelay.agent_targets``) drops a tab on ``Target.targetDestroyed``,
    so a tab the person or the agent closed reads gone without a CDP round trip. A
    relay with no ledger (a test stand-in) is taken at its word.
    """
    if relay is None or not target_id or getattr(relay, "closed", False):
        return False
    ledger = getattr(relay, "agent_targets", None)
    if not callable(ledger):
        return True
    try:
        return target_id in ledger()
    except Exception:  # noqa: BLE001 - a ledger that cannot be read is no proof the tab lives
        return False


def live_event(sess: LiveSession) -> dict[str, Any]:
    """The ``browser_live`` payload: exactly the Wire-contract fields."""
    active = next((i for i, s in enumerate(sess.steps) if s.status == "active"), None)
    if active is not None:
        step = {"index": active, "label": sess.steps[active].label}
    elif sess.steps:
        step = {"index": len(sess.steps) - 1, "label": sess.steps[-1].label}
    else:
        step = None
    return {
        "session_key": sess.session_key,
        "turn_id": sess.turn_id,
        "state": sess.state,
        "url": sess.url,
        "title": sess.title,
        "browser": sess.browser,
        "headless": bool(sess.headless),
        "step": step,
        "steps": [_step_wire(s) for s in sess.steps],
        "rung": int(sess.rung),
        "fps": float(sess.fps),
        "turn_over": bool(sess.turn_over),
        "tab": sess.tab,
        "loop": dict(sess.loop) if sess.loop is not None else None,
        "handback_options": list(sess.handback_options),
        "ask": sess.ask.wire() if sess.ask is not None and not sess.ask.outcome else None,
        "started_at_ms": int(sess.started_ms),
        "ended_at_ms": int(sess.ended_ms),
        # Only once something aimed: older readers see the fields they always had.
        **({"aim": dict(sess.aim)} if sess.aim is not None else {}),
        **({"read_only": True} if sess.read_only else {}),
        **({"ask_lapsed": dict(sess.ask_lapsed)} if sess.ask_lapsed else {}),
    }


def redact_wire(value: Any) -> Any:
    """Scrub every outgoing text value without mutating the browser's state.

    Used for the live event and the replay routes' JSON. Keys are the fixed wire schema. A scanner failure drops the publish in
    ``_emit_now`` rather than sending an unredacted event. Pixel frames are unchanged.
    """
    if isinstance(value, str):
        return redact_via_context(value)
    if isinstance(value, dict):
        return {key: redact_wire(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_wire(item) for item in value]
    return value


#: The person's hand-back note: their own words, at most this many characters.
HANDBACK_NOTE_MAX = 500
#: A hand-back choice (an agent option or the card's default id), and how many
#: options an agent may offer.
HANDBACK_CHOICE_MAX = 40
HANDBACK_OPTIONS_MAX = 4
#: :meth:`LiveHub.release` outcomes for a note or choice: the agent's op takes it,
#: or (no turn left to take it) the card sends it as the person's next message.
DELIVERED_AGENT = "agent"
DELIVERED_CHAT = "chat"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def handback_text(value: Any, limit: int) -> str | None:
    """A note or choice as it may be kept: a string within *limit*, control
    characters dropped, ends trimmed; ``None`` for anything else or too long."""
    if not isinstance(value, str):
        return None
    text = _CONTROL_RE.sub("", value).strip()
    if len(text) > limit:
        return None
    return text


def handback_options(raw: Any) -> list[str]:
    """The agent's offered choices: up to four short distinct strings, else ``[]``."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[: HANDBACK_OPTIONS_MAX * 2]:
        text = handback_text(item, HANDBACK_CHOICE_MAX)
        if text and text not in out:
            out.append(text)
        if len(out) == HANDBACK_OPTIONS_MAX:
            break
    return out


def _inside_scope(event: Any, rect: tuple[float, float, float, float], scale: float) -> bool:
    """Whether a scoped takeover lets *event* through: only a pointer inside *rect*
    (viewport CSS pixels; the event is in frame pixels at the stream's current
    *scale*). Never a key -- Space or Enter would act on whatever holds focus, and
    arrows or PageDown scroll the page under the box -- and never a wheel."""
    if event.type != "mouse":
        return False
    s = scale if scale > 0 else 1.0
    x, y, w, h = rect
    return x <= event.x / s <= x + w and y <= event.y / s <= y + h


def _step_wire(step: Step) -> dict[str, Any]:
    out: dict[str, Any] = {"label": step.label, "status": step.status}
    if step.loop:
        out["loop"] = True
    return out


_LOOP_STOP_RE = re.compile(r"[a-z_]{1,32}")
_LOOP_INTS = ("moves", "steps", "max_steps")
_LOOP_FLOATS = ("rate", "seconds", "max_seconds")


def _count(value: Any) -> float | None:
    """A finite, non-negative number, else ``None`` (a bool is not a count)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def loop_info(raw: Any) -> dict[str, Any] | None:
    """The ``loop`` wire field from what a loop op reported, or ``None`` for junk.

    ``stop`` is one of the loop op's own short tokens (``browser_harness.reflex``:
    ``done``, ``until``, ``stuck``, ``risk``, ``budget``, ``user_in_control``, and
    the rarer ones it names); the card has a sentence for each it knows. Every key
    is present; a counter the op did not send (or sent malformed) is ``null``.
    ``stop`` is ``null`` while the loop runs.
    """
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, Any] = {}
    for key in _LOOP_INTS:
        n = _count(raw.get(key))
        out[key] = int(n) if n is not None else None
    for key in _LOOP_FLOATS:
        n = _count(raw.get(key))
        out[key] = round(n, 2) if n is not None else None
    stop = raw.get("stop")
    out["stop"] = stop if isinstance(stop, str) and _LOOP_STOP_RE.fullmatch(stop) else None
    return out


class _StreamSink:
    """The stream's :class:`FrameSink`, bound to one session of the hub.

    Also the stream's recorder seam (``records`` / ``record``): with the hub's
    replay recorder attached and on, every frame is offered to it with its own
    password boxes and mask status (``browser_harness.recording``).
    """

    def __init__(self, hub: "LiveHub", sess: LiveSession) -> None:
        self._hub = hub
        self._sess = sess

    async def frame(self, header: Mapping[str, Any], blob: bytes) -> None:
        await self._hub._send_frame_blob(self._sess, blob)

    @property
    def records(self) -> bool:
        rec = self._hub.recorder
        return rec is not None and rec.turn_open(self._sess.session_key)

    def note_size(self, width: int, height: int) -> None:
        rec = self._hub.recorder
        if rec is not None:
            rec.note_size(self._sess.session_key, width, height)

    def wants_frame(self) -> bool:
        rec = self._hub.recorder
        return rec is not None and rec.wants_frame(self._sess.session_key)

    def record(
        self,
        jpeg: bytes,
        width: int,
        height: int,
        boxes: list[list[int]],
        mask_ok: bool,
        age_s: float = 0.0,
    ) -> None:
        rec = self._hub.recorder
        if rec is not None:
            rec.frame(self._sess.session_key, jpeg, width, height, boxes, mask_ok, age_s=age_s)


@dataclass(frozen=True)
class OpMark:
    """Where an op began, for its replay event: when, the step count, the page."""

    ts_ms: int
    step_seq: int
    url: str
    inner_seq: int = 0


class LiveHub:
    """Per-gateway registry of live sessions. Construct one; bind the dashboard in."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._sessions: dict[str, LiveSession] = {}
        self._publish: Publish | None = None
        self._send_frame: SendFrame | None = None
        self._config = LiveConfig()
        self._clock = clock
        #: The one sleep the hold's bound runs on (tests inject one that returns
        #: at once, or never).
        self._sleep = sleep
        self._tasks: set[asyncio.Task[Any]] = set()
        #: The turn-replay recorder (``browser_harness.recording``); ``None`` records
        #: nothing. The dashboard attaches the gateway's one at startup.
        self.recorder: LiveRecorder | None = None
        #: Called with the session key whenever a quick ask is set, moved or ended,
        #: so the slot list can re-read whether the session waits on one.
        self._on_ask_changed: Callable[[str], None] | None = None

    # ── wiring ─────────────────────────────────────────────────────────────

    def watch_asks(self, callback: Callable[[str], None] | None) -> None:
        """Install the quick-ask change listener (``None`` removes it)."""
        self._on_ask_changed = callback

    def _ask_moved(self, session_key: str) -> None:
        callback = self._on_ask_changed
        if callback is None:
            return
        try:
            callback(session_key)
        except Exception:  # noqa: BLE001 - a listener never fails the ask it hears about
            logger.debug("browser live: ask listener failed", exc_info=True)

    def bind(self, publish: Publish | None, send_frame: SendFrame | None) -> None:
        """Install the owner-only senders (JSON events, binary frames)."""
        self._publish = publish
        self._send_frame = send_frame

    def attach_recorder(self, recorder: LiveRecorder | None) -> None:
        self.recorder = recorder

    def configure(self, cfg: Any) -> None:
        """Read ``browser.live.*`` (and ``browser.recording.*``) from a loaded config.

        Applies to streams started after; the recorder's caps apply at its next write.
        """
        self._config = LiveConfig.from_config(cfg)
        if self.recorder is not None:
            self.recorder.configure(cfg)

    @property
    def config(self) -> LiveConfig:
        return self._config

    def get(self, session_key: str) -> LiveSession | None:
        return self._sessions.get(session_key)

    def sessions(self) -> list[LiveSession]:
        return list(self._sessions.values())

    def first_ask_deadline_ms(self, after_ms: int) -> int | None:
        """The earliest ``expires_at`` (epoch ms) after *after_ms* of a bound ask with no outcome.

        A lapsed ask can stay bound until its tool polls again, so its past deadline
        must not hide another session's future one.
        """
        ends = [
            int(sess.ask.expires_at)
            for sess in self._sessions.values()
            if sess.ask is not None
            and not sess.ask.outcome
            and int(sess.ask.expires_at or 0) > after_ms
        ]
        return min(ends) if ends else None

    def _session(self, session_key: str) -> LiveSession:
        sess = self._sessions.get(session_key)
        if sess is None:
            sess = LiveSession(session_key=session_key)
            self._sessions[session_key] = sess
        return sess

    # ── the tool's side ────────────────────────────────────────────────────

    def turn_started(self, session_key: str, turn_id: str) -> None:
        """A turn began browsing: reset the strip; the card attaches to this turn."""
        sess = self._session(session_key)
        self._expire_stale_claim(sess)
        sess.turn_id = str(turn_id)
        sess.steps = []
        sess.loop = None
        sess.handback = None
        sess.parked = False
        sess.parked_until = 0.0
        sess.park_resumed = False
        sess.hold_handed_back = False
        sess.handback_options = []
        sess.ask_lapsed = None
        # A state queued for the hand-back belongs to the turn that reported it.
        sess.queued_state = ""
        sess.started_at = self._clock()
        sess.ended_at = 0.0
        sess.started_ms = int(time.time() * 1000)
        sess.ended_ms = 0
        sess.ended = False
        # A reopened view (or a takeover held past the last turn) joins this turn:
        # the stream keeps running and this turn's end is what folds it.
        sess.fold_on_release = False
        if sess.state in ("", STATE_DONE):
            sess.state = ""
        if self.recorder is not None:
            self.recorder.turn_started(session_key, sess.turn_id, sess.url)
        if sess.stream is None:
            self._emit(sess)
        else:
            self._spawn(self._new_turn_picture(sess, sess.stream))

    async def _new_turn_picture(self, sess: LiveSession, stream: LiveStream) -> None:
        """Announce a turn that joins a running stream, then ask Chrome for its picture.

        The card opens the new turn with no picture, and Chrome sends no frame of a
        still page (a paused video, a song's end screen), so the card would wait for
        the page to change. A screencast start answers with the current picture at
        once; it goes out after the event, so the frame lands on the new turn.
        ``restart`` does nothing while no card sees the view.
        """
        await self._emit_now(sess)
        if sess.stream is not stream:
            return
        try:
            await stream.restart()
        except Exception:  # noqa: BLE001 - the tab moved or closed; the next op restarts it
            logger.debug("browser live: new-turn picture not requested", exc_info=True)

    def step(self, session_key: str, label: str) -> None:
        """The agent is on a new step: the previous active one is done."""
        sess = self._session(session_key)
        text = str(label or "")[:MAX_STEP_LABEL]
        for s in sess.steps:
            if s.status == "active":
                s.status = "done"
        running = sess.loop is not None and sess.loop.get("stop") is None
        sess.steps.append(Step(label=text, loop=running))
        sess.step_seq += 1
        sess.last_step = text
        if len(sess.steps) > MAX_STEPS:
            del sess.steps[: len(sess.steps) - MAX_STEPS]
        self._emit(sess)

    def aim(self, session_key: str, x: float, y: float, label: str = "") -> bool:
        """Point the cursor drawn over *session_key*'s live view at (*x*, *y*), viewport CSS px.

        Drawn by the card over the frame, never inside the page. ``True`` when a
        stream shows the session now; ``False`` (and nothing sent) with no stream or a
        point that is not two finite numbers.
        """
        sess = self._sessions.get(session_key)
        if sess is None or sess.stream is None:
            return False
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in (x, y)
        ):
            return False
        seq = int((sess.aim or {}).get("seq", 0)) + 1
        text = str(label or "")[:MAX_AIM_LABEL]
        sess.aim = {"x": round(float(x), 1), "y": round(float(y), 1), "label": text, "seq": seq}
        self._emit(sess)
        return True

    def turn_ended(self, session_key: str) -> None:
        """The turn is over: the stream stops, the lock opens, the card folds to one line.

        Unless the person holds the browser. An agent that cannot wait for the
        hand-back ends its turn while they are mid-takeover; folding the card then
        would stop the stream under their hands and throw their strokes away. The
        card stays theirs, and :meth:`release` folds it the moment they hand back.
        """
        sess = self._sessions.get(session_key)
        if sess is None:
            return
        if sess.ended:
            # This card's turn already ended. The chat runner calls this at the end of
            # EVERY turn, so a later turn that never browsed must not fold a view the
            # person reopened (:meth:`reopen`); only :meth:`close_view` does.
            return
        for s in sess.steps:
            if s.status == "active":
                s.status = "done"
        if sess.lock.held() and sess.lock.owner == USER:
            sess.fold_on_release = True
            self._emit(sess)
            return
        self._fold(sess)

    def _let_go(self, sess: LiveSession) -> None:
        """Nobody holds the browser from now on. One the person held until now is one they used."""
        if sess.lock.held():
            self.note_input(sess.session_key, person=True)
        sess.lock.release()
        sess.released.set()

    def _fold(self, sess: LiveSession) -> None:
        if sess.ask is not None:
            # The turn is over: nobody is left to read the answer.
            sess.ask.settle("cancelled")
            sess.ask = None
            self._ask_moved(sess.session_key)
        sess.input_rect = None
        sess.fold_on_release = False
        sess.parked = False
        sess.ended = True
        self._let_go(sess)
        sess.ended_at = self._clock()
        sess.ended_ms = int(time.time() * 1000)
        sess.queued_state = ""
        sess.state = STATE_DONE
        stream, sess.stream = sess.stream, None
        if stream is not None:
            self._spawn(stream.stop())
        # Every path that opens a person's lock released this first; anything still
        # here belongs to no takeover.
        sess.held = HeldInput()
        sess.releasing = False
        if self.recorder is not None:
            self.recorder.turn_ended(sess.session_key)
        self._emit(sess)

    def _take_held(self, sess: LiveSession) -> HeldInput:
        """Start a release of control: the held input so far is now this release's.

        From here no card event is forwarded (``releasing``), and the session holds a
        fresh :class:`HeldInput`, so a later takeover's presses never reach this
        release. The lock stays shut until :meth:`_release_input` has finished.
        """
        sess.releasing = True
        held, sess.held = sess.held, HeldInput()
        return held

    async def _release_input(
        self,
        sess: LiveSession,
        held: HeldInput,
        stream: LiveStream | None,
        finish: Callable[[], None],
        before_finish: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Release *held* on *stream*, then run *finish*, which opens the lock.

        *finish* runs in a ``finally``: a release past its deadline, a refused one or
        a cancelled caller still hands the lock back.
        """
        try:
            await self._send_releases(sess, held, stream)
            if before_finish is not None:
                await before_finish()
        finally:
            sess.releasing = False
            finish()

    async def _send_releases(
        self, sess: LiveSession, held: HeldInput, stream: LiveStream | None
    ) -> None:
        """Send a release for every key and button in *held*, within one deadline.

        Waits for the event in flight (``input_fence``) first, with no deadline of
        its own: it notes onto *held* as each of its commands lands, so a press it
        was still sending is released too, and none of its commands can reach the
        page after control is handed back. That wait is bounded by the event's own
        CDP send timeouts. A release the page refuses is logged and the rest still
        go; past ``HELD_RELEASE_DEADLINE_S`` the remaining releases are dropped.
        """
        async with sess.input_fence:
            await _settle(sess.moves)
            sess.moves = []
            await _wheel_settle(sess, drop=True)
            ups = held.drain()
        if not ups or stream is None or not stream.session_id:
            return

        async def _send() -> None:
            device_width = float(getattr(stream, "device_width", 0.0) or 0.0)
            fallback = float(getattr(stream, "scale", 1.0) or 1.0)
            for up in ups:
                scale = frame_scale(up, device_width, fallback)
                for method, params in cdp_calls(up, scale):
                    try:
                        await stream.relay.send(method, params, stream.session_id)
                    except Exception:  # noqa: BLE001 - one refused release never blocks the rest
                        logger.debug("browser live: held input not released", exc_info=True)

        try:
            await asyncio.wait_for(_send(), HELD_RELEASE_DEADLINE_S)
        except TimeoutError:
            logger.info("browser live: releasing held input of %s timed out", sess.session_key)

    # ── the replay recorder's events ───────────────────────────────────────

    def reset_run(self, session_key: str) -> None:
        """The chat's ``browser.run`` repeat count starts again."""
        sess = self._sessions.get(session_key)
        if sess is not None:
            sess.run = RunCount()

    def op_mark(self, session_key: str) -> OpMark:
        """Note where an op begins; :meth:`record_op` turns it into its replay event."""
        sess = self._session(session_key)
        if sess.loop is not None:
            # The loop line belongs to the op that ran it; the next op is a new step.
            sess.loop = None
            self._emit(sess)
        return self.inner_mark(session_key)

    def inner_mark(self, session_key: str) -> OpMark:
        """:meth:`op_mark` for an action a loop op runs inside itself."""
        from kiro_crew.browser_harness.recording import now_ms

        sess = self._session(session_key)
        return OpMark(
            ts_ms=now_ms(), step_seq=sess.step_seq, url=sess.url, inner_seq=sess.inner_seq
        )

    def loop(self, session_key: str, raw: Any) -> None:
        """A loop op's counters (``reflex``): the card's loop line and progress bar."""
        info = loop_info(raw)
        if info is None:
            return
        sess = self._session(session_key)
        sess.loop = info
        self._emit(sess)

    def record_op(
        self,
        session_key: str,
        op: str,
        args: Mapping[str, Any] | None,
        result: Mapping[str, Any] | None,
        mark: OpMark,
        *,
        loop: bool = False,
    ) -> None:
        """Record one agent op, generically, from the step it reported and its result.

        *loop* marks an action a loop op ran inside itself (``reflex``): it is its
        own replay event, tagged ``loop``. A loop op that recorded such actions
        records nothing for itself, since its steps already are the timeline.
        """
        rec = self.recorder
        sess = self._sessions.get(session_key)
        if rec is None or sess is None:
            return
        if loop:
            sess.inner_seq += 1
        elif sess.inner_seq > mark.inner_seq:
            return
        from kiro_crew.browser_harness.recording import agent_event

        label = sess.last_step if sess.step_seq > mark.step_seq else ""
        stream = sess.stream
        scale = float(getattr(stream, "scale", 1.0) or 1.0) if stream is not None else 1.0
        try:
            event = agent_event(
                op, args, result, ts=mark.ts_ms, label=label, url=mark.url, scale=scale
            )
        except Exception:  # noqa: BLE001 - a replay event never fails the op
            logger.debug("browser live: replay event not built", exc_info=True)
            return
        if loop:
            event["loop"] = True
        rec.event(session_key, event)

    def in_control(self, session_key: str) -> bool:
        """Whether the person holds the input lock; an agent op holds until they let go."""
        sess = self._sessions.get(session_key)
        if sess is None:
            return False
        self._expire_stale_claim(sess)
        return sess.lock.held()

    def handed_back(self, session_key: str) -> bool:
        """Whether nobody holds the browser, for the turn that waits for the hand-back
        (:attr:`LiveSession.owed`). Unlike :meth:`in_control` it ends no takeover whose card
        is quiet: the person may be at work in the real window, which gives no sign here."""
        sess = self._sessions.get(session_key)
        return sess is None or not sess.lock.held()

    def _expire_stale_claim(self, sess: LiveSession) -> None:
        """Hand back a takeover that outlived its turn and whose card went quiet.

        Applies only to a claim held by the person past the turn it was taken in
        (``turn_over``, or a later turn has started) with no sign of the card for
        ``TAKEOVER_IDLE_S``. Folds the card exactly as the hand-back would. A claim
        inside its own running turn is never expired here: the agent's hold
        (``HOLD_TIMEOUT_S``) bounds that one. Checked lazily wherever the agent
        side asks who holds the browser, so a dead card frees the chat on the
        next op or hand-back poll.

        With input held down, or an event still on its way to the page, the lock
        stays shut while the releases go out in the background and the fold runs
        after them: the agent's op, waiting on the lock, reaches the page only once
        the page has let go of what the person held.
        """
        if sess.releasing or not (sess.lock.held() and sess.lock.owner == USER):
            return
        if not (sess.turn_over or sess.claim_turn != sess.turn_id):
            return
        if self._clock() - sess.seen_at < TAKEOVER_IDLE_S:
            return
        logger.info("browser live: handing back an idle takeover of %s", sess.session_key)
        sess.owed = None  # nobody said that they are through, so nothing starts by itself
        stream = sess.stream
        if stream is None or not (sess.held or sess.input_fence.locked()):
            self._fold(sess)
            return
        held = self._take_held(sess)
        self._spawn(self._release_input(sess, held, stream, lambda: self._fold(sess)))

    async def wait_for_release(self, session_key: str, timeout: float) -> bool:
        """Wait until the person hands the browser back, at most *timeout* seconds.

        ``True`` when the lock is free (at once if it already is), ``False`` when the
        bound passed with the person still in control. The op route holds an agent
        op on this instead of answering ``user_in_control`` at once, so the agent
        resumes by itself after the hand-back. Cancellable like any await; the bound
        runs on the hub's injected sleep, never on a blocking call.
        """
        sess = self._session(session_key)
        self._expire_stale_claim(sess)
        if not sess.lock.held():
            return True
        waiter = asyncio.ensure_future(sess.released.wait())
        timer = asyncio.ensure_future(self._sleep(timeout))
        try:
            await asyncio.wait({waiter, timer}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (waiter, timer):
                if not t.done():
                    t.cancel()
        self._expire_stale_claim(sess)
        return not sess.lock.held()

    # ── the op fence (shared by the op route and the person's claim) ───────

    def op_fence(self, session_key: str) -> asyncio.Lock:
        """The per-session fence the op route holds from bind to the op's end.

        :meth:`claim` takes the same fence, so a takeover is confirmed only once the
        op in flight has drained (or been cancelled by the claim), and the route's
        ``in_control`` check at entry is then the whole story: no op can start
        while the person holds the lock, and none is still running when they get it.
        """
        return self._session(session_key).op_fence

    def op_started(self, session_key: str, task: asyncio.Task[Any]) -> None:
        """The route created the op's task under the fence; a claim may cancel it."""
        sess = self._session(session_key)
        sess.op_task = task
        sess.op_interrupted = False

    def page_used(self, session_key: str) -> None:
        """Something is about to run on this session's page. A read counts too: a new
        document starts its refs over, and a snapshot of it hands them out again."""
        self._session(session_key).acts = next(_ACTS)

    def note_input(self, session_key: str, relay: Any = None, *, person: bool = False) -> None:
        """Something went into this session's window, by the agent or by the person: each of its
        tabs gets the note (``CdpRelay.note_input``). *relay* is the running one, for an op whose
        bind pinned none and whose session shows no stream."""
        sess = self._session(session_key)
        note = getattr(sess.bound_relay or relay or sess.relay, "note_input", None)
        if callable(note):
            note(sess.targets, person)

    def page_mark(self, session_key: str) -> str:
        """Names what this session's browser shows, or ``""`` when it has none or the
        person drives it now.

        The same while nothing ran there since: under one mark ``e5`` is the element the
        click was asked on, or, once the page dropped it, none (``ref_stale``).
        """
        sess = self._sessions.get(session_key)
        if sess is None or not sess.target_id or sess.lock.held():
            return ""
        return f"{sess.acts}:{sess.target_id}:{sess.url}"

    def op_finished(self, session_key: str) -> bool:
        """The route left the fence. Returns whether a claim interrupted the op."""
        sess = self._session(session_key)
        sess.op_task = None
        interrupted, sess.op_interrupted = sess.op_interrupted, False
        return interrupted

    # ── the tab binding (the op route's side) ──────────────────────────────

    def target_of(self, session_key: str) -> str:
        """The agent tab this session's ops run on, or ``""`` before the first bind."""
        sess = self._sessions.get(session_key)
        return sess.target_id if sess is not None else ""

    def targets_of(self, session_key: str) -> set[str]:
        """Every agent tab this session has owned (the ``tabs`` op's universe)."""
        sess = self._sessions.get(session_key)
        return set(sess.targets) if sess is not None else set()

    def bind_target(self, session_key: str, target_id: str) -> None:
        """Make *target_id* this session's current tab, and one of its own."""
        sess = self._session(session_key)
        sess.target_id = str(target_id)
        sess.targets.add(sess.target_id)
        sess.window_gone = False

    def tab_claimer(self, session_key: str) -> Callable[[str], bool]:
        """What claims a tab being opened now as this session's, once the browser names it.

        It answers ``False`` (and claims nothing) when the window this open began in
        has closed since: the session was forgotten or replaced, or a close ran
        (:meth:`window_closing`) after the open began, so the opener closes that tab
        instead. A close before the open began is the window this open replaces.
        """
        sess = self._session(session_key)
        closes = sess.window_closes

        def claim(target_id: str) -> bool:
            if self._sessions.get(session_key) is not sess or sess.window_closes != closes:
                return False
            self.bind_target(session_key, target_id)
            return True

        return claim

    def window_closing(self, session_key: str) -> None:
        """This session's window is being closed, under its op fence: no claim lands."""
        sess = self._sessions.get(session_key)
        if sess is not None:
            sess.window_gone = True
            sess.window_closes += 1

    def context_of(self, session_key: str) -> str:
        """The browser context the last bind put this session in; ``""`` is the default."""
        sess = self._sessions.get(session_key)
        return sess.context if sess is not None else ""

    def bind_context(self, session_key: str, context: str, relay: Any = None) -> None:
        """Record the browser context this session's ops run in from now on, and the
        relay it lives on when the context is not the default."""
        sess = self._session(session_key)
        sess.context = context
        sess.bound_relay = relay

    def set_read_only(self, session_key: str, read_only: bool) -> None:
        """Mark the session as a read-only app's own; the next event carries it."""
        self._session(session_key).read_only = read_only

    def bound_relay(self, session_key: str) -> Any:
        """The relay the session's isolated op is pinned to, or ``None``."""
        sess = self._sessions.get(session_key)
        return sess.bound_relay if sess is not None else None

    def add_target(self, session_key: str, target_id: str) -> None:
        """Make *target_id* one of this session's tabs without moving its current tab."""
        self._session(session_key).targets.add(str(target_id))

    def note_tab_moved(self, session_key: str, notice: dict[str, Any]) -> None:
        """Record that a popup moved this session's tab and no answer has said so yet.

        *notice* holds ``popup`` (a popup was followed) and/or ``popup_closed`` (the
        session went back to a closed popup's opener); a later move of the same kind
        replaces the earlier one.
        """
        sess = self._session(session_key)
        sess.tab_moved = {**(sess.tab_moved or {}), **notice}
        sess.app_tab_moved = {**(sess.app_tab_moved or {}), **notice}

    def pending_tab_move(self, session_key: str) -> dict[str, Any] | None:
        """The unreported tab move, if any, left in place."""
        sess = self._sessions.get(session_key)
        return dict(sess.tab_moved) if sess is not None and sess.tab_moved else None

    def take_tab_move(self, session_key: str) -> dict[str, Any] | None:
        """The unreported tab move, cleared: the caller is about to report it."""
        sess = self._sessions.get(session_key)
        if sess is None or not sess.tab_moved:
            return None
        notice, sess.tab_moved = sess.tab_moved, None
        return notice

    def pending_app_tab_move(self, session_key: str) -> dict[str, Any] | None:
        """The tab move the slot's app has not been told, left in place."""
        sess = self._sessions.get(session_key)
        return dict(sess.app_tab_moved) if sess is not None and sess.app_tab_moved else None

    def take_app_tab_move(self, session_key: str) -> dict[str, Any] | None:
        """The tab move the slot's app has not been told, cleared; the Bot's stays."""
        sess = self._sessions.get(session_key)
        if sess is None or not sess.app_tab_moved:
            return None
        notice, sess.app_tab_moved = sess.app_tab_moved, None
        return notice

    def owner_of_target(self, target_id: str) -> str | None:
        """The session key that owns *target_id*, if any session does."""
        for key, sess in self._sessions.items():
            if target_id in sess.targets:
                return key
        return None

    # ── the supervisor's side ──────────────────────────────────────────────

    def set_state(
        self,
        session_key: str,
        state: str,
        *,
        url: str | None = None,
        title: str | None = None,
        browser: str | None = None,
        headless: bool | None = None,
    ) -> None:
        """A state the supervisor knows (waiting_allow, login_needed, error) or a page change."""
        if state not in STATES:
            raise ValueError(f"unknown live state {state!r}")
        sess = self._session(session_key)
        if state == STATE_IN_CONTROL and not sess.lock.held():
            state = STATE_LIVE
        if sess.lock.held() and state != STATE_IN_CONTROL:
            # The person holds the browser: the state waits for the hand-back.
            sess.queued_state = state
        else:
            sess.state = state
        self._update_page(sess, url=url, title=title, browser=browser, headless=headless)
        self._emit(sess)

    def page_changed(self, session_key: str, *, url: str = "", title: str = "") -> None:
        sess = self._session(session_key)
        self._update_page(sess, url=url, title=title)
        if self.recorder is not None and url:
            self.recorder.note_url(session_key, url)
        self._emit(sess)

    @staticmethod
    def _update_page(
        sess: LiveSession,
        *,
        url: str | None = None,
        title: str | None = None,
        browser: str | None = None,
        headless: bool | None = None,
    ) -> None:
        from kiro_crew.browser_harness.recording import shown_title

        if url is not None:
            sess.url = str(url)[:_URL_MAX]
        if title is not None:
            sess.title = shown_title(str(title), sess.url)[:300]
        if browser is not None:
            sess.browser = str(browser)
        if headless is not None:
            sess.headless = bool(headless)

    async def start_stream(
        self,
        session_key: str,
        relay: Relay,
        target_id: str,
        *,
        browser: str,
        headless: bool,
        url: str = "",
        title: str = "",
        stream_factory: Callable[..., LiveStream] | None = None,
    ) -> LiveStream | None:
        """Start the screencast of the agent's target for this session's card.

        Returns ``None`` when the live view is off in config. Replaces a stream that
        is already running (the agent moved to another tab).
        """
        sess = self._session(session_key)
        self._update_page(sess, url=url, title=title, browser=browser, headless=headless)
        if self.recorder is not None and url:
            self.recorder.note_url(session_key, url)
        if not self._config.enabled:
            # Live view off: no stream, no state, no event -- a card that could
            # only ever wait for a frame is not announced (see ``_emit_now``).
            return None
        old, sess.stream = sess.stream, None
        if old is not None:
            await old.stop()
        factory = stream_factory or LiveStream
        stream = factory(
            relay,
            target_id,
            _StreamSink(self, sess),
            session_key=session_key,
            config=self._config,
            on_tick=self._tick_for(sess),
        )
        stream.visible = sess.visible
        sess.last_relay = relay
        # Installed only once it runs: a stream whose ``start()`` raised (the target
        # closed mid-navigation) would otherwise sit on the session with the right
        # ``target_id`` and stop every later op from starting a working one.
        await stream.start()
        sess.stream = stream
        sess.shown_target = str(target_id)
        sess.tab_closed = False
        if sess.lock.held():
            await stream.set_takeover(True)
        sess.rung = stream.rung
        sess.queued_state = ""
        sess.state = STATE_IN_CONTROL if sess.lock.held() else STATE_LIVE
        self._emit(sess)
        return stream

    async def stop_stream(self, session_key: str) -> None:
        sess = self._sessions.get(session_key)
        if sess is None or sess.stream is None:
            return
        stream, sess.stream = sess.stream, None
        await stream.stop()

    def forget(self, session_key: str) -> None:
        """Drop the session of a chat that closed, so no tab is sent its card again.

        :meth:`snapshot_events` sends every kept session to each newly connected
        tab, and the card routes refuse a closed chat's key (404
        ``unknown_session``). A chat reopened on the key starts a fresh session.
        """
        self._sessions.pop(session_key, None)

    def _tick_for(self, sess: LiveSession) -> Callable[[TickStats], Awaitable[None]]:
        async def _on_tick(stats: TickStats) -> None:
            changed = stats.rung != sess.rung or round(stats.fps) != round(sess.fps)
            sess.rung, sess.fps = stats.rung, stats.fps
            if changed:
                await self._emit_now(sess)

        return _on_tick

    # ── the card's side ────────────────────────────────────────────────────

    async def set_visible(self, session_key: str, visible: bool, tab: str = "") -> None:
        """Record *tab*'s view of the card; frames flow while any tab sees it."""
        sess = self._session(session_key)
        if visible:
            if tab in sess.visible_tabs or len(sess.visible_tabs) < VISIBLE_TABS_CAP:
                sess.visible_tabs.add(tab)
        else:
            sess.visible_tabs.discard(tab)
        sess.visible = bool(sess.visible_tabs)
        if sess.visible:
            sess.seen_at = self._clock()
        if sess.stream is not None:
            await sess.stream.set_visible(sess.visible)

    def ack(self, session_key: str, seq: int, stream: str | None = None) -> bool:
        """The card received frame ``seq`` of ``stream``.

        The frame header names its stream (``frame_header``) and ``seq`` restarts at 1
        with every stream, so an ack that names another stream (a late ack for the
        stream a tab switch just replaced) must not release the new stream's frame
        of the same number early. A caller that names no stream acks the current one.
        """
        sess = self._sessions.get(session_key)
        if sess is None or sess.stream is None:
            return False
        sess.seen_at = self._clock()
        if stream is not None and stream != getattr(sess.stream, "stream_id", stream):
            return False
        return sess.stream.ack(int(seq))

    async def claim(self, session_key: str) -> bool:
        """The person takes input. ``False`` only when someone else holds it.

        The lock is taken first, so the op route refuses anything that arrives from
        now on; then the op in flight (if any) is cancelled and the fence awaited,
        so the takeover is confirmed only once the agent has stopped touching the
        tab. The state is published ``in_control`` only if the lock is still held
        after the awaits: an Esc that lands in between has already said ``live``.
        """
        sess = self._session(session_key)
        if sess.releasing:
            # The last takeover's releases are still going out; this one starts after.
            await sess.released.wait()
        if sess.state in (STATE_DONE, STATE_ERROR):
            # A finished card has no browser to take: the stream is gone and the
            # agent is not driving anything to be fenced off.
            raise LookupError("turn_over")
        if not sess.lock.claim(USER):
            return False
        if sess.park_resumed:
            # Taken back before the parked op's poll saw the hand-back: that op waits
            # again, on its first hold's end, and is not resumed by the earlier one.
            sess.parked = True
            sess.park_resumed = False
        # A call still polling waits for this takeover's hand-back, not the last one.
        sess.hold_handed_back = False
        sess.claim_turn = sess.turn_id
        sess.seen_at = self._clock()
        sess.acts = next(_ACTS)
        sess.run = RunCount()
        sess.released.clear()
        task = sess.op_task
        if task is not None and not task.done():
            sess.op_interrupted = True
            task.cancel()
        async with sess.op_fence:
            pass
        if sess.window_gone:
            # Its window closed while this waited on the fence: no tab to take.
            sess.lock.release()
            sess.released.set()
            raise LookupError("turn_over")
        if not sess.lock.held():
            return True
        if sess.state not in ("", STATE_LIVE, STATE_IN_CONTROL):
            # Kept for the hand-back, as a state reported during the takeover is.
            sess.queued_state = sess.state
        sess.state = STATE_IN_CONTROL
        if sess.stream is not None:
            await sess.stream.set_takeover(True)
        if sess.lock.held():
            await self._emit_now(sess)
        return True

    async def release(self, session_key: str, *, note: str = "", choice: str = "") -> str:
        """Hand back, with what the person said (already checked by the route).

        A *note* or *choice* goes to the agent's op parked on this takeover
        (:meth:`park`), whose hand-back poll takes it: ``"agent"``. With no op
        parked (the turn ended, the parked op's hold ran out, or the agent is
        between browser ops and may end
        its turn without another), the card sends it as the person's next chat
        message instead -- queued behind a running turn like anything typed -- so
        it is never held for an op that may not come: ``"chat"``. Nothing said:
        ``""``. The note is recorded on the replay as the person's event.
        """
        sess = self._sessions.get(session_key)
        if sess is None:
            return ""
        if sess.releasing:
            # Already being handed back (the idle expiry): nothing more to release.
            await sess.released.wait()
        said = bool(note or choice)
        if said:
            self._record_handback(sess, note, choice)
        was_held = sess.lock.held()
        if was_held and sess.fold_on_release:
            # The agent's turn ended while the person held the browser: this hand-back
            # is what folds the card (see ``turn_ended``).
            stream = sess.stream
            held = self._take_held(sess)

            async def _quiet() -> None:
                if stream is not None:
                    await stream.set_takeover(False)

            sess.chat_words += said
            await self._release_input(sess, held, stream, lambda: self._fold(sess), _quiet)
            return DELIVERED_CHAT if said else ""
        waiting = sess.parked and self._clock() < sess.parked_until
        sess.parked = False
        sess.park_resumed = sess.park_resumed or waiting
        if said and waiting and not sess.turn_over and sess.handback is None:
            sess.handback = {"choice": choice, "note": note}
            delivered = DELIVERED_AGENT
        elif said:
            delivered = DELIVERED_CHAT
            sess.chat_words += 1
        else:
            delivered = ""
        # Words sent to chat clear the flag: no call polling past the end runs behind them.
        sess.hold_handed_back = (sess.hold_handed_back or waiting) and delivered != DELIVERED_CHAT
        sess.handback_options = []
        sess.input_rect = None

        if was_held:
            stream, held = sess.stream, self._take_held(sess)
            await self._release_input(sess, held, stream, lambda: self._let_go(sess))
        else:
            self._let_go(sess)
        if sess.stream is not None:
            await sess.stream.set_takeover(False)
        queued, sess.queued_state = sess.queued_state, ""
        if sess.state == STATE_IN_CONTROL:
            sess.state = queued or STATE_LIVE
        if was_held:
            await self._emit_now(sess)
        return delivered

    def park(self, session_key: str) -> None:
        """An agent op was answered ``hold``: it waits for this takeover's hand-back."""
        sess = self._sessions.get(session_key)
        if sess is not None and sess.lock.held():
            sess.parked = True
            sess.park_resumed = False
            # Every park is a hold of its own, a re-park after a hand-back too: the
            # shim restarts its own deadline when the op it re-posts is held again.
            sess.parked_until = self._clock() + HOLD_TIMEOUT_S
            sess.hold_words = sess.chat_words

    def hold_over(self, session_key: str) -> bool:
        """The parked op's hold ended, and no hand-back inside it still stands.

        Its poll then stops the op instead of resuming it: a hand-back after the end,
        or a later one whose words went to chat (:meth:`release`), would otherwise
        run the op behind words the agent never sees.
        """
        sess = self._sessions.get(session_key)
        return (
            sess is not None
            and sess.parked_until > 0.0
            and not sess.hold_handed_back
            and self._clock() >= sess.parked_until
        )

    def handback_seen(self, session_key: str) -> None:
        """A parked op's poll saw the hand-back: a later claim has nothing to re-park.

        The hold's end and ``hold_handed_back`` stay as they are: another call parked
        on the same hold may still be polling; past the end it resumes while
        ``hold_handed_back`` stands, else it is told ``hold_over``. The next
        :meth:`park` or turn sets a fresh end.
        """
        sess = self._sessions.get(session_key)
        if sess is not None:
            sess.park_resumed = False

    def take_handback(self, session_key: str) -> dict[str, str] | None:
        """What the person said at the hand-back, once: the agent's op takes it."""
        sess = self._sessions.get(session_key)
        if sess is None or sess.handback is None:
            return None
        said, sess.handback = sess.handback, None
        return said

    def set_handback_options(self, session_key: str, raw: Any) -> None:
        """The choices the agent's parked op offers (see :func:`handback_options`)."""
        sess = self._sessions.get(session_key)
        options = handback_options(raw)
        if sess is None or options == sess.handback_options:
            return
        sess.handback_options = options
        self._emit(sess)

    def ask_ran_out(self, session_key: str, ask_id: str, kind: str) -> None:
        """A step's own card got no answer in its time (:meth:`LiveSession.offer_again`)."""
        sess = self._sessions.get(session_key)
        if sess is not None:
            sess.offer_again(ask_id, kind)
            self._emit(sess)

    def ask_dropped(self, session_key: str) -> None:
        """The card offers nothing to open again any more."""
        sess = self._sessions.get(session_key)
        if sess is not None and sess.ask_lapsed is not None:
            sess.ask_lapsed = None
            self._emit(sess)

    async def ask_changed(self, session_key: str) -> None:
        """Publish the card's ``ask`` field after a quick ask was set, moved or ended."""
        sess = self._sessions.get(session_key)
        if sess is not None:
            await self._emit_now(sess)
        self._ask_moved(session_key)

    def _record_handback(self, sess: LiveSession, note: str, choice: str) -> None:
        rec = self.recorder
        if rec is None:
            return
        from kiro_crew.browser_harness.recording import now_ms, user_event

        said = " - ".join(t for t in (choice, note) if t)
        try:
            rec.event(
                sess.session_key,
                user_event("other", now_ms(), sess.url, label=said),
            )
        except Exception:  # noqa: BLE001 - a replay event never fails the hand-back
            logger.debug("browser live: hand-back event not recorded", exc_info=True)

    async def input_event(self, session_key: str, event: dict[str, Any]) -> int:
        """Dispatch one card event. Raises ``InputEventError`` or ``LookupError``."""
        sess = self._sessions.get(session_key)
        if sess is None or not sess.lock.held() or sess.lock.owner != USER:
            raise LookupError("not_in_control")
        sess.seen_at = self._clock()
        stream = sess.stream
        if stream is None or not stream.session_id:
            raise LookupError("no_stream")
        parsed = parse_input_event(event)
        # The ratio of the frame the card drew, not of the stream's newest frame
        # (see ``takeover.frame_scale``).
        scale = frame_scale(
            parsed,
            float(getattr(stream, "device_width", 0.0) or 0.0),
            float(getattr(stream, "scale", 1.0) or 1.0),
        )
        if sess.input_rect is not None and not _inside_scope(parsed, sess.input_rect, scale):
            # A scoped takeover (a human_check): only the widget's box takes input.
            return 0
        # Before it goes out: a frame the page sends while this event is handled (a
        # press can take 40 ms) is already one the person is driving (see
        # ``LiveStream.note_input``).
        stream.note_input()
        async with sess.input_fence:
            if (
                sess.releasing
                or not sess.lock.held()
                or sess.lock.owner != USER
                or sess.stream is not stream
            ):
                # Handed back while this event waited behind the one in flight.
                raise LookupError("not_in_control")
            # This takeover's held input, read once: a hand-back during a wait below
            # swaps in a fresh one, and a press sent after must land in the one the
            # hand-back releases.
            held = sess.held
            # A move goes out without waiting for the last move's acknowledgement, at
            # most MOVES_IN_FLIGHT of them (Chrome folds queued moves into one), so a
            # slow slider handler never holds the newest position back; any other
            # event waits for them, so a press or key never overtakes a move.
            if parsed.type == "mouse" and parsed.action == "move":
                sess.moves = [t for t in sess.moves if not t.done()]
                if len(sess.moves) >= MOVES_IN_FLIGHT:
                    await _settle(sess.moves[:1])
                    sess.moves = sess.moves[1:]
                task = asyncio.ensure_future(
                    dispatch_input(stream.relay, stream.session_id, event, scale=scale, held=held)
                )
                # A move the page refused is one lost position, read here so it is
                # never an unretrieved task error.
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
                sess.moves.append(task)
                # Its send starts before this returns: the next event's send comes after.
                await asyncio.sleep(0)
                sent = 1
            elif parsed.type == "wheel":
                # Chrome takes a CDP wheel as one jump, so the turn glides instead: a
                # share of it each frame (_wheel_glide).
                await _add_turn(sess, stream, event, parsed.dx, parsed.dy, scale, held)
                sent = 1
            else:
                await _settle(sess.moves)
                sess.moves = []
                # A press or key lands where the scroll has finished going.
                await _wheel_settle(sess)
                sent = await dispatch_input(
                    stream.relay,
                    stream.session_id,
                    event,
                    scale=scale,
                    held=held,
                    frames=getattr(stream, "frames", None),
                )
        if self.recorder is not None and (sent or parsed.type not in ("cut", "paste")):
            # Validated already (parse_input_event raised otherwise). The recorder keeps
            # no typed text: keystrokes count as characters, never as what was typed.
            self.recorder.user_input(session_key, parsed, sess.url)
        return sent

    async def selected_text(self, session_key: str, *, cutting: bool = False) -> tuple[str, str]:
        """What the person selected on the page and its id (``page_edit.selected_text``), for
        their own clipboard, while they hold input.

        Raises ``LookupError`` like :meth:`input_event`, and when the selection cannot be
        read. In a scoped takeover (a
        human_check) the page outside the widget is not theirs to read: nothing.
        """
        sess = self._sessions.get(session_key)
        if sess is None or sess.lock.owner != USER:
            raise LookupError("not_in_control")
        sess.seen_at = self._clock()
        # Behind the input before it: a Ctrl+A or a drag still on its way selects first.
        async with sess.input_fence:
            stream = sess.stream
            if sess.releasing or sess.lock.owner != USER:
                raise LookupError("not_in_control")
            if stream is None or not stream.session_id:
                raise LookupError("no_stream")
            if sess.input_rect is not None:
                return "", ""
            frames = getattr(stream, "frames", None)
            read = page_edit.selected_text(stream.relay, stream.session_id, frames, cutting=cutting)
            try:
                # Later input waits behind this; the card has given up by then too.
                return await asyncio.wait_for(read, timeout=SELECTION_TIMEOUT_S)
            except asyncio.TimeoutError:
                raise LookupError("selection_unreadable") from None

    async def focused_field(self, session_key: str) -> dict[str, Any]:
        """The page's focused field kind while the person holds input (see ``takeover``)."""
        sess = self._sessions.get(session_key)
        if sess is None or sess.lock.owner != USER or sess.stream is None:
            return {"editable": False, "kind": "", "mode": ""}
        stream = sess.stream
        if not stream.session_id:
            return {"editable": False, "kind": "", "mode": ""}
        return await focused_field(stream.relay, stream.session_id, getattr(stream, "frames", None))

    async def reopen(
        self,
        session_key: str,
        relay: Relay | None = None,
        *,
        stream_factory: Callable[..., LiveStream] | None = None,
    ) -> str:
        """The finished card's "Open live": stream the tab it showed again.

        The screencast restarts on ``shown_target`` through *relay* (the gateway's
        current one; the last stream's when ``None``) and the card is ``live`` again
        under the SAME ``turn_id``, so the card that folded is the card that grows
        back, and Take over / Hand back work on it exactly as during a turn. The
        session's turn stays over: a later turn that never browses does not fold
        the view (:meth:`turn_ended`), a turn that browses joins it, and
        :meth:`close_view` folds it on the person's word.

        Fenced like a claim: under the session's op fence, so it never lands inside
        an op. It moves no daemon tab and runs no op, so it does not take the
        chat window's lock. Refuses a tab another session owns, and a tab the
        relay does not list (``tab_gone``, published as ``tab: closed``).
        """
        sess = self._sessions.get(session_key)
        if sess is None or not sess.shown_target:
            return REOPEN_TAB_GONE
        if sess.stream is not None:
            return REOPEN_LIVE
        if not sess.turn_over:
            # A turn that has not ended is the agent's: its own ops start the stream.
            raise LookupError("turn_running")
        if not self._config.enabled:
            return REOPEN_LIVE_OFF
        relay = relay if relay is not None else sess.last_relay
        target = sess.shown_target
        if not tab_alive(relay, target) or self._owned_elsewhere(session_key, target):
            return self._tab_gone(sess)
        assert relay is not None  # tab_alive is False without one
        async with sess.op_fence:
            if sess.stream is not None:
                return REOPEN_LIVE
            sess.seen_at = self._clock()
            if self.recorder is not None:
                # The reopened view is the same card: it records into the same turn,
                # which :meth:`close_view` (through ``_fold``) ends again.
                self.recorder.turn_started(session_key, sess.turn_id, sess.url)
            try:
                stream = await self.start_stream(
                    session_key,
                    relay,
                    target,
                    browser=sess.browser,
                    headless=sess.headless,
                    url=sess.url,
                    title=sess.title,
                    stream_factory=stream_factory,
                )
            except Exception:  # noqa: BLE001 - the tab closed between the check and the attach
                logger.debug("browser live: reopen could not attach", exc_info=True)
                if self.recorder is not None:
                    self.recorder.turn_ended(session_key)
                return self._tab_gone(sess)
            if stream is None and self.recorder is not None:
                self.recorder.turn_ended(session_key)
        return REOPEN_LIVE if stream is not None else REOPEN_LIVE_OFF

    def keep(self, session_key: str, seconds: float) -> None:
        """This window stays *seconds* more: a turn starts that goes on in it."""
        sess = self._sessions.get(session_key)
        if sess is not None:
            sess.kept_until = self._clock() + seconds

    def kept(self, session_key: str) -> bool:
        """Whether the window is kept (:meth:`keep`), or for a turn that is still to start."""
        sess = self._sessions.get(session_key)
        return sess is not None and (sess.owed is not None or self._clock() < sess.kept_until)

    def seen_for(self, session_key: str) -> float:
        """Seconds since this card last showed a sign of life on a person's screen."""
        sess = self._sessions.get(session_key)
        return self._clock() - sess.seen_at if sess is not None else float("inf")

    def _owned_elsewhere(self, session_key: str, target_id: str) -> bool:
        return any(
            key != session_key and target_id in other.targets
            for key, other in self._sessions.items()
        )

    def _tab_gone(self, sess: LiveSession) -> str:
        sess.tab_closed = True
        self._emit(sess)
        return REOPEN_TAB_GONE

    async def close_view(self, session_key: str) -> bool:
        """Fold a view whose turn is over (a reopened one, or a takeover held past it).

        Stops the stream, opens the lock and publishes ``done``. ``False`` when there
        is nothing to fold: no session, already done, or a turn still running (that
        card folds at the turn's end, never on this route).
        """
        sess = self._sessions.get(session_key)
        if sess is not None and sess.releasing:
            await sess.released.wait()
        if sess is None or sess.state == STATE_DONE or not sess.turn_over:
            return False
        if not sess.lock.held():
            self._fold(sess)
            return True
        sess.owed = None  # closing the view is no hand-back
        stream = sess.stream

        async def _quiet() -> None:
            if stream is not None:
                await stream.set_takeover(False)

        await self._release_input(
            sess, self._take_held(sess), stream, lambda: self._fold(sess), _quiet
        )
        return True

    async def open_in_browser(self, session_key: str) -> bool:
        """Focus the real tab the card shows or showed.

        ``Target.activateTarget`` on the session's tab goes through the relay's flat
        connection and needs no screencast: a finished turn (``turn_ended`` dropped
        the stream, the tab stays open in the person's Chrome) is still focusable.
        ``Page.bringToFront`` is added while a stream session is attached.
        """
        sess = self._sessions.get(session_key)
        if sess is None:
            return False
        stream = sess.stream
        target = stream.target_id if stream is not None else sess.target_id
        relay = sess.relay
        if relay is None or not target or getattr(relay, "closed", False):
            return False
        try:
            await relay.send("Target.activateTarget", {"targetId": target})
            if stream is not None and stream.session_id:
                await relay.send("Page.bringToFront", {}, stream.session_id)
        except Exception:
            logger.debug("open-in-browser failed", exc_info=True)
            return False
        return True

    # ── delivery ───────────────────────────────────────────────────────────

    async def _send_frame_blob(self, sess: LiveSession, blob: bytes) -> None:
        if self._send_frame is None:
            return
        try:
            await self._send_frame(blob)
        except Exception:
            logger.debug("live frame send failed", exc_info=True)

    def _publishable(self, sess: LiveSession) -> bool:
        """A state to show, a sender to show it through, and the live view turned on.

        ``browser.live.enabled=false`` is "no card": with no event the dashboard never
        mounts one, while the browser ops keep running underneath.
        """
        return self._publish is not None and bool(sess.state) and self._config.enabled

    def snapshot_events(self) -> list[dict[str, Any]]:
        """Every session's current ``browser_live`` payload, redacted, as published.

        For an owner tab that just connected: events go out only on a change, so a
        reloaded dashboard would otherwise show no card (and no pending quick ask)
        until the next change, which a parked ask never makes.
        """
        out: list[dict[str, Any]] = []
        for sess in list(self._sessions.values()):
            if not self._publishable(sess):
                continue
            try:
                out.append(redact_wire(live_event(sess)))
            except Exception:
                # As ``_emit_now``: this chat's card waits for its next change, and
                # every other chat's still goes out.
                logger.debug("browser_live snapshot skipped a session", exc_info=True)
        return out

    async def _emit_now(self, sess: LiveSession) -> None:
        publish = self._publish
        if publish is None or not self._publishable(sess):
            return
        try:
            await publish(LIVE_EVENT, redact_wire(live_event(sess)))
        except Exception:
            logger.debug("browser_live publish failed", exc_info=True)

    def _emit(self, sess: LiveSession) -> None:
        """Publish from a sync caller: scheduled on the running loop, dropped without one."""
        if not self._publishable(sess):
            return
        self._spawn(self._emit_now(sess))

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task: asyncio.Task[Any] = loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        """Stop every stream (gateway shutdown)."""
        for sess in list(self._sessions.values()):
            stream, sess.stream = sess.stream, None
            if stream is not None:
                try:
                    await stream.stop()
                except Exception:
                    logger.debug("live stream stop failed", exc_info=True)
        for task in list(self._tasks):
            task.cancel()


_HUB: LiveHub | None = None


def get_live_hub() -> LiveHub:
    """The gateway's one hub, created on first use."""
    global _HUB
    if _HUB is None:
        _HUB = LiveHub()
    return _HUB


def reset_live_hub() -> None:
    """Drop the singleton (tests)."""
    global _HUB
    _HUB = None


__all__ = [
    "LIVE_EVENT",
    "LiveHub",
    "LiveSession",
    "OpMark",
    "STATES",
    "STATE_DONE",
    "STATE_ERROR",
    "STATE_IN_CONTROL",
    "STATE_LIVE",
    "STATE_LOGIN_NEEDED",
    "STATE_WAITING_ALLOW",
    "Step",
    "get_live_hub",
    "live_event",
    "reset_live_hub",
]
