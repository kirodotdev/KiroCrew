"""``chat.turn.completed``: the frame a dashboard chat sends when one of its turns ends.

The gateway sends it once for every turn that STARTED, and for no other. A turn
started when its crew-log turn opened (``turn/started``, in ``_turn_dispatch_gates``
just before the stream). It carries ids only: the chat's slot key, the turn, and a
result word. Never message text, a title, a tool or a model.

A message the gateway refused, expired, cancelled or dropped before its turn started
sends none: the sender learns that from its own send call, and ``chat_done`` still
ends the cycle. Neither does a local slash command, nor an agent-started turn that
ran nothing.

``turn`` is the slot's turn generation, the number ``chat_done`` and the slot read
(``GET /api/chat/slots/{slot}``) already call ``turn``. ``result`` is one of
:data:`RESULTS`, the words the Crew API's ``turn.completed`` uses.

Who receives it is the slot-scoped event gate's decision
(``ws_event_scope._SLOT_SCOPED_EVENTS``): an App sees it for exactly the chats whose
``chat_done`` it already sees. It is sent from ``_end_turn_tail``, after the turn's
rows are in the slot and before the queue hand-off starts the next turn, so a read
made on the frame returns the turn's reply, and turn N's frame precedes every frame
of turn N+1. ``chat_done`` is unchanged: it still says the chat went idle, once per
queue cycle.

``_turn_close_crew_log`` records the result (:func:`note_turn_closed`), from the
turn's stop reason and whether a terminal event arrived (:func:`ran_result`), the
only place every started turn passes once; if the finally is cut short before the
closer runs, the tail still sends one frame for a turn that opened
(``turn_exit.reached_provider``): ``cancelled`` when ``asyncio.CancelledError``
cut it short, or ``failed`` when another exception did. A turn a gateway shutdown cuts off
before it lands sends none: the shutdown skips that turn's transcript save, so a
read on the frame could miss the reply, and after the restart the turn reads as
interrupted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.drivers.acp_vocab import (
    STOP_CLASS_CANCELLED,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_MAX_TOKENS,
    STOP_REASON_MAX_TURN_REQUESTS,
    classify_stop_reason,
)
from kiro_crew.session import process_shutdown_requested

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _ChatTurn, _TurnExit
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

# A plain module-level string, so the broadcast-classification test resolves it.
CHAT_TURN_COMPLETED = "chat.turn.completed"

RESULT_COMPLETED = "completed"
RESULT_CANCELLED = "cancelled"
RESULT_FAILED = "failed"
RESULT_INCOMPLETE = "incomplete"
RESULTS = frozenset({RESULT_COMPLETED, RESULT_CANCELLED, RESULT_FAILED, RESULT_INCOMPLETE})

#: What ``turn_exit.ended`` holds once the frame was decided, so a second call sends nothing.
_ANNOUNCED = "announced"

#: Limit stops: the turn's steps ran and its reply was cut short.
_INCOMPLETE_REASONS = frozenset({STOP_REASON_MAX_TOKENS, STOP_REASON_MAX_TURN_REQUESTS})


def ran_result(stop_reason: str, *, terminal: bool) -> str:
    """The result of a turn that ran, from its stop reason and whether it ended cleanly.

    *terminal* says the engine sent the turn's terminal event. A cancel wins over
    everything (a Stop can land without one); then a turn with no terminal event
    failed; then a limit stop is ``incomplete``; then the shared stop-reason mapping
    (``classify_stop_reason``) says ``completed`` for a normal end and ``failed``
    for the rest.
    """
    if stop_reason == STOP_REASON_CANCEL_UNACKED:
        # A person asked to stop and the engine did not answer the cancel.
        return RESULT_CANCELLED
    stop_class = classify_stop_reason(stop_reason)
    if stop_class.name == STOP_CLASS_CANCELLED:
        return RESULT_CANCELLED
    if not terminal:
        return RESULT_FAILED
    if stop_reason in _INCOMPLETE_REASONS:
        return RESULT_INCOMPLETE
    return RESULT_COMPLETED if stop_class.is_success else RESULT_FAILED


def note_turn_closed(turn: _ChatTurn) -> None:
    """Record how a turn that ran ended; a turn that never opened records nothing.

    Called from ``_turn_close_crew_log`` before it consumes the terminal payload.
    """
    terminal = turn._crew_log_terminal
    if terminal is None and not turn._crew_log_turn_open:
        # It never started: no crew-log turn opened.
        return
    reason = turn._stop_reason or str((terminal or {}).get("stop_reason") or "")
    turn.turn_exit.ended = ran_result(reason, terminal=terminal is not None)


def announce_turn_end(state: DashboardState, slot: _ChatSlot, turn_exit: _TurnExit) -> str | None:
    """Send the turn's ``chat.turn.completed`` frame, once, if it started; the result
    word it sent, else ``None``. The Crew API's event follows exactly these frames
    (``crew_api_chat_turn_events``)."""
    result = turn_exit.ended
    if result == _ANNOUNCED:
        return None
    turn_exit.ended = _ANNOUNCED
    if process_shutdown_requested(state.sessions) and not turn_exit.landed:
        # The shutdown ended it and skips its transcript save, so a read on the
        # frame could miss the reply; the restart reads it as interrupted.
        return None
    if result is None and turn_exit.reached_provider:
        # It started (``_turn_dispatch_gates`` set this as it opened the crew-log
        # turn), but ``_run_chat``'s finally was cut short before the closer ran,
        # by CancelledError (cancelled) or another exception (failed).
        result = RESULT_FAILED if turn_exit.failed else RESULT_CANCELLED
    if result is None:
        return None
    payload: dict[str, Any] = {"slot": slot.key, "turn": slot._turn_generation, "result": result}
    state.broadcast_ws(CHAT_TURN_COMPLETED, payload)
    return result
