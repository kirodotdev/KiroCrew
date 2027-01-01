"""The event streams of the loopback MCP front: a session's GET, and a held call's POST.

A held call's stream opens with an event id naming the call (:func:`call_event`). When
gatewayd dies under it, the engine's MCP client asks for the rest of that stream with a
GET carrying the id (``Last-Event-ID``), which waits on the gateway's held listener for
the next daemon; that daemon answers the call's error (:func:`_answer_cut_call`), and
where none is to come the gateway does (``http_listener.refuse``). With no
id the client asks for nothing and the call hangs to the engine's own idle limit.

Split out of :mod:`kiro_crew.mcp_gateway.http_front`, which stays the import path
(``http_front._handle_get``, ``http_front._next_event``) and owns everything these
read: the grants, the refusals and the rejoin, each looked up on that module at call
time so a test's patch there reaches this code. The interval of a GET stream's
keepalives is this module's, a held call's is ``http_front._SSE_KEEPALIVE_SECS``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from typing import Any, Optional

from kiro_crew.mcp_gateway.http_front_events import question_open
from kiro_crew.mcp_reply_limit import KAS_ANSWER_LIMIT, with_reply_limit

#: What a call gets when its answer was lost with its session or its daemon: the model
#: reads it as the tool's error. It never says to retry, since the call may have run.
OUTCOME_UNKNOWN = (
    "it may or may not have executed. Check the current state before calling it again."
)
_CALL_EVENT = "call:"
#: The longest event id sent: it comes back in a header, bounded by ``_MAX_FIELD_SIZE``.
_MAX_EVENT_ID = 1024
#: How often a GET stream with nothing to carry is sent a comment line. The engine's fetch
#: ends a body that is silent for 300 s, and each line wakes the engine, which holds one
#: such stream per session and server.
_IDLE_KEEPALIVE_SECS = 240.0


def naming_limit(msg: dict[str, Any], own: bool) -> dict[str, Any]:
    """*msg*; a tool call to a server of Kiro Crew's *own* names the answer length KAS takes.

    The stub this front stands for does the same (``mcp_reply_limit``). KAS is the one engine
    the front serves (``ACP_BACKENDS_HTTP_CREW_MCP``).
    """
    return (with_reply_limit(msg, str(KAS_ANSWER_LIMIT)) if own else None) or msg


def call_event(req_id: Any) -> bytes:
    """The empty event that opens a held call's stream, or nothing for an overlong id."""
    event_id = _CALL_EVENT + json.dumps(req_id)
    return f"id: {event_id}\ndata: \n\n".encode() if len(event_id) <= _MAX_EVENT_ID else b""


def _cut_call(request: Any) -> Optional[dict[str, Any]]:
    """The answer to the held call whose cut stream *request* resumes, or ``None``."""
    return cut_answer(request.headers.get("Last-Event-ID", ""))


def cut_answer(event_id: str) -> Optional[dict[str, Any]]:
    """The answer to the held call *event_id* names (:func:`call_event`), or ``None``."""
    if not event_id.startswith(_CALL_EVENT):
        return None
    try:
        req_id = json.loads(event_id[len(_CALL_EVENT) :])
    except (ValueError, RecursionError):  # nested past what the parser follows
        return None
    if isinstance(req_id, bool) or not isinstance(req_id, (int, str)):
        return None
    message = f"the MCP connection was cut during this call, so {OUTCOME_UNKNOWN}"
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": message}}


def answer_event(answer: dict[str, Any]) -> bytes:
    """*answer* as the one event of a cut call's stream."""
    return b"event: message\ndata: " + json.dumps(answer).encode() + b"\n\n"


async def _sent(step: Awaitable[Any]) -> bool:
    """Whether *step*, a write on an event stream, found its client still there.

    A client that went away is how most streams end (its chat closed), so the handler
    returns: aiohttp logs an exception it raises as an error, with a traceback.
    """
    try:
        await step
    except ConnectionError:
        return False
    return True


