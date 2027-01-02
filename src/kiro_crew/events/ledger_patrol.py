"""The conductor patrol's own clock on the Event side: one timer task per claimed patrol.

Nothing starts a :class:`PatrolRunner` yet. The step after this one gives a gateway a
runner behind an owner-only switch, and makes the old clock's callers forward what they
ask for a patrol the runner has claimed: ``timers._arm_timer`` to :meth:`PatrolRunner.arm`,
``timers._arm_from_deadline`` to :meth:`PatrolRunner.arm_from_deadline`,
``timers._cancel_timer`` to :meth:`PatrolRunner.cancel` and the boot replay in
``AutoNudgeService.start`` to :meth:`PatrolRunner.boot`.

The runner owns only the clock: which task is armed for a patrol, and when it wakes. Every
rule of a tick is the old engine's own code, called here instead of from
``firing._run_timer_callback``. The runner does not import them: it is handed
``autonudge_service/runner_steps.py`` (typed by :class:`TickSteps`), which names each step
and reads it from its owner at call time, so ``events/`` keeps to the names
``test_event_imports_of_the_service.py`` lists. The runner still depends on these
old-engine steps: the step that deletes the old engine must move them first. The steps:

* the wait and the admission (``firing._wait_for_tick``, ``firing._run_admitted``): the
  boot pacer, the countdown, and the same mutation lease, so a shutdown drains a tick of
  either engine alike;
* the tick (``firing._tick_prologue``, ``firing._left_to_a_loop_job``,
  ``firing._tick_rules``): the memory hold, the push marks, the bounds and holds
  (``tick_bounds._tick_bounds``), the gate (``gated_observe._monitor_tick_is_quiet``) and
  the fire with its settlement. The structured-monitor branch is left out: a patrol is
  never a structured monitor;
* the arming rules (``timers._arms_refused``, ``timers._arm_toward_deadline``,
  ``timers._retire_timer``) with this runner's table in place of ``svc._timers``.

The push marks, boot replays, fire window and pacer are the service's own sets, so a
patrol moves between the two engines with nothing to carry. One thing is the runner's
own: a tick that raises is caught here and counted failed. It is armed again with the
refused-fire backoff only when the tick left the patrol no other live timer and
delivered no turn; otherwise the clock stays as the tick left it (a push its fire window
deferred, or the re-arm a delivered turn's end will make). A patrol a tick leaves with
no timer on purpose is not the runner's to rescue: once the old clock's readers and arms
are forwarded, the old engine's reconciler sees the runner's timers and rescues such a
patrol through the forwarded arm, as it does any loop.

The timers are the service's to stop: once ``_cancel_timer`` is forwarded,
``AutoNudgeService.stop`` and ``shutdown`` retire them as they retire the old table's,
and shutdown leaves a tick inside drained bookkeeping to finish its record. The runner
has no stop of its own.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew.metrics import monitor_loops as monitor_loop_metrics

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService, NudgeLoop

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


class TickSteps(Protocol):
    """The old engine's steps the runner calls, as ``autonudge_service/runner_steps.py``
    names them. The runner still depends on each: the step that deletes the old engine
    moves them first."""

    async def wait_for_tick(
        self, svc: AutoNudgeService, loop: NudgeLoop, delay: float | None
    ) -> bool: ...

    async def run_admitted(
        self,
        svc: AutoNudgeService,
        loop: NudgeLoop,
        callback: Callable[[NudgeLoop], Awaitable[None]],
    ) -> None: ...

    async def tick_prologue(self, svc: AutoNudgeService, loop: NudgeLoop) -> bool: ...

    async def left_to_a_loop_job(self, svc: AutoNudgeService, loop: NudgeLoop) -> bool: ...

    async def tick_rules(self, svc: AutoNudgeService, loop: NudgeLoop) -> None: ...

    def arms_refused(self, svc: AutoNudgeService) -> bool: ...

    def arm_toward_deadline(
        self,
        svc: AutoNudgeService,
        loop: NudgeLoop,
        *,
        after_turn: bool,
        armed: asyncio.Task[Any] | None,
        arm: Callable[[NudgeLoop, float], None],
    ) -> None: ...

    def retire_timer(
        self,
        svc: AutoNudgeService,
        loop_id: str,
        task: asyncio.Task[Any] | None,
        *,
        drop_claims: bool,
        owe_push: bool,
    ) -> None: ...

    def backoff(self, failures: int, idle_secs: float) -> float: ...


class PatrolRunner:
    """The timer tasks of the patrols one service has claimed."""

    def __init__(self, svc: AutoNudgeService, steps: TickSteps) -> None:
        self._svc = svc
        #: The old engine's steps (``autonudge_service/runner_steps.py``), handed in so
        #: the Event side imports nothing of the auto-nudge service.
        self._steps = steps
        #: The armed timer task of each claimed patrol, by loop id.
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def task_of(self, loop_id: str) -> asyncio.Task[None] | None:
        """The timer task armed for *loop_id*, done or not, as ``svc._timers.get`` answers
        for the old clock."""
        return self._tasks.get(loop_id)

    def arm(self, loop: NudgeLoop, delay: float | None = None) -> None:
        """Replace *loop*'s timer with one that ticks in *delay* seconds (``None``: one
        interval), as ``timers._arm_timer`` does."""
        svc = self._svc
        if self._steps.arms_refused(svc):
            return
        self.cancel(loop.id, drop_claims=False)
        svc._pushed_ticks.discard(loop.id)
        svc._manual_ticks.discard(loop.id)
        self._tasks[loop.id] = asyncio.create_task(self._timer(loop, delay))

    def arm_from_deadline(self, loop: NudgeLoop, *, after_turn: bool = False) -> None:
        """Arm *loop* toward its saved deadline, as ``timers._arm_from_deadline`` does."""
        if self._steps.arms_refused(self._svc):
            return
        self._steps.arm_toward_deadline(
            self._svc,
            loop,
            after_turn=after_turn,
            armed=self._tasks.get(loop.id),
            arm=lambda target, delay: self.arm(target, delay),
        )

    def cancel(self, loop_id: str, *, drop_claims: bool = True, owe_push: bool = False) -> None:
        """Retire *loop_id*'s timer under ``timers._cancel_timer``'s rules."""
        svc = self._svc
        svc._boot_pacer.forget(loop_id)
        self._steps.retire_timer(
            svc, loop_id, self._tasks.pop(loop_id, None), drop_claims=drop_claims, owe_push=owe_push
        )

    def boot(self, loop: NudgeLoop) -> None:
        """The boot replay of an active patrol: a pushed tick now, paced with the other
        loops due at boot, as ``AutoNudgeService.start`` arms a work-ledger loop."""
        svc = self._svc
        self.arm(loop, 0.0)
        svc._pushed_ticks.add(loop.id)
        if loop.id in self._tasks:
            svc._boot_replays.add(loop.id)
            svc._boot_pacer.queue([loop.id])

    async def _timer(self, loop: NudgeLoop, delay: float | None) -> None:
        svc = self._svc
        if await self._steps.wait_for_tick(svc, loop, delay):
            await self._steps.run_admitted(svc, loop, self._tick)

    async def _tick(self, loop: NudgeLoop) -> None:
        """One tick of a claimed patrol: the old engine's steps, in its order."""
        svc = self._svc
        cycles = loop.cycle_count
        try:
            if await self._steps.tick_prologue(svc, loop):
                return
            if await self._steps.left_to_a_loop_job(svc, loop):
                return
            await self._steps.tick_rules(svc, loop)
        except Exception:  # noqa: BLE001 - an escape would leave the patrol with no timer
            logger.exception("patrol runner: a tick of loop %s failed", loop.id)
            monitor_loop_metrics.record_tick(loop, monitor_loop_metrics.OUTCOME_FAILED)
            # A delivered turn re-arms the patrol at its end, and a timer the tick armed
            # on its way out (a deferred push, a deferred turn-end arm) is the clock's
            # answer already: a backoff arm would replace either.
            if loop.cycle_count == cycles and not self._armed_elsewhere(loop.id):
                self._retry(loop)

    def _armed_elsewhere(self, loop_id: str) -> bool:
        """Whether *loop_id* has a live timer other than the running tick's, on either clock."""
        current = asyncio.current_task()
        for task in (self._tasks.get(loop_id), self._svc._timers.get(loop_id)):
            if task is not None and task is not current and not task.done():
                return True
        return False

    def _retry(self, loop: NudgeLoop) -> None:
        """Arm a patrol whose tick failed again, with the refused-fire backoff."""
        svc = self._svc
        if not loop.active or svc._loops.get(loop.id) is not loop:
            svc._rearm_fail_count.pop(loop.id, None)
            return
        n = svc._rearm_fail_count.get(loop.id, 0) + 1
        svc._rearm_fail_count[loop.id] = n
        self.arm(loop, self._steps.backoff(n, float(loop.idle_secs)))
