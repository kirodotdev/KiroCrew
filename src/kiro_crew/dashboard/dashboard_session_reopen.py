"""Reopen a closed dashboard session a person kept talking to from Slack.

A dashboard session that owns a Slack thread keeps its ``dashboard:`` key, so
the channel reconciler's reopen rule (channel keys only) never reaches it. Here a
``user`` row written after ``closed_at`` whose ``source_user`` names a person
(anything but the dashboard or an automated writer) reopens the session through
the History resume path an Older Sessions click takes. An auto-nudge wake or a
sub-agent completion carries a machine ``source_user`` and a cron injection none,
so neither reopens anything. Only Slack stamps ``source_user`` on its rows today.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import TYPE_CHECKING, Any

from kiro_crew.history import is_incognito_transcript
from kiro_crew.history_schema import transcript_sort_key

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: ``source_user`` values that do not name a person: the dashboard's own rows,
#: and the gateway's automated writers into a session. Every literal
#: ``source_user`` the package writes must be here; a test scans for them.
_NOT_A_CHANNEL_PERSON = frozenset({"dashboard", "autonudge", "subagent"})

#: The filename-stem prefix of a dashboard session in the session listing.
_DASHBOARD_STEM_PREFIX = "dashboard_"

#: Per-state memo of the listing ``modified`` each closed session was last judged
#: at, so a session whose newest rows do not reopen it is not re-read every pass.
_JUDGED: "weakref.WeakKeyDictionary[Any, dict[str, float]]" = weakref.WeakKeyDictionary()

#: How old a file mtime must be before a judgement is memoized against it. A file
#: clock ticks coarsely (2 s on FAT), so a row appended in the tick the scan read
#: can leave ``modified`` unchanged; past this age any later write moves it.
_SETTLED_MTIME_SECS = 2.0


def _close_instant(meta: dict[str, Any]) -> float | None:
    raw = meta.get("closed_at")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def channel_person_wrote_after(messages: list[dict[str, Any]], closed_at: float) -> bool:
    """True when a person on a channel wrote a ``user`` row after *closed_at*."""
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        bucket, instant = transcript_sort_key(str(msg.get("ts") or ""))
        if bucket != 0:
            continue
        if instant <= closed_at:
            # Rows are appended in time order: nothing older can be newer.
            return False
        source = msg.get("source_user")
        if isinstance(source, str) and source and source not in _NOT_A_CHANNEL_PERSON:
            return True
    return False


def _reopen_candidates(
    log: Any,
    sessions: list[dict[str, Any]],
    cutoff: float | None,
    judged: dict[str, float],
    now: float,
) -> list[tuple[str, float]]:
    """Closed dashboard sessions a channel person wrote to after the close.

    Blocking (metadata and transcript reads): runs on a worker thread. Returns
    ``(stem, closed_at)`` pairs; the close instant is re-checked before reopening.
    """
    out: list[tuple[str, float]] = []
    for s in sessions:
        stem = s.get("key", "")
        if not isinstance(stem, str) or not stem.startswith(_DASHBOARD_STEM_PREFIX):
            continue
        modified = float(s.get("modified", 0) or 0)
        if cutoff is not None and modified < cutoff:
            continue
        if judged.get(stem) == modified:
            continue
        try:
            meta = log.get_metadata(stem)
        except Exception:
            continue
        closed_at = _close_instant(meta) if meta.get("closed") else None
        if closed_at is None or modified + _SETTLED_MTIME_SECS <= closed_at:
            # Open, a close with no known instant (it stands), or no write since;
            # an mtime within a clock tick of the close is judged by its rows.
            judged.pop(stem, None)
            continue
        if any(is_incognito_transcript(m) for m in (meta.get("memory_mode"), s.get("memory_mode"))):
            continue
        try:
            messages = log.read_messages(stem)
        except Exception:
            continue
        if channel_person_wrote_after(messages, closed_at):
            # Never memoized: a resume refused this pass is retried on the next.
            out.append((stem, closed_at))
        elif now - modified > _SETTLED_MTIME_SECS:
            judged[stem] = modified
    return out


async def reopen_replied_dashboard_sessions(state: "DashboardState", window_minutes: int) -> int:
    """Reopen every closed dashboard session a person wrote to from a channel.

    Returns the number of sessions reopened. Never raises: a failure here must
    not cost the channel reconcile pass that runs it.
    """
    log = getattr(state, "conversation_log", None)
    if log is None:
        return 0
    try:
        return await _reopen(state, log, window_minutes)
    except Exception:
        logger.warning("dashboard session reopen pass failed", exc_info=True)
        return 0


async def _reopen(state: "DashboardState", log: Any, window_minutes: int) -> int:
    # Local imports: resume reaches chat_persistence, which imports channel_slots.
    from kiro_crew.dashboard.channel_slots import slot_closed_since
    from kiro_crew.dashboard.chat_handlers import resume_slot_from_history
    from kiro_crew.dashboard.chat_utils import _history_key_for
    from kiro_crew.dashboard.state import _normalize_slot_key

    judged = _JUDGED.get(state)
    if judged is None:
        judged = {}
        _JUDGED[state] = judged
    now = time.time()
    cutoff = now - (window_minutes * 60) if window_minutes > 0 else None
    sessions = await asyncio.to_thread(log.list_sessions_indexed)
    candidates = await asyncio.to_thread(_reopen_candidates, log, sessions, cutoff, judged, now)
    reopened = 0
    for stem, closed_at in candidates:
        name = _normalize_slot_key(stem)
        if name in state._slots:
            continue
        if slot_closed_since(state, name, closed_at + 1e-6) or name in state._slots:
            continue
        # The resume's compare-and-clear keeps any close newer than the one judged,
        # one persisted by another process since the scan included.
        outcome = await resume_slot_from_history(
            state,
            name=name,
            history_key=_history_key_for(name),
            caller_label="channel-reply",
            closed_before=closed_at + 1e-6,
        )
        if outcome.refusal is None and outcome.slot is not None:
            reopened += 1
            logger.info("Reopened closed dashboard session %s after a channel reply", stem)
        else:
            logger.debug("dashboard session reopen of %s refused: %s", stem, outcome.refusal)
    return reopened
