"""One stub connection end to end: first frame, Register, bridge, teardown.

The handler reads the first frame; a control frame is served by
:mod:`~kiro_crew.mcp_gateway.daemon.control` and ends the connection, and a Register
builds the PoolKey and the connection's identity. The bridge phase then forwards
frames to a backend acquired on ``ensure_backend`` (or lazily on the first MCP
frame), replaces a backend that dies mid-call, and on any exit detaches the stub
and reaps what it owned.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.code_fingerprint import code_fingerprint
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.json_line import parse_json_object_line, recover_line_id
from kiro_crew.mcp_gateway import backend_caller_scope as _scope_hooks
from kiro_crew.mcp_gateway import hazards, owned_targets, socketsec
from kiro_crew.mcp_gateway.admission import QUEUED_KEEPALIVE_SECS, Admission
from kiro_crew.mcp_gateway.backend import (
    INTERNAL_STUB_PREFIXES,
    Backend,
    BackendGone,
    has_recyclable_in_flight,
)
from kiro_crew.mcp_gateway.backend_stubs import _relabel_stub
from kiro_crew.mcp_gateway.backend_wire import ForwardWithdrawn
from kiro_crew.mcp_gateway.daemon import logger, session_describe
from kiro_crew.mcp_gateway.daemon.admission_protocol import (
    _LEGACY_SPAWN_WAIT_SECS,
    REJECT_CLASS_ISOLATION,
    _await_answering_pings,
    _negotiated_wait_budget,
    _PeerGone,
    _refuse_ensure_backend,
    _refuse_lazy_spawn,
)
from kiro_crew.mcp_gateway.daemon.audit import (
    _audit_declaring_agent_denied,
    _audit_disconnect_cancel,
)
from kiro_crew.mcp_gateway.daemon.control import _serve_control_frame
from kiro_crew.mcp_gateway.daemon.control_plane import CONTROL_PLANE_BACKENDS, _caller_for_backend
from kiro_crew.mcp_gateway.daemon.diagnostics import (
    _emit_backend_acquire_metric,
    _emit_lazy_load_metrics,
)
from kiro_crew.mcp_gateway.daemon.identity import (
    _apply_recaller,
    _conn_index_discard,
    _peer_admitted,
    _record_session_mount,
    _resolve_register_identity,
    _sent_by_owner,
    _StubConn,
)
from kiro_crew.mcp_gateway.daemon.launch import TargetResolver, bound_to_owner_port
from kiro_crew.mcp_gateway.daemon.replacement import _ReplacementRefused
from kiro_crew.mcp_gateway.daemon.wire import (
    _jsonrpc_error,
    _jsonrpc_parse_error,
    _read_first_frame,
    _stub_probe_add,
    _stub_probe_discard,
    _StubProbe,
    _write_json_line,
)
from kiro_crew.mcp_gateway.hashing import queue_session_digest
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.mcp_gateway.prewarm import HotKeyStore
from kiro_crew.mcp_gateway.resource_holder import RESOURCE_HOLDER_FIELD
from kiro_crew.mcp_sent_file import key_for
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.metrics.events import MCP_RECONNECTS, emit_counter
from kiro_crew.start_priority import priority_from_wire

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
    from kiro_crew.mcp_gateway.http_front import VirtualIdentity
else:
    from kiro_crew.mcp_gateway.daemon import facade


# Advertised to every stub in the Registered reply so it can negotiate rather
# than assume. Each entry means "this daemon implements it":
#   ensure_backend — the pre-flight control frame
#   bridge_ping    — the bridge-phase liveness monitor
#   poolable_ack   — the register payload's ``poolable`` field is READ. A stub
#                    that asked for a private backend has no other way to tell:
#                    a daemon predating the field ignores it and routes the
#                    register through the shared index, silently co-tenanting a
#                    server the operator never allowlisted. Such a daemon is
#                    reachable, because the manager adopts anything answering
#                    ``pong`` with no version handshake — so one that outlived a
#                    package upgrade serves new stubs.
#   spawn_queue    — ``ensure_backend`` may carry ``wait_budget_secs``; the daemon
#                    then QUEUES the spawn behind the global spawn gate and emits
#                    ``{"type": "queued", ...}`` keepalives while it waits, and its
#                    ``rejected`` frames carry a ``class``. A stub that did not
#                    see this capability never receives ``queued`` (its
#                    single-response pre-flight would read it as a rejection).
#   tenant_nonce   — every registered connection is given a per-connection nonce,
#                    forwarded in ``params._meta`` on each request, including the
#                    requests whose caller this daemon cannot name. A stub that
#                    asked to POOL a server separating unnamed co-tenants by that
#                    nonce (``POOLING_REQUIRES_TENANT_NONCE``) has no other way to
#                    tell, and the backend has none either: for an unnamed caller,
#                    an absent tenant block is equally what a 1:1 topology with no
#                    gateway looks like, and the two need opposite answers — the
#                    per-process fallback separates sessions exactly right in the
#                    first and collapses every co-tenant onto one namespace in the
#                    second. Same reachability as ``poolable_ack``: a daemon that
#                    outlived a package upgrade is adopted and serves new stubs.
REGISTERED_CAPABILITIES: tuple[str, ...] = (
    "ensure_backend",
    "bridge_ping",
    "poolable_ack",
    "spawn_queue",
    "tenant_nonce",
)

#: The request that opens a stateless-era MCP connection instead of ``initialize``.
_ERA_PROBE_METHOD = "server/discover"
_JSONRPC_METHOD_NOT_FOUND = -32601


def _is_era_probe(msg: dict[str, Any]) -> bool:
    """Whether *msg* is a ``server/discover`` request (it has an id to answer)."""
    return msg.get("method") == _ERA_PROBE_METHOD and msg.get("id") is not None


def _dropped_refusal(pool: BackendPool, server_name: str, msg: dict[str, Any]) -> str:
    """Why *msg* is not sent to a server taken off this daemon, or ``""`` to send it.

    Only a request that starts something is refused. A call already running gets its
    answer, so what follows or ends one (a notification, a reply to the server's own
    request, ``tasks/*``) still passes, as do the handshake and ``ping``.
    """
    method = msg.get("method")
    if (
        msg.get("id") is None
        or not isinstance(method, str)
        or method in ("initialize", "ping")
        or method.startswith("tasks/")
        or mcp_server_alias(server_name) not in pool.dropped_servers
    ):
        return ""
    return (
        f"MCP server {server_name!r} was switched off, removed or is no longer shared since "
        "this turn began, so it takes no new calls in this turn"
    )


def _method_not_found(msg: dict[str, Any]) -> dict[str, Any]:
    """The JSON-RPC "method not found" answer to request *msg*."""
    return {
        "jsonrpc": "2.0",
        "id": msg.get("id"),
        "error": {"code": _JSONRPC_METHOD_NOT_FOUND, "message": "Method not found"},
    }


def _should_leave_unshareable(backend: Any, stub_uuid: str, msg: Any) -> bool:
    """Whether this request should move its session off a backend marked
    unshareable. Waits while the old backend still owes this session an
    answer (a call in flight, an MCP Apps delivery, a subscribe parked on a
    lease): leaving detaches the stub, and that answer would reach no one."""
    if not getattr(backend, "unshareable_reason", "") or backend.exclusive_token:
        return False
    if not isinstance(msg, dict) or "method" not in msg or msg.get("id") is None:
        return False
    if any(p.stub_uuid == stub_uuid for p in backend._pending_requests.values()):
        return False
    return not _holds_answer_off_the_table(backend, stub_uuid)


def _stale_call_refusal(backend: Any, stub_uuid: str, msg: Any) -> str:
    """The error for *msg* when it calls a tool a replacement moved under this
    stub (``Backend.stale_tool_refusal``), else ``""``.

    Read through ``getattr`` like ``unshareable_reason`` above: a backend double
    that predates the record has nothing to refuse.
    """
    if not isinstance(getattr(backend, "_stale_tools", None), dict):
        return ""
    return str(backend.stale_tool_refusal(stub_uuid, msg))


def _holds_answer_off_the_table(backend: Any, stub_uuid: str) -> bool:
    """Whether *backend* may still answer *stub_uuid* from outside its pending table.

    Leaving detaches the stub, and such an answer would then reach no one.
    """
    # An MCP Apps interception still running holds a tool result it has taken
    # off the pending table; it is not tracked per stub, so any one waits.
    if any(not task.done() for task in backend._apps_tasks):
        return True
    # A settlement in progress may still answer this stub (a lease rider);
    # it is not tracked per stub, so any one waits.
    if backend._settling:
        return True
    # A subscribe or unsubscribe parked locally on a lease is answered only by
    # this backend's verdict; detaching drops it unanswered.
    parked = (
        backend._lease_pending_riders,
        backend._lease_release_waiters,
        backend._lease_replacement_subscribes,
    )
    return any(
        owner == stub_uuid for table in parked for waiters in table.values() for owner, _ in waiters
    )


def _warn_no_declared_env(server_name: str) -> None:
    """Warn that a routed server's private stub starts with no declared env.

    A process that is not the owning gateway (``kirocrew chat`` / ``run`` /
    ``eval`` / knowledge consolidate) cannot bind its stubs' agents: the daemon
    takes a declaring agent only from the owner it is bound to, so a non-owner
    binding is refused and the private backend reads no declared-env sidecar.
    Fail-closed by design -- the credentials a routed server needs are resolved
    only in the dashboard's gateway.
    """
    logger.warning(
        "MCP server %r started with no declared env: only the owning gateway can "
        "bind a stub's agent, so credentials for routed servers are available only "
        "from the dashboard",
        server_name or "?",
    )


async def _declaring_agent(frame_agent: str, conn: _StubConn, writer: asyncio.StreamWriter) -> str:
    """The agent whose declaration *conn*'s backend is served with, or ``""``.

    The Register's *frame_agent* is taken only when the gateway vouches for it:
    the owning gateway bound it to this connection's session token
    (``conn.bound_agents``, from an ``agent-binding`` frame), or the owning
    gateway is the registrant itself (a resource-subscription holder, whose
    Register is the one the daemon kept with the agent it resolved). Anything
    else answers ``""``, the value a stub that names no agent always had: no
    sidecar is read (``launch._read_declared_env_sidecar``) and an app render's
    callbacks have no agent to be governed by (``app_call._agent_for_call``).
    A stub with no session token never has a binding, so it gets ``""`` too.
    """
    if not frame_agent:
        return ""
    if frame_agent in conn.bound_agents:
        return frame_agent
    _peer_pid, refusal = await facade._owner_sender_refusal(writer)
    if not refusal:
        return frame_agent
    # The owner check hops to a thread; the owner's binding can land meanwhile
    # (a replay after a daemon restart refreshes ``conn.bound_agents``). Read the
    # bound set again, so a genuine late binding is not refused as forged.
    if frame_agent in conn.bound_agents:
        return frame_agent
    logger.info(
        "stub %s names agent %r, which the gateway did not bind to its session; "
        "serving it with no declaring agent",
        conn.stub_uuid,
        frame_agent,
    )
    return ""


def _confined(conn: _StubConn) -> bool:
    """Whether *conn* is served from inside a confined runtime (``identity._caller_confined``)."""
    return facade._caller_confined(conn.stub_session_token, conn.attested_pids, conn.pid_start_ids)


def _barred(conn: _StubConn, backend: Optional[Backend]) -> bool:
    """Whether *conn* is inside a confined runtime and not reaching Kiro Crew's control plane.

    The control plane runs outside every chat's sandbox by design, and a confined
    session keeps it on the gateway (``stub._attested_control_plane``): run in the
    chat, it would lose the gateway credential the sandbox hides. With a backend,
    the exemption is that backend's own spawn-time attestation
    (``Backend.control_plane``); with none acquired yet, it is the attestation of
    the target the daemon resolved for it (:func:`_attest_control_plane`), so no
    other target is ever started for a confined caller. Never the reserved name.
    """
    if not _confined(conn):
        return False
    if backend is not None:
        return getattr(backend, "control_plane", False) is not True
    return not conn.control_plane_target


async def _attest_control_plane(
    conn: _StubConn, pool_key: PoolKey, resolver: TargetResolver
) -> None:
    """Record whether *conn*'s target is Kiro Crew's own control plane, before any spawn.

    The check a spawn makes (``control_plane._spawns_own_control_plane``), asked of
    the target the daemon resolves for *pool_key*, so a reserved name whose target
    is anything else is refused before it can start a process. Asked only for a
    confined caller with no backend yet; off the loop, since it reads config and
    the filesystem. Anything unresolvable is not the control plane.
    """
    if conn.control_plane_target or pool_key.server_name not in CONTROL_PLANE_BACKENDS:
        return
    try:
        target = await facade._resolve_target_off_loop(resolver, pool_key)
        if target is None:
            return
        command, args, env, work_dir = target
        conn.control_plane_target = await asyncio.to_thread(
            facade._spawns_own_control_plane,
            pool_key.server_name,
            command,
            list(args),
            env=env,
            work_dir=work_dir,
        )
    except Exception as exc:  # noqa: BLE001 -- not attested: the confined side
        logger.warning(
            "stub %s: control-plane check of server %r failed (%s); not exempt",
            conn.stub_uuid,
            pool_key.server_name,
            type(exc).__name__,
        )


def _admission(conn: _StubConn, backend: Optional[Backend]) -> Callable[[], bool]:
    """The write-time check a forward hands *backend* (``forward_from_stub(admitted=...)``)."""
    return lambda: not _barred(conn, backend)


def _drop_if_confined(conn: _StubConn, backend: Optional[Backend]) -> bool:
    """True, logged and audited, when *conn* is barred (:func:`_barred`).

    The caller returns, and the connection's teardown releases whatever backend
    it attached.
    """
    if not _barred(conn, backend):
        return False
    logger.warning("stub %s is inside a confined runtime; dropping conn", conn.stub_uuid)
    facade._audit_peer_denied(f"stub {conn.stub_uuid}: inside a confined runtime")
    return True


async def _await_declaring_agent(
    frame_agent: str,
    stub_agent: str,
    conn: _StubConn,
    exclusive_stub_uuid: str,
    deadline: Optional[float],
    writer: asyncio.StreamWriter,
    server_name: str = "",
) -> str:
    """Resolve the declaring agent for a private backend, waiting for a late binding.

    A connection-private backend reads its agent's declared-env sidecar at spawn.
    The owner gateway's binding can land just after the stub registered -- a
    warm-pool race, or a reconnect to a restarted daemon before the gateway
    replays its bindings. So for a private backend whose tokened Register named
    an agent that is not bound yet, wait a short, bounded time for the binding,
    the way a pooled control-plane backend waits for the owner port
    (``launch._await_owner_port``), then re-resolve. The wait is bounded by one
    keepalive interval (and the acquire's own deadline when shorter) so it never
    reaches the stub's spawn-queue silence window; it is skipped on an unowned
    daemon or a connection the owner does not descend, which can receive no
    binding. Returns ``""`` when none binds in time
    -- the same fail-closed value, which the next forward replaces once the
    binding does arrive.
    """
    if stub_agent or not exclusive_stub_uuid or not frame_agent or not conn.stub_session_token:
        return stub_agent

    def _deny(reason: str, *, warn: bool = False) -> str:
        # The refusal decides whether this private backend is started with the
        # framed agent's rotating secrets, so record it in the SEL beside the
        # register-time token refusal and the agent-binding accept/deny. One
        # event per refusal; the bearer token is never logged.
        if warn:
            _warn_no_declared_env(server_name)
        _audit_declaring_agent_denied(
            socketsec.get_peer_pid(writer), conn.stub_uuid, frame_agent, reason
        )
        return ""

    # A token already bound to an agent set that excludes the framed agent is the
    # forged case (a Register naming an agent its session does not run): fail fast.
    # Only an as-yet-unbound token is still waiting for its binding to arrive.
    if conn.bound_agents:
        return _deny("framed agent is not in the token's bound set")
    # A binding can arrive only from the gateway that owns this daemon, and only
    # for a connection that owner descends -- its pid is then in the stub's
    # kernel-attested host chain (``conn.attested_pids``). An unowned daemon can
    # send none; a non-owner session (a local ``kirocrew chat`` / ``run`` /
    # ``eval`` while the dashboard owns the daemon) is not owner-descended, so its
    # binding was already refused and will never arrive. Either way, fail closed
    # at once rather than waiting out the keepalive before every private backend.
    if facade._OWNER_PID <= 0 or facade._OWNER_PID not in conn.attested_pids:
        return _deny("no owner binding: the registrant is not owner-descended", warn=True)
    # Stay silent for at most one keepalive interval, well under the stub's own
    # spawn-queue silence window (``stub._SPAWN_QUEUE_SILENCE_SECS``, 25s): a
    # longer silent wait makes the stub give up and fall back to per-session
    # exec. The acquire's own deadline caps it further when it is shorter.
    bound = time.monotonic() + QUEUED_KEEPALIVE_SECS
    if deadline is not None:
        bound = min(bound, deadline)
    event = facade._agent_binding_event()
    while True:
        resolved = await _declaring_agent(frame_agent, conn, writer)
        if resolved:
            # The retained Register (track_live_conn) still holds the empty agent
            # this connection registered with; a resource-subscription holder
            # built from it (session_describe -> holder_register_frame) would
            # otherwise carry "" and its private backend get no declared env.
            # Update it now, before the backend is acquired.
            if conn.register is not None and "agent_name" in conn.register:
                conn.register["agent_name"] = resolved
            return resolved
        if conn.bound_agents:
            # A binding arrived but does not name this agent: forged, stop waiting.
            return _deny("framed agent is not in the token's bound set")
        remaining = bound - time.monotonic()
        if remaining <= 0:
            return _deny("no binding arrived before the wait deadline", warn=True)
        tick = min(QUEUED_KEEPALIVE_SECS, remaining)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=tick)


async def _handle_connection(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    pool: BackendPool,
    resolver: TargetResolver,
    socket_path: Path,
    hot_keys: Optional[HotKeyStore] = None,
    *,
    stop_event: Optional[asyncio.Event] = None,
    admission: Optional[Admission] = None,
    virtual: Optional[VirtualIdentity] = None,
) -> None:
    """Process one stub connection end-to-end.

    *virtual* is set for a connection the daemon opened on itself for an HTTP MCP
    session (:mod:`kiro_crew.mcp_gateway.http_front`): it has no peer process to
    check, and its identity is the grant's caller rather than anything the
    Register frame says.

    Phases:

    0. **Peer gate** (:func:`~kiro_crew.mcp_gateway.daemon.identity._peer_admitted`),
       before any frame is read.
    1. **Health probe and control frames** (optional): a client may send
       ``{"type": "ping"}`` as its first frame. The gateway replies ``{"type":
       "pong"}`` and closes — used by :class:`GatewayManager` to confirm the
       daemon is serving before returning from ``start()``. Every other one-shot
       control frame is answered the same way, by
       :func:`~kiro_crew.mcp_gateway.daemon.control._serve_control_frame`.
    2. **Handshake** (bounded by ``_REGISTER_TIMEOUT_SECS``): read the
       Register message, build the :class:`PoolKey`, reply with a
       Registered envelope containing a provisional ``backend_id``
       (the real backend is spawned lazily on the first MCP message —
       keeps idle stubs from pinning a backend).
    3. **Bridge** (no timeout wrapper — learned correction): stub frames
       go into :meth:`Backend.forward_from_stub`; a concurrent writer
       task drains the stub's inbox queue populated by the backend's
       stdout pump. Exits on any of: stub EOF, backend death, shutdown
       cancellation; :func:`_teardown_connection` then undoes the attach.
    """
    if virtual is None and not _peer_admitted(writer, socket_path):
        return
    register = await _read_first_frame(reader)
    if register is None:
        logger.debug("stub disconnected before first frame")
        return

    if virtual is None and await _serve_control_frame(
        register, writer, pool, hot_keys, stop_event=stop_event, admission=admission
    ):
        return

    if register.get("type") not in (None, "register"):
        logger.warning(
            "stub first frame has type=%r, want 'register' or 'ping'",
            register.get("type"),
        )
        return

    # Before validation: a stub whose register is refused below was still started
    # by its harness, and that is all the session-open mount check asks.
    _record_session_mount(register)

    try:
        pool_key = PoolKey.from_register(register)
    except ValueError as exc:
        await _write_json_line(
            writer,
            {"type": "rejected", "reason": f"malformed Register: {exc}"},
        )
        logger.warning("rejected Register: %s", exc)
        return

    stub_uuid = str(register.get("stub_uuid", ""))
    # The agent this stub's Register NAMES. NOT a pool dimension, so it is read
    # off the frame rather than off ``pool_key``, which does not carry it. It is
    # only a request: any process at this uid can write a Register, so the
    # declaring agent the backend is served with (``stub_agent`` below) is the
    # one the gateway bound to this stub's session token, see
    # :func:`_declaring_agent`.
    frame_agent = str(register.get("agent_name") or "")
    # Where this stub's spawn waits in the gate's queue: the priority its
    # session start has (``kiro_crew.start_priority``). Not a pool dimension. A
    # frame without the field, as an older stub sends, is background.
    start_priority = priority_from_wire(register.get("start_priority"))
    # Absent ``poolable`` means this connection gets its own backend. Absence is
    # the safe default in both directions: an overlay written before the flag
    # existed never silently starts sharing, and a malformed frame cannot widen
    # a connection's blast radius beyond itself.
    poolable_requested = register.get("poolable") is True
    exclusive_stub_uuid = "" if poolable_requested else stub_uuid
    per_chat = None
    if virtual is not None and runtime_fabric_on():
        from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415 -- on only

        per_chat, poolable_requested, exclusive_stub_uuid = connection_fabric.placement(
            virtual, stub_uuid, poolable_requested, exclusive_stub_uuid
        )

    # Retreat: a server OBSERVED behaving per-client while shared is not pooled
    # again, whatever the overlay still says. This is the consuming half of the
    # hazard ledger. Without it, recording a hazard changed a label on the MCP
    # page and nothing else, so "share by default, retreat when observed" had no
    # retreat -- the ledger's own evidence never reached a routing decision.
    #
    # The identity-checked read is the right one precisely BECAUSE this acts on
    # the verdict: it answers for the program this launch actually runs, so an
    # upgrade or a config edit re-earns pooling instead of leaving the server
    # stranded on evidence about the build it replaced.
    #
    # Per-connection and per-key, so nothing global is switched off: every other
    # server keeps pooling, and this one still gets a working PRIVATE backend --
    # the same topology it would have with no gateway at all. The cost of a
    # wrong retreat is therefore lost process reuse, never a broken server.
    if poolable_requested:
        observed = hazards.retreat_codes(
            pool_key.server_name,
            hazards.launch_identity(
                pool_key.command_args_hash,
                pool_key.effective_env_hash,
                pool_key.binary_version,
            ),
        )
        if observed:
            exclusive_stub_uuid = stub_uuid
            logger.warning(
                "hazard retreat: serving %r a private backend because %s was "
                "observed while it was shared",
                pool_key.server_name,
                ", ".join(observed),
            )

    def _release_reservation() -> None:
        """Release the hand-out reservation this connection actually took.

        Keyed on the OUTCOME, because that is what decides which acquire path
        ran: ``pool.get_or_create`` reserves, ``pool.acquire_exclusive`` does
        not. A hazard-retreated connection therefore reserved nothing even
        though it asked to pool, so releasing on the REQUEST would decrement a
        digest this connection never reserved.

        A private backend takes none: it never enters the shared index, so no
        sweeper can reclaim it between hand-out and attach. Releasing one anyway
        would be actively harmful — the reservation refcount is per DIGEST, and
        ``poolable`` is not a PoolKey dimension, so a pooled connection with an
        identical PoolKey shares the digest. That pairing is reachable whenever
        the allowlist changes under a daemon that outlives the gateway: the old
        overlay's stub still registers poolable while the new one does not, and
        now also whenever a retreat lands beside a concurrent pooled connection
        on the same key. The stray decrement would drop the pooled connection's
        eviction protection before its stub attaches.
        """
        if not exclusive_stub_uuid:
            pool.unreserve(pool_key)

    if not stub_uuid:
        await _write_json_line(
            writer,
            {"type": "rejected", "reason": "missing stub_uuid"},
        )
        logger.warning("rejected Register: missing stub_uuid")
        return

    # A reserved prefix is the gateway's OWN marker: `Backend` treats any stub
    # uuid starting with one as an internal request and skips both the MCP Apps
    # render path and the model-visibility filter (`INTERNAL_STUB_PREFIXES`).
    # That check is correct for requests the gateway mints itself, so the gap is
    # here: a stub that simply NAMES itself with the prefix at registration
    # inherits the exemption and can list tools the model is meant not to see.
    # Refused at the door, because the prefix is not a namespace a client may
    # enter.
    if stub_uuid.startswith(INTERNAL_STUB_PREFIXES):
        await _write_json_line(
            writer,
            {"type": "rejected", "reason": "reserved stub_uuid prefix"},
        )
        logger.warning("rejected Register: reserved stub_uuid prefix %r", stub_uuid)
        facade._audit_reserved_stub_prefix_denied(stub_uuid)
        return

    if pool_key.server_name in owned_targets.offered_names():
        # A server the gateway owns (``owned_targets``): only the gateway's own events
        # holder registers it, with the module's constants. A chat's process that names
        # it is refused with no fallback, so it never reaches the owned backend.
        owned_refusal = owned_targets.owned_register_refusal(
            register,
            pool_key,
            holder=register.get(RESOURCE_HOLDER_FIELD) is True,
            from_owner=await _sent_by_owner(writer),
        )
        if owned_refusal:
            logger.warning("rejected Register for %r: %s", pool_key.server_name, owned_refusal)
            facade._audit_peer_denied(f"stub {stub_uuid}: {owned_refusal}")
            await _write_json_line(writer, {"type": "rejected", "reason": owned_refusal})
            return

    if virtual is not None and runtime_fabric_on():
        from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415 -- on only

        conn = connection_fabric.virtual_conn(register, stub_uuid, pool_key, virtual, facade)
    else:
        conn = await _resolve_register_identity(register, writer, stub_uuid, pool_key)
    if _confined(conn):
        try:
            await _attest_control_plane(conn, pool_key, resolver)
        except BaseException:
            # Identity resolution indexed conn; a cancelled check must not leave it.
            _conn_index_discard(conn)
            raise
    if _barred(conn, None):
        # Served from inside a runtime its owner said is fenced tighter than any
        # backend this daemon starts: refused with a fallback class, so the stub
        # runs the server per chat inside its own sandbox.
        _conn_index_discard(conn)
        reason = "caller is inside a confined runtime; run this server per chat"
        logger.warning("rejected Register: stub %s %s", stub_uuid, reason)
        facade._audit_peer_denied(f"stub {stub_uuid}: {reason}")
        await _write_json_line(
            writer,
            {
                "type": "rejected",
                "reason": reason,
                "class": REJECT_CLASS_ISOLATION,
                "fallback": True,
            },
        )
        return
    caller = conn.caller

    def _queue_session() -> str:
        # Read at each gate snapshot, not now: a claim can name this
        # connection while its spawn queues.
        return queue_session_digest(conn.caller.session_key if conn.caller else "")

    # Identity resolution already added conn to the claim index. Until bridge
    # takes ownership, a failed reply or cancelled task must undo that entry
    # and any probe this block created.
    _probe: Optional[_StubProbe] = None
    try:
        # Whose declaration this connection's backend is served with. Two
        # readers, both needing "whose declaration is this" rather than "which
        # backend is this": the declared-env sidecar THIS stub's own private
        # backend reads (``daemon.launch._read_declared_env_sidecar``), and
        # ``Backend.agent_for_stub``, which stamps it into an intercepted app
        # render's spool record so the callback is governed by the agent that
        # produced it (``app_call._agent_for_call``).
        stub_agent = await _declaring_agent(frame_agent, conn, writer)
        if frame_agent and not stub_agent and not (exclusive_stub_uuid and conn.stub_session_token):
            # A pooled or tokenless stub never reaches ``_await_declaring_agent``,
            # which audits the private, tokened refusal once its wait settles; so
            # this refusal is recorded here, the only place it is decided.
            _audit_declaring_agent_denied(
                socketsec.get_peer_pid(writer),
                conn.stub_uuid,
                frame_agent,
                "framed agent is not bound to this connection's session token",
            )
        # Register this connection for the keepalive probe. Scoped to the handler's
        # own task so a dead transport can cancel exactly the coroutine that is
        # parked on the read, letting its finally run the detach.
        _self_task = asyncio.current_task()
        if _self_task is not None:
            _probe = _StubProbe(stub_uuid, writer, _self_task)
            _stub_probe_add(_probe)

        # Provisional backend_id: the real pid isn't known until the backend
        # spawns. Using the pool digest gives operators a stable grep key that
        # ties together every stub sharing the same backend even before spawn.
        provisional_id = f"pending-{pool_key.stable_hash()[:12]}"
        await _write_json_line(
            writer,
            {
                "type": "registered",
                "backend_id": provisional_id,
                "pool_label": pool_key.human_readable(),
                # A Kiro Crew-owned stub requires an exact match before it entrusts
                # its session to this broker. An older daemon omits this field, so a
                # new stub takes its existing direct-exec fallback at cold start
                # instead of mixing protocol generations after an in-place package
                # upgrade; a stub reconnecting mid-session has no exec left and
                # refuses that generation terminally rather than retrying it.
                "fingerprint": code_fingerprint(),
                # Capability advertisement: lets a new stub detect a
                # new gateway and run the ensure_backend pre-flight. Absent on an
                # old gateway, so the new stub skips the pre-flight (no 25s skew
                # penalty) and falls back to the legacy lazy-spawn path.
                #
                # ``bridge_ping`` gates the stub's bridge-phase liveness monitor the
                # same way. It must be negotiated rather than assumed: a daemon that
                # outlived a package upgrade has no ``{"type": "ping"}`` handler, so
                # the frame would fall through to the forward path and no pong would
                # ever return — turning any call slower than the grace window into a
                # forced degrade of a perfectly healthy pooled session.
                "capabilities": list(REGISTERED_CAPABILITIES),
                # What the stub seals the copy of a sent file with. It hides the nonce.
                "sent_key": key_for(conn.tenant_nonce),
            },
        )
        # One line per stub, which grows mcp-gatewayd.stdout for as long as the
        # daemon runs, and the mcp-gateway.connect row below already records the
        # accept. So it is DEBUG for a stub the daemon named, and stays INFO for
        # one it could not.
        logger.log(
            logging.DEBUG if caller is not None else logging.INFO,
            "registered stub_uuid=%s pool=%s",
            stub_uuid,
            pool_key.human_readable(),
        )
        # Accepting an identified stub is a permission decision; record it in the
        # SEL alongside the denial path so the audit trail covers both outcomes.
        facade._audit_peer_allowed(caller.session_key if caller else "", pool_key.human_readable())

        # Warm-pool observation: tally this accepted register so the hottest
        # PoolKeys can be prewarmed on the next startup. In-memory only here —
        # O(1), no IO — so it never slows the handshake; persistence is batched
        # by the flush sweeper. ``None`` when prewarming is disabled. A
        # connection served privately is not tallied: no stub attaches to a
        # pooled backend warmed for it.
        if hot_keys is not None:
            if not exclusive_stub_uuid:
                hot_keys.record(register)
            # Hit-rate metric: a warm backend already pooled for this key (from a
            # prewarm or a prior chat) is a HIT; otherwise this register will fall
            # through to a lazy spawn below — a MISS. ``get`` is a non-mutating
            # lookup, so reading it here does not pin or alter the backend.
            hot_keys.record_outcome(hit=await pool.get(pool_key) is not None)

    except BaseException:
        # No backend has been acquired yet. Undo only this registration's
        # resources: releasing by UUID could reap an overlapping connection's
        # private backend. Both discards are synchronous, even under cancellation.
        _conn_index_discard(conn)
        if _probe is not None:
            _stub_probe_discard(_probe)
        raise

    # Bridge phase — ensure any attach is undone even if we bail early.
    backend: Optional[Backend] = None
    inbox: Optional["asyncio.Queue[bytes]"] = None
    writer_task: Optional[asyncio.Task[None]] = None
    # Per-connection write serialization. The outbound pump
    # (_drain_inbox_to_stub) and the forward loop's direct error replies both
    # write to this one StreamWriter; two concurrent writer.drain() calls trip a
    # CPython assert in _drain_helper and tear the transport down. Every
    # write+drain path acquires this lock (looked up off the writer).
    setattr(writer, "_mc_write_lock", asyncio.Lock())
    # Captured ``initialize`` frame for this connection. Stashed the first
    # time kiro-cli sends it so the transparent-respawn path can re-prime a
    # freshly spawned backend (kiro-cli never re-sends initialize after a
    # backend dies). Persists across warm-pool rekey since the stub process
    # — and this coroutine — outlive a single chat.
    captured_init: Optional[dict[str, Any]] = None
    # Frames read while a spawn wait was being served (see
    # ``_await_answering_pings``): pings were answered on the spot, everything
    # else is parked here and processed in arrival order before the socket is
    # read again, so nothing kiro-cli sent during a respawn is dropped. Bounded
    # by ``_MAX_PENDING_FRAMES`` / ``_MAX_PENDING_BYTES``, since only the loop
    # below drains it and it cannot run while a wait is being served.
    pending: deque[bytes] = deque()
    # Set when the agent-binding pickup below finds a private backend that was
    # started with no declaring agent; consumed by the next forward.
    restart_for_agent = False
    try:
        # Inside the ``try``: whatever tracking raises, the teardown below
        # still clears the claim index and the keepalive probe table.
        session_describe.track_live_conn(
            conn,
            register,
            private_backend=bool(exclusive_stub_uuid),
            agent_name=stub_agent,
            writer=writer,
        )
        # The backend whose gone wake this connection already took.
        woken: Optional[Backend] = None
        while True:
            if runtime_fabric_on():
                line = read = msg = None  # a wait holds no frame: a call's can be large
            try:
                if pending:
                    line = pending.popleft()
                else:
                    gone = (
                        None
                        if backend is None or backend is woken
                        else _scope_hooks.gone_event(backend)
                    )
                    read = await _read_line_or_gone(reader, gone)
                    if read is None:
                        # The backend went while this stub had calls queued
                        # behind another call: none reached the server, so they
                        # go through the forward below, which respawns it.
                        woken = backend
                        if backend is not None:
                            pending.extend(
                                _frame_lines(_scope_hooks.take_resend(backend, stub_uuid))
                            )
                        continue
                    line = read
            except asyncio.IncompleteReadError:
                return
            except asyncio.LimitOverrunError:
                logger.warning(
                    "stub %s frame exceeded %d bytes; dropping conn",
                    stub_uuid,
                    facade._MAX_FRAME_BYTES,
                )
                return
            if not line:
                return
            if len(line) > facade._MAX_FRAME_BYTES:
                logger.warning("stub %s frame too large (%d bytes); dropping", stub_uuid, len(line))
                return
            msg = parse_json_object_line(line)
            if msg is None:
                logger.warning(
                    "stub %s sent a frame that is not a JSON object; dropping", stub_uuid
                )
                # A request kiro-cli is waiting on is answered rather than
                # stranded: the ping-gated wedge check would see nothing wrong.
                # Only a request: a response here answers a backend's request,
                # under an id of the backend's that kiro-cli may also be using.
                req_id = recover_line_id(line, requests_only=True)
                if req_id is not None:
                    try:
                        await _write_json_line(writer, _jsonrpc_parse_error(req_id))
                    except (OSError, ConnectionError):
                        return
                continue
            # A confining claim that landed after this stub registered (a
            # warm-pool claim, or the owner's re-claim after a daemon restart):
            # nothing more is forwarded for it. Asked again after every await
            # below that can let such a claim land, before ``ready`` and before
            # each forward.
            if backend is None and _confined(conn):
                await _attest_control_plane(conn, pool_key, resolver)
            if _drop_if_confined(conn, backend):
                return
            # Claim-push pickup: a concurrent ``claim`` connection may have
            # re-targeted this connection's identity via ``conn.caller``.
            # Sync per-frame so the very next forward carries the new caller.
            caller = conn.caller
            sender = None
            if conn.request_callers and runtime_fabric_on():
                from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415

                sender = connection_fabric.sender_of(conn, msg)
            # Agent-binding pickup: a binding that arrived after this stub
            # registered (``control._apply_agent_binding`` refreshes
            # ``conn.bound_agents``). A private backend started without the
            # declaration is replaced before the next forward, so it starts
            # again with the agent's declared env.
            if not stub_agent and frame_agent and frame_agent in conn.bound_agents:
                stub_agent = frame_agent
                if conn.register is not None and "agent_name" in conn.register:
                    conn.register["agent_name"] = stub_agent
                if backend is not None:
                    await _relabel_stub(backend, stub_uuid, stub_agent)
                    restart_for_agent = bool(exclusive_stub_uuid)
            if msg.get("type") == "unregister":
                logger.info("stub %s sent Unregister; closing", stub_uuid)
                return

            # Warm-pool caller repair: a stub that registered key-less (its
            # kiro-cli was pool-spawned before the session was claimed) sends
            # this once its session key materializes. Update the caller used
            # for subsequent forwards so ``_meta.kirocrew.caller`` carries the
            # real identity — without it, pooled state-mutating tools see an
            # empty session key. Never forwarded to the backend. An empty /
            # malformed key yields ``None`` from ``_caller_from_register`` and
            # is ignored, so a bad recaller can never clobber a good caller.
            if msg.get("type") == "recaller":
                await _apply_recaller(msg, conn, pool_key.human_readable(), writer)
                continue

            # Bridge-phase liveness ping: the stub sends ``{"type": "ping"}``
            # while it has outstanding requests to verify the gateway is still
            # responsive. Reply with ``{"type": "pong"}`` — never forwarded
            # to the backend.
            if msg.get("type") == "ping":
                try:
                    await _write_json_line(writer, {"type": "pong"})
                except (OSError, ConnectionError):
                    return
                continue

            # B1 pre-flight: the stub sends ``ensure_backend``
            # before forwarding any real MCP frame. Spawning (or reusing)
            # the backend here — instead of lazily on the first real frame —
            # means a capacity / circuit-breaker rejection reaches the stub
            # BEFORE kiro-cli's ``initialize`` is consumed, so the stub can
            # fall back to a clean per-session exec (the unread ``initialize``
            # is still in its stdin). This control frame is never forwarded
            # downstream to the backend.
            if msg.get("type") == "ensure_backend":
                if backend is None:
                    # ``spawn_queue`` negotiation: a finite ``wait_budget_secs``
                    # on the frame means the stub understands ``queued``
                    # keepalives and will wait for them. Anything else is an
                    # old stub, which keeps the single-response behaviour and
                    # a short, silent gate wait.
                    wait_budget = _negotiated_wait_budget(msg, admission)
                    queue_aware = wait_budget is not None
                    deadline: Optional[float] = None
                    if admission is not None:
                        deadline = time.monotonic() + (
                            wait_budget if wait_budget is not None else _LEGACY_SPAWN_WAIT_SECS
                        )

                    async def _on_queued(position: Any) -> None:
                        await _write_json_line(writer, position.frame())

                    # A private backend reads its agent's sidecar at spawn; wait
                    # for a late binding before acquiring (see _await_declaring_agent).
                    stub_agent = await _await_declaring_agent(
                        frame_agent,
                        stub_agent,
                        conn,
                        exclusive_stub_uuid,
                        deadline,
                        writer,
                        server_name=pool_key.server_name,
                    )
                    _acquire_t0 = time.monotonic()
                    try:
                        backend, _was_spawned = await _await_answering_pings(
                            reader,
                            writer,
                            pending,
                            facade._acquire_backend(
                                pool,
                                pool_key,
                                resolver,
                                exclusive_stub_uuid=exclusive_stub_uuid,
                                declaring_agent=stub_agent,
                                admission=admission,
                                wait_deadline=deadline,
                                on_queued=_on_queued if queue_aware else None,
                                priority=start_priority,
                                **({} if per_chat is None else {"per_chat": per_chat}),
                                queue_session=_queue_session,
                                new_attach=virtual is None  # a front session's grant asked
                                and register.get("reconnect") is not True
                                and register.get(RESOURCE_HOLDER_FIELD) is not True,
                            ),
                            stub_uuid=stub_uuid,
                        )
                        # acquire-only duration, captured before the attach_stub
                        # + create_task overhead so the metric stays true to name.
                        _acquire_ms = (time.monotonic() - _acquire_t0) * 1000.0
                    except _PeerGone:
                        return
                    except Exception as exc:
                        await _refuse_ensure_backend(
                            exc,
                            writer,
                            reader,
                            exclusive=bool(exclusive_stub_uuid),
                            caller=caller,
                            pool_key=pool_key,
                            admission=admission,
                        )
                        return
                    # Attach BEFORE replying ``ready`` so the stub can never
                    # forward a frame before its inbox exists.
                    try:
                        if runtime_fabric_on():
                            from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415

                            await connection_fabric.name_caller(backend, stub_uuid, conn.caller)
                        inbox = await backend.attach_stub(stub_uuid, agent=stub_agent)
                    finally:
                        # Once attached, refcount>0 keeps the backend from
                        # eviction, so the hand-out reservation can go.
                        _release_reservation()
                    writer_task = asyncio.create_task(
                        facade._drain_inbox_to_stub(inbox, writer, stub_uuid),
                        name=f"mcp-gateway-stub-writer-{stub_uuid[:8]}",
                    )
                    # OTEL metric: acquire-only duration (captured above, before
                    # attach_stub + create_task overhead).
                    _emit_backend_acquire_metric(_acquire_ms, warm=not _was_spawned)
                if _drop_if_confined(conn, backend):
                    return
                await _write_json_line(writer, {"type": "ready"})
                continue

            # The stateless MCP era opens with ``server/discover`` instead of
            # ``initialize``. A backend pipe serves the era of its FIRST
            # request, and everything here (the init cache other stubs are
            # answered from, the permit held until the first handshake, the
            # handshake replay after a restart) is built on the handshake era.
            # Forwarded, the probe left the permit held for the whole init
            # deadline, and a probe that the client gave up on still locked
            # the pipe, so its fallback ``initialize`` got -32022. Method not
            # found is the answer every client treats as "use initialize".
            if _is_era_probe(msg):
                try:
                    await _write_json_line(writer, _method_not_found(msg))
                except (OSError, ConnectionError):
                    return
                continue

            # Lazy backend spawn on first forwarded message. The pool
            # dedups concurrent first-attaches so even if two stubs race
            # into this block at the same tick they share one backend.
            if backend is None:
                _lazy_deadline = (
                    None if admission is None else time.monotonic() + _LEGACY_SPAWN_WAIT_SECS
                )
                stub_agent = await _await_declaring_agent(
                    frame_agent,
                    stub_agent,
                    conn,
                    exclusive_stub_uuid,
                    _lazy_deadline,
                    writer,
                    server_name=pool_key.server_name,
                )
                _lazy_t0 = time.monotonic()
                try:
                    backend, _lazy_was_spawned = await _await_answering_pings(
                        reader,
                        writer,
                        pending,
                        facade._acquire_backend(
                            pool,
                            pool_key,
                            resolver,
                            exclusive_stub_uuid=exclusive_stub_uuid,
                            declaring_agent=stub_agent,
                            admission=admission,
                            wait_deadline=(
                                None
                                if admission is None
                                else time.monotonic() + _LEGACY_SPAWN_WAIT_SECS
                            ),
                            priority=start_priority,
                            **({} if per_chat is None else {"per_chat": per_chat}),
                            queue_session=_queue_session,
                        ),
                        stub_uuid=stub_uuid,
                    )
                    # acquire/spawn-only duration, captured before the attach +
                    # create_task overhead.
                    _lazy_elapsed_ms = (time.monotonic() - _lazy_t0) * 1000.0
                except _PeerGone:
                    return
                except Exception as exc:
                    await _refuse_lazy_spawn(exc, writer, caller=caller, pool_key=pool_key)
                    return
                try:
                    if runtime_fabric_on():
                        from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415

                        await connection_fabric.name_caller(backend, stub_uuid, conn.caller)
                    inbox = await backend.attach_stub(stub_uuid, agent=stub_agent)
                finally:
                    _release_reservation()
                writer_task = asyncio.create_task(
                    facade._drain_inbox_to_stub(inbox, writer, stub_uuid),
                    name=f"mcp-gateway-stub-writer-{stub_uuid[:8]}",
                )
                # OTEL metrics: lazy-load count + duration + acquire duration
                # (elapsed captured above, before attach + task overhead).
                _emit_lazy_load_metrics(_lazy_elapsed_ms, warm=not _lazy_was_spawned)

            # Stash the initialize frame so a transparent respawn can re-prime
            # a fresh backend without kiro-cli re-sending initialize.
            if msg.get("method") == "initialize":
                # Counted here so the stub never builds a recorder; the first
                # ``initialize`` on a reconnect Register is the replayed handshake.
                if register.get("reconnect") is True and captured_init is None:
                    emit_counter(MCP_RECONNECTS, {"pool": not exclusive_stub_uuid})
                captured_init = dict(msg)
                session_describe.track_initialize(conn, captured_init)

            # Before the forward, so a dropped server's backend is not replaced either.
            if dropped := _dropped_refusal(pool, pool_key.server_name, msg):
                await _write_json_line(writer, _jsonrpc_error(msg, dropped))
                continue

            # Whether the frame forcing this iteration's replacement is the
            # session's own ``initialize`` (a late agent binding replacing an
            # agent-less backend). The replacement is primed from it, so its
            # cached handshake -- not a retry error -- is what this frame returns.
            agent_rebind_initialize = False
            # Whether a BackendGone below is known to have come before this frame
            # reached the backend: a precheck here, or a backend already dead
            # when the forward starts (``forward_from_stub`` refuses it first).
            # A write that failed may still have delivered the call.
            unsent = True
            try:
                if restart_for_agent:
                    restart_for_agent = False
                    agent_rebind_initialize = msg.get("method") == "initialize"
                    raise BackendGone("its declaring agent was bound after it started")
                if not bound_to_owner_port(backend):
                    # The owner announced a new port after this connection
                    # attached (``control._apply_owner_port``). The pool hands
                    # this backend to no one else, but this connection still
                    # holds it, and it dials the old port. Replaced through the
                    # respawn below BEFORE the forward, so neither this frame
                    # nor the caller block it would carry reaches a process
                    # bound to a port that another process can now bind.
                    raise _scope_hooks.gone_before_send(
                        f"bound to owner port {backend.owner_port}, "
                        f"which is now {facade._OWNER_PORT}"
                    )
                if _drop_if_confined(conn, backend):
                    return
                if _should_leave_unshareable(backend, stub_uuid, msg):
                    # The server sent a request no single chat owns. This
                    # session moves to a private backend between calls, so no
                    # call in flight is lost; the request is replayed there.
                    raise BackendGone(backend.unshareable_reason)
                if stale := _stale_call_refusal(backend, stub_uuid, msg):
                    # A replacement adopted under this stub moved the tool this
                    # call names, and the session has not read the list again.
                    # A frame with no ``id`` is a notification: never sent, and
                    # JSON-RPC gives it no answer.
                    if msg.get("id") is not None:
                        await _write_json_line(writer, _jsonrpc_error(msg, stale))
                    continue
                # ``caller`` itself stays tokenless for the life of the
                # connection: the token is attached to a per-forward copy,
                # decided against the backend that receives THIS frame. A
                # respawn hands the tokenless base on and re-decides for the
                # replacement.
                forward_caller = _caller_for_backend(backend, caller, conn)
                unsent = not getattr(backend, "is_alive", True)
                await backend.forward_from_stub(
                    stub_uuid,
                    msg,
                    caller=forward_caller,
                    tenant_nonce=conn.tenant_nonce,
                    admitted=_admission(conn, backend),
                    **({} if sender is None else {"sent_by": sender.session_key}),
                )
            except ForwardWithdrawn:
                # Never written: confinement landed while the call waited.
                _drop_if_confined(conn, backend)
                return
            except BackendGone as exc:
                # Transparent respawn: a shared backend dying must NOT brick
                # this stub's transport (which would make kiro-cli mark the
                # MCP server dead for the whole session AND poison the warm
                # pool for new tabs). Rebuild a fresh backend, re-prime its
                # handshake from the captured initialize, re-attach this stub,
                # and fail ONLY this one in-flight request with a retryable
                # error. The transport stays open, so the next call self-heals.
                old = backend
                if _scope_hooks.retired(old):
                    # Retired for a chat that is not local: drained, so the pool
                    # hands it to no one and its calls in flight finish there.
                    await pool.drain_matching_to_bluegreen(lambda b: b is old)
                try:
                    recovered = await _await_answering_pings(
                        reader,
                        writer,
                        pending,
                        _scope_hooks.after_own_calls(
                            old,
                            stub_uuid,
                            lambda: facade._respawn_backend_for_stub(
                                pool,
                                pool_key,
                                resolver,
                                stub_uuid,
                                writer,
                                captured_init,
                                old,
                                inbox,
                                writer_task,
                                caller=caller,
                                conn=conn,
                                admission=admission,
                            ),
                            pending,
                            lambda frame: old.forward_from_stub(
                                stub_uuid,
                                frame,
                                caller=_caller_for_backend(old, caller, conn),
                                tenant_nonce=conn.tenant_nonce,
                            ),
                            lambda: _holds_answer_off_the_table(old, stub_uuid),
                        ),
                        stub_uuid=stub_uuid,
                    )
                except _PeerGone:
                    return
                except _ReplacementRefused as refusal:
                    # A replacement was available but validating it said no. The
                    # session gets the REASON, not "backend gone": that is the
                    # difference between a stated failure it can act on and one
                    # indistinguishable from an unrecoverable spawn.
                    await _write_json_line(writer, _jsonrpc_error(msg, str(refusal)))
                    return
                if runtime_fabric_on() and recovered is None and isinstance(msg, dict):
                    from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

                    if gatewayd_fabric.leaves_to_next_daemon(msg.get("method")):
                        return
                if recovered is None:
                    # Genuinely unrecoverable (no captured init, circuit
                    # breaker open / capacity, or prime failed): fall back to
                    # the terminal error so the stub can do a clean
                    # per-session exec rather than churn against a dead server.
                    await _write_json_line(writer, _jsonrpc_error(msg, f"backend gone: {exc}"))
                    return
                # Calls the dead backend held for this stub while this frame
                # was being handled run after it, on the replacement; one this
                # frame cancels, or a cancel read during the respawn names, is
                # dropped: none of them reached a server.
                cancelled = _scope_hooks.cancelled_ids(pending)
                held = [
                    f
                    for f in _scope_hooks.take_resend(backend, stub_uuid, msg)
                    if not _scope_hooks.names_one_of(f.get("id"), cancelled)
                ]
                pending.extendleft(reversed(_frame_lines(held)))
                replacement, inbox, writer_task = recovered
                backend = replacement
                # The respawn awaited; a confining frame may have landed. Asked
                # before either forward to the replacement below.
                if _drop_if_confined(conn, replacement):
                    return
                if agent_rebind_initialize:
                    # This frame is the session's own ``initialize`` and the
                    # replacement was primed from it (``prime_initialize`` left
                    # it ``ready``), so answer it from the replacement's cached
                    # handshake. A retry error here is read as terminal by the
                    # stub's ``_replay_initialize`` (``stub_link.py``), which
                    # would drop this MCP server for the whole session.
                    forward_caller = _caller_for_backend(replacement, caller, conn)
                    try:
                        await replacement.forward_from_stub(
                            stub_uuid,
                            msg,
                            caller=forward_caller,
                            tenant_nonce=conn.tenant_nonce,
                            admitted=_admission(conn, replacement),
                            **({} if sender is None else {"sent_by": sender.session_key}),
                        )
                    except ForwardWithdrawn:
                        _drop_if_confined(conn, replacement)
                        return
                    continue
                # A request the old backend is known never to have received is
                # sent to the replacement, so it runs exactly once: not every
                # client retries an error reply (KAS shows it to the model). One
                # whose write failed may have run there already, so it gets the
                # retryable error, as does one whose replacement dies too. So
                # does a ``ping``: it asks whether the backend it was talking to
                # is still there, and that answer is no (the resource holder
                # reports its gap from it). One cancelled while the replacement
                # was made never ran, and a cancelled request is owed no reply.
                is_request = isinstance(msg, dict) and "method" in msg and msg.get("id") is not None
                unsent = unsent or _scope_hooks.never_sent(exc)
                if is_request and unsent and _scope_hooks.names_one_of(msg.get("id"), cancelled):
                    continue
                if (
                    runtime_fabric_on()
                    and per_chat is not None
                    and (unsent or not is_request)
                    and msg.get("method") != "initialize"
                ):
                    # A chat's own copy: the front is told, since what the dead one held is
                    # gone, and it decides whether to send this again (``http_per_chat``).
                    from kiro_crew.mcp_gateway.http_per_chat import NOT_RUN_PREFIX

                    if conn.request_callers is not None:
                        conn.request_callers.note_not_run(msg.get("id"))
                    await _write_json_line(writer, _jsonrpc_error(msg, f"{NOT_RUN_PREFIX}{exc}"))
                    continue
                if is_request and (not unsent or msg.get("method") == "ping"):
                    await _write_json_line(
                        writer,
                        _jsonrpc_error(msg, f"backend restarted mid-call, retry: {exc}"),
                    )
                elif is_request and (stale := _stale_call_refusal(replacement, stub_uuid, msg)):
                    # Built against a tool the replacement moved: never sent.
                    await _write_json_line(writer, _jsonrpc_error(msg, stale))
                elif is_request:
                    try:
                        await replacement.forward_from_stub(
                            stub_uuid,
                            msg,
                            caller=_caller_for_backend(replacement, caller, conn),
                            tenant_nonce=conn.tenant_nonce,
                            admitted=_admission(conn, replacement),
                            **({} if sender is None else {"sent_by": sender.session_key}),
                        )
                    except ForwardWithdrawn:
                        _drop_if_confined(conn, replacement)
                        return
                    except BackendGone as again:
                        await _write_json_line(
                            writer,
                            _jsonrpc_error(msg, f"backend restarted mid-call, retry: {again}"),
                        )
                continue
            except Exception as exc:  # pragma: no cover — defensive
                logger.exception("forward_from_stub failed for %s", stub_uuid)
                await _write_json_line(writer, _jsonrpc_error(msg, f"forward failed: {exc}"))
                return
    finally:
        await _teardown_connection(conn, _probe, backend, writer_task, pool, stub_uuid)


async def _read_line_or_gone(
    reader: asyncio.StreamReader, gone: Optional[asyncio.Event]
) -> Optional[bytes]:
    """The stub's next line, or ``None`` once *gone* is set first.

    Cancelling ``readuntil`` leaves a partial line in the reader's buffer, so
    the next read gets it whole (as in ``_await_answering_pings``).
    """
    if gone is None:
        return await reader.readuntil(b"\n")
    if gone.is_set():
        return None
    read = asyncio.ensure_future(reader.readuntil(b"\n"))
    wake = asyncio.ensure_future(gone.wait())
    try:
        await asyncio.wait({read, wake}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        wake.cancel()
        if not read.done():
            read.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await read
    if read.cancelled():
        return None
    return read.result()


def _frame_lines(frames: list[dict[str, Any]]) -> list[bytes]:
    return [(json.dumps(f, separators=(",", ":")) + "\n").encode("utf-8") for f in frames]


async def _teardown_connection(
    conn: _StubConn,
    probe: Optional[_StubProbe],
    backend: Optional[Backend],
    writer_task: Optional[asyncio.Task[None]],
    pool: BackendPool,
    stub_uuid: str,
) -> None:
    """Undo everything a registered connection held, whatever ended it.

    Runs in the handler's ``finally``: the claim index and the keepalive probe
    forget the connection, in-flight calls it owned are cancelled before its stub
    detaches, a private backend goes to the pool's tracked reap, and the stub
    writer stops last.
    """
    _conn_index_discard(conn)
    session_describe.forget_live_conn(conn)
    if probe is not None:
        _stub_probe_discard(probe)
    if backend is not None:
        # Scope A: before detaching, cancel any in-flight tool calls this
        # stub owned — the backend would otherwise run them to completion
        # with no consumer (the root cause of the stop/kill bug).
        # Best-effort: a failure here must never skip detach_stub below,
        # or the backend's refcount leaks and it can never be recycled.
        # Only work a cancel might not stop counts: an abandoned ping or
        # listing keeps the warm backend for the client's retry.
        had_in_flight = has_recyclable_in_flight(backend._pending_requests, stub_uuid)
        cancelled: list = []
        try:
            cancelled = await backend.cancel_in_flight_for_stub(stub_uuid)
        except Exception:
            logger.warning(
                "cancel_in_flight_for_stub failed for %s",
                stub_uuid,
                exc_info=True,
            )
        remaining = await backend.detach_stub(stub_uuid)
        if cancelled:
            logger.info(
                "stub %s detached with %d in-flight request(s) %s -> cancelled; refcount=%d",
                stub_uuid,
                len(cancelled),
                cancelled[:5],
                remaining,
            )
            # SEL audit: cancelling in-flight tool work on a plain stub
            # disconnect is the same security-relevant action as the abort
            # frame path (which audits via _audit_abort_applied).
            _audit_disconnect_cancel(stub_uuid, remaining, len(cancelled))
        else:
            logger.debug("stub %s detached; refcount=%d", stub_uuid, remaining)
        # Scope B: if no consumers remain and the backend had in-flight
        # tool work, kill+respawn (the cancel notification is best-effort —
        # the backend may not honour it).
        if remaining == 0 and had_in_flight:
            await backend.recycle_if_idle()
        # Scope B: if quarantined and now drained, recycle
        elif remaining == 0 and backend.quarantined:
            await backend.recycle_if_idle()
    # A connection-private backend has no second consumer to wait for and no
    # reuse value, so its stub going away is the end of its life. Reap it
    # here rather than leaving it to a sweeper: it is deliberately outside
    # the pooling maps, so no sweeper is watching it. A no-op for a pooled
    # stub, which is why it is unconditional. Fully suppressed: this runs in
    # ``finally``, where raising would skip the writer-task cancel below and
    # mask whatever ended the connection.
    #
    # Scheduled through the pool's tracked reap, NOT awaited here. This
    # ``finally`` also runs when the daemon's own teardown cancels the bridge
    # connections, and an inline ``await orphan.shutdown()`` was cancelled
    # with them: ``release_exclusive`` had already dropped the backend from
    # the exclusive map, so ``shutdown_all`` never saw it either, and the
    # child was left to exit on its own -- with the SIGKILL escalation never
    # reached if it did not. ``shutdown_all`` joins the tracked task, so the
    # daemon now returns only once the backend is reaped.
    try:
        orphan = await pool.release_exclusive(stub_uuid)
        if orphan is not None:
            pool.spawn_shutdown(orphan)
    except Exception:
        logger.warning("releasing private backend for stub %s failed", stub_uuid, exc_info=True)
    if writer_task is not None:
        writer_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await writer_task
    if backend is not None and runtime_fabric_on():
        from kiro_crew.mcp_gateway import connection_fabric  # noqa: PLC0415 -- on only

        # Last: it waits on the server's pipe, and everything the connection held is undone.
        await connection_fabric.tell_session_ended(backend, conn.tenant_nonce)
