"""The ``schedule``, ``list``, ``cancel`` and ``wake_me`` tools: a chat schedules wake-ups for
itself, lists and cancels them.

A thin call to ``/api/automation`` for the strictly verified calling session. The chat is the
one the gateway attests, never an argument. The gateway stores the schedule and decides which
rights its wake-ups have (``scheduling.chat_wakes``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.automation import (  # noqa: F401
    CANCEL,
    LIST,
    SCHEDULE,
    WAKE_ME,
    _store_is_set,
    schemas,
)

_TIMEOUT_S = 60.0
_FIELDS = ("text", "at", "in_seconds", "every_seconds", "cron", "timezone", "to", "id")
_OPS = {SCHEDULE: "schedule", WAKE_ME: "schedule", LIST: "list", CANCEL: "cancel"}


def _call(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(name)
    if err or not sk:
        return err or f"{name} works only from the chat's own turn."
    body: dict[str, Any] = {field: args[field] for field in _FIELDS if args.get(field) is not None}
    # The gateway matches the running turn's own open call by these.
    body.update(op=_OPS[name], tool=name, args=dict(args))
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
    WAKE_ME: _call,
}
