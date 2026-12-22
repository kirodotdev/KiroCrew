"""A front session's refusals at close reach the server, through the real gatewayd.

``http_front._VirtualSession.close`` answers each server request still queued with
a JSON-RPC error. The only reader of that answer is the daemon's stub handler (the
``serve`` task the session started), so it must still run when the answer is
written. These tests run the real in-process ``gw.run_gatewayd`` with the HTTP
front, as ``test_mcp_http_cold_server.py`` does, and a backend process that asks
``elicitation/create`` on each ``tools/call`` and logs every frame it is sent.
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
from mcp_http_front_helpers import hold, release, script_stands_for_crew

from kiro_crew import code_fingerprint as cf
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_listener, http_session, transport
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.skipif(not http_listener.SUPPORTED, reason="the front is Linux/macOS only"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]
_WAIT = 30.0
_INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2024-11-05", "capabilities": {"elicitation": {}},
               "clientInfo": {"name": "probe", "version": "0"}},
}  # fmt: skip
_CALL = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ask"}}
_BACKEND = """
import json, sys
log = open(sys.argv[1], "a", buffering=1)
calls = 0
def out(msg):
    sys.stdout.write(json.dumps(msg) + "\\n"); sys.stdout.flush()
for line in sys.stdin:
    msg = json.loads(line)
    log.write(json.dumps(msg) + "\\n")
    method = msg.get("method")
    if method == "initialize":
        out({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "probe", "version": "0"}}})
    elif method == "tools/call":
        calls += 1  # the call stays unanswered: the server waits on its question
        out({"jsonrpc": "2.0", "id": f"e{calls}", "method": "elicitation/create",
             "params": {"message": "q", "requestedSchema": {"type": "object"},
                        "_meta": {"relatedRequestId": msg["id"]}}})
    elif "id" in msg and method is not None:
        out({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
"""


@pytest.fixture(autouse=True)
def _no_git_fingerprint(_floor_monkeypatch: Any) -> Any:
    _floor_monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    script_stands_for_crew(_floor_monkeypatch)
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()
    release()


def _refusals(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    frames = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    return [f for f in frames if str(f.get("id", "")).startswith("e") and "error" in f]


async def _gateway(tmp_path: Path, sock: Path) -> tuple[asyncio.Task[Any], asyncio.Event, Path]:
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    backend = tmp_path / "backend.py"
    backend.write_text(_BACKEND)
    log = tmp_path / "backend.log"

    def resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return sys.executable, [str(backend), str(log)], {}, str(work_dir)

    held = hold(str(sock), os.getpid())
    stop = asyncio.Event()
    task = asyncio.create_task(
        gw.run_gatewayd(  # flake-ok: the idle bound is far past the test, it never runs out
            socket_path=sock, max_backends=8, idle_timeout_secs=300, stop_event=stop,
            target_resolver=resolver, owner_pid=os.getpid(), owner_port=held.getsockname()[1],
            http_listen_fd=os.dup(held.fileno()),
        )
    )  # fmt: skip
    await async_wait_until(
        lambda: transport.endpoint_exists(sock), off_loop=True, describe=lambda: "no endpoint"
    )
    return task, stop, log


async def _element(sock: Path, tmp_path: Path) -> dict[str, Any]:
    argv = ["--server", "kirocrew-core", "--agent", "probe", "--target-command", sys.executable]
    argv += ["--work-dir", str(tmp_path / "ws"), "--sandbox-mode", "off", "--poolable"]
    entry = {
        "name": "kirocrew-core",
        "command": sys.executable,
        "args": ["-m", http_session.STUB_MODULE, *argv],
    }
    [element] = await http_session.serve_over_http(
        str(sock), os.getpid(), "dashboard:chat-probe", "stub-probe", [entry]
    )
    return element


async def _asked(
    http: aiohttp.ClientSession, element: dict[str, Any], log: Path, n: int
) -> tuple[http_front._VirtualSession, dict[str, str], asyncio.Future[Any]]:
    """A new MCP session whose server asked one question that waits in its queue."""
    headers = {h["name"]: h["value"] for h in element["headers"]}
    async with http.post(element["url"], json=_INIT, headers=headers) as resp:
        assert resp.status == 200
        headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
    call = asyncio.ensure_future(http.post(element["url"], json=_CALL, headers=headers))
    sid = headers["Mcp-Session-Id"]
    [session] = [
        s for g in http_front._GRANTS.values() for s in g.sessions.values() if s.session_id == sid
    ]
    await async_wait_until(lambda: session.events.qsize() == 1, describe=lambda: f"question {n}")
    return session, headers, call


@pytest.mark.asyncio
async def test_a_refusal_at_close_reaches_the_server(tmp_path: Path, short_sock_dir: Path) -> None:
    task, stop, log = await _gateway(tmp_path, short_sock_dir / "gw.sock")
    try:
        element = await _element(short_sock_dir / "gw.sock", tmp_path)
        async with aiohttp.ClientSession() as http:
            session, headers, call = await _asked(http, element, log, 1)
            # A second session keeps the shared backend attached: the last stub to leave
            # with a call in flight makes the daemon kill it, and that races its read.
            _, keeper_headers, keeper = await _asked(http, element, log, 2)
            async with http.delete(element["url"], headers=headers) as resp:
                assert resp.status == 200
            await async_wait_until(lambda: _refusals(log), off_loop=True, describe=lambda: "none")
            call.cancel()
            keeper.cancel()
            assert [f["id"] for f in _refusals(log)] == ["e1"]
            assert _refusals(log)[0]["error"]["code"] == -32603
            # The last stub leaves, so the stop has no backend to wait on.
            async with http.delete(element["url"], headers=keeper_headers) as resp:
                assert resp.status == 200
        serve = session.serve_task
        assert serve is not None
        await asyncio.wait_for(asyncio.shield(serve), timeout=_WAIT)
        assert not serve.cancelled()  # it read EOF and ended by itself
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=_WAIT)


@pytest.mark.asyncio
async def test_a_gateway_stop_does_not_wait_the_bound_per_session(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A bound no test outlives: a stop that waited it once would time out below.
    monkeypatch.setattr(  # flake-ok: a bound no wait here outlives
        http_front, "_SERVE_END_SECS", 3600.0
    )
    # The stop kills the backend once its last stub leaves, so what the backend read of the
    # refusals is a race: count the answers the daemon forwarded to it, as it wrote them.
    sent: list[Any] = []
    forward = Backend.forward_from_stub

    async def spy(self: Any, stub_uuid: str, msg: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(msg, dict) and "error" in msg:
            sent.append(msg.get("id"))
        return await forward(self, stub_uuid, msg, *args, **kwargs)

    monkeypatch.setattr(Backend, "forward_from_stub", spy)
    task, stop, log = await _gateway(tmp_path, short_sock_dir / "gw.sock")
    sessions: list[http_front._VirtualSession] = []
    try:
        element = await _element(short_sock_dir / "gw.sock", tmp_path)
        async with aiohttp.ClientSession() as http:
            calls = []
            for n in range(1, 7):
                session, _, call = await _asked(http, element, log, n)
                sessions.append(session)
                calls.append(call)
            stop.set()
            await asyncio.wait_for(task, timeout=_WAIT)
            for call in calls:
                call.cancel()
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=_WAIT)
    assert sorted(sent) == [f"e{n}" for n in range(1, 7)]
    assert all(s.serve_task is not None and s.serve_task.done() for s in sessions)
