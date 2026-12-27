"""Whether a channel conversation's saved ``closed`` flag still holds.

The rule ``channel_slots`` reads before it surfaces a session: a close stands until the
channel's own activity is newer than it.
"""

from __future__ import annotations

import math
from typing import Any


def _close_time(meta: dict[str, Any], file_mtime: float | None) -> float | None:
    """Best-known epoch instant *meta*'s ``closed`` flag was written.

    Prefers the explicit ``closed_at`` stamp (written alongside ``closed`` by
    ``_save_slot_to_history``); falls back to the session file's mtime, which
    the closing save set. ``None`` means the instant is unknowable — the
    caller must treat the close as standing.
    """
    raw: Any = meta.get("closed_at")  # float(None) raises TypeError: falls back
    try:
        value = float(raw)  # a bool reads as 0/1, so it is refused below
    except (TypeError, ValueError, OverflowError):  # OverflowError: an int past float range
        return file_mtime
    return value if math.isfinite(value) and not isinstance(raw, bool) else file_mtime


def _close_stands(
    session: dict[str, Any],
    meta: dict[str, Any],
    mtimes: dict[str, float],
) -> bool:
    """True when the user's dismissal of this conversation is still in force.

    A close is not permanent: channel-side activity strictly newer than the
    close means the conversation came back to life after the user dismissed
    it, so it re-qualifies for surfacing. The comparison is against the
    session listing's ``modified`` (the channel file's last write). An unknown
    close instant keeps the close standing, failing toward the user's explicit
    action.

    Only one flag to weigh: the tab and the channel share one transcript, so a
    close is recorded once.
    """
    if not meta.get("closed"):
        return False
    closed_at = _close_time(meta, mtimes.get(session.get("key", "")))
    if closed_at is None:
        return True
    return float(session.get("modified", 0) or 0) <= closed_at
