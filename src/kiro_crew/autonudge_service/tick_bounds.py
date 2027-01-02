"""A loop tick's bounds and holds, shared by the engines that tick a loop.

:func:`_tick_bounds` is the ladder a prompt loop's tick runs before its gate, in a fixed
order; ``firing._run_timer_callback`` runs it for every prompt loop. Each rule writes
through the service's store and re-arms through its ``_arm_timer`` /
``_arm_from_deadline``. The functions are :class:`~kiro_crew.autonudge.AutoNudgeService`
methods, bound on the class by name, as :mod:`~kiro_crew.autonudge_service.firing`'s are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.autonudge_service.model import (
    _CONSECUTIVE_FAILURE_STANDDOWN_AFTER,
    _START_FAILURE_BACKOFF_AFTER,
    _START_FAILURE_STANDDOWN_AFTER,
    CONSECUTIVE_FAILURE_REASON,
    PERSON_WAIT_HOLD,
    SESSION_START_FAILURE_REASON,
    STOP_SENTINEL_REASON,
    NudgeLoop,
    credit_held_runtime,
    hold_span,
    note_hold_start,
    runtime_budget_exceeded,
    runtime_elapsed,
)
from kiro_crew.autonudge_service.subject_reads import hold_tick
from kiro_crew.autonudge_service.timers import (
    _ACTING_TIMER,
    _REARM_BACKOFF_MAX_SHIFT,
    _REARM_BACKOFF_SECS,
    _REARM_MAX_BACKOFF_SECS,
    _current_task_or_none,
)
from kiro_crew.edition_locks import runtime_fabric_on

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


async def _stand_down_failed_cycles(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Stop *loop* on its failed-cycle streak; whether the tick ends here.

    ``_timer`` read the streak without the lock. The stop re-takes the threshold
    on the live row under the lock ``update`` holds, the same lock
    ``notify_cycle_failed`` writes its charge under, so only a charge the store
    took can stop the loop. Three answers:

    * the recheck found the streak below the threshold: ``False``, and the tick
      goes on toward delivery;
    * the stop committed (the recheck passed on an active loop, and ``update``
      left it inactive with ``consecutive_failures``): ``expired`` goes out and
      the tick ends;
    * anything else (a maintenance hold refused the mutation, the row is gone, a
      pause or another bound got there first): the tick ends with no ``expired``,
      since no stop of this bound was committed for the notice to describe.
    """
    below = False
    was_active = False

    def _still_failing(live: NudgeLoop) -> bool:
        nonlocal below, was_active
        below = live.consecutive_failed_cycles < _CONSECUTIVE_FAILURE_STANDDOWN_AFTER
        was_active = live.active
        return not below

    stopped = await _tick_update(
        svc,
        loop.id,
        active=False,
        stopped_reason=CONSECUTIVE_FAILURE_REASON,
        precondition=_still_failing,
    )
    if below:
        return False
    committed = (
        was_active
        and stopped is not None
        and not stopped.active
        and stopped.stopped_reason == CONSECUTIVE_FAILURE_REASON
    )
    if not committed:
        logger.info(
            "AutoNudge: loop %s failed-cycle stand-down not applied (refused or "
            "already stopped); ending the tick without an expiry notice",
            loop.id,
        )
        return True
    logger.warning(
        "AutoNudge: loop %s stood down — %d consecutive cycles failed with "
        "nothing landing between them, so cycle %d would spend a turn to fail "
        "the same way; it stays inspectable and can be resumed once the cause "
        "clears",
        loop.id,
        loop.consecutive_failed_cycles,
        loop.cycle_count + 1,
    )
    svc._emit("expired", loop)
    return True


