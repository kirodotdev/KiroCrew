"""The dashboard's producer of MCP App renders for servers the KAS engine connects.

gatewayd produces a render for a stubbed server and marks the tool result with it
(:mod:`kiro_crew.mcp_gateway.backend_mcp_apps`). For a server the engine starts
itself, the terminal ``tool_call_update`` names the app in ``_meta.kiro.mcpApp``
instead, and :func:`spool_kas_app` produces the same spool record from it: it
fetches the view through ``_kiro/mcp/getResource``, parses it by the gateway's own
rules and writes a record with ``origin: "kas"``. The caller then hands the id to
``mcp_apps_render.handle_tool_result``, so the session binding, render-once claim,
redaction, broadcast and restore recovery are the gateway path's own.

Which path renders a call is ``kas_mcp_apps.owns_render``: a gateway marker, or a
server the session reaches through a gateway stub, leaves it to the gateway path, so one tool
call never renders twice.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.agent_sdk import kas_mcp_apps
from kiro_crew.mcp_apps_render import SPOOL_ORIGIN_KAS, find_marker

logger = logging.getLogger(__name__)


async def spool_kas_app(
    client: Any,
    *,
    mcp_app: Any,
    tool_input: Any,
    text: str,
    tool_call_id: str,
    producing_session_key: str,
    agent: str,
) -> str | None:
    """Write the spool record of the KAS-path app this tool result names; its id, or None.

    None, and nothing written, when the result names no app, the gateway path
    owns it, the session's process declared no MCP Apps, the off switches are
    set, or the view could not be read. The tool's text is shown either way.
    Never raises for a failure of its own; propagates ``CancelledError``.
    """
    app = kas_mcp_apps.app_from_meta(mcp_app)
    if app is None or not tool_call_id:
        return None
    channel = getattr(client, "kas_mcp_app_channel", lambda: None)()
    if not isinstance(channel, kas_mcp_apps.AppChannel):
        return None
    if not kas_mcp_apps.owns_render(
        app,
        gateway_marker=find_marker(text) is not None,
        gateway_stubs=channel.gateway_stub_names(),
    ):
        return None
    from kiro_crew.mcp_gateway.apps import parse_ui_contents, write_spool
    from kiro_crew.mcp_gateway.backend_mcp_apps import _mcp_apps_enabled
    from kiro_crew.mcp_gateway.mate_overlays import session_governance_identity

    try:
        # Read live, like the gateway's own gate: an off switch set after the
        # spawn stops new renders without a restart.
        if not await asyncio.to_thread(_mcp_apps_enabled):
            return None
        # The governance identity of the view's calls: the chat's agent, else the
        # one the session runs (a chat on the default agent names none), and a
        # crewmate's worker as that crewmate, as its gateway stubs are.
        identity = await asyncio.to_thread(
            session_governance_identity,
            producing_session_key,
            agent or str(getattr(client, "kas_projected_agent", "") or ""),
        )
        html, csp, permissions = await kas_mcp_apps.fetch_ui_resource(
            channel.send,
            session_id=channel.session_id,
            server_name=app.server_name,
            uri=app.resource_uri,
            app_tool_call_id=tool_call_id,
            parse=parse_ui_contents,
        )
        result = app.result or {}
        content = result.get("content")
        spool_id: str = await asyncio.to_thread(
            write_spool,
            {
                "origin": SPOOL_ORIGIN_KAS,
                "server": app.server_name,
                "tool": app.tool_name,
                "session_key": producing_session_key,
                "agent": identity,
                "html": html,
                "csp": csp,
                "permissions": permissions,
                "structured_content": result.get("structuredContent"),
                "tool_input": tool_input if isinstance(tool_input, dict) else None,
                "result_content": content if isinstance(content, list) else None,
                "kas_session_id": channel.session_id,
                "app_tool_call_id": tool_call_id,
            },
        )
    except kas_mcp_apps.FetchFailed as exc:
        logger.warning(
            "mcp-apps: no app for %r/%r; showing its text: %r",
            app.server_name,
            app.tool_name,
            exc,
        )
        return None
    except Exception:  # noqa: BLE001 -- the text still shows
        logger.warning("mcp-apps: KAS app spool failed for %r", app.server_name, exc_info=True)
        return None
    # %r: the resource URI is the server's own declaration and may carry a newline.
    logger.info(
        "mcp-apps: spooled KAS app %r for tool=%r server=%r id=%s",
        app.resource_uri,
        app.tool_name,
        app.server_name,
        spool_id,
    )
    return spool_id
