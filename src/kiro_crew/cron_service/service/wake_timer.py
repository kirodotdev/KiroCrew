"""When the scheduler wakes, and what a wake fires.

The timer is armed for the next due job, capped at the poll interval; a tick
refreshes the store under the lock, drains deferred removals and held run records,
and starts every due job as its own task. Under ``cron.dispatch = delivery`` it
keeps that housekeeping, at the poll interval, and starts no due job: only the
deliveries it queued (:mod:`~kiro_crew.cron_service.service.delivery`).

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_admission_deferring``, ``_admission_last_log``,
``_last_tick_ts``, ``_on_timer_running``, ``_timer_task``.

Instance fields read: ``_breaker_deferred``, ``_dir``, ``_jobs``, ``_load_failed``, ``_loop``,
``_path``, ``_pending_removals``, ``_running``, ``_seed_unread``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew import cron_inflight, host_timezone, shutdown_event
from kiro_crew.config.service_sections import CRON_DISPATCH_DELIVERY
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.schedule import (
    _TIMER_POLL_SECS,
    fired_cron_minute,
    next_wake_secs,
    schedule_identity,
)
from kiro_crew.cron_service.service.stall_breaker import _cut_unsettled
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.cron_service.store_location import CronStoreMigrationError

if TYPE_CHECKING:
    from kiro_crew.cron import CronService

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


# ── Timer ──


def _next_wake_secs(self: CronService) -> float | None:
    """Compute seconds until the next job should fire (:func:`~kiro_crew.cron_service.schedule.next_wake_secs`)."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    return next_wake_secs(self._jobs, self._claims, seams.time.time())


def _effective_delay(self: CronService) -> float:
    """Compute the actual timer delay, capped at poll interval.

    Ensures the timer always wakes within _TIMER_POLL_SECS to _sync()
    externally-added jobs, even when the next job is far in the future.
    """
    if self._claims_held or self._dispatch == CRON_DISPATCH_DELIVERY:
        # A due job stays due while claims are held, which would re-arm at zero
        # delay; the end of the hold re-arms the timer itself (hold_claims). Under
        # delivery nothing the timer could do runs a due job, so it stays due for good.
        return _TIMER_POLL_SECS
    delay = self._next_wake_secs()
    if delay is None:
        return _TIMER_POLL_SECS
    if self._admission_deferring and delay < _TIMER_POLL_SECS:
        # A critical-posture episode leaves deferred ``every``/``at``
        # jobs overdue (``last_run_ts`` untouched by design), which
        # would otherwise re-arm the timer at zero delay — a busy loop
        # of scans and admission probes on a host already under memory
        # pressure. Back off to the poll cadence: the episode is
        # re-evaluated (and deferred jobs fire) within one poll of
        # posture recovery.
        return _TIMER_POLL_SECS
    if self._breaker_deferred and delay < _TIMER_POLL_SECS:
        # While the breaker is pending, a withheld cut one-shot stays overdue: poll, do not spin.
        return _TIMER_POLL_SECS
    return min(delay, _TIMER_POLL_SECS)


def _arm_timer(self: CronService) -> None:
    # Creating or cancelling asyncio tasks is legal only on the loop thread.
    # Off the loop (a to_thread worker, or a CLI/test context) a task create
    # raises and a lone cancel would halt every job, so hand the arm to the
    # loop bound in create()/start() via call_soon_threadsafe. A loop-less
    # process (self._loop is None) has no scheduler to arm.
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        bound = self._loop
        if bound is not None and not bound.is_closed():
            bound.call_soon_threadsafe(self._arm_timer)
        return
    current = asyncio.current_task()
    # Never cancel the timer task from inside itself: the tick's `finally`
    # re-arms while it still runs, and a cancel would abort due jobs not yet
    # spawned. Skip the cancel and just create the replacement.
    #
    # A job's completion handler (_run_job_isolated) also re-arms, from its
    # own task, possibly while _on_timer is mid-sweep. Cancelling would abort
    # the sweep and a second task would double-fire, so drop this arm: the
    # tick's `finally` re-arms once the sweep is done.
    if self._on_timer_running and current is not self._timer_task:
        return
    if (
        self._dispatch == CRON_DISPATCH_DELIVERY
        and self._timer_task
        and not self._timer_task.done()
        and self._timer_task is not current
    ):
        # Under delivery every wait is the poll interval, so a re-arm would only push
        # the next tick back; runs ending less than one interval apart would then hold
        # the queued deliveries off for as long as they keep ending.
        return
    if self._timer_task and not self._timer_task.done() and self._timer_task is not current:
        self._timer_task.cancel()
    if not self._running:
        return
    delay = self._effective_delay()

    logger.debug("Cron: next timer in %.1fs", delay)

    async def _tick() -> None:
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=delay)
            return  # shutdown signaled
        except asyncio.TimeoutError:
            pass  # normal wake-up
        if self._running:
            try:
                await self._on_timer()
            except Exception:
                logger.exception("Cron timer error — will re-arm")
            finally:
                # Always re-arm, even after errors
                if self._running:
                    self._arm_timer()

    self._timer_task = asyncio.create_task(_tick())


