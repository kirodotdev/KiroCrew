"""Which channel sessions the channel reconciler surfaces as dashboard tabs.

The reconciler (``channel_slots.reconcile_channel_slots``) builds a tab for a
channel conversation that is not closed, not ephemeral, and either recent or
kept: pinned, snoozed or foldered. A dismissal stands until the channel writes
again. ``channel_slots`` re-exports every name here, and callers keep importing
them from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.snooze_values import kept_like_pinned
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.history import is_incognito_transcript
from kiro_crew.messaging.link import is_channel_session_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def _close_time(meta: dict[str, Any], file_mtime: float | None) -> float | None:
    """Best-known epoch instant *meta*'s ``closed`` flag was written.

    Prefers the explicit ``closed_at`` stamp (written alongside ``closed`` by
    ``_save_slot_to_history``); falls back to the session file's mtime, which
    the closing save set. ``None`` means the instant is unknowable — the
    caller must treat the close as standing.
    """
    raw = meta.get("closed_at")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return file_mtime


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


def snooze_slots_left(state: "DashboardState") -> int:
    """How many more snoozed tabs a restore or the reconciler may build past their limits.

    A count that cannot be read counts as all of ``MAX_LIVE_SLOTS``.
    """
    try:
        return max(0, MAX_LIVE_SLOTS - int(state.live_slot_count()))
    except (AttributeError, TypeError, ValueError):
        return MAX_LIVE_SLOTS


def snooze_room(state: "DashboardState") -> bool:
    """Whether a restore or the reconciler may still build a snoozed tab past its limits.

    A snoozed tab is kept like a pinned one, past the restore budget, the restore
    window and the reconciler's age cutoff, and a snooze can last a year. So a
    snoozed tab is built only while the live count is under ``MAX_LIVE_SLOTS``.
    One left out keeps its due time on its line, and the wake fires once it is
    reopened. A count that cannot be read counts as room.
    """
    return snooze_slots_left(state) > 0


def recent_enough(
    session: dict[str, Any], cutoff: float | None, *, folders_only: bool = False
) -> bool:
    """Whether *session* is recent enough to be built without any keep.

    No *cutoff* means no recency filter, so every session is recent. Under
    *folders_only* no session is, because only a kept one is built.
    """
    if folders_only:
        return False
    return cutoff is None or float(session.get("modified", 0) or 0) >= cutoff


def kept_only_by_snooze(meta: dict[str, Any], *, recent: bool) -> bool:
    """Whether only its snooze keeps a session: not pinned, not foldered, not *recent*.

    The one test for the tabs the live-slot cap bounds. :func:`snooze_only_beyond_room`
    and the rechecks that run right before a build all ask it, so they agree on
    which tab counts against the room.
    """
    if meta.get("pinned") or meta.get("folder_id") or recent:
        return False
    return kept_like_pinned(False, meta.get("snoozed_until"))


def snooze_only_beyond_room(
    pending: list[dict[str, Any]],
    *,
    metadata: dict[str, dict[str, Any]],
    cutoff: float | None,
    room: int,
) -> set[str]:
    """The keys of *pending* sessions the snooze room cannot hold in one pass.

    A session is snooze-only when :func:`kept_only_by_snooze` says so. The first
    *room* of them build, in listing order, and the rest wait for a later pass.
    Every other session is outside this bound.
    """
    beyond: set[str] = set()
    taken = 0
    for s in pending:
        key = s.get("key", "")
        if not kept_only_by_snooze(metadata.get(key) or {}, recent=recent_enough(s, cutoff)):
            continue
        taken += 1
        if taken > room:
            beyond.add(key)
    return beyond


def eligible_channel_sessions(
    sessions: list[dict[str, Any]],
    *,
    metadata: dict[str, dict[str, Any]],
    cutoff: float | None,
    mtimes: dict[str, float] | None = None,
    snooze_room: bool = True,
) -> list[dict[str, Any]]:
    """Filter a ``list_sessions()`` result down to channel sessions to surface.

    *metadata* maps session key -> ``get_metadata()`` result. *mtimes* maps the
    same keys to their session-file mtimes, the fallback close instant for a
    ``closed`` flag with no ``closed_at`` stamp (see :func:`_close_stands`);
    with it absent, every close stands. *cutoff* is a unix timestamp; sessions
    older than it are dropped unless pinned, snoozed (while *snooze_room*,
    :func:`snooze_room`) or foldered. ``None`` disables the recency filter
    (mirrors ``restore_window_minutes=0``).

    Pure and side-effect free so the eligibility rules are directly testable.
    """
    out: list[dict[str, Any]] = []
    for s in sessions:
        key = s.get("key", "")
        if not key or not is_channel_session_key(key):
            continue
        meta = metadata.get(key) or {}
        # A close only stands until the channel outruns it: activity newer
        # than the close re-qualifies the session (and the reconciler then
        # clears the stale flag — see reconcile_channel_slots).
        if _close_stands(s, meta, mtimes or {}):
            continue
        # An ephemeral (incognito/temporary) session must never be surfaced as
        # a durable slot; either the metadata line or the listing row can carry
        # the mode, so both are classified.
        modes = (meta.get("memory_mode"), s.get("memory_mode"))
        if any(is_incognito_transcript(m) for m in modes):
            continue
        exempt = kept_like_pinned(
            meta.get("pinned"), meta.get("snoozed_until"), snooze_room=snooze_room
        ) or bool(meta.get("folder_id"))
        if not exempt and cutoff is not None and float(s.get("modified", 0) or 0) < cutoff:
            continue
        out.append(s)
    return out
