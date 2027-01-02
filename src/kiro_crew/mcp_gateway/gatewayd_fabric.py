"""The runtime fabric's half of :mod:`kiro_crew.mcp_gateway.gatewayd`.

The loopback HTTP MCP front's start, drain and stop, the wait for a list of servers
that comes after the start, and the per-chat copies' scope stops at a clean
shutdown. Loaded only with the runtime fabric on;
``gatewayd`` reads the switch and keeps main's lines when it is off.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib
import logging
import os
import socket
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.mcp_gateway import (
    backend_record,
    http_front,
    http_front_carry,
    http_listener,
    launch_approval,
    per_chat_copy,
    tab_tenancy_fabric,
)
from kiro_crew.mcp_gateway.hashing import hash_effective_env
from kiro_crew.mcp_gateway.http_front_stop import leaves_to_next_daemon  # noqa: F401
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.sandbox import (
    CANONICAL_TEMP_KEYS,
    declared_temp_refusal_reasons,
    format_declared_temp_refusals,
)

logger = logging.getLogger(__name__)

#: What starts the front once a listener comes, while this daemon has none (one or none).
_AWAITS_LISTENER: list[Callable[[socket.socket], Awaitable[None]]] = []
#: What a request waits on while this daemon's list of servers is still to come (one or
#: none): True once the list is here, False once it did not come in time.
_SERVERS_TO_COME: list[asyncio.Future[bool]] = []
#: How long such a request waits at most: as long as a chat's start waits for a gatewayd
#: (``http_session._DAEMON_WAIT_SECS``).
_SERVERS_WAIT_SECS = 10.0
#: What a daemon's first grant imports: for the check that a launch is Kiro Crew's own, for
#: who asks, and for how a chat's own copy of a server starts.
_FIRST_GRANT_IMPORTS = (
    "kiro_crew.agent",
    "kiro_crew.port_resolution",
    "kiro_crew.platform.policy_distribution",
    "kiro_crew.member_memory_auth",
    "kiro_crew.agent_sdk.kas_mcp_sessions",
    "kiro_crew.acp.kas_mcp_lazy_launch",
)

#: Every agent's env file by the hash of its env, while one grant asks about its servers.
SIDECARS_READ: ContextVar[Optional[dict[str, list[dict[str, str]]]]] = ContextVar(
    "mcp_gateway_sidecars_read", default=None
)


def calls_in_flight() -> int:
    """5. A loopback HTTP call whose answer the front has not handed back yet."""
    return http_front.calls_in_flight()


def _expect_servers() -> None:
    """Note whether the gateway spawned this daemon before it knew the daemon's servers.

    The mark leaves the environment here, so no server inherits it."""
    _SERVERS_TO_COME.clear()
    if os.environ.pop(http_listener.SERVERS_LATER_ENV, None):
        _SERVERS_TO_COME.append(asyncio.get_running_loop().create_future())
        logger.info("gatewayd: the gateway sends the list of servers later; requests wait for it")


async def servers_known(*, warm_up: bool = False) -> bool:
    """Whether this daemon has its list of servers, waiting while it is still to come.

    Asked before a target is looked up and before the approvals are read for it, so no
    request is answered from an empty list and no server starts ahead of the list. False
    when the list did not come in time: the chat then runs the server itself. Only the
    first chat waits that long; every later one is answered at once, until the list comes
    after all. A *warm_up* decides nothing for the chats: it begins with the daemon, so its
    time is over first. A daemon that stops meanwhile leaves who waits to the next one.
    """
    if not _SERVERS_TO_COME:
        return True
    coming = _SERVERS_TO_COME[0]
    await asyncio.wait({coming}, timeout=_SERVERS_WAIT_SECS)
    if not coming.done():
        if warm_up:
            return False
        coming.set_result(False)
    return coming.result()


def servers_came() -> None:
    """This daemon's servers are in its environment now (``control._apply_replace_targets``)."""
    if _SERVERS_TO_COME:
        coming = _SERVERS_TO_COME.pop()
        if not coming.done():
            coming.set_result(True)


def _import_for_first_grant() -> None:
    for name in _FIRST_GRANT_IMPORTS:
        importlib.import_module(name)


