"""Which saved chats the recent-session restore builds, told from their metadata line."""

from __future__ import annotations

import functools
from collections.abc import Container
from typing import TYPE_CHECKING

from kiro_crew import history_patience
from kiro_crew.dashboard.slot_persistence.restore_inputs import _recent_session_slot_name
from kiro_crew.history_state_line import Unsearched

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def recent_session_wanted(
    meta: dict, session: dict, *, folders_only: bool, cutoff: float | None
) -> bool:
    """Whether the restore builds the chat with metadata *meta* and catalog row *session*.
    The row stands in for *meta* where the line cannot be read: it carries the same fields.

    A chat closed with ✕ never comes back. One in a folder or pinned always does. Any
    other comes back unless *folders_only*, or its last activity is before *cutoff*.
    """
    if meta.get("closed"):
        return False
    if meta.get("folder_id") or meta.get("pinned"):
        return True
    if folders_only:
        return False
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on() and meta.get("memory_mode", "persistent") != "persistent":
        return False  # A start brings back no chat that is off the record.
    return cutoff is None or session.get("modified", 0) >= cutoff


def recent_candidates(
    conv_log: ConversationLog,
    sessions: list[dict],
    *,
    folders_only: bool,
    cutoff: float | None,
    skip: Container[str] = frozenset(),
) -> list[dict]:
    """The rows of *sessions* the restore has to read, in order. BLOCKING.

    One worker call for the whole listing: a home keeps thousands of old sessions and
    restores a few dozen, and the listing has just cached every metadata line. Each row
    kept is read and judged again by ``_prefetch_recent_session`` when its turn comes, so
    a chat closed in between is still dropped. One that has a slot is judged too: a reopen
    that fails takes its slot back, and the restore asks for the slot at the chat's turn.
    *skip* names the chats somebody has dealt with already.

    A line that cannot be read now keeps its row, whatever the read raised: the read at the
    chat's turn may succeed, and when it does not, that turn judges the row, which was made
    from the line a moment earlier. A file that gives no answer is not waited for again, so
    its row is judged here.
    """
    asked = [
        session
        for session in sessions
        if (name := _recent_session_slot_name(session.get("key", ""))) is not None
        and name not in skip
        # The row carries a close time only while the line says closed.
        and not session.get("closed_at")
    ]
    wanted = functools.partial(recent_session_wanted, folders_only=folders_only, cutoff=cutoff)

    def _judge(at: int) -> bool:
        session = asked[at]
        key = session.get("key", "")
        try:
            meta, readable = conv_log.first_line_status(key)
            if isinstance(meta, Unsearched) and wanted(meta, session):
                # Not known to be closed yet, and it matters here: this one is searched.
                meta, readable = conv_log.get_metadata_status(key)
        except Exception:  # noqa: BLE001 -- the read at the chat's turn decides
            return True
        if not readable:
            return wanted(session, session) or not history_patience.is_silent(conv_log._path(key))
        return bool(meta) and wanted(meta, session)

    judged = dict(
        history_patience.read_each(
            _judge, range(len(asked)), name=lambda at: str(asked[at].get("key", ""))
        )
    )
    return [
        session
        for at, session in enumerate(asked)
        if (judged[at] if at in judged else wanted(session, session))
    ]
