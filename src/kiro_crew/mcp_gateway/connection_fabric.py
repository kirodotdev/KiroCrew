"""The runtime fabric's half of the daemon's connection owner (``daemon/connection.py``).

An HTTP MCP session's connection (``http_front``): its placement, its connection
record and the sender of each request a per-chat copy carries; and the notice a shared
server gets when any connection ends. Loaded only with
the runtime fabric on; ``connection`` reads the switch and keeps main's lines when
it is off. Outside the daemon package: only ``gatewayd`` imports a daemon owner,
so the caller hands in the daemon's running facade.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from typing import Any

from kiro_crew.mcp_caller import (
    SESSION_ENDED_NOTIFICATION,
    build_tenant_meta,
    new_tenant_nonce,
)
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_gateway.backend_wire import _write_json_line
from kiro_crew.mcp_gateway.pool import PoolKey


def observed_retreat(pool_key: PoolKey) -> tuple[str, ...]:
    """The hazard codes that keep *pool_key*'s server off its shared backend, if any.

    Asked for the program this launch actually runs (``hazards.launch_identity``),
    so an upgrade or a config edit re-earns pooling.
    """
    return hazards.retreat_codes(
        pool_key.server_name,
        hazards.launch_identity(
            pool_key.command_args_hash,
            pool_key.effective_env_hash,
            pool_key.binary_version,
        ),
    )


def placement(
    virtual: Any, stub_uuid: str, poolable_requested: bool, exclusive_stub_uuid: str
) -> tuple[Any, bool, str]:
    """``(per_chat, poolable_requested, exclusive_stub_uuid)`` for a front session.

    A front session of a per-chat server (``per_chat_copy``): its own backend,
    started from the chat engine's launch record. Only the front sets it.
    """
    per_chat = getattr(virtual, "per_chat", None)
    if per_chat is not None:
        return per_chat, False, stub_uuid
    return None, poolable_requested, exclusive_stub_uuid


def virtual_conn(
    register: dict[str, Any], stub_uuid: str, pool_key: PoolKey, virtual: Any, facade: Any
) -> Any:
    """The connection record of an HTTP MCP session: the grant names its caller.

    Indexed under the runtime the grant was made for, so a claim for that
    runtime and session token reaches it as it reaches the session's stubs. Its
    agents are the ones the owning gateway bound to that token for that runtime
    (``identity._token_agents``, and again on a late binding through
    ``_refresh_bound_agents``), as a stub of the same session gets: a
    connection-private backend is then served its agent's declared env. Its tenant
    nonce is its own too: the key of a file it sends comes from it
    (:mod:`kiro_crew.mcp_sent_file`). *facade* is the daemon's running facade, as its
    owners read it.
    """
    register.pop("stub_session_token", None)
    conn = facade._StubConn(
        stub_uuid,
        [virtual.pid],
        pool_key.human_readable(),
        virtual.caller,
        pid_start_ids={virtual.pid: virtual.pid_start_id},
        stub_session_token=virtual.stub_session_token,
        tenant_nonce=new_tenant_nonce(),
    )
    conn.attested_pids = (virtual.pid,)
    conn.per_chat = getattr(virtual, "per_chat", None)
    conn.request_callers = getattr(virtual, "request_callers", None)
    conn.bound_agents = facade._token_agents(
        virtual.stub_session_token, conn.attested_pids, conn.pid_start_ids
    )
    conn.register = {k: v for k, v in register.items() if k != "stub_uuid"}
    facade._conn_index_add(conn)
    return conn


def granted_for(conn: Any, pid: int) -> bool:
    """Whether *conn* is an HTTP session's whose grant named *pid* as its engine.

    :func:`virtual_conn` attests that one process, a stub its whole parent chain. Such a session is a tenant of the engine from its grant on, before a
    claim binds its token, so a co-tenant's abort leaves its calls running.
    """
    return tuple(conn.attested_pids or ()) == (pid,)


#: Server requests one backend may have on record (:func:`note_ask`), the oldest first out.
_ASKS_KEPT = 1024


def _ask_key(request_id: Any) -> str:
    """The key of a server's own request id; the server chooses its length, so a long
    one is kept as its digest."""
    text = json.dumps(request_id, sort_keys=True)
    return text if len(text) <= 64 else hashlib.sha256(text.encode()).hexdigest()


def note_ask(backend: Any, request_id: Any, stub_uuid: str) -> None:
    """Keep which stub *backend*'s own request *request_id* was handed to."""
    asks = getattr(backend, "_asked_stubs", None)
    if asks is None:
        asks = backend._asked_stubs = {}
    asks.pop(key := _ask_key(request_id), None)
    asks[key] = stub_uuid
    while len(asks) > _ASKS_KEPT:
        del asks[next(iter(asks))]


