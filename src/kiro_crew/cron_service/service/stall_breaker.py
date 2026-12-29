"""The loop-stall breaker: pause the job the previous gateway died running.

At start the service reads the last loop-stall dump's attribution
(:mod:`kiro_crew.stall_attribution`); when it names one cron job on the cron surface,
that job is paused before the timer can fire it again. Nothing here can fail the
service's start.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_breaker_deferred``.

Instance fields read: ``_dir``, ``_dumps_dir``, ``_history``, ``_jobs``, ``_load_failed``,
``_loop``, ``_path``, ``quarantined_store``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew import cron_inflight, stall_attribution
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_service.execution import interruption_note, starts_before_due
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.cron_service.store import CronStoreUnreadable

if TYPE_CHECKING:
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.model import CronJob

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


# ── Loop-stall breaker ──


def _apply_loop_stall_breaker(self: CronService) -> str | None:
    """Pause the job the previous gateway died running. WORKER-THREAD ONLY.

    The loop-stall watchdog hard-exits the gateway; the run in flight left an
    in-flight marker (:mod:`kiro_crew.cron_inflight`) and the dump names the
    PID. When the newest dump's wedged stack is a cron turn AND exactly one
    abandoned marker carries that PID, that job is the one whose input
    stalled the loop -- and left enabled it is due again as soon as the
    timer arms, which is the hourly crash loop a user reported. It is parked
    ``auto_paused`` with a ``last_error`` that says why and how to resume,
    audited like the failure-count auto-pause. Ambiguous evidence (several
    runs in flight, no marker, a non-cron surface) pauses nothing; the doctor
    prints the same attribution so the operator can decide.

    What the markers said is recorded (``cron_inflight.record_attribution``)
    BEFORE they are swept, because the doctor and the restart notification
    read the same evidence afterwards: an ambiguous verdict the breaker
    declined to act on must still reach the operator who can act on it. Each
    run other than the one the verdict blames is filed instead
    (:meth:`_file_cut_run`) before its marker goes: a candidate the verdict
    did not blame was cut all the same, and with no dump at all, or with a
    dump an earlier boot settled (and swept its own markers for), that is
    every run a marker names.

    A dump is CLAIMED, and its markers swept, only once the breaker has
    reached a verdict that survives a restart. A pause the store refused to
    persist leaves the job enabled and still due, so claiming it would let the
    next pass -- the one whose store is readable again -- skip the job and
    re-run the crash the breaker exists to stop. That later pass is the one
    that retries, so this one leaves both the claim and the evidence as they are.
    Returns the paused job id, or None.

    A pass stays pending (``_breaker_deferred``) until its marker sweep runs
    to its end. Every earlier exit keeps it pending: a store it could not
    lock, a pause the store did not persist, a record or claim not written,
    or any other fault. A marker the sweep keeps keeps it pending too while
    the store cannot be read or its job lacks the park that run's cut calls
    for (:func:`_cut_unsettled`; a run cut in its jitter wait calls for none).
    The first tick that reads the store runs the breaker again before its due
    scan (``_tick_scan_locked``).

    Every failure here is swallowed. This is a safety net that runs BEFORE
    the timer arms, so a fault in it must cost at most the net: letting one
    propagate would fail ``start()`` and leave the operator with no scheduler
    at all, which is strictly worse than the crash loop it is trying to stop.
    """
    # Cleared only by a marker sweep that runs to its end.
    self._breaker_deferred = True
    try:
        return self._loop_stall_breaker_verdict()
    except Exception:
        logger.warning("loop-stall breaker deferred after an unexpected failure", exc_info=True)
        return None


def _loop_stall_breaker_verdict(self: CronService) -> str | None:
    """The breaker's body. See :meth:`_apply_loop_stall_breaker`, which owns
    the promise that nothing in here can fail the cron service's start."""
    try:
        attribution = stall_attribution.attribute_latest_stall(self._dir, self._dumps_dir)
    except Exception:
        logger.debug("loop-stall attribution failed; breaker deferred", exc_info=True)
        return None
    paused: str | None = None
    # The run a verdict blames: a cron-surface stall with exactly one run in
    # flight. A host-wide pause ended the gateway whatever job was in flight, so
    # the job is not what the breaker exists to stop.
    blamed = (
        attribution.job
        if attribution is not None and attribution.is_cron and attribution.host_pause_secs is None
        else None
    )
    # Only a dump no earlier boot claimed gets a verdict: a claimed one's
    # evidence has been recorded, and re-pausing a job the operator resumed is
    # what the claim prevents.
    if attribution is not None and cron_inflight.read_claim(self._dir) != attribution.dump.name:
        recorded = True
        if attribution.candidates or attribution.unrelated_abandoned:
            recorded = cron_inflight.record_attribution(
                self._dir,
                attribution.dump.name,
                attribution.candidates,
                attribution.unrelated_abandoned,
            )
        if blamed is not None:
            settled, paused = self._pause_for_loop_stall(attribution)
            if not settled:
                return None
        # Touch markers only behind a written claim AND a readable record. With
        # the claim missing, the next boot would re-derive this verdict from the
        # retained markers (and the record), and the pause it reaches is
        # idempotent: the job's own ``last_error`` names the dump, which settles
        # it even after the operator has resumed the job. With the record
        # missing, the markers are the only copy of what the doctor has to show.
        if not (recorded and cron_inflight.write_claim(self._dir, attribution.dump.name)):
            return paused
    # The blamed run is the verdict's own: the verdict pauses its job, or finds
    # it paused or gone. Every other abandoned marker names a run the exit cut
    # with nothing recorded: a candidate the verdict did not blame (a chat or
    # channel stall, a host-wide pause, several runs in flight), or a run cut
    # short by an exit that left no dump of its own (a crash, a kill, a power
    # loss): a dump stays on disk long after its stall, so the newest one can be
    # days older than the exit that cut these. A run still in its jitter wait is
    # never a candidate either. Each such run is filed before its marker goes.
    # A kept marker keeps the pass pending while the store could not be read, or
    # while its job lacks the park that run's cut calls for (_cut_unsettled, the
    # tick's hold test too). A store moved aside on this boot reloads empty, so its
    # markers match no job and wait for the next boot; one gone since this process
    # read it keeps every marker too.
    pending = False
    # Newest start first: a pass parks a job for its newest cut, which settles the older ones.
    for marker in reversed(cron_inflight.abandoned_markers(self._dir)):
        if (blamed is not None and marker.path == blamed.path) or self._file_cut_run(marker):
            cron_inflight.remove_markers([marker])
        elif self._load_failed or any(
            j.id == marker.job_id and _cut_unsettled(j, marker) for j in self._jobs
        ):
            pending = True
    self._breaker_deferred = pending
    return paused


