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
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import grant_frame, hold, registers_name_only, release, rpc_answer

from kiro_crew.mcp_gateway import http_front, http_front_stream, http_rule
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "d" * 64
_NEVER = 1e9  # past any uptime: an idle stream's keepalive comes at its multiples
_PROMPT = 10.0

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]


def _grant_frame() -> dict[str, Any]:
    return grant_frame(
        TOKEN,
        "stub-token-drain",
        caller={"session_key": "dashboard:chat-drain", "session_type": "dashboard"},
    )


class _Daemon:
    """A running gatewayd with its front, and the one call the fake backend holds."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        #: A connection waits for its backend until released, then is closed with no verdict.
        self.hold_starts = False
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
        if self.hold_starts:
            self.held.set()
            await self.release.wait()
            writer.close()
            return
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
        http_front_stream, "_IDLE_KEEPALIVE_SECS", _NEVER
    )  # flake-ok: never waited out
    registers_name_only(monkeypatch)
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
            http_listen_fd=d.listener.dup().detach(),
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


_AUTH = {"Authorization": f"Bearer {TOKEN}"}
_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}

#: How the front serves the grant's server: one backend for every chat, or one copy per chat.
served = pytest.mark.parametrize("per_chat", [False, True], ids=["shared", "per_chat"])


def _grant(per_chat: bool = False) -> http_front._Grant:
    assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
        "http-granted"
    )
    grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
    if per_chat:
        keys = ("copy-of-drain", f"record-of-{os.environ['KIROCREW_HOME']}", object())
        grant.per_chat["kirocrew-core"] = keys
        grant.ahead.pop("kirocrew-core").cancel()  # a per-chat server has none opened ahead
    return grant


async def _session(
    http: aiohttp.ClientSession, d: _Daemon, per_chat: bool = False
) -> dict[str, str]:
    _grant(per_chat)
    auth = _AUTH
    async with http.post(_url(d), json=_INIT, headers=auth) as resp:
        assert resp.status == 200
        return {**auth, "Mcp-Session-Id": resp.headers["Mcp-Session-Id"]}


async def _held_call(http: aiohttp.ClientSession, d: _Daemon, headers: dict[str, str]) -> Any:
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "hold"}}
    async with http.post(_url(d), json=call, headers=headers) as resp:
        return await rpc_answer(resp)


async def _stop_begun(d: _Daemon) -> None:
    """Set the stop and wait until the front took no new work: the stop has begun."""
    d.stop_event.set()
    await async_wait_until(lambda: http_front.http_port() == 0)


@pytest.mark.asyncio
async def test_a_call_that_finishes_inside_the_drain_returns_its_real_result(daemon, drain_open):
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


@served
@pytest.mark.asyncio
async def test_a_call_that_outlasts_the_drain_gets_the_ended_sessions_error(
    daemon, monkeypatch, per_chat
):
    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon, per_chat)
        call = asyncio.ensure_future(_held_call(http, daemon, headers))
        await finished(daemon.held.wait(), "the call reaching its server")
        daemon.stop_event.set()
        reply = await finished(call, "the held call's answer")
        assert (reply["id"], reply["error"]["code"]) == (7, -32603)
        assert "it may or may not have executed" in reply["error"]["message"]
        await finished(daemon.task, "the clean stop")


@pytest.mark.asyncio
async def test_once_the_stop_began_the_front_takes_no_new_grant_or_connection(daemon, drain_open):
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


async def _closed_unanswered(call: Any, d: _Daemon) -> None:
    """The engine reads this as ``fetch failed`` and connects again; an error ends its connect."""
    with pytest.raises(aiohttp.ServerDisconnectedError):
        await finished(call, "the request's end")
    await finished(d.task, "the clean stop")


@served
@pytest.mark.asyncio
async def test_a_list_the_stop_cuts_is_closed_unanswered(daemon, monkeypatch, per_chat):
    """Also one held past the plain-JSON wait: a stream cut later is answered with an error."""
    from kiro_crew.mcp_gateway import gatewayd as gw

    monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
    monkeypatch.setattr(http_front, "_ANSWER_AS_JSON_SECS", 0.0)
    async with aiohttp.ClientSession() as http:
        headers = await _session(http, daemon, per_chat)
        ask = {"jsonrpc": "2.0", "id": 8, "method": "tools/list", "params": {"name": "hold"}}
        call = asyncio.ensure_future(http.post(_url(daemon), json=ask, headers=headers))
        await finished(daemon.held.wait(), "the list reaching its server")
        daemon.stop_event.set()
        await _closed_unanswered(call, daemon)


@served
@pytest.mark.parametrize("ended_by", ["the_closed_gate", "the_drains_end"])
@pytest.mark.asyncio
async def test_an_initialize_waiting_for_its_backend_is_closed_unanswered(
    daemon, monkeypatch, per_chat, ended_by
):
    from kiro_crew.mcp_gateway import gatewayd as gw

    if ended_by == "the_drains_end":
        monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
    daemon.hold_starts = True
    async with aiohttp.ClientSession() as http:
        grant = _grant(per_chat)
        call = asyncio.ensure_future(http.post(_url(daemon), json=_INIT, headers=_AUTH))
        await finished(daemon.held.wait(), "the start waiting for its backend")
        # A shared server's start is opened ahead of the request, which takes it once it is
        # in: one the front has not accepted yet waits for the next daemon, not for this stop.
        await async_wait_until(lambda: not grant.ahead)
        await _stop_begun(daemon)
        if ended_by == "the_closed_gate":
            daemon.release.set()
        await _closed_unanswered(call, daemon)


class _Waited(asyncio.Event):
    """An event that says when something waits for it."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = asyncio.Event()

    async def wait(self) -> bool:
        self.waiting.set()
        return await super().wait()


@pytest.mark.asyncio
async def test_an_initialize_waiting_for_the_sessions_rule_is_closed_unanswered(daemon):
    """The stop ends its grant before the verdict came: the next daemon has it, not a refusal."""
    async with aiohttp.ClientSession() as http:
        grant = _grant()
        grant.registers["memory"] = {"type": "register", "server_name": "memory"}
        assert grant.rule == http_rule.PENDING
        grant.rule_known = waited = _Waited()
        url = _url(daemon).replace("kirocrew-core", "memory")
        call = asyncio.ensure_future(http.post(url, json=_INIT, headers=_AUTH))
        await finished(waited.waiting.wait(), "the wait for the rule")
        daemon.stop_event.set()
        await _closed_unanswered(call, daemon)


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
