"""Which app a cron caller's session runs for, and whether its schedule names an agent.

The cron handlers in :mod:`kiro_crew.dashboard.handlers.cron_jobs` call these two
helpers before an app session's ``cron_add`` or ``cron_update`` reaches the cron
tool, so an app's model-turn job always names one of the app's own agents.
Owning spec: docs/system-specs/modules/app-kit-platform.md.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.dashboard.state import DashboardState


def _session_app(session_key: str) -> str:
    """The app *session_key*'s execution record was captured for, or ``""``.

    The record is the one ``/api/spawn`` reads app identity from. A key with no
    readable record names no app. Reads the session record from disk.
    """
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = read_session_execution(session_key) if session_key else None
    except (OSError, ValueError):
        return ""
    return str(getattr(execution, "app", "") or "") if execution is not None else ""


async def _app_tool_schedule_lacks_agent(
    state: DashboardState, name: str, arguments: dict[str, Any], maker_session: str
) -> bool:
    """Whether an app session's ``cron_add`` or ``cron_update`` leaves a job with no agent.

    A ``cron_add`` is judged as the create it makes from *maker_session*: a job that
    names no agent runs on the agent that session runs on, which is the app's own
    unless the session itself runs on the owner's default. A ``cron_update`` is
    judged on the job it changes after a store re-read. If the job is not found,
    an update that names no agent is refused; an update that names an agent is
    left to the tool, whose ownership check refuses a job that is not the maker's.
    A found ``notify_only`` reminder runs no agent and is not judged. Arguments
    of the wrong type are left to the tool's own validation.
    """
    from kiro_crew.cron_service.identity import (
        app_schedule_lacks_agent,
        app_update_lacks_agent,
        names_no_agent,
    )

    agent = arguments.get("agent")
    if not isinstance(agent, (str, type(None))):
        return False
    if name == "cron_update":
        crons = getattr(state, "crons", None)
        job_id = arguments.get("job_id")
        if crons is None or not isinstance(job_id, str):
            return False
        job = await crons.get_job_async(job_id)
        if job is None:
            return names_no_agent(agent or "")
        return app_update_lacks_agent(job, agent or "")
    member, command, script = (arguments.get(k) for k in ("member_id", "command", "script"))
    if not all(isinstance(v, (str, type(None))) for v in (member, command, script)):
        return False
    return await asyncio.to_thread(
        app_schedule_lacks_agent,
        agent or "",
        member or "",
        command=command or "",
        script=script or "",
        notify_only=arguments.get("notify_only") is True,
        maker_session=maker_session,
    )
