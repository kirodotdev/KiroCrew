"""The stalled-tool end's Runtime Fabric step (row 4.5).

A KAS session's queue is ``requests_only`` only with the switch on
(``session_handle_agent_turns.new_session_queue``). What a cancelled turn read while it
waited for its answer is recorded as its own, so no later turn starts at it.
``session_handle_watchdog._end_stalled_tool`` calls this only when the switch is on.
"""

from __future__ import annotations

from kiro_crew.acp.session_handle_agent_turns import AgentTurnQueue
from kiro_crew.acp.types import JsonRpcMessage


def note_stalled_left(queue: object, read: list[JsonRpcMessage] | None) -> None:
    """Record what the stalled turn left on a ``requests_only`` *queue*.

    *read*: the frames read while the cancel's answer was awaited, before the terminal
    is exposed. ``None`` when no answer is awaited: what its cancel queued is the
    turn's own.
    """
    if not (isinstance(queue, AgentTurnQueue) and queue.requests_only):
        return
    queue.note_left(read if read is not None else list(getattr(queue, "_queue", ())))