async def start_front(
    handle: http_front.ServeVirtual,
    http_listen_fd: int,
    socket_path: Any,
    pool: Any,
    log: logging.Logger,
    resolver: Any = None,
) -> None:
    """Start Kiro Crew's own servers over loopback HTTP, so a session needs no stub.

    A listener that cannot start leaves every session on its stubs (the gateway's
    grant is refused), so it never stops the daemon. Only on the socket the gateway
    handed in (``http_listener``): one the daemon bound itself would be free again
    after its exit, for anyone to bind. A copy the front starts writes the record
    before the first heartbeat.
    """
    _expect_servers()  # before the first await: no connection is handled ahead of it

    from kiro_crew.mcp_gateway.connection_fabric import observed_retreat  # noqa: PLC0415

    def _shared_backend_up(register: dict[str, Any]) -> bool:
        # A connection asking for its own backend, or one a hazard retreat sends to
        # one, gets a backend started for it, so it is never already up.
        if register.get("poolable") is not True:
            return False
        key = PoolKey.from_register(register)
        return not observed_retreat(key) and pool.shared_backend_up(key)

    def _shared_backend_ready(register: dict[str, Any]) -> bool:
        # Asked of one that is up: whether its server has answered ``initialize``.
        backend = pool._backends.get(PoolKey.from_register(register).stable_hash())
        return backend is not None and backend._init_state == "ready"

    def _retreated(register: dict[str, Any]) -> bool:
        # Whether a hazard retreat is on record for the launch a pooled register names.
        if register.get("poolable") is not True:
            return False
        return bool(observed_retreat(PoolKey.from_register(register)))

    async def _attested(register: dict[str, Any]) -> bool:
        # Whether a server under one of Kiro Crew's own names is that server: the
        # running backend's answer (its launch was checked before its start), else the
        # same check on the target the daemon would start.
        from kiro_crew.mcp_gateway import gatewayd as facade  # noqa: PLC0415 -- it imports this

        key = PoolKey.from_register(register)
        backend = await pool.get(key)
        if backend is not None and backend.is_alive:
            return backend.control_plane is True
        target = await facade._resolve_target_off_loop(resolver, key)
        if target is None:
            return False
        command, args, env, work_dir = target
        return await asyncio.to_thread(
            facade._spawns_own_control_plane,
            key.server_name,
            command,
            list(args),
            env=env,
            work_dir=work_dir,
        )

    async def _startable(registers: Mapping[str, dict[str, Any]]) -> frozenset[str]:
        if not await servers_known():
            return frozenset()
        return await asyncio.to_thread(_with_a_target, resolver, registers)

    async def _serve(sock: socket.socket) -> None:
        await http_front_carry.open_sessions(http_front_carry.sessions_path(socket_path))
        await http_front.start(handle, sock, _shared_backend_up, _retreated, _attested, _startable)

    _AWAITS_LISTENER.clear()
    http_front._STATE.update(stopping=False, backend_ready=_shared_backend_ready)
    backend_record.set_target(backend_record.record_path(socket_path), pool)
    try:
        platform_compat.raise_nofile_soft_limit(65536)  # gatewayd's own: the front's cap
        handed = await asyncio.to_thread(http_listener.adopt_handed, http_listen_fd)
        if handed is None:
            log.info("no http MCP listener handed in; sessions keep their stubs")
        else:
            await _serve(handed)
            # Beside the rest of the start, so that no chat waits for it.
            asyncio.get_running_loop().run_in_executor(None, _import_for_first_grant)
            return
    except Exception:
        log.warning("http MCP endpoint did not start; sessions keep their stubs", exc_info=True)
    _AWAITS_LISTENER.append(_serve)


def _with_a_target(resolver: Any, registers: Mapping[str, dict[str, Any]]) -> frozenset[str]:
    """Those of *registers* whose shared backend a start would find a target for. BLOCKING.

    The resolver's own answer for each, approval included. Asked about one server, it reads
    every agent's env file (``launch._coherent_env_sidecars``), so these and the approvals are
    read once here, for all of them. The start itself reads them again.
    """
    from kiro_crew.mcp_gateway import gatewayd as facade  # noqa: PLC0415 -- it imports this

    kept = facade.pool_identity_env_keys()
    read: dict[str, list[dict[str, str]]] = {}
    for path in sorted(facade._env_sidecar_dir_for_config().glob("*.json")):
        if (env := facade._load_env_sidecar(path)) is not None:
            read.setdefault(hash_effective_env(env, identity_keys=kept), []).append(env)
    approvals = launch_approval.load_approvals()
    found = set()
    token = SIDECARS_READ.set(read)
    try:
        for name, register in registers.items():
            with contextlib.suppress(Exception):  # no answer is no target
                key = PoolKey.from_register(register)
                if facade._call_with_approval_snapshot(resolver, key, approvals) is not None:
                    found.add(name)
    finally:
        SIDECARS_READ.reset(token)
    return frozenset(found)


def front_missing() -> bool:
    """Whether this daemon runs no front and would start one on a listener sent to it."""
    return bool(_AWAITS_LISTENER)


