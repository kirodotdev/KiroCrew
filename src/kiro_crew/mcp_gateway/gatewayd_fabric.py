"""The runtime fabric's half of :mod:`kiro_crew.mcp_gateway.gatewayd`.

The loopback HTTP MCP front's start, drain and stop, and the per-chat copies'
scope stops at a clean shutdown. Loaded only with the runtime fabric on;
``gatewayd`` reads the switch and keeps main's lines when it is off.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.mcp_gateway import backend_record, http_front, http_listener, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.stub_connect_fabric import CONNECT_METHODS
from kiro_crew.sandbox import (
    CANONICAL_TEMP_KEYS,
    declared_temp_refusal_reasons,
    format_declared_temp_refusals,
)


def calls_in_flight() -> int:
    """5. A loopback HTTP call whose answer the front has not handed back yet."""
    return http_front.calls_in_flight()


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

    from kiro_crew.mcp_gateway.connection_fabric import observed_retreat  # noqa: PLC0415

    def _shared_backend_up(register: dict[str, Any]) -> bool:
        # A connection asking for its own backend, or one a hazard retreat sends to
        # one, gets a backend started for it, so it is never already up.
        if register.get("poolable") is not True:
            return False
        key = PoolKey.from_register(register)
        return not observed_retreat(key) and pool.shared_backend_up(key)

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

    http_front._STATE["stopping"] = False
    backend_record.set_target(backend_record.record_path(socket_path), pool)
    try:
        platform_compat.raise_nofile_soft_limit(65536)  # gatewayd's own: the front's cap
        handed = http_listener.adopt_handed(http_listen_fd)
        if handed is None:
            log.info("no http MCP listener handed in; sessions keep their stubs")
        else:
            await http_front.start(handle, handed, _shared_backend_up, _retreated, _attested)
    except Exception:
        log.warning("http MCP endpoint did not start; sessions keep their stubs", exc_info=True)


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
    with contextlib.suppress(Exception):
        await http_front.begin_stop()


def leaves_to_next_daemon(method: Any) -> bool:
    """Whether this daemon is stopping and *method* is one an engine's connect sends.

    Such a request is left unanswered: its connection then closes, and the stub sends it
    again to the next daemon (``stub_connect_fabric``). An error would end the connect,
    and the engine never starts that server again for the session.
    """
    return http_front.stopping() and method in CONNECT_METHODS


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
