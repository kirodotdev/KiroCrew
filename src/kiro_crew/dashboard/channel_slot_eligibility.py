"""Which channel sessions the channel reconciler surfaces as dashboard tabs.

The reconciler (``channel_slots.reconcile_channel_slots``) builds a tab for a
channel conversation that is not closed, not ephemeral, and either recent or
kept: pinned, snoozed or foldered. A dismissal stands until the channel writes
again. ``channel_slots`` re-exports every name here, and callers keep importing
them from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.channel_close_rules import _close_stands
from kiro_crew.dashboard.snooze_values import kept_like_pinned, wake_activity
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.history import is_incognito_transcript
from kiro_crew.messaging.link import is_channel_session_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def snooze_room(state: "DashboardState") -> bool:
    """Whether a restore or the reconciler may still build a snoozed tab past its limits.

    A snoozed tab is kept like a pinned one, past the restore budget, the restore
    window and the reconciler's age cutoff, and a snooze can last a year. So a
    snoozed tab is built only while the live count is under ``MAX_LIVE_SLOTS``.
    One left out keeps its due time on its line, and the wake fires once it is
    reopened. A count that cannot be read counts as room.

    The pass-level read filters. It cannot admit a build, because a session
    created during an await can take the last place. Each builder asks again
    before it builds a tab that :func:`kept_only_by_snooze` names. The restore
    builders ask with no await between the read and the slot insert. The
    reconciler does not default-file a session that only its snooze keeps, so
    its room read also sits directly before the slot insert.
    """
    try:
        return int(state.live_slot_count()) < MAX_LIVE_SLOTS
    except (AttributeError, TypeError, ValueError):
        return True


def recent_enough(
    session: dict[str, Any],
    meta: dict[str, Any],
    cutoff: float | None,
    *,
    folders_only: bool = False,
) -> bool:
    """Whether *session* is recent enough to be built without any keep.

    No *cutoff* means no recency filter, so every session is recent. Under
    *folders_only* no session is, because only a kept one is built. A validated,
    non-future wake time counts as activity, as it does in the eligibility filter.
    """
    if folders_only:
        return False
    activity = max(float(session.get("modified", 0) or 0), wake_activity(meta))
    return cutoff is None or activity >= cutoff


def kept_only_by_snooze(meta: dict[str, Any], *, recent: bool) -> bool:
    """Whether only its snooze keeps a session: not pinned, not foldered, not *recent*.

    The one test for the tabs the live-slot cap bounds. Every build-time read of
    :func:`snooze_room` asks it first, so the builders agree on which tab counts
    against the room.
    """
    if meta.get("pinned") or meta.get("folder_id") or recent:
        return False
    return kept_like_pinned(False, meta.get("snoozed_until"))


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
    :func:`snooze_room`, a filter the reconciler repeats before each build) or
    foldered. ``snooze_woke_at`` counts as activity only when it is not in the
    future. ``None`` disables the recency filter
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
        activity = max(float(s.get("modified", 0) or 0), wake_activity(meta))
        if not exempt and cutoff is not None and activity < cutoff:
            continue
        out.append(s)
    return out
