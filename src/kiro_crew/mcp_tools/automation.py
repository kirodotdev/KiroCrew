"""The ``schedule``, ``list`` and ``cancel`` tools: a chat schedules wake-ups for itself,
lists and cancels them.

A thin call to ``/api/automation`` for the strictly verified calling session. The chat is the
one the gateway attests, never an argument. The gateway stores the schedule and decides which
rights its wake-ups have (``scheduling.chat_wakes``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_caller import current_tool_call_id
from kiro_crew.mcp_tools.catalog.automation import (  # noqa: F401
    CANCEL,
    LIST,
    SCHEDULE,
    _store_is_set,
    schemas,
)

_TIMEOUT_S = 60.0
_OPS = {SCHEDULE: "schedule", LIST: "list", CANCEL: "cancel", "subscribe": "subscribe"}


def _call(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(name)
    if err or not sk:
        return err or f"{name} works only from the chat's own turn."
    # One copy of the arguments: the gateway checks the running turn's own open call against
    # it and acts on that same copy.
    own = {key: value for key, value in args.items() if not key.startswith("__")}
    body: dict[str, Any] = {"op": _OPS[name], "tool": name, "args": own}
    # The harness id this call came under: only it can take a claude call's open frame.
    body["tool_call_id"] = current_tool_call_id()
    d = mcp_core._post("/api/automation", body, session_key=sk, timeout=_TIMEOUT_S)
    if isinstance(d, dict) and isinstance(d.get("text"), str):
        return d["text"]
    if isinstance(d, dict) and (d.get("code") or d.get("refused")) and not d.get("transport_error"):
        # Refused before the store was asked, and the text is redacted already.
        return f"Not done: {d.get('error') or 'the gateway refused it'}"
    return "The gateway did not answer. List the schedules before you set this one again."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    SCHEDULE: _call,
    LIST: _call,
    CANCEL: _call,
}
