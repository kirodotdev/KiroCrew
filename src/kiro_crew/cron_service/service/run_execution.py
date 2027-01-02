"""Run one cron job: its waits, its deadline, the callback, and the merge of its result.

A run of an app's job first waits for that app (:func:`_once_its_app_is_up`), then sleeps
its jitter, then, a routine that works in apps, for the person's screen
(``set_routine_gate``), then runs against its deadline.

The deadline is the job's wake budget plus the pool-queue, gate and vet
allowances; a run that outlives it is cancelled and recorded as timed out. It
counts awake time, so a host sleep does not use it up (``_wait_awake``).

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_history``, ``_interrupt_alerts``, ``_timeout_alerts``.

Instance fields read: ``_app_hook_runner``, ``_app_starter``, ``_dir``, ``_interrupt_alert``, ``_load_failed``, ``_on_job``,
``_push_refresh``, ``_routine_gate``, ``_run_ending_alert``, ``_running``, ``_runs``,
``_script_offer_alert``, ``_timeout_alert``.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import logging
from contextlib import AbstractContextManager
from datetime import timezone
from typing import TYPE_CHECKING

from kiro_crew import cron_inflight, feature_days, platform_compat
from kiro_crew.cron_history import CronRunRecord
from kiro_crew.cron_service.claims import RUN_CLAIM, _RunClaim
from kiro_crew.cron_service.execution import (
    _hook_run_allowance,
    auto_pause_failed_one_shot,
    close_run,
    interruption_note,
    one_shot_consume_owed,
    run_parks_one_shot,
    starts_before_due,
)
from kiro_crew.cron_service.fields import take_owner_edits
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.schedule import LATE_ROUTINE_SECS
from kiro_crew.cron_service.service.wake_timer import _reread_store
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.cron_service.store_location import CronStoreMigrationError
from kiro_crew.metrics.events import CRON_FIRES
from kiro_crew.tracing import surfaces as trace_surfaces

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from kiro_crew.cron import CronService

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")

JOB_KIND_SCRIPT = "script"
JOB_KIND_COMMAND = "command"
JOB_KIND_AGENT = "agent"
JOB_KIND_HOOK = "hook"

#: The failure a hook job's run records outside the gateway, whose cron service is
#: the only one that runs app hooks (no app starts in any other process).
HOOK_JOB_GATEWAY_ONLY = (
    "This job runs its app's on_schedule hook, which runs in the gateway: start Kiro Crew "
    "and run it from the Schedule page or with `kirocrew cron trigger`"
)


def job_kind(job: CronJob) -> str:
    """What a run of *job* executes: its app's hook, a Python script, a shell command, or
    an agent turn."""
    if job.hook:
        return JOB_KIND_HOOK
    if job.script:
        return JOB_KIND_SCRIPT
    if job.command:
        return JOB_KIND_COMMAND
    return JOB_KIND_AGENT


def _run_root(
    job: CronJob, claim: _RunClaim | None
) -> AbstractContextManager[trace_surfaces.Surface]:
    """The trace root of one run of *job*: anchor ``cron <kind>``, keyed by the run."""
    kind = job_kind(job)
    return trace_surfaces.root(
        trace_surfaces.TRIGGER_CRON,
        run_name=kind,
        run_key=(job.id, claim.marker_run) if claim is not None else (),
        root_session_key=f"cron:{job.id}",
        step="" if kind == JOB_KIND_AGENT else f"run {kind}",
        attrs={"kirocrew.cron.job_id": job.id, "kirocrew.cron.job_kind": kind},
    )


def _run_status(job: CronJob, claim: _RunClaim | None, status: str) -> str:
    """How a run ended, for its trace, by the scheduler's own reading of it."""
    if claim is not None and claim.cancelled:
        return trace_surfaces.STATUS_CANCELLED
    # The reaper ended it on its deadline, the same failure as _wait_awake's.
    if claim is not None and claim.reaped:
        return trace_surfaces.STATUS_FAILED
    # A payload that never started, or a skipped run (which keeps the previous
    # run's last_status), is neither a success nor a failure of the job, and nor is
    # one that waits for the usage limit.
    if job.run_never_started or job.run_skipped or job.usage_limit_held_run:
        return trace_surfaces.STATUS_SKIPPED
    if job.last_status == "error":
        return trace_surfaces.STATUS_FAILED
    return status


#: Why a run that waited out its jitter started nothing (_withdrawal).
WITHDRAWN_PAUSED = "paused"
WITHDRAWN_REMOVED = "removed"

#: The history row's text for a run dropped because its job was paused meanwhile.
WITHDRAWN_PAUSED_NOTE = "Not run: the job was paused while this run was waiting to start"


