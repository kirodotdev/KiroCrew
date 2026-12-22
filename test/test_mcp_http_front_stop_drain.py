"""A clean gatewayd stop gives a loopback HTTP call in flight the drain a stub call gets.

These run the real ``run_gatewayd`` ending with the front on a handed listener; only
the front's daemon side is a fake (``_held_daemon``), so the stop order, the drain
and the front's teardown are the daemon's own.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import hold, release

from kiro_crew.mcp_gateway import http_front
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "d" * 64
_NEVER = 3600.0
_PROMPT = 10.0

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(sys.platform == "win32", reason="gatewayd's socket is unix-only here"),
]


def _grant_frame() -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-token-drain",
        "caller": {"session_key": "dashboard:chat-drain", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }


class _Daemon:
    """A running gatewayd with its front, and the one call the fake backend holds."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.held = asyncio.Event()
        self.stop_event = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.port = 0
        self.listener: socket.socket | None = None

    async def serve(self, reader, writer, identity) -> None:
        """The stub handler's answers; a ``hold`` call is answered once released."""
        json.loads(await reader.readline())
        writer.write(b'{"type":"registered"}\n')
        json.loads(await reader.readline())
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if "id" not in msg or "method" not in msg:
                continue
            if (msg.get("params") or {}).get("name") == "hold":
                self.held.set()
                await self.release.wait()
                result = {"answer": "the real result"}
            else:
                result = {}
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode())
            writer.write(b"\n")
            await writer.drain()


@pytest_asyncio.fixture
async def daemon(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[_Daemon]:
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", _NEVER)  # flake-ok: never waited out
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    d = _Daemon()
    real_start = http_front.start

    async def _start(serve, sock, *args: Any) -> int:
        d.port = await real_start(d.serve, sock, *args)
        return d.port

    monkeypatch.setattr(http_front, "start", _start)
    sock = short_sock_dir / "gw.sock"
    d.listener = hold(str(sock))
    d.task = asyncio.create_task(
        gw.run_gatewayd(
            sock,
            max_backends=1,
            idle_timeout_secs=60,  # flake-ok: the idle sweep never fires
            stop_event=d.stop_event,
            http_listen_fd=os.dup(d.listener.fileno()),
        )
    )

    async def _up() -> bool:
        assert not d.task.done(), "gatewayd exited before its front started"
        return bool(d.port) and await asyncio.to_thread(transport.endpoint_exists, sock)

    await async_wait_until(_up)
    try:
        yield d
    finally:
        d.release.set()
        d.stop_event.set()
        await finished(d.task, "gatewayd's clean stop")
        release()


def _url(d: _Daemon) -> str:
    return f"http://127.0.0.1:{d.port}/mcp/kirocrew-core"


async def _session(http: aiohttp.ClientSession, d: _Daemon) -> dict[str, str]:
    assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
        "http-granted"
    )
    auth = {"Authorization": f"Bearer {TOKEN}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with http.post(_url(d), json=init, headers=auth) as resp:
        assert resp.status == 200
        return {**auth, "Mcp-Session-Id": resp.headers["Mcp-Session-Id"]}


async def _held_call(http: aiohttp.ClientSession, d: _Daemon, headers: dict[str, str]) -> Any:
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "hold"}}
    async with http.post(_url(d), json=call, headers=headers) as resp:
        if resp.content_type == "application/json":
            return await resp.json()
        data = [ln[5:] for ln in (await resp.text()).splitlines() if ln.startswith("data:")]
        return json.loads(data[-1])


async def _stop_begun(d: _Daemon) -> None:
    """Set the stop and wait until the front took no new work: the stop has begun."""
    d.stop_event.set()
    await async_wait_until(lambda: http_front.http_port() == 0)


