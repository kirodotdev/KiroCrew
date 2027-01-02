"""Which steps of a KAS session's start are needed with the Runtime Fabric on.

**Parking.** Main loads a session a person waits on twice when its agent brings MCP servers:
parked in the start agent first, so that Kiro Crew's servers, which the start waits for,
connect before the agent's (:mod:`kiro_crew.acp.kas_start_agent`). With the fabric on Kiro
Crew's are web servers, and the engine connects those
:data:`~kiro_crew.engine_start_load_fabric.WEB_SLOTS` at a time, in a queue apart from the
servers it starts itself. Where all of them get a slot at once, the order gains nothing and
the session is loaded once.

**The switch.** Main ends every start with a ``session/set_mode`` to the session's agent. A
session the engine already runs in that agent gets the same prompt, tools and permissions
without it.
"""

from __future__ import annotations

from typing import Any, cast

from kiro_crew import runtime_ownership
from kiro_crew.acp._dispatch import parse_session_modes
from kiro_crew.acp.kas_agents_registered import active_registered_entry
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.mcp_session_report import required_managed_servers, roster_names
from kiro_crew.acp.mcp_start_wait import first_prompt_brief_wait
from kiro_crew.engine_start_load_fabric import WEB_SLOTS
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.start_priority import StartPriority


def parking_needed(
    runtime: object,
    load: dict[str, Any],
    agents: list[dict[str, Any]] | None,
    session_key: str | None,
) -> bool:
    """Whether the servers this start waits for could stand behind others when *load*, a KAS
    ``session/load`` a person waits on, is sent as it is.

    *agents* is its batch before the wire dropped Kiro Crew's own keys, the session's agent
    first. True too where the order cannot be known: one waited for is not a web server, or
    the engine starts the ``mcp.json`` servers itself.
    """
    stamp = (agents or [{}])[0].get(CREW_SETTINGS_MCP_KEY)
    if not isinstance(stamp, dict) or stamp["optedIn"] or stamp["legacy"]:
        return True
    own = load["_meta"]["kiro"]["customAgents"][0]
    required = required_managed_servers(load, own["id"])
    waited = {
        *required,
        *first_prompt_brief_wait(load, own["id"], required, StartPriority.FOREGROUND),
    }
    if not waited <= set(roster_names([s for s in load["mcpServers"] if "url" in s])):
        return True
    # A registry pointer names neither a command nor a url, so it counts. The agent's servers
    # sent on the session stand behind Kiro Crew's (``hoist_servers_for_session``).
    ahead = sum("command" not in server for server in own.get("mcpServers", {}).values())
    table = cast(FabricRuntimeOwnership, runtime_ownership.table())
    beside = table.web_places_beside(runtime, session_key or "")
    return beside + ahead + len(waited) > WEB_SLOTS


def switch_needed(agents: list[dict[str, Any]] | None, answer: dict[str, Any], mode: str) -> bool:
    """Whether a session must still be switched to *mode*, its agent's id on the wire.

    Not when *answer*, the one to ``session/new`` or ``session/load``, names it. An agent
    that brings MCP servers is always switched to: that is what queues them behind Kiro
    Crew's. *agents* is the batch the request registered; a host that got none has no agent
    of ours to be in.
    """
    own = active_registered_entry(agents, "", mode)
    return own is None or bool(own.get("mcpServers")) or parse_session_modes(answer)[1] != mode
