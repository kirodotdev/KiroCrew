"""The composition root of the event-routing core: wires real collaborators in.

The only module of the core that may reach the gateway's singletons; everything
it builds receives them as arguments.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import routing_core
from kiro_crew.deadline_clock import DeadlineClock, DueFanout
from kiro_crew.event_core.ports import Guard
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


def cron_guards() -> tuple[Guard, ...]:
    """The budget and cap guards the cron router checks before a handler runs.

    None today: a cron run's caps (timeout, auto-pause, admission) are the cron
    service's own and run inside the handler, as they do with the core off.
    """
    return ()


def inbound_guards() -> tuple[Guard, ...]:
    """The guards the inbound routers (``mcp_events``, ``channel_host``, ``webhooks``)
    check before a handler runs.

    None today: each inbound source's gates (the ``mcp`` ceiling, the server-ready
    gate, the webhook's auth, claim and capacity) run before the router, as they do
    with the core off.
    """
    return ()


def deadline_clock() -> tuple[DeadlineClock, DueFanout]:
    """The gateway's one shared clock (routing part ``scheduler``) and its due fan-out.

    Built at boot and injected into the cron, heartbeat and AutoNudge services;
    started before they start and stopped after they stop.
    """
    fanout = DueFanout()
    return DeadlineClock(fanout), fanout
