"""Runs a cloud scheduler delivers: ``cron.dispatch = delivery``.

On a host where a cloud scheduler owns the time (a Kiro Web box), the gateway's
timer starts no scheduled run (``wake_timer._on_timer``) and every run of a
schedule starts here, from one delivery of one ``(job_id, occurrence)``.

The guarantee is that each occurrence is decided once. :func:`run_delivered`
records the occurrence (``CronJob.last_delivered_occurrence``) and, for a run it
starts or queues, a claim naming the run's token (``CronJob.delivery_claims``),
in one locked store write, before it answers. A delivery at or before the
recorded occurrence starts nothing, so a redelivered or retried occurrence runs
at most once, and a write that did not land answers ``retry`` so the scheduler
delivers again. A run a crash cut before it left any other trace is filed from its
claim at the next start (:func:`_settle_cut_deliveries`). A history row a decision
owes (a missed occurrence, the queued delivery a newer one replaced) is written into
the same store write as an entry of ``delivery_claims`` and filed from there
(:func:`_settle_delivery_rows`), so neither a crash nor a failed append loses it.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_delivery_locks``, ``_delivery_queue``, ``_delivery_tasks``,
``_owed_marker_rows``, ``_seed_unread``, ``_unsettled_claims``.

Instance fields read: ``_breaker_deferred``, ``_dir``, ``_history``, ``_jobs``, ``_load_failed``,
``_path``, ``_pending_removals``, ``_running``, ``_runs``, ``quarantined_store``.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew import cron_inflight
from kiro_crew.config.service_sections import CRON_DISPATCH_DELIVERY, CRON_DISPATCH_TIMER
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_service.claims import TRIGGER_DELIVERED, TRIGGER_SCHEDULED
from kiro_crew.cron_service.schedule import (
    _job_tz,
    _next_cron_boundary_ts,
    schedule_identity,
)
from kiro_crew.cron_service.service.stall_breaker import (
    _cut_unsettled,
    park_fields,
    unknown_outcome_note,
)
from kiro_crew.cron_service.store import (
    MAX_DECIDED_OCCURRENCES,
    MAX_DELIVERY_CLAIMS,
    CronStoreBusy,
    CronStoreUnreadable,
)
from kiro_crew.cron_service.store_location import CronStoreMigrationError

if TYPE_CHECKING:
    from datetime import datetime

    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.claims import _RunClaim
    from kiro_crew.cron_service.model import CronJob

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")

#: What a delivery came to, as ``POST /api/v1/crew/schedule-deliveries`` answers it.
RESULT_RAN = "ran"
RESULT_ALREADY_RAN = "already_ran"
RESULT_RUNNING = "running"
RESULT_SKIPPED = "skipped"
RESULT_MISSED = "missed"
RESULT_QUEUED = "queued"
RESULT_RETRY = "retry"

#: The shortest lateness window. A delivery later than the window after its scheduled
#: time is missed, not run; the window is one period of the schedule, and never less
#: than this, so a scheduler retry a few minutes late still runs a short schedule.
LATENESS_FLOOR_SECS = 15 * 60

#: How far ahead of this host's clock an occurrence may be. The recorded occurrence
#: only goes up, so one far in the future would make every real delivery until then
#: read as already decided; a scheduler that fires on time is ahead by clock skew only.
MAX_FUTURE_SKEW_SECS = 5 * 60

#: The history row of a delivered run the gateway accepted and a stop or crash cut
#: before the run filed its own.
CUT_DELIVERY_NOTE = (
    "Not run: the gateway stopped after it accepted this delivery and before the run "
    "recorded an outcome"
)

#: The longest note an owed row keeps in the cron store (:func:`_settle_claim_locked`).
OWED_NOTE_MAX_CHARS = 2000

#: The row of a queued delivery dropped because its job was paused or removed meanwhile.
WITHDRAWN_DELIVERY_NOTE = "Not run: the job was paused while this delivery waited to start"


class OccurrenceRefused(ValueError):
    """The delivered occurrence is not a time this gateway decides (too far ahead of its clock)."""


@dataclass(frozen=True)
class DeliveryAnswer:
    """The answer to one delivery: a ``result`` and, for some, why."""

    result: str
    reason: str = ""

    @property
    def status(self) -> int:
        """The HTTP status the delivery route answers with."""
        if self.result == RESULT_QUEUED:
            return 202
        if self.result == RESULT_RETRY:
            return 503
        return 200

    def body(self) -> dict[str, str]:
        """The JSON body: ``{"result"}``, plus ``"reason"`` when there is one."""
        return {"result": self.result, **({"reason": self.reason} if self.reason else {})}


@dataclass(frozen=True)
class _QueuedDelivery:
    """A delivery accepted while it could not start, waiting for room (``_delivery_queue``).

    ``replaces`` names the stored claim this entry's run takes over when it starts (a
    held one-shot's retry, :func:`requeue_held_one_shot`); ``""`` when the stored claim
    already carries ``run``. ``held`` says it is a held one-shot's retry, which the
    lateness window does not end; it is stored with the claim (``held``), so a restart
    keeps it.
    """

    occurrence: float
    delivery_id: str
    run: str
    replaces: str = ""
    held: bool = False
    #: The job's schedule when it was accepted (``schedule.schedule_identity``, the
    #: ``schedule`` of the stored claim): an entry whose job was edited since (another
    #: time, interval, expression or kind) starts nothing (``edited``).
    schedule: str = ""


@dataclass(frozen=True)
class _Decision:
    """What the locked delivery write decided (:func:`_record_delivery_locked`)."""

    answer: DeliveryAnswer
    #: The job to run, for an accepted delivery; None otherwise.
    job: CronJob | None = None
    #: Whether the write left a history row to file (:func:`_settle_delivery_rows`).
    rows: bool = False
    #: Whether the write turned the queued older delivery's claim into its row.
    retired: bool = False
    #: The occurrence it was decided under (``_occurrence_key``), for a written one.
    occurrence: float | None = None


class _Withheld(Exception):
    """The loop-stall breaker holds the job until its cut run is settled (``_cut_unsettled``)."""


def interval_refusal(every_secs: int | None, dispatch: str) -> str:
    """Why an ``every`` interval cannot be scheduled under *dispatch*, or ``""``.

    A cloud scheduler fires on whole minutes, so under ``delivery`` an interval that
    is not one would run on a different schedule than the one saved.
    """
    if dispatch == CRON_DISPATCH_DELIVERY and every_secs and every_secs % 60:
        return (
            f"Interval must be a whole number of minutes when the schedule is delivered "
            f"(cron.dispatch is delivery), got {every_secs}s"
        )
    return ""


def configured_dispatch() -> str:
    """``cron.dispatch`` as configured now: the live config, else a load from disk.

    For the write-time check (:func:`interval_refusal`); the service itself decides
    by the value it read at its start (``CronService._dispatch``).
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    return (live.snapshot() or KiroCrewConfig.load()).cron.dispatch


def lateness_window(job: CronJob, occurrence: float) -> float:
    """How late after *occurrence* a delivery of *job* may still run: one period, at least the floor.

    An ``every`` job's period is its interval and a cron job's is the gap to its next
    occurrence (in its own zone); a one-shot has none, so it gets the floor.
    """
    period = 0.0
    if job.schedule.kind == "every" and job.schedule.every_secs:
        period = float(job.schedule.every_secs)
    elif job.schedule.kind == "cron" and job.schedule.cron_expr:
        # The wall-clock stepping the timer arms on: croniter given an aware start
        # shifts a boundary past a DST change by the offset change a second time.
        following = _next_cron_boundary_ts(job, occurrence)
        period = max(0.0, following - occurrence) if following is not None else 0.0
    return max(period, float(LATENESS_FLOOR_SECS))


def _missed_run_id(job_id: str, occurrence: float) -> str:
    """A missed occurrence's row id, the same for every delivery of it, so it is filed once."""
    digest = hashlib.blake2b(f"{job_id}\n{occurrence!r}".encode(), digest_size=6)
    return digest.hexdigest()


def _missed_row(
    job: CronJob, occurrence: float, run_id: str, note: str, status: str = "cancelled"
) -> CronRunRecord:
    return CronRunRecord(
        run_id=run_id,
        job_id=job.id,
        job_name=job.name,
        trigger=TRIGGER_DELIVERED,
        started_at=occurrence,
        finished_at=occurrence,
        status=status,
        summary=note,
        error="" if status == "success" else note,
    )


def _row_entry(
    run_id: str, occurrence: float, note: str, now: float, status: str = ""
) -> dict[str, Any]:
    """A ``delivery_claims`` entry that owes a history row: the row is filed, then it goes.

    *status* is the row's when it is not ``cancelled``: a run that ended but whose own
    row could not be appended (:func:`forget_delivered_claim`).
    """
    entry = {"run": run_id, "occurrence": occurrence, "delivery_id": "", "at": now, "note": note}
    return {**entry, "status": status} if status else entry


