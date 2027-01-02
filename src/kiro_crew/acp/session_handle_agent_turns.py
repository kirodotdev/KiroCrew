"""Turns the agent starts on its own, on a session of the shared runtime.

Claude Code can start a turn after the dashboard's turn has ended: a
``run_in_background`` command exits and it answers the task notification, or a
background agent asks for a permission. On a per-chat ``AcpClient`` the idle
reader sees that turn (``client_transport._install_idle_reader``). On the shared
runtime every frame of a session already lands in its queue, so nothing has to
read stdout: the queue tells its handle about each frame it takes
(:class:`AgentTurnQueue`), and a frame that starts a turn while no turn reads
calls the chat's callback. The chat then reads that turn with
:func:`stream_unsolicited`, which sends no prompt and runs the user turn's own
loop (``_run_turn``), so permission cards, tool rows and the turn's terminal are
the user turn's own.

Only a host with per-session state builds its queues this way
(``HarnessAdapter.per_session_state``, claude), and a backend in
``ACP_BACKENDS_REQUEST_STARTED_TURNS`` (KAS) builds them ``requests_only``: there
only a permission request opens a turn, so a workflow step's request routed to its
idle parent gets the chat's mode policy and card, and the turn ends on a quiet poll
(``session_handle_dispatch``). Every other session keeps the KAS queue (``SessionFrameQueue``),
which tells its handle only of a turn the engine starts, for the live view
(:func:`note_engine_turn`; harness-parity H13).

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: none (its twelve fields are class defaults on the handle).

Instance fields read: ``_abandoned_prompt_id``, ``_awaited_responses``, ``_queue``,
``_runtime``, ``_session_id``, ``_turn_done``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import AsyncGenerator, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import raw_sdk_tasks
from kiro_crew.acp.client import _effective_prompt_timeout_async
from kiro_crew.acp.client_transport import (
    _AGENT_STARTED_REQUEST_ID,
    _ends_agent_started_turn,
    _starts_agent_turn,
)
from kiro_crew.acp.kas_background_jobs import is_turn_end, starts_wake_turn
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.types import (
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
    TERMINAL_TOOL_STATUSES,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import background_tasks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.computer_use.live_source import WireTurns, wake_began

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The handle's own logger, as every owner module of it logs.
logger = logging.getLogger("kiro_crew.acp.session_handle")

#: The request id an agent-started turn reads under: the per-chat client's, which
#: no response can match (the runtime's ids start at 1 and only grow).
AGENT_STARTED_REQUEST_ID = _AGENT_STARTED_REQUEST_ID


class AgentTurnQueue(asyncio.Queue):  # type: ignore[type-arg]
    """A session queue that tells its handle about each frame it takes.

    ``asyncio.Queue.put`` ends in ``put_nowait``, so this one override sees every
    frame however the runtime queued it. The hook runs after the frame is queued,
    so a turn it starts finds the frame already there.
    """

    def __init__(self, *, requests_only: bool = False) -> None:
        super().__init__()
        #: Told each frame once, as it is queued, whether or not the handle is watched.
        self.on_queued: Callable[[JsonRpcMessage], None] | None = None
        #: Called with each frame, and with None for a reader's wake (the process died).
        self.on_frame: Callable[[JsonRpcMessage | None], None] | None = None
        #: Whether a child's *frame* is queued here between turns, for a turn its
        #: handle reads; None while unwatched. The runtime asks before routing it,
        #: so a request no turn will read is answered fail-closed instead.
        self.opens_turn: Callable[..., bool] | None = None
        #: Only a permission request opens a turn (``ACP_BACKENDS_REQUEST_STARTED_TURNS``).
        self.requests_only = requests_only
        #: What a cancelled turn left queued (``note_left``): the next drain answers it,
        #: and no turn starts at it. Held as weak references (``note_left``), so a
        #: frame that left the queue is not kept here.
        self.left_by_cancelled_turn: tuple[JsonRpcMessage, ...] = ()

    def opens_turn_on(self, msg: JsonRpcMessage) -> bool:
        """Whether *msg* is a frame that can open a turn on this queue at all."""
        return not self.requests_only or _is_permission_request(msg)

    def kept_between_turns(self, msg: JsonRpcMessage) -> bool:
        """Whether a child's *msg* is queued here while no turn reads.

        Every frame on a queue that any frame can open a turn on. On a
        ``requests_only`` one, a permission request and the ``tool_call`` frames
        before it: they carry the call's input, which the turn's approval policy
        reads (``child_low_fidelity``). A child's text between turns is dropped,
        and so is a call that finished with no request: its terminal frame and the
        frames already queued for it, since no later request can need them.
        """
        if not self.requests_only or _is_permission_request(msg):
            return True
        if not msg.is_method(METHOD_SESSION_UPDATE) or not isinstance(msg.params, dict):
            return False
        update = msg.params.get("update")
        if not isinstance(update, dict) or update.get("sessionUpdate") not in (
            UPDATE_TOOL_CALL,
            UPDATE_TOOL_CALL_UPDATE,
        ):
            return False
        status = update.get("status")
        if not isinstance(status, str) or status not in TERMINAL_TOOL_STATUSES:
            return True
        frames = self._queue  # type: ignore[attr-defined]
        # A queued request opens a turn that reads every frame here, this call's too.
        if any(_is_permission_request(m) for m in frames if m is not None):
            return True
        call = (msg.params.get("sessionId"), update.get("toolCallId"))
        for index in range(len(frames) - 1, -1, -1):
            if _tool_call_of(frames[index]) == call:
                del frames[index]
                # The frame leaves unread: it is not owed a task_done().
                self._unfinished_tasks -= 1  # type: ignore[attr-defined]
        return False

    def oldest(self) -> JsonRpcMessage | None:
        """The longest-waiting frame after the last one a cancelled turn left, or None."""
        waiting = getattr(self, "_queue", None) or ()
        refs: Any = self.left_by_cancelled_turn
        left = [f for ref in refs if (f := ref()) is not None]
        if not left:
            self.left_by_cancelled_turn = ()
            return waiting[0] if waiting else None
        last = max((i for i, m in enumerate(waiting) if any(m is f for f in left)), default=-1)
        return waiting[last + 1] if last + 1 < len(waiting) else None

    def note_left(self, frames: list[JsonRpcMessage]) -> None:
        """Record *frames*, read while a cancelled turn waited for its answer, as its own."""
        # None: the sentinel a dead runtime queued, which no weak reference takes.
        refs: Any = tuple(weakref.ref(frame) for frame in frames if frame is not None)
        self.left_by_cancelled_turn = refs

    def put_nowait(self, item: JsonRpcMessage | None) -> None:
        super().put_nowait(item)
        # A KAS queue below told its handle already, of a wake's start.
        if self.on_queued is not None and item is not None and item.live_turn is None:
            self.on_queued(item)
        hook = self.on_frame
        if hook is not None:
            hook(item)


class RequestsOnlyTurnQueue(AgentTurnQueue, SessionFrameQueue):
    """A KAS session's queue: a ``requests_only`` :class:`AgentTurnQueue` that is
    also main's parkable :class:`SessionFrameQueue`, so an idle KAS session drops a
    superseded state frame as on main and a step's request still opens a turn."""

    def __init__(self) -> None:
        super().__init__(requests_only=True)


