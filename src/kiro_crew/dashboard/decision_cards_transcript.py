"""Which transcript a decision card's thread has: the identity a card is tied to.

A deleted chat's file goes, and a chat that takes its name later starts a new one. A
card remembers this at open (:func:`transcript_of`), and an answer, the Bot's list and
its withdraw check it, so the new chat never takes the old one's cards.
"""

from __future__ import annotations

import asyncio
from typing import Any


async def transcript_of(state: Any, history_key: str) -> str | None:
    """Which transcript *history_key* names now: its metadata line's ``created_at``.

    A deleted chat's file goes, and a chat that takes its name later starts a new one,
    so a card remembers this at open and an answer checks it. ``""`` when nothing is on
    disk yet (the open saves the thread first, and refuses while there is still none);
    None when the line cannot be read now, which tells nothing either way.
    """
    log = getattr(state, "conversation_log", None)
    if log is None or not history_key:
        return ""
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, history_key)
    except Exception:
        return None
    if not readable:
        return None
    return str((meta or {}).get("created_at") or "") if isinstance(meta, dict) else ""
