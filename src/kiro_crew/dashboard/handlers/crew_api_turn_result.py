"""``POST /api/crew-api/turn-result``: the gateway leg of the ``submit_result`` tool.

An MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``): the caller must hold the
internal authority and a session key the transport attests, so a session hands a
result to its own turn and to no other. The checks are
``crew_api_structured_output.submit``; this handler only establishes whose turn it is.
Bound through ``mcp_routes._deferred`` so the gateway boot path never imports it.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard.crew_api_response_records import MAX_REPLY_BYTES
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.executors import result_check_executor
from kiro_crew.member_memory_auth import session_key_is_attested

_DASHBOARD_PREFIX = "dashboard:"

#: The tool posts ASCII-escaped JSON, where one character of a result can take six bytes
#: (``\\uXXXX``); ``structured.submit`` still holds the result to MAX_REPLY_BYTES of UTF-8.
_MAX_BODY_BYTES = 6 * MAX_REPLY_BYTES + 4096


async def api_crew_api_turn_result(request: web.Request) -> web.Response:
    """Keep one ``submit_result`` call's arguments as the caller's own turn's result."""
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"},
            status=403,
        )
    slot = None
    if session_key.startswith(_DASHBOARD_PREFIX):
        slot = request.app["state"].get_slot(session_key[len(_DASHBOARD_PREFIX) :])
    turn = structured.turn_of(slot) if slot is not None else None
    # A message running after a capped request's own turn asked for no result.
    if turn is None or not turn.writer_is_request:
        return web.json_response(
            {"error": "this turn asked for no result", "code": "no_result_asked"}, status=404
        )
    body, error = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None  # read_bounded_json answers an error for anything else
    arguments = body.get("arguments")
    if not isinstance(arguments, dict):
        return web.json_response(
            {"error": "the arguments must be a JSON object", "code": "invalid_result"},
            status=400,
        )
    # The check can run a child process per ``pattern`` string, so it has its own pool.
    wrong = await asyncio.get_running_loop().run_in_executor(
        result_check_executor(), structured.submit, turn, arguments
    )
    if wrong is not None:
        return web.json_response({"error": wrong, "code": "invalid_result"}, status=422)
    return web.json_response({"ok": True})