class KasJobsFrameQueue(AgentTurnQueue, SessionFrameQueue):
    """A KAS session's queue while its chat has background jobs on.

    The KAS session queue (``SessionFrameQueue``: parked between turns, its re-sent
    state frames folded) that also tells its handle about each frame, so the turn KAS
    starts when a job ends is read when it happens (``kas_background_jobs``).
    """


def frame_queue_for(per_session_state: bool, kas_jobs: bool) -> asyncio.Queue:  # type: ignore[type-arg]
    """The queue a new or loaded session gets.

    A host with per-session state (claude) reads the turns its agent starts; a KAS chat
    with background jobs on does too; every other session keeps main's queue.
    """
    if per_session_state:
        return AgentTurnQueue()
    if kas_jobs:
        return KasJobsFrameQueue()
    return SessionFrameQueue()


def watch_agent_turns(self: AcpSessionHandle, callback: Callable[[], None] | None) -> bool:
    """Call *callback* when the agent starts a turn on its own; ``None`` stops it.

    False on a session whose queue is a plain ``asyncio.Queue``: its host starts
    no such turn, so nothing is registered.
    """
    queue = self._queue
    if not isinstance(queue, AgentTurnQueue):
        return False
    self._on_agent_turn = callback
    queue.on_frame = None if callback is None else self._note_queued_frame
    # A prompt whose reader left before its terminal (``_abandoned_prompt_id``)
    # opens no turn until the next prompt closes it (``_note_queued_frame``,
    # ``_rearm_agent_turn``), so nothing would read a frame queued meanwhile.
    if callback is None:
        queue.opens_turn = None
    elif isinstance(queue, KasJobsFrameQueue):
        # KAS opens a turn only with its own turn_start (``_opens_agent_turn``), so a
        # child's request queued between turns opens none by itself. Only a wake
        # turn already pending will read it; otherwise the runtime answers it
        # fail-closed, as for any session with no reader.
        queue.opens_turn = lambda _msg=None: (
            self._abandoned_prompt_id is None and self._agent_turn_start is not None
        )
    elif queue.requests_only:
        queue.opens_turn = lambda msg=None: self._abandoned_prompt_id is None and (
            msg is None or queue.kept_between_turns(msg)
        )
    else:
        queue.opens_turn = lambda _msg=None: self._abandoned_prompt_id is None
    return True