def _capped(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*entries* within ``MAX_DELIVERY_CLAIMS``, dropping only the oldest rows owed.

    A run claim is never dropped: a job holds at most one run and one queued delivery.
    Rows pile up only while history appends fail, and history degrades without
    stopping scheduling, so the oldest goes, logged.
    """
    extra = len(entries) - MAX_DELIVERY_CLAIMS
    if extra <= 0:
        return entries
    kept: list[dict[str, Any]] = []
    for entry in entries:
        if extra > 0 and _owes_row(entry):
            extra -= 1
            logger.warning("Cron: delivery history row %s dropped past the cap", entry.get("run"))
            continue
        kept.append(entry)
    return kept


def _owes_row(entry: dict[str, Any]) -> bool:
    """Whether a ``delivery_claims`` entry owes a row (:func:`_row_entry`) rather than a run."""
    return isinstance(entry.get("note"), str)


def _skip_reason(job: CronJob, occurrence: float, now: float) -> str:
    """Why *job* starts nothing for *occurrence* although it is its own, or ``""``.

    The same holds the timer applies (``schedule.is_due``): a paused job, a failure
    backoff, a skip date in the job's zone. Asked when a delivery is decided and again
    when a queued one is about to start.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if not job.enabled:
        return "paused"
    backoff_until = job.failure_backoff_until(now)
    if backoff_until is not None and now < backoff_until:
        return "failure_backoff"
    if job.skip_dates:
        local_date = seams.datetime.fromtimestamp(occurrence, _job_tz(job)).strftime("%Y-%m-%d")
        if local_date in job.skip_dates:
            return "skip_date"
    return ""


_NOT_ITS_SCHEDULE = "Not run: this occurrence is not one of the job's current schedule"
_TIMER_OWNS_NOTE = "Not run: the gateway now runs its own timer, which owns this schedule from here"


def _apply_merge_rule(
    job: CronJob, decision: str, error: str, at: float, summary: str = ""
) -> bool:
    """Decide a ``delete_after_run`` one-shot whose run's merge a busy store refused, as
    that merge decided on the run's row (``CronRunRecord.one_shot``). Returns whether it
    parked it.

    ``consume`` holds the consume here (``removal_held``, and its pause), and the first
    drain removes it. ``park`` (a failure, a fire-time denial) parks it, the row's error as
    ``last_error``. ``keep`` and ``retry`` (held before dispatch, which the caller queues
    again under a cloud scheduler) leave it due. A row that does not say (an older build) parks
    it as an unknown outcome: a bare status is shared by skips, denials and holds, so it
    never consumes.
    """
    if decision == "consume":
        job.enabled, job.user_paused = False, True
        job.removal_held = schedule_identity(job)
        return False
    if decision in ("keep", "retry"):
        return False
    note = (error or summary or decision) if decision == "park" else unknown_outcome_note(job.id)
    park_fields(job, last_run_ts=max(job.last_run_ts or 0.0, at), last_error=note)
    return True


def _merge_landed(claim: dict[str, Any]) -> bool:
    """Whether the run *claim* names has merged: its merge marks the claim in its own write
    (``execution.apply_run_record``). A filed row does not say so: a busy store refuses
    the merge and the run's row is appended anyway."""
    return claim.get("merged") is True


def _occurrence_key(job: CronJob, occurrence: float) -> float | None:
    """The occurrence of *job*'s current schedule that *occurrence* names, or None for none.

    The key a delivery is decided, ordered and recorded under, so two spellings of one
    occurrence (09:00:00 and 09:00:30 of a ``0 9 * * *`` job) are one. A one-shot has
    its one time, to the second. A cron job has the minutes its expression matches on
    the wall clock of the job's zone: a time repeated by a fall-back change matches
    in either instance, as a cloud scheduler fires the second and croniter's own
    stepping names the first. An interval runs one period after the job's last run,
    which is no grid a delivery can be checked against; an edit to it is caught on a
    queued entry (``schedule_identity``) and the scheduler delivers its own times.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    schedule = job.schedule
    if schedule.kind == "at":
        if schedule.at_ts is None or int(float(schedule.at_ts)) != int(occurrence):
            return None
        return float(schedule.at_ts)
    if schedule.kind == "cron":
        minute = float(int(occurrence) // 60 * 60)
        # Naive: croniter given an aware time shifts a spring-forward gap's minutes.
        wall = seams.datetime.fromtimestamp(minute, tz=_job_tz(job)).replace(tzinfo=None)
        return (
            minute
            if schedule.cron_expr and seams.cron_expr_matches(schedule.cron_expr, wall)
            else None
        )
    return occurrence


#: How far apart two instants of one wall-clock time can be: a fall-back change
#: repeats an hour, and none is longer than two.
_SLOT_SPAN_SECS = 2 * 3600


def _near_interval_fire(job: CronJob, occurrence: float, fired: float) -> bool:
    """Whether *occurrence* of an interval job is the timer's last fire of it.

    A cloud scheduler's rate grid need not line up with the timer's fires, so an
    instant less than half an interval from the last fire is that fire's occurrence.
    """
    every = job.schedule.every_secs
    if job.schedule.kind != "every" or not every or not fired:
        return False
    return abs(occurrence - fired) < float(every) / 2


def _same_cron_slot(job: CronJob, occurrence: float, other: float) -> bool:
    """Whether *other* names the same wall-clock minute as *occurrence* in a cron job's zone."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if job.schedule.kind != "cron" or not other or abs(other - occurrence) > _SLOT_SPAN_SECS:
        return False
    tz = _job_tz(job)

    def wall(ts: float) -> datetime:
        return seams.datetime.fromtimestamp(ts, tz=tz).replace(tzinfo=None, second=0, microsecond=0)

    return wall(occurrence) == wall(other)


def _queued_skip_reason(job: CronJob, entry: _QueuedDelivery, now: float) -> str:
    """:func:`_skip_reason` for a queued delivery, plus ``late`` past its lateness window.

    A queued claim outlives a restart, so without the window a box down for days would
    run its oldest occurrence first, and the current one would read ``running``. A held
    one-shot's retry (``entry.held``) is exempt: the timer retries a held one-shot
    for as long as it is held. An entry whose job's schedule was edited since it was
    accepted (another time, interval, expression or kind) is ``edited``: the occurrence
    was owed to that schedule, not to the one that replaced it, which the scheduler
    delivers on its own.
    """
    reason = _skip_reason(job, entry.occurrence, now)
    if not reason and (
        (entry.schedule and schedule_identity(job) != entry.schedule)
        # The same identity can name other instants: a ``local`` zone follows the host,
        # which may have moved since the entry was accepted. Read as a fresh delivery is.
        or _occurrence_key(job, entry.occurrence) is None
    ):
        reason = "edited"
    if reason or entry.held:
        return reason
    if now - entry.occurrence > lateness_window(job, entry.occurrence):
        return "late"
    return ""


def _skip_note(reason: str) -> str:
    return {
        "paused": WITHDRAWN_DELIVERY_NOTE,
        "failure_backoff": "Not run: the job was in its failure backoff when this delivery could start",
        "skip_date": "Not run: this delivery's date is one of the job's skip dates",
        "late": "Not run: it waited to start past the time it may still start",
        "edited": "Not run: the schedule was changed while this delivery waited to start",
    }.get(reason, WITHDRAWN_DELIVERY_NOTE)


def _breaker_withholds(self: CronService, job: CronJob) -> bool:
    """Whether the loop-stall breaker withholds *job*, as the timer's scan does. WORKER-THREAD ONLY.

    While a breaker pass is pending, a job whose run a crash cut, and whose marker's
    owner is not known to be alive, stays out of the due scan until that cut is settled
    (``_cut_unsettled``). A delivery of it waits the same way. An unlistable marker
    directory withholds nothing, as there.
    """
    if not self._breaker_deferred:
        return False
    try:
        markers = cron_inflight.read_markers(self._dir)
    except OSError:
        return False
    return any(
        m.job_id == job.id and m.owner_alive() is not True and _cut_unsettled(job, m)
        for m in markers
    )


def _store_gone(self: CronService) -> bool:
    """Whether the store file went away after this process loaded it. Under the store lock.

    ``_sync`` keeps the cached jobs then, so they are not the store: a delivery must
    neither run one of them nor save them back over the operator's removal.
    """
    return bool(self._jobs) and not self._path.exists()


def _record_delivery_locked(
    self: CronService,
    job_id: str,
    occurrence: float,
    delivery_id: str,
    run: str,
    now: float,
    superseded_run: str,
    busy: bool = False,
    queued: bool = False,
    superseded_row: str = "",
) -> _Decision:
    """Decide one delivery and record it under the store lock. WORKER-THREAD ONLY.

    Every decision about the job's own occurrence (run, skip, miss) records the
    occurrence before it returns, so the next delivery of it reads as decided. An
    accepted one also records a claim for *run*. A missed or ``running`` one records,
    in the same write, the history row it owes (:func:`_row_entry`), and the queued
    older delivery this one replaces (*superseded_run*, the stored claim) turns from a
    run claim into the row that says it did not run, under *superseded_row* when given
    (a held retry's own token: the claim's names the held run's own row);
    :func:`_settle_delivery_rows` files them. Raises
    :class:`_Withheld` while the breaker holds the job, and :class:`CronStoreBusy`,
    :class:`CronStoreUnreadable`, :class:`CronStoreMigrationError` or ``OSError``
    when nothing was recorded; the caller answers ``retry``.

    *busy* says a run of the job is in flight: the occurrence is then recorded and
    answered ``running``.
    """
    with self._file_lock():
        self._sync_for_write()
        if self._store_gone():
            return _Decision(DeliveryAnswer(RESULT_SKIPPED, "removed"))
        job = next((j for j in self._jobs if j.id == job_id), None)
        if job is None:
            return _Decision(DeliveryAnswer(RESULT_SKIPPED, "removed"))
        if self._breaker_withholds(job):
            raise _Withheld(job_id)
        if job_id in self._pending_removals:
            # A finished one-shot or a script's Done() whose removal the store lock
            # deferred: the timer's scan skips it, and so does a delivery.
            return _Decision(DeliveryAnswer(RESULT_SKIPPED, "removed"))
        key = _occurrence_key(job, occurrence)
        # Owed to a schedule other than the job's (an edit since the scheduler fired
        # it), or, for a one-shot, a second occurrence of a job that has one: one whose
        # consume a hard exit lost would otherwise run again. Kept under its own time.
        foreign = key is None
        occurrence = occurrence if key is None else key
        recorded = job.last_delivered_occurrence
        decided = job.decided_occurrences
        if occurrence == recorded or occurrence in decided:
            # A retry of one decided before, the scheduler's lost-response retry of an
            # older occurrence after a newer one included.
            return _Decision(DeliveryAnswer(RESULT_ALREADY_RAN))
        # The timer's last fire speaks only for the schedule it fired: after an edit the
        # new schedule's occurrences are the job's own (``last_fired_schedule``).
        fired = (
            job.last_fired_occurrence
            if job.last_fired_schedule and job.last_fired_schedule == schedule_identity(job)
            else 0.0
        )
        if not foreign and (
            0 < occurrence <= fired
            or _near_interval_fire(job, occurrence, fired)
            or any(_same_cron_slot(job, occurrence, other) for other in (recorded, fired, *decided))
        ):
            # The timer ran this job up to its last fire before a switch to a cloud
            # scheduler, so an occurrence at or before it is that era's; and the same
            # wall-clock time decided or run under another instant (the other instance
            # of a fall-back hour, or the timer's run of it) is the same occurrence.
            return _Decision(DeliveryAnswer(RESULT_ALREADY_RAN))
        if (
            occurrence < recorded
            and len(decided) >= MAX_DECIDED_OCCURRENCES
            and occurrence < decided[0]
        ):
            # Older than every occurrence still kept: it may have run, so no row says
            # it did not.
            return _Decision(DeliveryAnswer(RESULT_MISSED, "superseded"))
        answer, note = DeliveryAnswer(RESULT_RAN), ""
        if foreign:
            answer, note = DeliveryAnswer(RESULT_SKIPPED, "edited"), _NOT_ITS_SCHEDULE
        elif occurrence < recorded:
            # A newer occurrence was decided first and this one never was: it is
            # coalesced into the newer one.
            answer = DeliveryAnswer(RESULT_MISSED, "superseded")
            note = "Not run: a newer occurrence of this schedule was delivered first"
        elif skip := _skip_reason(job, occurrence, now):
            answer = DeliveryAnswer(RESULT_SKIPPED, skip)
        elif now - occurrence > lateness_window(job, occurrence):
            minutes = int((now - occurrence) // 60)
            # A one-shot stays enabled, as the timer leaves one whose fire never started.
            answer = DeliveryAnswer(RESULT_MISSED, "late")
            note = (
                f"Not run: delivered {minutes} min after its scheduled time, "
                "past the time it may still start"
            )
        elif busy:
            answer = DeliveryAnswer(RESULT_RUNNING)
            note = "Not run: the previous run of this schedule was still running"
        previous = (job.last_delivered_occurrence, job.delivery_claims, job.decided_occurrences)
        # A foreign occurrence is decided (its redelivery is ``already_ran``) but never
        # recorded as the newest: the schedule's own older ones still run.
        job.last_delivered_occurrence = recorded if foreign else max(recorded, occurrence)
        job.decided_occurrences = sorted({*decided, occurrence})[-MAX_DECIDED_OCCURRENCES:]
        claims = list(job.delivery_claims)
        rows = bool(note)
        # Whatever this newer occurrence came to (run, queued, running, skipped,
        # missed), the queued older one is coalesced into it, unless it is no
        # occurrence of the schedule at all: the queued one is then still owed.
        retired = (
            not foreign
            and bool(superseded_run)
            and any(c.get("run") == superseded_run and not _owes_row(c) for c in claims)
        )
        if retired:
            claims = [
                (
                    _row_entry(
                        superseded_row or superseded_run,
                        float(c.get("occurrence") or 0.0),
                        "Not run: a newer occurrence was delivered while this one waited to start",
                        now,
                    )
                    if c.get("run") == superseded_run and not _owes_row(c)
                    else c
                )
                for c in claims
            ]
            rows = True
        if answer.result == RESULT_RAN:
            claims.append(
                {
                    "run": run,
                    "occurrence": occurrence,
                    "delivery_id": delivery_id,
                    "at": now,
                    # Never dispatched until the drain's write clears it, so the next
                    # start may queue it again (``_settle_cut_deliveries``).
                    **({"queued": True, "schedule": schedule_identity(job)} if queued else {}),
                }
            )
        if note:
            claims.append(_row_entry(_missed_run_id(job.id, occurrence), occurrence, note, now))
        job.delivery_claims = _capped(claims)
        try:
            self._save()
        except BaseException:
            job.last_delivered_occurrence, job.delivery_claims, job.decided_occurrences = previous
            # Only a reload puts the store's own copy back for the next writer.
            self._reset_fingerprint()
            raise
    return _Decision(
        answer,
        job=job if answer.result == RESULT_RAN else None,
        rows=rows,
        retired=retired,
        occurrence=occurrence,
    )


def _settle_delivery_rows(self: CronService) -> bool:
    """File every history row a delivery decision owes, then drop its entry. WORKER-THREAD ONLY.

    The row is filed by its id once (a row already there counts as filed), and the
    entry goes only after that, so a crash or a failed append between the decision and
    the row leaves the entry for the next pass: after each decision that owes one and
    on every delivery tick. A history store that is off (``CronHistoryStore.enabled``)
    drops the rows, logged, as it drops every other run's: history degrades and
    scheduling does not. Nothing else waits on these rows. Never raises.
    """
    try:
        with self._file_lock():
            self._sync()
            if self._load_failed or self._store_gone():
                return False
            changed = False
            for job in self._jobs:
                before = len(job.delivery_claims)
                self._file_owed_rows_locked(job)
                changed = changed or len(job.delivery_claims) != before
            if changed:
                self._save()
            return True
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        logger.info("Cron: delivery history rows wait for the next pass", exc_info=True)
        return False


def _file_owed_rows_locked(self: CronService, job: CronJob) -> bool:
    """File each history row *job*'s claims owe and drop the entries filed. WORKER-THREAD ONLY.

    The store lock is held by the caller, which saves. Returns whether an entry is
    left, a row history refused, so a caller about to delete the job holds it instead:
    the entry is the row's only durable copy. A history store that is off
    (``CronHistoryStore.enabled``) drops the rows, logged, as it drops every other
    run's. Never raises: a filing that raises keeps its entry.
    """
    kept = []
    for entry in job.delivery_claims:
        if not _owes_row(entry):
            kept.append(entry)
            continue
        row = _owed_row(job, entry)
        if not self._history.enabled:
            logger.warning(
                "Cron: history is off; delivery row %s for %s dropped", row.run_id, job.id
            )
            continue
        try:
            # Both files, by id: an append that wrote the job file and failed on the
            # index is completed, not taken for filed.
            filed = self._history.file_run_sync(row)
        except Exception:
            logger.warning(
                "Cron: delivery row %s for %s not filed", row.run_id, job.id, exc_info=True
            )
            filed = False
        if not filed:
            kept.append(entry)
    job.delivery_claims = kept
    return any(_owes_row(c) for c in kept)


def _owed_row(job: CronJob, entry: dict[str, Any]) -> CronRunRecord:
    """The history row a :func:`_row_entry` claim owes, with the run's own times when kept."""
    row = _missed_row(
        job,
        float(entry.get("occurrence") or 0.0),
        str(entry["run"]),
        str(entry["note"]),
        str(entry.get("status") or "cancelled"),
    )
    if "finished_at" in entry:
        row.started_at = float(entry["started_at"])
        row.finished_at = float(entry["finished_at"])
        row.duration_ms = int(entry["duration_ms"])
    # A script's Skip(): the run's own row says so, and so does the one owed for it.
    row.idle = entry.get("idle") is True
    return row


#: A row a run that ended owes: ``(status, note)``, and with the run's own
#: ``(started_at, finished_at, duration_ms)`` when it has them (:func:`_row_entry`).
OwedRow = (
    tuple[str, str] | tuple[str, str, float, float, int] | tuple[str, str, float, float, int, bool]
)


async def forget_delivered_claim(
    self: CronService, job_id: str, run: str, owed: OwedRow | None = None, *, merged: bool = True
) -> None:
    """Settle a delivered run's claim once the run has ended. Loop-only.

    With nothing *owed* (its history row is filed, or it owes none) the claim goes.
    With a row owed (:data:`OwedRow`) for a row whose append failed, the claim turns
    into that row (:func:`_row_entry`), which :func:`_settle_delivery_rows` files and the
    cap bounds. Until then the claim is what files a ``cancelled`` row at the next start
    for a run whose own row a hard exit lost (:func:`_settle_cut_deliveries`). A write
    that does not land is tried again on each tick (:func:`_settle_ended_deliveries`).

    A run whose merge a busy store refused (*merged* False) and whose row landed keeps
    its claim until a tick finds the merge landed: until then the claim is what tells the
    next start that the job still stands as it did before the run (:func:`_merge_landed`).
    One whose row is owed turns into that row at once, its status the run's, which the
    next start reads the same way (:func:`_settle_cut_deliveries`).
    """
    if not merged and owed is None:
        self._unsettled_claims[run] = (job_id, owed, True)
        return
    try:
        await asyncio.to_thread(self._settle_claim_locked, job_id, run, owed)
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        self._unsettled_claims[run] = (job_id, owed, False)
        logger.info("Cron: settled delivery claim %s kept for a later pass", run, exc_info=True)


def _settle_claim_locked(
    self: CronService, job_id: str, run: str, owed: OwedRow | None, after_merge: bool = False
) -> bool:
    """:func:`forget_delivered_claim` under the store lock. WORKER-THREAD ONLY.

    Raises when nothing was written. False while *after_merge* and the run's merge has
    not landed yet: nothing is written and the claim stays.
    """
    with self._file_lock():
        self._sync_for_write()
        job = None if self._store_gone() else next((j for j in self._jobs if j.id == job_id), None)
        claims = job.delivery_claims if job is not None else []
        claim = next((c for c in claims if c.get("run") == run and not _owes_row(c)), None)
        if job is None or claim is None:
            return True
        if after_merge and not _merge_landed(claim):
            return False
        row = None
        if owed is not None:
            status, note, *timing = owed
            # The store keeps up to MAX_DELIVERY_CLAIMS of these per job while appends
            # fail; the row's own text is cut again when it is filed.
            note = note[:OWED_NOTE_MAX_CHARS]
            occurrence = float(claim.get("occurrence") or 0.0)
            row = _row_entry(run, occurrence, note, float(claim.get("at") or 0.0), status)
            if timing:
                # The run's own times, so its row reads as it ran, not at the occurrence.
                row.update(zip(("started_at", "finished_at", "duration_ms"), timing[:3]))
            if timing[3:] == [True]:
                row["idle"] = True  # a script's Skip(), which filtered History hides
        # The cap is applied by the next decision's write and at load (``_capped``).
        self._save_claims_locked(job, run, row)
        return True


async def _settle_ended_deliveries(self: CronService) -> None:
    """Settle again each delivered run's claim whose own settle did not land. Loop-only.

    Run on each delivery tick (:func:`forget_delivered_claim` records them): nothing in
    the store tells a later pass that a quiet run's claim, which owes no row, may go,
    and the cap never drops a run claim.
    """
    for run, (job_id, record) in list(self._owed_marker_rows.items()):
        # A consumed one-shot's row, kept on its marker: filed, then the marker goes.
        filed = await asyncio.to_thread(self._history.file_run_sync, record)
        if not filed and self._history.enabled:
            # Kept for the next tick; one job's history failing does not hold the rest.
            continue  # history off files nothing, and nothing waits on the row
        await asyncio.to_thread(cron_inflight.clear_marker, self._dir, job_id, run)
        del self._owed_marker_rows[run]
    for run, (job_id, owed, after_merge) in list(self._unsettled_claims.items()):
        try:
            settled = await asyncio.to_thread(
                self._settle_claim_locked, job_id, run, owed, after_merge
            )
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
            # shortcut: kept in memory only, so a restart before it lands files the claim
            # as cut (a quiet run included); persist the intent if that shows up.
            logger.debug("Cron: delivery claim %s waits for the next tick", run, exc_info=True)
            continue
        if settled:
            del self._unsettled_claims[run]


def _holds_claim(job: CronJob, run: str) -> bool:
    return any(c.get("run") == run and not _owes_row(c) for c in job.delivery_claims)


def _save_claims_locked(
    self: CronService, job: CronJob, run: str, entry: dict[str, Any] | None
) -> None:
    """Replace *job*'s stored claim *run* by *entry* (None drops it) and save. WORKER-THREAD ONLY.

    The store lock is held by the caller. Raises when nothing was written, with the
    claims in memory put back.
    """
    previous = job.delivery_claims
    job.delivery_claims = [
        e
        for e in (
            entry if c.get("run") == run and not _owes_row(c) else c for c in job.delivery_claims
        )
        if e is not None
    ]
    try:
        self._save()
    except BaseException:
        job.delivery_claims = previous
        # Only a reload puts the store's own copy back for the next writer.
        self._reset_fingerprint()
        raise


def _rewrite_claim_locked(
    self: CronService, job_id: str, run: str, entry: dict[str, Any] | None
) -> bool:
    """Replace the stored claim *run* of *job_id* by *entry* (None drops it). WORKER-THREAD ONLY.

    For a stop's queue mark and a settled run's claim. False when the store does not
    hold the claim (a newer delivery replaced it, or the job is gone); raises when
    nothing was written.
    """
    with self._file_lock():
        self._sync_for_write()
        if self._store_gone():
            return False
        job = next((j for j in self._jobs if j.id == job_id), None)
        if job is None or not _holds_claim(job, run):
            return False
        self._save_claims_locked(job, run, entry)
        return True


def _queued_claim_stored(self: CronService, job_id: str, entry: _QueuedDelivery) -> bool:
    """Whether the store, read under its lock, still holds *entry*'s claim. WORKER-THREAD ONLY.

    False for a job removed, or whose removal is pending. Raises when the store cannot
    be read.
    """
    with self._file_lock():
        self._sync_for_write()
        job = None if self._store_gone() else next((j for j in self._jobs if j.id == job_id), None)
        return (
            job is not None
            and job_id not in self._pending_removals
            and _holds_claim(job, entry.replaces or entry.run)
        )


def _take_queued_locked(
    self: CronService, job_id: str, entry: _QueuedDelivery, now: float
) -> tuple[CronJob | None, str]:
    """Decide the queued *entry* and write its claim, under the store lock. WORKER-THREAD ONLY.

    It asks what a delivery's decision asks, of the store as read under its lock, so a
    pause or removal another process saved is seen and nothing changes between the
    check and the write. Returns the job to launch and ``""`` once the claim names the run
    unmarked (a held retry's token takes the claim over). Otherwise None and why not:
    ``removed`` (the store or the job went, or its removal is pending: the entry goes,
    and its claim with the job), ``withheld`` (the breaker holds it, or it is a held
    retry whose one-shot is paused: nothing written, it stays queued), ``replaced`` (the store holds no such claim), or a
    :func:`_queued_skip_reason`, for which the claim turned into the row it owes.
    Raises when nothing was written.
    """
    with self._file_lock():
        self._sync_for_write()
        job = None if self._store_gone() else next((j for j in self._jobs if j.id == job_id), None)
        if job is None or job_id in self._pending_removals:
            return None, "removed"
        if self._breaker_withholds(job):
            return None, "withheld"
        stored = entry.replaces or entry.run
        if not _holds_claim(job, stored):
            return None, "replaced"
        reason = _queued_skip_reason(job, entry, now)
        if reason in ("paused", "failure_backoff") and entry.held:
            # As the timer leaves a paused held one-shot due, and one in its failure
            # backoff (a host sign-in or install that keeps failing grows the streak)
            # due once the backoff ends: it waits. Nothing is written, so its claim
            # stays the only thing that runs it.
            return None, "withheld"
        if reason:
            # Under the retry's own token: a held retry's stored token already names the
            # held run's row, which would read as this row filed.
            row = _row_entry(entry.run, entry.occurrence, _skip_note(reason), now)
            self._save_claims_locked(job, stored, row)
            return None, reason
        # Unmarked: from here the run may dispatch, so a restart files it as cut and
        # never queues it again. A delivery runs at most once, so this claim is saved
        # before the run starts. A crash in the await-free steps between this write and
        # the task's creation leaves the claim, and the next start files it as a visible
        # "cancelled" row. Marking the run started first instead would let that same
        # crash run it twice.
        launch = {
            "run": entry.run,
            "occurrence": entry.occurrence,
            "delivery_id": entry.delivery_id,
            "at": now,
        }
        self._save_claims_locked(job, stored, launch)
        return job, ""


def _reserve_delivered(self: CronService, job_id: str, run: str) -> _RunClaim:
    """Claim *job_id* for the delivered run *run* ahead of its store write. Loop-side, await-free.

    The caller has just found the job idle in this loop step. Held from before the write
    to the launch, the claim keeps a manual run out (refused while a run is claimed) and
    a restart's hold (committed only with no run claimed), so the run the write accepts
    is the one that starts. The caller releases it unless it launches
    (:func:`_release_reservation`), and resolves its ``decided`` once its write returns
    (:func:`_write_returned`), which a Cancel of it waits on (:func:`_cancel_reservation`).
    """
    claim = self._claim_run(job_id, TRIGGER_DELIVERED, marker_run=run)
    claim.decided = asyncio.get_running_loop().create_future()
    return claim


def _write_returned(claim: _RunClaim | None, retry_owed: bool) -> None:
    """Tell a Cancel of the reservation *claim* that its owner's store write returned. Loop-only.

    *retry_owed*: the write recorded nothing and the scheduler will deliver the run again,
    so no claim of it is stored for a Cancel to turn into its row.
    """
    if claim is not None and claim.decided is not None and not claim.decided.done():
        claim.decided.set_result(retry_owed)


async def _cancel_outcome(claim: _RunClaim | None) -> str:
    """What a Cancel of the reservation *claim* came to, ``""`` when none took it. Loop-only.

    Awaited by the reservation's owner before it starts or drops the run: ``filed`` and
    ``none`` start nothing, ``refused`` leaves the claim the owner's again. A second Cancel
    can take the claim back in the loop step after a refusal, before the owner resumes,
    so its outcome is awaited too: the last one decides, and the owner reads ``holds()``
    in the same loop step as it returns.
    """
    result = ""
    pending = None if claim is None else claim.cancel_outcome
    while pending is not None:
        result = await asyncio.shield(pending)
        later = None if claim is None else claim.cancel_outcome
        pending = later if result == "refused" and later is not pending else None
    return result


def _release_reservation(self: CronService, job_id: str, claim: _RunClaim) -> None:
    """Release the reservation *claim* its owner did not launch. Loop-only.

    A Cancel still writing the run's row keeps the claim taken: the release waits for its
    outcome, so a refused Cancel, which hands the claim back, does not leave it held.
    """
    pending = claim.cancel_outcome
    if pending is not None and not pending.done():
        pending.add_done_callback(lambda _done: self._runs.release(job_id, claim))
        return
    self._runs.release(job_id, claim)


def _launch_delivered(self: CronService, job: CronJob, claim: _RunClaim) -> None:
    """Start the delivered run *claim* reserved (:func:`_reserve_delivered`). Loop-side, await-free."""
    claim.task = asyncio.create_task(self._run_job_isolated(job, claim))


async def run_delivered(
    self: CronService, job_id: str, occurrence: float, delivery_id: str
) -> DeliveryAnswer:
    """Decide one delivery of *job_id*'s *occurrence* (UTC epoch seconds) and answer it. Loop-only.

    - ``retry``: not started yet (so the mode is not known yet either) or not done
      filing what the previous process left, stopping, the store unreadable or busy,
      claims held for a restart, or the job held by the loop-stall breaker. Nothing was
      recorded.
    - ``skipped`` / ``dispatch_timer``: this gateway runs its own timer, so a delivery
      would run a second time what the timer runs.
    - ``already_ran``: this occurrence was decided before.
    - ``running``: a run of the job was in flight; the occurrence is recorded and a row
      says it did not run, as the timer skips a claimed job.
    - ``missed``: older than one decided before and never decided itself
      (``superseded``), later than the lateness window (``late``), or accepted as the
      service stopped when its claim could not be marked queued again (``stopping``,
      filed as cut at the next start); a row says so, except for an occurrence older
      than every one still kept, which may have run.
    - ``skipped``: the job is removed, paused, in a failure backoff or on a skip date, or
      a Cancel took the job reserved for this run (``cancelled``).
    - ``ran``: started now. ``queued``: accepted while admission refused; it starts once
      there is room (:func:`_start_queued_deliveries`). ``queued`` / ``stopping``:
      accepted as the service stopped, queued again at the next start.

    Every answer but ``retry`` and ``skipped`` (``removed``, ``dispatch_timer``) follows a
    locked store write of the occurrence, and ``ran`` and ``queued`` of the run's claim.
    The decision runs in a task of its own that the caller's cancellation does not
    reach, so a request dropped mid-write still starts or queues what the write accepted.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    # Readiness first: before start() has read cron.dispatch the class default says
    # timer, and answering that would have the scheduler drop a delivery for good.
    if not self._running or not self._deliveries_ready or self._load_failed:
        return DeliveryAnswer(RESULT_RETRY, "not_ready")
    if self._dispatch != CRON_DISPATCH_DELIVERY:
        return DeliveryAnswer(RESULT_SKIPPED, "dispatch_timer")
    if job_id in self._seed_unread:
        # Its timer's last fire is not known yet (its history did not read): deciding now
        # could run the occurrence that timer ran. Each tick reads it again.
        return DeliveryAnswer(RESULT_RETRY, "seed_unread")
    now = seams.time.time()
    if occurrence > now + MAX_FUTURE_SKEW_SECS:
        raise OccurrenceRefused(
            f"occurrence is more than {MAX_FUTURE_SKEW_SECS // 60} minutes ahead of this host's clock"
        )
    self.discard_finished_run(job_id)
    if self._claims_held:
        return DeliveryAnswer(RESULT_RETRY, "claims_held")
    task = asyncio.ensure_future(self._decide_delivery(job_id, occurrence, delivery_id, now))
    self._delivery_tasks.add(task)
    task.add_done_callback(self._delivery_tasks.discard)
    return await asyncio.shield(task)


async def _decide_delivery(
    self: CronService, job_id: str, occurrence: float, delivery_id: str, now: float
) -> DeliveryAnswer:
    """The body of :func:`run_delivered`, past its await-free checks. Loop-only.

    One decision per job at a time (``_delivery_locks``), from its read of the queue
    through the store write to its launch or queue entry, so two deliveries of one job
    cannot both take the queue's one place; the tick's queue drain leaves a job whose
    decision holds or waits for the lock alone.
    """
    slot = self._delivery_locks.setdefault(job_id, [asyncio.Lock(), 0])
    slot[1] += 1
    try:
        async with slot[0]:
            return await self._decide_delivery_locked(job_id, occurrence, delivery_id, now)
    finally:
        slot[1] -= 1
        if not slot[1]:
            self._delivery_locks.pop(job_id, None)


async def _decide_delivery_locked(
    self: CronService, job_id: str, occurrence: float, delivery_id: str, now: float
) -> DeliveryAnswer:
    """:func:`_decide_delivery` with the job's decision lock held. Loop-only."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    queued = self._delivery_queue.get(job_id)
    listed = self.get_job(job_id)
    # The entry is kept under the occurrence it was decided as, not under its spelling.
    key = _occurrence_key(listed, occurrence) if listed is not None else None
    if queued is not None and queued.occurrence in (occurrence, key):
        # ``queued`` only while the store still holds its claim: another process (the
        # CLI) may have removed the job since this one last read it.
        try:
            stored = await asyncio.to_thread(self._queued_claim_stored, job_id, queued)
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
            return DeliveryAnswer(RESULT_RETRY, "store_busy")
        if stored:
            return DeliveryAnswer(RESULT_QUEUED)
        # Nothing durable is left to start it: the entry goes, and the locked write
        # below answers what the store says (removed, or decided).
        if self._delivery_queue.get(job_id) is queued:
            del self._delivery_queue[job_id]
        queued = None
    decision = await asyncio.to_thread(seams.admission_check)
    if not self._running or self._claims_held:
        return DeliveryAnswer(RESULT_RETRY, "not_ready")
    run = uuid.uuid4().hex
    superseded = ""
    if queued is not None and queued.occurrence < occurrence:
        # The stored claim of a held one-shot's retry is still the one it replaces.
        superseded = queued.replaces or queued.run
    busy = job_id in self._claims
    # Whether it may start now is decided before the write, and the write stores the
    # claim as that decision: unmarked with the job reserved for it, or marked queued.
    # Nothing can then take the job between the write and the launch, so the answer
    # always says what the stored claim comes to after a restart.
    reserved = (
        self._reserve_delivered(job_id, run)
        if decision.admitted and not busy and (queued is None or superseded)
        else None
    )
    launched = False
    try:
        retry_owed = True
        try:
            decided = await asyncio.to_thread(
                self._record_delivery_locked,
                job_id,
                occurrence,
                delivery_id,
                run,
                now,
                superseded,
                busy,
                reserved is None,
                queued.run if superseded and queued is not None else "",
            )
            retry_owed = False
        except _Withheld:
            refused = DeliveryAnswer(RESULT_RETRY, "breaker_hold")
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError) as exc:
            logger.info("Cron: delivery for %s not recorded, asking for a retry: %s", job_id, exc)
            refused = DeliveryAnswer(RESULT_RETRY, "store_busy")
        finally:
            _write_returned(reserved, retry_owed)
        # Before the job's decision lock goes: a retry that read the job as claimed by a
        # Cancel still writing would record the occurrence as running, and never run it.
        cancelled = await _cancel_outcome(reserved) in ("filed", "none")
        if retry_owed:
            return refused
        answer = decided.answer
        job = decided.job
        if decided.occurrence is not None:
            # The queued entry and its remark name the occurrence the claim was stored under.
            occurrence = decided.occurrence
        if (decided.retired or answer.reason == "removed") and (
            self._delivery_queue.get(job_id) is queued
        ):
            self._delivery_queue.pop(job_id, None)
        if job is not None:
            if cancelled:
                # A Cancel took the reserved job and turned the claim this write accepted
                # into the row that says it did not start.
                answer = DeliveryAnswer(RESULT_SKIPPED, "cancelled")
            elif not self._running:
                # Accepted on disk as the service stopped: a claim marked queued is queued
                # again at the next start, an unmarked one is filed as cut there.
                marked = reserved is None or await self._remark_queued(
                    job_id,
                    _QueuedDelivery(occurrence, delivery_id, run, schedule=schedule_identity(job)),
                )
                answer = DeliveryAnswer(RESULT_QUEUED if marked else RESULT_MISSED, "stopping")
                if await _cancel_outcome(reserved) in ("filed", "none"):
                    # A Cancel took the job during the re-mark and its row replaced the claim.
                    answer = DeliveryAnswer(RESULT_SKIPPED, "cancelled")
            elif reserved is None:
                self._delivery_queue[job_id] = _QueuedDelivery(
                    occurrence, delivery_id, run, schedule=schedule_identity(job)
                )
                answer = DeliveryAnswer(RESULT_QUEUED, "admission")
            elif self.get_job(job_id) is None:
                # Removed meanwhile: it starts nothing, whatever its Cancel came to.
                answer = DeliveryAnswer(RESULT_SKIPPED, "removed")
            elif self._runs.holds(job_id, reserved):
                self._launch_delivered(job, reserved)
                launched = True
    finally:
        if reserved is not None and not launched:
            self._release_reservation(job_id, reserved)
    if decided.rows:
        await asyncio.to_thread(self._settle_delivery_rows)
    return answer


_CANCELLED_BEFORE_START_NOTE = "Cancelled by user before it started"


async def _cancel_reservation(
    self: CronService, job_id: str, claim: _RunClaim, tokens: tuple[str, ...]
) -> bool:
    """Cancel the delivered run whose reservation *claim* ``cancel()`` took. Loop-only.

    The claim stays stored and taken throughout, so the job reads as occupied: no manual
    run, no restart's hold and no requeue starts it meanwhile. This waits for the owner's
    store write (``claim.decided``), then turns the run's stored claim (*tokens*: its run
    token, then the stored claim a held retry takes over) into the "cancelled before it
    started" row in one locked write (:func:`_cancel_claim_locked`), and answers once
    that is known, for the owner too (``claim.cancel_outcome``):

    - True (``filed``): the row replaced the claim, so neither this process nor a restart
      starts the run.
    - False (``none``): nothing of the run is stored and the scheduler will not deliver
      it again (decided without a run, removed, or replaced by a newer delivery).
    - :class:`~kiro_crew.cron.CronCancelNotSaved` (``refused``): the row did not land, or
      the owner's write recorded nothing and the scheduler delivers it again. The claim
      is the owner's again, which starts the run as though no Cancel came.

    In a task of its own, so a caller that stops waiting does not leave the owner waiting.
    """
    outcome: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    claim.cancel_outcome = outcome
    task = asyncio.ensure_future(self._settle_reservation_cancel(job_id, claim, tokens, outcome))
    self._delivery_tasks.add(task)
    task.add_done_callback(self._delivery_tasks.discard)
    # A caller that stopped waiting leaves the answer unread; read it so it is not logged.
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    return await asyncio.shield(task)


async def _settle_reservation_cancel(
    self: CronService,
    job_id: str,
    claim: _RunClaim,
    tokens: tuple[str, ...],
    outcome: asyncio.Future[str],
) -> bool:
    """The body of :func:`_cancel_reservation`. Loop-only."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    try:
        retry_owed = False if claim.decided is None else await asyncio.shield(claim.decided)
        try:
            filed = await asyncio.to_thread(
                self._cancel_claim_locked, job_id, tokens, seams.time.time()
            )
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError) as exc:
            logger.info("Cron: the cancel of delivery %s was not saved: %s", tokens[0], exc)
            raise seams.CronCancelNotSaved(
                "the cancel did not reach the cron store; the run starts, so cancel it again"
            ) from exc
        if not filed and retry_owed:
            raise seams.CronCancelNotSaved(
                "the delivery was not recorded and its scheduler delivers it again; cancel"
                " it once it runs"
            )
    except BaseException:
        # Not cancelled: the owner carries on with the claim as though no Cancel came.
        claim.taken = claim.cancelled = False
        claim.cancel_outcome = None
        outcome.set_result("refused")
        raise
    outcome.set_result("filed" if filed else "none")
    self._runs.finish_taken(job_id)
    if filed:
        entry = self._delivery_queue.get(job_id)
        if entry is not None and entry.run == tokens[0]:
            del self._delivery_queue[job_id]
        await asyncio.to_thread(self._settle_delivery_rows)
    return filed


def _cancel_claim_locked(
    self: CronService, job_id: str, tokens: tuple[str, ...], now: float
) -> bool:
    """Turn the first stored claim of *tokens* into its "cancelled before it started" row.
    WORKER-THREAD ONLY.

    One lock for every token, so a held retry's token handover (the drain's take) cannot
    land between two lookups and leave both missed. False when none is stored, or the
    store was moved aside (nothing is written to it); raises when nothing was written.
    """
    with self._file_lock():
        self._sync_for_write()
        if self._store_gone():
            return False
        job = next((j for j in self._jobs if j.id == job_id), None)
        if job is None:
            return False
        for token in tokens:
            claim = next(
                (c for c in job.delivery_claims if c.get("run") == token and not _owes_row(c)),
                None,
            )
            if claim is not None:
                occurrence = float(claim.get("occurrence") or 0.0)
                note = _CANCELLED_BEFORE_START_NOTE
                self._save_claims_locked(job, token, _row_entry(tokens[0], occurrence, note, now))
                return True
        return False


def _settling_runs(self: CronService) -> frozenset[str]:
    """The run tokens whose claim settle owes no row, for a removal drain. Loop-only.

    Read here, on the loop that writes ``_unsettled_claims``, and handed to the drain's
    worker thread, which must not iterate a dict the loop resizes.
    """
    return frozenset(
        run for run, (_job, owed, _after) in self._unsettled_claims.items() if owed is None
    )


def requeue_held_one_shot(self: CronService, job: CronJob, run: str) -> None:
    """Queue again a delivered one-shot whose run never started (a host sign-in hold). Loop-only.

    The timer retries such a one-shot on every pass; under delivery nothing else would,
    and the occurrence is decided, so its redelivery reads ``already_ran``. The claim
    the run kept (``execution.delivered_run_owed``) names the occurrence, and its merge
    marked it ``held``, so a restart queues it again too. The retry
    runs under a new token, which takes the stored claim over before the retry starts
    (:func:`_start_queued_deliveries`), so its row is its own and a restart finds it.
    """
    if job.id in self._delivery_queue:
        return
    claim = next((c for c in job.delivery_claims if c.get("run") == run), None)
    occurrence = float(claim["occurrence"]) if claim is not None else job.last_delivered_occurrence
    delivery_id = str(claim.get("delivery_id") or "") if claim is not None else ""
    # The schedule the held run fired for, as its merge stored it on the claim.
    schedule = str(claim.get("schedule") or "") if claim is not None else ""
    self._delivery_queue[job.id] = _QueuedDelivery(
        occurrence,
        delivery_id,
        uuid.uuid4().hex,
        replaces=run,
        held=True,
        schedule=schedule or schedule_identity(job),
    )


def _one_shot_decided(job: CronJob, occurrence: float) -> bool:
    """Whether a redelivery of the at-job *job*'s *occurrence* would start nothing.

    Decided by a delivery, or fired by the timer before a switch under the schedule it
    still has: the gate reads that as the timer era's.
    """
    if occurrence == job.last_delivered_occurrence or occurrence in job.decided_occurrences:
        return True
    return (
        bool(job.last_fired_schedule)
        and job.last_fired_schedule == schedule_identity(job)
        and occurrence <= job.last_fired_occurrence
    )


def reopen_parked_one_shot(job: CronJob) -> None:
    """Queue a resumed ``delete_after_run`` one-shot's run once, under a cloud scheduler.

    Called by a resume that clears an auto-pause (a park for an unknown outcome or a
    failure), under the store lock, in any process: the CLI's ``kirocrew cron resume``
    writes the store itself. Its occurrence is decided, so a redelivery reads
    ``already_ran`` and no timer fires it: the resume's own write adds a claim marked
    ``queued`` and ``held`` (exempt from the lateness window, as the timer runs a resumed
    one-shot whatever its age), which the gateway queues (:func:`_requeue_stored_claims`)
    and runs once. Nothing under the timer, which runs a resumed one-shot itself, nor for
    an occurrence still to be delivered, nor one a claim already names.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if job.schedule.kind != "at" or not job.delete_after_run or job.schedule.at_ts is None:
        return
    if configured_dispatch() != CRON_DISPATCH_DELIVERY:
        return
    occurrence = float(job.schedule.at_ts)
    if not _one_shot_decided(job, occurrence):
        return
    # A claim that still owns a launch (queued, held, or a run that has not merged) runs
    # it already; a merged one only waits for its row.
    if any(not _owes_row(c) and not _merge_landed(c) for c in job.delivery_claims):
        return
    claim = {
        "run": uuid.uuid4().hex,
        "occurrence": occurrence,
        "delivery_id": "",
        "at": seams.time.time(),
        "queued": True,
        "held": True,
        "schedule": schedule_identity(job),
    }
    job.delivery_claims = _capped([*job.delivery_claims, claim])