def _tick_scan_locked(self: CronService, settling: frozenset[str] = frozenset()) -> list[CronJob]:
    """Locked store refresh + deferred-removal drain + snapshot. WORKER-THREAD ONLY.

    The tick's blocking work (lock spin, whole-file read + hash, deferred
    one-shot delete + save) runs here in a ``to_thread`` worker; the loop then
    runs the due-scan on the returned snapshot.

    Drains deferred removals BEFORE the snapshot so a finished
    ``delete_after_run`` job (see :meth:`defer_removal`) can never look due,
    even if ``_sync`` re-read it as enabled. On a busy store it returns the
    in-memory snapshot undrained; the next tick retries.
    """
    # A laptop that travels changes zone under a running gateway; this re-read
    # is what a "local" schedule follows. Here because this is the tick's one
    # worker-thread hop: the read is filesystem (or registry) I/O.
    host_timezone.refresh_host_timezone()
    drained: list[str] = []
    present = False
    try:
        with self._file_lock():
            self._sync()
            present = self._path.exists()
            drained = self._drain_pending_removals_locked(settling)
            self._save_held_run_records_locked()
    except CronStoreBusy:
        logger.debug("Cron timer tick: store busy, using in-memory snapshot")
    except CronStoreMigrationError:
        logger.warning(
            "Cron timer tick: the old-location store is not moved yet, using the in-memory snapshot"
        )
    except OSError as exc:
        logger.warning("Cron timer tick: store write failed, using in-memory snapshot: %s", exc)
    # Post-lock on purpose: the emit must never extend the store-lock hold
    # (see audit_one_shot_removal). Still on this worker thread, so the
    # queue append cannot block the event loop either.
    for jid in drained:
        self.audit_one_shot_removal(jid, "cron_deferred_drain")
    if self._breaker_deferred and not self._load_failed and present:
        # The breaker's last pass is still pending. Run it again before this snapshot,
        # so a run the crash cut is paused or filed before the due scan sees it.
        self._apply_loop_stall_breaker()
    if self._breaker_deferred:
        # Still pending: a job that lacks the park an executing run's cut calls for
        # (_cut_unsettled, the test that keeps the pass pending), its marker's owner
        # not known to be alive here, stays out of the due scan.
        try:
            markers = cron_inflight.read_markers(self._dir)
        except OSError:
            markers = []  # an unlistable marker directory withholds nothing
        cut = [m for m in markers if m.owner_alive() is not True]
        return [
            j for j in self._jobs if not any(m.job_id == j.id and _cut_unsettled(j, m) for m in cut)
        ]
    return list(self._jobs)


def _reread_store(service: CronService) -> None:
    """Refresh ``service._jobs`` from the store after the admission await. WORKER-THREAD ONLY.

    Every fault keeps the cached jobs and the tick goes on, as the scan's does.
    """
    try:
        service._synced_snapshot(True)
    except CronStoreBusy:
        logger.debug("Cron timer tick: store busy at the re-read, using in-memory snapshot")
    except CronStoreMigrationError:
        logger.warning(
            "Cron timer tick: the old-location store is not moved yet at the re-read, "
            "using the in-memory snapshot"
        )
    except OSError as exc:
        logger.warning("Cron timer tick: store re-read failed, using in-memory snapshot: %s", exc)


def _fires_at_critical(job: CronJob) -> bool:
    """Whether a due *job* fires while host memory is critical.

    A cron-expression job is due only in its minute, so holding it would lose it. A
    reminder (``notify_only``) sends its text and starts no agent, so holding it saves
    no memory and only brings it late.
    """
    return job.schedule.kind == "cron" or job.notify_only


