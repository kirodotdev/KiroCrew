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

``memory.batch_preference_passes`` (default off) is the second opt-in here, for the
per-turn preference-only pass alone. Its prompt is mostly fixed text (the harness's own
instructions, the semantic table), so its cost follows the number of passes, not the
rows read. On, the pass waits for :data:`BATCH_PREFS_ROWS` rows, and a window no person
wrote in is covered with no model call. Nothing the origin gates judge moves: the
history marker stays, so the idle and session-end passes still read every row, and
:func:`rotation_drain_due` runs them from a turn before a rotation could archive one.
"""

from __future__ import annotations

import logging
import time as _time
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: Rows an automatic pass waits with at most; at this many it runs anyway. Counted as
#: the threshold counts them: every message row of the span, display-only rows too.
DEFER_MAX_ROWS: Final = 120
#: Age of the oldest waiting row past which an automatic pass runs anyway.
DEFER_MAX_AGE_SECS: Final = 86400.0
#: Rows a preference-only pass waits for with ``memory.batch_preference_passes`` on.
BATCH_PREFS_ROWS: Final = 300

_LOGGER = logging.getLogger("kiro_crew.history")


def batch_preference_passes() -> bool:
    """``memory.batch_preference_passes`` from the live config; off when unreadable.

    Reads the config file's stat: call it from a worker thread.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        memory = KiroCrewConfig.load().memory
    except Exception:  # an unreadable config is the default: a pass every 30 rows
        return False
    return getattr(memory, "batch_preference_passes", False) is True


def skip_unattended_prefs(key: str, rows: list[dict]) -> bool:
    """Whether a batched preference-only pass covers *rows* with no model call.

    True when no person sent a row, except in a messaging-channel session, whose rows
    may lack ``meta.human``. The caller moves the preference offset only.
    """
    from kiro_crew.memory_origin_gate import has_human_turn
    from kiro_crew.messaging.link import is_channel_session_key

    if is_channel_session_key(key) or has_human_turn(rows):
        return False
    _LOGGER.info("preference pass skipped for %s: %d row(s), none sent by a person", key, len(rows))
    return True


def rotation_drain_due(log: ConversationLog, key: str, total: int) -> bool:
    """Whether a batched chat's turn starts a history pass, so its rotation drops no unread row.

    An append past ``_SESSION_MAX_BYTES`` archives all but the newest
    ``_SESSION_KEEP_LINES`` rows and resets the history marker, and no pass reads an
    archived row. A batch is larger than the rows a rotation keeps, and a skipped window
    is read by a history pass alone, which a chat with no idle gap never gets. So once the
    live file is half that size, a turn starts one when half the kept rows wait past the
    marker. *total* is the turn's row count. Worker thread: it stats the file.
    """
    from kiro_crew import history as facade

    try:
        size = log._path(key).stat().st_size
    except OSError:
        return False
    if size * 2 < facade._SESSION_MAX_BYTES:
        return False
    return total - log.consolidated_offset(key) >= max(1, facade._SESSION_KEEP_LINES // 2)


def drain_position(log: ConversationLog, key: str) -> tuple[int, int]:
    """``(row, generation)`` the preference pass resumes from after a turn's history passes.

    The history marker, or the recorded preference position when it is further under
    the same ``rotation_generation``: after a restart the in-memory offset is empty.
    One metadata read. Worker thread.
    """
    from kiro_crew.history_marker import _live_position, _prefs_position_of

    meta = log._read_metadata(key)
    generation = int(meta.get("rotation_generation", 0) or 0)
    row = _live_position(meta, generation)[0]
    stored = _prefs_position_of(meta)
    if stored is not None and stored[1] == generation:
        row = max(row, stored[0])
    return row, generation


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