def delivered_one_shot_spent(self: CronService, job: CronJob) -> bool:
    """Whether nothing will run the one-shot *job* again under a cloud scheduler. Loop-safe.

    Its occurrence is decided (run, missed or skipped) and no claim still runs it: the
    timer starts no due job here and a redelivery reads ``already_ran``, so the board
    shows it no next run. A resume reopens it (:func:`reopen_parked_one_shot`).
    """
    if self._dispatch != CRON_DISPATCH_DELIVERY or job.schedule.kind != "at":
        return False
    if job.schedule.at_ts is None or not _one_shot_decided(job, float(job.schedule.at_ts)):
        return False
    return not any(not _owes_row(c) and not _merge_landed(c) for c in job.delivery_claims)


def _requeue_stored_claims(self: CronService) -> None:
    """Queue each stored claim marked ``queued`` that this process does not hold. Loop-only.

    Another process can write one (a resume through the CLI, :func:`reopen_parked_one_shot`).
    Reads the cache the tick's scan just synced. A job this process holds a queue entry or
    a run for is left alone: the mark is cleared in the write that launches the run, and
    the job is reserved from before that write to the launch, a Cancel's write included.
    """
    for job in self._jobs:
        if job.id in self._delivery_queue or job.id in self._claims:
            continue
        claim = next(
            (c for c in job.delivery_claims if c.get("queued") is True and not _owes_row(c)),
            None,
        )
        if claim is not None:
            self._delivery_queue[job.id] = _QueuedDelivery(
                float(claim.get("occurrence") or 0.0),
                str(claim.get("delivery_id") or ""),
                str(claim.get("run") or ""),
                held=claim.get("held") is True,
                schedule=str(claim.get("schedule") or ""),
            )


