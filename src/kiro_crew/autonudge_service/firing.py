"""One tick: its terminal bounds, the fire, its bookkeeping and the re-arm.

:func:`_timer` is the body of every loop's timer task. Past its sleep it admits the
callback under a multi-write mutation lease for the writes its own task makes, and
:func:`_run_timer_callback` then applies the memory hold and the bounds and holds in
their fixed order (:func:`~kiro_crew.autonudge_service.tick_bounds._tick_bounds`: the
kill switch, cycle cap, approval hold, runtime budget, failure stand-downs) before a turn
can be spent, lets the gate decide a quiet tick, and runs :func:`_run_fire_cycle` inside the loop's fire window, whose settlement
(:func:`_settle_fire_cycle`, then :func:`_finish_fire_cycle`) charges a delivered turn
exactly once, keeps a refused turn owed and decides the re-arm.
:func:`fire_now` brings the next cycle forward through that same body.

The steps of a tick are plain functions (:func:`_wait_for_tick`, :func:`_run_admitted`,
:func:`_tick_prologue`, :func:`_left_to_a_loop_job`, :func:`_tick_rules`) so the
conductor patrol's runner (:mod:`kiro_crew.events.ledger_patrol`) runs the same ones.

Its other functions are :class:`~kiro_crew.autonudge.AutoNudgeService` methods: each is bound
on the class by name and runs against the service's state through ``self``, and a call
to any other service method goes through ``self`` too, so a patch on the instance
reaches it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from kiro_crew import shutdown_event
from kiro_crew.autonudge_service import schedule_bridge
from kiro_crew.autonudge_service.gate import (
    _WAKE_FOLLOWUP_TICKS,
    _delivery_basis,
    _DeliveryBasis,
    _failure_streak,
    _note_ledger_wake,
)
from kiro_crew.autonudge_service.memory_hold import holds_for_critical_memory
from kiro_crew.autonudge_service.model import (
    CLAIM_UNSAVED_REASON,
    SERVICE_SHUTTING_DOWN_MESSAGE,
    NudgeAdmissionRefused,
    NudgeLoop,
    _MutationAdmission,
    is_channel_key,
    is_structured_monitor_loop,
    runtime_budget_exceeded,
)
from kiro_crew.autonudge_service.subject_reads import (
    settle_conflict_wake,
    sleep_until_cycle,
)
from kiro_crew.autonudge_service.timers import (
    _REARM_BACKOFF_MAX_SHIFT,
    _REARM_BACKOFF_SECS,
    _REARM_MAX_BACKOFF_SECS,
    _current_task_or_none,
    _drained_bookkeeping,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics import monitor_loops as monitor_loop_metrics
from kiro_crew.monitoring import gated_rules as _rules

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


async def _timer(self: AutoNudgeService, loop: NudgeLoop, delay: float | None = None) -> None:
    if await _wait_for_tick(self, loop, delay):
        await _run_admitted(self, loop, self._run_timer_callback)


async def _wait_for_tick(svc: AutoNudgeService, loop: NudgeLoop, delay: float | None) -> bool:
    """Wait out one tick's boot turn and countdown; False when it was cancelled.

    Shared by :func:`_timer` and the conductor patrol's runner.
    """
    # A re-armed timer may inherit the detached transaction's owner context and
    # its submission token. This task starts a new callback lifetime, so it must
    # not retain that chain or count its writes toward that transaction.
    svc._admitted_transaction_owner.set(None)
    svc._admitted_transaction_submissions.set(None)
    # A loop due at boot waits its turn ahead of the countdown: the countdown itself
    # can end early on a subject read, which would undo the boot pacing.
    try:
        await svc._boot_pacer.wait_turn(loop.id)
        await sleep_until_cycle(svc, loop, loop.idle_secs if delay is None else delay)
    except asyncio.CancelledError:
        return False
    return True


async def _run_admitted(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    callback: Callable[[NudgeLoop], Awaitable[None]],
) -> None:
    """Run one tick's *callback* past its sleep, under the service's admission.

    Shared by :func:`_timer` and the conductor patrol's runner
    (:mod:`kiro_crew.events.ledger_patrol`), so a tick of either engine is admitted and
    drained the same way.
    """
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
        admission = svc._admit_mutation(allow_multiple_persistence=True)
    except NudgeAdmissionRefused:
        return
    owner = _current_task_or_none()
    if owner is not None:
        svc._running_callbacks.add(owner)
    token = svc._mutation_admission.set(admission)
    try:
        await callback(loop)
    finally:
        svc._mutation_admission.reset(token)
        # A re-armed timer copied this context while the lease still named the
        # current task. The copied context may retain the lease, but the lease
        # must not retain every completed timer task in the re-arm chain.
        admission.owner_task = None
        if owner is not None:
            svc._running_callbacks.discard(owner)


async def _run_timer_callback(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Run one admitted post-sleep callback through durable bookkeeping."""
    if await _tick_prologue(self, loop):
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
    if await _left_to_a_loop_job(self, loop):
        return
    await _tick_rules(self, loop)


