"""``POST|DELETE /api/remote-mcp-share``: the shared remote MCP session route.

A strict internal path (``_STRICT_INTERNAL_API_PATHS``) bound through
``mcp_routes._deferred``, so the gateway boot path never imports the share. The
handler re-asserts internal authority and the Unix-socket transport itself; see
:mod:`kiro_crew.mcp_gateway.remote_share`.
"""

from __future__ import annotations

from aiohttp import web


async def api_remote_mcp_share(request: web.Request) -> web.StreamResponse:
    from kiro_crew.mcp_gateway.remote_share import handle

    return await handle(request)