async def _start_queued_deliveries(self: CronService) -> None:
    """Start each queued delivery whose job is idle, once admission admits. Loop-only.

    Called by every timer tick in delivery mode, once the start-time settle completed.
    Each entry is decided by :func:`_start_one_queued`, in a task of its own that the
    tick's cancellation does not reach and ``stop()`` waits for, so a stop landing
    during its store write still acts on what the write did.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    # Not before the start-time settle completes: that pass reads every stored claim as
    # left by the previous process, so no run of this one may hold one yet.
    if self._claims_held or not self._deliveries_ready:
        return
    self._requeue_stored_claims()
    if not self._delivery_queue:
        return
    decision = await asyncio.to_thread(seams.admission_check)
    if not decision.admitted:
        return
    now = seams.time.time()
    for job_id, entry in list(self._delivery_queue.items()):
        if not self._idle_for_queue(job_id, entry):
            continue
        listed = self.get_job(job_id)
        if (
            entry.held
            and listed is not None
            and _skip_reason(listed, entry.occurrence, now)
            in (
                "paused",
                "failure_backoff",
            )
        ):
            # A paused held one-shot, or one in its failure backoff, waits (the take
            # would answer ``withheld``): the listing the tick just read says so
            # without a store lock each tick.
            continue
        task = asyncio.ensure_future(self._start_one_queued(job_id, entry))
        self._delivery_tasks.add(task)
        task.add_done_callback(self._delivery_tasks.discard)
        await asyncio.shield(task)


async def _start_one_queued(self: CronService, job_id: str, entry: _QueuedDelivery) -> None:
    """Decide one queued delivery and start it, under its job's decision lock. Loop-only.

    The job is reserved for the run before the store write (:func:`_reserve_delivered`)
    and the write decides from the store under its lock (:func:`_take_queued_locked`):
    held by the breaker (it stays queued), removed (it goes), paused, in a backoff, on a
    skip date or late (its claim turns into the row that says so), else the claim loses
    its queue mark, a held retry's token takes it over, and the run starts. A write
    that did not land leaves it queued for the next tick. A stop during the write puts
    the mark back, so the next start queues it again. A Cancel during the write decides
    the run first (:func:`_cancel_reservation`): its row filed, nothing starts.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    slot = self._delivery_locks.setdefault(job_id, [asyncio.Lock(), 0])
    slot[1] += 1
    try:
        async with slot[0]:
            if not self._queue_entry_current(job_id, entry):
                return
            reserved = self._reserve_delivered(job_id, entry.run)
            launched = False
            try:
                try:
                    job, reason = await asyncio.to_thread(
                        self._take_queued_locked, job_id, entry, seams.time.time()
                    )
                except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
                    logger.debug("Cron: a queued delivery waits for a store write", exc_info=True)
                    _write_returned(reserved, False)
                    await _cancel_outcome(reserved)  # settled before the lock goes
                    return
                finally:
                    # The queued claim stays stored whatever the take did, so a Cancel
                    # always has a claim of the run to turn into its row.
                    _write_returned(reserved, False)
                # A Cancel's row leaves no claim for the launch or a stop's re-mark; a
                # refused one hands the claim back first, and it starts below.
                await _cancel_outcome(reserved)
                if reason == "withheld":
                    return
                if self._delivery_queue.get(job_id) is entry:
                    del self._delivery_queue[job_id]
                if job is None:
                    if reason not in ("removed", "replaced"):
                        await asyncio.to_thread(self._settle_delivery_rows)
                    return
                if not self._running:
                    await self._remark_queued(job_id, entry)
                elif self._runs.holds(job_id, reserved) and self.get_job(job_id) is not None:
                    # A job removed meanwhile starts nothing, whatever its Cancel came to.
                    self._launch_delivered(job, reserved)
                    launched = True
            finally:
                if not launched:
                    self._release_reservation(job_id, reserved)
    finally:
        slot[1] -= 1
        if not slot[1]:
            self._delivery_locks.pop(job_id, None)


