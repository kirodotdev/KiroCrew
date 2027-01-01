"""Who may keep a ``kirocrew-watch`` row, the server the gateway owns, through MCP events.

``kirocrew-watch`` reads pull requests with the owner's sign-in. A chat reaches it only
through its own ``monitor_watch`` or ``monitor_start`` call with ``deliver: "events"``
(``session_directive_apply_monitor._monitor_watch_events``): that call has passed the harness's
own tool limits, core dispatch's ``managedToolPolicy``, the PreToolUse gate and the arm
authorization before any row exists. The generic ``subscribe`` refuses the owned server
(``mcp_event_sink``). What is asked here, before discovery and before each request a
holder sends for a row (``mcp_event_sink._permitted_for``), with nothing cached, and
only for a name this gateway offers:

1. Which server it is. The chat's holder (or, before one exists, the daemon's
   ``describe-session`` answer to this gateway) names the Register it registers with. A
   Register that is not the owned constants is the user's own server of that name, which
   reads with no sign-in of ours: the server's own answer stands.
2. ``autonudge_authz.loop_hosting_refusal`` says nothing for the chat's slot (a chat with
   memory that is not persistent, or a remote credential's turn, hosts no watch). For a
   row it is the tab the row sends to, never another tab of the same session.
3. The governance ceiling (policy and profile) permits the tool that armed the row,
   ``kirocrew-core/monitor_watch`` or ``kirocrew-core/monitor_start`` (a row saved without
   one is ``monitor_watch``'s), for the chat's agent and app, asked live every time, as the
   PreToolUse gate asks it.

Like a monitor loop armed today, a row does not ask again whether the chat's later
starts still carry the tool: the loop's tick reads only its own record
(``monitoring.controller.MonitorController.tick``).

``None`` (send nothing, ask again) while the slot or the daemon cannot be read; any other
unknown is a no.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The tool whose call creates a row, and whose ceiling each row is asked again: the one
#: the row names (``state.tool``), else this one, which armed every row saved before
#: ``monitor_start`` could arm one.
MONITOR_TOOL = "kirocrew-core/monitor_watch"
#: The tools that arm a watch row.
WATCH_TOOLS = frozenset({MONITOR_TOOL, "kirocrew-core/monitor_start"})


async def owned_watch_permitted(
    state: Any,
    session_key: str,
    server: str,
    agent: str,
    app: str,
    *,
    audit: bool = False,
    to: Optional[str] = None,
    tool: Optional[str] = None,
) -> Optional[bool]:
    """Whether the chat *session_key*, bound to *agent* and *app*, may use owned *server*.

    *to* is the address of the row asked about, whose tab is the one judged, and *tool*
    the tool that armed it, whose ceiling is asked (:data:`MONITOR_TOOL` when it names
    none, or one that arms no watch). Called only once the server's own ``mcp`` ceiling
    said yes."""
    from kiro_crew.autonudge_authz import loop_hosting_refusal
    from kiro_crew.channel_host.auto_boot import mcp_server_permitted
    from kiro_crew.channel_host.deliver import _resolve_slot, _resolve_tab
    from kiro_crew.scheduling.chat_wakes import conversation_in

    if state is None:
        return None
    owned = await registers_owned(state, session_key, server)
    if owned is None:
        return None
    if not owned:
        return True  # The user's own server of that name: the server's own answer stands.
    chat = conversation_in(to) if to is not None else None
    if to is not None and chat is None:
        return False  # An address that names no conversation of this build hosts nothing.
    try:
        slot = (
            await _resolve_tab(state, chat.tab)
            if chat is not None
            else await _resolve_slot(state, session_key)
        )
    except Exception:  # noqa: BLE001 - unread is not a yes
        logger.warning("owned watch: the chat's slot could not be read")
        return None
    if slot is None:
        return None
    if loop_hosting_refusal(slot):
        return False
    return await asyncio.to_thread(
        mcp_server_permitted,
        session_key,
        agent,
        tool if tool in WATCH_TOOLS else MONITOR_TOOL,
        app=app,
        audit=audit,
        tool_name="mcp_event_subscription",
    )


async def registers_owned(state: Any, session_key: str, server: str) -> Optional[bool]:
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
