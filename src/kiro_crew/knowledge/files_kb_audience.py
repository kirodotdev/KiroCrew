"""Who may be served Kiro Files knowledge rows.

Only the owner's own chat that has no outbound mirror. A chat mirrored to Discord,
Telegram or a Slack thread republishes every reply to people the owner did not pick
for this content, so it reads as a refusal, and so does a mirror that cannot be read.
Every other asking chat (channel, absent, not the owner, unattested, a sub-agent
child) is refused too. This adds a predicate beside ``callers.OWNER_CHAT``; it does
not change what ``OWNER_CHAT`` means for owner-action cards.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def files_kb_allowed(request: Any) -> bool:
    """True only for an unmirrored owner chat; every failure reads as False."""
    try:
        from kiro_crew.dashboard.session_control_parts.delivery_containment import (
            _probe_channel_mirror_for_key,
        )
        from kiro_crew.owner_actions import callers

        chat = await callers.asking_chat(request)
        if chat.kind != callers.OWNER_CHAT or not chat.session_key:
            return False
        # "" is "no mirror"; a room name or None (unknown) is a refusal.
        return _probe_channel_mirror_for_key(request.app["state"], chat.session_key) == ""
    except Exception:  # noqa: BLE001 - an unreadable answer is a refusal
        logger.debug("files_kb audience check failed", exc_info=True)
        return False