def _withdrawal(live: CronJob | None, *, load_failed: bool) -> str:
    """Why a run must not start after its wait, or ``""`` when it may.

    *live* is the job as the live jobs list it now, None when they do not list it.
    Not the run's own job object: a store reload replaces the registry's
    objects, so a pause or a removal written during the wait (here, or by
    another process and picked up by a timer tick) shows only on the live one.
    A failed load empties the live jobs, so while *load_failed* a missing job
    is unknown, not removed, and its run goes ahead (as in job_removal).
    """
    if live is None:
        return "" if load_failed else WITHDRAWN_REMOVED
    if not live.enabled:
        return WITHDRAWN_PAUSED
    return ""


def _withdraw_at_worker(service: CronService, job: CronJob, claim: _RunClaim) -> str:
    """Why *job*'s run, whose wait for a cron worker is over, is withdrawn, or "". THREAD ONLY.

    It leaves the claim alone: whoever asked may have stopped waiting for the answer.

    A script or command run can wait minutes for one of the few workers. So the job is judged
    here as it is stored now, by the rule of the jitter wait (``_withdrawal``), and as in
    ``_once_its_app_is_up`` a pause does not stop a manual run, which works on a paused job.
    """
    _reread_store(service)
    withdrawn = _withdrawal(service.get_job(job.id), load_failed=service._load_failed)
    if withdrawn == WITHDRAWN_PAUSED and claim.trigger == "manual":
        return ""
    if withdrawn:
        logger.info("Cron: job '%s' was %s before a worker started its run", job.name, withdrawn)
    return withdrawn


async def _once_its_app_is_up(self: CronService, job: CronJob, claim: _RunClaim) -> CronJob | None:
    """*job* as it is stored once the app that owns it is up, or None when it must not run.

    The run holds its claim meanwhile and has begun nothing: no deadline, no row. A stop or
    an exit in the wait leaves an ``every`` or a one-shot job due at the next start. A cron
    minute and a manual run are due in this process only, so such a run leaves the marker of
    a jitter wait, and the next start files it as cut (``_file_cut_run``).

    The app's start matches its jobs to its current manifest, and the job can be paused or
    removed meanwhile, here or by another process, so it is judged as it is stored then. One
    whose schedule changed is for the timer to judge again.
    """
    app = (job.created_by or "").removeprefix("app:")
    if self._app_starter is None or app == (job.created_by or ""):
        return job
    app_is_up = self._app_starter(app)
    if app_is_up is None:
        return job
    schedule = copy.copy(job.schedule)
    marker: asyncio.Future[None] | None = None
    if claim.trigger == "manual" or schedule.kind == "cron":
        marker = asyncio.ensure_future(
            asyncio.to_thread(
                cron_inflight.write_marker,
                self._dir,
                job.id,
                job.name,
                claim.claimed_at,
                run=claim.marker_run,
                trigger=claim.trigger,
                phase=cron_inflight.JITTER_PHASE,
            )
        )
    up = judged = False
    claim.waits_for_app = True
    try:
        up = await app_is_up
        if up:
            await asyncio.to_thread(_reread_store, self)
        judged = up
    finally:
        if marker is not None:
            await asyncio.shield(marker)
            if judged or claim.taken:  # else a stop of the gateway cut the run here
                await _clear_run_marker(self._dir, job.id, claim.marker_run)
        claim.waits_for_app = False
    if not self._runs.holds(job.id, claim):
        return None  # cancel() took it, and writes its row
    live = self.get_job(job.id)
    dropped = ""
    if not up:
        dropped = "the gateway is stopping"
    elif live is None:
        dropped = "" if self._load_failed else "the job was removed"
    elif claim.trigger != "manual" and not live.enabled:
        dropped = "the job was paused"
    elif claim.trigger != "manual" and live.schedule != schedule:
        dropped = "the job was given another schedule"
    if not dropped:
        return live if live is not None else job
    logger.info("Cron: job '%s' waited for its app and does not run: %s", job.name, dropped)
    self._runs.release(job.id, claim)
    if up and self._running:
        self._arm_timer()
    return None


