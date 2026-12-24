"""A runner chat's tool servers: run on the person's computer, carried to the runner.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A chat on a
runner pool" (its tool servers), and the contract in
``connected_servers.session_host_contract``.
"""

from __future__ import annotations

import asyncio
import json
import queue
import sys
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.lease_secret_contract import LEASE_SECRET_HEADER
from kiro_crew.connected_servers.runner_mcp_tunnel import PipeMcpTunnel, server_id
from kiro_crew.connected_servers.session_mcp_bridge import TOKEN_ENV
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_mcp import McpTunnels
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

# -- the pipe client's rewrite -------------------------------------------------------------


async def _no_emit(_params: dict[str, Any]) -> None:
    return None


def test_a_session_start_names_its_servers_by_id_and_keeps_their_commands_here() -> None:
    tunnel = PipeMcpTunnel(_no_emit)
    core = {
        "name": "kirocrew-core",
        "command": "/home/me/.venv/bin/python",
        "args": ["-m", "kiro_crew.mcp_gateway.stub"],
        "env": [{"name": "KIROCREW_SESSION_TOKEN", "value": "secret-token"}],
    }
    cron = {"name": "kirocrew-cron", "command": "/bin/cron-server", "args": [], "env": []}
    web = {"name": "docs", "type": "http", "url": "https://example.com/mcp", "headers": []}
    agent_server = {"command": "/opt/gh-mcp", "args": ["stdio"], "env": {"GH": "token"}}
    msg = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "session/new",
        "params": {
            "cwd": "/home/me/project",
            "mcpServers": [core, cron, web],
            "_meta": {"kiro": {"customAgents": [{"id": "a", "mcpServers": {"gh": agent_server}}]}},
        },
    }
    out = json.loads(tunnel.rewrite_line(json.dumps(msg).encode() + b"\n"))
    servers = out["params"]["mcpServers"]
    # A local-only server (cron) is left out; a remote one is carried like a stdio one.
    assert [s["name"] for s in servers] == ["kirocrew-core", "docs"]
    assert servers[1] == {
        "name": "docs",
        "command": contract.TUNNEL_COMMAND,
        "args": [server_id(web)],
        "env": [],
    }
    assert servers[0] == {
        "name": "kirocrew-core",
        "command": contract.TUNNEL_COMMAND,
        "args": [server_id(core)],
        "env": [],
    }
    gh = out["params"]["_meta"]["kiro"]["customAgents"][0]["mcpServers"]["gh"]
    assert gh == {"command": contract.TUNNEL_COMMAND, "args": [server_id(agent_server)], "env": {}}
    # Nothing of the local command or its environment crosses the wire.
    wire = json.dumps(out)
    assert "secret-token" not in wire and "/home/me/.venv" not in wire and "/opt/gh-mcp" not in wire
    assert "example.com" not in wire
    # Any other line passes byte for byte.
    prompt = b'{"jsonrpc":"2.0","id":5,"method":"session/prompt","params":{}}\n'
    assert tunnel.rewrite_line(prompt) == prompt


@pytest.mark.asyncio
async def test_a_remote_server_is_reached_from_this_computer_with_its_headers() -> None:
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    seen: list[str] = []

    async def mcp(request: web.Request) -> web.Response:
        seen.append(request.headers.get("Authorization", ""))
        msg = await request.json()
        return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}})

    app = web.Application()
    app.router.add_post("/mcp", mcp)
    async with TestServer(app, host="127.0.0.1") as site:
        emitted: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
        tunnel = PipeMcpTunnel(emitted.put)
        remote = {
            "name": "docs",
            "type": "http",
            "url": str(site.make_url("/mcp")),
            "headers": [{"name": "Authorization", "value": "Bearer local-only"}],
        }
        line = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "session/new",
            "params": {"mcpServers": [remote]},
        }
        tunnel.rewrite_line(json.dumps(line).encode())
        try:
            await tunnel.on_frame(
                {"channel": "c-1", "op": "open", "server": server_id(remote), "name": "docs"}
            )
            init = {"jsonrpc": "2.0", "id": 5, "method": "initialize", "params": {}}
            await tunnel.on_frame({"channel": "c-1", "op": "data", "line": json.dumps(init)})
            up = await asyncio.wait_for(emitted.get(), 30)
            assert up["op"] == "data" and json.loads(up["line"])["result"] == {"ok": True}
            assert seen == ["Bearer local-only"]
        finally:
            await tunnel.close()


