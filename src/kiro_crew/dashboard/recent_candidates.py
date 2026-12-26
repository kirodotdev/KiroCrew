"""Which saved chats the recent-session restore builds, told from their metadata line."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.snooze_values import kept_like_pinned, wake_activity

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def recent_session_wanted(
    meta: dict,
    session: dict,
    *,
    folders_only: bool,
    cutoff: float | None,
    snooze_room: bool = True,
) -> bool:
    """Whether the restore builds the chat with metadata *meta* and catalog row *session*.

    A chat closed with ✕ never comes back. One in a folder or pinned always does, and
    so does a snoozed one while *snooze_room* (``channel_slot_eligibility.snooze_room``).
    Any other comes back unless *folders_only*, or both its file activity and
    validated wake time are before *cutoff*.
    """
    if meta.get("closed"):
        return False
    if meta.get("folder_id") or kept_like_pinned(
        meta.get("pinned"), meta.get("snoozed_until"), snooze_room=snooze_room
    ):
        return True
    if folders_only:
        return False
    activity = max(float(session.get("modified", 0) or 0), wake_activity(meta))
    return cutoff is None or activity >= cutoff


def recent_candidates(
    conv_log: ConversationLog,
    sessions: list[dict],
    *,
    folders_only: bool,
    cutoff: float | None,
    snooze_room: bool = True,
) -> list[dict]:
    """The rows of *sessions* the restore still has to look at, in order. BLOCKING.

    Reads one metadata line per row, from the log's cache while the file is unchanged. A
    row this drops is one ``_prefetch_recent_session`` would drop. A line that cannot be
    read now keeps its row: that later read may succeed.
    """
    kept: list[dict] = []
    for session in sessions:
        try:
            meta, readable = conv_log.get_metadata_status(session.get("key", ""))
        except Exception:  # noqa: BLE001 -- the per-chat read reports it
            kept.append(session)
            continue
        if not readable or (
            meta
            and recent_session_wanted(
                meta, session, folders_only=folders_only, cutoff=cutoff, snooze_room=snooze_room
            )
        ):
            kept.append(session)
    return kept
