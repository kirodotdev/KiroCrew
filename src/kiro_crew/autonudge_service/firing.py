"""One tick: its terminal bounds, the fire, its bookkeeping and the re-arm.

:func:`_timer` is the body of every loop's timer task. Past its sleep it admits the
callback under a multi-write mutation lease for the writes its own task makes, and
:func:`_run_timer_callback` then applies the kill switch and
the terminal bounds in their fixed order (cycle cap, approval hold, runtime budget,
start-failure stand-down) before a turn can be spent, lets the gate decide a quiet
tick, and runs :func:`_run_fire_cycle` inside the loop's fire window, whose settlement
(:func:`_settle_fire_cycle`, then :func:`_finish_fire_cycle`) charges a delivered turn
exactly once, keeps a refused turn owed and decides the re-arm.
:func:`fire_now` brings the next cycle forward through that same body.

Its functions are :class:`~kiro_crew.autonudge.AutoNudgeService` methods: each is bound
on the class by name and runs against the service's state through ``self``, and a call
to any other service method goes through ``self`` too, so a patch on the instance
reaches it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import probes, shutdown_event
from kiro_crew.autonudge_service.gate import (
    _WAKE_FOLLOWUP_TICKS,
    _delivery_basis,
    _DeliveryBasis,
    _failure_streak,
    _note_ledger_wake,
    _record_delivered_reading,
    _record_delivered_revision,
)
from kiro_crew.autonudge_service.memory_hold import holds_for_critical_memory
from kiro_crew.autonudge_service.model import (
    _CONSECUTIVE_FAILURE_STANDDOWN_AFTER,
    _START_FAILURE_BACKOFF_AFTER,
    _START_FAILURE_STANDDOWN_AFTER,
    CLAIM_UNSAVED_REASON,
    CONSECUTIVE_FAILURE_REASON,
    PERSON_WAIT_EXPIRED,
    PERSON_WAIT_HOLD,
    SERVICE_SHUTTING_DOWN_MESSAGE,
    SESSION_START_FAILURE_REASON,
    STOP_SENTINEL_REASON,
    SUBJECT_READ_SECS,
    NudgeAdmissionRefused,
    NudgeLoop,
    _MutationAdmission,
    credit_held_runtime,
    hold_span,
    is_channel_key,
    is_structured_monitor_loop,
    note_hold_start,
    person_wait_expires_at,
    person_wait_has_expired,
    runtime_budget_exceeded,
    runtime_elapsed,
)
from kiro_crew.autonudge_service.subject_reads import (
    hold_tick,
    settle_conflict_wake,
    sleep_until_cycle,
)
from kiro_crew.autonudge_service.timers import (
    _ACTING_TIMER,
    _REARM_BACKOFF_MAX_SHIFT,
    _REARM_BACKOFF_SECS,
    _REARM_MAX_BACKOFF_SECS,
    _current_task_or_none,
    _drained_bookkeeping,
    _holds_for_a_person,
    _valid_stamp,
)
from kiro_crew.metrics import monitor_loops as monitor_loop_metrics

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


async def _tick_update(svc: AutoNudgeService, loop_id: str, **changes: Any) -> NudgeLoop | None:
    """Apply one of the running tick's own updates to its loop.

    ``update`` mutates in a shielded task of its own, which copies the caller's context
    when it is created. Bound here, :data:`_ACTING_TIMER` names the calling task in that
    copy, so ``_cancel_timer`` retires the tick's registration without cancelling the
    tick while it awaits the update. The previous value is restored before returning,
    so nothing else the tick runs or spawns (an agent turn started from ``_on_fire``)
    carries the binding, and a direct ``await svc._timer(...)`` leaves its caller's
    context as it found it.
    """
    token = _ACTING_TIMER.set(_current_task_or_none())
    try:
        return await svc.update(loop_id, **changes)
    finally:
        _ACTING_TIMER.reset(token)


async def _timer(self: AutoNudgeService, loop: NudgeLoop, delay: float | None = None) -> None:
    # A re-armed timer may inherit the detached transaction's owner context and
    # its submission token. This task starts a new callback lifetime, so it must
    # not retain that chain or count its writes toward that transaction.
    self._admitted_transaction_owner.set(None)
    self._admitted_transaction_submissions.set(None)
    # A loop due at boot waits its turn ahead of the countdown: the countdown itself
    # can end early on a subject read, which would undo the boot pacing.
    try:
        await self._boot_pacer.wait_turn(loop.id)
        await sleep_until_cycle(self, loop, loop.idle_secs if delay is None else delay)
    except asyncio.CancelledError:
        return
    if shutdown_event.is_set():
        return
    # The post-sleep boundary is the admission point: a callback that crosses it
    # before shutdown closes admission owns a multi-write lease for the writes its
    # own task makes. It is NOT a drained owner while it probes or delivers --
    # ``shutdown()`` cancels it like a dormant timer -- and the lease is what lets
    # the bookkeeping a cancelled delivery performs on its way out still commit.
    # Bookkeeping a delivery already earned registers the task for the drain
    # itself (``_drained_bookkeeping``). One that wakes after closure does nothing.
    try:
        admission = self._admit_mutation(allow_multiple_persistence=True)
    except NudgeAdmissionRefused:
        return
    owner = _current_task_or_none()
    if owner is not None:
        self._running_callbacks.add(owner)
    token = self._mutation_admission.set(admission)
    try:
        await self._run_timer_callback(loop)
    finally:
        self._mutation_admission.reset(token)
        # A re-armed timer copied this context while the lease still named the
        # current task. The copied context may retain the lease, but the lease
        # must not retain every completed timer task in the re-arm chain.
        admission.owner_task = None
        if owner is not None:
            self._running_callbacks.discard(owner)


async def _run_timer_callback(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Run one admitted post-sleep callback through durable bookkeeping."""
    # Reset first: a held tick is never a pushed one (pushes are exempt from the hold),
    # and a mark left by an earlier tick would make a cancel of this one owe a push.
    self._pushed_running.discard(loop.id)
    # Ahead of everything else: a held tick re-arms itself and must leave the push
    # marks and the owed boot replay below for the tick that does run.
    if await holds_for_critical_memory(self, loop):
        return
    # Whether THIS tick is one a worker's push armed. Moved off the armed-timer mark
    # the moment the tick starts, so a push landing from here on is news this tick may
    # not see and is free to arm the next one; and reset on every tick, so a tick that
    # returns early below leaves nothing for a later scheduled tick to inherit.
    if loop.id in self._pushed_ticks:
        self._pushed_ticks.discard(loop.id)
        self._pushed_running.add(loop.id)
    # A tick has started: it settles any boot replay this loop owed.
    self._boot_replays.discard(loop.id)
    # Reached before either dispatch: a fire settles through the same refused writer,
    # so an unattended turn would go out with no restart able to tell that it had.
    if self._store.load_refused:
        logger.error(
            "AutoNudge: not firing loop %s -- persistence is refused, so a delivered "
            "cycle could not be recorded; fix the store and restart",
            loop.id,
        )
        return
    if is_structured_monitor_loop(loop):
        assert loop.monitor is not None
        waiting_for_terminal_completion = self._waits_for_terminal_completion(loop)
        if not loop.active and not waiting_for_terminal_completion:
            return
        if self._on_monitor_tick is None:
            if waiting_for_terminal_completion:
                await self.record_monitor_completion_evidence_unavailable(
                    loop.id,
                    loop.monitor.last_wake_fingerprint,
                    now=time.time(),
                )
                return
            # A structured record must never fall through to legacy prompt
            # delivery when its typed controller is unavailable.
            await self._deactivate_unwired_monitor(loop.id)
            return
        self._firing.add(loop.id)
        try:
            await self._on_monitor_tick(loop)
        except Exception:
            logger.exception("structured monitor tick failed for %s", loop.id)
        finally:
            self._firing.discard(loop.id)
            self._rearm_pending.discard(loop.id)
            if (
                (loop.active or self._waits_for_terminal_completion(loop))
                and loop.id in self._loops
                and loop.next_due_ts > 0
            ):
                self._arm_from_deadline(loop)
        return
    # Kill switch: sentinel file present? The goal is finished, so the record is
    # KEPT under its own reason rather than removed: a removed row left the goal
    # popover on its empty form with nothing saying the goal was met. The file
    # stays where it was written -- the next default-sentinel arm on this slot
    # removes it inside its add transaction, before the new loop's timer is armed
    # (``mutations._retire_stale_stop_sentinel``), and an inactive loop's timer is
    # never armed, so the stale file can kill nothing in between. No
    # ``expired`` here: that event says the loop stopped SHORT of its goal, and
    # this stop is the agent reporting the goal reached.
    sentinel_found = False
    if loop.stop_sentinel_path:
        sentinel_found = await asyncio.to_thread(Path(loop.stop_sentinel_path).exists)
    if sentinel_found:
        logger.info("AutoNudge: stop sentinel found for %s — deactivating loop", loop.id)
        await _tick_update(self, loop.id, active=False, stopped_reason=STOP_SENTINEL_REASON)
        return
    # Remote dispatch (preview): pull this board's remote worker reports first, so the
    # hold and the gate below read them on this tick. A board with no remote item, or
    # a build with no puller, makes no peer call.
    await self._pull_remote_reports(loop)
    # The person-wait HOLD, ahead of both bounds: a work-ledger watch whose open items
    # all wait on a person, unchanged since its last delivered turn, has nothing to
    # read. Held, it fires no turn, takes no floor turn (the gate below is never
    # reached), and is neither extended nor stopped by a spent bound. A hold the agent
    # DECLARED (``declare_person_wait``) fires nothing either: its held tick reads the
    # one pull request the loop names (``subject_reads.hold_tick``), so a merge or a
    # close settles it, and a person's return (``release_approval_hold``) or the
    # agent's own release resumes it. It is bounded too (``person_wait_expires_at``):
    # a tick that reaches the expiry ends the hold with its span charged to the
    # runtime budget and goes on down the ordinary path, where the bounds apply and,
    # when none is spent, a cycle fires.
    if loop.person_wait_declared and loop.waiting_on_person:
        expires_at = person_wait_expires_at(loop)
        if expires_at is None or time.time() < expires_at:
            await hold_tick(self, loop)
            return
        if not await _expire_person_wait(self, loop):
            # Still held as the store has it (a refused write), or ended meanwhile by
            # a release that arms the loop itself. A held loop retries the expiry one
            # read interval out rather than spinning on an instant already past.
            if loop.active and self._loops.get(loop.id) is loop and _holds_for_a_person(loop):
                self._arm_timer(loop, delay=SUBJECT_READ_SECS)
            return
    if await self._holds_for_person_wait(loop):
        return
    # Cycle cap reached?
    if loop.max_cycles and loop.cycle_count >= loop.max_cycles:
        if await self._extend_for_open_ledger(loop, "max_cycles"):
            return
        logger.info("AutoNudge: loop %s reached max_cycles — deactivating", loop.id)
        await _tick_update(self, loop.id, active=False, stopped_reason="cycle_cap")
        # Reaching max_cycles is not a successful finish, and an ``updated`` event
        # alone looks like a user pressing Stop, so ``expired`` lets an observer
        # notify the user. Emitted after the update so a subscriber sees the final
        # deactivated state; a separate kind so benign updates never notify.
        self._emit("expired", loop)
        return
    # The approval hold sits between the two bounds. After the cycle cap, because a
    # held loop spends no cycles. Before the runtime budget, because that clock keeps
    # running while nobody answers; the held time is handed back on release
    # (``release_approval_hold``). A stalled approval (``notify_approval_stalled``)
    # would only be declined again, so the tick fires nothing. A held gated loop still
    # reads the pull request it names, so one that ended during the hold settles the
    # loop (``subject_reads.hold_tick``, which re-arms it one read interval out); any
    # other held loop arms nothing, and the release re-arms it once a person is back.
    if loop.approval_stalled:
        logger.debug(
            "AutoNudge: loop %s is paused for approval -- not firing cycle %d",
            loop.id,
            loop.cycle_count + 1,
        )
        await hold_tick(self, loop)
        return
    # Runtime budget: checked after the cycle cap (both spent -> the cap wins) and
    # before the fire, so a spent budget never buys one more turn. Same terminal
    # shape as the cap: deactivate and emit ``expired``.
    if runtime_budget_exceeded(loop):
        if await self._extend_for_open_ledger(loop, "max_runtime_secs"):
            return
        logger.info(
            "AutoNudge: loop %s exceeded max_runtime_secs=%d — deactivating",
            loop.id,
            loop.max_runtime_secs,
        )
        await _tick_update(self, loop.id, active=False, stopped_reason="runtime_budget")
        self._emit("expired", loop)
        return
    # Cycles that never reach a model session (``notify_cycle_start_failed``): a turn
    # that dies on ``session/new`` repeats on every interval. Past the stand-down
    # threshold the loop deactivates and emits ``expired``; below it the wake is
    # deferred with a delay that grows per failure, capped by the loop's interval.
    # One landed turn clears the streak.
    if loop.consecutive_start_failures >= _START_FAILURE_STANDDOWN_AFTER:
        logger.warning(
            "AutoNudge: loop %s stood down — %d consecutive cycles never got "
            "a model session, so cycle %d would spend a turn to fail the same "
            "way; it stays inspectable and can be resumed once the host "
            "recovers",
            loop.id,
            loop.consecutive_start_failures,
            loop.cycle_count + 1,
        )
        self._start_failure_deferred.pop(loop.id, None)
        await _tick_update(self, loop.id, active=False, stopped_reason=SESSION_START_FAILURE_REASON)
        self._emit("expired", loop)
        return
    if loop.consecutive_start_failures >= _START_FAILURE_BACKOFF_AFTER:
        # One deferral per streak value, then fire again. The streak only grows on a
        # delivered cycle, so deferring every wake would freeze it below the
        # stand-down threshold and poll forever.
        already = self._start_failure_deferred.get(loop.id)
        if already != loop.consecutive_start_failures:
            self._start_failure_deferred[loop.id] = loop.consecutive_start_failures
            shift = min(
                loop.consecutive_start_failures - _START_FAILURE_BACKOFF_AFTER,
                _REARM_BACKOFF_MAX_SHIFT,
            )
            backoff = min(
                _REARM_BACKOFF_SECS * (2**shift),
                _REARM_MAX_BACKOFF_SECS,
                loop.idle_secs,
            )
            logger.info(
                "AutoNudge: loop %s deferring cycle %d by %gs — %d consecutive "
                "cycles never got a model session",
                loop.id,
                loop.cycle_count + 1,
                backoff,
                loop.consecutive_start_failures,
            )
            self._arm_timer(loop, delay=backoff)
            return
    # Cycles that reached a session but ended ``error`` or ``timeout``
    # (``notify_cycle_failed``). None of the bounds above catches them, so without
    # this a loop burns its whole cycle cap producing nothing. No deferral tier: a
    # failed turn already spent its own time, and the threshold lets a couple of
    # transient errors through. One landed turn clears the streak; stand-down
    # deactivates and emits ``expired`` like the other bounds.
    if loop.consecutive_failed_cycles >= _CONSECUTIVE_FAILURE_STANDDOWN_AFTER:
        logger.warning(
            "AutoNudge: loop %s stood down — %d consecutive cycles failed with "
            "nothing landing between them, so cycle %d would spend a turn to fail "
            "the same way; it stays inspectable and can be resumed once the cause "
            "clears",
            loop.id,
            loop.consecutive_failed_cycles,
            loop.cycle_count + 1,
        )
        await _tick_update(self, loop.id, active=False, stopped_reason=CONSECUTIVE_FAILURE_REASON)
        self._emit("expired", loop)
        return
    # Fire. Update state only if the callback reports actual delivery —
    # otherwise skipped nudges (e.g. slot mid-turn) inflate cycle_count and
    # prematurely trip max_cycles. Missing callback → nothing to deliver.
    if self._on_fire is None:
        return
    # Probe gate: a quiet tick returns here having cost one bounded subprocess and
    # no model call. A loop with no monitor, no probe, or a failed probe falls
    # through to the fire, so a missing gate never silences a loop. Because
    # ``cycle_count`` only advances on a delivered fire, ``max_cycles`` counts
    # delivered turns (floor, fallback and follow-up included), not ticks.
    #
    # An exception escaping the gate is treated as "not quiet" and fires. Letting it
    # escape would kill the timer task and leave the loop active with nothing to
    # wake it; skipping the tick would mute a gate that raises every time.
    try:
        tick_is_quiet = await self._monitor_tick_is_quiet(loop)
    except Exception:  # noqa: BLE001 - an escape here would kill the timer
        logger.exception(
            "AutoNudge: probe gate failed for loop %s -- treating the tick "
            "as not quiet and firing",
            loop.id,
        )
        tick_is_quiet = False
    pushed = loop.id in self._pushed_running
    self._pushed_running.discard(loop.id)
    if tick_is_quiet:
        # A quiet tick must re-arm itself: the delivered paths re-arm through
        # notify_turn_complete or the fire cycle's exit, and a quiet tick reaches
        # neither. Self-re-arm from the running timer is supported (_cancel_timer
        # refuses to cancel the current task). Only while the loop is live and
        # registered: a terminal verdict also answers quiet after deactivating the
        # loop, and re-arming it would poll a merged pull request forever.
        if loop.active and loop.id in self._loops:
            # Counted inside this guard: a terminal tick is already recorded on
            # ``kirocrew.autonudge.loops.stopped``. Counted here, not in the gate,
            # because the gate is also read on paths that fire; the fire-side
            # counterpart is in ``_run_fire_cycle``.
            monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_QUIET)
            now = time.time()
            fresh = now + loop.idle_secs
            previous_due = loop.next_due_ts
            if pushed and loop.next_due_ts > now:
                # A tick a worker's push brought forward is extra: keep the earlier
                # deadline so a quiet push never delays the scheduled check.
                loop.next_due_ts = min(loop.next_due_ts, fresh)
            else:
                loop.next_due_ts = fresh
            self._persist_soon()
            self._arm_from_deadline(loop)
            # The dashboard learns a deadline only from a state frame; without one
            # its countdown reads "due" once the old deadline passes.
            if loop.next_due_ts != previous_due and self._loops.get(loop.id) is loop:
                self._emit("updated", loop)
        return
    self._firing.add(loop.id)
    try:
        await self._run_fire_cycle(loop)
    finally:
        self._firing.discard(loop.id)
        # A re-arm requested during the fire window was deferred so it would not
        # cancel this task mid-persist; apply it now, or a dashboard loop is left
        # with no timer. A pull-forward refused in the window is applied here at
        # delay zero (the in-flight cycle read the ledger before the worker's
        # write), and it supersedes a deadline re-arm, which would drop the news.
        pulled_forward = loop.id in self._pulled_forward
        self._pulled_forward.discard(loop.id)
        if loop.id in self._rearm_pending or pulled_forward:
            self._rearm_pending.discard(loop.id)
            if loop.active and loop.id in self._loops:
                if pulled_forward:
                    self._arm_timer(loop, delay=0.0)
                    self._pushed_ticks.add(loop.id)
                else:
                    # The deferred turn-end re-arm: announce the deadline it sets,
                    # as ``notify_turn_complete`` does when nothing defers it.
                    self._arm_and_announce_deadline(loop)


