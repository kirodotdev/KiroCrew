"""The next daemon resumes the sessions this one wrote down, as their engine opened them.

gatewayd keeps each MCP session of its HTTP front in a file beside its socket
(``http_front_carry``), written before the client is answered. So a daemon that ends with no
word to anyone leaves the next one what it needs: the ``initialize`` each session was opened
with and a digest of what it was answered. The gateway asks the daemon for none of it. It
grants again, and notes the stops it starts itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import needs_listener_handoff, rpc_answer, start_front
from test_mcp_http_front_rejoin import (
    _LAUNCH,
    ENGINE,
    OLD,
    TOKEN,
    VERSION,
    _Daemon,
    _frame,
    _headers,
    _post,
    daemon,
)

from kiro_crew.mcp_gateway import (
    http_front,
    http_front_carry,
    http_listener,
    http_session,
    per_chat_copy,
)
from kiro_crew.slack.gateway_runtime import start_stop
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

__all__ = ["daemon"]

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class Gateway:
    """The gateway's side of one chat: the grant it holds, and each daemon it starts."""

    def __init__(self, served: _Daemon, path: Path) -> None:
        self.daemon, self.path, self.port = served, path, 0
        #: The servers of which the chat runs a copy of its own.
        self.own: tuple[str, ...] = ()
        #: While set, the disk the sessions' file is on takes nothing more.
        self.disk_full = False
        #: Called before each access to that file (:meth:`busy_disk`).
        self.disk: Callable[[], None] = lambda: None

    async def start(self, *, regrant: bool = False) -> None:
        await http_front_carry.open_sessions(self.path)
        self.port = await start_front(self.daemon.serve, backend_up=lambda register: True)
        frame = _frame(regrant=regrant, servers=("time", "kirocrew-cron", *self.own))
        frame["per_chat_names"] = list(self.own)
        launch = {"launch": per_chat_copy.parse_launch(dict(_LAUNCH))} if self.own else None
        http_front.apply_grant(frame, os.getpid(), os.getpid(), launch)

    @contextlib.asynccontextmanager
    async def busy_disk(self, request: Any) -> AsyncIterator["asyncio.Task[Any]"]:
        """*request*, whose row the disk takes only once the block ends."""
        loop, waits, free = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

        def held() -> None:
            loop.call_soon_threadsafe(waits.set)
            assert free.wait(FALLBACK_TIMEOUT_SECS), "the disk was never free again"

        self.disk = held
        asked = asyncio.ensure_future(request)
        try:
            await finished(waits.wait(), "the write of its row")
            yield asked
        finally:
            self.disk = lambda: None
            free.set()

    async def crash(self) -> None:
        """The daemon goes with no drain and no word to anyone; the next one starts."""
        await http_front.stop()
        await self.start(regrant=True)

    async def _request(self, method: str, server: str, headers: Any, body: Any) -> tuple:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{self.port}/mcp/{server}"
            async with http.request(method, url, json=body, headers=headers) as resp:
                answer = await rpc_answer(resp) if resp.status == 200 else None
                return resp.status, answer, resp.headers.get("Mcp-Session-Id", "")

    async def open(self, server: str = "time", params: Any = ENGINE) -> str:
        """The engine opens a session on *server*; its id."""
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
        headers = {"Authorization": f"Bearer {TOKEN}"}
        status, answer, sid = await self._request("POST", server, headers, body)
        assert status == 200 and "result" in answer and sid
        return sid

    async def call(self, sid: str, server: str = "time") -> int:
        return (await _post(self.port, _headers(sid=sid), server=server))[0]

    async def send(self, sid: str, msg: dict[str, Any], server: str = "time") -> Any:
        return (await self._request("POST", server, _headers(sid=sid), msg))[1]

    async def delete(self, sid: str, server: str = "time") -> int:
        return (await self._request("DELETE", server, _headers(sid=sid), None))[0]

    async def rebuild(
        self, sid: str, monkeypatch: pytest.MonkeyPatch
    ) -> tuple["asyncio.Task[int]", asyncio.Event]:
        """A call that rebuilds *sid*, at the rebuild's last step, and what lets that go on."""
        send, there, go_on = http_front._VirtualSession.send, asyncio.Event(), asyncio.Event()

        async def held(session: Any, msg: dict[str, Any]) -> None:
            there.set()
            await go_on.wait()
            await send(session, msg)

        monkeypatch.setattr(http_front._VirtualSession, "send", held)
        call = asyncio.ensure_future(self.call(sid))
        await finished(there.wait(), "the last step of its rebuild")
        return call, go_on

    def sent(self, method: str) -> int:
        return sum(m.get("method") == method for c in self.daemon.conns for m in c["msgs"])


