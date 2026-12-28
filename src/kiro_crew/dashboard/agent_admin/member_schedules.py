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

    A schedule names its Bot by ``member_id``, and with the Bot gone every run of it
    would fail. It is paused, not removed: it is the person's, who can resume it with
    another Bot. The slug is resolved from *cfg*, as the goal check-ins are, and a slug
    another live crew still derives keeps its schedules on.

    Returns ``(paused, done)``: the name of each schedule turned off, and False when
    the store could not be read or a schedule could not be turned off.
    """
    paused: list[str] = []
    try:
        # circular import: the facade imports this package's owners.
        from kiro_crew.dashboard.handlers.agents import _member_slug_is_claimed
        from kiro_crew.members import member_slug

        slug = member_slug(name, cfg)
        if await asyncio.to_thread(_member_slug_is_claimed, slug):
            return paused, True
        jobs = await crons.list_jobs_async(strict=True)
        # An unreadable store lists as empty; that is a failure, not "none".
        crons.raise_if_store_unreadable()
        for job in jobs:
            # In a worker thread, as the check-ins' removal is, and for its reason.
            if job.member_id == slug and await asyncio.to_thread(crons.enable_job, job.id, False):
                paused.append(job.name or job.id)
        return paused, True
    except Exception:
        logger.warning("crew delete: could not pause the schedules of %r", name, exc_info=True)
        return paused, False
