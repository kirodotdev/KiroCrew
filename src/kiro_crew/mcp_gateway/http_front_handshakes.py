"""A session is one of its grant's only once its server answered the handshake.

A grant keeps a bounded number of sessions and closes one when a new one passes the bound
(``http_front._keep``). A session whose ``initialize`` is still out is no client's yet, so
it takes no place there: it stays on ``_Grant.opening``, where the grant's end closes it,
until :func:`answered` keeps it or closes it. A server that never comes up, asked again and
again, then costs the chat's working servers nothing.
"""

from __future__ import annotations

import asyncio
import itertools
from collections import Counter
from typing import Any

from kiro_crew.kas_mcp_lazy_records import announced_handshake

_ORDER = itertools.count(1)


def begin(grant: Any, session: Any, request: Any = None) -> bool:
    """Hold *session* for *grant* while its handshake is out; *request* is who asked for it.

    False, with *session* closed, when the grant was revoked while it opened. Of the
    server's other handshakes, those whose client hung up are closed, and the oldest past
    as many as the grant keeps sessions (``http_front._session_cap``).
    """
    from kiro_crew.mcp_gateway import http_front as front

    if grant.opening is None or grant not in front._GRANTS.values():
        session.close()
        return False
    grant.opened = True
    session.asker = (next(_ORDER), request)
    grant.opening.add(session)
    out = [s for s in grant.opening if s.server == session.server and s is not session]
    out = sorted((s for s in out if getattr(s, "asker", None)), key=lambda s: s.asker[0])
    waited_for = [s for s in out if not _hung_up(s.asker[1])]
    for other in set(out) - set(
        waited_for[max(0, len(waited_for) + 1 - front._session_cap(grant)) :]
    ):
        other.close()
    return True


def answered(grant: Any, session: Any, params: Any, call: "asyncio.Future[Any]") -> None:
    """*call*, the ``initialize`` that opened *session*, ended: keep the session or close it."""
    from kiro_crew.mcp_gateway import http_front as front
    from kiro_crew.mcp_gateway import http_front_carry

    _order, request = session.asker
    session.asker = None
    reply = None if call.cancelled() or call.exception() is not None else call.result()
    if not isinstance(reply, dict) or "result" not in reply or _hung_up(request):
        session.close()  # no client has its id, or will use it
    elif not session.closed and front._keep(grant, session):
        http_front_carry.note_opened(grant, session, params, reply)


async def told(session: Any, msg: dict[str, Any], call: "asyncio.Future[Any]") -> Any:
    """What the client that sent *msg* on *session* gets for *call*, its answer, once what it
    changed is on file (``http_front_carry``).

    An ``initialize`` answer says ``listChanged`` for what the server declared, since the
    daemon itself announces a changed list (``daemon.replacement``). :func:`answered` notes
    the server's own answer, which the next daemon compares with a fresh one.
    """
    from kiro_crew.mcp_gateway import http_front_carry

    await http_front_carry.on_file(session)
    reply = call.result()
    if msg.get("method") != "initialize" or not isinstance(reply, dict) or "result" not in reply:
        return reply
    return {**reply, "result": announced_handshake(reply["result"])}


def is_out(grant: Any, session: Any) -> bool:
    """Whether *session*'s first handshake is still out."""
    return session in (grant.opening or ())


def past_cap(sessions: dict[str, Any], cap: int) -> list[str]:
    """The ids of those of *sessions*, oldest first, that are past *cap*: each time the oldest
    of the server that has most, so one server opened over and over makes room with its own
    and never with another's only one."""
    if len(sessions) <= cap:
        return []
    newer: Counter[str] = Counter()  # by server, as seen from the newest session back
    rank = {}
    for sid, session in reversed(sessions.items()):
        rank[sid] = newer[session.server]
        newer[session.server] += 1
    return sorted(sessions, key=lambda sid: -rank[sid])[: len(sessions) - cap]


def _hung_up(request: Any) -> bool:
    """Whether the client of *request* is gone, so nobody reads its answer."""
    if request is None:
        return False
    transport = getattr(request, "transport", request)
    return transport is None or bool(getattr(transport, "is_closing", bool)())
