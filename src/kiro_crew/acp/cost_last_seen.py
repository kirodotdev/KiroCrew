"""The last session-cumulative cost reading this process saw, per ACP session.

A restore builds a fresh ``AcpPromptStats``, which has no baseline of its own.
This map lets it start from the last total Crew itself billed against, so the
first reading after a restore bills only the spend since then. Only a dollar
reading writes it, so a session that reports credits instead never takes a slot.
It is in memory only: a gateway restart empties it, and a session restored after one still
adopts its first reading as the baseline and bills $0.
"""

from __future__ import annotations

from collections import OrderedDict

from kiro_crew.validation_parts.input_bounds import MAX_ACP_SESSION_ID_LEN

# Sessions kept. The oldest reading is dropped past it, which only makes that
# session's next restore adopt-and-bill-$0 again; the drop is counted (``evicted_count``).
MAX_TRACKED_SESSIONS = 4096

_last_cumulative: OrderedDict[str, float] = OrderedDict()
# Readings dropped at the cap since the process started. A count only: no id is kept.
_evicted = 0


def _trackable(session_id: object) -> bool:
    """An adapter-supplied id is kept only when it is a non-empty string of bounded length."""
    return isinstance(session_id, str) and 0 < len(session_id) <= MAX_ACP_SESSION_ID_LEN


def note_cost_reading(session_id: str, cumulative: float) -> None:
    """Record ``cumulative`` as the last reading seen for ``session_id``."""
    global _evicted
    if not _trackable(session_id):
        return
    _last_cumulative[session_id] = cumulative
    _last_cumulative.move_to_end(session_id)
    while len(_last_cumulative) > MAX_TRACKED_SESSIONS:
        _last_cumulative.popitem(last=False)
        _evicted += 1


def evicted_count() -> int:
    """How many measured sessions the cap has dropped, for the unknown-baseline warning."""
    return _evicted


def last_seen_cost(session_id: str) -> float | None:
    """The last reading seen for ``session_id``, or ``None`` if never measured."""
    return _last_cumulative.get(session_id) if _trackable(session_id) else None
