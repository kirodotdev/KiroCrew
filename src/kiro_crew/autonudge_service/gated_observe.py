"""The gated observation of one tick: whether a gated loop's tick is worth a model turn.

:func:`_monitor_tick_is_quiet` observes the subject cheaply and answers True only when
nothing happened; every uncertain path spends the turn. Its helpers stay in
:mod:`~kiro_crew.autonudge_service.gate`. It is an
:class:`~kiro_crew.autonudge.AutoNudgeService` method bound on the class by name, so any
engine that ticks a gated loop asks the same gate.
"""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from typing import TYPE_CHECKING

from kiro_crew import irq, probes
from kiro_crew.autonudge_service.gate import (
    _GateHost,
    _ledger_moved_since_read,
    _note_ledger_revision,
    _settle_observed_delivered_terminal,
    _spend_ledger_wake_retry,
    _with_owed_wake,
)
from kiro_crew.autonudge_service.maintenance import _release_mutation_lock
from kiro_crew.autonudge_service.model import (
    MONITOR_TERMINAL_REASON,
    NudgeLoop,
    is_channel_key,
)
from kiro_crew.autonudge_service.subject import _pr_observation_of, loop_subject
from kiro_crew.monitoring import gated_rules as _rules
from kiro_crew.monitoring import gated_tick
from kiro_crew.monitoring.gated_rules import (
    _DELIVERED_REPROBE_UNKNOWN_LIMIT,
    _reads_still_open,
    _short_reading_digest,
    _terminal_note,
)
from kiro_crew.monitoring.models import MonitorOutcome
from kiro_crew.probes.targets import same_subject

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


