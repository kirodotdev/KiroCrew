"""Who a session's MCP calls are made for, so a shared Crew backend can order its queue.

A shared Crew server (``kirocrew-core`` and its pooled siblings) serves every session
of the gateway from one queue. A person's call runs first, then a conductor's (its
wakes from worker reports and its patrol cycles drive every worker it dispatched),
then everyone else's, oldest first in each. gatewayd sets the origin on the caller
block from what the session start tells it; it orders the queue and grants nothing.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_files import (
    CONDUCTOR_AGENT_FILENAME,
    LEDGER_CONDUCTOR_AGENT_FILENAME,
    MATE_CONDUCTOR_AGENT_FILENAME,
    PIPELINE_CONDUCTOR_AGENT_FILENAME,
    SECURITY_CONDUCTOR_AGENT_FILENAME,
    TEAM_LEAD_AGENT_FILENAME,
)
from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON, ORIGINS
from kiro_crew.start_priority import StartPriority

#: The element ``env`` name a session start puts a conductor's origin under; the stub
#: reports it on its Register frame and an http grant carries it.
ORIGIN_ENV = "KIROCREW_STUB_ORIGIN"

#: Kiro Crew's own conductor specs, by name (positive identity).
CONDUCTOR_AGENTS: frozenset[str] = frozenset(
    name.removesuffix(".json")
    for name in (
        CONDUCTOR_AGENT_FILENAME,
        LEDGER_CONDUCTOR_AGENT_FILENAME,
        MATE_CONDUCTOR_AGENT_FILENAME,
        PIPELINE_CONDUCTOR_AGENT_FILENAME,
        SECURITY_CONDUCTOR_AGENT_FILENAME,
        TEAM_LEAD_AGENT_FILENAME,
    )
)


def origin_for(agent: object, start_priority: StartPriority) -> str:
    """A start's origin: a person waited on it, it runs a conductor, or neither (``""``)."""
    if start_priority is StartPriority.FOREGROUND:
        return ORIGIN_PERSON
    if isinstance(agent, str) and agent in CONDUCTOR_AGENTS:
        return ORIGIN_CONDUCTOR
    return ""


def attach_origin(entries: list[dict[str, Any]], origin: str) -> list[dict[str, Any]]:
    """*entries* naming a conductor *origin* in each element's ``env``; unchanged otherwise.

    A person's start is already named by its start priority
    (``session_servers.attach_stub_start_priority``). Copies each element.
    """
    if origin != ORIGIN_CONDUCTOR:
        return entries
    out: list[dict[str, Any]] = []
    for entry in entries:
        shaped = dict(entry)
        raw_env = shaped.get("env")
        env = [e for e in raw_env if isinstance(e, dict)] if isinstance(raw_env, list) else []
        env = [e for e in env if e.get("name") != ORIGIN_ENV]
        env.append({"name": ORIGIN_ENV, "value": origin})
        shaped["env"] = env
        out.append(shaped)
    return out


def origin_from_frame(register: Any, caller: Any, *, person: bool) -> str:
    """A Register or claim frame's origin: a person's start, else the one it names."""
    if person:
        return ORIGIN_PERSON
    named = (register.get("origin") if isinstance(register, dict) else None) or (
        caller.get("origin") if isinstance(caller, dict) else None
    )
    return str(named) if named in ORIGINS else ""


async def stamp_session_origin(
    pooled: list[dict[str, Any]],
    agent: object,
    start_priority: StartPriority,
    session_key: str,
) -> list[dict[str, Any]]:
    """*pooled*'s stubs stamped with the start's priority and origin, for create and load.

    A conductor is named by its spec (:data:`CONDUCTOR_AGENTS`) or by owning a work
    ledger (``turn_class``), so a conductor on any spec, and one whose session came
    back by ``session/load``, has its calls queued as a conductor's.
    """
    from kiro_crew.mcp_gateway.session_servers import attach_stub_start_priority

    pooled = attach_stub_start_priority(pooled, start_priority)
    origin = origin_for(agent, start_priority)
    if not origin and session_key:
        from kiro_crew import turn_class
        from kiro_crew.agent_budget import PRIORITY_CONDUCTOR

        own_class, _share = await turn_class.classify(session_key)
        if own_class == PRIORITY_CONDUCTOR:
            origin = ORIGIN_CONDUCTOR
    return attach_origin(pooled, origin)
