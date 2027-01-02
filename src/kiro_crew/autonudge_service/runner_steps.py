"""The old engine's steps and arming rules, as the conductor patrol's runner calls them.

``events/`` imports only the listed names of this package
(``test/test_event_imports_of_the_service.py``), so the runner
(:class:`kiro_crew.events.ledger_patrol.PatrolRunner`) is handed this module instead of
importing ``firing`` and ``timers``. Each function reads its owner's name at call time, so
a patch on ``firing`` or ``timers`` reaches the runner as it reaches the old engine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.autonudge_service import firing, timers

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service.model import NudgeLoop


async def wait_for_tick(svc: AutoNudgeService, loop: NudgeLoop, delay: float | None) -> bool:
    """``firing._wait_for_tick``: the boot turn and the countdown."""
    return await firing._wait_for_tick(svc, loop, delay)


async def run_admitted(
    svc: AutoNudgeService, loop: NudgeLoop, callback: Callable[[NudgeLoop], Awaitable[None]]
) -> None:
    """``firing._run_admitted``: the tick under the service's admission."""
    await firing._run_admitted(svc, loop, callback)


async def tick_prologue(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """``firing._tick_prologue``."""
    return await firing._tick_prologue(svc, loop)


async def left_to_a_loop_job(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """``firing._left_to_a_loop_job``."""
    return await firing._left_to_a_loop_job(svc, loop)


async def tick_rules(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """``firing._tick_rules``."""
    await firing._tick_rules(svc, loop)


def arms_refused(svc: AutoNudgeService) -> bool:
    """``timers._arms_refused``."""
    return timers._arms_refused(svc)


def arm_toward_deadline(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    *,
    after_turn: bool,
    armed: asyncio.Task[Any] | None,
    arm: Callable[[NudgeLoop, float], None],
) -> None:
    """``timers._arm_toward_deadline``."""
    timers._arm_toward_deadline(svc, loop, after_turn=after_turn, armed=armed, arm=arm)


def retire_timer(
    svc: AutoNudgeService,
    loop_id: str,
    task: asyncio.Task[Any] | None,
    *,
    drop_claims: bool,
    owe_push: bool,
) -> None:
    """``timers._retire_timer``."""
    timers._retire_timer(svc, loop_id, task, drop_claims=drop_claims, owe_push=owe_push)


def backoff(failures: int, idle_secs: float) -> float:
    """The refused-fire backoff after *failures* in a row, as ``firing._settle_fire_cycle``
    and the patrol keeper's retry compute it."""
    shift = min(failures - 1, timers._REARM_BACKOFF_MAX_SHIFT)
    return float(
        min(timers._REARM_BACKOFF_SECS * (2**shift), timers._REARM_MAX_BACKOFF_SECS, idle_secs)
    )