def new_session_queue(
    runtime: object, kas_jobs: bool, queue: asyncio.Queue  # type: ignore[type-arg]
) -> asyncio.Queue:  # type: ignore[type-arg]
    """*queue*, :func:`frame_queue_for`'s answer, or a KAS session's ``requests_only`` one.

    A :class:`RequestsOnlyTurnQueue` only with the runtime fabric on, for a backend in
    ``ACP_BACKENDS_REQUEST_STARTED_TURNS`` on a host with no per-session state whose
    chat has background jobs off; *queue* in every other case. With jobs on, the
    session keeps main's :class:`KasJobsFrameQueue` and its rules.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_REQUEST_STARTED_TURNS as REQUEST_STARTED

    per_session_state = getattr(getattr(runtime, "_harness", None), "per_session_state", False)
    if kas_jobs or per_session_state is True:
        return queue
    from kiro_crew.edition_locks import runtime_fabric_on

    # Off: main's queue, so a request while no turn reads is refused, as on main.
    if runtime_fabric_on() and getattr(runtime, "acp_backend", None) in REQUEST_STARTED:
        return RequestsOnlyTurnQueue()
    return queue


def agent_turn_ends_on_quiet(queue: object) -> bool:
    """Whether a turn the agent started on a session with *queue* ends when it goes quiet.

    True on a ``requests_only`` queue: its backend sends no frame that closes the
    cycle, so the turn a request opened ends once nothing more arrives.
    """
    return isinstance(queue, AgentTurnQueue) and queue.requests_only


def note_engine_turn(handle: AcpSessionHandle, msg: JsonRpcMessage) -> None:
    """Number the turn KAS started when *msg*, just queued, opens one.

    A Kiro Workflows wake, a job's wake or a check-in, also when no reader comes for it.
    A child's own turn is not this session's, nor one that names no session among several.
    """
    if not starts_wake_turn(msg) or msg.fanout_no_owner:
        return
    if msg.params.get("sessionId") in (None, handle._session_id):
        wake_began(handle._session_key, msg)


def number_agent_turns(handle: AcpSessionHandle, queue: AgentTurnQueue) -> None:
    """Number each turn the agent starts on *handle* as its first frame is queued."""
    handle._live_wire = WireTurns()
    # What the session's start left here is no turn's, and a reader may put it back.
    for frame in queue._queue:  # type: ignore[attr-defined]
        if frame is not None:
            frame.live_turn = 0
    queue.on_queued = partial(_note_wire_frame, handle)


def _note_wire_frame(handle: AcpSessionHandle, msg: JsonRpcMessage) -> None:
    """Tell the wire's turns about *msg*, once: a reader may put it back later."""
    wire = handle._live_wire
    if wire is None or msg.fanout_no_owner:
        # A frame that names no session among several is no turn of this one.
        return
    backend = str(getattr(handle._runtime, "acp_backend", "") or "")
    wire.frame(
        getattr(handle, "_session_key", ""),
        msg,
        starts=_starts_agent_turn(msg, backend),
        # The rule its reader ends the turn by (``_dispatch_events``).
        ends=_ends_agent_started_turn(msg) and msg.id not in handle._awaited_responses,
    )
    if msg.live_turn is None:
        msg.live_turn = 0