async def _monitor_tick_is_quiet(self: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Observe this loop's subject cheaply; say whether to skip the turn.

    Returns True only when the tick is DEFINITELY not worth a model turn.
    Every other case -- no monitor, no probe for that subject kind, an
    un-inferable target, a probe defect, a kernel that reached no verdict --
    returns False so the caller fires exactly as it does today.

    A wrongly-QUIET tick is silent stalled work; a wrongly-spent tick costs one turn.
    So every uncertain path resolves toward spending.

    The kernel call runs in a thread because one reading runs several ``gh``
    subprocesses for up to ``gh_pr._TICK_BUDGET_SECS``, which on the event loop would
    freeze chat, the channel transports and the liveness probes.
    """
    from kiro_crew import autonudge_judge as judge

    monitor = loop.monitor
    # Whether the typed probe below will actually observe this tick -- and so
    # whether a TERMINAL can still be detected for it. Only a loop whose probe
    # runs defers its judge to the quiet return at the end of this method. The
    # probe is the only thing that notices a merged or closed subject and
    # DEACTIVATES the watch; a judge answering ahead of it returns before that
    # runs and never emits a terminal itself, so a judged pull-request loop would
    # keep watching a finished subject until its cycle cap ran out. A loop
    # watching sibling sessions carries no monitor at all, so for that one the
    # judge is the only screen there is and it has to run here or nowhere.
    if (
        monitor is not None
        and monitor.outcome is None
        and monitor.terminal_delivered
        and self._terminal_reprobe_unknowns.get(loop.id, 0) < _DELIVERED_REPROBE_UNKNOWN_LIMIT
    ):
        # The terminal turn already landed. Re-firing it would duplicate both the
        # channel notification and its model turn, so this tick performs only the
        # still-owed settlement -- even if a later edit flipped ``gate`` off. Once
        # the re-probe has stayed indeterminate for the bounded count, the tick
        # observes the subject normally with the marker kept, and the terminal
        # branch below settles a matching reading without firing.
        await self._settle_delivered_terminal(loop)
        return True
    probe_will_run = monitor is not None and monitor.outcome is None and loop.gate
    if not probe_will_run:
        judged = await self._judge_tick_is_quiet(loop)
        if judged is not None:
            return judged
    if monitor is None or monitor.outcome is not None:
        return False
    if not loop.gate:
        # A record with a monitor but no ``gate`` key decodes to ``gate=False`` with
        # its monitor intact. The stored decision wins over the monitor's presence:
        # polling anyway would let a terminal verdict DEACTIVATE an opted-out loop.
        return False
    owed = _rules._owed_turn(
        monitor, pushed=loop.id in (getattr(self, "_pushed_running", None) or ())
    )
    if owed == "floor":
        # The claim is re-taken because a restart empties the claim set while the
        # durable debt survives; it is a set, so re-taking is idempotent.
        self._pending_floor_tick.add(loop.id)
        self._persist_soon()
        logger.info(
            "AutoNudge: loop %s owes a floor delivery -- firing it rather than "
            "re-observing a subject its own reset reads as calm",
            loop.id,
        )
        return False
    if owed == "followup":
        self._persist_soon()
        logger.debug("AutoNudge: loop %s spending a post-wake follow-up tick", loop.id)
        return False
    if monitor.kind == probes.WORK_LEDGER and _spend_ledger_wake_retry(self, loop):
        # A work-ledger wake carries no follow-up allowance, so this is what brings
        # the news back when the woken turn read nothing: it never got a session, or
        # it died. The kernel already counts the wake's observation as reported, so a
        # probe here reads an unchanged ledger as quiet. One retry per wake, as the
        # allowance gives a pull-request watch one turn per wake; a retry that fails
        # too leaves the loop on its quiet floor.
        logger.info(
            "AutoNudge: loop %s's woken turn failed -- delivering again rather than "
            "observing a ledger that turn never read",
            loop.id,
        )
        return False
    probe = probes.build(
        monitor.kind,
        worker_running=self._worker_running,
        worker_closed=self._worker_closed,
        worker_looping=self._worker_looping,
        worker_loop_held=self._worker_loop_held,
        worker_background=self._worker_background,
    )
    if probe is None:
        return False
    # Derive the probe's config from the LOOP'S OWN STRINGS (judge brief targets,
    # else instruction), not from ``monitor.target``: that canonical shorthand
    # ("owner/name#123") carries no host, so on an enterprise-configured machine a
    # same-numbered enterprise PR could falsely terminate a public watch. The result
    # must name the monitor's subject; a mismatch fires. Arm and tick both go
    # through ``infer_subject`` so the two rules cannot drift.
    target = loop_subject(loop)
    if target is None or not same_subject(
        target.kind, target.subject, monitor.kind, monitor.target
    ):
        if target is not None:
            logger.info(
                "AutoNudge: loop %s names %s but its monitor is bound to "
                "%s -- firing instead of observing",
                loop.id,
                target.subject,
                monitor.target,
            )
        return False
    # Captured BEFORE the awaiting poll and re-checked after. The derived config is
    # part of it because an edit from an enterprise shorthand to the same public URL
    # keeps kind and target but changes which SERVER is observed.
    binding = (monitor.kind, monitor.target, target.message)
    # The dedupe memory is keyed on the host too, so a retargeted watch does not
    # inherit another server's observations. The cron path keeps its own identity.
    identity = f"{loop.id}:{target.host_key}"
    if monitor.poll_in_flight:
        # A previous poll was interrupted after the kernel may already have
        # committed "reported" for what it saw. That observation reached
        # nobody, and re-observing now would read the same state as unchanged,
        # so this tick must not trust a quiet verdict -- it fires. The flag is
        # cleared first so the doubt is consumed once rather than latching.
        monitor.poll_in_flight = False
        monitor.gate_fallbacks += 1
        self._persist_soon()
        logger.info(
            "AutoNudge: loop %s had a poll interrupted -- firing rather than "
            "trusting a fresh observation of the same state",
            loop.id,
        )
        return False
    # Durable BEFORE the probe runs, because the case it protects against is
    # this coroutine never resuming. ``_persist_soon`` would not do: a
    # scheduled write does not survive the shutdown that causes the problem.
    monitor.poll_in_flight = True
    try:
        # ``_write_monitor_snapshot_locked``, NOT ``_persist_locked``: that one
        # releases ``_lock`` on cancellation mid-write, so a pause or retarget could
        # be overwritten by this stale snapshot.
        async with self._lock:
            await self._write_monitor_snapshot_locked()
    except Exception:
        # Could not record the doubt, so do not incur it: fire this tick
        # rather than run a probe whose interruption would be invisible.
        monitor.poll_in_flight = False
        logger.warning(
            "AutoNudge: could not record the in-flight marker for loop %s -- "
            "firing instead of polling",
            loop.id,
            exc_info=True,
        )
        return False
    try:
        verdict = await asyncio.get_running_loop().run_in_executor(
            None, lambda: irq.poll(identity, target.message, probe)
        )
    except Exception:
        monitor.poll_in_flight = False
        logger.warning(
            "AutoNudge: probe gate raised for loop %s — firing as usual",
            loop.id,
            exc_info=True,
        )
        return False
    if verdict.outcome is not irq.Outcome.WAKE:
        # For a WAKE the doubt lasts until DELIVERY: the kernel already committed
        # "reported", so a death before the turn lands would lose the signal. The
        # fire cycle clears it then. The SET is durable; a CLEAR may ride the
        # debounced write, since losing one costs only an extra fire.
        monitor.poll_in_flight = False

    # The poll can last ``gh_pr._TICK_BUDGET_SECS``, so the loop may be RETARGETED
    # meanwhile; acting on an old subject's verdict could deactivate a watch just
    # pointed at a live PR. Compare the binding, not the object: a retarget mutates
    # the same MonitorState.
    fresh = loop_subject(loop)
    current_binding = (monitor.kind, monitor.target, fresh.message) if fresh is not None else None
    if loop.monitor is not monitor or current_binding != binding:
        # The verdict is thrown away, so no wake is owed and the doubt has
        # nothing left to protect. Clear it, or the next tick would fire a
        # second time on a discharged suspicion and count a phantom fallback.
        monitor.poll_in_flight = False
        logger.info(
            "AutoNudge: loop %s was retargeted while its probe was in flight -- "
            "discarding the stale verdict and firing as usual",
            loop.id,
        )
        return False

    if monitor.kind == probes.WORK_LEDGER:
        # Read only after the binding check above, so a reading of an old subject
        # is never kept for a new one.
        _note_ledger_revision(monitor, probe)

    # THE one deterministic mapping, and it lives here rather than in the reader
    # or the judge. The reader fetches and judges nothing; the judge reads prose
    # a third party wrote, so it must never be able to end a watch. Ending one is
    # the single decision an owner cannot recover by waiting, so it is taken from
    # a typed fact, by the layer that can act on it.
    observation = _pr_observation_of(probe)
    # Two channels reach terminal: the gh-pr fetcher through ``probe.observation``,
    # and the kernel's own ``Outcome.TERMINAL`` verdict (a subject that cannot be
    # named, or a board whose every item is closed once its conductor's turn is over).
    terminal = (
        observation is not None and observation.is_terminal
    ) or verdict.outcome is irq.Outcome.TERMINAL
    #: Whether the reading published this tick says the same thing as the previous
    #: one. Only the publish below can answer it, and only while the previous
    #: reading is still stored, so it is carried from there rather than recomputed.
    reading_unchanged = False
    #: What ``judge_pr_seen`` becomes, but only once a verdict exists.
    staged_pr_seen: dict = {}
    #: The question that baseline answers, captured BEFORE publishing and re-checked
    #: before committing: an ``update`` landing in between clears the baseline on
    #: purpose, and committing anyway would screen the re-aimed watch quiet.
    staged_for_spec = judge.spec_of(loop)
    staged_for_message = loop.message
    #: The record refused this tick's reading. Carried rather than returned on the
    #: spot, because a terminal debt a live reading DISPROVES has to be cleared on
    #: the way past -- returning here would leave that debt standing and let the
    #: next delivered turn settle a watch whose subject is alive.
    publish_failed = False
    #: This tick's reading as a short-reading digest, or ``""`` when it is whole or
    #: was not published. Only a short one can be held.
    short_digest = ""
    if observation is not None and observation.reached and not terminal:
        # Published BEFORE the judge is asked, because this is the channel the
        # judge reads its pull-request evidence through: the record carries who
        # said what and when, and the bodies ride alongside in memory for this
        # tick only. Written even when the reading is partial -- the collector
        # reads the status and counts a partial reading as a target nobody read
        # whole, which fires -- so a short board is visible rather than absent.
        published = await self._publish_pr_observation(loop, monitor, observation)
        if published is None:
            publish_failed = True
        else:
            reading_unchanged, staged_pr_seen = published
            short_digest = _short_reading_digest(monitor, loop.judge_pr_seen)

    if terminal:
        # The subject is finished (a merged or closed pull request). The session
        # that armed the watch is owed ONE final turn carrying that news, on every
        # surface: a dashboard worker or conductor waiting on the merge has nothing
        # else to wake it, since the bell notice reaches only the user. So the turn
        # is marked OWED durably, the loop fires, and settlement (outcome, stop,
        # bell) runs once delivery is confirmed. No outcome is recorded meanwhile,
        # so a restart finds a plain live loop, and a refused fire (a busy session)
        # leaves the debt for the next tick, which observes the same terminal state.
        #
        # Only MERGED is a success; CLOSED WITHOUT MERGING needs the user. Read as
        # typed facts, never prose.
        merged = observation is not None and observation.merged
        # The gh-pr probe is a FETCHER, so ``verdict.keys`` is always empty for it and
        # ``merged`` is its success signal; ``merged`` is never true for a work ledger.
        # No key at all (an unusable target) is not a success.
        succeeded = merged or probes.terminal_succeeded(verdict.keys)
        if merged:
            subject_state = "merged"
        elif observation:
            subject_state = observation.state.lower()
        else:
            subject_state = "unknown"
        logger.info(
            "AutoNudge: loop %s subject reached a terminal state (%s)",
            loop.id,
            subject_state,
        )
        # A subject with no pull-request reading (a kernel TERMINAL on a target
        # that cannot be named, e.g. a work ledger with no conductor) has no result
        # to report, so a dashboard loop on one settles now with the bell alone. A
        # finished ledger reaches here from a dashboard conductor only: a channel
        # conductor's probe answers a closed board with a wake instead.
        ledger_finished = bool(probes.LEDGER_FINISHED_KEYS & set(verdict.keys))
        if observation is not None or is_channel_key(loop.slot_key):
            classification = "success" if succeeded else "blocked"
            if monitor.terminal_delivered == classification:
                # Reached only once the settlement-only re-probes stayed
                # indeterminate: this reading is the confirmation they could not
                # get, and the turn it would owe has already landed.
                return await _settle_observed_delivered_terminal(
                    self, loop, monitor, binding, classification
                )
            # A debt owed for a DIFFERENT ending (closed, then reopened and merged
            # while the session was busy) is replaced, so the turn reports this one.
            if monitor.terminal_pending != classification:
                owed_before = (monitor.terminal_pending, monitor.terminal_note)
                monitor.terminal_pending = classification
                monitor.terminal_note = _terminal_note(observation, merged)
                try:
                    # Same writer as the settlements, for the same reason: a
                    # cancelled ``_persist_locked`` releases ``_lock`` mid-write.
                    async with self._lock:
                        await self._write_monitor_snapshot_locked()
                except Exception:
                    monitor.terminal_pending, monitor.terminal_note = owed_before
                    logger.exception(
                        "AutoNudge: could not record the owed terminal turn for %s",
                        loop.id,
                    )
            return False
        # EVERY field this transition writes, including the loop's own
        # ``stopped_reason``, or a rollback leaves a live loop tagged as terminated.
        restore = (
            monitor.outcome,
            monitor.stopped_reason,
            monitor.stopped_at,
            loop.active,
            loop.stopped_reason,
        )
        # SERIALIZED against ``update`` with the MAINTENANCE lock it holds, not
        # ``_lock``: otherwise a retarget could bind a NEW subject onto the loop this
        # branch just deactivated, a watch that never ticks. Lock ORDER matches
        # ``update``'s (maintenance, then ``_lock``) so they cannot deadlock.
        settle_lock = await self._acquire_mutation_lock(loop.id)
        if settle_lock is None:
            # Maintenance has claimed this loop. Not ours to settle: fire, and
            # the next tick will observe the same terminal state.
            return False
        try:
            # Re-read under the lock. The checks before it were made while a
            # retarget could still land.
            fresh_under_lock = loop_subject(loop)
            if (
                loop.monitor is not monitor
                or loop.id not in self._loops
                or (
                    (monitor.kind, monitor.target, fresh_under_lock.message)
                    if fresh_under_lock is not None
                    else None
                )
                != binding
            ):
                logger.info(
                    "AutoNudge: loop %s changed before its terminal settlement -- firing",
                    loop.id,
                )
                return False
            if ledger_finished and (
                self._worker_running(loop.slot_key) or _ledger_moved_since_read(probe)
            ):
                # The board or the conductor moved after the probe read the closed
                # board: a turn may be creating and binding the next item, whose bind
                # would see this loop still active and arm nothing. Both reads are in
                # memory with no await before the deactivation below, so a bind cannot
                # land in between: keep the watch, and the next tick reads it again.
                logger.info(
                    "AutoNudge: loop %s's ledger or conductor moved before its finished "
                    "ledger settled -- keeping the watch",
                    loop.id,
                )
                return True
            monitor.outcome = MonitorOutcome.SUCCESS if succeeded else MonitorOutcome.BLOCKED
            monitor.stopped_reason = MONITOR_TERMINAL_REASON
            monitor.stopped_at = time.time()
            loop.stopped_reason = MONITOR_TERMINAL_REASON
            loop.active = False
            try:
                async with self._lock:
                    await self._write_monitor_snapshot_locked()
            except asyncio.CancelledError:
                # The writer drains its executor write before propagating
                # cancellation, so by HERE the settlement is already committed
                # -- and on restart the loop reads as settled, so nothing would
                # ever notify. Tell the user now, then preserve the
                # cancellation. Same shape as ``_apply_staged_monitor``'s.
                self._emit("expired", loop)
                raise
            except Exception:
                # A failed write must not take the watch down with it. Undo the
                # marks and fire: the loop stays watchable, the user gets a
                # turn, and the next tick observes the same terminal state and
                # tries again. Letting this raise would kill the timer task
                # with the loop still active in memory and on disk -- a dead
                # watch that looks exactly like a calm one, which is the
                # failure mode this whole change exists to remove.
                (
                    monitor.outcome,
                    monitor.stopped_reason,
                    monitor.stopped_at,
                    loop.active,
                    loop.stopped_reason,
                ) = restore
                logger.exception(
                    "AutoNudge: could not persist the terminal transition for %s -- "
                    "keeping the watch alive and firing instead",
                    loop.id,
                )
                return False
        finally:
            _release_mutation_lock(settle_lock)
        self._emit("expired", loop)
        return True

    still_open = _reads_still_open(observation, fallback=verdict.outcome is irq.Outcome.FALLBACK)
    if monitor.terminal_delivered and (
        still_open or (observation is None and verdict.outcome is irq.Outcome.QUIET)
    ):
        # A kept delivered marker reaches ordinary observation only after its
        # settlement-only re-probes stayed indeterminate. A definite still-open
        # reading is that re-probe's ``gone``: the delivered terminal ended, so the
        # marker must not settle a later terminal without its turn. Cleared the way
        # the ``gone`` settlement clears it: staged and written under ``_lock``, and
        # published only once that write landed, so a snapshot another writer takes
        # meanwhile still stores the marker. A failed write leaves it as stored, and
        # the next tick that reads the subject open retries.
        cleared = False
        try:
            async with self._lock:
                if loop.id in self._loops and loop.monitor is monitor:
                    staged = deepcopy(loop)
                    staged_monitor = staged.monitor
                    assert staged_monitor is not None
                    staged_monitor.terminal_delivered = ""
                    try:
                        await self._write_monitor_snapshot_locked(
                            self._monitor_snapshot_with_replacement(loop, staged)
                        )
                    except asyncio.CancelledError:
                        # The writer re-raises only after the write settled, so
                        # the store holds the staged state and memory takes it.
                        monitor.terminal_delivered = ""
                        raise
                    monitor.terminal_delivered = ""
                    cleared = True
        except Exception:
            logger.exception(
                "AutoNudge: could not persist the cleared delivered terminal marker for %s",
                loop.id,
            )
        if cleared:
            self._terminal_reprobe_unknowns.pop(loop.id, None)
            logger.info(
                "AutoNudge: loop %s had its subject come back after the final turn "
                "was delivered -- observing it normally again",
                loop.id,
            )

    if monitor.terminal_pending and still_open:
        # The subject came BACK. A gated loop defers its settlement as a durable
        # debt because only a delivered turn can carry the news, and that debt
        # outlives the observation that created it -- so a closed PR that is
        # REOPENED while the final fire is still owed would have its next
        # delivered turn claim the stale debt and deactivate a watch whose
        # subject is live again. Nothing else cleared it: the marker was written
        # once and read at settlement, which is the same absence-shaped defect
        # this review has now found twelve times.
        #
        # Only a TRUSTWORTHY reading clears it, and that needs BOTH signals to
        # agree: the reading reached the subject, and the kernel reached a verdict
        # about it. A reading that did not reach the subject proves nothing, and a
        # FALLBACK says the kernel could not conclude -- letting either erase real
        # debt would lose the terminal news for good, the opposite of the rule that
        # failure resolves toward spending.
        monitor.terminal_pending = ""
        try:
            async with self._lock:
                await self._write_monitor_snapshot_locked()
        except Exception:
            # NOT rolled back -- and there is deliberately no saved copy to roll
            # back TO. Restoring the debt here to keep memory and disk in
            # agreement is the right instinct almost everywhere and the
            # wrong one here: a trustworthy live observation has just DISPROVED
            # the debt, so restoring it lets the next delivered turn settle a
            # terminal state that has ended and silently stop a watch whose
            # subject is alive. The divergence is safe in exactly one direction --
            # memory saying "no debt" keeps the watch running, and if the process
            # restarts before the write lands, the disk's stale debt comes back and
            # the tick RE-OBSERVES it (an outstanding debt never spends the
            # observation-free follow-up tick), which clears it again. So the
            # failure path converges instead of stopping work.
            logger.exception(
                "AutoNudge: could not persist the cleared terminal debt for %s -- "
                "keeping it cleared in memory so a live subject is not settled",
                loop.id,
            )

    if publish_failed:
        # Nothing durable to screen against, so nothing to screen: fire, the same
        # answer the in-flight marker gives when its own write will not land.
        # Placed after the terminal-debt block so that block still ran, and
        # before the judge so it is never asked about a reading the record
        # refused.
        return False
    if verdict.outcome is irq.Outcome.QUIET:
        return await gated_tick.quiet_tick(
            _GateHost(self),
            loop,
            monitor,
            verdict=verdict,
            observation=observation,
            reading_unchanged=reading_unchanged,
            staged_pr_seen=staged_pr_seen,
            short_digest=short_digest,
            staged_for_spec=staged_for_spec,
            staged_for_message=staged_for_message,
        )

    # WAKE, and FALLBACK, both spend a turn. FALLBACK is counted separately
    # from a wake so the metering cannot flatter itself: a gate that never
    # works would otherwise read as a busy, well-used watch.
    monitor.quiet_streak = 0
    if verdict.outcome is irq.Outcome.WAKE:
        # NOT charged here. A wake is a DELIVERED turn, and this tick has not
        # delivered one yet -- the fire that follows can still be refused (a
        # busy slot, a callback error, a loop deactivated mid-flight). Charging
        # now would report a turn that never ran and would hand out the
        # follow-up allowance for it, so the next tick would skip its
        # observation to protect work that was never started. The charge is
        # claimed at the one point delivery is confirmed, in
        # :meth:`_run_fire_cycle`. A process that dies in between charges
        # nothing, which is the right direction: never invent a turn.
        #
        # The claim CARRIES the kernel's wake text, because ``verdict.body`` is the
        # only place the probe's briefs exist: a gated loop's fire path builds its
        # prompt from the loop's own message and has no envelope for them, so letting
        # the verdict go out of scope here is why a delivered work-ledger wake said
        # nothing about which item moved. Written on the WAKE arm alone -- a quiet
        # tick observed no news and a fallback observed nothing, so neither may
        # overwrite text an earlier wake is still owed, and the follow-up tick that
        # retries a refused fire returns before polling and produces no verdict of
        # its own.
        #
        # ADDED to a wake still owed, never written over it: a tick a worker's push
        # brought forward polls while a wake is owed, and the probe has already
        # spent the earlier report, so this verdict's body names only the newer one.
        self._pending_monitor_wake[loop.id] = _with_owed_wake(
            self._pending_monitor_wake.get(loop.id, ""), str(verdict.body or "")
        )
    else:
        # A fallback is an OBSERVATION outcome, not a delivery, so it is
        # counted here where it happened.
        monitor.gate_fallbacks += 1
    monitor.last_observed_at = time.time()
    self._persist_soon()
    return False
