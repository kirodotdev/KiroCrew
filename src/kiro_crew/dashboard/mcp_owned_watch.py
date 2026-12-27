"""Who may use ``kirocrew-watch``, the server the gateway owns, through MCP events.

``kirocrew-watch`` reads pull requests and workflow runs with the owner's ``gh`` sign-in.
Today a chat reaches that sign-in only by starting a pull request watch
(``monitor_watch``, or ``monitor_start`` on a pull request), so a chat may use the owned
server only where it may start one today. That is three checks, all asked before
discovery and before each request a holder sends for a row
(``mcp_event_sink._permitted_for``), with nothing cached here:

1. ``autonudge_authz.loop_hosting_refusal`` says nothing for the chat's slot (a chat with
   memory that is not persistent, or a remote credential's turn, hosts no watch);
2. the chat's agent spec reaches ``@kirocrew-core/monitor_watch`` or
   ``@kirocrew-core/monitor_start`` in its ``tools``, with no ``excludedTools`` entry or
   ``deny`` rule that may cover it, and defines no server of the owned name itself;
3. the governance ceiling (policy and profile) the PreToolUse gate asks for that tool
   permits it for the chat's agent and app.

An unreadable slot, spec or ceiling is a no. ``None`` (not ``False``) only while the
chat's slot cannot be read, which sends nothing and asks again, as for any server.
"""

from __future__ import annotations

import asyncio
import fnmatch
import functools
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The server whose tools start a pull request watch today.
MONITOR_SERVER = "kirocrew-core"
#: The tools that start one. Either is enough: each can watch a pull request.
MONITOR_TOOLS = ("monitor_watch", "monitor_start")


async def owned_watch_permitted(
    state: Any,
    session_key: str,
    server: str,
    agent: str,
    app: str,
    *,
    audit: bool = False,
) -> Optional[bool]:
    """Whether the chat *session_key*, bound to *agent* and *app*, may use owned *server*."""
    from kiro_crew.autonudge_authz import loop_hosting_refusal
    from kiro_crew.channel_host.deliver import _resolve_slot

    if state is None:
        return None
    try:
        slot = await _resolve_slot(state, session_key)
    except Exception:  # noqa: BLE001 - unread is not a yes
        logger.warning("owned watch: the chat's slot could not be read")
        return None
    if slot is None:
        return None
    if loop_hosting_refusal(slot):
        return False
    return await asyncio.to_thread(
        functools.partial(_spec_and_ceiling_permit, session_key, server, agent, app, audit)
    )


def _spec_and_ceiling_permit(
    session_key: str, server: str, agent: str, app: str, audit: bool
) -> bool:
    """Checks 2 and 3 of the module docstring. Blocking."""
    from kiro_crew.channel_host.auto_boot import mcp_server_permitted

    spec = _agent_spec(agent)
    if spec is None:
        return False
    own = spec.get("mcpServers")
    if isinstance(own, dict) and server in own:
        # The agent defines a server of this name: it is the user's, never the owned one.
        return False
    for tool in MONITOR_TOOLS:
        if not spec_reaches_tool(spec, MONITOR_SERVER, tool):
            continue
        if mcp_server_permitted(
            session_key,
            agent,
            f"{MONITOR_SERVER}/{tool}",
            app=app,
            audit=audit,
            tool_name="mcp_event_subscription",
        ):
            return True
    return False


def _agent_spec(agent: str) -> Optional[dict[str, Any]]:
    """The spec *agent* runs, from the agents or the crewmates folder, or None. Blocking."""
    from kiro_crew.agent_discovery import read_agent_spec_strict
    from kiro_crew.agent_parts.spec_lookup import agent_spec_path
    from kiro_crew.config.paths import mate_agents_dir

    if not agent:
        return None
    try:
        path: Optional[Path] = agent_spec_path(agent)
        if path is None and mate_agents_dir().is_dir():
            path = agent_spec_path(agent, agents_dir=mate_agents_dir())
        if path is None:
            return None
        spec = read_agent_spec_strict(path, operation="mcp_owned_watch", source="mcp_events")
    except (OSError, ValueError):
        logger.warning("owned watch: the agent's spec could not be read")
        return None
    return spec if isinstance(spec, dict) else None


def spec_reaches_tool(spec: dict[str, Any], server: str, tool: str) -> bool:
    """Whether *spec* gives its agent ``@server/tool``: its ``tools`` name it (``*``,
    ``@server``, a glob over the server's tools, or the tool itself) and nothing may take
    it away. Any ``excludedTools`` entry or ``deny`` rule that may match counts as taking
    it away, so a reading this cannot be sure of is a no."""
    from kiro_crew.agent_sdk.mcp_refs import parse_tools_refs, per_tool_grants

    raw = spec.get("tools")
    tools: list[Any] = list(raw) if isinstance(raw, (list, tuple)) else []
    grant_all, servers = parse_tools_refs(tools)
    if not grant_all and server not in servers:
        return False
    named = per_tool_grants(tools, server)
    if named is not None and tool not in named:
        return False
    if named is None and not grant_all:
        # Whole server (``@server``) or a glob over its tools: the glob must match.
        prefix = f"@{server}/"
        patterns = [
            t[len(prefix) :]
            for t in tools
            if isinstance(t, str) and t.startswith(prefix) and t != prefix
        ]
        whole = f"@{server}" in tools
        if not whole and not any(fnmatch.fnmatchcase(tool, p) for p in patterns):
            return False
    return not _taken_away(spec, server, tool)


def _taken_away(spec: dict[str, Any], server: str, tool: str) -> bool:
    forms = (f"@{server}/{tool}", f"@{server}", "@mcp", f"mcp_{server}_{tool}", tool)
    excluded = spec.get("excludedTools")
    for ref in excluded if isinstance(excluded, list) else ():
        if not isinstance(ref, str):
            return True
        if any(fnmatch.fnmatchcase(form, ref) for form in forms):
            return True
        if ref.startswith(f"@{server}") and any(c in ref for c in "*?["):
            return True
    permissions = spec.get("permissions")
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    for rule in rules if isinstance(rules, list) else ():
        if not isinstance(rule, dict) or rule.get("effect") != "deny":
            continue
        if rule.get("capability") not in ("mcp", "all"):
            continue
        match = rule.get("match")
        if not match or not isinstance(match, list):
            return True
        for pattern in match:
            if not isinstance(pattern, str):
                return True
            if fnmatch.fnmatchcase(server, pattern.partition("/")[0]):
                return True
    return False