def _note_queued_frame(self: AcpSessionHandle, msg: JsonRpcMessage | None) -> None:
    """Mark the turn *msg* starts while no turn or request reads this queue.

    Runs synchronously on the reader loop, so the callback is scheduled, not
    called: the reader must not wait on the chat's turn admission. Nothing is
    marked while a prompt's reader left before its terminal
    (``_abandoned_prompt_id``): its late frames are that prompt's tail, which the
    next turn's drain discards, as :func:`_rearm_agent_turn` holds.
    """
    if msg is None:
        # The process died while no turn read: its background work went with it, as on
        # the per-chat client's idle reader. A running turn's own end handles that.
        if not self._runtime.is_alive() and self._turn_done.is_set():
            raw_sdk_tasks.forget_tasks(self)
        return
    # Only a KAS session's store records job wakes (``holds_job_wake``), so this is a
    # no-op on every other backend.
    _note_job_wake_request(self, msg)
    # Main's lines below never read the queue, so a handle without one takes them.
    queue = getattr(self, "_queue", None)
    if isinstance(queue, AgentTurnQueue) and queue.requests_only:
        _note_requested_turn(self, queue, msg)
        return
    if (
        self._agent_turn_start is not None
        or not self._turn_done.is_set()
        or self._awaited_responses
        or self._abandoned_prompt_id is not None
    ):
        return
    raw_sdk_tasks.note_idle_agent_end(self, msg)
    if not _opens_agent_turn(
        msg, str(getattr(self._runtime, "acp_backend", "") or ""), self._session_id
    ):
        return
    self._agent_turn_start = msg
    callback = self._on_agent_turn
    if callback is not None:
        asyncio.get_running_loop().call_soon(_call_agent_turn_callback, callback)


def _note_requested_turn(
    handle: AcpSessionHandle, queue: AgentTurnQueue, msg: JsonRpcMessage
) -> None:
    """:func:`_note_queued_frame` on a ``requests_only`` queue: a permission request opens.

    The turn starts at the oldest frame still waiting that no cancelled turn left: the
    child's ``tool_call`` frames queued before its request (:func:`_requested_start`).
    None means *msg* is itself a turn's that ended, so it starts nothing.
    """
    if (
        handle._agent_turn_start is not None
        or not handle._turn_done.is_set()
        or handle._awaited_responses
        or handle._abandoned_prompt_id is not None
        or not _starts_agent_turn(msg, str(getattr(handle._runtime, "acp_backend", "") or ""))
        or not queue.opens_turn_on(msg)
    ):
        return
    start = _requested_start(queue, handle._session_id, msg)
    if start is None:
        return
    handle._agent_turn_start = start
    callback = handle._on_agent_turn
    if callback is not None:
        asyncio.get_running_loop().call_soon(_call_agent_turn_callback, callback)