@pytest_asyncio.fixture
async def gateway(daemon, tmp_path, monkeypatch):
    made = Gateway(daemon, tmp_path / "g.sock.mcp-sessions")
    opened = http_front_carry._open

    def _open(path: str, flags: int) -> int:
        made.disk()
        if made.disk_full:
            raise OSError(errno.ENOSPC, "No space left on device", path)
        return opened(path, flags)

    monkeypatch.setattr(http_front_carry, "_open", _open)
    await made.start()
    yield made
    await http_front.stop()


# -- the daemon's side ---------------------------------------------------------
@needs_listener_handoff
@pytest.mark.asyncio
async def test_each_session_is_resumed_after_a_crash_as_its_engine_opened_it(gateway):
    other = dict(ENGINE, clientInfo={"name": "other", "version": "2"})
    opened = {await gateway.open(): ENGINE, await gateway.open(params=other): other}
    for _ in range(2):  # the daemon that resumed them leaves as much of them
        await gateway.crash()
        for sid, params in opened.items():
            assert await gateway.call(sid) == 200
            handshake = gateway.daemon.conns[-1]["msgs"][0]
            assert handshake["method"] == "initialize"
            # Whole, under the version the request names.
            assert handshake["params"] == dict(params, protocolVersion=VERSION)


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_server_that_answers_its_handshake_differently_is_opened_afresh(gateway):
    sid = await gateway.open()
    gateway.daemon.init_reply = {"jsonrpc": "2.0", "result": {"capabilities": {"tools": {}}}}
    await gateway.crash()
    assert await gateway.call(sid) == 404
    methods = [m["method"] for m in gateway.daemon.conns[-1]["msgs"]]
    assert methods == ["initialize"], "the call reached a server the session never met"


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_connect_the_restart_cut_after_its_initialize_is_closed_unanswered(gateway):
    """The engine reads ``fetch failed`` and connects again; it meets a 404 with an SSE try."""
    await gateway.crash()
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    with pytest.raises(aiohttp.ServerDisconnectedError):
        await gateway.send(OLD, note)
    # Any other request says the session is older than its connect, and stays 404.
    assert await gateway.call(OLD) == 404


# -- the gateway's side --------------------------------------------------------
@pytest.mark.asyncio
async def test_a_liveness_pong_of_the_daemon_that_serves_asks_it_nothing(monkeypatch):
    ask = AsyncMock(side_effect=AssertionError("the daemon was asked"))
    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_listener, "serving_daemon", lambda _path: 4321)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {"/sock": 4321})
    held = http_session._Granted("/sock", {"pid": os.getpid()}, 1, 4321)
    monkeypatch.setitem(http_session._GRANTED, "s1", held)
    assert await http_session.regrant_after_restart("/sock", 4321) == 0
    assert http_session._GRANTED["s1"] is held


def _noting(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """What the listener is told of stops, in order."""
    noted: list[tuple[str, str]] = []
    monkeypatch.setattr(http_listener, "note_cut", lambda path: noted.append(("cut", path)))
    monkeypatch.setattr(http_listener, "refuse", lambda path: noted.append(("refused", path)))
    return noted


@pytest.mark.asyncio
@pytest.mark.parametrize("restarting", [True, False])
async def test_a_stop_of_the_broker_refuses_calls_only_when_no_start_follows(
    monkeypatch, restarting
):
    noted = _noting(monkeypatch)
    orch = SimpleNamespace(_mcp_gateway_manager=MagicMock(socket_path="/sock"))
    await start_stop._keep_mcp_handshakes(orch, restarting=restarting)
    assert noted == [("cut" if restarting else "refused", "/sock")]
    orch._mcp_gateway_manager = None
    for again in (True, False):
        await start_stop._keep_mcp_handshakes(orch, restarting=again)
    assert len(noted) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["stub", "sharing"])
async def test_both_broker_restarts_note_the_cut_before_the_stop(monkeypatch, via):
    from kiro_crew.slack.gateway import GatewayOrchestrator

    noted = _noting(monkeypatch)
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = SimpleNamespace(mcp_gateway=SimpleNamespace(stub_servers=["alpha"]))
    orch._mcp_gateway_manager = MagicMock(socket_path="/sock")
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = frozenset({"beta"} if via == "stub" else {"alpha"})
    orch.dashboard_state = None
    orch.sessions = None

    async def stop() -> None:
        noted.append(("stop", "/sock"))
        orch._mcp_gateway_manager = None

    async def init(stub_servers: Any = None) -> None:
        noted.append(("init", "/sock"))

    monkeypatch.setattr(orch, "_stop_mcp_broker", stop)
    monkeypatch.setattr(orch, "_init_mcp_gateway", init)
    # The broker's applies read the config through the last-valid load.
    monkeypatch.setattr("kiro_crew.config.live.load_last_valid", lambda prev: orch._cfg)
    if via == "stub":
        await orch._apply_mcp_stub()
    else:
        await orch._apply_mcp_gateway_enabled(True)
    assert [what for what, _path in noted][:3] == ["cut", "stop", "init"]