async def _left_to_a_loop_job(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Whether a loop job of the chat has this tick instead: True when it stops here.

    Shared by :func:`_run_timer_callback` and the conductor patrol's runner.
    """
    if schedule_bridge.replaced_own(svc, loop.id):
        # A loop job of its chat replaced it and its removal has not landed: no wake.
        await schedule_bridge.retire_own(svc, loop)
        return True
    if schedule_bridge.carried_own(svc, loop.id):
        # Carried to a loop job whose start could not stop it: the job wakes the chat.
        svc._arm_timer(loop, delay=float(loop.idle_secs))
        return True
    return False


async def _tick_prologue(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """The first steps of a tick, before any engine's own branch: True when it stops here.

    Shared by :func:`_run_timer_callback` and the conductor patrol's runner.
    """
    # Reset first: a held tick is never a pushed one (pushes are exempt from the hold),
    # and a mark left by an earlier tick would make a cancel of this one owe a push.
    svc._pushed_running.discard(loop.id)
    # With the runtime fabric on, a person's press (``fire_now``) is noted for the
    # back-off (``tick_bounds``) before the memory hold consumes its mark.
    if runtime_fabric_on():
        from kiro_crew.fabric_autonudge_firing import PRESSED  # noqa: PLC0415 -- on only

        PRESSED.set(loop.id in svc._manual_ticks)
    # Ahead of everything else: a held tick re-arms itself and must leave the push
    # marks and the owed boot replay below for the tick that does run.
    if await holds_for_critical_memory(svc, loop):
        return True
    # Whether THIS tick is one a worker's push armed. Moved off the armed-timer mark
    # the moment the tick starts, so a push landing from here on is news this tick may
    # not see and is free to arm the next one; and reset on every tick, so a tick that
    # returns early below leaves nothing for a later scheduled tick to inherit.
    if loop.id in svc._pushed_ticks:
        svc._pushed_ticks.discard(loop.id)
        svc._pushed_running.add(loop.id)
    # A tick has started: it settles any boot replay this loop owed.
    svc._boot_replays.discard(loop.id)
    # Reached before either dispatch: a fire settles through the same refused writer,
    # so an unattended turn would go out with no restart able to tell that it had.
    if svc._store.load_refused:
        logger.error(
            "AutoNudge: not firing loop %s -- persistence is refused, so a delivered "
            "cycle could not be recorded; fix the store and restart",
            loop.id,
        )
        return True
    return False


async def _tick_rules(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """The bounds and holds, the gate and the fire of one tick, with its re-arm.

    Shared by :func:`_run_timer_callback` and the conductor patrol's runner. Every arm
    goes through the service's ``_arm_timer`` and ``_arm_from_deadline``.
    """
    # The bounds and holds, in their fixed order (``tick_bounds._tick_bounds``).
    if await svc._tick_bounds(loop):
        return
    # Fire. Update state only if the callback reports actual delivery —
    # otherwise skipped nudges (e.g. slot mid-turn) inflate cycle_count and
    # prematurely trip max_cycles. Missing callback → nothing to deliver.
    if svc._on_fire is None:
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
    # A conductor patrol whose wake is kept on disk (``patrol_keep``) sends a wake it
    # still owes before the gate, so the gate never consumes that wake's marker.
    keep = svc._patrol_keep
    try:
        if keep is not None and await keep.owes(loop):
            tick_is_quiet = False
        elif runtime_fabric_on():
            from kiro_crew.fabric_autonudge_firing import patrol_tick_is_quiet  # noqa: PLC0415

            tick_is_quiet = await patrol_tick_is_quiet(svc, loop)
        else:
            tick_is_quiet = await svc._monitor_tick_is_quiet(loop)
    except Exception:  # noqa: BLE001 - an escape here would kill the timer
        logger.exception(
            "AutoNudge: probe gate failed for loop %s -- treating the tick "
            "as not quiet and firing",
            loop.id,
        )
        tick_is_quiet = False
    pushed = loop.id in svc._pushed_running
    svc._pushed_running.discard(loop.id)
    if tick_is_quiet:
        # A quiet tick must re-arm itself: the delivered paths re-arm through
        # notify_turn_complete or the fire cycle's exit, and a quiet tick reaches
        # neither. Self-re-arm from the running timer is supported (_cancel_timer
        # refuses to cancel the current task). Only while the loop is live and
        # registered: a terminal verdict also answers quiet after deactivating the
        # loop, and re-arming it would poll a merged pull request forever.
        if loop.active and loop.id in svc._loops:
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
            svc._persist_soon()
            svc._arm_from_deadline(loop)
            # The dashboard learns a deadline only from a state frame; without one
            # its countdown reads "due" once the old deadline passes.
            if loop.next_due_ts != previous_due and svc._loops.get(loop.id) is loop:
                svc._emit("updated", loop)
        return
    svc._firing.add(loop.id)
    try:
        await svc._run_fire_cycle(loop)
    finally:
        svc._firing.discard(loop.id)
        # A re-arm requested during the fire window was deferred so it would not
        # cancel this task mid-persist; apply it now, or a dashboard loop is left
        # with no timer. A pull-forward refused in the window is applied here at
        # delay zero (the in-flight cycle read the ledger before the worker's
        # write), and it supersedes a deadline re-arm, which would drop the news.
        pulled_forward = loop.id in svc._pulled_forward
        svc._pulled_forward.discard(loop.id)
        if loop.id in svc._rearm_pending or pulled_forward:
            svc._rearm_pending.discard(loop.id)
            if loop.active and loop.id in svc._loops:
                if pulled_forward:
                    svc._arm_timer(loop, delay=0.0)
                    svc._pushed_ticks.add(loop.id)
                else:
                    # The deferred turn-end re-arm: announce the deadline it sets,
                    # as ``notify_turn_complete`` does when nothing defers it.
                    svc._arm_and_announce_deadline(loop)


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
    # A conductor patrol whose wake is kept on disk is delivered there, with no cycle
    # claim and nothing of the row moved before its turn starts (``patrol_keep``).
    keep = self._patrol_keep
    if keep is not None and await keep.fire(loop):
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
        _rules._charge_delivered_turn(loop, time.time())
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
        if _rules._discharge_judge_wake(loop):
            # A debounced write is enough: this process survived, and a lost clear
            # costs one extra fire rather than a missed one, which is the direction to
            # be wrong in.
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
    if delivered and loop.monitor is not None and _rules._mark_terminal_delivered(loop.monitor):
        # Persisted before the shared helper's single provider re-probe, so a restart
        # can finish settlement without repeating the channel turn, and a gateway that
        # predates the field reads nothing owed.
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
    if delivered and loop.monitor is not None:
        # No persist call of its own: the delivered path below reaches
        # ``await self._persist_locked()`` with no await in between, so these
        # counters are already in the state that write serialises -- and that
        # write is the stronger one, since it holds the lock and cannot be
        # clobbered by a concurrent update()'s snapshot.
        if _rules._settle_delivered_monitor(
            loop,
            loop.monitor,
            delivery_basis,
            claimed_wake=claimed_wake,
            claimed_floor=claimed_floor,
        ):
            _note_ledger_wake(self, loop, sent_streak)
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
    bridge = schedule_bridge.by_id(self, loop_id)
    if bridge is not None:
        if not schedule_bridge.admitted(self):
            return None, SERVICE_SHUTTING_DOWN_MESSAGE, 503
        return await schedule_bridge.drained(self, bridge.fire_now(loop_id))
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
    # With the runtime fabric on, a worker's push (the crew-log wake) waits out a
    # failing patrol's back-off: its own tick reads every report that arrived meanwhile.
    if runtime_fabric_on() and defer_if_firing and loop_id in self._ledger_backoff_paid:
        return None, "loop is backing off after failed cycles", 409
    if not self._accepting_mutations:
        return None, SERVICE_SHUTTING_DOWN_MESSAGE, 503
    # With the fabric on, a person's press is armed to run at once and its tick reads
    # every report: a worker's push must not replace it.
    if runtime_fabric_on() and defer_if_firing and loop_id in self._manual_ticks:
        return loop, "", 200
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