def _requested_start(
    queue: AgentTurnQueue, session_id: str, request: JsonRpcMessage
) -> JsonRpcMessage | None:
    """The queued frame a turn opened by *request* starts at, or None: it opens none.

    A request on the session itself needs that session's own ``turn_start`` queued ahead
    of it with no ``turn_end`` since: KAS sends it first in every turn it starts by
    itself. Without one it belongs to a turn that ended (a Stop, a stall, a timeout), so
    it waits for the next drain, which rejects it as main's does; no turn starts at it or
    before it. A prompt's own ``turn_start`` (``starts_wake_turn`` tells them apart) is no
    evidence, nor is any other frame: a call's update can follow its turn's end. A
    child's request names the child's session and needs none.
    """
    waiting = list(queue._queue)  # type: ignore[attr-defined]
    oldest = queue.oldest()
    first, running = None, False
    for frame in waiting[next((i for i, f in enumerate(waiting) if f is oldest), 0) :]:
        if oldest is None or frame is None:
            continue
        params = frame.params if isinstance(frame.params, dict) else {}
        own = params.get("sessionId") == session_id
        if own:
            running = starts_wake_turn(frame) or (running and not is_turn_end(frame))
        if own and not running and _is_permission_request(frame):
            first = None
            continue
        first = first or frame
        if frame is request:
            return first
    return None


def show_queued_request(handle: AcpSessionHandle) -> None:
    """Show the first request a ``requests_only`` queue still holds to the hand-off again.

    A request queued while a turn read, or while a response was awaited, opened nothing
    (:func:`_note_requested_turn`). Called once neither holds it back: at a turn's end and
    at the end of the last response wait. The frames a cancelled turn left, and those
    before them, are passed over (:meth:`AgentTurnQueue.oldest`). A no-op on every other
    queue, on an unwatched one, and while the runtime still counts the turn as active:
    its own last :func:`_rearm_agent_turn` comes after that.
    """
    queue = handle._queue
    if not isinstance(queue, AgentTurnQueue) or not queue.requests_only:
        return
    if handle._on_agent_turn is None:
        return
    if handle._session_id in getattr(handle._runtime, "_turn_active_sessions", ()):
        return
    start = queue.oldest()
    if start is None:
        return
    frames = list(queue._queue)  # type: ignore[attr-defined]
    tail = frames[next(i for i, f in enumerate(frames) if f is start) :]
    for request in [f for f in tail if f is not None and _is_permission_request(f)]:
        _note_requested_turn(handle, queue, request)
        if handle._agent_turn_start is not None:
            return


#: The most permission request ids of job-end turns a handle remembers.
_WAKE_REQUESTS_MAX = 64
#: The most job wake start frames a handle keeps numbered.
_WAKE_STARTS_MAX = 16


def _note_job_wake_request(handle: AcpSessionHandle, msg: JsonRpcMessage) -> None:
    """Remember each permission request a KAS job's wake turn raises, as it is queued.

    From the wake's ``turn_start`` to the next ``turn_end``, whoever then reads the
    frames (the wake's reader, or a prompt whose drain took them over): a channel
    refuses those asks alone (``wake_request_ids``), not the prompt's own.
    """
    if starts_wake_turn(msg):
        # A start already numbered (a requeue, its wake perhaps handed off already)
        # keeps its number; only a new one the store holds as a job wake takes one.
        # Read, not taken: the hand-off that may follow (``_rearm_agent_turn``) takes it.
        known = next((n for frame, n in handle.job_wake_starts if frame is msg), 0)
        if not known and background_tasks.STORE.holds_job_wake(handle._session_id, msg):
            handle.job_wake_seq += 1
            known = handle.job_wake_seq
            handle.job_wake_starts = (*handle.job_wake_starts, (msg, known))[-_WAKE_STARTS_MAX:]
        if known:
            handle._job_wake_open = True
            handle._job_wake_open_seq = known
        return
    if not handle._job_wake_open:
        return
    if is_turn_end(msg):
        handle._job_wake_open = False
        # The wake this end closes, also when a requeue shows an old end again.
        handle.job_wake_ended_seq = max(handle.job_wake_ended_seq, handle._job_wake_open_seq)
    elif msg.is_method(METHOD_REQUEST_PERMISSION) and msg.id is not None:
        if msg.id not in handle.wake_request_ids:
            handle.wake_request_ids = (*handle.wake_request_ids, msg.id)[-_WAKE_REQUESTS_MAX:]