async def _on_timer(self: CronService) -> None:
    """Fire due jobs as independent tasks (non-blocking).

    The locked store refresh + deferred-removal drain + snapshot is
    offloaded to a worker thread (:meth:`_tick_scan_locked`) so a large or
    slow ``crons.json`` can never freeze the gateway loop with the
    ``_sync()`` ``read_bytes()`` + blake2b hash on every tick (the
    ``no-blocking-call-on-event-loop`` rule). The mutation-free due-scan —
    which reads loop-owned ``self._claims`` — then runs on the loop
    against the returned snapshot.

    Brackets the whole body with ``self._on_timer_running`` so a job
    completing during any ``to_thread`` await below (the scan, the
    admission check and the store re-read after it) cannot have its ``_arm_timer()`` call cancel
    ``self._timer_task`` out from under this sweep — see ``_arm_timer``.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    self._on_timer_running = True
    try:
        if self._claims_held:
            # A restart's committed hold (hold_claims): claim nothing, and keep
            # the previous tick time so a cron minute passed now is caught up.
            return
        snapshot = await asyncio.to_thread(self._tick_scan_locked, self._settling_runs())
        if self._deliveries_opened and not self._deliveries_ready:
            # The start-time settle did not complete (a busy store, say): retried here
            # until it does, and deliveries answer retry meanwhile. Not before start()
            # opened it: the loop-stall breaker runs first, and its hold must be known.
            await self._settle_opening()
        if self._dispatch == CRON_DISPATCH_DELIVERY:
            # A cloud scheduler owns the time: the tick keeps its housekeeping above,
            # files the rows decisions owe, and starts only deliveries it accepted while
            # there was no room, so every run here maps to one delivery
            # (cron_service.service.delivery).
            if any("note" in c for j in snapshot for c in j.delivery_claims):
                await asyncio.to_thread(self._settle_delivery_rows)
            await self._settle_ended_deliveries()
            if self._seed_unread:
                await asyncio.to_thread(self._retry_unread_seeds)
            await self._start_queued_deliveries()
            return
        now = seams.time.time()
        # A cron minute between the previous tick and this one is due late (is_due).
        since, self._last_tick_ts = self._last_tick_ts, now
        due = [
            j
            for j in snapshot
            if j.enabled and j.id not in self._claims and self._is_due(j, now, since)
        ]

        # An empty due-scan can only end the tick when no deferral episode is
        # in progress: the recovery log (below) must still fire on a quiet
        # tick, otherwise an episode that ends during a lull is never closed.
        if not due and not self._admission_deferring:
            return

        # While host memory is CRITICAL, defer this tick's ``every``/``at``
        # firings (verdict computed off-loop). Deferral is stateless: those
        # kinds stay due, so they fire on the first admitted tick. A
        # cron-expression job is due only in its minute and would be lost, so
        # it runs anyway, and so does a reminder, which starts no agent.
        # Manual runs skip this scan. Fails open on unknown
        # posture; the INFO log fires once per episode, then every 15 minutes.
        decision = await asyncio.to_thread(seams.admission_check)

        # Another process (the CLI) may have removed, paused or rescheduled a
        # due job in the store during that await, and self._jobs sees it only
        # at a store read. Re-read the store off the loop before the re-check
        # below. A store that cannot be read leaves the cached jobs, as the
        # tick scan above does.
        if due:
            await asyncio.to_thread(_reread_store, self)

        # The await yielded the loop: a manual run may have claimed or finished
        # a job, and a job may have been edited or disabled. Rebuild the due
        # list from the LIVE jobs and re-check before the deferral split, so a
        # stale schedule kind or definition is never used and a finished manual
        # run is not fired twice. Reuse the scan-time ``now`` so a minute
        # boundary crossed during the await cannot drop a due cron occurrence.
        live_by_id = {j.id: j for j in self._jobs if j.enabled}
        due = [
            live_by_id[j.id]
            for j in due
            if j.id in live_by_id
            and j.id not in self._claims
            and j.id not in self._pending_removals
            and self._is_due(live_by_id[j.id], now, since)
        ]

        if not decision.admitted:
            deferred = [j for j in due if not _fires_at_critical(j)]
            due = [j for j in due if _fires_at_critical(j)]
            now_mono = seams.time.monotonic()
            if not self._admission_deferring:
                self._admission_deferring = True
                self._admission_last_log = now_mono
                logger.info(
                    "Cron: deferring interval/one-shot firings (%d deferred "
                    "this tick; cron-expression jobs and reminders run normally) — %s "
                    "(re-logged every 15 min while the episode lasts)",
                    len(deferred),
                    decision.reason,
                )
            elif now_mono - self._admission_last_log >= 900.0:
                self._admission_last_log = now_mono
                logger.info(
                    "Cron: STILL deferring interval/one-shot firings (%d "
                    "deferred this tick) — %s",
                    len(deferred),
                    decision.reason,
                )
            else:
                logger.debug("Cron: still deferring %d scheduled job(s)", len(deferred))
        elif self._admission_deferring:
            self._admission_deferring = False
            logger.info("Cron: memory posture recovered — resuming scheduled firings")

        if self._claims_held:
            # The hold was taken during an await above. The jobs stay due, and
            # this tick does not count as seen, so its cron minute is caught up.
            self._last_tick_ts = since
            return

        if not due:
            return

        # Fire each job independently — one hung job never blocks others.
        # The claim taken here is handed to the task rather than read back
        # by it: see _run_job_isolated.
        for j in due:
            claim = self._claim_run(j.id, "scheduled")
            # The occurrence this fire is for (a late tick's is the minute it skipped),
            # kept by the run's merge or, for a run a hard exit cut, from its marker:
            # after a switch to a cloud scheduler, its delivery is then already decided
            # (``delivery._same_cron_slot``).
            fired = fired_cron_minute(j, now, since)
            if fired is None and j.schedule.kind == "every":
                # An interval has no grid: the fire's own time names its occurrence.
                fired = now
            if fired is not None:
                j.last_fired_occurrence = fired
                j.last_fired_schedule = schedule_identity(j)
            claim.task = asyncio.create_task(self._run_job_isolated(j, claim))
    finally:
        self._on_timer_running = False