async def _run_job_isolated(self: CronService, job: CronJob, claim: _RunClaim) -> None:
    """Execute a single job and merge results back to disk.

    ``claim`` is the claim the dispatcher stored and tracked this task on, handed
    in rather than read back: a ``cancel()`` between ``create_task`` and this
    first step takes the stored claim, so a claim read back here would not be
    this run's, and the run would be filed as a failure beside the cancelled row.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if not self._runs.holds(job.id, claim):
        # cancel() took the claim and wrote the terminal row before this
        # first step. Run nothing, or the finally would write a second row.
        return
    ready = await self._once_its_app_is_up(job, claim)
    if ready is None:
        return
    job = ready
    # This run's generation, drawn while it verifiably holds the claim;
    # the finally stamps it on the record it merges (see CronJob).
    claim.generation = self._runs.next_generation(job)
    started_at = claim.claimed_at
    trigger = claim.trigger
    # Provisional; refined after the jitter sleep. A run cancelled during
    # jitter measures its duration from this stamp.
    exec_started_at = started_at
    # The last completed run's outcome, which a stopped run hands back (close_run).
    prior_status, prior_error = job.last_status, job.last_error
    prior_error_kind = job.last_error_kind
    prior_stamps = job.last_run_ts, job.last_retry_run_ts
    being_cancelled = False
    # Set when the job was paused or removed during this run's jitter wait or its
    # wait for a cron worker, so the run starts nothing (_withdrawal).
    withdrawn = ""
    # The phase of the marker last written, which a cut run's rewrite keeps.
    marker_phase = cron_inflight.JITTER_PHASE
    # The finally below is the claim's only release (the timer path never
    # awaits this task). An exception raised before the try leaves the claim
    # stored, and the job reads as running until something meets the finished
    # task (discard_finished_run).
    try:
        # An awake-clock stamp, not claimed_at: the reaper's deadline needs its own
        # clock, the one _wait_awake ends the run on, which a host sleep does not move.
        claim.started_monotonic = platform_compat.awake_now()
        # Kept for the reaper: a store reload replaces the registry's job
        # objects, and the never-started marker stays on this one.
        claim.job = job
        job.run_before_due = starts_before_due(job.schedule, trigger, started_at)
        # Compared with the store's by the merge and the reaper, so a resume
        # issued mid-run is not written back over.
        job.auto_paused_at_start = job.auto_paused
        job.routine_at_start = job.works_in_apps
        # Counted before the jitter sleep, so a run cancelled in jitter still
        # counts. ``script`` and ``command`` cost no tokens; ``agent`` does.
        kind = job_kind(job)
        seams.emit_counter(CRON_FIRES, {"kind": kind, "trigger": trigger})
        feature_days.record_feature("schedule_run")
        # Apply jitter to spread execution unless strict_schedule is set or manual
        jitter = self._compute_jitter(job) if trigger != "manual" else 0
        claim.jitter = jitter
        # An agent job's ``last_result`` carries over result-less runs as the
        # next prompt's context (cron_prior_result_context), so history must
        # not file it as this run's. CronJob.set_run_result() sets the flag
        # when a result is produced; comparing strings cannot, because a run
        # may reproduce the previous text.
        job.result_produced = False
        job.run_ending_written = False
        # Before the jitter wait, so a run stopped in it files no earlier output.
        job.run_output = ""
        # Likewise the failure marker: a run stopped in its jitter wait counted
        # no failure, so the merge must not judge the last run's against the limit.
        job.failure_recorded = False
        # Inside the try: a cancel() during a jitter sleep of up to 59 min
        # must still reach the finally.
        if jitter > 0:
            logger.debug("Cron: applying %.0fs jitter to job '%s'", jitter, job.name)
            until = seams.time.time() + jitter
            withdrawn = await _wait_to_start(
                self, job, claim, until, lambda: seams._sleep_out_jitter(jitter)
            )
        gate = self._routine_gate if job.works_in_apps else None
        by_hand_once = trigger == "manual" and job.schedule.kind == "at"
        while not withdrawn:
            if gate is not None:
                # A routine waits for the person's screen, again where it found it taken after
                # all (``waits_again``). The reaper leaves it alone meanwhile, and counts none
                # of that as run time.
                claim.waits_again = claim.outcome_reset = False
                job.run_never_started = True  # a restart in here cuts no work
                marker_phase = cron_inflight.JITTER_PHASE
                claim.jitter = _awake_since(claim) + LATE_ROUTINE_SECS
                due_at = claim.due_at or started_at
                withdrawn = await _wait_to_start(
                    self,
                    job,
                    claim,
                    due_at + LATE_ROUTINE_SECS,
                    lambda: gate(job, claim),
                )
                claim.jitter = _awake_since(claim)
                if withdrawn:
                    break
                take_owner_edits(job, self.get_job(job.id))
            exec_started_at = seams.time.time()

            async def begins() -> None:
                """The record a hard exit leaves behind: an os._exit from the loop-stall
                watchdog skips the finally, so without it the job would look never
                fired and nothing could say what the gateway was running. Kept as a
                task so the finally can wait for it before clearing. One file per run,
                named by the claim's token, so the clear never removes a replacement
                run's marker (cron_inflight.clear_marker)."""
                nonlocal marker_phase
                claim.marker_write = asyncio.ensure_future(
                    asyncio.to_thread(
                        cron_inflight.write_marker,
                        self._dir,
                        job.id,
                        job.name,
                        # Of a one-time job a run by hand is an extra one, also where its wait
                        # outlasted the job's own time, which is still to come after a hard exit.
                        started_at if by_hand_once else exec_started_at,
                        run=claim.marker_run,
                        trigger=trigger,
                        routine=job.routine_at_start,
                    )
                )
                marker_phase = "running"
                await asyncio.shield(claim.marker_write)

            if gate is None:
                await begins()
            else:
                claim.begins = begins  # once its panel is there; the wait's marker stands
            # Shows the dashboard's running badge without a reload.
            try:
                if self._push_refresh:
                    self._push_refresh("crons")
            except Exception:
                logger.debug("push_refresh failed on job start", exc_info=True)
            claim.withdraw = functools.partial(_withdraw_at_worker, self, job, claim)
            await self._execute_with_timeout(job, claim)
            if gate is None or claim.withdrawn or not claim.waits_again:
                break
        if withdrawn:
            logger.info(
                "Cron: job '%s' was %s while its run waited to start; not running it",
                job.name,
                withdrawn,
            )
            return
        withdrawn = claim.withdrawn
    except asyncio.CancelledError:
        # stop() cancels this task WITHOUT setting claim.cancelled, so the
        # finally must know not to clear the last completed run's result.
        being_cancelled = True
        raise
    finally:
        claim.settling = True
        finished_at = seams.time.time()
        # The write that may still be publishing the marker lands before the
        # rewrite and the clear below.
        try:
            if claim.marker_write is not None and not claim.marker_write.done():
                await asyncio.shield(claim.marker_write)
        except (asyncio.CancelledError, Exception):
            pass  # the write is best-effort; the clear below still runs
        # Off this run's own claim: cancel() and the reaper flag the claim
        # they took, never another run's.
        reaped = claim.reaped
        cancelled = claim.cancelled
        # Taken BEFORE the release: the job object is shared, and a
        # replacement run started after the release resets last_status and
        # the result flag on it. This run's own terminal writes land here too.
        terminal: CronJob | None = None
        status = ""
        run_result: str | None = None
        # A removed job has no row to carry a record and its history went with
        # it, so its withdrawn run files nothing.
        if not reaped and not cancelled and withdrawn != WITHDRAWN_REMOVED:
            # An interval counts from here. A routine's counts from when it had the screen, so
            # that the times it waited through start no second run.
            began = exec_started_at if job.works_in_apps else started_at
            terminal, status, run_result = close_run(
                job,
                started_at=began,
                generation=claim.generation,
                # A withdrawn run ran nothing, like one stop() cancelled in its
                # wait, wherever it waited: its row is ``cancelled`` and the job
                # keeps the last completed run's outcome.
                being_cancelled=being_cancelled or bool(withdrawn),
                prior_status=prior_status,
                prior_error=prior_error,
                prior_error_kind=prior_error_kind,
                dispatched=claim.outcome_reset and not withdrawn,
            )
            waited = job.works_in_apps and marker_phase == cron_inflight.JITTER_PHASE
            if withdrawn or claim.superseded or (being_cancelled and waited):
                # close_run stamps an interval job with this run's start, and a resumed or
                # rescheduled job, or a routine that a restart cut in its wait, would then
                # wait an interval for a run that never was.
                for held in (job, terminal):
                    held.last_run_ts, held.last_retry_run_ts = prior_stamps
        interrupted = terminal is not None and being_cancelled and status == "cancelled"
        if not interrupted:
            # A run that ended on its own, or that cancel() or the reaper filed:
            # only a hard exit may leave its marker, so it goes first.
            await _clear_run_marker(self._dir, job.id, claim.marker_run)
            if claim.taken:
                # A teardown that took the claim during the clear owns its outcome.
                terminal = None
        # The release removes the claim only while it is still this run's
        # (RunClaims.holds): a manual Run accepted after cancel() or the reaper
        # took this one holds a claim of its own.
        # The record is held BEFORE the release, so every store reload applies
        # it: the listed job is either claimed or carries the run (_hold_run_record).
        if terminal is not None:
            self._hold_run_record(job, terminal)
            # A consumed delete_after_run at-job stays enabled on disk until the
            # merge below deletes it, and that merge first waits for the store
            # lock: a wake that locks first would find the job due and run it
            # again. So its removal is queued before the release, under the
            # merge's own rule; a merge that deletes the row first leaves the
            # drain an absent id, which it drops. A FAILED run is parked
            # instead, by the auto-pause in the held run record.
            if one_shot_consume_owed(terminal, self.get_job(terminal.id)):
                self.defer_removal(terminal.id, terminal)
        self._runs.release(job.id, claim)
        try:
            if self._push_refresh:
                self._push_refresh("crons")
        except Exception:
            logger.debug("push_refresh failed on job end", exc_info=True)
        if terminal is not None:
            if interrupted and terminal.delete_after_run and claim.marker_write is not None:
                # The merge below may delete this one-shot, and with it all a
                # next start could file this run from. The marker carries that,
                # for a process that ends before the row below is written.
                try:
                    await asyncio.to_thread(
                        cron_inflight.write_marker,
                        self._dir,
                        job.id,
                        job.name,
                        started_at if trigger == "manual" else exec_started_at,
                        run=claim.marker_run,
                        trigger=trigger,
                        phase=marker_phase,
                        routine=terminal.routine_at_start,
                        notice=cron_inflight.CutRunNotice(
                            dispatched=claim.outcome_reset,
                            silent=terminal.silent,
                            channel=terminal.channel or "",
                            channel_type=terminal.channel_type,
                            target_id=terminal.target_id,
                            session_key=terminal.session_key,
                            created_by=terminal.created_by,
                        ),
                    )
                except Exception:
                    logger.debug("cut run's notice not written for %s", job.id, exc_info=True)
            try:
                # In a thread: _file_lock sleeps for up to _FILE_LOCK_TIMEOUT_SECS
                # under contention, which would park the gateway loop. flock on
                # separate fds also excludes in-process, and the self._jobs swap
                # is atomic. CronStoreBusy is logged below; the next run re-persists.
                await asyncio.to_thread(self._merge_job_result, terminal)
            except (CronStoreBusy, CronStoreMigrationError) as exc:
                # Nothing merged (a busy store, or an old-location store that cannot
                # move yet): an owed one-shot removal was deferred before the release.
                logger.warning("Result merge for job '%s' skipped: %s", job.name, exc)
            except Exception:
                logger.exception("Failed to merge result for job '%s'", job.name)
            # A quiet run that ended as it should leaves no row, and so does a
            # quiet one that never started (a wait for the host sign-in that its
            # notice already reports): a gateway job ticking often, or a one-shot
            # retried on every timer pass, would otherwise fill the shared,
            # capped index.
            quiet = terminal.quiet_run and (
                status in ("success", "skipped")
                or (status == "failure" and terminal.run_never_started)
            )
            # The row's cause is this run's own. A stopped run with no
            # outcome carries the previous run's last_error (close_run),
            # so it gets the interruption note instead; a skipped one, none.
            row_error = "" if terminal.run_skipped else terminal.last_error or ""
            if interrupted:
                row_error = interruption_note(dispatched=claim.outcome_reset)
            elif withdrawn:
                row_error = WITHDRAWN_PAUSED_NOTE
            try:
                record = CronRunRecord(
                    # The marker token: the clear above is best-effort, and a
                    # marker it left must not be filed again (``_file_cut_run``).
                    run_id=claim.marker_run,
                    job_id=job.id,
                    job_name=job.name,
                    trigger=trigger,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=int((finished_at - exec_started_at) * 1000),
                    status=status,
                    # Uncut: CronHistoryStore.append truncates once, keeping URLs
                    # and the outcome line.
                    summary=run_result or row_error,
                    # A script's printed output leads, then the result it returned.
                    trace="\n\n".join(t for t in (terminal.run_output, run_result) if t),
                    error=row_error,
                    last_error_kind=(
                        ""
                        if interrupted or withdrawn or terminal.run_skipped
                        else terminal.last_error_kind
                    ),
                    idle=terminal.idle_run and status == "success",
                )
                if not quiet:
                    claim.history_written = await self._history.append(record)
                    if self._push_refresh:
                        self._push_refresh("cron_history")
                    if claim.history_written and status == "success" and not terminal.run_skipped:
                        # The fold must read this run's persisted row. Use the store's
                        # copy, which shows a pause made while it ran. A skipped run ran
                        # nothing, so it is not checked. Imported here: the chat helper
                        # servers load this module but never run a job
                        # (test_mcp_helper_after_first_calls_budget.py).
                        from kiro_crew.cron_service.script_offer import offer_after_run

                        await offer_after_run(
                            self._history, self.get_job(job.id), self._script_offer_alert
                        )
            except Exception:
                logger.exception("Failed to record history for job '%s'", job.name)
            if interrupted:
                # The service never retries a run it stopped, so the owner is
                # told rather than left with only the history row. The stored
                # row, not this run's copy: the merge's _sync swaps in new
                # objects, so a pause or resume another process (CLI, MCP)
                # wrote during the run shows only there. A merge skipped on
                # CronStoreBusy leaves the cache as of the last sync.
                self._alert_interrupt(self.get_job(job.id) or job, row_error)
        if interrupted:
            # Cleared only now, after the row: a process that ends while a cut
            # run settles keeps the marker, so the next start files the run
            # (_file_cut_run), and one whose row landed is found by its token.
            await _clear_run_marker(self._dir, job.id, claim.marker_run)
        # Re-arm last, after this run's outcome is settled: _next_wake_secs()
        # skipped this job while it was claimed, so the armed delay may be
        # stale by up to _TIMER_POLL_SECS. _arm_timer() guards a concurrent sweep.
        if self._running:
            self._arm_timer()


