"""Whether the agent a message cron job dispatches still exists.

A job stores its agent by name. When that agent is renamed or uninstalled the
name resolves to nothing. Dispatched anyway, the backend runs some other agent
without the missing one's tool permissions, so an unattended run stops on
permission prompts nobody answers. The chat path refuses the same miss
(``turn_admission``); this is the cron twin, so the run fails with a reason the
user can act on instead.
"""

from __future__ import annotations

from typing import Any


def unavailable_cron_agent_message(agent_name: str) -> str:
    """The run error a job whose agent is gone records and alerts with."""
    return (
        f"Agent '{agent_name}' is no longer available. "
        "Edit this schedule to pick another agent, or delete it."
    )


def cron_agent_missing(cfg: Any, agent_name: str | None, project_dir: str | None) -> bool:
    """True only when *agent_name* is positively known to resolve to no agent.

    Blocking (the project scope is a directory read), so an async caller runs it
    in a thread. A blank name is the default agent, never missing. An incomplete
    installed-agent snapshot cannot prove a miss (a spec it skipped may still be
    on disk), so it answers False and the fire dispatches as before.
    """
    from kiro_crew.config.loader_agents import _resolve_agent_selection
    from kiro_crew.config.loader_snapshots import (
        materialized_snapshot_complete,
        refresh_materialized_agents,
    )

    name = (agent_name or "").strip()
    if not name or cfg is None:
        return False
    if _resolve_agent_selection(cfg, name, project_dir)[3]:
        return False
    # One rescan before failing a run on a miss: an agent added outside Kiro
    # Crew since the last scan is not in the snapshot yet. Fires are rare, so
    # the directory read is cheap here, unlike on every chat turn.
    refresh_materialized_agents()
    if not materialized_snapshot_complete():
        return False
    return not _resolve_agent_selection(cfg, name, project_dir)[3]


def unknown_cron_agent_refusal(
    agent_id: str, member_id: str = "", *, maker_session: str = "", job: Any = None
) -> str:
    """The refusal the cron tools give an agent no run of the job could start, else ``""``.

    The fire fails every run of a job whose stored agent resolves to nothing
    (:func:`cron_agent_missing`); a Bot's job is resolved by identity instead. A
    create (judged as what ``cron_capture_execution`` stores for *maker_session*)
    or a change of *job*'s agent is judged the same way, so a Bot's display name
    passed as ``agent`` is refused before anything is saved. The reply names each
    Bot's ``member_id`` and the installed agents, for the caller to retry with.
    A selection that does not resolve is left to the write, which refuses it.
    Blocking: it reads the configuration and the agents directory.
    """
    from kiro_crew.agent_discovery import is_internal_agent_spec, list_agents
    from kiro_crew.agent_files import member_label
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.cron_service.identity import cron_capture_execution, split_cron_agent_member
    from kiro_crew.subagent_standalone import visible_agent_names

    try:
        cfg = KiroCrewConfig.load()
        if job is None:
            agent, member = split_cron_agent_member(agent_id, member_id, config=cfg)
            bot_job = bool(cron_capture_execution(maker_session, "", agent, member).member_id)
            project_dir = None
        else:
            agent, bot_job, project_dir = agent_id, bool(job.member_id), job.project_path or None
    except (OSError, ValueError):
        return ""
    if bot_job or not cron_agent_missing(cfg, agent, project_dir):
        return ""
    bots = ", ".join(
        f"{member_label(key, row)!r} (member_id {key!r})"
        for key, row in cfg.agents.items()
        if getattr(row, "member_id", "")
    )
    shown, more = visible_agent_names(
        (info.name for info in list_agents() if not is_internal_agent_spec(info)), limit=12
    )
    agents = ", ".join(shown) + (f" (+{more} more)" if more else "")
    return (
        f"Error: no agent is named {agent!r}, so nothing was saved. To run a job as a Bot, "
        "create it with cron_add and the Bot's member_id, and leave agent empty. "
        f"Bots: {bots or 'none'}. Agents: {agents or 'none'}."
    )
