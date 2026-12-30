"""Put MiMo Code's running-state update ahead of the permission request that needs it.

The two MiMo Code permission deferrals in ``acp/client_mimocode_session.py``
(``_defer_mimocode_shell_permission`` and ``_defer_mimocode_side_read_permission``)
read one frame past a request whose argument is not cached yet. This module answers
whether that frame is the part's running update carrying the argument, and re-queues
the two frames, update first. Pure functions over a frame and a buffer: no client
state is read or written here.
"""

from __future__ import annotations

from collections import deque

from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage

#: The permission categories MiMo Code's shell tool asks under with NO metadata,
#: so their request carries no command: ``tool/bash.ts:399-413`` on 0.1.15 asks
#: ``external_directory`` and then ``bash`` with ``metadata: {}``, and the ACP layer
#: forwards a request's metadata as its ``rawInput`` and its category as its
#: ``title`` (``acp/agent.ts:198-205``). ``bash_delete`` is not one of them: it asks
#: with ``{command, deletes}`` (``:424-432``), and only after ``bash`` was answered.
_MIMOCODE_COMMANDLESS_SHELL_ASKS = frozenset({"bash", "external_directory"})


def _is_mimocode_running_input(
    update_frame: JsonRpcMessage, session_id: object, call_id: str, key: str = "command"
) -> bool:
    """Whether *update_frame* is MiMo Code's running-state update carrying *key*.

    MiMo Code sends one ``tool_call_update`` per state of a tool part, and the
    running one carries the parsed input as ``rawInput`` and no output yet
    (``acp/agent.ts:284-336`` on 0.1.15). *key* is the argument the waiting
    permission needs: a shell call's ``command``, a read tool's target.
    """
    frame_params = update_frame.params if isinstance(update_frame.params, dict) else {}
    update = frame_params.get("update")
    update = update if isinstance(update, dict) else {}
    raw_input = update.get("rawInput")
    command = raw_input.get(key) if isinstance(raw_input, dict) else None
    return (
        update_frame.is_method(METHOD_SESSION_UPDATE)
        and isinstance(session_id, str)
        and frame_params.get("sessionId") == session_id
        and update.get("sessionUpdate") == "tool_call_update"
        and update.get("toolCallId") == call_id
        and update.get("status") == "in_progress"
        and isinstance(command, str)
        and bool(command)
        and not update.get("content")
        and not update.get("rawOutput")
    )


def _put_running_input_first(
    buffer: deque, msg: JsonRpcMessage, following: JsonRpcMessage, call_id: str, key: str
) -> bool:
    """Re-queue *msg* behind *following* when that is the running update carrying *key*.

    Both go back on the front of *buffer*, update first, so the dispatcher caches the
    argument before it builds the permission, and True is returned. Any other frame
    is handed back untouched, ahead of everything still queued.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    room = buffer.maxlen is None or len(buffer) <= buffer.maxlen - 2
    if not (room and _is_mimocode_running_input(following, params.get("sessionId"), call_id, key)):
        buffer.appendleft(following)
        return False
    buffer.appendleft(msg)
    buffer.appendleft(following)
    return True
