"""Where the loopback MCP front takes its connections from: the gateway's listener.

On Linux and macOS the daemon's event loop accepts on it. On Windows a thread does, and
hands each connection to the loop. There every process that was handed the listener holds
the same kernel object, and Windows ties a socket to the first completion port that uses
it for good. asyncio's loop accepts through one, so the first gatewayd's loop would tie
the listener to itself and no later gatewayd could accept on it. The thread only waits
with ``select`` and accepts; the connections are new sockets, which the loop may own.

:func:`site` answers the ``aiohttp`` site for either, so the front starts and stops both
the same way (``http_front.start``, ``http_front_stop``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import select
import socket
import threading
from typing import Any

from aiohttp import web

from kiro_crew.mcp_gateway import http_listener
from kiro_crew.platform_compat_native import IS_WINDOWS

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

#: The pause after an accept the system refused for want of resources, asyncio's own.
_RETRY_SECS = 1.0


def site(runner: Any, sock: socket.socket) -> web.BaseSite:
    """The site that serves *runner* on *sock*, a handed copy of the gateway's listener."""
    if IS_WINDOWS:
        return ThreadSite(runner, sock)
    # Its start calls listen() again on the gateway's socket, at the depth named here.
    return web.SockSite(runner, sock, backlog=http_listener.BACKLOG)


class ThreadSite(web.SockSite):
    """A site whose connections a thread accepts (:class:`_Acceptor`)."""

    __slots__ = ()

    async def start(self) -> None:
        await web.BaseSite.start(self)
        self._server: Any = _Acceptor(self._sock, self._runner.server)


class _Acceptor:
    """Accepts on *sock* in a thread and serves each connection on the running loop.

    Stands for the ``asyncio.Server`` a site holds: :meth:`close` ends it, and
    :attr:`sockets` is what it listens on.
    """

    def __init__(self, sock: socket.socket, protocol: Any) -> None:
        self._sock, self._protocol = sock, protocol
        self._loop = asyncio.get_running_loop()
        self._serving: set[asyncio.Task[None]] = set()
        # ``select`` returned for one daemon while another took the connection must not
        # leave this one waiting in accept.
        sock.setblocking(False)
        self._wake, self._woken = socket.socketpair()
        self._thread = threading.Thread(target=self._run, name="mc-mcp-accept", daemon=True)
        self._thread.start()

    @property
    def sockets(self) -> tuple[socket.socket, ...]:
        return () if self._sock.fileno() < 0 else (self._sock,)

    def close(self) -> None:
        """Stop accepting. What waits on the listener stays there for the next front."""
        if self._sock.fileno() < 0:
            return
        self._wake.close()  # the thread's end of the pair turns readable
        self._thread.join()
        self._woken.close()
        self._sock.close()

    def _run(self) -> None:
        while True:
            ready = select.select([self._sock, self._woken], [], [])[0]
            if self._woken in ready:
                return
            try:
                conn, _peer = self._sock.accept()
            except (BlockingIOError, ConnectionError):
                continue  # another daemon took it, or its client left first
            except OSError:
                logger.warning("http MCP front: a connection was not accepted", exc_info=True)
                if select.select([self._woken], [], [], _RETRY_SECS)[0]:
                    return
                continue
            conn.setblocking(False)
            try:
                self._loop.call_soon_threadsafe(self._take, conn)
            except RuntimeError:  # the loop is closed
                conn.close()
                return

    def _take(self, conn: socket.socket) -> None:
        task = self._loop.create_task(self._serve(conn))
        self._serving.add(task)
        task.add_done_callback(self._serving.discard)

    async def _serve(self, conn: socket.socket) -> None:
        with contextlib.suppress(OSError):  # its client left first
            await self._loop.connect_accepted_socket(self._protocol, conn)
            return
        conn.close()