async def take_listener(
    frame: dict[str, Any], peer_pid: int | None, owner_pid: int
) -> dict[str, Any]:
    """Start the front on the listener an ``http_listener`` frame brings (Windows).

    The hand-over at the spawn failed, and chats that hold the front's URL have no tools
    until some daemon accepts there. Taken from the owning gateway only, and checked as the
    one handed at the spawn is. A front that runs already is left as it is.
    """
    refused: dict[str, Any] = {"type": "http-refused", "reason": "not the owner"}
    if owner_pid <= 0 or peer_pid != owner_pid:
        return refused
    if _AWAITS_LISTENER:
        serve = _AWAITS_LISTENER.pop()
        try:
            data = base64.b64decode(str(frame.get("share") or ""), validate=True)
            sock = await asyncio.to_thread(http_listener.adopt_shared, data)
            if sock is None:
                raise OSError("no loopback listener")
            if http_front.stopping():
                sock.close()
                return {**refused, "reason": "stopping"}
            await serve(sock)
        except Exception:
            logger.warning("http MCP endpoint did not start on the listener sent", exc_info=True)
            _AWAITS_LISTENER.append(serve)
            return {**refused, "reason": "no listener"}
    if not http_front.http_port():
        return {**refused, "reason": "stopping"}
    return {"type": "http-listening", "port": http_front.http_port()}


async def drain_for_new_credential(pool: Any) -> tuple[int, int]:
    """Retire every pooled backend but Kiro Crew's own; ``(idle ended, in use draining)``.

    A backend started with the old credential keeps it, so it is replaced. Kiro Crew's own
    servers (``Backend.control_plane``, the launch check gatewayd made before the spawn,
    never the name) are given none and read none, and most waiting calls are theirs: an
    unanswered question or a long wait would be cut at the drain's deadline.
    """
    async with pool._lock:
        # As ``drain_all_to_bluegreen``: a spawn already running read the old credential,
        # so ``add`` discards it and it is started again.
        pool._drain_epoch += 1
    moved = await pool.drain_matching_to_bluegreen(lambda b: b.control_plane is not True)
    ended = len(await pool.reap_draining())
    return ended, max(0, moved - ended)


async def begin_stop() -> None:
    """The HTTP front takes no new work; its calls in flight drain with the stubs'."""
    _AWAITS_LISTENER.clear()
    with contextlib.suppress(Exception):
        await http_front.begin_stop()


async def stop() -> None:
    """Each HTTP call the drain left gets the ended session's error."""
    with contextlib.suppress(Exception):
        await http_front.stop()


def drop_record_target(pool: Any) -> None:
    """No later copy start asks for a record of *pool* (``backend_record.publish``)."""
    backend_record.set_target(None, pool)


async def finish_scope_stops(socket_path: Any, budget_secs: float) -> bool:
    """Run the copies' scope stops under one bound; whether a scope is still live.

    A scope still live after it stays on the record the next gatewayd reaps, so a
    clean stop leaves none unstopped and unrecorded.
    """
    left = await per_chat_copy.finish_scope_stops(budget_secs)
    if not left:
        return False
    with contextlib.suppress(OSError):
        # After run_gatewayd has awaited the record writer's end (``_retire_task``).
        await asyncio.to_thread(
            atomic_write, Path(f"{socket_path}.backends"), backend_record.render_units(left)
        )
    return True


def note_launch(backend: Any, per_chat: Any, argv: list[str], env_keys: list[str]) -> None:
    """Keep how *backend* was started: its chat's launch, and whether its browser is its own."""
    per_chat_copy.remember_launch(backend, per_chat)
    tab_tenancy_fabric.note_launch(backend, argv, env_keys)


def copy_env(per_chat: Any) -> dict[str, str]:
    """A per-chat copy's spawn environment: the chat engine's, never the daemon's."""
    return dict(per_chat_copy.copy_env(per_chat))


def copy_temp_refused(
    pool_key: Any,
    refused: Any,
    failure: Any,
    declared: dict,
    log: logging.Logger,
    scrub: Callable[[str], str],
) -> dict:
    """Log a per-chat copy's refused declared temp; return *declared* without temp keys.

    A per-chat copy keeps its engine's temp keys (its chat's scratch): no managed
    temp is added to a copy to stand in for them.
    """
    log.warning(
        "MCP gateway backend [%s]: ignoring spec-declared %s — %s; "
        "spawning with the %s temp instead",
        pool_key.server_name,
        format_declared_temp_refusals(refused, redactor=scrub),
        "; ".join(declared_temp_refusal_reasons(refused, failure, redactor=scrub)),
        "chat engine's",
    )
    return {k: v for k, v in declared.items() if k.upper() not in CANONICAL_TEMP_KEYS}


def refuse_copy_secrets(
    pool_key: Any, spawn_env: dict[str, str], target_unknown: type[Exception]
) -> set[str]:
    """A per-chat copy runs in the chat's sandbox: no secret is resolved into it.

    One whose environment names a vault secret does not start. Returns the
    resolved secret keys, always none.
    """
    secret_keys = per_chat_copy.secret_reference_names(spawn_env)
    if secret_keys:
        raise target_unknown(
            f"server {pool_key.server_name!r}: a per-chat copy is never given a "
            f"vault secret ({', '.join(secret_keys)})"
        )
    return set()
