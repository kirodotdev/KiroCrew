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
(``session_handle_dispatch``). Every other session keeps a plain ``asyncio.Queue``
and never reaches this module (harness-parity H13).

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: none (its four fields are class defaults on the handle).

Instance fields read: ``_abandoned_prompt_id``, ``_awaited_responses``, ``_queue``,
``_runtime``, ``_turn_done``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING

from kiro_crew.acp.client import _effective_prompt_timeout_async
from kiro_crew.acp.client_transport import _AGENT_STARTED_REQUEST_ID, _starts_agent_turn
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
        self.on_frame: Callable[[JsonRpcMessage], None] | None = None
        #: Whether a child's *frame* is queued here between turns, for a turn its
        #: handle reads; None while unwatched. The runtime asks before routing it,
        #: so a request no turn will read is answered fail-closed instead.
        self.opens_turn: Callable[[JsonRpcMessage], bool] | None = None
        #: Only a permission request opens a turn (``ACP_BACKENDS_REQUEST_STARTED_TURNS``).
        self.requests_only = requests_only
        #: What a cancelled turn left queued (``note_left``): the next drain answers it,
        #: and no turn starts at it.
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
        left, waiting = self.left_by_cancelled_turn, getattr(self, "_queue", None) or ()
        if not left:
            return waiting[0] if waiting else None
        last = max((i for i, m in enumerate(waiting) if any(m is f for f in left)), default=-1)
        return waiting[last + 1] if last + 1 < len(waiting) else None

    def note_left(self, frames: list[JsonRpcMessage]) -> None:
        """Record *frames*, read while a cancelled turn waited for its answer, as its own."""
        self.left_by_cancelled_turn = tuple(frames)

    def put_nowait(self, item: JsonRpcMessage | None) -> None:
        super().put_nowait(item)
        hook = self.on_frame
        if hook is not None and item is not None:
            hook(item)


class RequestsOnlyTurnQueue(AgentTurnQueue, SessionFrameQueue):
    """A KAS session's queue: a ``requests_only`` :class:`AgentTurnQueue` that is
    also main's parkable :class:`SessionFrameQueue`, so an idle KAS session drops a
    superseded state frame as on main and a step's request still opens a turn."""

    def __init__(self) -> None:
        super().__init__(requests_only=True)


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
    queue.opens_turn = (
        None
        if callback is None
        else (lambda msg: self._abandoned_prompt_id is None and queue.kept_between_turns(msg))
    )
    return True


def new_session_queue(runtime: object) -> asyncio.Queue:
    """The queue a new or loaded session of *runtime* gets.

    An :class:`AgentTurnQueue` on a host with per-session state (claude) or a
    backend in ``ACP_BACKENDS_REQUEST_STARTED_TURNS`` with the runtime fabric on
    (``requests_only``); a plain
    :class:`~kiro_crew.acp.session_frame_queue.SessionFrameQueue` on every other.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_REQUEST_STARTED_TURNS as REQUEST_STARTED

    if getattr(getattr(runtime, "_harness", None), "per_session_state", False) is True:
        return AgentTurnQueue()
    from kiro_crew.edition_locks import runtime_fabric_on

    # Off: main's queue, so a request while no turn reads is refused, as on main.
    if runtime_fabric_on() and getattr(runtime, "acp_backend", None) in REQUEST_STARTED:
        return RequestsOnlyTurnQueue()
    return SessionFrameQueue()


def agent_turn_ends_on_quiet(queue: object) -> bool:
    """Whether a turn the agent started on a session with *queue* ends when it goes quiet.

    True on a ``requests_only`` queue: its backend sends no frame that closes the
    cycle, so the turn a request opened ends once nothing more arrives.
    """
    return isinstance(queue, AgentTurnQueue) and queue.requests_only


def _note_queued_frame(self: AcpSessionHandle, msg: JsonRpcMessage) -> None:
    """Mark the turn *msg* starts while no turn or request reads this queue.

    Runs synchronously on the reader loop, so the callback is scheduled, not
    called: the reader must not wait on the chat's turn admission. Nothing is
    marked while a prompt's reader left before its terminal
    (``_abandoned_prompt_id``): its late frames are that prompt's tail, which the
    next turn's drain discards, as :func:`_rearm_agent_turn` holds.
    """
    if (
        self._agent_turn_start is not None
        or not self._turn_done.is_set()
        or self._awaited_responses
        or self._abandoned_prompt_id is not None
        or not _starts_agent_turn(msg, str(getattr(self._runtime, "acp_backend", "") or ""))
        or (isinstance(self._queue, AgentTurnQueue) and not self._queue.opens_turn_on(msg))
    ):
        return
    # On a ``requests_only`` queue the turn starts at the oldest frame still
    # waiting that no cancelled turn left: the child's ``tool_call`` frames queued
    # before its request. None means *msg* is itself left, so it starts nothing.
    queue = self._queue
    start = queue.oldest() if isinstance(queue, AgentTurnQueue) and queue.requests_only else msg
    if start is None:
        return
    self._agent_turn_start = start
    callback = self._on_agent_turn
    if callback is not None:
        asyncio.get_running_loop().call_soon(_call_agent_turn_callback, callback)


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


def _rearm_agent_turn(self: AcpSessionHandle) -> None:
    """After a turn ends, look again at what is still queued for a turn the agent began.

    A second cycle Claude Code starts while a turn reads arrives with no hand-off
    (``_note_queued_frame`` skips frames while a turn runs), and the turn that just
    ended stopped at its own cycle's end. Taking the queue and putting it back, in
    order, shows each frame to the hook again now that no turn reads, so the first
    one that starts a turn marks it and calls the chat back. Synchronous: no frame
    can arrive between the take and the put.
    """
    queue = self._queue
    if (
        not isinstance(queue, AgentTurnQueue)
        or queue.on_frame is None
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
    if self._agent_turn_start is None:
        return
    async for event in self._run_turn(_no_request, timeout, agent_started=True):
        yield event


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
