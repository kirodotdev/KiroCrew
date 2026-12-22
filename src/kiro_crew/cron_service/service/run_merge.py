"""Land a finished run's result in the cron store.

The merge reloads the store under the lock and copies the run's record onto the
stored job; a record the merge could not save is held and re-applied across
reloads until a save persists it, and a terminal state (timeout, reap, cancel) is
merged with the reason it could not park a one-shot.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_held_run_records``, ``_held_settlements``.

Instance fields read: ``_dir``, ``_held_run_records_guard``, ``_jobs``, ``_load_failed``,
``_path``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING

from kiro_crew.cron_service.auto_vouch import carry_unchecked
from kiro_crew.cron_service.execution import (
    apply_run_record,
    one_shot_consume_owed,
    pause_at_current_limit,
    pause_changed_since_start,
)
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.cron_service.settlement import (
    TerminalSettlementPending,
    apply_settlement_record,
    audit_landed_pause,
    freeze_terminal_record,
    newer_run_owns,
    pause_at_stored_limit,
)
from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable, _read_job_records
from kiro_crew.cron_service.store_location import CronStoreMigrationError
from kiro_crew.process_identity import failure_name

if TYPE_CHECKING:
    from kiro_crew.cron import CronService

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


def _hold_run_record(
    self: CronService, job: CronJob, record: CronJob, *, settlement: bool = False
) -> None:
    """Keep a completed run's record until a save under the lock persists it.

    Loop-side; the finalizer calls it before the result merge, which may
    raise :class:`CronStoreBusy` and leave the record only in memory. A
    reload would then swap in a disk copy that never got the run (an
    ``every`` job due early, a fired one-shot enabled again), so every
    reload re-applies held records (:meth:`_reapply_held_run_records`) and
    the next locked save (merge, timer tick, :meth:`stop`) persists and
    releases them.

    Cancel and reap release the claim before their terminal save returns,
    so an older failure can arrive after a newer run is held; the
    generation fence keeps the newer record. ``job`` is the object the run
    wrote on. The record is applied now to the job listed under its id
    (``job`` or a reloaded disk copy), so a timer tick the lock refuses
    does not find it due and run it again.

    Registration comes first, and lookup and apply share the guard a
    reload's re-apply uses (``_load`` swaps the list before re-applying),
    so the two applies to a job never interleave.

    ``settlement`` marks a scheduled cancel or reap's terminal record
    (:meth:`_merge_terminal_state_with_retry`), applied by
    :func:`apply_settlement_record` at its own generation too: a save can
    carry the generation before the park reaches the store, and the reload
    after it must still find the job parked.
    """
    with self._held_run_records_guard:
        held = self._held_run_records.get(record.id)
        if held is not None and held.run_generation > record.run_generation:
            return
        self._held_run_records[record.id] = record
        if settlement:
            self._held_settlements[record.id] = record
        else:
            self._held_settlements.pop(record.id, None)
        listed = next((j for j in self._jobs if j.id == record.id), None)
        if listed is not None:
            self._apply_held_run_record(
                listed,
                record,
                settlement=settlement,
                newer_run=newer_run_owns(self._claims.get(record.id), listed, record),
            )


def _apply_held_run_record(
    target: CronJob, record: CronJob, *, settlement: bool, newer_run: bool = False
) -> None:
    """Apply a held record to ``target``; a schedule edited since keeps its pause state.

    A ``settlement`` record follows :func:`apply_settlement_record`. Any other
    applies only to an older generation, through :func:`_apply_to_current_schedule`.
    """
    if settlement:
        apply_settlement_record(target, record, newer_run=newer_run)
        return
    if target.run_generation >= record.run_generation:
        return
    _apply_to_current_schedule(target, record)


def _apply_to_current_schedule(target: CronJob, record: CronJob) -> None:
    """``apply_run_record``, except that a schedule edited since the fire keeps its pause state.

    The fired one-shot's park is the old schedule's, so a ``target`` another writer
    made recurring takes the run's result and generation but not the park. The
    stored limit decides the pause a failed run causes (:func:`pause_at_current_limit`).
    A run that lifts ``target``'s auto-pause re-enables it unless a person paused
    it, as a reload derives ``enabled`` (``store._record_is_enabled``).

    No notice is sent here, nor anywhere in the merge: the auto-pause notice
    fires on the stored pause's rising edge, at the save itself
    (``store_sync._save``), so a provisional apply, a reload swap, or the
    flush/merge race cannot lose or double it.
    """
    enabled, user_paused, auto_paused = target.enabled, target.user_paused, target.auto_paused
    apply_run_record(target, record)
    if target.schedule != record.schedule:
        target.user_paused = user_paused
        target.enabled = enabled and not target.auto_paused
    if auto_paused and not target.auto_paused and not target.user_paused:
        target.enabled = True
    # After the restore, so a pause the stored limit lifts re-enables the job.
    pause_at_current_limit(target, record)


def _release_held_run_record(self: CronService, record: CronJob) -> None:
    """Drop ``record`` after a save persisted it, unless a newer one is held."""
    with self._held_run_records_guard:
        if self._held_run_records.get(record.id) is record:
            del self._held_run_records[record.id]
        if self._held_settlements.get(record.id) is record:
            del self._held_settlements[record.id]


def _reapply_held_run_records(self: CronService) -> None:
    """Apply held run records to the job list. Under the store lock.

    Same fence as :meth:`_merge_job_result`: a record applies only to a job
    whose generation is older, so it never overwrites a newer run another
    writer stored, nor a job that already carries it. A settlement also
    re-applies its pause at its own generation (:func:`apply_settlement_record`).
    The lookup and the
    applies run under the guard, as the hold's do (:meth:`_hold_run_record`).
    """
    with self._held_run_records_guard:
        self._apply_held_run_records_to(self._jobs)


def _apply_held_run_records_to(self: CronService, jobs: list[CronJob]) -> None:
    """Apply every held run record to its job in ``jobs``. The caller holds the guard."""
    by_id = {j.id: j for j in jobs}
    for record in self._held_run_records.values():
        target = by_id.get(record.id)
        if target is not None:
            self._apply_held_run_record(
                target,
                record,
                settlement=self._held_settlements.get(record.id) is record,
                newer_run=newer_run_owns(self._claims.get(record.id), target, record),
            )


def _save_held_run_records_locked(self: CronService) -> None:
    """Persist and release the held run records. MUST hold the store lock, after ``_sync``.

    A job whose generation equals its record's was given the record, but a
    run that started since resets its status in place (``_execute``) without
    a new generation. So the save writes a copy of such a job with the record
    applied, and the running job itself is left as it is. The copy keeps the
    live job's pause state and failure count: the job already carries the
    record's values for them, so a difference is a user edit made since the
    hold (a re-enable, a resume), and the edit wins. A run claimed since owns
    them too, so a settlement's count and pause do not land over that run's
    (:func:`newer_run_owns`, decided on the live job). A settlement's park
    lands on the copy (:func:`apply_settlement_record` with ``land_park``),
    and once the save returns the listed job takes it and the auto-pause its
    failure caused is audited (:func:`audit_landed_pause`).
    """
    with self._held_run_records_guard:
        held = list(self._held_run_records.values())
    if not held or self._load_failed:
        return
    self._reapply_held_run_records()
    by_id = {record.id: record for record in held}
    with self._held_run_records_guard:
        settlements = {r.id for r in held if self._held_settlements.get(r.id) is r}
    jobs: list[CronJob] = []
    landed: list[tuple[CronJob, CronJob, CronJob]] = []
    for job in self._jobs:
        record = by_id.get(job.id)
        if record is not None and job.run_generation == record.run_generation:
            live = job
            job = copy.copy(job)
            carry_unchecked(self._dir, live, job)  # unchecked while its job is (auto_vouch)
            apply_run_record(job, record)
            job.enabled = live.enabled
            job.user_paused = live.user_paused
            job.auto_paused = live.auto_paused
            job.consecutive_failures = live.consecutive_failures
            if job.id in settlements:
                # Decided on the live job: the copy is never the object a run executes on.
                newer_run = newer_run_owns(self._claims.get(job.id), live, record)
                apply_settlement_record(job, record, land_park=True, newer_run=newer_run)
                landed.append((live, job, record))
        jobs.append(job)
    self._save(jobs)
    for _live, saved, record in landed:
        audit_landed_pause(saved, record)
    with self._held_run_records_guard:
        for live, saved, _record in landed:
            # The park is on disk now. Unless a newer run or pause reached the
            # listed job meanwhile, it takes the park, so a later save of the
            # list writes it again.
            if (live.run_generation, live.user_pause_generation) == (
                saved.run_generation,
                saved.user_pause_generation,
            ):
                live.enabled, live.user_paused = saved.enabled, saved.user_paused
    for record in held:
        self._release_held_run_record(record)


def _flush_held_run_records(self: CronService, settling: frozenset[str] = frozenset()) -> None:
    """Persist held run records and deferred removals for :meth:`stop`. WORKER-THREAD ONLY.

    The tick's locked work (:meth:`_tick_scan_locked`), which a cancelled timer skips.
    Best-effort: a store still contended or unwritable leaves them unsaved.
    """
    drained: list[str] = []
    try:
        with self._file_lock():
            self._sync()
            drained = self._drain_pending_removals_locked(settling)
            self._save_held_run_records_locked()
    except (CronStoreBusy, OSError, CronStoreMigrationError) as exc:
        logger.warning("Cron: held run records not saved at stop: %s", exc)
    # Post-lock, as the tick's audit is (see audit_one_shot_removal).
    for jid in drained:
        self.audit_one_shot_removal(jid, "cron_deferred_drain")


def _merge_job_result(self: CronService, job: CronJob) -> None:
    """Merge a single job's runtime state back to disk.

    Enters the bounded sync :meth:`_file_lock` (spins with ``time.sleep``)
    and may raise :class:`CronStoreBusy`. MUST NOT run on the gateway event
    loop: :meth:`_run_job_isolated` offloads it via ``asyncio.to_thread``.
    Sync/CLI contexts with no running loop may call it directly.

    Fenced by ``run_generation`` (see :class:`CronJob`), compared under the
    lock after ``_sync()``: the finalizer runs this after releasing its
    claim, so a replacement run can merge first, and an older record must
    not revert status, error, result and failure count. ONLY the field
    copies are fenced: the one-shot consume below is still owed by this
    run. The finalizer queued it before the release (``defer_removal``), so
    a tick that takes the lock first removes the job instead of firing it,
    and the consume tolerates the row being gone.
    """
    with self._file_lock():
        self._sync()
        by_id = {j.id: j for j in self._jobs}
        if job.id in by_id and job.run_generation < by_id[job.id].run_generation:
            logger.debug(
                "Cron: not applying the record of an older run of '%s' (generation %d);"
                " the store already holds generation %d",
                job.name,
                job.run_generation,
                by_id[job.id].run_generation,
            )
        elif job.id in by_id:
            _apply_to_current_schedule(by_id[job.id], job)
        # The rule (one_shot_consume_owed) keeps a denied, never-started or
        # failed run's one-shot, and a row another writer gave a new schedule.
        #   delete_owed      -- is a consume owed by this path at all?
        #   removed_one_shot -- did this path remove a PRESENT job (audit)?
        # Kept apart because `_load` degrades an unreadable store to an empty
        # list without raising, so presence says nothing about what is owed.
        delete_owed = one_shot_consume_owed(job, by_id.get(job.id))
        removed_one_shot = False
        restore: list[tuple[CronJob, str, str]] = []
        consumed_row = False
        if delete_owed:
            # Presence check keeps the audit honest: a Done-script one-shot
            # already removed by the gateway path leaves nothing to delete
            # here, and that path owns the audit record.
            removed_one_shot = job.id in by_id
            # BACKGROUND writer: a failed epoch bump must not crash the run
            # path; the delete is skipped and the deferred drain retries it,
            # never deleting a still-live grant record. Same two-layer guard
            # as `defer_removal`: a persisted pause (`user_paused`, which
            # `enabled` is re-derived from) stops every tick re-firing the
            # already-run job, and the queue entry makes a later pass retry.
            # A history row a delivered schedule's claim owes (one decided while
            # this run was in flight) is held the same way: the delete would take
            # the only copy of it with the job.
            # So is a delivered run whose outcome marker did not land (``removal_held``
            # on its record): its claim is then the run's only record.
            held = bool(job.removal_held) or (
                job.id in by_id and self._file_owed_rows_locked(by_id[job.id])
            )
            if not held:
                try:
                    self._bump_grant_epochs_for({job.id})
                except (OSError, ValueError):
                    held = True
                    logger.warning(
                        "One-shot delete held for %s: grant-epoch bump failed",
                        job.id,
                        exc_info=True,
                    )
            if held:
                removed_one_shot = False
                if job.id in by_id:
                    by_id[job.id].enabled = False
                    by_id[job.id].user_paused = True
                    # Recorded on the job, so a restart's drain still finishes the
                    # consume, and an edit to another schedule lifts this pause.
                    by_id[job.id].removal_held = schedule_identity(by_id[job.id])
                    if job.delivery_outcome is not None:
                        # The run's claim becomes the row it owes, with how the run
                        # came out, so a row filed after an exit does not read "Not run".
                        by_id[job.id].delivery_claims = [
                            (
                                job.delivery_outcome
                                if c.get("run") == job.delivery_run and "note" not in c
                                else c
                            )
                            for c in by_id[job.id].delivery_claims
                        ]
                self.defer_removal(job.id, job.schedule)
            else:
                # Consuming the one-shot retires its principal cron:<job id>,
                # so a child that job created is released in the SAME save --
                # the fifth removal core alongside the four locked cores.
                # _remove_job_rows filters the row out before releasing so
                # the job cannot release itself; rolled back below if the
                # save fails.
                restore = self._remove_job_rows({job.id})
                consumed_row = True
        # BACKGROUND writer: a job has already run, so an unreadable store
        # must not surface as a job-runner crash. The run result is lost,
        # which is strictly better than clobbering the store.
        try:
            self._save()
        except BaseException as exc:
            # EVERY save failure rolls back the child release, not just
            # CronStoreUnreadable: the release lives in memory only until the
            # save lands it, so a bare OSError (ENOSPC/EROFS/EIO out of
            # atomic_write) that left the cleared owners in place while disk
            # still named the old owner would let the next successful save
            # persist a release nothing asked for, from a consume that never
            # reached disk.
            if consumed_row:
                for child, previous_owner, previous_origin in restore:
                    child.session_key, child.released_app_origin = previous_owner, previous_origin
                # The consumed row is still filtered out of self._jobs and
                # only a reload can put it back, so drop the fingerprint to
                # force one -- otherwise the next _save skips the reload and
                # persists the removal this path was told had failed,
                # completing the parent's removal while its children keep the
                # ownership just rolled back.
                self._reset_fingerprint()
            # Queue the consume for EVERY save failure, not just the
            # store-unreadable one: the fingerprint reset above forces a
            # reload, and the save never landed, so the disk copy is still
            # enabled. Without a queue entry the reloaded one-shot comes back
            # enabled and runs a second time on the next tick. A run's finalizer
            # queued it before its release; this queues it for a direct call of
            # the merge, as its tests make. Keyed on delete_owed, NOT presence:
            # an absent id proves nothing about whether the delete is owed, and
            # the drain intersects the queue with what is present and drops the rest.
            if delete_owed:
                self.defer_removal(job.id, job.schedule)
            if isinstance(exc, CronStoreUnreadable):
                # Return WITHOUT auditing: the emit below records only a SAVED
                # removal, and nothing was saved. Auditing here would file a
                # removal record for a delete that never reached disk. The
                # drain retries the queued consume once the store is readable.
                logger.warning("Cron job result not persisted: %s", exc)
                return
            # Anything else is a real write fault, not the tolerated
            # store-unreadable case: surface it rather than reporting a quiet
            # no-op after the disk refused the write.
            raise
        self._release_held_run_record(job)
    if removed_one_shot:
        # The delete_after_run consume is an automated removal with no
        # handler-level caller, so the emit lives with the removal.
        # AFTER the lock: only a saved removal is recorded, and
        # the sel call never extends the store-lock hold.
        self.audit_one_shot_removal(job.id, "cron_run_complete")


async def _merge_terminal_state_with_retry(
    self: CronService,
    job: CronJob,
    job_id: str,
    *,
    scheduled: bool,
    last_status: str,
    last_error: str,
    last_run_ts: float,
    run_generation: int,
    result_produced: bool = False,
    count_failure: bool = False,
    park_one_shot: bool = False,
    auto_paused_at_start: bool | None = None,
    dispatched: bool = False,
    ran: CronJob | None = None,
) -> str | None:
    """Try one terminal write and give a scheduled failure to the next tick.

    ``ran`` is the object the run executed on (the claim's job), the one
    that still carries the runtime-only denied and never-started flags.

    A scheduled record is held as a settlement before the first await, not
    after a write fails: cancel and reap have released the claim, so a timer
    tick can take the store lock before this merge does, and a reload of a
    store another writer changed keeps only what a held record re-applies.
    The hold comes off once the merge returns, which it does only after a
    save under the lock or when the store leaves nothing to settle (a newer
    run, a removed job). A manual call freezes nothing: its one attempt writes
    the call's own fields onto the synced copy.
    """
    terminal_record: CronJob | None = None
    if scheduled:
        terminal_record = freeze_terminal_record(
            job,
            ran=ran,
            last_status=last_status,
            last_error=last_error,
            last_run_ts=last_run_ts,
            run_generation=run_generation,
            result_produced=result_produced,
            # The held record carries the failure count; the synced job's stored limit
            # decides the auto-pause it causes, audited by the save that lands it.
            count_failure=count_failure,
            park_one_shot=park_one_shot,
            auto_paused_at_start=auto_paused_at_start,
            dispatched=dispatched,
        )
        self._hold_run_record(job, terminal_record, settlement=True)
    try:
        answer = await asyncio.to_thread(
            self._merge_terminal_state_locked,
            job_id,
            last_status=last_status,
            last_error=last_error,
            last_run_ts=last_run_ts,
            run_generation=run_generation,
            result_produced=result_produced,
            count_failure=count_failure,
            park_one_shot=park_one_shot,
            auto_paused_at_start=auto_paused_at_start,
            dispatched=dispatched,
            retry_failed_save=scheduled,
            terminal_record=terminal_record,
        )
    except TerminalSettlementPending as exc:
        failure = exc.reason or "terminal settlement remains pending"
    except (CronStoreBusy, CronStoreMigrationError) as exc:
        if not scheduled:
            raise
        failure = failure_name(exc)
    else:
        if terminal_record is not None:
            self._release_held_run_record(terminal_record)
        return answer
    # Only a scheduled record reaches here, and it is already held. It is not held
    # again: a tick whose save landed it meanwhile has released it, and a newer run
    # held in its place decides whether the job runs again.
    logger.warning(
        "Cron terminal state for %s remains pending for the store tick: %s",
        job_id,
        failure,
    )
    return failure


def _merge_terminal_state_locked(
    self: CronService,
    job_id: str,
    *,
    last_status: str,
    last_error: str,
    last_run_ts: float,
    run_generation: int,
    result_produced: bool = False,
    count_failure: bool = False,
    park_one_shot: bool = False,
    auto_paused_at_start: bool | None = None,
    dispatched: bool = False,
    retry_failed_save: bool = False,
    terminal_record: CronJob | None = None,
) -> str | None:
    """Persist a job's terminal runtime state under the store lock.

    Used by the reaper timeout (:meth:`_force_reap`) and user cancel
    (:meth:`cancel`). A bare unlocked ``self._save()`` on the event loop
    would race a concurrent ``add_job_async``/``update_job_async`` worker
    between its ``_sync`` and ``_save`` and drop that job from
    ``crons.json``.

    WORKER-THREAD ONLY. Like :meth:`_merge_job_result`, the whole
    read-modify-write is one :meth:`_file_lock` transaction (may raise
    :class:`CronStoreBusy`): ``_sync()`` first, apply the terminal fields
    to the disk copy, ``_save()``. Loop-side callers offload it via
    ``asyncio.to_thread``. A missing id is a no-op.

    Fenced by ``run_generation`` (the number the caller drew for this run):
    a record older than the store's is skipped (debug log, nothing saved),
    since both callers release the claim first and a run accepted in that
    gap may already have merged its success. Skipping loses nothing: this
    writes only the three status fields (plus clearing a command/script
    job's result, the failure count when ``count_failure`` and the park
    when ``park_one_shot``). A scheduled caller sets ``retry_failed_save``
    so a failed or unreadable write leaves the record with the held-record
    owner, retried once per store tick, not in an await loop.

    Returns None only once a ``_save()`` holding this record (and the park,
    if asked) has returned. Every other path returns why it was not saved,
    so a caller never reports a park the store did not take: job missing
    (removed, or an unreadable store loaded empty), a newer run's record, a
    disk copy that is not a one-shot, for a scheduled caller a pause or
    resume ordered after the freeze (``_PARK_NEWER_CHOICE``: the save keeps
    that choice), or an unreadable store refusing the save (logged, not
    raised). ``CronStoreBusy`` and other write errors raise, after a failed
    save took the park back off the disk copy; a scheduled failed write is
    held for a later save. A park request leaves the job as a reload would
    show it: at a newer run's record, or a disk copy that is not a one-shot,
    the provisional hold comes off, and a failed save restores it only onto
    a one-shot. The caller words every end from that job
    (:func:`_cancelled_park_report`).
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    with self._file_lock():
        self._sync()
        if retry_failed_save and self._load_failed:
            raise TerminalSettlementPending(
                f"terminal state for {job_id} cannot establish store authority",
                reason="the cron store could not be read",
            )
        by_id = {j.id: j for j in self._jobs}
        target = by_id.get(job_id)
        if target is None:
            if self._load_failed:
                return "the cron store could not be read"
            return seams._PARK_JOB_REMOVED
        if run_generation < target.run_generation:
            logger.debug(
                "Cron: not applying the terminal record of an older run of '%s'"
                " (generation %d); the store already holds generation %d",
                target.name,
                run_generation,
                target.run_generation,
            )
            if park_one_shot:
                # The newer record decides whether the job runs again, so the
                # caller's provisional hold comes off as a reload derives it.
                target.enabled = not (target.user_paused or target.auto_paused)
            return seams._PARK_NEWER_RUN
        # Only a scheduled caller has a frozen record. A manual cancel or reap
        # writes the call's own fields onto the synced copy.
        if not retry_failed_save:
            terminal_record = None
        elif terminal_record is None:
            terminal_record = freeze_terminal_record(
                target,
                ran=None,
                last_status=last_status,
                last_error=last_error,
                last_run_ts=last_run_ts,
                run_generation=run_generation,
                result_produced=result_produced,
                count_failure=count_failure,
                park_one_shot=park_one_shot,
                auto_paused_at_start=auto_paused_at_start,
                dispatched=dispatched,
            )
        # A one-shot whose run was cancelled or reaped is parked. Apply only
        # terminal runtime fields to the freshly synced target. Configuration
        # remains the store's, and a pause state changed since the run started
        # survives through ``pause_changed_since_start``.
        # Only a scheduled caller's frozen record yields to a pause or resume
        # ordered after the freeze. A manual cancel or reap keeps its single
        # immediate attempt and parks as it always has.
        newer_pause = (
            terminal_record is not None
            and target.user_pause_generation > terminal_record.user_pause_generation
        )
        parking = park_one_shot and target.schedule.kind == "at" and not newer_pause
        if park_one_shot and not parking:
            # Recurring in the store, or resumed or paused since the freeze:
            # the caller's provisional hold comes off as a reload derives it,
            # before the snapshot below, so a failed save does not put it back.
            target.enabled = not (target.user_paused or target.auto_paused)
        counted = (target.enabled, target.auto_paused, target.consecutive_failures)
        paused_before = target.user_paused
        target.run_generation = run_generation
        target.last_status = last_status
        target.last_error = last_error
        target.last_error_kind = ""
        target.last_run_ts = last_run_ts
        if parking:
            target.enabled = False
            target.user_paused = True
        if terminal_record is not None:
            # A run claimed after the record owns the listed job's pause and count.
            if not newer_pause and not newer_run_owns(
                self._claims.get(job_id), target, terminal_record
            ):
                if not pause_changed_since_start(target, terminal_record.auto_paused_at_start):
                    target.auto_paused = terminal_record.auto_paused
                    target.consecutive_failures = terminal_record.consecutive_failures
                    pause_at_stored_limit(target, terminal_record)
                elif terminal_record.auto_paused_at_start is False:
                    # The run's own pause, decided at its start limit: the stored limit decides it.
                    pause_at_stored_limit(target, terminal_record)
                if target.auto_paused and not target.user_paused:
                    target.enabled = False
        elif count_failure and not pause_changed_since_start(target, auto_paused_at_start):
            # A manual reap counts its failure on the synced copy under the lock, so
            # the count and any auto-pause it triggers persist with this save. Not
            # when the store's pause changed since the run started: a resume issued
            # during the run gave the job fresh attempts. The pause this can
            # land is announced by the save below (its rising edge), so a
            # failed save's rollback (``counted``) announces nothing.
            target.record_failure()
        if (target.command or target.script) and not result_produced:
            target.last_result = terminal_record.last_result if terminal_record is not None else ""
        # BACKGROUND writer: reached from the reaper timeout and user
        # cancel. An unreadable store must not abort the reaper loop.
        try:
            self._save()
        except Exception as exc:
            if retry_failed_save:
                # The held record blocks admission, but the in-memory
                # ``user_paused`` spelling is not durable settlement.
                target.user_paused = paused_before
                if parking:
                    target.enabled = False
                raise TerminalSettlementPending(
                    f"terminal state for {job_id} was not saved",
                    reason=failure_name(exc),
                ) from exc
            # Keep scheduling as the disk says (like the loop-stall breaker):
            # a pause the store did not take must not stop the job in memory.
            target.enabled, target.auto_paused, target.consecutive_failures = counted
            target.user_paused = paused_before
            if parking:
                target.enabled = False  # the caller's provisional hold
            if not isinstance(exc, CronStoreUnreadable):
                raise
            logger.warning("Cron terminal state not persisted: %s", exc)
            return "the cron store could not be read"
        if terminal_record is not None:
            # The save holds the pause the stored limit decided, so its row is owed now.
            audit_landed_pause(target, terminal_record)
    if park_one_shot and not parking:
        if newer_pause and target.schedule.kind == "at":
            return seams._PARK_NEWER_CHOICE
        return seams._PARK_NOT_ONE_SHOT
    return None


def _saved_job_state(self: CronService, job_id: str) -> str | None:
    """``"absent"`` or ``"paused"`` when the store as saved shows the job cannot run
    again, read under the store lock; None when it can, or when the store is busy or
    unreadable. Worker-thread only: the lock spins."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    try:
        with self._file_lock():
            records, readable = _read_job_records(self._path)
    except Exception:
        return None
    record = next((j for j in records if j.get("id") == job_id), None)
    if not readable or (record is not None and seams._record_is_enabled(record)):
        return None
    return "absent" if record is None else "paused"
