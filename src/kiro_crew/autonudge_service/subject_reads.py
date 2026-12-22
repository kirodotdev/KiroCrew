"""Between-cycle reads of a legacy loop's pull request, costing no model turn.

Two readers of the same one-call fact (``gh_pr.fetch_state``), each covering a
place the observation gate never reaches:

* **An ungated loop's sleep.** ``gate=False`` keeps the loop off the gate, so a
  terminal reading can never end it and a quiet reading can never suppress it --
  its owner reads comments and advisory findings the typed reading cannot see.
  That opt-out also meant nothing watched the pull request between cycles, so a
  head that went conflicting waited out the whole interval before its loop saw
  it. ``sleep_until_cycle`` reads the subject every ``SUBJECT_READ_SECS`` while
  the loop sleeps and ends the sleep early, once per head, when the head
  conflicts with its base; a refused cycle leaves that wake owed and a delivered one
  answers it (``settle_conflict_wake``), as does, for the next sleep, a tick cancelled
  before its fire. That is the only thing it may do: it never suppresses a cycle, never
  acts on a terminal reading, and an unread subject only goes on sleeping.
* **A held gated loop.** A loop paused for an unanswered approval fires nothing, which
  also left it blind: a pull request that merged during the hold kept its loop
  active and paused until someone came back. ``hold_tick`` reads the subject of a
  held GATED loop on every held tick; a merged or closed pull request settles it
  the way the gate settles it on its terminal reading, recorded on its monitor. A
  held ungated loop reads nothing and is never settled here, as on main: the
  opt-out's promise covers the hold too. The hold itself is unchanged: no cycle is
  fired, no bound is spent, and ``release_approval_hold`` re-arms it toward its
  deadline.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import time
from copy import deepcopy
from typing import TYPE_CHECKING

from kiro_crew import probes
from kiro_crew.autonudge_service.maintenance import _release_mutation_lock
from kiro_crew.autonudge_service.model import (
    APPROVAL_HOLD,
    MONITOR_TERMINAL_REASON,
    SUBJECT_READ_SECS,
    NudgeLoop,
    credit_held_runtime,
    hold_span,
)
from kiro_crew.autonudge_service.subject import loop_subject
from kiro_crew.autonudge_service.timers import _held_tick_rearms
from kiro_crew.monitoring.models import MonitorOutcome
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.probes import gh_pr

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.deadline_clock import DeadlineClock

logger = logging.getLogger("kiro_crew.autonudge")

#: Runtime-only marks on ``loop.__dict__``, as ``model``'s hold starts are, so neither
#: is stored: the conflict a sleep last ended on, kept until a fire settles it, and a
#: woken conflict whose cycle was refused, which ends the next sleep again. That sleep
#: takes the owed mark back, so only another refused fire owes it once more.
_WOKE_FOR = "_subject_woke_for"
_WAKE_OWED = "_subject_wake_owed"


#: The longest one stretch of a sleep runs before the wall clock is read again.
_WALL_CHECK_SECS = 60.0

#: Set by :func:`sleep_until_cycle` for routing part ``scheduler`` on: the shared
#: clock and the schedule id ``_nap`` parks on instead of ``asyncio.sleep``.
_NAP_CLOCK: contextvars.ContextVar[tuple[DeadlineClock, str] | None] = contextvars.ContextVar(
    "autonudge_nap_clock", default=None
)


def nap_schedule_id(loop_id: str) -> str:
    """The schedule id a loop's sleep parks on, on the shared deadline clock."""
    return f"autonudge.loop:{loop_id}"


