"""Tell the agent budget when a turn waits in tool calls with no model call of its own.

The learned throttle cap (:mod:`kiro_crew.learned_throttle_cap`) stands in for the
account's request rate by counting agent turns. A turn whose every open call is a
shell command, an MCP tool (Kiro Crew's own ``wait``, ``ask_question``,
``spawn_run`` included: a Crew sub-agent holds its own counted slot), or a
named built-in, waiting on its result or on an approval card, sends no model
request. The session handle reports that state, keyed by the Kiro Crew session
that owns it, through :meth:`AgentBudget.note_in_tool`, at each point it can
change. A call dispatched, or a call ended with others still open, starts the
wait again: the model ran, or may run next. The model's own text, its preview of
a call's input (:data:`MODEL_WRITING_UPDATE`), a native sub-agent's frame and the
per-prompt clear make the turn not parkable.

Never parkable, because a model call of the turn may run inside or beside it, or
because the handle cannot prove the call ended:

* a harness's own sub-agent call (``tool_silence.HARNESS_SUBAGENT_TOOLS``) and any
  turn with a native sub-agent this prompt: the child's model calls run inside the
  turn and are counted nowhere else;
* a built-in its harness never ends (``tool_silence.is_unterminated_builtin``),
  a call with no ``toolCallId``, a built-in that names neither its tool nor itself
  as a shell, and a tracker that evicted a call this turn.

Only the harnesses the cap learns on (``ACP_BACKENDS_LEARNED_THROTTLE_CAP``) report.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.acp.tool_silence import (
    HARNESS_SUBAGENT_TOOLS,
    _bare_tool_name,
    is_unterminated_builtin,
)
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: The ``sessionUpdate`` kiro-cli streams while the model writes a call's input
#: (its preview, before the ``tool_call``): the model is running.
MODEL_WRITING_UPDATE = "tool_call_chunk"


def _call_parkable(backend: Any, call_id: str, state: Any) -> bool:
    if not call_id:
        return False
    server = getattr(state, "mcp_server_name", "") or ""
    tool_name = getattr(state, "tool_name", "") or ""
    if server:
        return True
    if getattr(state, "is_shell", False):
        return True
    if not tool_name or _bare_tool_name(tool_name) in HARNESS_SUBAGENT_TOOLS:
        return False
    return not is_unterminated_builtin(backend, server=server, tool_name=tool_name)


def turn_parkable(handle: Any) -> bool:
    """Whether every tool call *handle*'s turn has open is one with no model call in it."""
    if (
        getattr(handle, "_native_child_sids", None)
        or getattr(handle, "_native_child_overflow", 0)
        or getattr(handle, "_kas_subagent_roster", None)
    ):
        return False
    tracker = handle._tool_tracker
    if not tracker.any_active or tracker.evicted:
        return False
    backend = getattr(handle._runtime, "acp_backend", "")
    return all(_call_parkable(backend, call_id, state) for call_id, state in tracker.states())


def note_park_state(handle: Any, *, restart: bool = False, parkable: bool | None = None) -> None:
    """Report *handle*'s turn's park state to the agent budget. Never raises.

    *restart*: the model just ran. *parkable*: the state when the caller already
    knows it (``False`` at the per-prompt clear), else read off the handle.
    """
    if not runtime_fabric_on():
        return  # the agent budget runs only with the runtime fabric on
    if parkable is False and not restart and not getattr(handle, "_park_state", False):
        return  # nothing reported to take back: the common frame (the model's text)
    try:
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_LEARNED_THROTTLE_CAP

        if getattr(handle._runtime, "acp_backend", None) not in ACP_BACKENDS_LEARNED_THROTTLE_CAP:
            return
        from kiro_crew.agent_budget import AGENT_BUDGET

        state = turn_parkable(handle) if parkable is None else parkable
        if not restart and state == getattr(handle, "_park_state", False):
            return  # the model's text streams many frames: say a state once
        handle._park_state = state
        AGENT_BUDGET.note_in_tool(handle._session_key or "", state, restart=restart)
    except Exception:  # noqa: BLE001 - a report must never fail a frame
        logger.debug("park state report failed", exc_info=True)
