"""Pair a cron notification's read state with the acked item it added.

``POST /api/crons/<id>/ack`` appends the note's summary to the job's
``acked_items`` (the "already reported, do not repeat" list the next run
reads) and marks the note read. ``POST /api/notifications/unack`` must take
back that item and nothing else: a note marked read any other way (the bell,
ack-all) added nothing, and removing an item for it would delete an
acknowledgement someone else recorded, for example from Slack.

The ack gives its entry a fresh id (``CronJob.acked_item_ids``) and the note
records only the job and that id, never the summary text, so the unack
removes exactly that entry: not the job's newest, and not a later entry with
an equal summary. An id the job does not hold (aged out of its last 20)
removes nothing. The record is an internal underscore key that only the two routes
write, so a note starts with no record.

The note and the job are two files, so the record is saved before the job is touched and is
``pending`` until the job's half is known. An ack saves a pending record on the still unread
note, adds the entry, then marks the note read with the record settled. An unack saves the
note unread with its record pending, takes the entry back, then drops the record. A refusal,
a failed save or a gateway that stopped at any step leaves the record pending. After a
pending ack, the next ack sends its id again, and the job adds the entry once: with Smart
notification on it keeps the ids of pending acks as receipts (``CronJob.ack_receipts``), so
even when it has aged out since. After a pending unack, the next ack first takes the old entry back, then is a new
one. The next unack takes back the recorded id either way. An ack of a note whose record is
settled writes no job: its entry was added once, and may have aged out since.

One note's ack and unack run one at a time (:func:`cron_note_transition`), so a double
click cannot add two entries for one record.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

from kiro_crew.cron import CronStoreUnreadable

logger = logging.getLogger(__name__)

#: Note key holding ``{"job_id", "ack_id"}``: the entry this note's cron ack added, with
#: ``"pending"`` naming the step while it is not known whether the job holds it.
CRON_ACK_ITEM_KEY = "_cron_ack_item"

#: The step a record waits on: the ack adding its entry, the unack taking it back, or none.
PendingStep = Literal["", "ack", "unack"]

#: State attribute holding ``{note ts: [lock, holders]}`` for notes mid-transition.
_LOCKS_ATTR = "_cron_note_ack_locks"


def new_ack_id() -> str:
    """A fresh id for one acked entry."""
    return uuid.uuid4().hex


@asynccontextmanager
async def cron_note_transition(state: Any, ts: str) -> AsyncIterator[None]:
    """Run one ack or unack of note *ts* at a time.

    The entry is dropped once no request holds or waits on it, so the table
    holds only notes with a transition in flight.
    """
    if not isinstance(ts, str):
        # No note has a non-string ts, so there is no record to guard; the
        # routes keep answering such a request as they always have.
        yield
        return
    locks: dict[str, list[Any]] | None = getattr(state, _LOCKS_ATTR, None)
    if locks is None:
        locks = {}
        setattr(state, _LOCKS_ATTR, locks)
    entry = locks.get(ts)
    if entry is None:
        entry = locks[ts] = [asyncio.Lock(), 0]
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if entry[1] == 0 and locks.get(ts) is entry:
            del locks[ts]


def _cron_note(state: Any, ts: str) -> dict[str, Any] | None:
    for note in getattr(state, "_notification_log", ()):
        if note.get("ts") == ts:
            return note if note.get("kind") == "cron" else None
    return None


def mark_cron_item_recorded(
    state: Any, ts: str, job_id: str, ack_id: str, *, pending: PendingStep
) -> bool:
    """Record on note *ts* the entry *ack_id* of *job_id*; whether that note is there.

    Persisted by the rewrite that follows it.
    """
    note = _cron_note(state, ts)
    if note is None or note.get("job_id") != job_id:
        return False
    record: dict[str, Any] = {"job_id": job_id, "ack_id": ack_id}
    note[CRON_ACK_ITEM_KEY] = {**record, "pending": pending} if pending else record
    return True


def cron_item_pending(state: Any, ts: str) -> PendingStep:
    """The step that left it unknown whether the job holds note *ts*'s entry, or ``""``."""
    record = (_cron_note(state, ts) or {}).get(CRON_ACK_ITEM_KEY)
    step = record.get("pending") if isinstance(record, dict) else None
    return step if step in ("ack", "unack") else ""


def cron_ack_pending(state: Any, ack_id: str) -> bool:
    """Whether ack *ack_id* may still be sent again, so the job keeps its receipt.

    True until its note is saved as read: the record is settled in memory just before that
    save, and a restart in between brings the pending one back. The store calls it on its own
    thread, so it reads a copy of the list.
    """
    for note in tuple(state._notification_log):
        record = note.get(CRON_ACK_ITEM_KEY)
        if isinstance(record, dict) and record.get("ack_id") == ack_id:
            return record.get("pending") == "ack" or not note.get("acked")
    return False


def recorded_cron_item(state: Any, ts: str, job_id: str | None = None) -> tuple[str, str] | None:
    """``(job_id, ack_id)`` of the entry note *ts*'s cron ack added, else ``None``."""
    note = _cron_note(state, ts)
    if note is None:
        return None
    record = note.get(CRON_ACK_ITEM_KEY)
    if not isinstance(record, dict):
        return None
    recorded_job, ack_id = record.get("job_id"), record.get("ack_id")
    if not isinstance(recorded_job, str) or not isinstance(ack_id, str) or not ack_id:
        return None
    if recorded_job != note.get("job_id") or (job_id is not None and recorded_job != job_id):
        return None
    return recorded_job, ack_id


def clear_cron_item_recorded(state: Any, ts: str) -> None:
    """Drop note *ts*'s record, once the entry it names has left the job. A record
    the caller's rewrite could not drop names no entry, so it takes nothing back later."""
    note = _cron_note(state, ts)
    if note is not None:
        note.pop(CRON_ACK_ITEM_KEY, None)


async def take_back_cron_item(state: Any, job_id: str, ack_id: str) -> bool:
    """Remove entry *ack_id* from *job_id*; whether the job is now without it.

    Best effort: the person changed a notification and asked nothing of the cron store, so
    one that is busy, cannot be written, or refuses writes outright, never fails their
    request. The entry then stays, and so does the note's record of it, for the next unack.
    """
    try:
        await state.crons.unack_job_async(job_id, ack_id)
    except (OSError, CronStoreUnreadable) as exc:  # CronStoreBusy is an OSError
        logger.warning("unack_job skipped: %s (job %s)", type(exc).__name__, job_id)
        return False
    return True