def _awake_since(claim: _RunClaim) -> float:
    """How long ago the run of *claim* began to wait or work, on the reaper's clock."""
    return platform_compat.awake_now() - (claim.started_monotonic or 0.0)


async def _wait_to_start(
    service: CronService,
    job: CronJob,
    claim: _RunClaim,
    until: float,
    wait: "Callable[[], Awaitable[object]]",
) -> str:
    """Await *wait*, which ends at *until* at the latest, before *job*'s run begins, and say why
    the run is withdrawn then (:func:`_withdrawal`), or ``""``. Only what came since the run was
    claimed withdraws it (``claim.was_on``)."""
    # Read by the Schedule page, which shows this run as waiting until
    # then; the refresh shows it without a reload.
    claim.waiting_until = until
    try:
        if service._push_refresh:
            service._push_refresh("crons")
    except Exception:
        logger.debug("push_refresh failed as a run waits to start", exc_info=True)
    # The run's marker, written before the wait so a hard exit in it
    # still leaves the claimed run on disk; the one written as it begins replaces it.
    claim.marker_write = asyncio.ensure_future(
        asyncio.to_thread(
            cron_inflight.write_marker,
            service._dir,
            job.id,
            job.name,
            claim.claimed_at,
            run=claim.marker_run,
            trigger=claim.trigger,
            phase=cron_inflight.JITTER_PHASE,
            routine=job.routine_at_start,
        )
    )
    await asyncio.shield(claim.marker_write)
    await wait()
    claim.waiting_until = None
    # The wait yielded the loop, for minutes or hours: the job may have
    # been paused or removed meanwhile, and either is the user saying
    # "do not run this". The timer path re-reads the live jobs after
    # its own await for the same reason (_on_timer).
    if claim.was_on is None:
        return ""
    withdrawn = _withdrawal(service.get_job(job.id), load_failed=service._load_failed)
    return "" if withdrawn == WITHDRAWN_PAUSED and not claim.was_on else withdrawn


