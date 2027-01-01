"""What becomes of a crewmate's own schedules when it is deleted."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection

    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)


def _names_an_installed_agent(job: Any) -> bool:
    """Whether *job* selects no Bot and names an agent of the person or its project. BLOCKING.

    Asked of the files themselves: the snapshot a run resolves from also holds the deleted
    Bot's own file, which stays, and the name of a spec that cannot be read. A Bot's
    private copy (``private_to``) is no agent of the person either.
    """
    from kiro_crew.agent_discovery import list_agents
    from kiro_crew.execution_context import execution_from_record

    if job.member_id:
        return False
    if job.execution_context is not None:
        # As a run reads it: a record that chose a Bot of the older sync, since pruned,
        # reads as its agent, and one that cannot be read cannot run.
        try:
            captured = execution_from_record({"execution_context": job.execution_context})
        except ValueError:
            return False
        if captured.selection_kind == "member":
            return False
    name = (job.agent_id or "").strip()
    agents = list_agents(project_dir=job.project_path or None)
    return any(info.name == name and not info.private_to for info in agents)


async def _runs_without_the_bot(job: Any) -> bool:
    """Whether *job*'s runs still start with the Bot gone: it stays on. Never raises: a
    question that fails is a no, so the schedule is paused."""
    try:
        if not await asyncio.to_thread(_names_an_installed_agent, job):
            return False
        from kiro_crew.dashboard import crew_api_schedule_runs

        if crew_api_schedule_runs.is_schedule_job(job):
            return await crew_api_schedule_runs.may_run(job)
        return True
    except Exception:
        logger.warning("crew delete: could not judge schedule %s", job.id, exc_info=True)
        return False


async def pause_member_schedules(
    crons: Any, name: str, cfg: KiroCrewConfig, *, only: Collection[str] | None = None
) -> tuple[list[str], bool]:
    """Turn off the schedules that wake a deleted crewmate. Never raises.

    With the Bot gone, every run of a schedule that is its turn would fail. It is
    paused, not removed: it is the person's. The slug is resolved from *cfg*, as the goal
    check-ins are, and a slug another live crew still derives keeps its schedules on.

    What runs as the Bot is what its pause holds (``bot_pause.runs_as_bot_alone``): the
    Bot's id, or its name on a schedule that stores no id, as the Crew API's do. One
    whose name is also an installed agent's runs that agent, and stays on
    (:func:`_runs_without_the_bot`). A reminder, a script and a command run no agent, so
    they still work and stay on; so does an app's schedule, which never runs as a Bot and
    can name a template alike.

    *only*, when given, is a set of job ids, and no job outside it is turned off. The
    Dashboard's delete passes the ids the cron store listed right after the Bot's record
    went: a job made later is left as it is, since it may be the schedule of a Bot made
    since under the same slug or name.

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
            or (only is not None and job.id not in only)
        ):
            continue
        try:
            if await _runs_without_the_bot(job):
                continue
            # In a worker thread, as the check-ins' removal is, and for its reason.
            if await asyncio.to_thread(crons.enable_job, job.id, False):
                paused.append(job.name or job.id)
        except Exception:
            # The Bot is gone, so a second delete cannot reach the rest.
            logger.warning("crew delete: could not pause schedule %s", job.id, exc_info=True)
            done = False
    return paused, done
