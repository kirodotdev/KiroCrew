"""A daemon that hangs up while a subscribe is still being written leaves no unread failure.

The holder ends its connection on a lost-backend answer and fails every pending
request, a subscribe whose frame is still parked in ``drain()`` included. When the
daemon then hangs up and that drain raises, the failure the holder set must have been
read, or asyncio reports it as never retrieved once the reply is collected. The daemon
is an in-process Unix socket server that stops reading, answers the holder's ping with
a lost-backend error, and hangs up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from resource_holder_helpers import URI, _bare_holder, _GapListener
from unread_future_helpers import unread_failures

from kiro_crew import platform_compat as pc
from kiro_crew.mcp_gateway.resource_holder import _Connection
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(pc.IS_WINDOWS, reason="the daemon double is a Unix socket server"),
]

#: How much the test daemon buffers before its transport stops reading the socket.
_DAEMON_READ_LIMIT = 4096


@pytest.mark.asyncio
async def test_a_daemon_that_hangs_up_while_a_subscribe_drains_leaves_no_unread_failure(
    short_sock_dir: Path,
) -> None:
    """A lost-backend answer ends the connection while a subscribe is still being written.

    The daemon has stopped reading, so the subscribe parks in ``drain()``. It answers
    the holder's ping with a lost-backend error, which ends the connection and fails
    every pending request, the subscribe's included. It then hangs up, and the drain
    raises. The failure the holder set on the subscribe's reply must have been read,
    or asyncio reports it as never retrieved once the reply is collected.
    """
    read_ping, answer_ping, hang_up = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def daemon(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        ping = json.loads(await reader.readline())
        read_ping.set()
        await await_until(answer_ping, what="the test to let the daemon answer the ping")
        lost = {"code": -32000, "message": "backend gone: exited"}
        writer.write(
            (json.dumps({"jsonrpc": "2.0", "id": ping["id"], "error": lost}) + "\n").encode()
        )
        await writer.drain()
        await await_until(hang_up, what="the test to let the daemon hang up")
        writer.close()

    async def subscribe_while_the_daemon_hangs_up(socket_path: Path, unread: Any) -> None:
        # Its own frame, so nothing still names the connection once it returns: the
        # stream reader keeps the hang-up's error, and through it the reply.
        reader, writer = await asyncio.open_unix_connection(str(socket_path))
        conn = _Connection(reader, writer)
        holder = _bare_holder(_GapListener())
        holder._conn = conn
        holder._live.set()
        pump = asyncio.create_task(holder._pump(conn))
        try:
            sock = writer.get_extra_info("socket")
            kernel = sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) + sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_RCVBUF
            )
            _, high_water = writer.transport.get_write_buffer_limits()
            # Past every buffer between the holder and the daemon, so the frame parks.
            big_uri = URI + "x" * (4 * (kernel + high_water + _DAEMON_READ_LIMIT))
            ping = asyncio.ensure_future(holder._probe_backend(conn))
            await await_until(read_ping, what="the daemon to read the ping")
            before = set(conn.pending)
            subscribe = asyncio.ensure_future(holder.subscribe(big_uri))
            await async_wait_until(
                lambda: writer.transport.get_write_buffer_size() > high_water,
                describe=lambda: f"{writer.transport.get_write_buffer_size()} bytes buffered",
            )
            unread.watch(next(f for rid, f in conn.pending.items() if rid not in before))
            answer_ping.set()
            with pytest.raises(ConnectionError, match="lost-backend"):
                await await_until(ping, what="the ping to end on the lost-backend answer")
            assert not subscribe.done(), "the subscribe left its drain before the daemon hung up"
            hang_up.set()
            with pytest.raises(OSError, match="[Bb]roken pipe|[Cc]onnection reset"):
                await await_until(subscribe, what="the subscribe the daemon hung up on")
        finally:
            answer_ping.set()
            hang_up.set()
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            await await_until(
                asyncio.gather(pump, return_exceptions=True), what="the holder pump to finish"
            )

    socket_path = short_sock_dir / "hang-up-mid-write.sock"
    server = await asyncio.start_unix_server(
        daemon, path=str(socket_path), limit=_DAEMON_READ_LIMIT
    )
    try:
        with unread_failures() as unread:
            await subscribe_while_the_daemon_hangs_up(socket_path, unread)
            assert unread.collect() == []
    finally:
        server.close()
        await server.wait_closed()
