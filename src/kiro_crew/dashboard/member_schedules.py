"""What becomes of a crewmate's own schedules when it is deleted."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)


async def pause_member_schedules(
    crons: Any, name: str, cfg: KiroCrewConfig
) -> tuple[list[str], bool]:
    """Turn off the schedules that wake a deleted crewmate. Never raises.

    With the Bot gone, every run of a schedule that is its turn would fail. It is
    paused, not removed: it is the person's. The slug is resolved from *cfg*, as the goal
    check-ins are, and a slug another live crew still derives keeps its schedules on.

    What runs as the Bot is what its pause holds (``bot_pause.runs_as_bot_alone``): the
    Bot's id, or its name on a schedule that stores no id, as the Crew API's do. A
    reminder, a script and a command run no agent, so they still work and stay on; so
    does an app's schedule, which never runs as a Bot and can name a template alike.

    Returns ``(paused, done)``: the name of each schedule turned off, and False when
    the store could not be read or a schedule could not be turned off.
    """
    paused: list[str] = []
    try:
        # circular import: the facade's owners import this module.
        from kiro_crew.bot_pause import runs_as_bot_alone
        from kiro_crew.cron_service.mcp_check import runs_an_agent
        from kiro_crew.dashboard.handlers.agents import _member_slug_is_claimed
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        if await asyncio.to_thread(_member_slug_is_claimed, slug):
            return paused, True
        jobs = await crons.list_jobs_async(strict=True)
        # An unreadable store lists as empty; that is a failure, not "none".
        crons.raise_if_store_unreadable()
    except Exception:
        logger.warning("crew delete: could not pause the schedules of %r", name, exc_info=True)
        return paused, False
    done = True
    for job in jobs:
        if (
            not runs_an_agent(job)
            or (job.created_by or "").startswith("app:")
            or not runs_as_bot_alone(job, name, slug)
        ):
            continue
        try:
            # In a worker thread, as the check-ins' removal is, and for its reason.
            if await asyncio.to_thread(crons.enable_job, job.id, False):
                paused.append(job.name or job.id)
        except Exception:
            # The Bot is gone, so a second delete cannot reach the rest.
            logger.warning("crew delete: could not pause schedule %s", job.id, exc_info=True)
            done = False
    return paused, done
