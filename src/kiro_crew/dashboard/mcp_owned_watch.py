"""Who may use ``kirocrew-watch``, the server the gateway owns, through MCP events.

``kirocrew-watch`` reads pull requests and workflow runs with the owner's ``gh`` sign-in.
Today a chat reaches that sign-in only by starting a pull request watch
(``monitor_watch``, or ``monitor_start`` on a pull request), so a chat may use the owned
server only where it may start one today. Asked before discovery and before each request
a holder sends for a row (``mcp_event_sink._permitted_for``), with nothing cached here,
and only for a name this gateway offers; any other name keeps the server's own answer.

1. Which server it is. The chat's holder (or, before one exists, the daemon's
   ``describe-session`` answer to this gateway) names the Register it registers with. A
   Register that is not the owned constants is the user's own server of that name, which
   reads with no ``gh`` of ours: the server's own answer stands.
2. ``autonudge_authz.loop_hosting_refusal`` says nothing for the chat's slot (a chat with
   memory that is not persistent, or a remote credential's turn, hosts no watch).
3. The spec the session runs grants ``@kirocrew-core/monitor_watch`` or
   ``monitor_start`` once the harness's own rules are applied: the spec KAS is handed
   (``kas_spec_projection.resolve_projected_spec``: the pinned file, approved additions,
   Crew's default servers, a checkout's switch-offs), its ``tools`` and ``excludedTools``
   as the projection sends them (``kas_agents.projected_tools``,
   ``projected_excluded_tools``, which fold in ``disabledTools``), and no ``deny`` rule
   that may reach the server (``default_crew_servers._permissions_reach_server``).
4. The governance ceiling (policy and profile) permits that tool for the chat's agent and
   app, asked as the PreToolUse gate asks it.

Anything that cannot be read is a no. ``None`` (not ``False``) while the chat's slot or the
daemon cannot be read, which sends nothing and asks again, as for any server.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from fnmatch import fnmatchcase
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
    """Whether the chat *session_key*, bound to *agent* and *app*, may use owned *server*.

    Called only once the server's own ``mcp`` ceiling said yes."""
    from kiro_crew.autonudge_authz import loop_hosting_refusal
    from kiro_crew.channel_host.deliver import _resolve_slot

    if state is None:
        return None
    owned = await _registers_owned(state, session_key, server)
    if owned is None:
        return None
    if not owned:
        return True  # The user's own server of that name: the server's own answer stands.
    try:
        slot = await _resolve_slot(state, session_key)
    except Exception:  # noqa: BLE001 - unread is not a yes
        logger.warning("owned watch: the chat's slot could not be read")
        return None
    if slot is None:
        return None
    if loop_hosting_refusal(slot):
        return False
    work_dir = _work_dir_of(slot)
    return await asyncio.to_thread(
        functools.partial(
            _spec_and_ceiling_permit, session_key, agent, app, audit, work_dir=work_dir
        )
    )


async def _registers_owned(state: Any, session_key: str, server: str) -> Optional[bool]:
    """Whether the chat's connection to *server* is the owned backend: its holder's
    Register, else the daemon's ``describe-session`` answer to this gateway. None when
    neither can be read."""
    from kiro_crew.mcp_gateway import owned_targets

    found = getattr(state, "_mcp_events", None)
    holders = getattr(found, "holders", None)
    if holders is None:
        return None
    holder = holders.holder(session_key, server)
    if holder is not None:
        return owned_targets.is_owned_register(holder.spec.register)
    from kiro_crew.mcp_gateway.resource_holder import describe_session

    path = holders._socket_path()
    if path is None:
        return None
    try:
        reply = await describe_session(path, session_key, server)
    except Exception:  # noqa: BLE001 - an unread answer is no answer
        logger.debug("owned watch: describe-session was not read", exc_info=True)
        return None
    register = reply.get("register") if reply.get("type") == "session-described" else None
    if not isinstance(register, dict):
        return None
    return owned_targets.is_owned_register(register)


def _work_dir_of(slot: Any) -> Optional[str]:
    """The folder the chat runs in, when the slot names one as an absolute path."""
    project = getattr(slot, "project", "")
    if isinstance(project, str) and project and Path(project).is_absolute():
        return project
    # shortcut: a chat with no absolute project folder is judged without a checkout's
    # switch-offs, which only take tools away; read the runtime's own cwd if one appears.
    return None


def _spec_and_ceiling_permit(
    session_key: str, agent: str, app: str, audit: bool, *, work_dir: Optional[str]
) -> bool:
    """Checks 3 and 4 of the module docstring. Blocking."""
    from kiro_crew.channel_host.auto_boot import mcp_server_permitted

    limits = _session_tool_limits(agent, work_dir)
    if limits is None:
        return False
    tools, excluded, denied = limits
    if denied:
        return False
    for tool in MONITOR_TOOLS:
        if not tool_granted(tools, excluded, MONITOR_SERVER, tool):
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


def _session_tool_limits(
    agent: str, work_dir: Optional[str]
) -> Optional[tuple[Any, list[str], bool]]:
    """``(tools, excludedTools, a deny rule may reach the server)`` of the spec the session
    runs, as KAS is handed it; None when it cannot be resolved. Blocking."""
    from kiro_crew.acp import kas_agents
    from kiro_crew.acp.default_crew_servers import _permissions_reach_server
    from kiro_crew.acp.harness.kas_spec_projection import resolve_projected_spec
    from kiro_crew.config.paths import kiro_agents_dir

    if not agent:
        return None
    try:
        spec, _anchor = resolve_projected_spec(
            kiro_agents_dir(), agent, work_dir, project_hooks=False
        )
        tools = kas_agents.projected_tools(spec, agent)
        excluded = kas_agents.projected_excluded_tools(spec, agent)
    except Exception:  # noqa: BLE001 - a spec that cannot be resolved grants nothing
        logger.warning("owned watch: the agent's spec could not be resolved")
        return None
    return tools, excluded, _permissions_reach_server(spec.get("permissions"), MONITOR_SERVER)


def tool_granted(tools: Any, excluded: list[str], server: str, tool: str) -> bool:
    """Whether KAS ``tools`` and ``excludedTools`` leave the agent ``@server/tool``.

    ``tools`` grants it as ``kiro_crew.agent_sdk.mcp_refs.entry_grants`` reads a grant
    (the strict reading). An exclusion takes it away as ``entry_reaches`` reads one (the
    wide reading, the safe one for taking away), and also as the engine matches a tool's
    id ``mcp_<server>_<tool>`` (the server spelled with ``-`` or ``_``) and its ``@mcp``
    tag, with ``*`` and ``?``.
    """
    from kiro_crew.agent_sdk.mcp_refs import entry_grants, entry_reaches

    ref = f"@{server}/{tool}"
    if tools != "*":
        if not isinstance(tools, list) or not any(entry_grants(t, ref) for t in tools):
            return False
    ids = {f"mcp_{server}_{tool}", f"mcp_{server.replace('-', '_')}_{tool}"}
    for entry in excluded:
        if not isinstance(entry, str):
            return False
        folded = entry.casefold()
        if entry_reaches(entry, ref) or folded in ("*", "@mcp", "@mcp/*"):
            return False
        if any(fnmatchcase(i, folded) for i in ids):
            return False
    return True
