"""The ``wake_me`` tool: a chat sets, lists and cancels its own wakes.

A thin call to ``/api/wakes`` for the strictly verified calling session. The chat is the
one the gateway attests, never an argument. The gateway stores the wake and decides which
rights it has (``channel_host.wakes``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.wakes import (  # noqa: F401
    TOOL_NAME,
    _store_is_set,
    schemas,
)

_TIMEOUT_S = 60.0
_FIELDS = ("action", "text", "in_seconds", "at", "wake_id")


def wake_me(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(TOOL_NAME)
    if err or not sk:
        return err or "wake_me works only from the chat's own turn."
    body = {field: args[field] for field in _FIELDS if args.get(field) is not None}
    d = mcp_core._post("/api/wakes", body, session_key=sk, timeout=_TIMEOUT_S)
    if isinstance(d, dict) and isinstance(d.get("text"), str):
        return d["text"]
    if isinstance(d, dict) and (d.get("code") or d.get("refused")) and not d.get("transport_error"):
        # Refused before the store was asked, and the text is redacted already.
        return f"Not done: {d.get('error') or 'the gateway refused it'}"
    return "The gateway did not answer. List the wakes before you set this one again."


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    TOOL_NAME: wake_me,
}
