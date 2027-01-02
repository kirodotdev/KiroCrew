"""The agents a scheduled job made from a session belongs to.

``cron_add`` and a chat's ``schedule`` ask each one's ``task`` profile for
``capabilities.cron``, and the job records them (``CronJob.creator_agents``).
"""

from __future__ import annotations

from typing import Any


def creating_agents(state: Any, session_key: str) -> tuple[str, ...]:
    """The agents of *session_key*: those the other capability gates read, else its live
    session's, for a session no tab or run names (a workflow step, a thread). Read on the
    loop, where the run registry is changed."""
    from kiro_crew.dashboard.handlers.messaging import _caller_agents

    agents = _caller_agents(state, session_key)
    if agents:
        return agents
    sessions = getattr(state, "sessions", None)
    get_agent = getattr(sessions, "get_agent", None)
    agent = get_agent(session_key) if get_agent is not None else ""
    get_selection = getattr(sessions, "get_agent_selection", None)
    selected = get_selection(session_key)[1] if get_selection is not None else ""
    return tuple(dict.fromkeys(a for a in (agent, selected) if isinstance(a, str) and a))


def recorded_agents(session_key: str) -> tuple[str, ...]:
    """The agent *session_key*'s execution record names, for a run this gateway does not
    hold, such as a terminal chat as a Bot. Blocking."""
    from kiro_crew.execution_context import read_session_execution

    record = read_session_execution(session_key)
    agent = (record.selection_name or record.template_id) if record is not None else ""
    return (agent,) if agent else ()
