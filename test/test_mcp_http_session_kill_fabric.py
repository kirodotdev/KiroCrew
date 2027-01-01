"""A gatewayd killed right after it answered an ``initialize`` keeps that session.

Each daemon here is a gatewayd process of its own, started as the gateway starts it and
ended by a kill, so the next one knows only what was on file. This process plays the
gateway and the engine.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from fake_pool_mcp_server import recorded
from mcp_http_front_helpers import _held_listeners, name_no_rule  # noqa: F401

from kiro_crew.mcp_gateway import http_listener, http_session, manager_http_regrant
from kiro_crew.testing.wait import finished

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("subprocess_spawn"),
]

#: gatewayd in front of the fake server. That one counts as running from the start: the
#: front serves a person's server only then. It starts without the host's sandbox, which
#: not every test machine can build, as the floor fixture ``_no_backend_sandbox`` has it
#: for a daemon in the test's own process.
_DAEMON = """
import asyncio, sys
from pathlib import Path
from kiro_crew.mcp_gateway import backend, gatewayd, http_front

fake, work, sock, owner, _flag, listener = sys.argv[1:]
start = http_front.start
http_front._backend_up = lambda _register: True

async def unwrapped(argv, *_args, **_kwargs):
    return argv, None, False

backend._sandboxed_backend_argv = unwrapped

async def started(*args):
    print(await start(*args), flush=True)

http_front.start = started
asyncio.run(
    gatewayd.run_gatewayd(
        Path(sock),
        max_backends=8,
        idle_timeout_secs=300,
        stop_event=asyncio.Event(),
        target_resolver=lambda _key: (
            sys.executable, [fake, work + "/launches", work + "/callers"], {}, work
        ),
        owner_pid=int(owner),
        owner_port=1,
        http_listen_fd=int(listener),
    )
)
"""
_FAKE = Path(__file__).with_name("fake_pool_mcp_server.py")
_VERSION = "2025-06-18"
_INIT = {
    "protocolVersion": _VERSION,
    "capabilities": {},
    "clientInfo": {"name": "e", "version": "1"},
}


async def _daemon(tmp_path: Path, sock: str) -> Any:
    """Start one as ``GatewayManager`` starts gatewayd; answers once its front serves."""
    script = tmp_path / "daemon.py"
    script.write_text(_DAEMON, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    http_argv, fds = manager_http_regrant.spawn_args(sock)
    argv = [sys.executable, str(script), str(_FAKE), str(tmp_path), sock, str(os.getpid())]
    argv, stdin = manager_http_regrant.launch(argv, http_argv, env)
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=stdin, stdout=asyncio.subprocess.PIPE, env=env, pass_fds=fds
    )
    manager_http_regrant.note_spawned(sock, process)
    said = await finished(process.stdout.readline(), "the daemon's front")
    assert int(said) == http_listener.held_port(sock)
    return process


async def _chat(tmp_path: Path, sock: str, name: str) -> dict[str, Any]:
    """A chat's ``http`` element for the one server it declares."""
    argv = [
        "--server", "time", "--agent", "probe", "--target-command", sys.executable,
        "--target-args", str(_FAKE), "--work-dir", str(tmp_path), "--sandbox-mode", "off",
        "--poolable",
    ]  # fmt: skip
    stub = {
        "name": "time",
        "command": sys.executable,
        "args": ["-m", http_session.STUB_MODULE, *argv],
    }
    [element] = await http_session.serve_over_http(
        sock, os.getpid(), f"dashboard:{name}", f"stub-{name}", [stub]
    )
    assert element["type"] == "http"
    await name_no_rule(f"stub-{name}", name)
    return element


async def _post(
    element: dict[str, Any], method: str, params: Any, sid: str = ""
) -> tuple[int, str]:
    """``(status, session id)`` of one request on *element*."""
    headers = {h["name"]: h["value"] for h in element["headers"]}
    if sid:
        headers.update({"Mcp-Session-Id": sid, "MCP-Protocol-Version": _VERSION})
    body = {"jsonrpc": "2.0", "method": method, "params": params}
    if not method.startswith("notifications/"):
        body["id"] = 1
    async with aiohttp.ClientSession() as http:
        async with http.post(element["url"], json=body, headers=headers) as resp:
            await resp.read()
            return resp.status, resp.headers.get("Mcp-Session-Id", "")


@pytest.mark.asyncio
async def test_a_session_opened_right_before_a_kill_is_used_on_the_next_daemon(
    tmp_path, short_sock_dir
) -> None:
    sock = str(short_sock_dir / "gw.sock")
    opened: list[tuple[dict[str, Any], str]] = []
    process = await _daemon(tmp_path, sock)
    try:
        for name in ("first", "second", "third"):
            element = await _chat(tmp_path, sock, name)
            status, sid = await finished(_post(element, "initialize", _INIT), "the handshake")
            process.kill()
            assert status == 200 and sid
            opened.append((element, sid))
            await finished(process.wait(), "the daemon's end")
            process = await _daemon(tmp_path, sock)
            await http_session.regrant_after_restart(sock, process.pid)
            # What the engine sends next; a 404 to it would end its connect.
            goes_on = _post(element, "notifications/initialized", {}, sid)
            assert (await finished(goes_on, "the end of the connect"))[0] == 202
            for held, old in opened:
                used = _post(held, "tools/call", {"name": "x", "arguments": {}}, old)
                assert await finished(used, "a call on the old session") == (200, old)
        # Each call reached a server under its own chat's name.
        callers = Counter(recorded(str(tmp_path / "callers")))
        assert callers == {"dashboard:first": 3, "dashboard:second": 2, "dashboard:third": 1}
    finally:
        process.kill()
        await finished(process.wait(), "the last daemon's end")
