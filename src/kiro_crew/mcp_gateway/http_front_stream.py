"""The GET side of the loopback MCP front: a session's server-to-client event stream.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front._handle_get``, ``http_front._next_event``) and owns everything these
read: the grants, the refusals, the rejoin and the keepalive interval, each looked
up on that module at call time so a test's patch there reaches this code.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional


async def _next_event(session: Any) -> Optional[dict[str, Any]]:
    """*session*'s next event, or ``None`` after a keepalive interval or at its close.

    The wait ends the moment the session closes (its ``ended`` event), so a closed
    session's GET stream returns at once and the runner's cleanup at a stop does
    not wait out the keepalive interval. An event already taken off the queue is
    returned even when the close came in the same tick, as the plain queue wait did.
    A newer GET cancels the pending get (``session.getter``): a queued event stays queued.
    """
    from kiro_crew.mcp_gateway import http_front as front

    get = session.getter = asyncio.ensure_future(session.events.get())
    ended = asyncio.ensure_future(session.ended.wait())
    try:
        await asyncio.wait(
            {get, ended}, timeout=front._SSE_KEEPALIVE_SECS, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        ended.cancel()
        if not get.done():
            get.cancel()
        if session.getter is get:  # a finished get holds its frame; a newer one stays
            session.getter = None
    if get.done() and not get.cancelled():
        return get.result()
    return None


async def _handle_get(request: Any) -> Any:
    from aiohttp import web

    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway import http_rule

    grant = await front._authorized_or_held(request)
    if grant is None or front._STATE.get("stopping"):
        return front._refuse(request, 401)
    session_id = request.headers.get("Mcp-Session-Id", "")
    server = request.match_info.get("server", "")
    if server in grant.registers:
        refusal = await http_rule.held_back(grant, server)
        if refusal is not None:  # as a POST: neither served nor rebuilt
            return http_rule.refused(request, grant, None, refusal)
    session = grant.sessions.get(session_id)
    if session_id and (session is None or session_id in grant.rebuilding):
        session = await front._rejoin(request, grant, server, session_id)
    if session is None or session.server != server:
        return front._refuse(request, 405 if grant in front._GRANTS.values() else 401)
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)  # a GET that cannot start ends no stream
    if (getter := getattr(session, "getter", None)) is not None:
        getter.cancel()  # one stream per session: the earlier one takes nothing more
    session.stream = me = object()
    while not session.closed and session.stream is me:
        msg = await _next_event(session)
        if msg is None:
            if session.closed or session.stream is not me:
                break
            await response.write(b": keepalive\n\n")
            continue
        try:
            await response.write(b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n")
        except (ConnectionError, asyncio.CancelledError):
            session._refuse_dropped(msg, "its GET stream ended")  # taken, never written
            raise
    return response