_ParkFields = tuple[bool, bool, "str | None", "float | None", "str | None", str]


def park_fields(job: CronJob, *, last_run_ts: float, last_error: str) -> _ParkFields:
    """Set *job*'s auto-pause fields in memory; returns the old ones for
    :func:`restore_park_fields`. The caller saves them under its store lock."""
    before: _ParkFields = (
        job.enabled,
        job.auto_paused,
        job.last_status,
        job.last_run_ts,
        job.last_error,
        job.last_error_kind,
    )
    job.enabled = False
    job.auto_paused = True
    job.last_status = "error"
    job.last_run_ts = last_run_ts
    job.last_error = last_error
    job.last_error_kind = ""
    return before


def restore_park_fields(job: CronJob, before: _ParkFields) -> None:
    (
        job.enabled,
        job.auto_paused,
        job.last_status,
        job.last_run_ts,
        job.last_error,
        job.last_error_kind,
    ) = before


def unknown_outcome_note(job_id: str) -> str:
    """The row and ``last_error`` of a one-shot parked because its run's outcome is unknown."""
    return (
        "Interrupted: a hard exit left this one-shot's outcome unknown. "
        "The job was paused instead of running automatically; resume with "
        f"`kirocrew cron resume {job_id}`."
    )


def _save_auto_pause(
    service: CronService,
    job: "CronJob",
    *,
    last_run_ts: float,
    last_error: str,
    audit_outcome: str,
    failure_message: str,
) -> bool:
    """Persist one auto-pause transition under the caller's store lock.

    A failed save restores the old in-memory fields, so the job is left as the
    store holds it and a later pass retries the pause from there.
    """
    before = park_fields(job, last_run_ts=last_run_ts, last_error=last_error)
    try:
        service._save()
    except (OSError, CronStoreUnreadable) as exc:
        # These are exactly the store-write failures `_save` exposes. Do not
        # fold a serialization bug or BaseException into an unwritable store.
        restore_park_fields(job, before)
        logger.warning("%s: %s", failure_message, exc)
        return False
    if not before[1]:
        job._audit_pause_change(audit_outcome)
    return True


