"""Provider-facing repair for tool results interrupted before persistence.

A synthetic result reports *unknown outcome*, never permission to retry. The
original event log is not rewritten by replay-time repair.
"""
from __future__ import annotations

from typing import Any

MISSING_TOOL_RESULT = (
    "Error: Tool result was not recorded (the previous turn may have stopped "
    "after dispatch). Execution outcome is unknown. Verify external side "
    "effects before retrying; do not automatically repeat this action."
)


def _call_ids(message: dict[str, Any]) -> list[str]:
    calls = message.get("tool_calls")
    if not isinstance(calls, list):
        return []
    return list(dict.fromkeys(
        call["id"] for call in calls
        if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"]
    ))


def missing_tail_tool_results(messages: list[dict[str, Any]]) -> list[str]:
    """Find incomplete calls in the last assistant/tool group, if any."""
    received: set[str] = set()
    for message in reversed(messages):
        if not isinstance(message, dict):
            return []
        if message.get("role") == "tool":
            call_id = message.get("tool_call_id")
            if isinstance(call_id, str):
                received.add(call_id)
        elif message.get("role") == "assistant":
            return [call_id for call_id in _call_ids(message) if call_id not in received]
        else:
            return []
    return []


def repair_tool_result_gaps(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Close every interrupted assistant/tool group before provider replay.

    A batch may have partial results, or a later turn already appended after
    it. Insert only absent results, in the same group, without discarding actual
    tool output or changing the stored transcript.
    """
    repaired: list[dict[str, Any]] = []
    pending: dict[str, None] = {}

    def close_group() -> None:
        for call_id in pending:
            repaired.append({"role": "tool", "tool_call_id": call_id,
                             "content": MISSING_TOOL_RESULT})
        pending.clear()

    for message in messages:
        if message.get("role") == "tool":
            call_id = message.get("tool_call_id")
            if isinstance(call_id, str):
                pending.pop(call_id, None)
        else:
            close_group()
        repaired.append(message)
        if message.get("role") == "assistant":
            pending.update(dict.fromkeys(_call_ids(message)))
    close_group()
    return repaired