def _opens_agent_turn(msg: JsonRpcMessage, backend: str, session_id: str = "") -> bool:
    """Whether *msg*, queued while no turn reads, opens a turn the agent started.

    KAS opens one only with its own ``turn_start`` for a background job (its wake, or
    a check-in), which the reader loop took as one before queueing it
    (``BackgroundTaskStore.note_wake_start``): a job's card closing, its
    ``_kiro/job/update`` and its notification row arrive between turns too, a job the
    model stopped with ``job_cancel`` sends them with no turn behind them, and a turn
    the engine starts for anything else (a Kiro Workflows step) has no job behind it.
    Every other backend: any activity frame or request (``_starts_agent_turn``).
    """
    if backend == ACP_BACKEND_KAS:
        return starts_wake_turn(msg) and background_tasks.STORE.is_job_wake(session_id, msg)
    return _starts_agent_turn(msg, backend)


def _call_agent_turn_callback(callback: Callable[[], None]) -> None:
    try:
        callback()
    except Exception:
        logger.exception("on_agent_turn callback failed")


def agent_turn_pending(self: AcpSessionHandle) -> bool:
    """Whether a turn the agent started waits in this queue, unread."""
    return self._agent_turn_start is not None


def _take_agent_turn_frames(self: AcpSessionHandle, stale: JsonRpcMessage | None) -> list:
    """The frames from a pending agent-started turn's first frame on, if *stale* is it.

    Called by the pre-turn drain for each frame it takes. On the first frame of a
    pending turn it takes the rest of the queue too and ends the hand-off, so the
    turn starting now reads those frames as its own instead of dropping them, as
    a prompt on the per-chat client does. Empty for any other frame.
    """
    start = self._agent_turn_start
    if start is None or stale is not start:
        return []
    self._agent_turn_start = None
    kept: list[JsonRpcMessage | None] = [stale]
    while True:
        try:
            kept.append(self._queue.get_nowait())
        except asyncio.QueueEmpty:
            return kept


def _hold_job_wake_frame(self: AcpSessionHandle, msg: JsonRpcMessage | None) -> bool:
    """Whether *msg*, read by a KAS compaction request, is a background job's turn; keep it if so.

    ``_kiro/session/compact`` starts no turn: KAS answers it, at once with a refusal
    while the job's turn runs. Its reader would take that turn's first frames for its
    own and end with the answer, and nobody would read the rest, a permission request
    included. So everything from the job's ``turn_start`` on is put aside, apart from the
    compaction's own answer and status, and :func:`_rearm_agent_turn` hands it on.
    """
    if msg is None or msg.method is None or _is_compaction_status(msg):
        return False
    if not self._held_job_wake and not any(start is msg for start, _ in self.job_wake_starts):
        return False
    self._held_job_wake = (*self._held_job_wake, msg)
    return True


def _is_compaction_status(msg: JsonRpcMessage) -> bool:
    """Whether *msg* is KAS reporting on a compaction (``summarization_*``)."""
    update = msg.params.get("update") if isinstance(msg.params, dict) else None
    meta = update.get("_meta") if isinstance(update, dict) else None
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return isinstance(kiro, dict) and str(kiro.get("kind", "")).startswith("summarization_")