@pytest.mark.asyncio
async def test_a_call_that_finishes_inside_the_drain_returns_its_real_result(daemon):
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon)
        call = asyncio.ensure_future(_held_call(http, daemon, headers))
        await finished(daemon.held.wait(), "the call reaching its server")
        await _stop_begun(daemon)
        assert not call.done() and not daemon.task.done()
        daemon.release.set()
        reply = await finished(call, "the held call's answer")
        assert reply == {"jsonrpc": "2.0", "id": 7, "result": {"answer": "the real result"}}
        await finished(daemon.task, "the clean stop")


@pytest.mark.asyncio
async def test_a_call_that_outlasts_the_drain_gets_the_ended_sessions_error(daemon, monkeypatch):
    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon)
        call = asyncio.ensure_future(_held_call(http, daemon, headers))
        await finished(daemon.held.wait(), "the call reaching its server")
        daemon.stop_event.set()
        reply = await finished(call, "the held call's answer")
        assert (reply["id"], reply["error"]["code"]) == (7, -32603)
        assert "it may or may not have executed" in reply["error"]["message"]
        await finished(daemon.task, "the clean stop")


@pytest.mark.asyncio
async def test_once_the_stop_began_the_front_takes_no_new_grant_or_connection(daemon):
    assert daemon.listener is not None
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon)
        call = asyncio.ensure_future(_held_call(http, daemon, headers))
        await finished(daemon.held.wait(), "the call reaching its server")
        await _stop_begun(daemon)
        # A grant is answered as once the front stopped.
        frame = dict(_grant_frame(), token="e" * 64)
        assert http_front.apply_grant(frame, os.getpid(), os.getpid()) == {
            "type": "http-refused",
            "reason": "no listener",
        }
        # A new connection is not this daemon's: it waits in the gateway's held
        # socket for the next daemon, which the test plays by accepting it.
        client = socket.create_connection(("127.0.0.1", daemon.port))
        try:
            daemon.listener.settimeout(_PROMPT)
            accepted, _addr = await asyncio.to_thread(daemon.listener.accept)
            accepted.close()
        finally:
            client.close()
        # The call already in flight is still running, and still gets its answer.
        assert not call.done()
        daemon.release.set()
        reply = await finished(call, "the held call's answer")
        assert reply["result"] == {"answer": "the real result"}
        # The body began the stop, so it ends only once gatewayd has stopped: the
        # conftest floor cancels what is still pending before the fixture's teardown.
        await finished(daemon.task, "the clean stop")


@pytest.mark.asyncio
async def test_a_stop_with_nothing_in_flight_and_an_idle_stream_open_is_prompt(daemon):
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon)
        events = await finished(http.get(_url(daemon), headers=headers), "the GET stream")
        assert events.status == 200
        daemon.stop_event.set()
        await finished(daemon.task, "the clean stop")
        events.release()


@pytest.mark.asyncio
async def test_a_list_the_stop_cuts_is_closed_unanswered(daemon, monkeypatch):
    """An engine's connect asks again after a closed connection; an error would end it."""
    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon)
        ask = {"jsonrpc": "2.0", "id": 8, "method": "tools/list", "params": {"name": "hold"}}
        call = asyncio.ensure_future(http.post(_url(daemon), json=ask, headers=headers))
        await finished(daemon.held.wait(), "the list reaching its server")
        daemon.stop_event.set()
        with pytest.raises(aiohttp.ServerDisconnectedError):
            await finished(call, "the list's end")
        await finished(daemon.task, "the clean stop")


@pytest.mark.asyncio
async def test_the_front_stops_taking_work_before_the_spawn_gate_closes(daemon, monkeypatch):
    """So a connect the closed gate meets is left for the next daemon, not refused."""
    from kiro_crew.mcp_gateway.admission import Admission

    seen: list[bool] = []
    real_close = Admission.close

    async def _close(self: Admission) -> None:
        seen.append(http_front.stopping())
        await real_close(self)

    monkeypatch.setattr(Admission, "close", _close)
    daemon.stop_event.set()
    await finished(daemon.task, "the clean stop")
    assert seen == [True]