def _pause_for_loop_stall(
    self: CronService, attribution: "stall_attribution.StallAttribution"
) -> tuple[bool, str | None]:
    """``(settled, paused job id)`` for the job *attribution* names.

    *settled* is False ONLY when the verdict could not be recorded -- an
    unreadable or unwritable store, or one gone since this process read it --
    which is the one case a later pass must retry. A job that is already
    paused, or gone from the store, is settled with nothing paused: there is
    no action left for any boot to take.
    """
    marker = attribution.job
    if marker is None:  # pragma: no cover - the caller checks
        return (True, None)
    with self._file_lock():
        self._sync()
        if self._load_failed or (self._jobs and not self._path.exists()):
            logger.warning("loop-stall auto-pause deferred: cron store not readable")
            return (False, None)
        job = next((j for j in self._jobs if j.id == marker.job_id), None)
        if job is None or job.auto_paused or job.user_paused:
            return (True, None)
        if job.last_error and attribution.dump.name in job.last_error:
            # Paused for THIS dump on an earlier boot and since resumed by
            # the operator (resume keeps ``last_error``): the verdict was
            # recorded in the store itself, so a lost claim file cannot
            # turn a resume into a second pause.
            return (True, None)
        last_error = (
            "Paused: the gateway was terminated by the loop-stall watchdog while this "
            f"job was running (crash dump {attribution.dump.name}). Inspect the command "
            "the run was about to execute, then resume with "
            f"`kirocrew cron resume {job.id}`."
        )
        if not _save_auto_pause(
            self,
            job,
            last_run_ts=marker.started_at,
            last_error=last_error,
            audit_outcome="auto_paused_loop_stall",
            failure_message="loop-stall auto-pause not persisted",
        ):
            return (False, None)
    logger.error(
        "Cron job '%s' (%s) auto-paused: the previous gateway was hard-exited by the "
        "loop-stall watchdog while running it (%s). Resume with `kirocrew cron resume %s` "
        "once the cause is fixed.",
        job.name,
        job.id,
        attribution.dump.name,
        job.id,
    )
    return (True, job.id)


def _consumed_one_shot(
    marker: cron_inflight.RunningMarker, notice: cron_inflight.CutRunNotice
) -> CronJob:
    """The fields of a consumed one-shot its cut run's row and notice read."""
    from kiro_crew.cron_service.model import CronJob, CronSchedule

    return CronJob(
        id=marker.job_id,
        name=marker.name,
        message="",
        schedule=CronSchedule(kind="at"),
        enabled=False,
        delete_after_run=True,
        silent=notice.silent,
        channel=notice.channel or None,
        channel_type=notice.channel_type,
        target_id=notice.target_id,
        session_key=notice.session_key,
        created_by=notice.created_by,
    )


def _parked_for_run(job: CronJob, marker: cron_inflight.RunningMarker) -> bool:
    """Whether *job* holds a park that settles the cut run *marker* names.

    A park stamps the cut run's start as ``last_run_ts`` with ``last_status``
    "error", and a resume keeps both, so a park for a cut settles that cut and
    every earlier cut of the job. A later run's marker starts later, so its cut
    is parked again.
    """
    return job.last_status == "error" and (job.last_run_ts or 0.0) >= marker.started_at


def _parks_cut(job: CronJob, marker: cron_inflight.RunningMarker) -> bool:
    """Whether a cut of the run *marker* names parks *job*: a dispatched run, not
    one still in its jitter wait, of a ``delete_after_run`` one-shot whose time had come."""
    return (
        job.schedule.kind == "at"
        and job.delete_after_run
        and marker.phase != cron_inflight.JITTER_PHASE
        and not starts_before_due(job.schedule, marker.trigger, marker.started_at)
    )


