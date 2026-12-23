"""The composition root of the event-routing core: wires real collaborators in.

The only module of the core that may reach the gateway's singletons; everything
it builds receives them as arguments.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew import routing_core
from kiro_crew.deadline_clock import DeadlineClock, DueFanout
from kiro_crew.runtime_port import Runtime
from kiro_crew.watch_queries import AutoNudgeLoopDrives


def loop_drives_query() -> AutoNudgeLoopDrives:
    """The watch side's ``LoopDrivesQuery`` over the running AutoNudge service."""
    from kiro_crew.autonudge import get_instance

    return AutoNudgeLoopDrives(get_instance, mode=lambda: routing_core.mode("watches"))


def gateway_runtime(gateway: Any) -> Runtime:
    """The runtime port for handlers running in *gateway*."""

    def admission_open() -> bool:
        sessions = getattr(gateway, "sessions", None)
        return getattr(sessions, "admission_closed", False) is not True

    return Runtime(loop_drives=loop_drives_query(), admission_open=admission_open)


def deadline_clock() -> tuple[DeadlineClock, DueFanout]:
    """The gateway's one shared clock (routing part ``scheduler``) and its due fan-out.

    Built after readiness when the part is not off, and injected into the cron,
    heartbeat and AutoNudge services as each starts;
    started before they start and stopped after they stop.
    """
    fanout = DueFanout()
    now, sleep = nap_time_source()
    return DeadlineClock(fanout, now=now, sleep=sleep), fanout


def nap_time_source() -> tuple[Callable[[], float], Callable[[float], Awaitable[object]]]:
    """``(now, sleep)`` as an Auto Nudge nap reads them today, resolved at call time.

    Through ``subject_reads``' own ``time`` and ``asyncio`` names, so a test that
    patches either there (or ``time.time`` / ``asyncio.sleep`` themselves) drives
    the clock exactly as it drives ``_nap``. Cron and the heartbeat pass the clock
    delays only, so the source changes nothing for them on a real host.
    """
    from kiro_crew.autonudge_service import subject_reads

    return (lambda: subject_reads.time.time()), (lambda s: subject_reads.asyncio.sleep(s))
