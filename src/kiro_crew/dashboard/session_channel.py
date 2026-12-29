"""The channel a dashboard chat's session is started with.

A chat linked to a channel keeps its dashboard-owned session key, so the channel travels
beside the key: the agent's process, its hooks and its tools read it to tell a linked chat
from a direct one, and they read it once, when the session starts. A chat's session can
start before its message, so the turn and every start ahead of it ask here; a second
spelling would leave the chat without its channel whenever its page was open first.
"""

from __future__ import annotations

from typing import Any


def session_channel_id(sessions: Any, slot: Any, session_key: str) -> str | None:
    """The channel *slot*'s session is started with, or None for a chat linked to none.

    The chat's own Slack link first, then any other channel's link that takes messages
    in. A link that only sends out does not own the chat's resume, so such a chat stays a
    direct one.
    """
    link = sessions.get_mirror_link(session_key)
    takes_messages = sessions.mirror_accepts_inbound(session_key)
    return (
        getattr(slot, "_slack_channel", "")
        or (getattr(link, "channel_id", "") if link is not None and takes_messages else "")
        or None
    )
