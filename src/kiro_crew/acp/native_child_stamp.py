"""The Agent-call stamp claude-agent-acp puts on a native sub-agent's frames.

One reader for ``_meta.claudeCode.parentToolUseId``, shared by the native-child
reading (``client_native_children``) and the batch window feeds
(``client_tool_events``, ``session_handle_updates``), which must agree on which
frames are a child's.
"""

from __future__ import annotations

from typing import Any


def names_no_owner_yet(update: dict[str, Any]) -> bool:
    """Whether *update* is a claude-agent-acp frame, whose ``tool_call`` may name no owner.

    The adapter sends a sub-agent's call to the parent session eagerly, unstamped and
    with its full arguments, when Claude Code asks permission for it before the Agent
    call has streamed (``client_native_children._late_child_mark``). Only the call's
    later ``tool_call_update`` says whose it is.
    """
    meta = update.get("_meta")
    return isinstance(meta, dict) and isinstance(meta.get("claudeCode"), dict)


def parent_tool_use(update: dict[str, Any]) -> str:
    """The Agent call a frame is stamped with, or ``""`` for an unstamped frame.

    The adapter stamps ``parentToolUseId`` as a string only on a subagent's frames;
    the parent's own frames carry none, or carry it as null.
    """
    meta = update.get("_meta")
    claude_meta = meta.get("claudeCode") if isinstance(meta, dict) else None
    value = claude_meta.get("parentToolUseId") if isinstance(claude_meta, dict) else None
    return value if isinstance(value, str) else ""
