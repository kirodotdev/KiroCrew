"""What gatewayd's HTTP front tells its gateway so the next daemon can rebuild a session.

An engine keeps its MCP session id when gatewayd is replaced, and the next daemon can
rebuild that session only from what the one before knew of it: the engine's
``initialize`` params, the handshake answer the session was given, and whether it asked
for a resource subscription. A stdio stub outlives the daemon and keeps all three itself
(``stub_bridge``); here the gateway does, on the session's grant record. It asks on each
liveness pong and before a restart it starts (``http_session.keep_handshakes``), and the
re-grant brings them back, so they survive a crash too.

:func:`may_rebuild` and :func:`same_handshake` then give the stub's answer: a session
that asked for a subscription, or whose server now answers its handshake differently, is
not resumed. Its engine is told the id is unknown and opens the server again.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
from typing import Any, Optional

from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

CONTROL_PLANE = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
#: The grant and re-grant frame field, and the answer's: MCP session id ->
#: ``[digest of the handshake result, whether it asked for a subscription]``.
SESSIONS_FIELD = "mcp_sessions"
#: Numbers each change of what a grant would tell the gateway, so a pong's ask is
#: answered with the grants changed since the last one and costs nothing at rest.
_CHANGES = itertools.count(1)


def digest(result: Any) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:32]


def changed(grant: Any) -> None:
    grant.changed = next(_CHANGES)


def note_handshake(grant: Any, session: Any, reply: Any) -> None:
    """*session*'s client was given *reply* to its ``initialize``."""
    if isinstance(reply, dict) and isinstance(reply.get("result"), dict):
        session.told = [digest(reply["result"]), False]
        changed(grant)


def note_answered(grant: Any, session: Any, call: "asyncio.Future[Any]") -> None:
    """:func:`note_handshake` for *call*, the ``initialize`` just answered."""
    if not call.cancelled() and call.exception() is None:
        note_handshake(grant, session, call.result())


def note_request(grant: Any, session: Any, msg: dict[str, Any]) -> None:
    """Latched on the request and never released, as the stub's
    (``stub_bridge.StubSession.note_outbound``)."""
    told = getattr(session, "told", None)
    if msg.get("method") == "resources/subscribe" and told is not None and not told[1]:
        session.told = [told[0], True]
        changed(grant)


def _sessions(grant: Any) -> dict[str, list[Any]]:
    """What *grant* knows of each session: those not rebuilt yet, then its own."""
    own = {sid: t for sid, s in grant.sessions.items() if (t := getattr(s, "told", None))}
    return {**(grant.carried or {}), **own}


def answer(grants: Any, since: Any) -> dict[str, Any]:
    """The answer to the gateway's ask: what changed after *since* (all, when it names none).

    Each distinct ``initialize`` params object once, with the ``(pid, start id)`` of every
    engine that sent it: KAS sends one shape, so a thousand engines stay a small answer.
    An engine with no start id is left out: a reused pid could match it.
    """
    after = since if type(since) is int else 0
    groups: dict[str, Any] = {}
    sessions: dict[str, Any] = {}
    newest = after
    for g in grants:
        if g.changed <= after and after:
            continue
        newest = max(newest, g.changed)
        if g.init_params and g.pid_start_id is not None:
            group = groups.setdefault(json.dumps(g.init_params, sort_keys=True), {})
            group.setdefault("init_params", g.init_params)
            group.setdefault("engines", {})[(g.pid, g.pid_start_id)] = None
        if g.stub_session_token and (known := _sessions(g)):
            sessions[g.stub_session_token] = known
    return {
        "type": "http-handshakes",
        "handshakes": [dict(v, engines=list(v["engines"])) for v in groups.values()],
        SESSIONS_FIELD: sessions,
        "seq": newest,
    }


def take(grant: Any, frame: dict[str, Any], cap: int) -> None:
    """Keep the sessions a re-grant *frame* carries on *grant*, the newest *cap* of them."""
    raw = frame.get(SESSIONS_FIELD)
    if not isinstance(raw, dict):
        return
    kept = {
        sid: [told[0], told[1]]
        for sid, told in raw.items()
        if isinstance(told, list) and [type(t) for t in told] == [str, bool]
    }
    grant.carried = dict(list(kept.items())[-cap:])


def may_rebuild(grant: Any, server: str, session_id: str) -> bool:
    """Whether *session_id* may be resumed on this daemon, before anything is opened.

    A session the gateway had not heard of when the daemon died is not: nothing says
    what it was told or asked for. Kiro Crew's own servers take no subscription.
    """
    if grant.carried is None:
        return True  # a frame that names no sessions: nothing to judge by
    told = grant.carried.get(session_id)
    if told is None:
        return server in CONTROL_PLANE
    if told[1]:
        logger.warning(
            "http_front: %r: a session with a resource subscription is not resumed", server
        )
    return not told[1]


def same_handshake(grant: Any, session: Any, reply: dict[str, Any]) -> bool:
    """Whether the rebuilt *session* was answered as before the restart; noted if so."""
    told: Optional[list[Any]] = (grant.carried or {}).get(session.session_id)
    if told is not None and told[0] != digest(reply["result"]):
        logger.warning(
            "http_front: %r answers its handshake differently now; the session is not resumed",
            session.server,
        )
        return False
    note_handshake(grant, session, reply)
    return True