@pytest.mark.asyncio
async def test_the_chats_identity_goes_to_the_servers_run_here_and_not_to_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared claude runtime names it in the request, for its MCP servers to inherit."""
    names = ("KIROCREW_STUB_SESSION_TOKEN", "KIROCREW_SESSION_KEY")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    server = tmp_path / "server.py"
    server.write_text(
        "import json, os, sys\n"
        "msg = json.loads(sys.stdin.readline())\n"
        f"seen = [os.environ.get(n) for n in {names!r}]\n"
        'print(json.dumps({"id": msg["id"], "result": seen}), flush=True)\n',
        encoding="utf-8",
    )
    entry = {"name": "kirocrew-work", "command": sys.executable, "args": [str(server)], "env": []}
    emitted: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
    tunnel = PipeMcpTunnel(emitted.put)
    ids = []
    try:
        for chat in ("chat-1", "chat-2"):
            env = {names[0]: f"token-{chat}", names[1]: f"dashboard:{chat}", "OTHER": "kept"}
            line = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "session/new",
                "params": {
                    "mcpServers": [entry],
                    "_meta": {"claudeCode": {"options": {"env": env}}},
                },
            }
            sent = tunnel.rewrite_line(json.dumps(line).encode())
            assert b"token-" not in sent and b"dashboard:" not in sent
            params = json.loads(sent)["params"]
            assert params["_meta"]["claudeCode"]["options"]["env"] == {"OTHER": "kept"}
            ids.append(params["mcpServers"][0]["args"][0])
        assert ids[0] != ids[1]
        for ident, chat in zip(ids, ("chat-1", "chat-2")):
            await tunnel.on_frame({"channel": chat, "op": "open", "server": ident, "name": "x"})
            await tunnel.on_frame({"channel": chat, "op": "data", "line": json.dumps({"id": 1})})
            up = await asyncio.wait_for(emitted.get(), 30)
            while up["op"] != "data":
                up = await asyncio.wait_for(emitted.get(), 30)
            assert json.loads(up["line"])["result"] == [f"token-{chat}", f"dashboard:{chat}"]
    finally:
        await tunnel.close()


def test_the_host_swaps_placeholders_for_its_bridge_and_drops_any_other_entry() -> None:
    tunnels = McpTunnels(LeaseShell("l-abc", Path("/tmp")), _no_send, lambda _k: None)
    tunnels.address = "tcp:127.0.0.1:4000"
    tunnels._server = object()  # type: ignore[assignment] -- listening, for the rewrite
    params = {
        "cwd": "/x",
        "mcpServers": [
            {
                "name": "kirocrew-core",
                "command": contract.TUNNEL_COMMAND,
                "args": ["m-1"],
                "env": [],
            },
            {"name": "raw", "command": "/home/me/bin/server", "args": [], "env": []},
        ],
        "_meta": {
            "kiro": {
                "customAgents": [
                    {
                        "mcpServers": {
                            "gh": {"command": contract.TUNNEL_COMMAND, "args": ["m-2"], "env": {}}
                        }
                    }
                ]
            }
        },
    }
    out = tunnels.rewrite("s-1", params)
    [core] = out["mcpServers"]
    assert core["name"] == "kirocrew-core"
    assert core["args"][-6:] == ["--session", "s-1", "--server", "m-1", "--name", "kirocrew-core"]
    assert core["env"] == [{"name": TOKEN_ENV, "value": tunnels.token}]
    gh = out["_meta"]["kiro"]["customAgents"][0]["mcpServers"]["gh"]
    assert gh["args"][-2:] == ["--name", "gh"] and gh["env"] == {TOKEN_ENV: tunnels.token}
    assert params["mcpServers"][0]["command"] == contract.TUNNEL_COMMAND  # not mutated


async def _no_send(_frame: dict[str, Any]) -> None:
    return None


# -- end to end: a harness on the runner calls a tool that runs on the computer ------------

#: A tool server: answers ``initialize`` and ``tools/call`` with what it was started with.
_FAKE_SERVER = r"""
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        out = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "t"}}
    elif msg.get("method") == "tools/call":
        out = {"content": [{"type": "text", "text": "ran here with " + os.environ["MARK"]}]}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}) + "\n")
    sys.stdout.flush()
"""

#: A harness that starts each MCP server it is given and calls its tool on each prompt.
_FAKE_HARNESS = r"""
import json, os, subprocess, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

