"""A person's cold shared server must not hold the daemon's spawn gate against Kiro Crew's own.

The daemon's spawn gate holds a permit until the backend's first ``initialize``, or
for ``SPAWN_PERMIT_INIT_WINDOW_SECS`` (30 s) when none comes. A session start waits
for Kiro Crew's own servers. Opening a person's server only to start its backend,
without ever sending an ``initialize``, therefore held a permit for the whole window
and the next session's own servers waited behind it (a test host: the
first new chat after a gateway start took about 34 s against about 4.5 s). A chat's
own stub sends its ``initialize`` at once, so it releases the permit at once.

These run a real gatewayd in-process with fake backends and a gate of one permit.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from fake_pool_mcp_server import recorded
from mcp_http_front_helpers import hold, name_no_rule, release, script_stands_for_crew

from kiro_crew import code_fingerprint as cf
from kiro_crew import platform_compat as pc
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_listener, http_session, transport
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.skipif(not http_listener.SUPPORTED, reason="the front is Linux/macOS only"),
    # gatewayd answers an ``http_grant`` frame only with the Runtime Fabric on.
    pytest.mark.usefixtures("runtime_fabric_on"),
]

_FAKE_SERVER = Path(__file__).with_name("fake_pool_mcp_server.py")
#: The gate's hold for an ``initialize`` that never comes, scaled down from 30 s.
_WINDOW = 20.0
#: How long Kiro Crew's own server may take to answer its first ``initialize`` here:
#: a fake backend's spawn and handshake, well under the window.
_BOUND = 8.0
_WAIT = 60.0


@pytest.fixture(autouse=True)
def _no_git_fingerprint(_floor_monkeypatch):
    _floor_monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()
    release()


def _argv(server: str, work_dir: Path) -> list[str]:
    return [
        "--server", server, "--agent", "probe", "--target-command", sys.executable,
        "--target-args", str(_FAKE_SERVER), "--work-dir", str(work_dir),
        "--sandbox-mode", "off", "--poolable",
    ]  # fmt: skip


def _stub_entry(server: str, work_dir: Path) -> dict[str, Any]:
    return {
        "name": server,
        "command": sys.executable,
        "args": ["-m", http_session.STUB_MODULE, *_argv(server, work_dir)],
    }


async def _daemon(tmp_path: Path, monkeypatch, sock: Path) -> tuple[asyncio.Task, asyncio.Event]:
    work_dir = tmp_path / "ws"
    work_dir.mkdir(exist_ok=True)
    launches = tmp_path / "launches.txt"
    monkeypatch.setattr(
        gw, "SPAWN_PERMIT_INIT_WINDOW_SECS", _WINDOW
    )  # flake-ok: scaled gate window

    def resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return sys.executable, [str(_FAKE_SERVER), str(launches)], {}, str(work_dir)

    held = hold(str(sock), os.getpid())
    stop = asyncio.Event()
    task = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,  # flake-ok: no backend idles out in this test
            stop_event=stop,
            target_resolver=resolver,
            owner_pid=os.getpid(),
            owner_port=held.getsockname()[1],
            spawn_concurrency=1,
            spawn_concurrency_min=1,
            spawn_concurrency_max=1,
            http_listen_fd=os.dup(held.fileno()),
        )
    )
    await async_wait_until(
        lambda: transport.endpoint_exists(sock), off_loop=True, describe=lambda: "no endpoint"
    )
    return task, stop


async def _first_initialize(element: dict[str, Any]) -> float:
    """Seconds until *element*'s server answers a first ``initialize``."""
    headers = {h["name"]: h["value"] for h in element["headers"]}
    body = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                   "clientInfo": {"name": "cold", "version": "0"}},
    }  # fmt: skip
    t0 = time.monotonic()
    async with aiohttp.ClientSession() as http:
        async with http.post(
            element["url"], json=body, headers=headers, timeout=_WAIT
        ) as resp:  # flake-ok: bounds one loopback request
            assert resp.status == 200, resp.status
            assert "result" in await resp.json()
    return time.monotonic() - t0


