"""Whether an automatic consolidation pass waits for a message from the person.

``memory.defer_unattended_consolidation`` (default off). A tab that only automation
drives (auto-nudges, cron notes, another session's messages) would otherwise get, and
bill, a consolidation pass after every wake. With the setting on, the automatic entry
points of ``HistoryConsolidator`` pass ``defer_unattended=True`` to ``_consolidate``,
which asks :func:`defer_unattended_span` about the rows it would prompt and returns
``_CONSOLIDATION_DEFERRED`` when it answers True. The rows stay pending and are read
with the next span that holds a person-sent turn, or once a cap below is reached.

Who sent a row is :func:`kiro_crew.memory_origin_gate.has_human_turn`, the allowlist
the origin gates read; there is no second detector. A manual consolidate never asks,
and a messaging-channel session never waits: most channel transports write the
person's row without ``meta.human``.
"""

from __future__ import annotations

import time as _time
from typing import Final

#: Rows an automatic pass waits with at most; at this many it runs anyway. Counted as
#: the threshold counts them: every message row of the span, display-only rows too.
DEFER_MAX_ROWS: Final = 120
#: Age of the oldest waiting row past which an automatic pass runs anyway.
DEFER_MAX_AGE_SECS: Final = 86400.0


def configured() -> bool:
    """``memory.defer_unattended_consolidation`` from the live config; off when unreadable.

    Also off while ``memory.fact_origin_gate`` or ``memory.lesson_origin_gate`` is
    ``enforce``: those gates judge a span by whether it holds a person-sent turn, so a
    span that waited would reach them beside the person's next row and escape them.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        memory = KiroCrewConfig.load().memory
    except Exception:  # an unreadable config is the default: consolidate as before
        return False
    if getattr(memory, "defer_unattended_consolidation", False) is not True:
        return False
    from kiro_crew.memory_origin_gate import MODE_ENFORCE

    gates = (getattr(memory, "fact_origin_gate", None), getattr(memory, "lesson_origin_gate", None))
    return MODE_ENFORCE not in gates


def defer_unattended_span(key: str, rows: list[dict]) -> bool:
    """Whether an automatic pass over *rows* of session *key* waits for the person.

    True only when :func:`configured`, for a session that is not a messaging channel's, no
    row a person sent, fewer than :data:`DEFER_MAX_ROWS` rows, and an oldest row
    younger than :data:`DEFER_MAX_AGE_SECS`. An oldest row with no readable ``ts``
    counts as past the age cap, so the pass runs as before. The setting is read
    first: off, nothing else is read.
    """
    if not configured():
        return False
    from kiro_crew.history_schema import transcript_sort_key
    from kiro_crew.memory_origin_gate import has_human_turn
    from kiro_crew.messaging.link import is_channel_session_key

    if is_channel_session_key(key) or not rows or len(rows) >= DEFER_MAX_ROWS:
        return False
    if has_human_turn(rows):
        return False
    ts = rows[0].get("ts") if isinstance(rows[0], dict) else None
    unreadable, oldest = transcript_sort_key(ts) if isinstance(ts, str) else (1, 0.0)
    if unreadable:
        return False
    return _time.time() - oldest < DEFER_MAX_AGE_SECS