async def _remark_queued(self: CronService, job_id: str, entry: _QueuedDelivery) -> bool:
    """Mark *entry*'s claim ``queued`` again: the service stopped before its run started. Loop-only.

    Whether the mark landed, so the next start queues it again rather than filing it as cut.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    marked = {
        "run": entry.run,
        "occurrence": entry.occurrence,
        "delivery_id": entry.delivery_id,
        "at": seams.time.time(),
        "queued": True,
        **({"held": True} if entry.held else {}),
        **({"schedule": entry.schedule} if entry.schedule else {}),
    }
    try:
        return await asyncio.to_thread(self._rewrite_claim_locked, job_id, entry.run, marked)
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        # A stop that cannot write the store leaves the claim unmarked: the next start
        # files it as cut instead of queueing it, and nothing runs twice.
        logger.warning("Cron: queued mark for %s not written at stop", job_id, exc_info=True)
        return False


def _queue_entry_current(self: CronService, job_id: str, entry: _QueuedDelivery) -> bool:
    """Whether the drain may act on *entry* now, its job's decision lock held. Loop-side."""
    return (
        self._running
        and not self._claims_held
        and job_id not in self._claims
        and self._delivery_queue.get(job_id) is entry
    )


def _idle_for_queue(self: CronService, job_id: str, entry: _QueuedDelivery) -> bool:
    """Whether the queue drain may act on *entry* now. Loop-side.

    The service runs with claims not held, the job has no run in flight and no
    delivery decision holding or waiting for its lock, and *entry* is still its queue
    entry.
    """
    return (
        self._running
        and not self._claims_held
        and job_id not in self._claims
        and job_id not in self._delivery_locks
        and self._delivery_queue.get(job_id) is entry
    )


