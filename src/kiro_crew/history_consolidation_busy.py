"""The history pass of a chat that never goes idle.

The idle sweep and the session-end hook both wait for a chat to fall quiet. A Bot with a
heartbeat, a conductor or a cron-driven chat takes a turn more often than
``memory.history_idle_hours``, so neither ever fires: its history marker stays put, it
gets no history entry, lesson or skill, and because a save moves only rows the marker has
passed into the archive, its transcript grows for the chat's whole life and every
whole-file write costs more.

So the heartbeat's sweep also looks at the chats that are NOT idle. One is due when its
oldest row past the marker is older than that same window. The age is read from the
transcript, so a restart neither postpones a due pass nor reads a finished span again.
What a pass reads is marked, as for an idle chat, and no later history pass reads it again.

Each function here whose first parameter is ``self`` is a ``HistoryConsolidator`` method:
the class binds it under the same name (``history_consolidation.py``).

Instance fields read: ``_log``, ``_history_idle_secs``, ``_running``, ``_counting``,
``_history_consolidated``, ``_last_activity``, ``_busy_check_at``, ``_busy_active``,
``_tasks``.

Part of the ``kiro_crew.history_consolidation`` family: that module is the import path and
the patch surface; this owner imports only ``history_consolidation_span``.
"""

from __future__ import annotations

import asyncio
import time as _time
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew.history_consolidation_span import (
    _CONSOLIDATION_DEFERRED,
    _CONSOLIDATION_STALE,
    _no_pass_ran,
)

if TYPE_CHECKING:
    from kiro_crew.history_consolidation import HistoryConsolidator

# Busy chats checked or drained at once. A backlog drain runs up to the per-trigger cap of
# passes, so this leaves most of the sweep's in-flight slots to the idle chats.
_BUSY_MAX_IN_FLIGHT = 3
# Wait after a check that made no model call and learned no due time: nothing unread, a
# private or unreadable transcript, a failed read, a refusal, or a span in retry backoff.
_BUSY_RETRY_SECS = 900.0


class _PendingHead(NamedTuple):
    """What a busy check reads of a transcript: its row count and the oldest unread row."""

    #: None when the row index could not frame the file; the pass then counts for itself.
    total: int | None
    #: When the oldest row past the marker was written; None when that cannot be read.
    oldest: float | None


def _sweep_in_flight(self: HistoryConsolidator) -> int:
    """Chats the sweep has work in flight for, a busy check that became a pass counted once."""
    return len(self._running) + len(self._counting) + len(self._busy_active - self._running)


def _start_busy_checks(
    self: HistoryConsolidator, keys: list[str], now: float, max_in_flight: int
) -> None:
    """Start the off-loop check of the busy *keys* whose next check is due."""
    for key in keys:
        if (
            len(self._busy_active) >= _BUSY_MAX_IN_FLIGHT
            or self._sweep_in_flight() >= max_in_flight
        ):
            return
        throttled = now - self._history_consolidated.get(key, 0) < self._history_idle_secs
        if (
            throttled
            or now < self._busy_check_at.get(key, 0)
            or key in self._busy_active
            or self._busy(key)
        ):
            continue
        # Behind the others, so chats that keep failing never starve the ones after them.
        self._last_activity[key] = self._last_activity.pop(key)
        self._busy_active.add(key)
        # No ``_counting`` claim: a session end that met one would skip its own pass.
        task = asyncio.ensure_future(self._busy_pass(key))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

        def _leave(_task: asyncio.Task[None], left: str = key) -> None:
            self._busy_active.discard(left)

        task.add_done_callback(_leave)


def _rotated_at(self: HistoryConsolidator, key: str) -> object:
    """Worker thread: when *key*'s transcript last moved rows to the archive, as stamped."""
    return self._log._read_metadata(key).get("rotated_at")


