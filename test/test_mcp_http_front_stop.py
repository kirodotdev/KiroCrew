"""A clean gatewayd stop is not held by the loopback front's open event streams.

A GET event stream waited out its whole
keepalive interval after its session closed, so ``runner.cleanup()`` in
``http_front.stop()`` held a clean stop for up to 15 s, and the stub socket, closed
only after it, kept registering stubs on a daemon that was stopping.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front, http_per_chat
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "c" * 64
#: A keepalive no test may wait out: a stream that ends inside a test's bound
#: ended because its session closed, never because a keepalive tick came.
_NEVER = 3600.0

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]


@pytest.fixture(autouse=True)
def _held_listeners():
    yield
    release()


def _grant_frame() -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-token-stop",
        "caller": {"session_key": "dashboard:chat-stop", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }


async def _fake_daemon(reader, writer, identity) -> None:
    """The stub handler's answers: registered, ready, then one reply per request."""
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    json.loads(await reader.readline())
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}).encode())
            writer.write(b"\n")
            await writer.drain()


@pytest_asyncio.fixture
async def front(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", _NEVER)  # flake-ok: never waited out
    port = await start_front(_fake_daemon)
    try:
        yield port
    finally:
        await http_front.stop()


async def _open_stream(http: aiohttp.ClientSession, port: int) -> tuple[str, Any]:
    """Grant, initialize, and open the session's GET stream; ``(session id, response)``."""
    assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
        "http-granted"
    )
    url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
    auth = {"Authorization": f"Bearer {TOKEN}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with http.post(url, json=init, headers=auth) as resp:
        assert resp.status == 200
        sid = resp.headers["Mcp-Session-Id"]
    # Headers back means the handler is past ``prepare`` and in its event loop.
    events = await finished(
        http.get(url, headers={**auth, "Mcp-Session-Id": sid}), "the GET stream's headers"
    )
    assert events.status == 200
    return sid, events


def _session(sid: str) -> Any:
    (grant,) = http_front._GRANTS.values()
    return grant.sessions[sid]


@pytest.mark.asyncio
async def test_a_stop_with_an_open_event_stream_returns_at_once(front):
    async with aiohttp.ClientSession() as http:
        _sid, events = await _open_stream(http, front)
        # Bounded far below the keepalive, so a stop that waits out the interval fails here.
        await finished(http_front.stop(), "http_front.stop()")
        assert await finished(events.content.read(), "the stream's end") == b""
        events.release()


@pytest.mark.asyncio
async def test_a_closed_session_ends_its_stream_at_once_whatever_closed_it(front):
    async with aiohttp.ClientSession() as http:
        _sid, events = await _open_stream(http, front)
        # The grant's revoke (as the gateway sends at a session's end) closes it.
        http_front.apply_revoke(
            {"type": "http_revoke", "stub_session_token": "stub-token-stop"},
            os.getpid(),
            os.getpid(),
        )
        assert not http_front._GRANTS
        body = await finished(events.content.read(), "the stream's end")
        assert body == b""
        events.release()


@pytest.mark.asyncio
async def test_an_event_queued_in_the_same_tick_as_the_close_is_delivered_then_the_stream_ends(
    front,
):
    async with aiohttp.ClientSession() as http:
        sid, events = await _open_stream(http, front)
        session = _session(sid)
        # No await between them: the handler is woken by the event and by the close
        # together, and the event is still written, as before the wake existed.
        session.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
        session.close()
        body = await finished(events.content.read(), "the stream's end")
        assert body == (
            b'event: message\ndata: {"jsonrpc": "2.0", "method": "notifications/message"}\n\n'
        )
        events.release()


@pytest.mark.asyncio
async def test_a_per_chat_session_close_wakes_its_stream_wait(monkeypatch):
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", _NEVER)  # flake-ok: never waited out
    # A closing session tells its copy, which refuses and cancels what it owned.
    copy = type("Copy", (), {"server": "puppeteer", "sessions": {}})()
    copy.session_closed = lambda session: None
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    waiting = asyncio.ensure_future(http_front._next_event(session))
    await async_wait_until(lambda: bool(session.ended._waiters))
    session.close()
    assert await finished(waiting, "the per-chat session's stream wait") is None


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="gatewayd's socket is unix-only here")
async def test_once_the_stop_begins_the_stub_socket_refuses_a_new_connection(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sock = short_sock_dir / "gw.sock"
    seen: dict[str, Any] = {}

    async def _probing_stop() -> None:
        # gatewayd awaits the front's stop after the Phase 1 drain, so this runs well
        # after the stop began; ``server.close()`` came before ``begin_stop()``, and
        # a stub connecting now must be refused, not admitted to a stopping daemon.
        try:
            _reader, writer = await finished(transport.connect(sock), "the probe's connect")
        except (ConnectionRefusedError, FileNotFoundError) as exc:
            seen["refused"] = type(exc).__name__
            return
        seen["accepted"] = True
        writer.close()

    monkeypatch.setattr(http_front, "stop", _probing_stop)
    stop_event = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            sock, max_backends=1, idle_timeout_secs=60, stop_event=stop_event
        )  # flake-ok: the idle sweep never fires
    )

    async def _bound() -> bool:
        assert not daemon.done(), "gatewayd exited before binding"
        return await asyncio.to_thread(transport.endpoint_exists, sock)

    await async_wait_until(_bound)
    stop_event.set()
    await finished(daemon, "gatewayd's clean stop")
    assert "refused" in seen, seen


