"""Which saved chats the recent-session restore builds, told from their metadata line."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def recent_session_wanted(
    meta: dict, session: dict, *, folders_only: bool, cutoff: float | None
) -> bool:
    """Whether the restore builds the chat with metadata *meta* and catalog row *session*.

    A chat closed with ✕ never comes back. One in a folder or pinned always does. Any
    other comes back unless *folders_only*, or its last activity is before *cutoff*.
    """
    if meta.get("closed"):
        return False
    if meta.get("folder_id") or meta.get("pinned"):
        return True
    if folders_only:
        return False
    return cutoff is None or session.get("modified", 0) >= cutoff


def recent_candidates(
    conv_log: ConversationLog,
    sessions: list[dict],
    *,
    folders_only: bool,
    cutoff: float | None,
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
            meta and recent_session_wanted(meta, session, folders_only=folders_only, cutoff=cutoff)
        ):
            kept.append(session)
    return kept