async def _answer_cut_call(request: Any, answer: dict[str, Any]) -> Any:
    """End a held call whose stream was cut: its one answer, never a second submit.

    Needs the grant and the server only, not the session: after a crash the daemon may
    be unable to rebuild it (``http_front._rejoin``), and a ``405`` would leave the
    client waiting.
    """
    from aiohttp import web

    headers = {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    response = web.StreamResponse(headers=headers)
    if await _sent(response.prepare(request)):
        await _sent(response.write(answer_event(answer)))
    return response


def _until_keepalive() -> float:
    """Seconds to the next multiple of the keepalive interval on the loop's clock.

    Every stream waits for the same instants, whenever it was opened, so one wake of
    gatewayd writes them all.
    """
    return _IDLE_KEEPALIVE_SECS - asyncio.get_running_loop().time() % _IDLE_KEEPALIVE_SECS


async def _next_event(session: Any) -> Optional[dict[str, Any]]:
    """*session*'s next event, or ``None`` when a keepalive is due or at its close.

    The wait ends the moment the session closes (its ``ended`` event), so a closed
    session's GET stream returns at once and the runner's cleanup at a stop does
    not wait out the keepalive interval. An event already taken off the queue is
    returned even when the close came in the same tick, as the plain queue wait did.
    A newer GET cancels the pending get (``session.getter``): a queued event stays queued.
    """
    get = session.getter = asyncio.ensure_future(session.events.take())
    ended = asyncio.ensure_future(session.ended.wait())
    try:
        await asyncio.wait(
            {get, ended}, timeout=_until_keepalive(), return_when=asyncio.FIRST_COMPLETED
        )
    except asyncio.CancelledError:
        if get.done() and not get.cancelled():  # taken off the queue, for no reader
            _give_back(session, get.result())
        raise
    finally:
        ended.cancel()
        if not get.done():
            get.cancel()
        if session.getter is get:  # a finished get holds its frame; a newer one stays
            session.getter = None
    if get.done() and not get.cancelled():
        return get.result()
    return None


def _give_back(session: Any, msg: dict[str, Any]) -> None:
    """*msg* was taken off *session*'s queue and never written: the next stream's, first."""
    if session.closed:
        session.events.written(msg)
        session._refuse_dropped(msg, "its GET stream ended")
    else:
        session.events.put_back(msg)


def _brings_question(request: Any, grant: Any, server: str, session_id: str) -> bool:
    """Whether a stopping front still opens this stream: its session has a question open.

    Its client may not have read it yet, when the stream before was cut first, and the
    call that waits for the answer is drained here (``http_front_stop.begin_stop``).
    """
    session = grant.sessions.get(session_id)
    if session is None or session.server != server or session_id in grant.rebuilding:
        return False
    return question_open(session) and _cut_call(request) is None


async def _handle_get(request: Any) -> Any:
    from aiohttp import web

    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway import http_rule

    grant = await front._authorized_or_held(request)
    session_id = request.headers.get("Mcp-Session-Id", "")
    server = request.match_info.get("server", "")
    if grant is None or (
        front._STATE.get("stopping") and not _brings_question(request, grant, server, session_id)
    ):
        return front._refuse(request, 401)
    # Ahead of the rule: it serves and rebuilds nothing, and a refusal's 405 would hang it.
    if (cut := _cut_call(request)) is not None and server in grant.registers:
        return await _answer_cut_call(request, cut)
    if server in grant.registers:
        refusal = await http_rule.held_back(grant, server)
        if refusal is not None:  # as a POST: neither served nor rebuilt
            if front._STATE.get("stopping"):  # the stop's wake, no verdict
                return front._refuse(request, 503)
            return http_rule.refused(request, grant, None, refusal)
    session = grant.sessions.get(session_id)
    if session_id and (session is None or session_id in grant.rebuilding):
        session = await front._rejoin(request, grant, server, session_id)
    if session is None or session.server != server:
        return front._refuse(request, 405 if grant in front._GRANTS.values() else 401)
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    if not await _sent(response.prepare(request)):
        return response  # a GET that cannot start ends no stream
    if (getter := getattr(session, "getter", None)) is not None:
        getter.cancel()  # one stream per session: the earlier one takes nothing more
    session.stream = me = object()
    while not session.closed and session.stream is me:
        msg = await _next_event(session)
        if msg is None:
            if session.closed or session.stream is not me:
                break
            if not await _sent(response.write(b": keepalive\n\n")):
                break
            continue
        try:
            # Judged again for each event: the verdict can change under an open stream.
            refusal = await http_rule.held_back(grant, server)
            if session.stream is not me:  # a newer GET took over since: *msg* is its
                _give_back(session, msg)
                break
            if refusal is not None:
                session.events.written(msg)
                session._refuse_dropped(msg, refusal)
                break
            event = b"event: message\ndata: " + json.dumps(msg).encode() + b"\n\n"
            if not await _sent(response.write(event)):
                _give_back(session, msg)
                break
            session.events.written(msg)
        except (ConnectionError, asyncio.CancelledError):
            _give_back(session, msg)
            raise
    return response