async def _nap(secs: float, due: float = math.inf) -> None:
    """The sleep this module waits on: one seam, so a test counts sleeps without a clock.

    It sleeps *secs*, or until the wall clock reaches *due*, whichever comes first.
    ``asyncio.sleep`` runs on ``time.monotonic()``, which stands still while the host
    is suspended on Linux and macOS, so one long sleep begun before a suspend waits
    out its whole remainder after the resume. There the nap is slept in stretches of
    at most ``_WALL_CHECK_SECS``, each ending on a look at the wall clock, so it
    outlives a resume by one stretch at most. The stretches still add up to *secs*:
    a host that stays awake sleeps exactly that, and a wall clock stepped back never
    lengthens the nap. Windows keeps the one sleep: on its coarser loop clock each
    sleep can end a little early, which many stretches would add up.
    """
    on_clock = _NAP_CLOCK.get()
    if on_clock is not None:
        # Routing part ``scheduler`` on: one park on the shared clock, which wakes
        # every ``max_nap`` to read the wall clock -- the same suspend rule as the
        # stretches below. Windows keeps its one sleep: no wall deadline.
        clock, schedule_id = on_clock
        wall_due = None if IS_WINDOWS else due
        await clock.sleep(schedule_id, max(0.0, secs), wall_due=wall_due)
        return
    while True:
        stretch = secs if IS_WINDOWS else min(secs, _WALL_CHECK_SECS)
        await asyncio.sleep(stretch)
        secs -= stretch
        if secs <= 0 or time.time() >= due:
            return


def _pr_message(loop: NudgeLoop) -> str:
    """The probe message for the one pull request *loop* names, or ``""``."""
    target = loop_subject(loop)
    if target is None or target.kind != probes.GH_PR:
        return ""
    return target.message


async def _read_state(message: str) -> gh_pr.PrObservation | None:
    """One off-loop state read, or ``None`` when nothing usable came back."""
    try:
        observation = await asyncio.get_running_loop().run_in_executor(
            None, gh_pr.fetch_state, message
        )
    except Exception:
        # A message that can never parse is the gate's concern, not this read's;
        # here it, like every forge failure, is simply no reading.
        logger.debug("AutoNudge: between-cycle subject read failed", exc_info=True)
        return None
    return observation if observation.reached else None


async def sleep_until_cycle(svc: AutoNudgeService, loop: NudgeLoop, delay: float) -> None:
    """:func:`_sleep_until_cycle`, its naps on the shared clock under routing part ``scheduler``.

    ``on``: every ``_nap`` of this sleep parks on the injected clock under the loop's
    schedule id. ``shadow``: today's sleep, with the deadline noted on the clock
    while it runs. The read of the mode is the service's, made once at its start.
    """
    clock = getattr(svc, "deadline_clock", None)
    mode = getattr(svc, "_clock_mode", "off")
    if clock is None or mode == "off":
        await _sleep_until_cycle(svc, loop, delay)
        return
    schedule_id = nap_schedule_id(loop.id)
    if mode == "shadow":
        clock.note(schedule_id, delay)
        try:
            await _sleep_until_cycle(svc, loop, delay)
        finally:
            clock.drop_note(schedule_id)
        return
    token = _NAP_CLOCK.set((clock, schedule_id))
    try:
        await _sleep_until_cycle(svc, loop, delay)
    finally:
        _NAP_CLOCK.reset(token)


