"""The ``/clear`` boundary in a transcript: the typed user row that starts a session over.

Kept free of dashboard imports so the context builder can stop its replay at the
same boundary the dashboard's derivations stop at.
"""

from __future__ import annotations

from typing import Any

CLEAR_COMMAND = "/clear"


def is_clear_command_row(msg: Any) -> bool:
    """Whether *msg* is a user row that typed ``/clear``.

    Matches the runner's own test (``chat_turn/slash_commands.py``): the first
    word of the message, case-insensitive. The user row is the boundary because
    it is durable and every harness writes it, while the confirmation row's text
    differs per harness and a native clear empties only the in-memory window, so
    a restore brings the earlier rows back.
    """
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return False
    content = msg.get("content")
    if not isinstance(content, str):
        return False
    words = content.split(maxsplit=1)
    return bool(words) and words[0].lower() == CLEAR_COMMAND


#: The hidden row a queued conversation discard (``reset_conversation``) leaves in
#: the transcript where it landed. ``notice`` is display-only, so no model-facing
#: read carries it, and the dashboard draws nothing for this kind.
CONVERSATION_RESET_ROLE = "notice"
CONVERSATION_RESET_KIND = "conversation_reset"
#: ``meta`` key naming the session the reset dropped. Only that session's replay
#: stops at the row, so a row that reached another transcript (a slot rebound
#: while it was unsaved, a fork) cuts nothing there.
CONVERSATION_RESET_SESSION = "session"


def is_conversation_reset_row(msg: Any, session_key: str) -> bool:
    """Whether *msg* is the row a landed discard of *session_key*'s conversation left."""
    if not isinstance(msg, dict) or msg.get("role") != CONVERSATION_RESET_ROLE:
        return False
    meta = msg.get("meta")
    return (
        isinstance(meta, dict)
        and meta.get("kind") == CONVERSATION_RESET_KIND
        and meta.get(CONVERSATION_RESET_SESSION) == session_key
    )


def is_replay_boundary_row(msg: Any, session_key: str) -> bool:
    """Whether *session_key*'s replay stops at *msg*: a ``/clear`` or its own landed reset.

    The skip-replay mark a reset leaves is spent by the next cold start, so a
    later one (a context-cap trim, a restart) needs this durable row to keep the
    dropped conversation out.
    """
    return is_clear_command_row(msg) or is_conversation_reset_row(msg, session_key)
