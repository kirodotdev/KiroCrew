"""``kirocrew-dashboard`` as a Strands Bot chat starts it, end to end.

The real server process calls ``session_status`` against a gateway that runs the real
``token_auth`` middleware and the real agent socket. Its parent is a process that made
itself non-dumpable before it started the server, as the Strands worker does once it
holds provider keys, so the gateway's ancestry check walks through such a parent.

Two halves, the sibling of ``test_agent_ipc_enforced_spawn_e2e.py``:

* ``masked``: the chain is launched through the real sandbox chokepoint with the mask
  Strands sessions get (``adapter_hidden_credential_dirs("strands")``), and the secret
  an unmasked child would read is on disk. It needs an OS sandbox backend and skips
  where the host has none.
* ``no-secret``: no sandbox and no secret on disk, so the child has nothing to read.
  It runs on every Linux host and holds the capability path and the non-dumpable
  parent where the mask cannot be applied.

In both, the server without a pickup is refused before any route runs, and with one it
redeems on the agent socket and is admitted as an internal caller for its session.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from aiohttp import web

from kiro_crew.agent_ipc_wire import GATEWAY_PID_ENV, PICKUP_ENV
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc and prctl"),
    pytest.mark.timeout(180),
]

_SECRET = "f" * 32
_SESSION = "dashboard:member-e2e-bot"
_TOKEN = "e2e-stub-token"
_SRC = str(Path(os.path.abspath(__file__)).parents[1] / "src")
_POLICY = "/api/session-tool-policy"
_STATUS = "/api/session-control/status"
_ROSTER_TEXT = "You have no sessions open or on record"

_SERVER = "from kiro_crew.mcp_dashboard import run_mcp_server; run_mcp_server()"

#: The Strands worker's place in the chain: PR_SET_DUMPABLE 0, then the server as its
#: child on the same stdio.
_WORKER = (
    "import ctypes, subprocess, sys\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "assert libc.prctl(4, 0, 0, 0, 0) == 0\n"
    "sys.exit(subprocess.run([sys.executable, '-B', '-c', sys.argv[1]]).returncode)\n"
)


def _src_spellings() -> tuple[str, ...]:
    """This tree's ``src`` under every spelling a mask may name it by."""
    real = os.path.realpath(_SRC)
    out = {_SRC, real}
    home = os.environ.get("HOME", "")
    real_home = os.path.realpath(home) if home else ""
    if real_home and real.startswith(real_home + os.sep):
        out.add(home + real[len(real_home) :])
    return tuple(sorted(out))


def _frames() -> bytes:
    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "e2e", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "session_status", "arguments": {}},
        },
    ]
    return b"".join(json.dumps(m).encode() + b"\n" for m in msgs)


def _call(argv: list[str], env: dict[str, str]) -> str:
    """Run the chain, send the frames, and return the ``tools/call`` result text."""
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
    )
    lines: queue.Queue[bytes] = queue.Queue()

    def _pump() -> None:
        # The only blocking read, on a daemon thread: killing the child ends it.
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            lines.put(raw)
        lines.put(b"")

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    try:
        assert proc.stdin is not None
        proc.stdin.write(_frames())
        proc.stdin.flush()
        while True:
            try:
                line = lines.get(timeout=default_timeout())
            except queue.Empty:
                raise AssertionError("server did not answer within the wait budget") from None
            if not line:
                raise AssertionError("server exited before answering")
            msg = json.loads(line)
            if msg.get("id") == 2:
                if "error" in msg:
                    return json.dumps(msg["error"])
                return "".join(c.get("text", "") for c in msg["result"]["content"])
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=default_timeout())
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=default_timeout())
        reader.join(timeout=default_timeout())