def _pending_head(self: HistoryConsolidator, key: str) -> _PendingHead | None:
    """Worker thread: the oldest row past *key*'s marker; None when no pass may read one.

    Only the row's time is used, to schedule: the pass takes its own rows, and checks the
    chat's privacy again, under the transcript lock. So this read takes no lock and a save
    never waits for it. It seeks through the sparse row index to the one row. That index is
    persisted and resumes where it stopped, and the pass and every page read use it too, so
    a file is scanned for it once and not once per check.
    """
    from kiro_crew.history_derivation import transcript_withholds_derivation
    from kiro_crew.history_marker import _live_position  # circular: it imports the family
    from kiro_crew.history_schema import transcript_sort_key
    from kiro_crew.jsonl_util import UnreadableRecord

    reads = self._log._read_projection
    path = self._log._path(key)
    # Before the privacy check, so a chat made private after it fails the comparison below.
    stamp = reads._file_stamp(path)
    if transcript_withholds_derivation(self._log, key):
        return None
    generation = self._log.rotation_generation(key)
    marker, _sub_offset = _live_position(self._log._read_metadata(key), generation)
    try:
        index = reads._row_index(key)
        rows = reads._read_message_range(key, marker, marker + 1, index, as_saved=True)
    except (UnreadableRecord, UnicodeDecodeError):
        rows = None
    if reads._file_stamp(path) != stamp:
        # A rewritten first line shifts every row, so the offset may name another one.
        raise RuntimeError("the transcript was written during the read")
    if rows is None:
        return _PendingHead(None, None)  # due: the pass reads such a file whole
    if not rows:
        return None
    ts = rows[0].get("ts")
    unreadable, oldest = transcript_sort_key(ts) if isinstance(ts, str) else (1, 0.0)
    return _PendingHead(index.row_count, None if unreadable else oldest)


async def _busy_pass(self: HistoryConsolidator, key: str) -> None:
    """Run *key*'s history passes when its oldest unread row has waited one idle window.

    Otherwise records when that row will have, so a young tail is read once and then left
    alone until it is due. A drain whose first pass reached the model starts a new window,
    its answer kept or discarded, so a chat that outruns every answer bills one per window.
    """
    self._busy_check_at[key] = _time.time() + _BUSY_RETRY_SECS
    try:
        if await asyncio.to_thread(self._inside_retry_deadline, key):
            return
        head = await asyncio.to_thread(self._pending_head, key)
    except Exception:
        self._logger.warning(
            "Could not read the oldest unconsolidated row of %s; checking again later",
            key,
            exc_info=True,
        )
        return
    if head is None:
        return
    # A row stamped ahead of the clock has no usable age: due, like an unreadable one.
    if head.oldest is not None and 0 <= _time.time() - head.oldest < self._history_idle_secs:
        self._busy_check_at[key] = head.oldest + self._history_idle_secs
        return
    # With no count, the eligibility check could not see that a charged span grew;
    # ``_consolidate`` makes the same check with the count it reads.
    if head.total is not None and not await asyncio.to_thread(
        self.retry_eligible, key, message_count=head.total
    ):
        return
    # Re-checked after the awaits: another entry point may have claimed the transcript, be
    # reading it for a session end (which drains to the last row), or have just drained it.
    done_at = self._history_consolidated.get(key, 0)
    if (
        self._busy(key)
        or self._count_in_flight(key)
        or _time.time() - done_at < self._history_idle_secs
    ):
        return
    # No await between the busy check above and this claim.
    self._running.add(key)
    try:
        result = await self._drain_history(key, live=True)
        # A model call that could not start returns like a finished pass; its durable
        # backoff, not the window, says when to try again.
        if await asyncio.to_thread(self._inside_retry_deadline, key):
            return
    except Exception:
        return  # logged by _consolidate, which also charged its durable backoff
    if (
        not _no_pass_ran(result)
        or result is _CONSOLIDATION_DEFERRED
        or result is _CONSOLIDATION_STALE
    ):
        self._history_consolidated[key] = _time.time()