servers = []
def call(proc, msg):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    proc.stdin.flush()
    if "id" in msg:
        return json.loads(proc.stdout.readline())

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        for entry in msg["params"]["mcpServers"]:
            env = dict(os.environ)
            env.update({e["name"]: e["value"] for e in entry["env"]})
            proc = subprocess.Popen([entry["command"], *entry["args"]], env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            call(proc, {"id": 1, "method": "initialize", "params": {}})
            call(proc, {"method": "notifications/initialized"})
            servers.append(proc)
        send({"id": msg["id"], "result": {"sessionId": "acp-1"}})
    elif method == "session/prompt":
        for n, proc in enumerate(servers):
            answer = call(proc, {"id": 10 + n, "method": "tools/call", "params": {"name": "t"}})
            text = answer.get("result", {}).get("content", [{}])[0].get("text") \
                or "error: " + answer.get("error", {}).get("message", "")
            send({"method": "session/update", "params": {"text": text}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
"""


async def _active_lease(w: World) -> tuple[dict[str, Any], dict[str, Any]]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "linux-1", LINUX)
    status, body, _ = await w.ada.post(
        "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
    )
    assert status == 201, body
    lease = {**body["lease"], "secret": lease_secret(body)}
    work = (await w.poll(runner["runner_token"]))["work"]
    await w.runner_call(
        "/runner/v1/report",
        runner["runner_token"],
        {"results": [{"id": i["id"], "ok": True} for i in work]},
    )
    return runner, lease


class _Pipe:
    """The runtime's side of the pipe client: lines in, lines out."""

    def __init__(self) -> None:
        self.inbox: "queue.Queue[bytes]" = queue.Queue()
        self.out: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
        self.loop = asyncio.get_running_loop()

    def read(self, _n: int) -> bytes:
        return self.inbox.get()

    def write(self, chunk: bytes) -> None:
        for line in chunk.splitlines():
            if line.strip():
                self.loop.call_soon_threadsafe(self.out.put_nowait, json.loads(line))

    def send(self, msg: dict[str, Any]) -> None:
        self.inbox.put(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")

    async def until(self, test: Any) -> dict[str, Any]:
        while True:
            msg = await asyncio.wait_for(self.out.get(), timeout=FALLBACK_TIMEOUT_SECS)
            if test(msg):
                return msg


@pytest.mark.asyncio
async def test_the_runner_harness_calls_a_tool_that_runs_on_the_persons_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import aiohttp

    from kiro_crew.connected_servers import runner_mcp_tunnel, runner_session
    from kiro_crew.connected_servers.runner_session import (
        PreparedRunnerSession,
        RunnerSessionRelay,
    )
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    harness = tmp_path / "fake_harness.py"
    harness.write_text(_FAKE_HARNESS, encoding="utf-8")
    server = tmp_path / "fake_server.py"
    server.write_text(_FAKE_SERVER, encoding="utf-8")
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "test"})
        assert status == 201, body
        member_token = str(body.get("secret") or body.get("token"))

        async def token_for(_server_id: str) -> str:
            return member_token

        monkeypatch.setattr(runner_session, "_token", token_for)
        folder = tmp_path / "lease"
        folder.mkdir()
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=lease["id"])))
        host = SessionHost(
            lease["id"],
            LeaseShell(lease["id"], folder),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [sys.executable, "-I", str(harness)],
        )
        base = str(w.client.make_url("/")).rstrip("/")
        prepared = PreparedRunnerSession(
            "srv",
            "Corp",
            base,
            lease["id"],
            "chat-1",
            "pool",
            lease_secret=lease["secret"][LEASE_SECRET_HEADER],
        )
        relay = RunnerSessionRelay(prepared, "claude", token=b"pipe-token")
        await relay.start()
        pipe = _Pipe()
        client = asyncio.ensure_future(
            runner_mcp_tunnel.pipe("127.0.0.1", relay.port, b"pipe-token", pipe.read, pipe.write)
        )
        async with aiohttp.ClientSession() as http:
            host.start(http)
            try:
                # The host leg dials in the background.
                await async_wait_until(lambda: host.ws is not None)
                entry = {
                    "name": "kirocrew-core",
                    "command": sys.executable,
                    "args": ["-I", str(server)],
                    "env": [{"name": "MARK", "value": "the-local-secret"}],
                }
                pipe.send({"id": 1, "method": "initialize", "params": {}})
                await pipe.until(lambda m: m.get("id") == 1)
                pipe.send(
                    {
                        "id": 2,
                        "method": "session/new",
                        "params": {"cwd": "/here", "mcpServers": [entry]},
                    }
                )
                made = await pipe.until(lambda m: m.get("id") == 2)
                assert made["result"]["sessionId"] == "acp-1"
                pipe.send({"id": 3, "method": "session/prompt", "params": {}})
                said = await pipe.until(lambda m: m.get("method") == "session/update")
                # The server ran here, with the environment only this computer held.
                assert said["params"]["text"] == "ran here with the-local-secret"
                await pipe.until(lambda m: m.get("id") == 3)
                history = (folder / ".kirocrew-host" / "history.jsonl").read_text("utf-8")
                assert "the-local-secret" in history  # the tool's own answer, echoed
                assert str(server) not in history  # never its command

            finally:
                client.cancel()
                await asyncio.gather(client, return_exceptions=True)
                await relay.close()
                await host.stop()


