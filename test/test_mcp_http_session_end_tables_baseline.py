"""Sessions that open and end on a live engine leave gatewayd's per-session tables as they were.

The real in-process ``gw.run_gatewayd`` with its HTTP front, as
``test_mcp_http_close_reaches_backend.py`` runs it. Each session does what a KAS
session start and end do on the wire: a ``claim`` and an ``agent-binding`` naming its
stub token and folder, an ``http_grant`` for Kiro Crew's server, an ``initialize``
and a ``tools/list`` over HTTP, then the ``http_revoke`` its end sends. The engine
is this test process, alive throughout, so nothing here is dropped because its
runtime is gone: every table must come back to its baseline from the revokes alone.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import hold, release, script_stands_for_crew

from kiro_crew import code_fingerprint as cf
from kiro_crew.mcp_gateway import claim, folder_scope, folder_scope_fabric
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_listener, http_per_chat, http_session, transport
from kiro_crew.mcp_gateway.daemon import identity, session_describe
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.skipif(not http_listener.SUPPORTED, reason="the front is Linux/macOS only"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]
ENGINE = os.getpid()
SESSIONS = 24
ROUNDS = 2
_WAIT = 30.0
_INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
               "clientInfo": {"name": "probe", "version": "0"}},
}  # fmt: skip
_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
_BACKEND = """
import json, sys
def out(msg):
    sys.stdout.write(json.dumps(msg) + "\\n"); sys.stdout.flush()
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        out({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "probe", "version": "0"}}})
    elif method == "tools/list":
        out({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [
            {"name": "echo", "inputSchema": {"type": "object"}}]}})
    elif "id" in msg and method is not None:
        out({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
"""


@pytest.fixture(autouse=True)
def _no_git_fingerprint(_floor_monkeypatch: Any) -> Any:
    _floor_monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    script_stands_for_crew(_floor_monkeypatch)
    cf.code_fingerprint.cache_clear()
    identity._TOKEN_BINDINGS.clear()
    yield
    cf.code_fingerprint.cache_clear()
    identity._TOKEN_BINDINGS.clear()
    release()


def _tables() -> dict[str, int]:
    return {
        "grants": len(http_front._GRANTS),
        "front sessions": sum(len(g.sessions) for g in http_front._GRANTS.values()),
        "connections": sum(len(c) for c in identity._CONN_INDEX.values()),
        "described connections": len(session_describe._LIVE_CONNS),
        "token bindings": len(identity._TOKEN_BINDINGS),
        "agent bindings": len(identity._AGENT_BINDINGS),
        "folders": len(folder_scope._FOLDERS),
        "folder runtimes": len(folder_scope_fabric._RUNTIMES),
        "per-chat copies": len(http_per_chat._COPIES),
        "gateway grants": len(http_session._GRANTED),
    }


async def _gateway(tmp_path: Path, sock: Path) -> tuple[asyncio.Task[Any], asyncio.Event]:
    backend = tmp_path / "backend.py"
    backend.write_text(_BACKEND)

    def resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return sys.executable, [str(backend)], {}, str(tmp_path)

    held = hold(str(sock), ENGINE)
    stop = asyncio.Event()
    task = asyncio.create_task(
        gw.run_gatewayd(  # flake-ok: the idle bound is far past the test, it never runs out
            socket_path=sock, max_backends=8, idle_timeout_secs=300, stop_event=stop,
            target_resolver=resolver, owner_pid=ENGINE, owner_port=held.getsockname()[1],
            http_listen_fd=os.dup(held.fileno()),
        )
    )  # fmt: skip
    await async_wait_until(
        lambda: transport.endpoint_exists(sock), off_loop=True, describe=lambda: "no endpoint"
    )
    await async_wait_until(lambda: http_front.http_port() == held.getsockname()[1])
    return task, stop


async def _open(http: aiohttp.ClientSession, sock: Path, folder: Path, n: int) -> SimpleNamespace:
    """One session's start and its first MCP requests; returns its runtime, its end noted."""
    stub = claim.mint_stub_session_token()
    key = f"dashboard:worker-{n}"
    await claim.send_claim(str(sock), ENGINE, key, None, stub, str(folder))
    assert await claim.send_agent_binding(str(sock), ENGINE, stub, frozenset({"probe"}))
    argv = ["--server", "kirocrew-core", "--agent", "probe", "--target-command", sys.executable]
    argv += ["--work-dir", str(folder), "--sandbox-mode", "off", "--poolable"]
    entry = {
        "name": "kirocrew-core",
        "command": sys.executable,
        "args": ["-m", http_session.STUB_MODULE, *argv],
    }
    [element] = await http_session.serve_over_http(
        str(sock), ENGINE, key, stub, [entry], work_dir=str(folder)
    )
    assert element.get("type") == "http", element
    headers = {h["name"]: h["value"] for h in element["headers"]}
    async with http.post(element["url"], json=_INIT, headers=headers) as resp:
        assert resp.status == 200
        headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
    async with http.post(element["url"], json=_LIST, headers=headers) as resp:
        assert resp.status == 200
        assert (await resp.json())["result"]["tools"][0]["name"] == "echo"
    runtime = SimpleNamespace(_mcp_gateway_socket=str(sock))
    http_session.note_http_session(runtime, f"sid-{n}", stub)
    return runtime


@pytest.mark.asyncio
async def test_sessions_that_open_and_end_leave_every_per_session_table_at_its_baseline(
    tmp_path: Path, short_sock_dir: Path
) -> None:
    sock = short_sock_dir / "gw.sock"
    folder = tmp_path / "ws"
    folder.mkdir()
    task, stop = await _gateway(tmp_path, sock)
    try:
        baseline = _tables()
        revoked = len(http_front._REVOKED_STUBS)
        async with aiohttp.ClientSession() as http:
            for round_no in range(ROUNDS):
                ids = range(round_no * SESSIONS, (round_no + 1) * SESSIONS)
                runtimes = {n: await _open(http, sock, folder, n) for n in ids}
                held = _tables()
                for name in ("grants", "token bindings", "agent bindings", "folders"):
                    assert held[name] == baseline[name] + SESSIONS, (name, held)
                for n, runtime in runtimes.items():
                    http_session.revoke_http_session(runtime, f"sid-{n}")
                await async_wait_until(
                    lambda: not http_session._REVOKES, describe=lambda: "revokes in flight"
                )
                await async_wait_until(
                    lambda: _tables()["connections"] == baseline["connections"],
                    describe=lambda: f"round {round_no}: {_tables()}",
                )
                assert _tables() == baseline, f"round {round_no}"
                # The late-grant fence is kept: one entry per ended session.
                revoked += SESSIONS
                assert len(http_front._REVOKED_STUBS) == revoked
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=_WAIT)
