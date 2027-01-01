"""The ``describe-session`` control frame: what a session's live stub registered with.

A resource-subscription holder (``rfc-mcp-resource-subscriptions.md`` §4.1) is a
connection the Kiro Crew server opens for a session, and it must land on the
same backend as the session's own stub, as the same caller. It cannot compute
the Register itself -- the PoolKey fields are hashed from the stub's launch
inputs -- so it asks the daemon for the Register and the ``initialize`` request
of the session's live stub for one server.

Every live registered connection is tracked here from the moment it is
accepted to its teardown. A reply never carries a session token (popped from
the frame before it is stored) or the stub's ``stub_uuid``: the holder mints its
own, because the daemon keys attach and routing on that id.

A Register or ``initialize`` over the retained-container bound is measured
before anything copies or keeps it, and is not kept: a same-uid peer may send
one up to the daemon's frame ceiling. ``describe-session`` for that connection
answers with the reason instead.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Collection
from typing import Any, Optional

from kiro_crew.mcp_gateway.daemon.identity import _StubConn
from kiro_crew.mcp_gateway.resource_holder import RESOURCE_HOLDER_FIELD
from kiro_crew.mcp_gateway.resource_subscription_store import (
    RETAINED_CONTAINER_MAX_BYTES,
    serialized_container_size,
)
from kiro_crew.mcp_utils import mcp_server_alias

#: Live registered connections, oldest first. A dict for its insertion order:
#: the newest matching connection is the one a session started last.
_LIVE_CONNS: dict[_StubConn, None] = {}


def _oversized(field_name: str, container: dict[str, Any]) -> str:
    """Why *container* is not kept, or "" when it is within the bound."""
    size = serialized_container_size(container)
    if size <= RETAINED_CONTAINER_MAX_BYTES:
        return ""
    return (
        f"the session's {field_name} exceeds the retained-container limit of "
        f"{RETAINED_CONTAINER_MAX_BYTES} bytes ({size})"
    )


def track_live_conn(
    conn: _StubConn,
    register: dict[str, Any],
    *,
    private_backend: bool,
    agent_name: Optional[str] = None,
    writer: Optional[asyncio.StreamWriter] = None,
) -> None:
    """Remember *conn*, the Register it was accepted with, and how it was served.

    *agent_name* is the declaring agent the daemon resolved for *conn*, kept in
    place of the one the Register named, so a holder registering with the kept
    Register names only what this connection was granted.
    """
    conn.private_backend = private_backend
    conn.resource_holder = bool(register.get(RESOURCE_HOLDER_FIELD))
    conn.writer = writer
    # Measured as it is kept, without its per-connection uuid, token and
    # reconnect mark, so the daemon, the service and the store measure one
    # size. A shallow copy: nothing nested is copied before the bound is checked.
    retained = {
        key: value
        for key, value in register.items()
        if key not in ("stub_uuid", "stub_session_token", "reconnect")
    }
    if agent_name is not None and "agent_name" in retained:
        retained["agent_name"] = agent_name
    conn.describe_refusal = _oversized("Register", retained)
    if conn.describe_refusal:
        conn.register = None
        # Resolved against the configured targets before the connection was
        # accepted, so it is a configured server name.
        server_name = register.get("server_name")
        conn.oversized_server = server_name if isinstance(server_name, str) else ""
    else:
        conn.register = copy.deepcopy(retained)
    _LIVE_CONNS[conn] = None


def track_initialize(conn: _StubConn, initialize: dict[str, Any]) -> None:
    """Keep the ``initialize`` *conn* sent, unless it is over the bound."""
    refusal = _oversized("initialize", initialize)
    if refusal:
        conn.captured_init = None
        conn.describe_refusal = conn.describe_refusal or refusal
    else:
        conn.captured_init = initialize


def forget_live_conn(conn: _StubConn) -> None:
    _LIVE_CONNS.pop(conn, None)


def _served(conn: _StubConn) -> str:
    """The server *conn* registered for."""
    register = conn.register
    name = register.get("server_name") if register is not None else conn.oversized_server
    return name if isinstance(name, str) else ""


def close_holders(servers: Collection[str]) -> int:
    """Hang up on the gateway's own holders of *servers*, and answer how many.

    A holder keeps asking its server for events or updates for as long as it is
    connected, so waiting for its calls to end would keep a dropped server's
    subscriptions running. Its next Register finds no target, and it waits.
    """
    aliases = {mcp_server_alias(server) for server in servers}
    closed = 0
    for conn in list(_LIVE_CONNS):
        if conn.resource_holder and conn.writer is not None:
            if mcp_server_alias(_served(conn)) in aliases:
                conn.writer.close()
                closed += 1
    return closed


def _attributed(conn: _StubConn, session_key: str, server: str) -> bool:
    return (
        _served(conn) == server
        and not conn.resource_holder
        and conn.caller is not None
        and conn.caller.session_key == session_key
    )


def _describes(conn: _StubConn, session_key: str, server: str) -> bool:
    return (
        conn.register is not None
        and not conn.describe_refusal
        and _attributed(conn, session_key, server)
        and conn.captured_init is not None
    )


def _owned_reply(session_key: str, server: str, from_owner: bool) -> Optional[dict[str, Any]]:
    """The answer for a server the gateway owns (:mod:`~kiro_crew.mcp_gateway.owned_targets`),
    or None to answer as for any other name.

    Given only to the owning gateway (*from_owner*, proved by the kernel peer pid by the
    caller), whose holder alone may register an owned server; only when the name is
    offered, so no ``KIROCREW_MCP_TARGET_`` mapping of the user serves it; and only when no
    live connection of this session is registered for that name in any state. The session
    key is the gateway's, taken as a Register's caller from the owner is
    (``identity._resolve_register_identity``). The Register and ``initialize`` are the
    module's constants; the channel is the one a live stub of the session carries, if any.
    """
    from kiro_crew.mcp_gateway import owned_targets

    if not from_owner or server not in owned_targets.offered_names():
        return None
    channel_id = ""
    for conn in reversed(list(_LIVE_CONNS)):
        if _attributed(conn, session_key, server):
            return None  # The session has its own stub of this name: never answered for.
        if (
            not channel_id
            and not conn.resource_holder
            and conn.caller is not None
            and conn.caller.session_key == session_key
        ):
            channel_id = conn.caller.channel_id or ""
    return {
        "type": "session-described",
        "session_key": session_key,
        "channel_id": channel_id,
        "private_backend": False,
        "register": owned_targets.owned_register(server, session_key, channel_id),
        "initialize": owned_targets.owned_initialize(),
    }


def describe_session_reply(frame: dict[str, Any], *, from_owner: bool = False) -> dict[str, Any]:
    """Answer ``{"type": "describe-session", "session_key", "server"}``.

    ``session-described`` carries ``register`` and ``initialize`` of the newest
    live connection that is attributed to the session, registered for the
    server and has sent ``initialize``. Anything else is ``session-undescribed``
    with a reason, so the caller can refuse a subscribe in words. For a server the
    gateway owns and no such connection, the owning gateway (*from_owner*) gets the
    owned server's constants instead (:func:`_owned_reply`).
    """
    session_key = frame.get("session_key")
    server = frame.get("server")
    if (
        not isinstance(session_key, str)
        or not session_key
        or not isinstance(server, str)
        or not server
    ):
        return {
            "type": "session-undescribed",
            "reason": "describe-session needs a session_key and a server",
        }
    match: Optional[_StubConn] = None
    for conn in reversed(list(_LIVE_CONNS)):
        if conn.describe_refusal and _attributed(conn, session_key, server):
            return {"type": "session-undescribed", "reason": conn.describe_refusal}
        if _describes(conn, session_key, server):
            match = conn
            break
    if match is None:
        owned = _owned_reply(session_key, server, from_owner)
        if owned is not None:
            return owned
        return {
            "type": "session-undescribed",
            "reason": f"no live, initialized {server!r} stub is attributed to this session",
            # No such stub at all, unlike a refusal to describe one that exists.
            "absent": True,
        }
    caller = match.caller
    return {
        "type": "session-described",
        "session_key": session_key,
        # The channel the stub's own caller carries, so a holder claimed with it
        # presents the same caller without the asker having to know the channel.
        "channel_id": caller.channel_id if caller is not None else "",
        # True when the stub was served a backend of its own (no ``poolable``,
        # or a hazard retreat), so a holder with this Register pins another.
        "private_backend": match.private_backend,
        "register": copy.deepcopy(match.register),
        "initialize": copy.deepcopy(match.captured_init),
    }
