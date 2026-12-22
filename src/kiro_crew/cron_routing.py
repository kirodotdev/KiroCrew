"""The cron callback's Event Router: its bindings and its ``routing`` mode.

The gateway's cron callback (``slack/gateway_runtime/cron_fire.py``) runs inside
the run claim the timer or Run Now took, and its handlers are the four branches
that callback always had, in the same order:

1. ``stale_wake``: the stale-field wake job (``dashboard.stale_wake``);
2. ``checkin``: a Bot's managed check-in (``dashboard.goal_reminder``);
3. ``crew_api_schedule``: a Crew API schedule (``dashboard.crew_api_schedule_runs``);
4. ``automation``: every other job: command, script, reminder or agent turn.

``routing.core`` (less ``cron`` in ``routing.fallback``) picks how a run reaches them. ``off`` is the callback's own
branch chain. ``shadow`` keeps that chain and asks the router which binding it
would have picked (``EventRouter.shadow_resolve``). ``on`` dispatches through the
router, which awaits the same handler in the same task, so the claim, the
timeout, the result and the cancellation are the callback's as before, and the
current code settles the run.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew import routing_core
from kiro_crew.event_router import Binding, EventRouter

logger = logging.getLogger(__name__)

SOURCE = "cron"

BINDING_STALE_WAKE = "stale_wake"
BINDING_CHECKIN = "checkin"
BINDING_CREW_API_SCHEDULE = "crew_api_schedule"
BINDING_AUTOMATION = "automation"

Handler = Callable[[Any], Awaitable[Any]]


def routing_mode(cfg: object, part: str = SOURCE) -> str:
    """The mode the cron source runs in under *cfg* (``routing_core.mode``)."""
    return routing_core.mode(part, cfg)


def gateway_mode(gateway: object) -> str:
    """The cron source's mode for *gateway*: the live config, else its own ``_cfg``.

    Never raises: anything unreadable is ``off``, today's path.
    """
    try:
        from kiro_crew.config import live

        cfg = live.snapshot() or getattr(gateway, "_cfg", None)
    except Exception:
        return "off"
    return routing_mode(cfg)


def _is_stale_wake(job: Any) -> bool:
    from kiro_crew.dashboard import stale_wake

    return bool(stale_wake.is_stale_wake_job(job))


def _is_checkin(job: Any) -> bool:
    from kiro_crew.dashboard import goal_reminder

    return bool(goal_reminder.is_reminder_job(job))


def _is_crew_api_schedule(job: Any) -> bool:
    from kiro_crew.dashboard import crew_api_schedule_runs

    return bool(crew_api_schedule_runs.is_schedule_job(job))


def build_cron_router(
    *, managed: Callable[..., Awaitable[Any]], crew_api_schedule: Handler, automation: Handler
) -> EventRouter[Any, Any]:
    """The cron source's router over the callback's own handlers.

    *managed* is the check-in arm, called as ``managed(job, is_stale_wake=...)``.
    No binding authorizes: each handler runs its own fire-time gates, as it does
    with the router off.
    """

    async def _stale_wake(job: Any) -> Any:
        return await managed(job, is_stale_wake=True)

    async def _checkin(job: Any) -> Any:
        return await managed(job, is_stale_wake=False)

    return EventRouter(
        SOURCE,
        [
            Binding(BINDING_STALE_WAKE, _is_stale_wake, _stale_wake),
            Binding(BINDING_CHECKIN, _is_checkin, _checkin),
            Binding(BINDING_CREW_API_SCHEDULE, _is_crew_api_schedule, crew_api_schedule),
            Binding(BINDING_AUTOMATION, lambda _job: True, automation),
        ],
    )
