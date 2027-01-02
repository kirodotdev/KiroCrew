"""A KAS session keeps its Kiro Crew tools over HTTP when gatewayd restarts.

A session is handed ``http://127.0.0.1:<port>/mcp/<server>`` and a token once, at
``session/new``. A restarted gatewayd holds no grant; the gateway hands it the same
listening socket it holds (``http_listener``) and grants every live session again.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import needs_listener_handoff, release, start_front

from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.mcp_gateway import http_front, http_listener, http_session

ME = os.getpid()
NEW_DAEMON = 2**22 + 777
_WAIT = 20.0


async def _fake_daemon(reader, writer, identity) -> None:
    """Answers as the stub handler does: registered, ready, then each request."""
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    json.loads(await reader.readline())
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            answer = {"caller": identity.caller.session_key}
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": answer}).encode())
            writer.write(b"\n")
            await writer.drain()


async def _grant_in_process(socket_path: str, frame: dict[str, Any]):
    """What gatewayd's control handler does with an ``http_grant`` from its owner."""
    answer = http_front.apply_grant(frame, ME, ME)
    if answer.get("type") != "http-granted":
        return 0, 0, [], []
    return answer["port"], answer["daemon_pid"], answer["served"], answer["per_chat"]


@pytest_asyncio.fixture
async def front(monkeypatch):
    monkeypatch.setattr(
        http_front, "_register_for", lambda name, argv, pid, tok: {"type": "register"}
    )
    monkeypatch.setattr(http_session, "_grant", _grant_in_process)
    http_session._GRANTED.clear()
    await start_front(_fake_daemon, "/run/gw.sock")
    try:
        yield
    finally:
        await http_front.stop()
        http_session._GRANTED.clear()
        release()


def _stub_entry() -> dict[str, Any]:
    return {
        "name": MANAGED_STUB_LEADER,
        "command": "python3",
        "args": ["-m", http_session.STUB_MODULE, "--server", MANAGED_STUB_LEADER],
    }


async def _initialize(element: dict[str, Any]) -> Any:
    headers = {h["name"]: h["value"] for h in element["headers"]}
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with aiohttp.ClientSession() as http:
        async with http.post(
            element["url"], json=body, headers=headers, timeout=_WAIT
        ) as resp:  # flake-ok: bounds one loopback request
            return resp.status, (await resp.json()) if resp.status == 200 else None


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_session_reaches_its_tools_again_after_gatewayd_restarts(front, monkeypatch):
    [element] = await http_session.serve_over_http(
        "/run/gw.sock", ME, "dashboard:chat-a", "stub-a", [_stub_entry()]
    )
    assert element["type"] == "http"
    status, answer = await _initialize(element)
    assert status == 200 and answer["result"]["caller"] == "dashboard:chat-a"

    # gatewayd restarts: the gateway spawns the next one with the same held socket.
    await http_front.stop()
    http_listener.note_spawned("/run/gw.sock", NEW_DAEMON)
    monkeypatch.setattr(http_front, "_daemon_pid", lambda: NEW_DAEMON)
    await start_front(_fake_daemon, "/run/gw.sock")
    assert (await _initialize(element))[0] == 401

    assert await http_session.regrant_after_restart("/run/gw.sock", NEW_DAEMON) == 1
    status, answer = await _initialize(element)
    assert status == 200 and answer["result"]["caller"] == "dashboard:chat-a"
    # The same daemon answering again re-grants nothing.
    assert await http_session.regrant_after_restart("/run/gw.sock", NEW_DAEMON) == 0


@pytest.mark.asyncio
async def test_an_ended_or_gone_session_is_not_granted_again(front, monkeypatch):
    from types import SimpleNamespace

    await http_session.serve_over_http(
        "/run/gw.sock", ME, "dashboard:chat-a", "stub-a", [_stub_entry()]
    )
    gone = 2**22 + 4321
    await http_session.serve_over_http(
        "/run/gw.sock", gone, "dashboard:chat-b", "stub-b", [_stub_entry()]
    )
    runtime = SimpleNamespace(_mcp_gateway_socket="")
    http_session.note_http_session(runtime, "sid-a", "stub-a")
    http_session.revoke_http_session(runtime, "sid-a")
    on_loop: list[int] = []

    def exists(pid: int) -> bool:
        if threading.current_thread() is threading.main_thread():
            on_loop.append(pid)
        return pid != gone

    monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", exists)
    http_listener.note_spawned("/run/gw.sock", NEW_DAEMON)
    assert await http_session.regrant_after_restart("/run/gw.sock", NEW_DAEMON) == 0
    assert http_session._GRANTED == {}
    assert on_loop == [], "the gateway's loop serves every chat meanwhile"
