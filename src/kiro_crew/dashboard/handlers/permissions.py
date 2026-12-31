"""``POST /api/slack/permissions``: the gateway leg of the ``permissions`` tool.

An MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``): the caller must hold the
internal authority and a session key the transport attests. This handler only
establishes who is asking; the decision is ``slack.permission_cards.answer``, which
passes one caller (a session whose running turn the owner's own Slack message opened)
and answers every other with one fixed sentence, no waiting record and no post. Bound
through ``mcp_routes._deferred`` so the gateway boot path never imports it.

The session mark is read here, with the arrival snapshot ``shared_turn`` takes for
this route, so a mark the owner's next turn clears mid-request cannot admit a request
a listed person's turn sent.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.member_memory_auth import session_key_is_attested


async def api_slack_permissions(request: web.Request) -> web.Response:
    """Answer one ``permissions`` call for the caller's own, attested session."""
    from kiro_crew.dashboard.shared_turn import _marked_for
    from kiro_crew.slack import permission_cards

    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        return web.json_response(
            {
                "error": "caller session is not attested",
                "code": "session_unattested",
                "text": permission_cards.NOT_OWNER_TURN_TEXT,
            },
            status=403,
        )
    marked = _marked_for(request, session_key)
    body, error = await read_bounded_json(request)
    if error is not None:
        return error
    text = await permission_cards.answer(session_key, body, marked=marked)
    return web.json_response({"ok": True, "text": text})