def _settle_cut_deliveries(self: CronService) -> tuple[bool, list[tuple[str, _QueuedDelivery]]]:
    """File what a stop or crash left of accepted deliveries. WORKER-THREAD ONLY. Never raises.

    Runs at start, after the loop-stall breaker and before deliveries are accepted or
    queued ones start, and again on each timer tick until a pass completes, so no run of
    this process holds a claim it reads. Each owed row is filed. One whose marker the
    breaker kept is left for it. A claim marked ``queued`` (never launched) is handed
    back to be queued again, and so is one marked ``held`` (its run's merge found it held
    before dispatch), which the drain then decides as at run time. Both marks are the
    store's own, so no history read decides them. Any
    other whose run has a history row (it ended, or the breaker filed it from its
    marker) is dropped and leaves its job as the merge or the breaker left it, and any
    other is a run whose outcome nothing recorded: in the same store write its claim
    turns into the ``cancelled`` row it owes under its own token
    (:func:`_settle_delivery_rows` files it), so no history append can hold deliveries
    off, and a ``delete_after_run`` one-shot it was for is parked as the breaker parks
    one whose outcome it cannot know. A history read that fails keeps the claim as it is for the next
    start. A store moved aside on this boot holds no claim. Returns whether the pass
    completed, and the deliveries to queue.
    """
    requeue: list[tuple[str, _QueuedDelivery]] = []
    try:
        with self._file_lock():
            self._sync()
            if self._load_failed:
                return False, []
            if self._store_gone() or self.quarantined_store is not None:
                # Its cached jobs are not the store, and a delivery reads none of them.
                return True, []
            try:
                markers = {m.run_token for m in cron_inflight.read_markers(self._dir)}
            except OSError:
                return False, []
            changed = False
            # Every job this pass changes, as it was: a write that fails leaves the jobs as
            # the store holds them, so the next pass settles them again.
            saved: dict[str, tuple[CronJob, CronJob]] = {}
            parked: list[CronJob] = []

            def keep(job: CronJob) -> None:
                saved.setdefault(job.id, (job, copy.copy(job)))

            if self._dispatch == CRON_DISPATCH_DELIVERY:
                for job in self._jobs:
                    if job.last_fired_occurrence or job.last_fired_schedule or not job.last_run_ts:
                        continue
                    # A store from a build before the timer recorded its fires, switched
                    # straight to a cloud scheduler: the timer's newest dispatched run (never
                    # a manual one, nor one held before dispatch) stands for its last fire,
                    # so a delivery of the occurrence it just ran reads as that era's.
                    # shortcut: the run is taken as the current schedule's and a job with
                    # no timer run is read again on each start; record a "none" mark if
                    # a store of many never-timer-run jobs makes starts slow.
                    try:
                        started = self._history.last_started_sync(job.id, TRIGGER_SCHEDULED)
                    except OSError:
                        # Only this job waits: its deliveries answer retry until a tick reads
                        # its history (_retry_unread_seeds), so one unreadable file neither
                        # holds every delivery off nor lets its timer occurrence run again.
                        logger.warning("Cron: %s's timer history not read", job.id, exc_info=True)
                        self._seed_unread.add(job.id)
                        continue
                    self._seed_unread.discard(job.id)
                    if started:
                        keep(job)
                        job.last_fired_occurrence = started
                        job.last_fired_schedule = schedule_identity(job)
                        changed = True
            for job in self._jobs:
                if not job.delivery_claims:
                    continue
                keep(job)
                kept = []
                for claim in job.delivery_claims:
                    run = str(claim.get("run") or "")
                    occurrence = float(claim.get("occurrence") or 0.0)
                    at = float(claim.get("at") or 0.0)
                    one_shot = (
                        job.schedule.kind == "at"
                        and job.delete_after_run
                        and _occurrence_key(job, occurrence) is not None
                    )
                    # A busy store refused the run's merge and the run went on: the one-shot
                    # is as it was before its run. (A claim that turned into the row it owes
                    # did so in a write that carried the held run record, which marks it.)
                    # As the merge, whatever the owner's pause; a job already parked keeps
                    # its park.
                    lost_merge = one_shot and not _merge_landed(claim) and not job.auto_paused
                    if _owes_row(claim) or run in markers:
                        kept.append(claim)  # rows: _settle_delivery_rows; markers: the breaker
                        continue
                    delivery_id = str(claim.get("delivery_id") or "")
                    held = claim.get("held") is True
                    if (
                        held or claim.get("queued") is True
                    ) and self._dispatch != CRON_DISPATCH_DELIVERY:
                        # Accepted and never launched, and now the gateway's own timer owns
                        # the schedule: nothing here drains the queue, so the claim files
                        # the row that says so and the timer runs the job as it would.
                        changed = True
                        # A held claim's token names the held run's own row already, so its
                        # row goes under a token of its own, as the held drain's does.
                        token = uuid.uuid4().hex if held else run
                        kept.append(_row_entry(token, occurrence, _TIMER_OWNS_NOTE, at))
                        continue
                    if claim.get("queued") is True:
                        # Accepted into the queue and never launched: the drain clears
                        # the mark in the write before it launches the run.
                        kept.append(claim)
                        entry = _QueuedDelivery(
                            occurrence,
                            delivery_id,
                            run,
                            held=held,
                            schedule=str(claim.get("schedule") or ""),
                        )
                        requeue.append((job.id, entry))
                        continue
                    if held:
                        # Only a merge marks it, so the run it names never dispatched; a
                        # run that ended before its merge left no mark and is filed as cut.
                        # The drain decides it as at run time: a paused one-shot waits,
                        # one edited into another schedule files the row that says so.
                        kept.append(claim)
                        entry = _QueuedDelivery(
                            occurrence,
                            delivery_id,
                            uuid.uuid4().hex,
                            replaces=run,
                            held=True,
                            schedule=str(claim.get("schedule") or ""),
                        )
                        requeue.append((job.id, entry))
                        continue
                    try:
                        # Its row, the index completed from it (an append that reached
                        # only the job file).
                        filed = self._history.filed_sync(job.id, run)
                    except OSError:
                        # Unknown whether it ended: kept as it is, so no cut row is filed
                        # on a read that failed. Nothing waits on it: its occurrence is
                        # decided, and only the row is late.
                        kept.append(claim)
                        continue
                    changed = True
                    if filed:
                        # It ended, or the breaker filed it from its marker. When the
                        # merge landed too, the merge or the breaker made the job's
                        # decision (consumed, parked, kept), and its row says which.
                        if lost_merge:
                            try:
                                row = self._history.run_row_sync(job.id, run) or {}
                            except OSError:
                                kept.append(claim)
                                continue
                            decision = str(row.get("one_shot") or "")
                            if decision == "retry" and self._dispatch == CRON_DISPATCH_DELIVERY:
                                # Held before dispatch: queued again, as the merge's mark and
                                # its requeue would have (the timer retries it on its own).
                                retry = {**claim, "held": True, "schedule": schedule_identity(job)}
                                kept.append(retry)
                                requeue.append(
                                    (
                                        job.id,
                                        _QueuedDelivery(
                                            occurrence,
                                            delivery_id,
                                            uuid.uuid4().hex,
                                            replaces=run,
                                            held=True,
                                            schedule=retry["schedule"],
                                        ),
                                    )
                                )
                            elif _apply_merge_rule(
                                job,
                                decision,
                                str(row.get("error") or ""),
                                at,
                                str(row.get("summary") or ""),
                            ):
                                parked.append(job)
                        continue
                    note, status = CUT_DELIVERY_NOTE, ""  # "": a cancelled row
                    outcome = claim.get("outcome")
                    if _merge_landed(claim) and claim.get("quiet") is True:
                        # The merge landed and the run owed no row (a quiet run).
                        continue
                    if _merge_landed(claim) and isinstance(outcome, dict):
                        # The merge landed and the row did not: the merge stored how the run
                        # came out on its claim, so the row reads as the run did.
                        as_ran = _row_entry(
                            run, occurrence, str(outcome["note"]), at, str(outcome["status"])
                        )
                        as_ran.update(
                            {k: outcome[k] for k in ("started_at", "finished_at", "duration_ms")}
                        )
                        if outcome.get("idle") is True:
                            as_ran["idle"] = True
                        kept.append(as_ran)
                        continue
                    if _merge_landed(claim) and job.last_status in ("ok", "error"):
                        # The merge landed and the row did not: the job says how the run came
                        # out, so the row does too, and the merge already decided the job.
                        # shortcut: a run of the job that merged after this claim's decision
                        # (a manual run while a delivery was queued) would lend its outcome;
                        # stamp the run's token on the merge if that shows up.
                        status = "success" if job.last_status == "ok" else "failure"
                        note = str(
                            (job.last_error if status == "failure" else job.last_result) or ""
                        )
                    elif one_shot:
                        # A delete_after_run one-shot with no marker and no row: it was cut
                        # before it launched, or it ran and both its outcome and its merge
                        # were lost, and nothing here tells which. It is parked as the
                        # breaker parks a one-shot whose outcome it cannot know, so no
                        # start runs it again and the owner decides; a job already parked
                        # keeps its own pause and note.
                        note = unknown_outcome_note(job.id)
                        if not job.auto_paused:
                            park_fields(
                                job, last_run_ts=max(job.last_run_ts or 0.0, at), last_error=note
                            )
                            parked.append(job)
                    kept.append(_row_entry(run, at, note, at, status))
                job.delivery_claims = _capped(kept)
            if changed:
                try:
                    self._save()
                except BaseException:
                    for job, before in saved.values():
                        job.__dict__.update(before.__dict__)
                    raise
            for job in parked:
                job._audit_pause_change("auto_paused_cut_run")
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        logger.warning("Cron: cut delivered runs not settled yet", exc_info=True)
        return False, []
    self._settle_delivery_rows()
    return True, requeue


