"""The work-ledger watch's quiet-floor code check and its hard backstop.

Bound into :func:`kiro_crew.autonudge_service.gate._monitor_tick_is_quiet`: at the
quiet floor the gate asks :func:`_floor_check_is_quiet` before it spends the turn,
and on every quiet tick :func:`_patrol_backstop` says whether the watch has gone too
long without one. The check's own rules live in
:mod:`kiro_crew.probes.ledger_floor_check`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Literal

from kiro_crew import probes
from kiro_crew.autonudge_service.model import NudgeLoop
from kiro_crew.monitoring.models import MonitorState

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


#: Longest a work-ledger watch goes without a delivered turn while its quiet-floor
#: code check keeps answering quiet. Checked on every quiet tick, outside the check,
#: so a defect in the check delays a dead worker's report by at most this plus one
#: interval. Two hours halves a four-hour blind spot for a few more turns a week;
#: the decision record in ``docs/decisions`` on the patrol floor check has the numbers.
_PATROL_BACKSTOP_SECS = 2 * 60 * 60

#: How far in the future a delivery stamp may sit before it is read as unreadable.
_STAMP_SKEW_SECS = 60.0

_Backstop = Literal["n/a", "clear", "due", "unknown"]


def _patrol_backstop(loop: NudgeLoop, monitor: MonitorState) -> _Backstop:
    """Where a work-ledger watch stands against :data:`_PATROL_BACKSTOP_SECS`.

    ``"n/a"`` for any other watch kind. The stamp is the loop's ``last_fire_ts``
    (persisted with the loop, so a restart keeps it), else its ``created_ts`` for a
    loop that has not fired yet. ``"unknown"`` when neither is a usable time, or the
    stamp sits in the future: the floor then delivers without consulting the code
    check, as it did before the check existed, and that delivery writes a fresh stamp.
    """
    if monitor.kind != probes.WORK_LEDGER:
        return "n/a"
    stamp = None
    for value in (loop.last_fire_ts, loop.created_ts):
        if not isinstance(value, bool) and isinstance(value, (int, float)) and value > 0:
            stamp = float(value)
            break
    now = time.time()
    if stamp is None or stamp != stamp or stamp > now + _STAMP_SKEW_SECS:
        return "unknown"
    return "due" if now - stamp >= _PATROL_BACKSTOP_SECS else "clear"


async def _floor_check_is_quiet(
    svc: AutoNudgeService, loop: NudgeLoop, monitor: MonitorState, ledger_idle: bool
) -> bool:
    """Whether the quiet-floor code check says this floor turn is not needed.

    Facts are read off the event loop (blocking ledger reads); any failure answers
    False, which delivers the floor turn.
    """
    from kiro_crew import ledger_wake
    from kiro_crew.probes import ledger_floor_check
    from kiro_crew.probes import work_ledger as ledger_probe

    try:
        facts = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: ledger_probe.floor_facts(
                monitor.target,
                ledger_idle=ledger_idle,
                running=svc._worker_running,
                closed=svc._worker_closed,
                looping=svc._worker_looping,
                held=svc._worker_loop_held,
                failing=lambda key: ledger_wake.worker_loop_failing(svc, key),
            ),
        )
        verdict = ledger_floor_check.decide(facts)
    except Exception:
        svc._floor_check_woke.add(loop.id)
        logger.warning(
            "AutoNudge: floor check raised for loop %s -- delivering the floor turn",
            loop.id,
            exc_info=True,
        )
        return False
    logger.info(
        "AutoNudge: loop %s floor check: %s (%s)",
        loop.id,
        "wake" if verdict.wake else "quiet, no turn",
        verdict.reason,
    )
    if verdict.wake:
        svc._floor_check_woke.add(loop.id)
    return not verdict.wake
