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
    offered: bool = True,
) -> Optional[bool]:
    """Whether the chat *session_key*, bound to *agent* and *app*, may use owned *server*.

    *offered* False is a name of the owned table this gateway does not offer: only an
    agent that defines a server of that name itself (the user's own) passes, on the
    ceiling already asked; any other is refused, as the daemon could still serve the
    owned one."""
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
    if not offered:
        return await asyncio.to_thread(_defines_own, agent, server)
    if loop_hosting_refusal(slot):
        return False
    return await asyncio.to_thread(
        functools.partial(_spec_and_ceiling_permit, session_key, server, agent, app, audit)
    )


def _defines_own(agent: str, server: str) -> bool:
    """Whether every spec *agent* may run defines a server named *server*. Blocking."""
    specs = _agent_specs(agent)
    return bool(specs) and all(
        isinstance(spec.get("mcpServers"), dict) and server in spec["mcpServers"] for spec in specs
    )


def _spec_and_ceiling_permit(
    session_key: str, server: str, agent: str, app: str, audit: bool
) -> bool:
    """Checks 2 and 3 of the module docstring. Blocking."""
    from kiro_crew.channel_host.auto_boot import mcp_server_permitted

    specs = _agent_specs(agent)
    if not specs:
        return False
    for spec in specs:
        own = spec.get("mcpServers")
        if isinstance(own, dict) and server in own:
            # The agent defines a server of this name: it is the user's, never the owned one.
            return False
    for tool in MONITOR_TOOLS:
        # Every spec the name may resolve to must give the tool: a reading of the wrong
        # one is never a yes.
        if not all(spec_reaches_tool(spec, MONITOR_SERVER, tool) for spec in specs):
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


def _agent_specs(agent: str) -> list[dict[str, Any]]:
    """Every spec *agent* may run: the agents folder's and the crewmates folder's, when
    both hold one by that name. Empty when none, or any, cannot be read. Blocking."""
    from kiro_crew.agent_discovery import read_agent_spec_strict
    from kiro_crew.agent_parts.spec_lookup import agent_spec_path
    from kiro_crew.config.paths import mate_agents_dir

    if not agent:
        return []
    specs: list[dict[str, Any]] = []
    try:
        paths: list[Optional[Path]] = [agent_spec_path(agent)]
        if mate_agents_dir().is_dir():
            paths.append(agent_spec_path(agent, agents_dir=mate_agents_dir()))
        for path in paths:
            if path is None:
                continue
            spec = read_agent_spec_strict(path, operation="mcp_owned_watch", source="mcp_events")
            if not isinstance(spec, dict):
                return []
            specs.append(spec)
    except (OSError, ValueError):
        logger.warning("owned watch: the agent's spec could not be read")
        return []
    return specs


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


#: Characters that make an ``excludedTools`` entry or a rule pattern a glob.
_GLOB = frozenset("*?[")


def _may_name(ref: str, server: str, tool: str) -> bool:
    """Whether *ref*, in any spelling a host may use, can name ``@server/tool``.

    Read wide on purpose: a false yes costs a refused subscription, a false no would
    hand the owner's ``gh`` to an agent the author took the tool from. Any glob, any
    ``mcp_`` or ``@mcp`` form, any spelling of the server (case and ``-``/``_``
    folded) and the bare tool name count."""
    folded = ref.casefold()
    if _GLOB.intersection(folded) or folded.startswith(("mcp_", "@mcp")):
        return True
    flat = folded.replace("-", "_")
    return server.casefold().replace("-", "_") in flat or flat in (tool, f"@{tool}")


#: Rule capabilities that may cover an MCP tool. A rule of another capability (a file
#: or network rule) does not take a tool away.
_TOOL_CAPABILITIES = frozenset({"mcp", "all", "tool", "tools"})


def _taken_away(spec: dict[str, Any], server: str, tool: str) -> bool:
    """Whether an ``excludedTools`` entry or a ``deny`` rule may take ``@server/tool``
    away. Anything unreadable, and any rule this cannot rule out, counts as taking it."""
    excluded = spec.get("excludedTools")
    if excluded is not None and not isinstance(excluded, list):
        return True
    for ref in excluded or ():
        if not isinstance(ref, str) or _may_name(ref, server, tool):
            return True
    permissions = spec.get("permissions")
    if permissions is not None and not isinstance(permissions, dict):
        return True
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    if rules is not None and not isinstance(rules, list):
        return True
    for rule in rules or ():
        if not isinstance(rule, dict):
            return True
        if rule.get("effect") != "deny":
            continue
        capability = rule.get("capability")
        if isinstance(capability, str) and capability.casefold() not in _TOOL_CAPABILITIES:
            continue
        match = rule.get("match")
        if not match or not isinstance(match, list):
            return True  # A deny rule with no match denies everything of its capability.
        if any(not isinstance(p, str) or _may_name(p, server, tool) for p in match):
            return True
    return False