@pytest.mark.asyncio
@pytest.mark.parametrize("masked", [False, True], ids=["no-secret", "masked"])
async def test_a_strands_bot_chats_session_control_answers_only_by_capability(
    short_sock_dir, monkeypatch, masked
):
    from kiro_crew.agent_sdk.tool_gate import adapter_hidden_credential_dirs
    from kiro_crew.dashboard import agent_ipc
    from kiro_crew.dashboard.token_auth import token_auth_middleware
    from kiro_crew.sandbox import SandboxUnavailableError
    from kiro_crew.sandbox_spawn import sandboxed_spawn_argv_async

    home = short_sock_dir / "h"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(agent_ipc, "STORE", agent_ipc.CapabilityStore())
    monkeypatch.setattr(
        agent_ipc, "verify_session_token", lambda tok: _SESSION if tok == _TOKEN else ""
    )

    seen: list[dict] = []

    def _note(request: web.Request) -> None:
        seen.append(
            {
                "path": request.path,
                "internal_auth": bool(request.get("internal_auth")),
                "session": request.headers.get("X-Session-Key", ""),
                "agent_socket": request.get(agent_ipc.GRANT_KEY) is not None,
            }
        )

    async def policy(request: web.Request) -> web.Response:
        _note(request)
        return web.json_response({})

    async def status(request: web.Request) -> web.Response:
        _note(request)
        return web.json_response({"sessions": [], "tree": "complete", "history": "readable"})

    app = web.Application(
        middlewares=[
            token_auth_middleware(
                internal_paths=frozenset({_POLICY, _STATUS}), internal_secret=_SECRET
            )
        ]
    )
    app.router.add_get(_POLICY, policy)
    app.router.add_get(_STATUS, status)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    agent_path = await agent_ipc.start_agent_site(runner, port)
    try:
        assert agent_path is not None
        mask = adapter_hidden_credential_dirs("strands")
        assert str(home / "run") in mask and str(home / ".local_secret") in mask
        # What the launch file gives the server: the element's own env.
        env = {
            "HOME": os.environ.get("HOME", str(home)),
            "PATH": os.environ.get("PATH", ""),
            "LANG": "C.UTF-8",
            "KIROCREW_HOME": str(home),
            "KIROCREW_BOUND_PORT": str(port),
            "KIROCREW_SESSION_KEY": _SESSION,
            "KIROCREW_STUB_SESSION_TOKEN": _TOKEN,
            "KIROCREW_TELEMETRY_DISABLED": "1",
            "KIROCREW_LOCALOBS": "off",
            "PYTHONPATH": os.pathsep.join(_src_spellings()),
        }
        # -B: the chain imports this checkout, so it must not write bytecode there.
        argv = [sys.executable, "-B", "-c", _WORKER, _SERVER]
        if masked:
            # The credential an UNMASKED child would read: every place
            # read_local_secret looks. The mask is what keeps it from this chain.
            (home / "run").mkdir(exist_ok=True)
            for name in (f"gateway-{port}.secret", f"gateway-{port}-127.0.0.1.secret"):
                (home / "run" / name).write_text(_SECRET)
            (home / ".local_secret").write_text(_SECRET)
            try:
                wrapped = await sandboxed_spawn_argv_async(
                    argv,
                    env=env,
                    extra_hidden_dirs=mask,
                    # A window onto this tree, so the chain imports it.
                    extra_private_dirs=_src_spellings(),
                )
            except SandboxUnavailableError:
                pytest.skip("no OS sandbox backend on this host, so the mask cannot be applied")
            if wrapped[0][:3] == argv[:3]:
                pytest.skip("no OS sandbox backend on this host, so the mask cannot be applied")
            argv, env = wrapped[0], dict(wrapped[1])
        loop = asyncio.get_running_loop()

        before = await asyncio.wait_for(loop.run_in_executor(None, _call, argv, dict(env)), 120)
        assert _ROSTER_TEXT not in before, before
        assert seen == []

        # This test process is the session's root and the gateway that serves the socket.
        pickup = agent_ipc.issue_pickup(
            server="kirocrew-dashboard", session_token=_TOKEN, runtime_pid=os.getpid
        )
        with_pickup = {**env, PICKUP_ENV: pickup, GATEWAY_PID_ENV: str(os.getpid())}
        after = await asyncio.wait_for(loop.run_in_executor(None, _call, argv, with_pickup), 120)
        assert _ROSTER_TEXT in after, after
        assert seen and {row["path"] for row in seen} == {_POLICY, _STATUS}
        for row in seen:
            assert row == {
                "path": row["path"],
                "internal_auth": True,
                "session": _SESSION,
                "agent_socket": True,
            }
    finally:
        agent_ipc._BOUND_PATHS.discard(str(agent_path))
        await runner.cleanup()
