"""The runtime fabric's half of :mod:`kiro_crew.mcp_gateway.gatewayd`.

The loopback HTTP MCP front's start, drain and stop, and the per-chat copies'
scope stops at a clean shutdown. Loaded only with the runtime fabric on;
``gatewayd`` reads the switch and keeps main's lines when it is off.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from kiro_crew.mcp_gateway import backend_record, http_front, http_listener, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey

logger = logging.getLogger("kiro_crew.mcp_gateway.gatewayd")


def calls_in_flight() -> int:
    """5. A loopback HTTP call whose answer the front has not handed back yet."""
    return http_front.calls_in_flight()


async def start_front(
    handle: Callable[..., Awaitable[None]], http_listen_fd: int, socket_path: Any, pool: Any
) -> None:
    """Start Kiro Crew's own servers over loopback HTTP, so a session needs no stub.

    A listener that cannot start leaves every session on its stubs (the gateway's
    grant is refused), so it never stops the daemon. Only on the socket the gateway
    handed in (``http_listener``): one the daemon bound itself would be free again
    after its exit, for anyone to bind. A copy the front starts writes the record
    before the first heartbeat.
    """

    # Through the facade: only ``gatewayd`` imports the daemon's owner modules.
    from kiro_crew.mcp_gateway.gatewayd import observed_retreat  # noqa: PLC0415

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

    backend_record.set_target(backend_record.record_path(socket_path), pool)
    try:
        handed = http_listener.adopt_handed(http_listen_fd)
        if handed is None:
            logger.info("no http MCP listener handed in; sessions keep their stubs")
        else:
            await http_front.start(handle, handed, _shared_backend_up, _retreated)
    except Exception:
        logger.warning("http MCP endpoint did not start; sessions keep their stubs", exc_info=True)


async def begin_stop() -> None:
    """The HTTP front takes no new work; its calls in flight drain with the stubs'."""
    with contextlib.suppress(Exception):
        await http_front.begin_stop()


async def stop() -> None:
    """Each HTTP call the drain left gets the ended session's error."""
    with contextlib.suppress(Exception):
        await http_front.stop()


def drop_record_target(pool: Any) -> None:
    """The heartbeat no longer writes the record for *pool*."""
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
        await asyncio.to_thread(
            backend_record.write, Path(f"{socket_path}.backends"), backend_record.render_units(left)
        )
    return True