async def _sleep_until_cycle(svc: AutoNudgeService, loop: NudgeLoop, delay: float) -> None:
    """Sleep *delay* seconds, ending early when an ungated loop's head needs a re-sync.

    A loop with a monitor, a gated loop, a loop naming no single pull request and a
    sleep of at most one read interval each take one plain sleep. Time is
    counted from the sleeps themselves rather than a clock, so a cancelled or
    patched sleep cannot leave this spinning. The wall clock only ever ends the sleep
    sooner, on a host that was suspended through part of it: once that clock has
    passed both *delay* and the loop's own deadline. A sleep armed short of the
    deadline (a runtime budget's wake) therefore still counts awake time until the
    cycle is due, and so does a monitor waiting on its dispatched turn's report.
    ``CancelledError`` propagates.
    """
    due = max(time.time() + delay, loop.next_due_ts)
    if loop.monitor is not None and loop.monitor.completion_evidence_deadline > 0:
        # A dispatched turn does no work on a suspended host, so its time to
        # report is counted awake.
        due = math.inf
    if loop.gate or loop.monitor is not None or delay <= SUBJECT_READ_SECS or not _pr_message(loop):
        await _nap(delay, due)
        return
    remaining = delay
    while remaining > SUBJECT_READ_SECS:
        await _nap(SUBJECT_READ_SECS, due)
        if time.time() >= due:
            return
        remaining -= SUBJECT_READ_SECS
        # Re-derived each read: an instruction edit can retarget the loop mid-sleep.
        message = _pr_message(loop)
        if not message or not loop.active or loop.approval_stalled:
            continue
        observation, took = await _timed_read(message)
        remaining -= took
        if observation is None:
            continue
        if not observation.is_conflicting:
            if observation.mergeability == "MERGEABLE":
                # Settled clean, so a later conflict on this same head is news again.
                svc._subject_wake_fp.pop(loop.id, None)
            continue
        fingerprint = _wake_fingerprint(observation)
        if (
            svc._subject_wake_fp.get(loop.id) == fingerprint
            and loop.__dict__.get(_WAKE_OWED) != fingerprint
        ):
            continue
        svc._subject_wake_fp[loop.id] = fingerprint
        loop.__dict__[_WOKE_FOR] = fingerprint
        loop.__dict__.pop(_WAKE_OWED, None)
        logger.info(
            "AutoNudge: loop %s's pull request %s conflicts with its base -- firing its cycle now",
            loop.id,
            observation.subject,
        )
        return
    await _nap(max(0.0, remaining), due)


def settle_conflict_wake(loop: NudgeLoop, delivered: bool) -> None:
    """Settle the conflict wake *loop*'s sleep last ended on, once a fire returned.

    A delivered cycle answers it, and any wake still owed. A refused or failed one
    answered nothing: the wake stays owed, so the next sleep ends again at its first
    read of that same conflict instead of waiting out the interval toward the
    deadline a busy turn's end re-arms.
    """
    woke = loop.__dict__.pop(_WOKE_FOR, None)
    if delivered:
        loop.__dict__.pop(_WAKE_OWED, None)
    elif woke is not None:
        loop.__dict__[_WAKE_OWED] = woke


def _wake_fingerprint(observation: gh_pr.PrObservation) -> str:
    """The conflict a wake answered: which pull request, at which head.

    The head alone is not enough: a loop retargeted to another pull request on
    the same commit (one branch, a different base) would read that pull
    request's conflict as already answered.
    """
    return f"{observation.host}/{observation.subject}@{observation.head}"


async def _timed_read(message: str) -> tuple[gh_pr.PrObservation | None, float]:
    """One read and the seconds it took, so a slow forge does not push the cycle late."""
    started = time.monotonic()
    observation = await _read_state(message)
    return observation, max(0.0, time.monotonic() - started)