def _retry_unread_seeds(self: CronService) -> None:
    """Read again the timer history of each job whose seed did not read. WORKER-THREAD ONLY.

    The start settle's seed (:func:`_settle_cut_deliveries`) for each job still waiting:
    one that reads is seeded and saved and its deliveries are decided again; one that
    does not keeps answering retry. Never raises.
    """
    try:
        with self._file_lock():
            self._sync_for_write()
            if self._store_gone():
                return
            read: list[CronJob] = []
            seeded: list[CronJob] = []
            for job in self._jobs:
                if job.id not in self._seed_unread:
                    continue
                try:
                    started = self._history.last_started_sync(job.id, TRIGGER_SCHEDULED)
                except OSError:
                    continue
                read.append(job)
                if started and not (job.last_fired_occurrence or job.last_fired_schedule):
                    job.last_fired_occurrence = started
                    job.last_fired_schedule = schedule_identity(job)
                    seeded.append(job)
            if seeded:
                try:
                    self._save()
                except BaseException:
                    # Not saved: the jobs stay unseeded and keep answering retry, so a
                    # reload cannot drop a fire their deliveries were decided against.
                    for job in seeded:
                        job.last_fired_occurrence, job.last_fired_schedule = 0.0, ""
                    raise
            # Only once the fire is saved (or there was none to save) do they decide.
            self._seed_unread -= {j.id for j in read}
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        logger.debug("Cron: unread seeds wait for the next tick", exc_info=True)
    # A job gone from the store has nothing left to seed.
    self._seed_unread &= {j.id for j in self._jobs}