@pytest.mark.asyncio
async def test_a_persons_cold_server_does_not_delay_kiro_crews_own(
    tmp_path, monkeypatch, short_sock_dir
):
    """The order a test host showed: a chat whose grant names Kiro Crew's own server and a cold
    person's server, then the next chat's own server needing the one permit."""
    script_stands_for_crew(monkeypatch)
    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    # Every task the front starts is kept referenced here, so none is collected
    # half-way: a background open that is collected mid-flight drops its
    # connection at a point nobody chose, which hides what the open itself does.
    kept: list[Any] = []
    ensure_future = asyncio.ensure_future
    monkeypatch.setattr(
        asyncio, "ensure_future", lambda *a, **k: kept.append(ensure_future(*a, **k)) or kept[-1]
    )
    task, stop = await _daemon(tmp_path, monkeypatch, sock)
    try:
        a = await http_session.serve_over_http(
            str(sock), os.getpid(), "dashboard:chat-a", "stub-a",
            [_stub_entry("kirocrew-core", work_dir), _stub_entry("person", work_dir)],
        )  # fmt: skip
        # Chat A's person's server is cold, so it keeps that stub.
        assert [e.get("type", "stdio") for e in a] == ["http", "stdio"]
        assert (
            await _first_initialize(a[0]) < _BOUND
        )  # flake-ok: the delay is the defect under test
        # Chat B starts next and waits for its own Kiro Crew server.
        [b] = await http_session.serve_over_http(
            str(sock), os.getpid(), "dashboard:chat-b", "stub-b",
            [_stub_entry("kirocrew-cron", work_dir)],
        )  # fmt: skip
        assert b["type"] == "http"
        took = await _first_initialize(b)
        assert (
            took < _BOUND
        ), f"Kiro Crew's own server answered after {took:.1f} s"  # flake-ok: the delay is the defect under test
        # Only Kiro Crew's two servers started; nothing opened the cold one.
        assert len(recorded(tmp_path / "launches.txt")) == 2
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=_WAIT)  # flake-ok: bounds the daemon stop


async def _spawn_stub(sock: Path, server: str, work_dir: Path, home: Path, key: str):
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_CHANNEL_ID"}
    env["KIROCREW_HOME"] = str(home)
    env["KIROCREW_SESSION_KEY"] = key
    token = claim_mod.mint_stub_session_token()
    await claim_mod.send_claim(str(sock), os.getpid(), key, None, token)
    env[claim_mod.STUB_SESSION_TOKEN_ENV] = token
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", "kiro_crew.mcp_gateway.stub", *_argv(server, work_dir),
        "--socket", str(sock), "--approval-mode", "auto",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, cwd=work_dir, env=env,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_the_second_chat_gets_http_once_the_first_chats_stub_started_it(
    tmp_path, monkeypatch, short_sock_dir
):
    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    home = tmp_path / "home"
    home.mkdir()
    task, stop = await _daemon(tmp_path, monkeypatch, sock)
    stub = None
    try:
        [a] = await http_session.serve_over_http(
            str(sock), os.getpid(), "dashboard:chat-a", "stub-a", [_stub_entry("person", work_dir)]
        )
        assert "type" not in a  # a stub
        # The first chat's own stub starts the backend, as KAS starts it.
        stub = await _spawn_stub(sock, "person", work_dir, home, "dashboard:chat-a")
        assert stub.stdin is not None and stub.stdout is not None
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "a", "version": "0"}}}  # fmt: skip
        stub.stdin.write((json.dumps(init) + "\n").encode())
        await stub.stdin.drain()
        assert b'"result"' in await asyncio.wait_for(
            stub.stdout.readline(), _WAIT
        )  # flake-ok: bounds one stub reply
        # The second chat holds no process for it.
        [b] = await http_session.serve_over_http(
            str(sock), os.getpid(), "dashboard:chat-b", "stub-b", [_stub_entry("person", work_dir)]
        )
        assert b["type"] == "http" and "command" not in b
        await name_no_rule("stub-b")
        assert await _first_initialize(b) < _BOUND  # flake-ok: the delay is the defect under test
        # Both chats are served by the one backend the first chat's stub started.
        assert len(recorded(tmp_path / "launches.txt")) == 1
    finally:
        if stub is not None and stub.returncode is None:
            await pc.kill_process_tree_async(stub.pid, pc.SIGKILL)
            await finished(stub.wait(), "stub wait")
        stop.set()
        await asyncio.wait_for(task, timeout=_WAIT)  # flake-ok: bounds the daemon stop