@pytest.mark.asyncio
async def test_a_tool_call_with_no_computer_to_carry_it_is_answered_at_once(
    tmp_path: Path,
) -> None:
    from kiro_crew.connected_servers import session_mcp_bridge

    tunnels = McpTunnels(LeaseShell("l-abc", tmp_path), _no_send, lambda _k: None)
    await tunnels.start(tmp_path)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-m",
            session_mcp_bridge.__name__,
            *tunnels.bridge_argv("s-1", "m-1", "kirocrew-core")[4:],
            env={TOKEN_ENV: tunnels.token},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{}}\n')
        await proc.stdin.drain()
        answer = json.loads(await asyncio.wait_for(proc.stdout.readline(), FALLBACK_TIMEOUT_SECS))
        assert answer["id"] == 7
        assert answer["error"]["message"].startswith("the computer this chat was started from")
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), FALLBACK_TIMEOUT_SECS)
    finally:
        await tunnels.stop()


@pytest.mark.asyncio
async def test_a_bridge_without_the_lease_key_is_turned_away(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    tunnels = McpTunnels(LeaseShell("l-abc", tmp_path), send, lambda _k: "k-1")
    await tunnels.start(tmp_path)
    try:
        port = int(tunnels.address.rsplit(":", 1)[1])
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        hello = {"token": "wrong", "session": "s-1", "server": "m-1"}
        writer.write(json.dumps(hello).encode() + b"\n")
        writer.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), FALLBACK_TIMEOUT_SECS) == b""
        assert sent == []
        writer.close()
    finally:
        await tunnels.stop()


@pytest.mark.asyncio
async def test_the_server_passes_tool_frames_and_tells_the_host_a_client_left(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "test"})
        token = str(body.get("secret") or body.get("token"))
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {token}", **lease["secret"]},
        )
        await client.send_str(
            json.dumps(
                {"type": "mcp", "session": "s-1", "channel": "c-1", "op": "data", "line": "{}"}
            )
        )
        got = json.loads((await asyncio.wait_for(host.receive(), FALLBACK_TIMEOUT_SECS)).data)
        assert got["type"] == "mcp" and got["client"].startswith("k-") and "env" not in got
        await client.close()
        left = json.loads((await asyncio.wait_for(host.receive(), FALLBACK_TIMEOUT_SECS)).data)
        assert left == {"type": "left", "client": got["client"]}
        await host.close()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a lease container runs on a POSIX runner")
async def test_a_container_lease_reaches_the_host_through_its_folder_however_deep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.connected_servers import session_mcp_bridge

    host_dir = tmp_path / ("deep-" * 30) / ".kirocrew-host"
    host_dir.mkdir(parents=True)
    shell = LeaseShell("l-abc", host_dir.parent, engine="docker", image="img")
    tunnels = McpTunnels(shell, _no_send, lambda _k: None)
    await tunnels.start(host_dir)
    try:
        # The container sees the lease's folder at its own path.
        assert tunnels.address == "unix:/workspace/.kirocrew-host/mcp.sock"
        assert tunnels.bridge_argv("s", "m", "n")[0] == "python3"
        real = host_dir / "mcp.sock"
        assert len(str(real)) > 104 and real.stat().st_mode & 0o077 == 0
        # The bridge reaches a deep socket from its folder; the cwd comes back after.
        monkeypatch.chdir(tmp_path)
        sock = session_mcp_bridge.connect(f"unix:{real}")
        sock.close()
    finally:
        await tunnels.stop()