async def _settle_refused_claim(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    claim_from: int,
    claim_ts: float,
    claimed_ts: float,
    admission: _MutationAdmission | None,
) -> None:
    """Release a refused turn's claim, or record it undelivered and stop the loop.

    *admission* is the firing timer's lease: this runs in its own task, which a
    lease naming the timer as its owner would not otherwise authorize once
    shutdown closes admission.
    """
    loop.last_fire_ts = claim_ts
    svc._store.delivering_claim.pop(loop.id, None)
    try:
        await svc._persist_locked(admission=admission)
    except Exception as exc:
        # Keep the claim so the marker stays on disk rather than reading as released,
        # and keep its clock with it: memory and the retained marker must not disagree.
        svc._store.delivering_claim[loop.id] = (claim_from + 1, claimed_ts)
        loop.last_fire_ts = claimed_ts
        svc._store.undelivered_claim.add(loop.id)
        # The loop stops, in the qualifier's own write, under a reason the popover can show,
        # instead of reading as running with nothing armed. Shown whatever that write
        # returns: the store's refusal is why it stopped, and a restart that misses the
        # stop loads the claim as ``interrupted_cycle``, paused too.
        stopped = loop.active
        if stopped:
            loop.active, loop.next_due_ts, loop.stopped_reason = False, 0.0, CLAIM_UNSAVED_REASON
        try:
            await svc._persist_locked(admission=admission)
        except Exception as qualifier_error:
            logger.error(
                "AutoNudge: loop %s could not release its cycle claim (%s) nor record "
                "it undelivered (%s) -- re-activation will charge the owed cycle",
                loop.id,
                exc,
                qualifier_error,
            )
        else:
            logger.warning(
                "AutoNudge: loop %s could not release its cycle claim (%s) -- "
                "recorded as undelivered",
                loop.id,
                exc,
            )
        if stopped and svc._loops.get(loop.id) is loop:
            svc._emit("updated", loop)