async def _clear_run_marker(base_dir: Path, job_id: str, run: str) -> None:
    """Remove one run's in-flight marker. Best-effort.

    This run's file only: a replacement run accepted while this one unwound has
    its own marker, which the breaker needs.
    """
    try:
        await asyncio.to_thread(cron_inflight.clear_marker, base_dir, job_id, run)
    except Exception:
        logger.debug("in-flight marker not cleared for %s", job_id, exc_info=True)


async def _wait_awake(aw: Awaitable[None], timeout: int) -> None:
    """Await *aw* in this task for at most *timeout* seconds of awake time.

    ``asyncio.wait_for`` ends its wait on the event loop's clock, which on Windows
    goes on counting while the host sleeps, so a run that slept past its deadline
    would be failed at wake. This is the same in-task timeout with its end read on
    :func:`platform_compat.awake_now`: when the loop's timer comes due with awake
    time left (the host slept), it is armed again for the rest. An overrun raises
    ``TimeoutError``, as ``wait_for`` does.
    """
    loop = asyncio.get_running_loop()
    end = platform_compat.awake_now() + timeout
    timers: list[asyncio.TimerHandle] = []
    async with asyncio.timeout(None) as scope:

        def due() -> None:
            left = end - platform_compat.awake_now()
            if left > 0:
                timers[0] = loop.call_later(left, due)
            else:
                scope.reschedule(loop.time())

        timers.append(loop.call_later(timeout, due))
        try:
            await aw
        finally:
            timers[0].cancel()