def _rearm_agent_turn(self: AcpSessionHandle) -> None:
    """After a turn ends, look again at what is still queued for a turn the agent began.

    A second cycle Claude Code starts while a turn reads arrives with no hand-off
    (``_note_queued_frame`` skips frames while a turn runs), and the turn that just
    ended stopped at its own cycle's end. Taking the queue and putting it back, in
    order, shows each frame to the hook again now that no turn reads, so the first
    one that starts a turn marks it and calls the chat back. Synchronous: no frame
    can arrive between the take and the put. A job's turn a compaction request put aside
    (:func:`_hold_job_wake_frame`) goes back first, whatever else holds.
    """
    queue = self._queue
    if self._held_job_wake:
        _return_job_wake(self)
        return
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        with contextlib.suppress(RuntimeError):  # no running loop: nothing to call back on
            show_queued_request(self)
    if (
        not isinstance(queue, AgentTurnQueue)
        or queue.on_frame is None
        # A requests_only queue is re-read by ``show_queued_request``, not by a rearm.
        or queue.requests_only
        or self._agent_turn_start is not None
        # A turn whose reader left early: its own frames are still arriving, and
        # the next prompt closes it (``_close_abandoned_turn``).
        or self._abandoned_prompt_id is not None
    ):
        return
    held: list[JsonRpcMessage | None] = []
    while True:
        try:
            held.append(queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    for frame in held:
        queue.put_nowait(frame)


def _return_job_wake(handle: AcpSessionHandle) -> None:
    """Put the job's turn *handle* holds back at the head of its queue, and hand it off.

    Marked here, not by the queue's hook: the store tells that hook of a job's turn only
    once per start frame, and the turn may have been handed off already when the
    compaction request came.
    """
    held, handle._held_job_wake = handle._held_job_wake, ()
    queue = handle._queue
    frames: list[JsonRpcMessage | None] = list(held)
    while True:
        try:
            frames.append(queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    if handle._abandoned_prompt_id is None:
        background_tasks.STORE.is_job_wake(handle._session_id, held[0])
        handle._agent_turn_start = held[0]
        if handle._on_agent_turn is not None:
            asyncio.get_running_loop().call_soon(_call_agent_turn_callback, handle._on_agent_turn)
    for frame in frames:
        queue.put_nowait(frame)


async def stream_unsolicited(
    self: AcpSessionHandle, timeout: float | None = None
) -> AsyncGenerator[AcpEvent, None]:
    """Yield the events of the turn the agent started on its own, sending nothing.

    Yields nothing when no such turn is pending or a prompt took its frames. While
    a request wait holds the turn's first frame (``_wait_for_response``), it waits
    until the wait puts it back, as on the per-chat client, so a message sent
    meanwhile queues behind this turn instead of reading the agent's reply. The
    timeout is resolved first, as there, so its config read leaves no gap between
    that check and the turn's drain.
    """
    timeout = await _effective_prompt_timeout_async(timeout)
    while (hold_end := self._agent_turn_hold_end) is not None and not hold_end.is_set():
        await hold_end.wait()
    if (start := self._agent_turn_start) is None:
        return
    try:
        async for event in self._run_turn(_no_request, timeout, agent_started=True):
            yield event
    finally:
        if self._live_wire is not None:
            self._live_wire.reader_left(wake=start.live_turn)


async def _no_request() -> tuple[str, dict]:
    """The request an agent-started turn would send: none (``_run_turn`` skips it)."""
    raise AssertionError("an agent-started turn sends no request")


def _is_permission_request(msg: JsonRpcMessage) -> bool:
    return msg.id is not None and msg.is_method(METHOD_REQUEST_PERMISSION)


def _tool_call_of(msg: JsonRpcMessage | None) -> tuple[object, object] | None:
    """The (session, toolCallId) a queued ``tool_call`` frame is for, else None."""
    if msg is None or not msg.is_method(METHOD_SESSION_UPDATE) or not isinstance(msg.params, dict):
        return None
    update = msg.params.get("update")
    if not isinstance(update, dict) or update.get("sessionUpdate") not in (
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
    ):
        return None
    return msg.params.get("sessionId"), update.get("toolCallId")
