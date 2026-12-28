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
3. The session has ``@kirocrew-core/monitor_watch`` or ``monitor_start``, judged on the
   agent batch its live start registered, the one KAS holds
   (``agent_sdk.kas_tool_view.kas_session_has_mcp_tool``: the entry it runs now, by
   mode id; its ``tools``, ``excludedTools`` and ``deny`` rules, matched with
   ``mcp_refs``). The live start is the session's provider, when it is alive. A new
   subscription needs that live start to say yes. A row that exists keeps the tools
   stamped on it at subscribe time (:func:`stamp_for`, ``source.stamp`` in the Event
   service's store) while no live start exists, as after a gateway restart before the
   chat's next start; once one exists it is judged on it, and a no ends the row. A live
   start with no agent batch (kiro-cli, Claude, Codex: only KAS registers one) has no
   such tool, so its chats are refused.
4. The governance ceiling (policy and profile) permits that tool for the chat's agent and
   app, asked live every time, as the PreToolUse gate asks it.

``None`` (send nothing, ask again) while the slot or the daemon cannot be read; any other
unknown is a no.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The server whose tools start a pull request watch today.
MONITOR_SERVER = "kirocrew-core"
#: The tools that start one. Either is enough: each can watch a pull request.
MONITOR_TOOLS = ("monitor_watch", "monitor_start")
#: The key of the stamp in a row's ``source.stamp``.
STAMP_KEY = "owned_watch_tools"


async def live_watch_tools(state: Any, session_key: str) -> Optional[tuple[str, ...]]:
    """The monitor tools *session_key*'s live start has, or None with no live start."""
    from kiro_crew.agent_sdk.kas_tool_view import kas_session_has_mcp_tool

    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return None
    provider = sessions.get_provider(session_key)
    if provider is None or await sessions.is_provider_alive(session_key) is not True:
        return None
    return tuple(t for t in MONITOR_TOOLS if kas_session_has_mcp_tool(provider, MONITOR_SERVER, t))


async def stamp_for(state: Any, session_key: str) -> Optional[dict[str, Any]]:
    """What a new row on the owned server stores: the monitor tools the live start has."""
    tools = await live_watch_tools(state, session_key)
    return {STAMP_KEY: list(tools)} if tools else None


def _stamped_tools(row: Optional[dict[str, Any]]) -> tuple[str, ...]:
    source = row.get("source") if isinstance(row, dict) else None
    stamp = source.get("stamp") if isinstance(source, dict) else None
    raw = stamp.get(STAMP_KEY) if isinstance(stamp, dict) else None
    if not isinstance(raw, list):
        return ()
    return tuple(t for t in raw if t in MONITOR_TOOLS)


async def owned_watch_permitted(
    state: Any,
    session_key: str,
    server: str,
    agent: str,
    app: str,
    *,
    audit: bool = False,
    row: Optional[dict[str, Any]] = None,
) -> Optional[bool]:
    """Whether the chat *session_key*, bound to *agent* and *app*, may use owned *server*.

    *row* is the stored row when the question is about one that exists. Called only once
    the server's own ``mcp`` ceiling said yes."""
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
    tools = await live_watch_tools(state, session_key)
    if tools is None:
        # No live start (a gateway restart, the chat idle since): a row keeps its stamp.
        tools = _stamped_tools(row) if row is not None else ()
    if not tools:
        return False
    return await asyncio.to_thread(_ceiling_permits, session_key, agent, app, audit, tools)


def _ceiling_permits(
    session_key: str, agent: str, app: str, audit: bool, tools: tuple[str, ...]
) -> bool:
    from kiro_crew.channel_host.auto_boot import mcp_server_permitted

    return any(
        mcp_server_permitted(
            session_key,
            agent,
            f"{MONITOR_SERVER}/{tool}",
            app=app,
            audit=audit,
            tool_name="mcp_event_subscription",
        )
        for tool in tools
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