async def hold_tick(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """One tick of an approval-held legacy loop: read its subject, maybe settle.

    Fires no cycle. Only a gated loop naming one pull request is read
    (``_held_tick_rearms``); an ungated or subject-less one reads nothing and is
    never settled here. A loop still held afterwards is re-armed one read interval
    out when it is read; a release re-arms it toward its own deadline instead,
    replacing this timer.
    """
    if not _held_tick_rearms(loop):
        return
    message = _pr_message(loop)
    if message:
        observation = await _read_state(message)
        if observation is not None and observation.is_terminal:
            if await _settle_terminal(svc, loop, message, merged=observation.merged):
                return
    if loop.active and _held_tick_rearms(loop) and svc._loops.get(loop.id) is loop:
        svc._arm_timer(loop, delay=SUBJECT_READ_SECS)


async def _settle_terminal(
    svc: AutoNudgeService, loop: NudgeLoop, message: str, *, merged: bool
) -> bool:
    """Deactivate a held loop whose pull request ended. True once committed.

    Persist before publishing: the transition is staged on a copy, written under
    ``_lock``, and applied to the live loop only once the awaited write returns, so
    no reader sees a settlement the store has not accepted, and a refused write
    leaves the loop held exactly as the store says. A cancellation while waiting
    for either lock has staged nothing. A held loop settles here on any surface,
    unlike on the gate, which defers it to a delivered turn: a held loop delivers
    no turn, so that debt could never be paid.
    """
    settle_lock = await svc._acquire_mutation_lock(loop.id)
    if settle_lock is None:
        return False
    try:
        async with svc._lock:
            # Re-checked under the locks: a release, a retarget or an opt-out
            # (``gate=False``) may have landed during the read, and a reading about the
            # old state must not settle the new one.
            if (
                svc._loops.get(loop.id) is not loop
                or not loop.active
                or not _held_tick_rearms(loop)
                or _pr_message(loop) != message
            ):
                return False
            outcome = MonitorOutcome.SUCCESS if merged else MonitorOutcome.BLOCKED
            now = time.time()
            staged = deepcopy(loop)
            # ``_held_tick_rearms`` admits only a gated loop, which carries its monitor,
            # so the outcome is recorded there, as the gate records it.
            if staged.monitor is None:
                return False
            staged.monitor.outcome = outcome
            staged.monitor.stopped_reason = MONITOR_TERMINAL_REASON
            staged.monitor.stopped_at = now
            # The hold spends none of the budget, so its span is handed back the way a
            # release hands it back: the wall span on ``created_ts``, which a restart
            # reads, and the monotonic span on the budget's anchor once applied.
            since = loop.approval_stalled_at
            _start, held = hold_span(loop, APPROVAL_HOLD, since, now)
            created = staged.created_ts
            if (
                held
                and isinstance(created, (int, float))
                and not isinstance(created, bool)
                and created > 0
            ):
                staged.created_ts = created + max(0.0, now - since)
            staged.stopped_reason = MONITOR_TERMINAL_REASON
            staged.approval_stalled = False
            staged.approval_stalled_at = 0.0
            staged.active = False
            try:
                await svc._write_monitor_snapshot_locked(
                    svc._monitor_snapshot_with_replacement(loop, staged)
                )
            except asyncio.CancelledError:
                # The writer drains its write before propagating, so by here the
                # settlement is on disk: publish it, tell the user, keep the cancel.
                _apply_settlement(loop, staged, held)
                svc._emit("expired", loop)
                raise
            except Exception:
                logger.exception(
                    "AutoNudge: could not persist the held loop %s's terminal settlement -- "
                    "it stays held",
                    loop.id,
                )
                return False
            _apply_settlement(loop, staged, held)
    finally:
        _release_mutation_lock(settle_lock)
    logger.info(
        "AutoNudge: held loop %s's pull request %s -- loop settled",
        loop.id,
        "merged" if merged else "closed unmerged",
    )
    svc._emit("expired", loop)
    return True


def _apply_settlement(loop: NudgeLoop, staged: NudgeLoop, held: float) -> None:
    """Copy a committed settlement's fields onto the live loop, keeping its monitor object.

    *held* is the hold's monotonic span, handed back to the budget's anchor.
    """
    previous_created = loop.created_ts
    loop.active = staged.active
    loop.stopped_reason = staged.stopped_reason
    loop.approval_stalled = staged.approval_stalled
    loop.approval_stalled_at = staged.approval_stalled_at
    loop.created_ts = staged.created_ts
    credit_held_runtime(loop, previous_created, held)
    if loop.monitor is not None and staged.monitor is not None:
        loop.monitor.outcome = staged.monitor.outcome
        loop.monitor.stopped_reason = staged.monitor.stopped_reason
        loop.monitor.stopped_at = staged.monitor.stopped_at
