"""``POST /api/aws-access``: the gateway leg of the ``aws_access`` tool.

An MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``): the caller must hold
the internal authority and a session key the transport attests. The decision is
``aws_vend.access.answer``; this handler only establishes who is asking. Bound
through ``mcp_routes._deferred`` so the gateway boot path never imports it.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.member_memory_auth import session_key_is_attested


async def api_aws_access(request: web.Request) -> web.Response:
    """Answer one ``aws_access`` call for the caller's own, attested session."""
    from kiro_crew.aws_vend import access

    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        access.audit(
            "denied", session_key or "unknown", "-", "session_unattested", access.OPERATION
        )
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"},
            status=403,
        )
    body, error = await read_bounded_json(request)
    if error is not None:
        return error
    return web.json_response(await access.answer(session_key, body))