async def _execute_with_timeout(
    self: CronService, job: CronJob, claim: _RunClaim | None = None
) -> None:
    """Execute a job with a timeout guard.

    ``claim`` is the run's own claim, so ``_execute`` can ask whether THIS run
    was cancelled after ``cancel()`` took the stored one; without it, no match.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    timeout = seams.effective_wake_budget(job)
    # The deadline also covers the pool queue wait, the fire-time gate and the
    # claim-time vet, all awaited inside it. Without them a queued job is
    # killed as an execution overrun, and a worker thread that already took the
    # call runs on, so the next wake duplicates its side effects. The reaper
    # shares these allowances, so the two deadlines cannot pre-empt each other.
    # Only command/script jobs use the pool; a message job's budget is as set.
    deadline = (
        timeout
        + seams._pool_queue_allowance(job)
        + seams._gate_budget_allowance(job)
        + seams._vet_allowance(job)
        + _hook_run_allowance(job)
    )
    # Read by the timeout handler, so a failure is not counted twice.
    job.failure_recorded = False
    # Read by the timeout handler too: set only while this run waits on an approval.
    job.awaiting_approval = ""
    if claim is not None:
        # The deadline as armed, which a run waiting for its background jobs reads.
        claim.deadline_awake = platform_compat.awake_now() + deadline
    # One trace per run (tracing/surfaces.py): a ``cron <kind>`` anchor the run's
    # turns join, each retry the callback re-enters is the next attempt of the
    # same turn, and a script or command run is a step span. Opened around the
    # deadline, so a run the deadline ends is traced as failed, not cancelled.
    with _run_root(job, claim) as surface:
        try:
            await _wait_awake(self._execute(job, claim), timeout=deadline)
        except asyncio.TimeoutError:
            surface.status = trace_surfaces.STATUS_FAILED
            # A timeout skips _cron_callback's alerts; _alert_timeout reports it.
            # Dedup state is cleared so a later real error is not dropped, and a
            # dispatched run's timeout counts toward auto-pause.
            job.last_status = "error"
            job.last_error = f"Timed out after {deadline}s"
            if job.awaiting_approval:
                # Nobody answered the call's prompt before the deadline: the
                # run ended on its time limit, not on a refusal.
                job.last_error += f" while {job.awaiting_approval} was waiting for approval"
            job.last_run_ts = seams.time.time()
            job.last_failure_hash = ""
            job.last_failure_at = 0.0
            # The run ended on its deadline, not on the usage limit it may have met
            # first: its row is a timeout. The job's hold for the reset stays.
            job.usage_limit_held_run = False
            # Not counted when the run already recorded its failure (one run, one
            # failure), nor when the payload never started: a loop stall during
            # the fire-time gate would otherwise auto-pause a job that ran nothing.
            # _execute clears that marker before the callback, so a real overrun counts.
            # Nor when cancel() already took this run: cancel() flags the claim
            # before its kill awaits and cancels the task only after them, so the
            # deadline can expire inside that window; the run is then the user's
            # to end, no strike and no alert, as the success arm reads it below.
            # A cancelled one-shot still parks (the one-shot disable and the
            # finally's auto_pause_failed_one_shot do not read this).
            counted = (
                not job.failure_recorded
                and not job.run_never_started
                and not (claim is not None and claim.cancelled)
            )
            if counted:
                job.record_failure()
            # The deadline cancelled _execute before its one-shot disable, so it
            # is done here (the result merge persists it). A delete_after_run
            # one-shot is a failed run: the finally below auto-pauses it.
            if run_parks_one_shot(job):
                job.enabled = False
            logger.error("Cron job '%s' timed out after %ds", job.name, deadline)
            # Alerted on the count's own terms: a run that already recorded its
            # failure was reported by the handler that recorded it, and a run whose
            # payload never started is not a failure of the job.
            if counted:
                self._alert_timeout(job, job.last_error, copy.copy(job))
        finally:
            # A failed one-shot is auto-paused, not consumed; in a finally so a
            # cancel after the failure still parks it (``freeze_terminal_record``
            # applies the same rule on cancel or reap).
            auto_pause_failed_one_shot(job, job.last_status)
            surface.status = _run_status(job, claim, surface.status)


def _alert_timeout(self: CronService, job: CronJob, detail: str, run: CronJob) -> None:
    """Start the timeout alert for *job*, whose deadline ended its run, and return.

    Both arms that end a run on its deadline call this: the ``_wait_awake`` here
    and the reaper's force-reap. The alert is the gateway's (see
    ``set_timeout_alert``): it dedups, honours ``silent`` and reaches the bell
    and the job's Slack or channel destination. It runs as its own task, never
    awaited, so a slow delivery cannot hold the run's claim past its deadline
    and into the reaper's. No alert set (the CLI, MCP, tests) is a no-op.

    *run* is a copy of the job the run executed on, taken when its deadline
    ended it, for the gateway's tab row (``set_run_ending_alert``), which is
    called here, before the alert's task starts.
    """
    ending = self._run_ending_alert
    if ending is not None:
        try:
            ending(run, detail)
        except Exception:
            logger.warning(
                "Cron '%s': the run's ending row was not started", job.name, exc_info=True
            )
    alert = self._timeout_alert
    if alert is None:
        return
    try:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(alert(job, detail))
    except Exception:
        logger.warning("Cron '%s': could not start the timeout alert", job.name, exc_info=True)
        return
    self._timeout_alerts.add(task)
    task.add_done_callback(self._timeout_alerts.discard)


def _alert_interrupt(self: CronService, job: CronJob, detail: str) -> None:
    """Start the notice for *job*, whose run ``stop()`` cut short, and return.

    The next ``start()`` sends the same notice for a run a hard exit cut
    (:meth:`_file_cut_run`), which no ``stop()`` saw.

    ``stop()`` cancels every run without a cancel or reap flag, so a run that
    recorded no outcome of its own is filed ``cancelled`` with *detail* (the
    interruption note) and nothing retries it. The notice is the
    gateway's (see ``set_interrupt_alert``): it honours ``silent`` and reaches
    the bell and the job's Slack or channel destination. It runs as its own
    task, which ``stop()`` waits for, bounded, so it lands before the process
    exits. No alert set (the CLI, MCP, tests) is a no-op.
    """
    alert = self._interrupt_alert
    if alert is None:
        return
    try:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(alert(job, detail))
    except Exception:
        logger.warning("Cron '%s': could not start the interrupt notice", job.name, exc_info=True)
        return
    self._interrupt_alerts.add(task)
    task.add_done_callback(self._interrupt_alerts.discard)


def _iso_utc(ts: float) -> str:
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    when = seams.datetime.fromtimestamp(ts, tz=timezone.utc)
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


def schedule_event(job: CronJob, claim: _RunClaim | None) -> dict[str, str]:
    """The event a hook job's run hands its app's ``on_schedule(ctx, event)``.

    ``scheduled_at`` is when the run was claimed (its slot, or the Run press),
    ``fired_at`` now, after any start delay; both ISO 8601 UTC. ``run_id`` is the
    run's id in the job's history.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    now = seams.time.time()
    return {
        "event": "schedule",
        "job_id": job.id,
        "job_name": job.name,
        "scheduled_at": _iso_utc(claim.claimed_at if claim is not None else now),
        "fired_at": _iso_utc(now),
        "run_id": claim.marker_run if claim is not None else "",
        "trigger": "manual" if claim is not None and claim.trigger == "manual" else "schedule",
    }