async def _run_fire_cycle(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Fire once, then persist bookkeeping and decide the re-arm.

    Runs entirely inside the caller's ``_firing`` window so a concurrent
    ``update()`` never cancels this task between delivery and persistence.
    Gateway shutdown is the one canceller that may cut the delivery itself, and a
    terminal settlement's provider re-probe after it; the bookkeeping on either
    side of that re-probe is drained instead (:func:`_settle_fire_cycle`,
    :func:`_finish_fire_cycle`).
    """
    if self._on_fire is None:
        return
    # Not one delivery after closure: shutdown cancels a delivering callback, and
    # a callback it drained for bookkeeping must not start another turn.
    if not self._accepting_mutations:
        return
    # The caller's fire window stays open through the post-delivery bookkeeping,
    # not just the callback, so a concurrent update() cannot cancel this task
    # before the delivered cycle is persisted.
    # Read before the dispatch, which is a long await an owner can re-aim the loop
    # inside; see ``_record_delivered_reading``.
    delivery_basis = _delivery_basis(loop)
    # Recorded WITHOUT charging the count, so a cap is never spent by a turn that may
    # not have landed. ``LoopStore`` carries it into every payload.
    # Staged under the lock: a cancel while waiting for it must leave no claim in
    # memory for another writer to save without the undelivered marker.
    async with self._lock:
        # A pause, removal or shutdown can land while this waits for the lock.
        if not self._accepting_mutations or not loop.active or self._loops.get(loop.id) is not loop:
            return
        claim_from = loop.cycle_count
        claim_ts = loop.last_fire_ts
        loop.last_fire_ts = time.time()
        claimed_ts = loop.last_fire_ts
        self._store.delivering_claim[loop.id] = (claim_from + 1, claimed_ts)
        superseded_claim = self._store.unreconciled_claim.pop(loop.id, None)
        # The marker belongs to the cycle that set it. A re-arm after a failed release would
        # otherwise label THIS turn as never sent, so a crash after it lands replays it.
        self._store.undelivered_claim.discard(loop.id)
        try:
            await self._write_monitor_snapshot_locked()
        except asyncio.CancelledError:
            # The write above may have COMMITTED this claim while delivery never ran.
            # Say so on disk, or re-activation charges a turn nobody received.
            self._store.undelivered_claim.add(loop.id)
            try:
                await self._write_monitor_snapshot_locked()
            except asyncio.CancelledError:
                pass
            raise
        except Exception:
            loop.last_fire_ts = claim_ts
            self._store.delivering_claim.pop(loop.id, None)
            if superseded_claim is not None:
                self._store.unreconciled_claim[loop.id] = superseded_claim
            logger.error(
                "AutoNudge: not firing loop %s -- the cycle claim could not be persisted, "
                "so a delivered turn would repeat after a restart",
                loop.id,
                exc_info=True,
            )
            return
    # Before the await: the turn carrying a wake can fail before delivery returns.
    sent_streak = _failure_streak(loop)
    callback_raised = False
    try:
        delivered = await self._on_fire(loop)
    except Exception:
        delivered = False
        callback_raised = True
        # Full traceback only on the first failure of a streak; subsequent
        # failures stay at debug so a permanently-wedged callback can't spam
        # a traceback every re-arm.
        if self._rearm_fail_count.get(loop.id, 0) == 0:
            logger.exception("AutoNudge fire callback failed for %s", loop.id)
        else:
            logger.debug(
                "AutoNudge fire still failing for %s (streak=%d)",
                loop.id,
                self._rearm_fail_count.get(loop.id, 0) + 1,
            )
    # The tick's verdict, counted once before any early exit below. ``failed`` (a
    # defect) and ``refused`` (the slot was mid-turn) stay apart so a wedged callback
    # is not mistaken for a busy session. A refusal counts only while the loop is
    # live: a callback that removed the loop is already counted on ``loops.stopped``.
    if callback_raised:
        tick_outcome: str | None = monitor_loop_metrics.OUTCOME_FAILED
    elif delivered:
        tick_outcome = monitor_loop_metrics.OUTCOME_DELIVERED
    elif loop.active and loop.id in self._loops:
        tick_outcome = monitor_loop_metrics.OUTCOME_REFUSED
    else:
        tick_outcome = None
    if tick_outcome is not None:
        monitor_loop_metrics.record_tick(loop, tick_outcome)
    await self._settle_fire_cycle(
        loop, delivered, delivery_basis, claim_from, claim_ts, claimed_ts, sent_streak
    )
    if not delivered:
        return
    monitor = loop.monitor
    if monitor is not None and monitor.terminal_delivered:
        # Between the two drained sections, never inside one: shutdown cancels this
        # provider re-probe with the callback instead of waiting on it.
        await self._settle_delivered_terminal(loop)
    await self._finish_fire_cycle(loop)


@_drained_bookkeeping
async def _settle_fire_cycle(
    self: AutoNudgeService,
    loop: NudgeLoop,
    delivered: bool,
    delivery_basis: _DeliveryBasis | None,
    claim_from: int,
    claim_ts: float,
    claimed_ts: float,
    sent_streak: int,
) -> None:
    """Charge and persist one fire whose delivery has returned; re-arm a refused one.

    Drained bookkeeping: entered with no await after ``_on_fire`` returns, so a
    shutdown either cut the delivery before it or finds this task registered and
    drains it, and the delivered cycle reaches the store. An owed terminal turn
    that landed leaves here durably marked delivered, ahead of its re-probe.
    ``delivery_basis`` is the pull-request reading the fire body took before the
    dispatch (:func:`gate._delivery_basis`), recorded here on a delivered turn so a
    repeat of the same short reading can be held instead of delivered again.
    ``sent_streak`` is the failure streak read before the dispatch, the baseline
    of a delivered work-ledger wake's retry (:func:`gate._note_ledger_wake`).
    """
    # A refused cycle leaves an ungated loop's conflict wake owed; a delivered one answers it.
    settle_conflict_wake(loop, delivered)
    claimed_wake = loop.id in self._pending_monitor_wake
    # Taken, not merely tested: the claim carries the wake's own text, and the
    # re-owe below has to put the same text back rather than an empty one.
    claimed_briefs = self._pending_monitor_wake.pop(loop.id, "")
    claimed_floor = loop.id in self._pending_floor_tick
    self._pending_floor_tick.discard(loop.id)
    if claimed_wake and loop.monitor is not None:
        # Delivery is settled either way now -- landed or refused -- so the doubt
        # the wake carried across the fire is discharged here. A debounced write
        # is enough: this process survived, and a lost clear only costs one extra
        # fire on the next tick.
        loop.monitor.poll_in_flight = False
        self._persist_soon()
    if not delivered and loop.monitor is not None and loop.id in self._loops:
        # A refused fire must not consume the tick that earned it. The kernel has
        # already deduped the observation, so the next tick would judge it quiet
        # and lose the wake. One gate-free tick makes it retry the delivery; set,
        # not incremented, so a callback that always refuses gains no unbounded
        # bypass.
        loop.monitor.followup_ticks = _WAKE_FOLLOWUP_TICKS
        if claimed_wake:
            # Keep the wake owed, with its text: the retry skips the probe, so the
            # briefs cannot be rebuilt, and without the claim the delivered wake
            # would be missing from ``wakes``. The charge happens once, where
            # delivery is confirmed, so re-owing cannot double-charge.
            self._pending_monitor_wake[loop.id] = claimed_briefs
        if claimed_floor:
            # Same reasoning: a refused floor delivery spent nothing, so the charge
            # stays owed rather than being recorded or dropped.
            self._pending_floor_tick.add(loop.id)
        self._persist_soon()
    if delivered:
        # Before the settlement below: a re-raised ``CancelledError`` there leaves
        # like a return, after the terminal write drains, so the finished loop's
        # last turn would go uncounted.
        self._rearm_fail_count.pop(loop.id, None)
        loop.cycle_count += 1
        loop.last_fire_ts = time.time()
        # What this turn's ledger looked like, read at the top of its tick: the
        # person-wait hold compares later ticks against it. Read BEFORE the turn,
        # so a write that lands during it counts as news for the next tick.
        tick_fp = self._ledger_tick_fp.pop(loop.id, None)
        if tick_fp is not None:
            loop.ledger_seen_fp = tick_fp
        # The turn really went out, so the verdict that asked for it can now be
        # labelled by what that turn does. Stamped HERE and nowhere earlier, for the
        # same reason the flag below is cleared here: a refused fire, a timer the
        # owner's own input cancelled, and a busy slot all settle nothing, and a row
        # marked delivered in any of those cases would be handed the actions of
        # whatever turn finishes next.
        self._confirm_judge_delivery(loop)
        if loop.judge_wake_pending:
            # The owed judge wake landed, so the doubt it carried across the fire is
            # discharged -- here and nowhere earlier, because a refused fire settles
            # nothing and must leave the turn owed. A debounced write is enough: this
            # process survived, and a lost clear costs one extra fire rather than a
            # missed one, which is the direction to be wrong in.
            loop.judge_wake_pending = False
            self._persist_soon()
    else:
        # The re-arm below only promises a fresh countdown, so a claim left on disk here
        # reads as a turn of unknown fate and re-activation would charge it.
        settlement = asyncio.ensure_future(
            _settle_refused_claim(
                self,
                loop,
                claim_from,
                claim_ts,
                claimed_ts,
                self._effective_admission(None),
            )
        )
        settle_cancelled = False
        while not settlement.done():
            try:
                await asyncio.shield(settlement)
            except asyncio.CancelledError:
                settle_cancelled = True
        settlement.result()
        if settle_cancelled:
            raise asyncio.CancelledError
    if delivered and loop.monitor is not None and loop.monitor.terminal_pending:
        # Delivery and settlement are separate durable states. Move the owed outcome
        # into ``terminal_delivered`` and persist it before the shared helper's single
        # provider re-probe, so a restart can finish settlement without repeating the
        # channel turn, and a gateway that predates the field reads nothing owed.
        monitor = loop.monitor
        monitor.terminal_delivered = monitor.terminal_pending
        monitor.terminal_pending = ""
        # A fresh delivery earns its own settlement-only re-probes.
        self._terminal_reprobe_unknowns.pop(loop.id, None)
        try:
            await self._persist_locked()
        except Exception:
            logger.exception(
                "AutoNudge: could not persist terminal delivery for %s -- "
                "keeping the delivered marker in memory for the cycle persist",
                loop.id,
            )
    if claimed_wake and delivered and loop.monitor is not None:
        # The turn happened, so it is a wake, and only now does the agent own
        # work the probe cannot see -- which is what the follow-up allowance
        # protects. A refused fire falls through here uncharged.
        #
        # No persist call of its own: the delivered path below reaches
        # ``await self._persist_locked()`` with no await in between, so these
        # counters are already in the state that write serialises -- and that
        # write is the stronger one, since it holds the lock and cannot be
        # clobbered by a concurrent update()'s snapshot.
        loop.monitor.wakes += 1
        # Not for a work-ledger watch. Its next news is a worker's report, and that
        # report pulls the loop forward by itself, so a free tick here only buys an
        # idle turn. The gate re-delivers instead when this woken turn fails.
        if loop.monitor.kind != probes.WORK_LEDGER:
            loop.monitor.followup_ticks = _WAKE_FOLLOWUP_TICKS
        else:
            _note_ledger_wake(self, loop, sent_streak)
    if delivered and claimed_floor and loop.monitor is not None:
        # The floor's turn happened. No follow-up allowance goes with it: the floor
        # exists to break a silence, not to protect work the agent had already
        # started, so there is nothing in progress for a bypassed tick to shield.
        loop.monitor.floor_ticks += 1
        # And the durable debt is discharged HERE and nowhere earlier, because this
        # is the one place the turn is known to have landed. A refused fire keeps it
        # owed alongside the re-taken claim above, and so does a process that never
        # reaches this line -- which is the case the in-memory claim alone cannot
        # carry. The clear may ride the delivered path's own write: losing it costs
        # one extra fire, which is the direction to be wrong in.
        loop.monitor.floor_fire_pending = False
    if delivered and loop.monitor is not None:
        # A work-ledger watch remembers the revision this turn was delivered at, so
        # a later quiet floor can tell whether the ledger moved since. Rides the
        # delivered path's own write, like the counters above.
        _record_delivered_revision(loop.monitor)
        # And a pull-request watch remembers the short reading this turn carried, if
        # any, so a repeat of it can be held instead of delivering again.
        _record_delivered_reading(loop, delivery_basis)
    if not delivered:
        # If the fire path already removed the loop (e.g. slot missing →
        # remove()), or a reload replaced it, do NOT resurrect it with a fresh
        # timer — that would orphan-poll forever. Clear the streak and stop.
        if self._loops.get(loop.id) is not loop:
            self._rearm_fail_count.pop(loop.id, None)
            return
        # A concurrent update() may have DEACTIVATED this loop while the
        # callback was in flight; that update deliberately deferred the
        # cancel to avoid killing the turn, so the failure path must honour
        # the pause instead of re-arming. Otherwise "stop the loop" during a
        # cycle whose delivery then fails silently resumes unattended tool
        # execution. The refused claim's settlement stops it here too when the
        # store would not take the release.
        if not loop.active:
            logger.info(
                "AutoNudge: loop %s was deactivated mid-fire — not re-arming",
                loop.id,
            )
            self._rearm_fail_count.pop(loop.id, None)
            return
        # Slot was busy mid-turn, or the fire callback errored. Do NOT end
        # the loop — re-arm so it self-heals and never depends solely on the
        # external notify_turn_complete hook (skipped on a slot's error/
        # timeout/cancel exit paths). Escalate the delay per consecutive
        # failure so a never-delivering loop backs off to a slow poll
        # instead of hammering, capped by idle_secs and _REARM_MAX_BACKOFF.
        n = self._rearm_fail_count.get(loop.id, 0) + 1
        self._rearm_fail_count[loop.id] = n
        shift = min(n - 1, _REARM_BACKOFF_MAX_SHIFT)
        backoff = min(
            _REARM_BACKOFF_SECS * (2**shift),
            _REARM_MAX_BACKOFF_SECS,
            loop.idle_secs,
        )
        self._arm_timer(loop, delay=backoff)
        return
    # Delivered — the failure streak and the turn accounting were already
    # recorded above, before the terminal settlement could re-raise past them.
    loop.next_due_ts = 0.0
    # The claim and the count it stands in for must never both be on disk, or a restart
    # charges twice. A settlement that re-raised above leaves it: that turn DID go out.
    self._store.delivering_claim.pop(loop.id, None)
    # Persist through the shared locked+offloaded path so this bookkeeping
    # cannot be clobbered by a concurrent update()'s snapshot (and so the
    # fsync stays off the event loop).
    await self._persist_locked()
    # At INFO, deliberately. Without a line per delivered fire, a loop that
    # died and a loop with nothing to report are byte-identical in the
    # journal. One line per DELIVERED turn -- each of
    # which already spends a model turn, so the log can never outpace the
    # work -- is what makes both this loop's health and the reconciler's
    # rescues observable from outside the process.
    logger.info(
        "AutoNudge: loop %s fired cycle %d on slot %s (delivered)",
        loop.id,
        loop.cycle_count,
        loop.slot_key,
    )


@_drained_bookkeeping
async def _finish_fire_cycle(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Announce one delivered fire and decide its re-arm, after any terminal settlement.

    Drained bookkeeping like :func:`_settle_fire_cycle`, entered with no await after
    it unless a terminal settlement's re-probe runs in between. When shutdown cancels
    that re-probe this step is skipped, and nothing it does is owed: arming is refused
    after closure, and a restart applies a spent runtime budget before it spends a
    turn.
    """
    # Only for a loop still in the store: a default patrol displaced mid-wake
    # (``mutations.detach_firing_default_timer``) still delivers, and a "fired"
    # frame for its removed row would resurrect it in the dashboard.
    if loop.id in self._loops:
        self._emit("fired", loop)
    # POST-DELIVERY budget check: the budget gates when turns START, so a
    # slow in-flight turn can overshoot it (bounded by the turn's time
    # limit, which counts from its background-turn permit, so a fire that
    # queued for one can run for the queue wait (at most
    # DashboardState._BACKGROUND_QUEUE_WAIT_SECS) plus that limit — this
    # service must not cancel a running turn; see the mid-fire contracts
    # above). But
    # once the turn HAS finished, a spent budget must take effect NOW —
    # deactivating here instead of on the next idle timer closes the
    # window where notify_turn_complete arms another full idle cycle for
    # a loop that is already over budget.
    if runtime_budget_exceeded(loop) and loop.active and loop.id in self._loops:
        # Same open-ledger extension as the pre-fire check: a budget spent during
        # the turn must not end a work-ledger patrol that still has open items.
        if await self._extend_for_open_ledger(loop, "max_runtime_secs"):
            return
        logger.info(
            "AutoNudge: loop %s exceeded max_runtime_secs=%d during its turn "
            "— deactivating post-delivery",
            loop.id,
            loop.max_runtime_secs,
        )
        await self._update_unserialized(loop.id, active=False, stopped_reason="runtime_budget")
        self._emit("expired", loop)
        return
    # Channel-bound loops (Slack/Discord/...) have no dashboard
    # turn-lifecycle hook to re-arm them (notify_turn_complete never fires
    # for these keys), so they self-re-arm on a fixed interval. The fire
    # callback runs the turn inline, so the next fire lands idle_secs
    # after the previous turn finished; the busy-skip + backoff above
    # handles any overlap.
    if is_channel_key(loop.slot_key) and loop.active and loop.id in self._loops:
        self._arm_from_deadline(loop, after_turn=True)


# How much one automatic extension of a work-ledger watch adds: a quarter of the
# bound as it stands, never less than these floors. A quarter keeps the loop's
# own "10% or less left" budget line meaningful between extensions, and the
# floors keep a small cap from being extended one cycle at a time.
_LEDGER_EXTEND_SHARE = 4
_LEDGER_EXTEND_MIN_CYCLES = 10
_LEDGER_EXTEND_MIN_RUNTIME_SECS = 3600
#: How far ahead of the clock a ledger event's stamp may be and still count as
#: activity: room for a small clock step back. A stamp further ahead is not trusted.
_LEDGER_ACTIVITY_SKEW_SECS = 3600


def _ledger_has_open_items(conductor_key: str) -> bool:
    """Whether *conductor_key*'s ledger still has open work. Blocking: call off-loop.

    Read through the work-ledger probe, the store's in-process seam for watches.
    """
    from kiro_crew.probes.work_ledger import has_open_items

    return has_open_items(conductor_key)


def _ledger_last_activity(conductor_key: str) -> float | None:
    """When *conductor_key*'s ledger last moved (epoch seconds), or ``None``. Blocking.

    Stamps further ahead of the clock than the skew are skipped, so the newest
    trusted event is the answer.
    """
    from kiro_crew.probes.work_ledger import last_activity_ts

    return last_activity_ts(conductor_key, not_after=time.time() + _LEDGER_ACTIVITY_SKEW_SECS)


def _ledger_person_wait_fp(
    conductor_key: str, worker_closed: Callable[[str], bool] | None = None
) -> str | None:
    """The ledger's fingerprint while every open item waits on a person. Blocking."""
    from kiro_crew.probes.work_ledger import person_wait_fingerprint

    return person_wait_fingerprint(conductor_key, worker_closed=worker_closed)


def _ledger_person_wait_asked(conductor_key: str) -> bool:
    """Whether every open item's question carries a current ``ask`` record. Blocking."""
    from kiro_crew.probes.work_ledger import person_wait_asked

    return person_wait_asked(conductor_key)


async def _pull_remote_reports(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Pull a work-ledger watch's remote worker reports into its ledger. Never raises.

    The injected puller (``remote_puller.on_patrol_tick``) is bounded per board and
    decides itself whether the board needs a pull; the probe cannot reach a peer. It
    also sweeps retired peer slots to close (``remote_puller.sweep_closes``).
    """
    pull = self._remote_report_puller
    if pull is None or not loop.active or not self._observes_work_ledger(loop):
        return
    # The pull files reports, and each filed report pushes a pull-forward
    # (``conductor_wake`` -> ``fire_now``). Re-arming now would cancel THIS tick, the
    # one about to read what the pull filed. Held in ``_firing`` for the pull, such a
    # push is refused (``defer_if_firing``) and its deferral is dropped after: this
    # tick reads the ledger next. shortcut: a push landing after the pull still re-arms
    # and costs one extra pull; widen the span if that shows up.
    held = loop.id not in self._firing
    if held:
        self._firing.add(loop.id)
    try:
        await pull(loop.slot_key)
    except Exception:  # noqa: BLE001 - a failed pull must never fail the tick
        logger.debug("AutoNudge: remote report pull failed for loop %s", loop.id, exc_info=True)
    finally:
        if held:
            self._firing.discard(loop.id)
            self._pulled_forward.discard(loop.id)


async def _holds_for_person_wait(self: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Whether this tick of a work-ledger watch holds because everyone waits on a person.

    Holds when every open item is ``blocked`` / ``question`` with reason ``approval``
    or ``needs_human``, or a ``human_approval`` bar awaiting the person's answer
    (``probes.work_ledger._awaits_approval_answer``), AND the ledger's fingerprint
    equals the one recorded at the loop's last delivered turn (``ledger_seen_fp``) AND each item carries a current
    ``ask`` record (``person_wait_asked``, read only once the fingerprint matches). The fingerprint covers only
    worker-owned fields, so a worker's report releases the hold on the next tick with
    no re-arm (its push also pulls that tick forward). A conductor ``decide`` or
    ``close`` clears the ask record and so releases it; its other writes leave it held.

    A held tick re-arms at the loop's own interval, the way a quiet tick does, so the
    next check costs one ledger read and no model call. Doubt never holds: an
    unreadable ledger, or a loop with no recorded fingerprint yet, fires as before.
    True when the tick is held and the caller must return.
    """
    # An approval-stalled loop already holds further down, arming nothing; this
    # hold's interval re-arm must not wake it on a schedule. A declared hold is the
    # agent's, and the ledger neither holds nor releases it.
    if (
        not loop.active
        or loop.approval_stalled
        or loop.person_wait_declared
        or not self._observes_work_ledger(loop)
    ):
        self._ledger_tick_fp.pop(loop.id, None)
        return False
    fp = await asyncio.get_running_loop().run_in_executor(
        None, _ledger_person_wait_fp, loop.slot_key, self._worker_closed
    )
    self._ledger_tick_fp[loop.id] = fp or ""
    # Read only once the fingerprint matches: the ask gate is the conductor's write,
    # so it stays out of the fingerprint and decides the hold alone.
    held = bool(fp) and loop.ledger_seen_fp == fp
    if held:
        held = await asyncio.get_running_loop().run_in_executor(
            None, _ledger_person_wait_asked, loop.slot_key
        )
    if held:
        if not (loop.active and self._loops.get(loop.id) is loop):
            return True
        if not loop.waiting_on_person:
            # Persist before publishing, as the approval hold does: the hold and its
            # start time are written under the lock and the write is awaited before
            # anything is announced. A refused write restores both and fires as
            # before -- doubt never holds.
            if not await _commit_person_wait(self, loop, held=True):
                return False
            logger.warning(
                "AutoNudge: loop %s holds -- every open work-ledger item waits on a "
                "person and nothing changed since its last turn; it fires nothing "
                "until the ledger moves",
                loop.id,
            )
        loop.next_due_ts = time.time() + loop.idle_secs
        self._persist_soon()
        self._arm_from_deadline(loop)
        # Every held tick moves the deadline, so every one announces it: a dashboard
        # left on an old deadline reads the held loop as due and disables Nudge now.
        self._emit("updated", loop)
        return True
    if loop.waiting_on_person:
        if not await _commit_person_wait(self, loop, held=False):
            # The store still says held, so the loop stays held and re-checks on its
            # interval rather than acting on a release nothing recorded.
            loop.next_due_ts = time.time() + loop.idle_secs
            self._arm_from_deadline(loop)
            self._emit("updated", loop)
            return True
        logger.warning(
            "AutoNudge: loop %s released from its person-wait hold -- the ledger moved",
            loop.id,
        )
        self._emit("updated", loop)
    return False


async def _commit_person_wait(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    *,
    held: bool,
    declared: bool = False,
    release: str = "",
    expected_loop_id: str | None = None,
    admission: _MutationAdmission | None = None,
) -> bool:
    """Write the person-wait hold's start (*held*) or its release, durably. Blocking-free.

    The release hands the held time back to ``created_ts``, as the approval hold
    does: a hold fires nothing, so it must spend neither the runtime budget nor the
    backstop, and the tick that carries the news must not be the one that stops the
    loop. A stored start that is not a finite positive number (a hand-edited row)
    credits nothing rather than raising. True once the write landed; on a refused
    write every field is restored and False is returned.

    *expected_loop_id* binds a declaration to the loop the caller authorized; the
    locked write refuses when the slot resolves to another loop. A ledger release has
    no explicit *release* reason and cannot clear a hold that becomes declared while
    its read is in flight.

    *declared* records the hold as the agent's own (``person_wait_declared``) and
    clears ``person_wait_release``; a release always clears that mark, and records
    *release* as why a declared hold ended (a ledger hold's release records nothing).
    A hold that is already declared keeps its start. A declaration over a ledger
    hold first credits that ledger span, then starts the declared hold at the current
    time; otherwise the declaration would inherit the ledger hold's expiry and budget
    charge. A declaration while an approval hold is on writes nothing and returns
    True: that hold already waits for the same person, and the two never overlap.
    """
    async with svc._lock:
        if (
            svc._loops.get(loop.id) is not loop
            or (
                expected_loop_id is not None
                and (loop.id != expected_loop_id or svc._find_by_slot(loop.slot_key) is not loop)
            )
            or not loop.active
            or is_structured_monitor_loop(loop)
        ):
            return False
        if held and declared and loop.approval_stalled:
            return True
        if not held and not release and loop.person_wait_declared:
            # A ledger read may have started before the agent declared its hold. The
            # ledger owns no declared hold, so its stale release leaves that hold intact.
            return False
        # Staged on a copy and written first: the live loop -- which the REST row, the
        # inspect reading and the state frame read without the lock -- takes the new
        # fields only once the store has them, as ``release_approval_hold`` does.
        now = time.time()
        if not held and release and loop.person_wait_declared and loop.waiting_on_person:
            if person_wait_has_expired(loop):
                return await _expire_person_wait_locked(svc, loop, admission=admission) is not None
        previous = loop.created_ts
        span = 0.0
        taking_over_ledger_hold = bool(
            held and declared and loop.waiting_on_person and not loop.person_wait_declared
        )
        kept = bool(
            held
            and loop.waiting_on_person
            and not taking_over_ledger_hold
            and _valid_stamp(loop.waiting_on_person_at, now)
        )
        if held:
            since = loop.waiting_on_person_at if kept else now
            created = loop.created_ts
            if taking_over_ledger_hold:
                ledger_since = loop.waiting_on_person_at
                _, span = hold_span(loop, PERSON_WAIT_HOLD, ledger_since, now)
                if (
                    _valid_stamp(ledger_since, now)
                    and isinstance(created, (int, float))
                    and not isinstance(created, bool)
                    and created > 0
                ):
                    created = created + (now - ledger_since)
            reason = "" if declared else loop.person_wait_release
            new = (
                True,
                since,
                created,
                bool(declared or loop.person_wait_declared),
                reason,
            )
        else:
            since = loop.waiting_on_person_at
            created = loop.created_ts
            # The budget's anchor is handed back the hold's span on the monotonic
            # clock; ``created_ts`` keeps the wall span, which is what a restart reads.
            _, span = hold_span(loop, PERSON_WAIT_HOLD, since, now)
            if (
                _valid_stamp(since, now)
                and isinstance(created, (int, float))
                and not isinstance(created, bool)
                and created > 0
            ):
                created = created + (now - since)
            reason = (
                release if (release and loop.person_wait_declared) else loop.person_wait_release
            )
            new = (False, 0.0, created, False, reason)

        def _apply() -> None:
            (
                loop.waiting_on_person,
                loop.waiting_on_person_at,
                loop.created_ts,
                loop.person_wait_declared,
                loop.person_wait_release,
            ) = new
            if taking_over_ledger_hold:
                credit_held_runtime(loop, previous, span)
            if held and not kept:
                note_hold_start(loop, PERSON_WAIT_HOLD, now)
            elif not held:
                credit_held_runtime(loop, previous, span)

        staged = deepcopy(loop)
        (
            staged.waiting_on_person,
            staged.waiting_on_person_at,
            staged.created_ts,
            staged.person_wait_declared,
            staged.person_wait_release,
        ) = new
        try:
            await svc._write_monitor_snapshot_locked(
                svc._monitor_snapshot_with_replacement(loop, staged), admission=admission
            )
        except asyncio.CancelledError:
            # Settled before the re-raise: the write is durable, so keep it.
            _apply()
            raise
        except Exception:
            logger.warning(
                "AutoNudge: loop %s person-wait %s was not recorded -- the store "
                "refused the write",
                loop.id,
                "hold" if held else "release",
                exc_info=True,
            )
            return False
        _apply()
    return True


async def _expire_person_wait_locked(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    *,
    admission: _MutationAdmission | None = None,
    raise_on_write_failure: bool = False,
) -> float | None:
    """Expire a declared person wait while the caller owns ``svc._lock``.

    Returns the elapsed hold span for reporting once the durable write lands.
    ``None`` means the hold does not qualify, is not due, or could not be
    persisted. A manual release passes ``raise_on_write_failure=True`` so its
    handler can report the refused write instead of claiming that a nudge fired;
    timer expiry keeps the best-effort ``None`` result and retries later.
    The caller owns notification and rearming after releasing the lock.
    """
    if (
        svc._loops.get(loop.id) is not loop
        or not loop.active
        or is_structured_monitor_loop(loop)
        or not (loop.person_wait_declared and loop.waiting_on_person)
    ):
        return None
    expires_at = person_wait_expires_at(loop)
    if expires_at is None or time.time() < expires_at:
        return None
    since = loop.waiting_on_person_at
    staged = deepcopy(loop)
    staged.waiting_on_person = staged.person_wait_declared = False
    staged.waiting_on_person_at = 0.0
    staged.person_wait_release = PERSON_WAIT_EXPIRED

    def _apply() -> None:
        loop.waiting_on_person = loop.person_wait_declared = False
        loop.waiting_on_person_at = 0.0
        loop.person_wait_release = PERSON_WAIT_EXPIRED

    try:
        await svc._write_monitor_snapshot_locked(
            svc._monitor_snapshot_with_replacement(loop, staged), admission=admission
        )
    except asyncio.CancelledError:
        # Settled before the re-raise: the write is durable, so keep it.
        _apply()
        raise
    except Exception:
        logger.warning(
            "AutoNudge: loop %s's expired person-wait hold was not ended -- the store "
            "refused the write, so it stays held",
            loop.id,
            exc_info=True,
        )
        if raise_on_write_failure:
            raise
        return None
    _apply()
    if isinstance(since, (int, float)) and not isinstance(since, bool) and 0 < since <= time.time():
        return max(0.0, expires_at - float(since))
    return 0.0


def _announce_person_wait_expired(svc: AutoNudgeService, loop: NudgeLoop, held: float) -> None:
    """Publish a person-wait expiry after its durable mutation landed."""
    logger.warning(
        "AutoNudge: loop %s's person-wait hold expired after %.0fs with nobody back -- "
        "it resumes its schedule, and the wait counts against its runtime budget",
        loop.id,
        held,
    )
    svc._emit("updated", loop)


async def _expire_person_wait(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """End *loop*'s declared person-wait hold because its bound ran out. True once written.

    Unlike every other release this credits nothing back: ``created_ts`` and the
    budget's anchor stay as they are, so the expired wait is charged to the runtime
    budget, and repeated declarations never outlive ``max_runtime_secs``. Records
    ``person_wait_release = "expired"``. Persist before publishing, as
    :func:`_commit_person_wait` does: staged on a copy, written under ``_lock``, and
    applied only once the write landed; a refused write leaves the loop held exactly
    as the store has it. Rechecked under the lock, so a release, a stop or a
    replacement that landed first is left alone and False is returned.
    """
    async with svc._lock:
        expired = await _expire_person_wait_locked(svc, loop)
    if expired is None:
        return False
    _announce_person_wait_expired(svc, loop, expired)
    return True


def _ledger_backstop_secs() -> int:
    """The runaway backstop: the configured monitoring runtime ceiling."""
    try:
        from kiro_crew.monitoring.limits import runtime_ceiling_secs

        return int(runtime_ceiling_secs())
    except Exception:  # noqa: BLE001 - a config fault falls back to the shipped value
        from kiro_crew.monitoring.limits import DEFAULT_RUNTIME_CEILING_SECS

        return DEFAULT_RUNTIME_CEILING_SECS


async def _extend_for_open_ledger(self: AutoNudgeService, loop: NudgeLoop, bound: str) -> bool:
    """Raise *loop*'s spent *bound* when it watches a ledger that still has open work.

    A bound running out while a work-ledger patrol still has open items would end
    it with nothing to re-arm it. So the spent bound is
    raised and logged at WARNING: ``max_cycles`` to the count plus a quarter of the
    cap (at least ``_LEDGER_EXTEND_MIN_CYCLES``), ``max_runtime_secs`` to the age
    plus a quarter of the budget (at least ``_LEDGER_EXTEND_MIN_RUNTIME_SECS``).
    User or agent stops are untouched.

    The runaway backstop is ``monitoring.max_runtime_secs`` (seven days as shipped),
    measured from the ledger's last activity (:func:`_ledger_last_activity`), never
    longer than the loop's age (:func:`runtime_elapsed`). A ledger nobody has written
    for that long is a runaway, and nothing is extended; a ledger that moved inside
    it keeps its patrol. A runtime raise is clamped to the ceiling; a budget already
    at or above the ceiling is capped there and has its clock (``created_ts``) moved
    forward to the last activity instead (:func:`_reanchor_budget`), so it runs out
    one ceiling after the ledger last moved. A loop with no ``created_ts`` is never extended.

    True when raised: this tick returns and the next tick runs the whole ladder
    again. False leaves the caller's terminal treatment in charge.
    """
    # Only a RUNNING loop: a stopped one reaching this tick (a timer that outlived
    # a pause) is no patrol to keep, and raising its bound would rewrite a stop.
    if not loop.active or not self._observes_work_ledger(loop):
        return False
    created = loop.created_ts
    if isinstance(created, bool) or not isinstance(created, (int, float)) or created <= 0:
        return False
    if not await asyncio.get_running_loop().run_in_executor(
        None, _ledger_has_open_items, loop.slot_key
    ):
        return False
    # The age the budget itself is measured with, so the two cannot disagree after
    # a wall-clock step: a budget spent on that clock is extended past the same age.
    age = runtime_elapsed(loop, created)
    ceiling = _ledger_backstop_secs()
    last = await asyncio.get_running_loop().run_in_executor(
        None, _ledger_last_activity, loop.slot_key
    )
    # Quiet time: since the ledger last moved, capped at the loop's age, so no loop
    # ends sooner than its age alone would end it (an unreadable ledger, a wall-clock
    # step forward, activity older than the loop). A stamp up to the skew ahead of now
    # reads as 0; one further ahead (a big clock step back, a restored file) is not
    # trusted and the age is the measure, or it would keep the loop alive until the
    # clock caught up with it.
    now = time.time()
    if last is not None and last > now + _LEDGER_ACTIVITY_SKEW_SECS:
        last = None
    idle = age if last is None else min(age, max(0.0, now - last))
    if idle >= ceiling:
        logger.warning(
            "AutoNudge: loop %s watches a work ledger that has not moved for %.0fs, "
            "past the %ds runaway backstop -- not extending %s; the bound stops it",
            loop.id,
            idle,
            ceiling,
            bound,
        )
        return False
    if bound == "max_cycles":
        current = int(loop.max_cycles)
        raised = loop.cycle_count + max(_LEDGER_EXTEND_MIN_CYCLES, current // _LEDGER_EXTEND_SHARE)
        updated = await _tick_update(self, loop.id, max_cycles=raised)
    else:
        current = int(loop.max_runtime_secs)
        step = max(_LEDGER_EXTEND_MIN_RUNTIME_SECS, current // _LEDGER_EXTEND_SHARE)
        raised = min(int(age) + step, ceiling)
        if raised <= current:
            # Cap the renewed budget at the current ceiling and hand the time
            # since the last activity back in the same write.
            if not await _reanchor_budget(self, loop, age - idle, read_for=created, budget=ceiling):
                return False
            logger.warning(
                "AutoNudge: loop %s spent max_runtime_secs=%d with work-ledger items "
                "still open and ledger activity %.0fs ago -- moved its budget clock "
                "forward %.0fs (runaway backstop %ds)",
                loop.id,
                current,
                idle,
                age - idle,
                ceiling,
            )
            self._emit("updated", loop)
            self._arm_from_deadline(loop)
            return True
        updated = await _tick_update(self, loop.id, max_runtime_secs=raised)
    if updated is None or not updated.active:
        return False
    logger.warning(
        "AutoNudge: loop %s reached %s=%d with work-ledger items still open -- "
        "extended it to %d (runaway backstop %ds, loop age %.0fs, ledger quiet %.0fs)",
        loop.id,
        bound,
        current,
        raised,
        ceiling,
        age,
        idle,
    )
    self._arm_from_deadline(updated)
    return True


async def _reanchor_budget(
    svc: AutoNudgeService, loop: NudgeLoop, shift: float, *, read_for: float, budget: int
) -> bool:
    """Move *loop*'s budget clock forward and set its renewed *budget* in one write.

    The same write the person-wait release makes: staged on a copy, stored, and only
    then applied to the live loop, with the in-process anchor moved by the same
    *shift* (:func:`credit_held_runtime`) so the budget reads the new spent time on
    the monotonic clock. A restart reads the stored ``created_ts``. *shift* was
    measured against ``created_ts`` *read_for*; a loop whose clock another writer
    moved since (a resume, a hold release) is left alone. True once the write
    landed; False for no forward shift, a stopped, replaced or moved loop, or a refused
    write, which leaves every field as it was.
    """
    if not shift > 0:
        return False
    async with svc._lock:
        if not (loop.active and svc._loops.get(loop.id) is loop):
            return False
        if loop.created_ts != read_for:
            return False
        previous = loop.created_ts
        staged = deepcopy(loop)
        staged.created_ts = previous + shift
        staged.max_runtime_secs = budget
        try:
            await svc._write_monitor_snapshot_locked(
                svc._monitor_snapshot_with_replacement(loop, staged)
            )
        except asyncio.CancelledError:
            # Settled before the re-raise: the write is durable, so keep it.
            loop.created_ts = staged.created_ts
            loop.max_runtime_secs = staged.max_runtime_secs
            credit_held_runtime(loop, previous, shift)
            raise
        except Exception:
            logger.warning(
                "AutoNudge: loop %s budget clock was not moved -- the store refused the write",
                loop.id,
                exc_info=True,
            )
            return False
        loop.created_ts = staged.created_ts
        loop.max_runtime_secs = staged.max_runtime_secs
        credit_held_runtime(loop, previous, shift)
    return True


def _pushed_arm_delay(loop: NudgeLoop, requested: float, now: float) -> float:
    """*requested* seconds, clamped so a push only ever moves a fire EARLIER.

    A pull-forward is allowed to bring a loop's next cycle closer and nothing else, so
    a batching window may not outlive the deadline the loop already holds: arming past
    it would push the loop's own scheduled tick out by the difference, because
    :func:`_arm_timer` replaces the armed timer rather than adding a second one. A loop
    with no deadline yet (``next_due_ts`` is 0 -- a just-delivered fire, a legacy store
    entry) has nothing to be later than, so the window stands as asked.

    Returns ``0.0`` for anything not a positive window, which is the immediate arm every
    caller had before a window existed.
    """
    if requested <= 0:
        return 0.0
    if loop.next_due_ts <= 0:
        return requested
    return max(min(requested, loop.next_due_ts - now), 0.0)


async def fire_now(
    self: AutoNudgeService, loop_id: str, *, defer_if_firing: bool = False, delay: float = 0.0
) -> tuple["NudgeLoop | None", str, int]:
    """Bring one loop's next cycle forward to now, out of band from its countdown.

    Returns ``(loop, "", 200)`` once the cycle is armed to run, or
    ``(None, reason, status)`` on refusal — the ``(obj, error, status)``
    shape the authz chokepoints in :mod:`kiro_crew.autonudge_authz` already
    use, so the HTTP handler stays a thin mapping.

    It does not deliver the nudge itself: it re-arms through :meth:`_arm_timer`, so
    the cycle runs in the ordinary :meth:`_timer` body and every bound, the approval
    hold and the probe gate apply exactly as on a scheduled tick.

    ``delay=0.0`` rather than the ``_OVERDUE_REARM_SECS`` beat, which keeps an
    elapsed deadline from interrupting a typing user; a manual trigger is the user
    asking.

    A positive ``delay`` is a batching window: workers reporting inside it share the
    one tick the first armed, which reads the ledger when it runs. The window is
    clamped to the loop's deadline (:func:`_pushed_arm_delay`), so a push only moves
    a fire earlier. Callers with a person behind them keep the default zero.

    Five refusals:

    * **Not registered** -> 404. The stop sentinel lands here too: it removes
      the loop.
    * **Not active** -> 409. Covers every non-removing terminal bound (cycle cap,
      runtime budget, failure stand-downs): a press must not buy a turn past one.
    * **Terminal settlement in flight** -> 409. Arming during its write would
      report success for a timer the settlement immediately retires.
    * **Mid-fire** -> 409. :meth:`_arm_timer` cancels the timer task, which may be
      parked on ``_persist_locked()`` writing the delivered cycle; cancelling it
      loses the ``cycle_count`` bump. Same answer as
      ``POST /api/crons/{id}/run`` for a run in flight.

      ``defer_if_firing`` keeps the refusal but records the loop so the end of the
      in-flight cycle re-arms at delay zero. Opt-in: the crew-log wake's drain
      thread has nobody to retry, and a deadline re-arm on an hours-long cadence
      would hold a worker's report for hours. It also marks the armed tick as a
      worker's push: that tick observes instead of spending the post-wake
      follow-up, and a quiet answer keeps the earlier deadline.
    * **Service shutting down** -> 503. :meth:`_arm_timer` does not arm after
      admission closes, so 200 would promise a cycle that never comes.

    No suspension point: nothing inside awaits, so the guards and the arm are
    atomic with respect to the event loop.

    It deliberately does not write ``next_due_ts``. Several writers set it without a
    lock, so awaiting a durable persist here opens a race no guard at this call
    site can close. :meth:`_timer` fires after the delay it is given without
    reading ``next_due_ts``; the cost is that a restart between press and fire
    resumes on the loop's own schedule, the degradation :meth:`_persist_soon`
    already accepts. The countdown reset still happens: a delivered cycle clears
    ``next_due_ts`` in :meth:`_run_fire_cycle`.
    """
    loop = self.get_by_id(loop_id)
    if loop is None:
        return None, "loop not found", 404
    if not loop.active:
        return None, "loop is not active", 409
    if loop_id in self._terminal_settlement_writes:
        return None, "loop terminal settlement is in progress", 409
    if loop_id in self._firing:
        if defer_if_firing:
            # The refusal still STANDS as this call's answer -- nothing is armed now, and
            # the caller is told so -- but the intent is remembered, and
            # ``_run_fire_cycle``'s tail arms at delay zero instead of toward the
            # deadline. Opt-in rather than the default because the operator's Fire-now
            # button reports its own refusal to a person who can press again, while the
            # crew-log wake has no one to tell: its caller is a drain thread reacting to
            # a worker's write, and dropping the intent there would make the report wait
            # out the conductor's whole patrol cadence.
            self._pulled_forward.add(loop_id)
        return None, "loop is already firing", 409
    if not self._accepting_mutations:
        return None, SERVICE_SHUTTING_DOWN_MESSAGE, 503
    armed_in = _pushed_arm_delay(loop, delay, time.time())
    self._arm_timer(loop, delay=armed_in)
    if defer_if_firing:
        # A worker's push, not a person's press: the tick it armed is marked so the gate
        # observes rather than spending the post-wake follow-up, and so a quiet answer
        # keeps the loop's deadline. The mark is also what tells a later push inside this
        # window that the tick it needs is already armed. Logged at DEBUG because it
        # happens once per worker write, turn end and close; the operator's button keeps
        # its INFO line below.
        self._pushed_ticks.add(loop_id)
        logger.debug(
            "AutoNudge: loop %s pulled forward by a worker's write -- cycle %d armed to "
            "run in %.1fs",
            loop.id,
            loop.cycle_count + 1,
            armed_in,
        )
        return loop, "", 200
    # A person asked for this turn, so it must not meet the person-wait hold:
    # forgetting what the last turn saw makes the next tick fire. Nor the memory
    # hold: the press is the person's own call (``memory_hold``).
    loop.ledger_seen_fp = ""
    self._manual_ticks.add(loop_id)
    logger.info(
        "AutoNudge: loop %s brought forward by hand — cycle %d armed to run now",
        loop.id,
        loop.cycle_count + 1,
    )
    return loop, "", 200
