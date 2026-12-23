"""The rules of an agent that runs on a runner, from one Kiro Crew to another.

A Kiro engine asks before a call, and part of what the answer rests on is known to the
Kiro Crew that opened the session alone: the agent file's shell and write allowlists and
its denies. The computer the chat is on reads them off its session (:func:`agent_rules`)
and the chat's own Kiro Crew on the runner decides by them (:func:`follow_rules`,
``acp.remote_engine.joined_rules``).

DeepSeek asks about every call and is told no agent file, so its agent has nothing to
name but the tools its file bans, which that computer alone refuses.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_KAS,
    backend_from_stored,
)

#: Whose asks a runner decides only on the word of the computer the chat is on.
RULED_BACKENDS = frozenset({ACP_BACKEND_KAS, ACP_BACKEND_DEEPSEEK})


def needs_rules(harness: str) -> bool:
    """Whether a chat on *harness* (a stored backend id) says its agent's rules."""
    return backend_from_stored(harness) in RULED_BACKENDS


def agent_rules(provider: object, agent_id: str = "") -> dict[str, Any] | None:
    """What *provider*'s session holds its agents to; ``None`` when that cannot be said.

    Each agent's id, permission rules and gate-only records. Not its prompt, nor its
    servers with their keys. *agent_id* is the agent the chat runs, for a harness that
    registers none.
    """
    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    runtime = getattr(handle, "_runtime", None)
    if handle is not None and getattr(runtime, "acp_backend", None) == ACP_BACKEND_DEEPSEEK:
        banned = handle.spec_zero_tools or handle.spec_denied_tools
        return None if banned else {"agent": agent_id, "agents": []}
    # circular import: the ACP layer imports this package as it loads.
    from kiro_crew.acp.kas_parent_limits import CREW_PARENT_LIMITS_KEY
    from kiro_crew.acp.kas_permissions import CREW_ONLY_ENTRY_KEYS
    from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY

    kept = (CREW_ONLY_ENTRY_KEYS - {CREW_SETTINGS_MCP_KEY}) | {
        "id",
        "permissions",
        CREW_PARENT_LIMITS_KEY,
    }
    registered = getattr(provider, "kas_registered_agents", None)
    agent = getattr(provider, "kas_projected_agent", "")
    if not isinstance(registered, list) or not agent:
        return None
    agents = [{k: v for k, v in entry.items() if k in kept} for entry in registered]
    # An agent the engine brought itself has rules nobody here knows.
    return {"agent": agent, "agents": agents} if any(a.get("id") == agent for a in agents) else None


def follow_rules(provider: object) -> None:
    """Have *provider*'s joined session decide by the rules its engine names now."""
    from kiro_crew.acp.remote_engine import joined_rules

    handle = getattr(getattr(provider, "_client", None), "_handle", None)
    runtime = getattr(handle, "_runtime", None)
    if runtime is not None and joined_rules(runtime) is not None:
        runtime._harness.record_session_projection(handle, None, "")


__all__ = ["RULED_BACKENDS", "agent_rules", "follow_rules", "needs_rules"]