def _cut_unsettled(job: CronJob, marker: cron_inflight.RunningMarker) -> bool:
    """Whether *job* still lacks the park the cut run *marker* names calls for.

    The one test that both keeps a breaker pass pending and holds *job* out of a
    pending tick's due scan: a jitter-phase cut calls for no park, a parked or
    resumed job holds its park, and a failed park keeps the job held for a retry.
    """
    return _parks_cut(job, marker) and not _parked_for_run(job, marker)


def _file_cut_run(self: CronService, marker: cron_inflight.RunningMarker) -> bool:
    """File the run *marker* names, which a hard exit cut short. WORKER-THREAD ONLY.

    As ``stop()`` files a run it cut (``close_run``): an ``every`` job's
    ``last_run_ts`` moves forward to the run's start, so it waits for its next
    slot, then a ``cancelled`` history row and the interrupt notice, which
    honours ``silent``. The gateway died at a time nothing recorded, so the
    row ends where it began. The row carries the marker's run token, as every
    row a run writes does, so a run that already has its row is never filed
    twice. True once the marker can go; False keeps it as evidence for a
    later pass when the store or history cannot be read or written, or the
    store is gone since this process read it.

    A token-bearing marker is looked up in history before a non-jitter
    ``delete_after_run`` one-shot is parked. An already-filed run leaves the
    job unchanged. If history is unreadable, the one-shot is still parked and
    the marker stays; a token-less marker is parked directly. A running marker
    proves only that dispatch began, not that a queued command or script
    reached its worker, so deleting would lose a run that may never have
    started. The persisted pause prevents an automatic retry while preserving
    the job for inspection and an explicit resume. If the save fails, the job
    is left as the store holds it and the marker stays; the unparked one-shot
    keeps the pass pending (:func:`_cut_unsettled`), so the timer keeps it out
    of its due scan and retries the park on its next tick. A jitter-phase
    marker ran nothing, so that one-shot stays enabled and due.

    A job gone from the store was removed, and its history with it, so there is
    nothing to file, unless a token-bearing marker carries a
    :class:`~kiro_crew.cron_inflight.CutRunNotice`: then a run ``stop()`` cut
    had its one-shot consumed by its own merge and its process ended before the
    row, and the row and the notice are filed from the marker, once.
    """
    run = marker.run_token
    note = interruption_note(dispatched=marker.phase != cron_inflight.JITTER_PHASE)
    with self._file_lock():
        self._sync()
        # A store moved aside on this boot reloads empty: its jobs only look removed.
        # One gone since this process read it keeps its jobs cached; they are not the store.
        if (
            self._load_failed
            or self.quarantined_store is not None
            or (self._jobs and not self._path.exists())
        ):
            return False
        if run is not None and marker.outcome is not None:
            # A run that ended, whose own row may not have landed: it was not
            # interrupted, so its row is filed as it came out, and nothing is told.
            outcome = marker.outcome
            listed = next((j for j in self._jobs if j.id == marker.job_id), None)
            if (
                listed is not None
                and not listed.removal_held
                and outcome.schedule in ("", schedule_identity(listed))
            ):
                # The marker is written before the merge, so an exit before the merge
                # landed leaves the one-shot in the store: it would run again, now or
                # once resumed. The consume the merge owed is held here, in this write
                # (``removal_held``, and its pause; an owner's own pause stays in
                # ``user_pause_requested`` for a lift), and the first drain finishes it.
                # Only while the job has the schedule its run fired for: one moved since
                # is kept, as the merge keeps it, and runs at its new time. The merge
                # consumes by the run's own ``delete_after_run``, so the job's is not
                # asked here either. Only a
                # consume is owed: a run its merge would keep (failed, held, never
                # started) writes no outcome marker. A write that does not land keeps
                # the marker, which holds the job out of the due scan.
                before_hold = (listed.enabled, listed.user_paused, listed.removal_held)
                before_claims = listed.delivery_claims
                listed.enabled, listed.user_paused = False, True
                listed.removal_held = schedule_identity(listed)
                # The run's own claim goes in the same write: the marker files its row,
                # and an unsettled claim would hold the removal (``_run_unsettled``).
                listed.delivery_claims = [c for c in before_claims if c.get("run") != run]
                try:
                    self._save()
                except (OSError, CronStoreUnreadable) as exc:
                    listed.enabled, listed.user_paused, listed.removal_held = before_hold
                    listed.delivery_claims = before_claims
                    logger.warning("ended cron one-shot not held: %s", exc)
                    return False
            ended = CronRunRecord(
                run_id=run,
                job_id=marker.job_id,
                job_name=marker.name,
                trigger=outcome.trigger or marker.trigger,
                started_at=marker.started_at,
                finished_at=outcome.finished_at or marker.started_at,
                # The marker's start is the run's own, so its row says how long it ran.
                duration_ms=int(max(0.0, (outcome.finished_at or 0.0) - marker.started_at) * 1000),
                status=outcome.status,
                summary=outcome.summary,
                error="" if outcome.status == "success" else outcome.summary,
            )
            # History off files nothing, and nothing waits on the row: the marker goes.
            return self._history.file_run_sync(ended) or not self._history.enabled
        job = next((j for j in self._jobs if j.id == marker.job_id), None)
        consumed = job is None
        if job is None:
            if run is None or marker.notice is None:
                # Nothing to file into: a removed job's history went with it.
                return True
            # A one-shot the cut run's own merge consumed before its row landed:
            # the marker carries what the row and the notice read from the job.
            job = _consumed_one_shot(marker, marker.notice)
            note = interruption_note(dispatched=marker.notice.dispatched)
        parks_one_shot = not consumed and _parks_cut(job, marker)
        history_error: OSError | None = None
        if run is not None:
            try:
                # Filed already, the index completed from its row if an append
                # reached only the job file.
                if self._history.filed_sync(job.id, run):
                    return True
            except OSError as exc:
                history_error = exc
        park_failed = False
        if parks_one_shot:
            note = unknown_outcome_note(job.id)
            # One park per run, so a pass that retries a kept marker leaves an
            # operator's resume standing while a later run's cut is parked again.
            park_failed = (
                not _parked_for_run(job, marker)
                and (not job.auto_paused or job.enabled)
                and not _save_auto_pause(
                    self,
                    job,
                    last_run_ts=marker.started_at,
                    last_error=note,
                    audit_outcome="auto_paused_cut_run",
                    failure_message="cut cron one-shot not parked",
                )
            )
        if history_error is not None:
            logger.warning("cut cron run not filed: %s", history_error)
            return False
        if park_failed:
            return False
        previous = (job.last_run_ts, job.last_fired_occurrence, job.last_fired_schedule)
        changed = False
        if job.schedule.kind == "every" and (job.last_run_ts or 0.0) < marker.started_at:
            job.last_run_ts = marker.started_at
            changed = True
        if not consumed and marker.fired_occurrence > job.last_fired_occurrence:
            # The occurrence the cut run fired for: no merge recorded it, and a delivery
            # of it after a switch to a cloud scheduler must read as decided.
            job.last_fired_occurrence = marker.fired_occurrence
            job.last_fired_schedule = marker.fired_schedule
            changed = True
        if changed:
            try:
                self._save()
            except (OSError, CronStoreUnreadable) as exc:
                # The pair ``_save`` raises for a store it could not write
                # (see ``_save_auto_pause``).
                job.last_run_ts, job.last_fired_occurrence, job.last_fired_schedule = previous
                logger.warning("cut cron run not filed: %s", exc)
                return False
    record = CronRunRecord(
        job_id=job.id,
        job_name=job.name,
        started_at=marker.started_at,
        finished_at=marker.started_at,
        status="cancelled",
        summary=note,
        error=note,
        trigger=marker.trigger,
    )
    if run is not None:
        record.run_id = run
    if not self._history.append_sync(record):
        return False
    if self._loop is not None:
        self._loop.call_soon_threadsafe(self._alert_interrupt, job, note)
    return True
