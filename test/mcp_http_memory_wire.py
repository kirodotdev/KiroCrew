"""An in-memory wire for ``http_front``'s socketpair: the test, not the OS, decides what is buffered.

``_VirtualSession.open`` joins the front to the daemon's ``serve`` with
``socket.socketpair()`` and ``asyncio.open_connection``. What a real pair buffers
(kernel send and receive buffers, the proactor's in-flight send on Windows, a
selector loop's partial write) differs by platform, and with it the moment a drain
parks. Here each end is a transport with NO kernel buffer: a byte written waits in
the writer's own buffer until the peer's reader takes it, and the reader takes it
until its own buffer is past twice its limit, where the stdlib protocol pauses it.
So "serve stopped reading" and "a drain is parked" are the same on every platform
and every loop. The stdlib ``StreamReader``, ``StreamWriter`` and
``StreamReaderProtocol`` are real; so are the front's pump, relay, close and bound.

``rst_drops_unread`` models a TCP reset: closing an end that has unread bytes
from its peer drops what it wrote and the peer has not taken yet.
"""

from __future__ import annotations

import asyncio
import socket
import types
from typing import Any, Optional

#: Bytes handed to the peer's reader at a time, so a paused reader stops the flow at once.
_CHUNK = 1024


class _Sock:
    """The stand-in for one end of ``socketpair()``: ``open`` hands it to ``open_connection``."""

    def __init__(self, end: "_End") -> None:
        self.end = end

    def close(self) -> None:
        self.end.close()


class _End(asyncio.Transport):
    def __init__(self, loop: asyncio.AbstractEventLoop, rst_drops_unread: bool) -> None:
        super().__init__()
        self._loop = loop
        self._rst = rst_drops_unread
        self.peer: Optional["_End"] = None
        self._protocol: Any = None
        self._out = bytearray()  # written, not yet taken by the peer's reader
        self._low, self._high = 16 * 1024, 64 * 1024
        self._writing_paused = False
        self._reading_paused = False
        self._closing = False
        self._eof = False
        self._lost = False
        self._scheduled = False
        self._sock: Any = object()  # None once the end is gone, as a closed transport's

    # -- the transport interface the stdlib streams call ------------------------------
    def set_protocol(self, protocol: Any) -> None:
        self._protocol = protocol

    def get_protocol(self) -> Any:
        return self._protocol

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default

    def is_closing(self) -> bool:
        return self._closing

    def get_write_buffer_size(self) -> int:
        return len(self._out)

    def get_write_buffer_limits(self) -> tuple[int, int]:
        return self._low, self._high

    def set_write_buffer_limits(
        self, high: Optional[int] = None, low: Optional[int] = None
    ) -> None:
        high = 64 * 1024 if high is None else high
        self._high, self._low = high, (high // 4 if low is None else low)

    def can_write_eof(self) -> bool:
        return True

    def pause_reading(self) -> None:
        self._reading_paused = True

    def resume_reading(self) -> None:
        self._reading_paused = False
        if self.peer is not None:
            self.peer._schedule()

    def is_reading(self) -> bool:
        return not self._reading_paused and not self._closing

    def write(self, data: Any) -> None:
        if self._eof:
            raise RuntimeError("Cannot call write() after write_eof()")  # as the stdlib's
        if self._lost or self._closing or not data:
            return
        peer = self.peer
        if peer is None or peer._lost:
            # The peer closed: the first write after it is reset, the rest are dropped.
            self._lose(ConnectionResetError("the peer closed"))
            return
        self._out += data
        if len(self._out) > self._high and not self._writing_paused:
            self._writing_paused = True
            self._protocol.pause_writing()
        self._schedule()

    def write_eof(self) -> None:
        if not self._lost and not self._eof:
            self._eof = True
            self._schedule()

    def close(self) -> None:
        if self._lost or self._closing:
            return
        self._closing = True
        peer = self.peer
        if self._rst and peer is not None and peer._out:
            # Unread bytes from the peer at close: a reset, which drops what this end wrote.
            self._out.clear()
        self._schedule()

    def abort(self) -> None:
        self._out.clear()
        self._lose(None)
        peer = self.peer
        if peer is not None:
            peer._lose(ConnectionResetError("the peer aborted"))  # an RST, not an EOF

    # -- delivery ----------------------------------------------------------------------
    def _schedule(self) -> None:
        if not self._scheduled and not self._lost:
            self._scheduled = True
            self._loop.call_soon(self._deliver)

    def _deliver(self) -> None:
        self._scheduled = False
        peer = self.peer
        if self._lost or peer is None:
            return
        if peer._lost and self._out:
            self._lose(ConnectionResetError("the peer closed"))
            return
        while self._out and not peer._reading_paused and not peer._lost:
            chunk = bytes(self._out[:_CHUNK])
            del self._out[:_CHUNK]
            peer._protocol.data_received(chunk)
        if self._writing_paused and len(self._out) <= self._low:
            self._writing_paused = False
            self._protocol.resume_writing()
        if not self._out and (self._eof or self._closing) and not peer._lost:
            if not getattr(peer, "_eof_seen", False):
                peer._eof_seen = True  # type: ignore[attr-defined]
                peer._protocol.eof_received()
            if self._closing:
                self._lose(None)

    def _lose(self, exc: Optional[BaseException]) -> None:
        if self._lost:
            return
        self._lost = True
        self._closing = True
        self._sock = None
        self._out.clear()
        self._loop.call_soon(self._protocol.connection_lost, exc)


def install(monkeypatch: Any, http_front: Any, *, rst_drops_unread: bool = False) -> None:
    """Make ``http_front`` open its socketpair and connections on the in-memory wire."""
    loop = asyncio.get_running_loop()

    def socketpair() -> tuple[_Sock, _Sock]:
        mine, theirs = _End(loop, rst_drops_unread), _End(loop, rst_drops_unread)
        mine.peer, theirs.peer = theirs, mine
        return _Sock(mine), _Sock(theirs)

    async def open_connection(
        sock: _Sock, limit: int = 2**16, **_: Any
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader = asyncio.StreamReader(limit=limit, loop=loop)
        protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
        end = sock.end
        end.set_protocol(protocol)
        protocol.connection_made(end)
        return reader, asyncio.StreamWriter(end, protocol, reader, loop)

    class _Asyncio:
        """``asyncio`` for ``http_front`` alone, with ``open_connection`` on the wire."""

        def __getattr__(self, name: str) -> Any:
            return getattr(asyncio, name)

    wired = _Asyncio()
    wired.open_connection = open_connection  # type: ignore[attr-defined]
    monkeypatch.setattr(
        http_front, "socket", types.SimpleNamespace(socketpair=socketpair, socket=socket.socket)
    )
    monkeypatch.setattr(http_front, "asyncio", wired)