def _error_kind(exc: Exception) -> str:
    """``CronJob.last_error_kind`` for a run that raised *exc*.

    Read from the tags the ACP transport set from the raw error frame before it
    worded the message, so an error whose text only quotes a throttle is no kind.
    """
    if getattr(exc, "throttle", None) is True:
        return "throttle"
    if getattr(exc, "model_unavailable", False) is True:
        return "capacity"
    return ""


async def _execute(self: CronService, job: CronJob, claim: _RunClaim | None = None) -> None:
    """Run the job callback and update runtime fields (last_run_ts, last_status).

    ``claim`` is this run's claim (see ``_execute_with_timeout``).
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    logger.info("Cron: executing '%s' (%s)", job.name, job.id)
    previous = (job.last_status, job.last_error, job.last_error_kind)
    # Reset status for this run so a prior run's "error" can't leak into an
    # "ok" decision below, and its error text can't be read as this run's.
    # Same for the fire-time denial marker.
    job.last_status = None
    job.last_error = None
    job.last_error_kind = ""
    if claim is not None:
        claim.outcome_reset = True
    job.fire_time_denied = False
    job.run_never_started = False
    job.refusal_cannot_clear = False
    job.quiet_run = False
    job.idle_run = False
    job.run_skipped, job.run_row = False, ""
    job.usage_limit_held_run = False
    # The callback only increments `_transient_attempts`; this method reads,
    # clears and persists it, in a `finally` so a cancelled run cannot leak a
    # half-spent retry budget into the next run.
    retries = 0
    try:
        if job_kind(job) == JOB_KIND_HOOK:
            # Never the gateway's job callback: the run is the app's hook and nothing
            # else, and the runner records its own failure and alert.
            if self._app_hook_runner is None:
                job.last_status, job.last_error = "error", HOOK_JOB_GATEWAY_ONLY
                job.record_failure()
            else:
                await self._app_hook_runner(job, schedule_event(job, claim))
        elif self._on_job:
            # The callback asks which teardown took this run (``run_teardown``).
            run_claim = RUN_CLAIM.set((job.id, claim) if claim is not None else None)
            try:
                await self._on_job(job)
            finally:
                RUN_CLAIM.reset(run_claim)
                retries = int(getattr(job, "_transient_attempts", 0) or 0)
                job._transient_attempts = 0  # type: ignore[attr-defined]
        if claim is not None and claim.superseded:
            job.run_never_started = True  # skipped, and a one-shot is kept as it is now
        if claim is not None and (claim.withdrawn or claim.waits_again):
            # Nothing ran: the last run's outcome and its time stand, so a resumed job is
            # due as if this run had not been, and a one-shot stays due.
            job.run_never_started = True
            job.last_status, job.last_error, job.last_error_kind = previous
            return
        # Command/script paths return normally and report failure by setting
        # last_status="error"; only the LLM path raises. Keep that error.
        if job.run_skipped:
            # Nothing ran: the previous run's outcome stands, and no
            # record_success() refills the failure budget.
            job.last_status, job.last_error, job.last_error_kind = previous
        elif job.last_status != "error":
            job.last_status = "ok"
            job.last_error = None
            # A success refills the auto-pause budget, so only consecutive
            # failures pause a job. A policy denial sets "error" and so neither
            # spends nor refills it. A cancelled run is skipped: cancel() kills
            # the subprocess before task.cancel(), so the callback can return
            # normally here, and cancel() leaves consecutive_failures untouched.
            if claim is None or not claim.cancelled:
                job.record_success()
        elif job.run_never_started:
            # Never started (``run_never_started``): a kind, not only last_error's text.
            if job.last_error_kind != "host_sign_in_held":
                job.last_error_kind = "never_started"
    except Exception as exc:
        job.last_status = "error"
        job.last_error = str(exc)
        job.last_error_kind = _error_kind(exc)
        logger.error("Cron job '%s' failed: %s", job.name, exc)

    job.last_run_ts = seams.time.time()
    # Stamped with the `last_run_ts` it describes: the Schedule page shows the
    # retry count only when the two match, so a cancelled run shows none.
    job.last_retry_count = retries
    job.last_retry_run_ts = job.last_run_ts

    # A one-shot "at" job is disabled after its run. A fire-time-denied one
    # too, or it would refire on every tick; it is parked, not deleted, so an
    # operator can re-enable it. A fire that never started stays due
    # (run_parks_one_shot).
    if run_parks_one_shot(job):
        job.enabled = False
