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


async def _next_event(session: Any, retired: Any = None) -> Optional[dict[str, Any]]:
    """*session*'s next event, or ``None`` after a keepalive interval, at its close or retired.

    The wait ends the moment the session closes (its ``ended`` event), so a closed
    session's GET stream returns at once and the runner's cleanup at a stop does
    not wait out the keepalive interval. An event already taken off the queue is
    returned even when the close came in the same tick, as the plain queue wait did.
    A stream a newer GET *retired* (:func:`_handle_get`) takes no event: one it took in
    that tick goes back to the head of the queue, for the newer stream.
    """
    from kiro_crew.mcp_gateway import http_front as front

    get = asyncio.ensure_future(session.events.get())
    stops = [asyncio.ensure_future(e.wait()) for e in (session.ended, retired) if e is not None]
    try:
        await asyncio.wait(
            {get, *stops}, timeout=front._SSE_KEEPALIVE_SECS, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for stop in stops:
            stop.cancel()
        if not get.done():
            get.cancel()
    if get.done() and not get.cancelled():
        if retired is None or not retired.is_set():
            return get.result()
        if session.closed or session.events.full():  # no stream reads it, or the oldest goes
            session._refuse_dropped(get.result(), "its GET stream ended")
        else:
            rest = [session.events.get_nowait() for _ in range(session.events.qsize())]
            for each in [get.result(), *rest]:
                session.events.put_nowait(each)
    return None


async def _handle_get(request: Any) -> Any:
    from aiohttp import web

    from kiro_crew.mcp_gateway import http_front as front

    grant = await front._authorized_or_held(request)
    if grant is None:
        return front._refuse(request, 401)
    session_id = request.headers.get("Mcp-Session-Id", "")
    server = request.match_info.get("server", "")
    session = grant.sessions.get(session_id)
    if session_id and (session is None or session_id in grant.rebuilding):
        session = await front._rejoin(request, grant, server, session_id)
    if session is None or session.server != server:
        return front._refuse(request, 405 if grant in front._GRANTS.values() else 401)
    getattr(session, "stream", asyncio.Event()).set()  # retire the earlier GET stream
    retired = session.stream = asyncio.Event()
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)
    while not session.closed:
        msg = await _next_event(session, retired)
        if msg is None:
            if session.closed or retired.is_set():
                break
            await response.write(b": keepalive\n\n")
            continue
        try:
            await response.write(b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n")
        except (ConnectionError, asyncio.CancelledError):
            session._refuse_dropped(msg, "its GET stream ended")  # taken, never written
            raise
    return response
