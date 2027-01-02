"""The handed listener where the kernel will not say whether a socket listens.

macOS defines ``SO_ACCEPTCONN`` but refuses it with ENOPROTOOPT, so
``http_listener.adopt_handed`` cannot read the listen state there. It keeps its other
checks (an IPv4 TCP socket bound to ``127.0.0.1``) and leaves the rest to the front's
own start. These run on any host with that refusal planted in the module.
"""

from __future__ import annotations

import asyncio
import errno
import socket
import sys
import types

import pytest
from mcp_http_front_helpers import release

from kiro_crew.mcp_gateway import http_front, http_listener
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.skipif(
    not http_listener.SUPPORTED, reason="the listener handoff is Linux/macOS only"
)


class _Unanswered(socket.socket):
    def getsockopt(self, level, option, *args):  # type: ignore[override]
        if level == socket.SOL_SOCKET and option == socket.SO_ACCEPTCONN:
            raise OSError(errno.ENOPROTOOPT, "Protocol not available")
        return super().getsockopt(level, option, *args)


@pytest.fixture(autouse=True)
def _listen_state_unanswered(_floor_monkeypatch: pytest.MonkeyPatch):
    module = types.SimpleNamespace(
        **{name: getattr(socket, name) for name in dir(socket) if not name.startswith("__")}
    )
    module.socket = _Unanswered
    _floor_monkeypatch.setattr(http_listener, "socket", module)
    yield
    release()


async def _serve(_reader, _writer, _identity) -> None:  # no grant is ever made here
    raise AssertionError("no session is opened in these cases")


def test_another_refusal_still_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broken(socket.socket):
        def getsockopt(self, level, option, *args):  # type: ignore[override]
            raise OSError(errno.EBADF, "Bad file descriptor")

    module = types.SimpleNamespace(**vars(http_listener.socket))
    module.socket = _Broken
    monkeypatch.setattr(http_listener, "socket", module)
    good = http_listener.bind_listener()
    try:
        assert http_listener.adopt_handed(good.dup().detach()) is None
    finally:
        good.close()


@pytest.mark.asyncio
async def test_a_listening_loopback_socket_is_adopted_and_serves_a_connection_queued_before() -> (
    None
):
    good = http_listener.bind_listener()
    port = good.getsockname()[1]
    # Connected before the daemon adopts the socket: it waits in the kernel's backlog.
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    taken = http_listener.adopt_handed(good.dup().detach())
    try:
        assert taken is not None and taken.getsockname() == good.getsockname()
        assert not taken.get_inheritable()
        assert await http_front.start(_serve, taken) == port
        http_front._STATE["regrant_done"] = True  # as the gateway ends the window
        writer.write(
            f"POST /mcp/x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        status = await finished(reader.readline(), "the front's status line")
        assert status.startswith(b"HTTP/1.1 401"), status
    finally:
        writer.close()
        await http_front.stop()
        http_front._GRANTS.clear()
        good.close()


@pytest.mark.asyncio
async def test_a_bound_socket_that_is_not_listening_is_adopted_and_the_front_listens_on_it() -> (
    None
):
    """With no answer from the kernel this one passes the checks; the front's start then
    calls ``listen()`` on it (asyncio ``Server._start_serving``), on the port the gateway
    bound and handed. A kernel that answers refuses it, as before."""
    unlistened = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    unlistened.bind(("127.0.0.1", 0))
    port = unlistened.getsockname()[1]
    taken = http_listener.adopt_handed(unlistened.dup().detach())
    try:
        assert taken is not None
        assert await http_front.start(_serve, taken) == port
        assert http_front.http_port() == port
    finally:
        await http_front.stop()
        http_front._GRANTS.clear()
        unlistened.close()


@pytest.mark.skipif(
    sys.platform == "win32", reason="the kernel answers there, and the front does not listen again"
)
@pytest.mark.asyncio
async def test_a_connected_socket_is_adopted_but_no_front_serves_on_it() -> None:
    server = socket.create_server(("127.0.0.1", 0))
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.setblocking(False)
    await finished(
        asyncio.get_running_loop().sock_connect(client, server.getsockname()), "the connect"
    )
    peer, _ = server.accept()
    taken = http_listener.adopt_handed(client.dup().detach())
    try:
        assert taken is not None
        # The front's start cannot listen on a connected socket, so it raises, which
        # gatewayd catches (``run_gatewayd``: "http MCP endpoint did not start"), and
        # sessions keep their stubs.
        with pytest.raises(OSError):
            await http_front.start(_serve, taken)
        assert http_front.http_port() == 0
    finally:
        if taken is not None:
            taken.close()
        for s in (peer, client, server):
            s.close()


def test_a_udp_socket_is_not_adopted() -> None:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    try:
        assert http_listener.adopt_handed(udp.dup().detach()) is None
    finally:
        udp.close()


def test_a_tcp_socket_not_bound_to_loopback_is_not_adopted() -> None:
    # Never bound, so its address is the wildcard: a listen() on it binds every
    # interface. The check reads only that address, which is the one a socket bound
    # to every interface has, so the test needs no such bind of its own.
    wide = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":  # there an unbound socket names no address at all
            assert wide.getsockname()[0] == "0.0.0.0"  # the address the check refuses
        assert http_listener.adopt_handed(wide.dup().detach()) is None
    finally:
        wide.close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Python has no AF_UNIX on Windows")
def test_a_unix_socket_is_not_adopted() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert http_listener.adopt_handed(left.dup().detach()) is None
    finally:
        left.close()
        right.close()