async def _tick_bounds(self: AutoNudgeService, loop: NudgeLoop) -> bool:
    """A prompt loop's bounds and holds for this tick, in their fixed order; whether the
    tick ends here.

    The stop sentinel, the remote report pull, the person-wait hold, the cycle cap (with
    the open-ledger extension), the approval hold, the runtime budget (with the same
    extension), the start-failure stand-down and backoff, and the failed-cycle
    stand-down. Each step that
    ends the tick has already written what it decided and re-armed the loop where it
    re-arms; ``False`` lets the tick go on to the gate and the fire.
    """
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
        return True
    # Remote dispatch (preview): pull this board's remote worker reports first, so the
    # hold and the gate below read them on this tick. A board with no remote item, or
    # a build with no puller, makes no peer call.
    await self._pull_remote_reports(loop)
    # The person-wait HOLD, ahead of both bounds: a work-ledger watch whose open items
    # all wait on a person, unchanged since its last delivered turn, has nothing to
    # read. Held, it fires no turn, takes no floor turn (the gate below is never
    # reached), and is neither extended nor stopped by a spent bound.
    if await self._holds_for_person_wait(loop):
        return True
    # Cycle cap reached?
    if loop.max_cycles and loop.cycle_count >= loop.max_cycles:
        if await self._extend_for_open_ledger(loop, "max_cycles"):
            return True
        logger.info("AutoNudge: loop %s reached max_cycles — deactivating", loop.id)
        await _tick_update(self, loop.id, active=False, stopped_reason="cycle_cap")
        # Reaching max_cycles is not a successful finish, and an ``updated`` event
        # alone looks like a user pressing Stop, so ``expired`` lets an observer
        # notify the user. Emitted after the update so a subscriber sees the final
        # deactivated state; a separate kind so benign updates never notify.
        self._emit("expired", loop)
        return True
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
        return True
    # Runtime budget: checked after the cycle cap (both spent -> the cap wins) and
    # before the fire, so a spent budget never buys one more turn. Same terminal
    # shape as the cap: deactivate and emit ``expired``.
    if runtime_budget_exceeded(loop):
        if await self._extend_for_open_ledger(loop, "max_runtime_secs"):
            return True
        logger.info(
            "AutoNudge: loop %s exceeded max_runtime_secs=%d — deactivating",
            loop.id,
            loop.max_runtime_secs,
        )
        await _tick_update(self, loop.id, active=False, stopped_reason="runtime_budget")
        self._emit("expired", loop)
        return True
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
        return True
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
            return True
    # Cycles that reached a session but ended ``error`` or ``timeout``
    # (``notify_cycle_failed``). None of the bounds above catches them, so without
    # this a loop burns its whole cycle cap producing nothing. No deferral tier: a
    # failed turn already spent its own time, and the threshold lets a couple of
    # transient errors through. One landed turn clears the streak; stand-down
    # deactivates and emits ``expired`` like the other bounds. With the runtime fabric
    # on, a work-ledger patrol whose board has open items backs off instead.
    if runtime_fabric_on():
        from kiro_crew.fabric_autonudge_firing import ledger_backoff  # noqa: PLC0415 -- on only

        past = loop.consecutive_failed_cycles - _CONSECUTIVE_FAILURE_STANDDOWN_AFTER
        kept = await ledger_backoff(self, loop, past, _ledger_has_open_items)
        if kept is not None:
            return kept
    if loop.consecutive_failed_cycles >= _CONSECUTIVE_FAILURE_STANDDOWN_AFTER:
        if await _stand_down_failed_cycles(self, loop):
            return True
        # The streak fell below the threshold under the lock (a turn landed since
        # this read), so the cycle goes ahead as if the read had come later.
    return False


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
    also sweeps retired peer slots to close (``remote_puller.sweep_closes``). Its
    answer, True when the board needed a pull, is kept in ``_remote_patrols`` until the
    next tick, for the stranded-loop reconciler.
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
        pulled = await pull(loop.slot_key)
    except Exception:  # noqa: BLE001 - a failed pull must never fail the tick
        pulled = False
        logger.debug("AutoNudge: remote report pull failed for loop %s", loop.id, exc_info=True)
    finally:
        if held:
            self._firing.discard(loop.id)
            self._pulled_forward.discard(loop.id)
    # Only a ``True`` answer marks the patrol remote; a loop removed during the pull
    # is not marked again, since its removal already cleared the mark.
    if pulled is True and loop.id in self._loops:
        self._remote_patrols.add(loop.id)
    else:
        self._remote_patrols.discard(loop.id)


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
    # hold's interval re-arm must not wake it on a schedule.
    if not loop.active or loop.approval_stalled or not self._observes_work_ledger(loop):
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


async def _commit_person_wait(svc: AutoNudgeService, loop: NudgeLoop, *, held: bool) -> bool:
    """Write the person-wait hold's start (*held*) or its release, durably. Blocking-free.

    The release hands the held time back to ``created_ts``, as the approval hold
    does: a hold fires nothing, so it must spend neither the runtime budget nor the
    backstop, and the tick that carries the news must not be the one that stops the
    loop. A stored start that is not a finite positive number (a hand-edited row)
    credits nothing rather than raising. True once the write landed; on a refused
    write every field is restored and False is returned.
    """
    async with svc._lock:
        # Staged on a copy and written first: the live loop -- which the REST row, the
        # inspect reading and the state frame read without the lock -- takes the new
        # fields only once the store has them, as ``release_approval_hold`` does.
        now = time.time()
        previous = loop.created_ts
        span = 0.0
        if held:
            new = (True, now, loop.created_ts)
        else:
            since = loop.waiting_on_person_at
            created = loop.created_ts
            # The budget's anchor is handed back the hold's span on the monotonic
            # clock; ``created_ts`` keeps the wall span, which is what a restart reads.
            _, span = hold_span(loop, PERSON_WAIT_HOLD, since, now)
            if (
                isinstance(since, (int, float))
                and not isinstance(since, bool)
                and 0 < since <= now
                and isinstance(created, (int, float))
                and not isinstance(created, bool)
                and created > 0
            ):
                created = created + (now - since)
            new = (False, 0.0, created)

        def _apply() -> None:
            loop.waiting_on_person, loop.waiting_on_person_at, loop.created_ts = new
            if held:
                note_hold_start(loop, PERSON_WAIT_HOLD, now)
            else:
                credit_held_runtime(loop, previous, span)

        staged = deepcopy(loop)
        staged.waiting_on_person, staged.waiting_on_person_at, staged.created_ts = new
        try:
            await svc._write_monitor_snapshot_locked(
                svc._monitor_snapshot_with_replacement(loop, staged)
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