@pytest.mark.asyncio
async def test_a_keepalive_tick_never_takes_an_event_from_the_queue(monkeypatch):
    # Every wait ends at its keepalive tick at once; a tick that left its queue wait
    # pending would have that wait take a later event and drop it.
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", 0)
    session = type("S", (), {})()
    session.events = asyncio.Queue()
    session.ended = asyncio.Event()
    for _ in range(3):
        assert await finished(http_front._next_event(session), "an idle tick") is None
    sent = [{"n": i} for i in range(5)]
    for event in sent:
        session.events.put_nowait(event)
    received: list[Any] = []
    for _ in range(10 * len(sent)):
        event = await finished(http_front._next_event(session), "a tick or an event")
        if event is not None:
            received.append(event)
        if len(received) == len(sent):
            break
    assert received == sent
    assert session.events.empty()


@pytest.mark.asyncio
async def test_an_idle_stream_is_sent_a_keepalive(front, monkeypatch):
    async with aiohttp.ClientSession() as http:
        # Ticks at once from here on, so the first bytes an idle stream gets are one.
        monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", 0)
        sid, events = await _open_stream(http, front)
        line = await finished(events.content.readline(), "the first keepalive")
        assert line == b": keepalive\n"
        _session(sid).close()
        await finished(events.content.read(), "the stream's end")
        events.release()


@pytest.mark.asyncio
async def test_begin_stop_ends_the_handler_of_an_idle_keep_alive_connection(front):
    # aiohttp 3.14's ``pre_shutdown`` cancels an idle connection's handler at once,
    # so no request sent on it is served; its socket closes at aiohttp's keep-alive
    # timer or at ``stop()``. Without ``pre_shutdown`` the handler keeps serving it.
    async with aiohttp.ClientSession() as http:
        assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
            "http-granted"
        )
        url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with http.post(url, json=init, headers={"Authorization": f"Bearer {TOKEN}"}) as resp:
            assert resp.status == 200
            await resp.read()
        server = http_front._STATE["runner"].server
        # The answered request leaves its connection open and idle, for keep-alive.
        await async_wait_until(lambda: len(server.connections) == 1)
        (handler,) = server.connections
        await finished(http_front.begin_stop(), "begin_stop()")
        await async_wait_until(lambda: handler._task_handler.done())
        await finished(http_front.stop(), "http_front.stop()")
        await async_wait_until(lambda: not server.connections)
