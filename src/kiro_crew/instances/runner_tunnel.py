"""The forward to a runner chat's own Kiro Crew: a loopback port carried in process.

An ssh or SSM instance is reached through a child process that forwards a port. A
``runner`` instance has no host to dial: the chat's gateway runs in its lease on a
Kiro Crew Server runner, and the server carries byte streams to it
(:class:`kiro_crew.connected_servers.runner_crew.CrewChannel`). This tunnel listens on
the same loopback port the child would, so everything above it (the health probe,
recovery, the sign-in, the peer requests) works as for any other instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from kiro_crew.connected_servers.runner_crew import CrewChannel, LeaseAsleep, LeaseEnded
from kiro_crew.instances import ssh_tunnel_manager_child as child
from kiro_crew.instances.constants import RUNNER_ASLEEP_CODE, RUNNER_ENDED_CODE

logger = logging.getLogger("kiro_crew.instances.ssh_tunnel_manager")


class RunnerTunnel(child._SshTunnel):
    """One runner chat's forward. Its "child" is the channel and the local listener."""

    def __init__(self, *args: Any, runner_lease: str, **kwargs: Any) -> None:
        super().__init__(*args, transport="runner", **kwargs)
        self._runner_lease = runner_lease
        self._channel: CrewChannel | None = None
        self._server: asyncio.base_events.Server | None = None
        self._carried: set[asyncio.Task[Any]] = set()

    async def start(self) -> bool:
        if self.status.state == child.TunnelState.CONNECTED:
            return True
        self._stopping = False
        self.status.state = child.TunnelState.CONNECTING
        self.status.error = self.status.error_code = ""
        logger.info("Opening runner tunnel for %s on port %d", self._id, self._local_port)
        try:
            await asyncio.wait_for(self._open(), self._connect_timeout)
        except asyncio.TimeoutError:
            return await self._fail("the runner did not answer in time")
        except LeaseEnded as exc:
            return await self._fail(str(exc), RUNNER_ENDED_CODE)
        except LeaseAsleep as exc:
            return await self._fail(str(exc), RUNNER_ASLEEP_CODE)
        except OSError as exc:
            return await self._fail(str(exc) or type(exc).__name__)
        self.status.state = child.TunnelState.CONNECTED
        self.status.connected_at = time.time()
        self._monitor_task = asyncio.create_task(self._monitor())
        if child._PROBE_INTERVAL > 0:
            self._probe_task = asyncio.create_task(self._probe_loop())
        logger.info("Tunnel connected for %s on 127.0.0.1:%d", self._id, self._local_port)
        return True

    async def _open(self) -> None:
        self._channel = CrewChannel(self._runner_lease)
        await self._channel.open()
        self._server = await asyncio.start_server(self._carry, child._LOOPBACK, self._local_port)
        if not await self._forward_alive():
            raise ConnectionError(self._channel.reason or "the chat's Kiro Crew does not answer")

    async def _fail(self, error: str, code: str = "") -> bool:
        await self._terminate()
        self.status.state = child.TunnelState.ERROR
        self.status.error, self.status.error_code = error, code
        return False

    async def _carry(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if self._channel is None or task is None:
            writer.close()
            return
        self._carried.add(task)
        try:
            await self._channel.carry(reader, writer)
        finally:
            self._carried.discard(task)

    async def mint(self, query: dict[str, str]) -> str:
        """A sign-in to the chat's gateway, as its owner. Raises ``ConnectionError``."""
        if self._channel is None:
            raise ConnectionError("the runner is not connected")
        return await self._channel.token(query)

    async def _monitor(self) -> None:
        channel = self._channel
        if channel is None:
            return
        await channel.closed.wait()
        if self._stopping:
            return
        await self._terminate()
        self.status.state = child.TunnelState.ERROR
        self.status.error = channel.reason or "the runner's channel closed"
        logger.warning("Tunnel for %s ended: %s", self._id, self.status.error)
        if self._on_exit is not None:
            with contextlib.suppress(Exception):
                self._on_exit(self._id)

    async def _terminate(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        channel, self._channel = self._channel, None
        if channel is not None:
            await channel.close()
        for task in list(self._carried):
            task.cancel()
        await asyncio.gather(*self._carried, return_exceptions=True)

    @property
    def pid(self) -> int | None:
        """None: there is no process for a later gateway to reclaim."""
        return None


__all__ = ["RunnerTunnel"]