async def read_dispatch_mode(self: CronService) -> None:
    """Read ``cron.dispatch`` for this process. Loop-only.

    Read once, by ``start()`` before the service runs, so no timer tick of this process
    sees the class default: ``cron.dispatch`` takes effect at the next gateway start.
    """
    self._dispatch = await asyncio.to_thread(_read_dispatch)


async def open_deliveries(self: CronService) -> None:
    """Settle what the previous process left, then accept deliveries. Loop-only.

    A tick a write armed during ``start()`` may have run the pass already; a second one
    would read this process's own claims as the previous process's.
    """
    if not self._deliveries_ready:
        await self._settle_opening()
    # From here a tick may retry the pass: the breaker has run, so its hold is known,
    # and this pass has returned, so the two never overlap.
    self._deliveries_opened = True


async def _settle_opening(self: CronService) -> None:
    """One pass of the start-time settle; deliveries are accepted once a pass completes. Loop-only.

    Until then every delivery answers ``retry``, so one is never decided over a claim
    the previous process left unfiled. The timer retries the pass on each tick.
    """
    complete, requeue = await asyncio.to_thread(self._settle_cut_deliveries)
    for job_id, entry in requeue:
        self._delivery_queue.setdefault(job_id, entry)
    if complete:
        self._deliveries_ready = True


def _read_dispatch() -> str:
    """``cron.dispatch`` for this process's start; the gateway's own timer when unreadable."""
    try:
        return configured_dispatch()
    except Exception:
        logger.warning("Cron: cron.dispatch unreadable, using the timer", exc_info=True)
        return CRON_DISPATCH_TIMER
