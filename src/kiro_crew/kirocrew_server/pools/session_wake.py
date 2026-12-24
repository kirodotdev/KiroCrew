"""Bringing a suspended chat's sandbox back for a message sent to it.

A chat left open on someone's computer stays attached to its lease while the
lease's cloud sandbox is suspended (:mod:`.suspend`), and nothing on that computer
asks for the lease again: its next message is all the server hears. So the session
channel (:mod:`.session_channel`) keeps that message and has this resume the lease
and wait for the runner's session host. The wait runs beside the client's socket,
which goes on answering pings.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Coroutine

from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_PARKED,
    RunnerLease,
)

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.store import Member

logger = logging.getLogger(__name__)

#: How long a message waits for its chat's sandbox.
WAKE_WAIT_SECONDS = 300.0
RECHECK_SECONDS = 0.5
_SLOW_MESSAGE = "This chat's sandbox is taking long to come back. Send the message again."
_GONE_MESSAGE = "This chat's sandbox could not be brought back."


class Wakes:
    """The suspended leases being brought back for a client; the session channel owns it."""

    def __init__(self, ctx: ServerContext, leases: Any) -> None:
        self.ctx = ctx
        self.leases = leases
        self._tasks: set[asyncio.Task[None]] = set()

    def asleep(self, lease_id: str) -> bool:
        """Whether the lease's sandbox is suspended, or on its way there or back."""
        return self.leases.suspender.held_back(lease_id) is not None

    def start(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def bring_back(
        self,
        lease: RunnerLease,
        member: Member,
        host_there: Callable[[], bool],
        wanted: Callable[[], bool],
    ) -> str:
        """Resume ``lease`` and wait for its host; why it did not come back, or ``""``."""
        from kiro_crew.kirocrew_server.pools.leases import LeaseError

        try:
            await self.leases.resume(lease, member)
            return await self._wait_back(lease, host_there, wanted)
        except LeaseError as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 -- the client is told, and may ask again
            logger.warning("lease %s: its sandbox was not resumed", lease.id, exc_info=True)
            return _GONE_MESSAGE

    async def _wait_back(
        self, lease: RunnerLease, host_there: Callable[[], bool], wanted: Callable[[], bool]
    ) -> str:
        store = self.ctx.store
        deadline = time.monotonic() + WAKE_WAIT_SECONDS
        while time.monotonic() < deadline and wanted():
            current = await store.call(store.runner_lease, lease.id)
            if current is None or not current.live or current.state == LEASE_PARKED:
                return (current.detail if current is not None else "") or _GONE_MESSAGE
            if current.state in (LEASE_ACTIVE, LEASE_HELD) and host_there():
                return ""
            await asyncio.sleep(RECHECK_SECONDS)
        return _SLOW_MESSAGE


__all__ = ["RECHECK_SECONDS", "WAKE_WAIT_SECONDS", "Wakes"]