def note_answered(backend: Any, request_id: Any) -> None:
    """The client answered *backend*'s own request *request_id*: no cancel can follow."""
    asks = getattr(backend, "_asked_stubs", None)
    if asks:
        asks.pop(_ask_key(request_id), None)


def asked_stub(backend: Any, msg: dict[str, Any]) -> Any:
    """The stub a server's cancel of its own request belongs to, else ``None``.

    The server names its own id there, which no table of forwarded calls holds; the stub
    itself knows whether that request is still open.
    """
    params = msg.get("params")
    if msg.get("method") != "notifications/cancelled" or not isinstance(params, dict):
        return None
    asks = getattr(backend, "_asked_stubs", None) or {}
    return asks.pop(_ask_key(params.get("requestId")), None)


async def free_start_place(pool: Any, old: Any, stub_uuid: str) -> None:
    """End *stub_uuid*'s private backend being replaced, when no handshake reached it.

    Such a backend holds its place at the spawn gate until one comes, or for
    ``admission.SPAWN_PERMIT_INIT_WINDOW_SECS``, and its replacement waits at that same
    gate. After a daemon restart many chats' agents are bound just after their private
    servers started, so every place was held by a backend whose own replacement was in the
    queue: no server started for 30 s, again and again.
    """
    if old.exclusive_token and old._init_state == "unsent":
        await pool.release_exclusive(stub_uuid)
        pool.spawn_shutdown(old)


async def name_caller(backend: Any, stub_uuid: str, caller: Any) -> None:
    """Tell *backend* which local chat *stub_uuid* speaks for, before it attaches.

    The daemon otherwise learns it from the stub's first frame. A session opened ahead
    (``http_front_probes._open_ahead``) attaches about 0.5 s before the engine sends one,
    and in that time the stub counts as a chat that may be another person's
    (``backend_caller_scope.union_allowed``). A server that asks for its roots then is
    refused on the backend another chat already uses, and is kept per chat from there on.
    A caller with no session, or one that is not local, is left to its first frame.
    """
    from kiro_crew.mcp_gateway import backend_caller_scope

    if caller is not None and backend_caller_scope.local_session(caller.session_key):
        await backend_caller_scope.note_caller(backend, stub_uuid, caller)


def sender_of(conn: Any, msg: dict[str, Any]) -> Any:
    """The session that sent *msg* on a per-chat copy's connection, else ``None``.

    A per-chat copy carries several sessions' requests on one connection. Each is
    forwarded as the copy's caller; its audit rows also name the session that sent
    it (``_PendingRequest.sent_by``).
    """
    if conn.request_callers and "method" in msg and isinstance(msg.get("id"), str):
        return conn.request_callers.get(msg["id"])
    return None


async def tell_session_ended(backend: Any, nonce: str) -> None:
    """Tell a shared server that the session whose connection was *nonce* has ended.

    It keeps the session's tool rules under that number (``mcp_shared_policy_fabric``) and
    drops them on this. A private server ends with its session, and one that was never
    given the number keeps nothing. Fully suppressed: it ends a connection's teardown, which
    runs in a ``finally``, and an unheard notice leaves one entry in a bounded table.
    """
    with contextlib.suppress(Exception):
        if not nonce or backend.exclusive_token:
            return
        if not backend.supports_caller_identity or not backend.is_alive:
            return
        params = {"_meta": build_tenant_meta(nonce)}
        notice = {"jsonrpc": "2.0", "method": SESSION_ENDED_NOTIFICATION, "params": params}
        await _write_json_line(backend.stdin, notice)
