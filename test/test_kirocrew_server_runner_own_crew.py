"""A runner chat's own Kiro Crew: the gateway in its lease, and how a computer reaches it.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A runner chat's
own Kiro Crew", and the ``crew`` frames in ``connected_servers.session_host_contract``.
The gateway itself is stood in for by a small web app that answers the routes the
session host asks; everything between it and the computer is the real thing.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.connected_servers import lease_secrets, pool_client, runner_crew
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers import store
from kiro_crew.connected_servers.lease_secret_contract import LEASE_SECRET_HEADER
from kiro_crew.kirocrew_server.sandboxes import session_crew
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost
from kiro_crew.kirocrew_server.sandboxes.session_mcp import McpTunnels
from kiro_crew.kirocrew_server.sign_in_relay import PLACEHOLDER
from kiro_crew.testing.wait import async_wait_until, await_until

#: A harness that takes any conversation and asks permission when a prompt says so.
_HARNESS = r"""
import json, os, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method in ("session/new", "session/load"):
        send({"id": msg["id"], "result": {"sessionId": "acp-1", "modes": {}}})
    elif method == "session/prompt":
        send({"id": 900, "method": "session/request_permission", "params": {"options": []}})
        json.loads(sys.stdin.readline())
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
"""


class _Proc:
    """The gateway's program, as far as :class:`LeaseCrew` looks at it."""

    stdin = None
    returncode: int | None = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0


class _Gateway:
    """What the session host and a computer ask of a chat's own gateway."""

    def __init__(self) -> None:
        self.adopted: list[dict[str, Any]] = []
        self.busy = False
        self.starts = 0
        self.port = 0

    async def adopt(self, request: web.Request) -> web.Response:
        assert request.headers["X-Internal-Secret"] == "gw-secret"
        body = await request.json()
        self.adopted.append(body)
        return web.json_response({"slot": "runner-x", "session_key": "dashboard:k", "token": "t-1"})

    async def activity(self, _request: web.Request) -> web.Response:
        return web.json_response({"busy": self.busy})

    async def token(self, request: web.Request) -> web.Response:
        assert request.headers["X-Local-Secret"] == "gw-secret"
        return web.json_response({"token": "signed-" + request.query.get("ttl", "")})

    async def big(self, _request: web.Request) -> web.Response:
        return web.Response(body=b"x" * 700_000)

    async def launch(self, crew: Any, _harness: str, _about: dict[str, Any]) -> Any:
        self.starts += 1
        crew._proc = _Proc()
        servers = {
            "kirocrew-core": {"command": "kirocrew", "args": ["mcp-core"]},
            "kirocrew-dashboard": {"command": "kirocrew", "args": ["mcp-dashboard"]},
        }
        return session_crew._Gateway(
            self.port, "gw-secret", servers, "/lease/crew", "http://127.0.0.1:7"
        )


@pytest_asyncio.fixture
async def gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Gateway]:
    made = _Gateway()
    app = web.Application()
    app.router.add_post("/api/runner-host/adopt", made.adopt)
    app.router.add_get("/api/runner-host/activity", made.activity)
    app.router.add_get("/api/token/local", made.token)
    app.router.add_get("/big", made.big)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    made.port = runner.addresses[0][1]

    async def launch(self: Any, harness: str, about: dict[str, Any]) -> Any:
        return await made.launch(self, harness, about)

    monkeypatch.setattr(session_crew.LeaseCrew, "_launch", launch)
    yield made
    await runner.cleanup()


class _Trial:
    """One lease on the real server, its real session host, and Ada's client legs."""

    def __init__(self, w: World, lease: dict[str, Any], token: str, host: SessionHost) -> None:
        self.w, self.lease, self.token, self.host = w, lease, token, host

    async def leg(self) -> aiohttp.ClientWebSocketResponse:
        return await self.w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=self.lease["id"]),
            headers={"Authorization": f"Bearer {self.token}", **self.lease["secret"]},
        )


@pytest_asyncio.fixture
async def trial(tmp_path: Path, gateway: _Gateway) -> AsyncIterator[_Trial]:
    harness = tmp_path / "harness.py"
    harness.write_text(_HARNESS, encoding="utf-8")
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        enroll = await enroll_token(w, pool["id"])
        runner = await w.enroll(enroll["secret"], "linux-1", LINUX)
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
        status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "pc"})
        assert status == 201, body
        folder = tmp_path / "lease" / "work"
        folder.mkdir(parents=True)
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=lease["id"])))
        host = SessionHost(
            lease["id"],
            LeaseShell(lease["id"], folder),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [sys.executable, "-I", str(harness)],
        )
        async with aiohttp.ClientSession() as http:
            host.start(http)
            try:
                await async_wait_until(lambda: host.ws is not None and host.mcp.address)
                yield _Trial(w, lease, str(body["secret"]), host)
            finally:
                await host.stop()


def _is_ask(frame: dict[str, Any]) -> bool:
    return frame["type"] == "acp" and frame["msg"].get("method") == "session/request_permission"


async def _until(ws: Any, test: Any) -> dict[str, Any]:
    while True:
        frame = json.loads(
            (await await_until(asyncio.ensure_future(ws.receive()), what="a frame")).data
        )
        if test(frame):
            return dict(frame)


def _acp(n: int, method: str, params: dict[str, Any], **extra: Any) -> str:
    msg = {"jsonrpc": "2.0", "id": n, "method": method, "params": params}
    about = {"title": "Plan", "agent": "kirocrew", "mode": "trust"}
    return json.dumps(
        {"type": "acp", "session": "s-1", "harness": "claude", "crew": about, "msg": msg, **extra}
    )


def _placeholder(name: str) -> dict[str, Any]:
    return {"name": name, "command": contract.TUNNEL_COMMAND, "args": ["m-" + name], "env": []}


async def _start_chat(ws: Any) -> None:
    await ws.send_str(_acp(1, "initialize", {}))
    await _until(ws, lambda f: f["type"] == "acp" and f["msg"].get("id") == 1)
    servers = [_placeholder("kirocrew-core"), _placeholder("kirocrew-dashboard")]
    await ws.send_str(_acp(2, "session/new", {"cwd": "/pc", "mcpServers": servers}))
    await _until(ws, lambda f: f["type"] == "acp" and f["msg"].get("id") == 2)


@pytest.fixture
def signed_in(trial: _Trial, monkeypatch: pytest.MonkeyPatch) -> str:
    """This computer, connected to the trial's server; the row's ``runner_lease``."""
    base = str(trial.w.client.make_url("/")).rstrip("/")
    row = {"id": "srv", "url": base, "name": "Corp"}
    conn = store.Connection(trial.token, "t", "Ada", "ada@corp.example")
    monkeypatch.setattr(store, "server", lambda sid: row if sid == "srv" else None)
    monkeypatch.setattr(store, "connection", lambda _sid: conn)
    monkeypatch.setattr(
        lease_secrets, "recall", lambda _u, _l: trial.lease["secret"][LEASE_SECRET_HEADER]
    )
    return runner_crew.lease_ref("srv", trial.lease["id"])


# -- the lease's side -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_chat_that_asks_gets_its_tools_from_its_own_kiro_crew(
    trial: _Trial, gateway: _Gateway
) -> None:
    ws = await trial.leg()
    await _start_chat(ws)
    await ws.send_str(json.dumps({"type": "hello"}))
    state = await _until(ws, lambda f: f["type"] == "state" and f.get("crew_running"))
    assert state["crew"] is True  # this server passes the streams on
    # Asked again once the harness opened the conversation, before the chat may prompt.
    body, opened = gateway.adopted
    assert (body["conversation"], opened["conversation"]) == ("", "acp-1")
    assert (body["title"], body["agent"], body["mode"]) == ("Plan", "kirocrew", "trust")
    assert body["session"] == "s-1" and body["connect"] == trial.host.mcp.address
    servers = {e["name"]: e for e in trial.host.sessions["s-1"].mcp_servers}
    assert set(servers) == {
        "kirocrew-core",
        "kirocrew-dashboard",
        contract.CLIENT_TOOLS_SERVER,
    }
    dashboard = servers["kirocrew-dashboard"]
    # Behind the module that sends what only the person's computer can do there.
    assert "kiro_crew.connected_servers.computer_tools" in dashboard["args"]
    assert dashboard["args"][-3:] == ["--", "kirocrew", "mcp-dashboard"]
    env = {e["name"]: e["value"] for e in dashboard["env"]}
    assert env["KIROCREW_STUB_SESSION_TOKEN"] == "t-1"
    assert env["KIROCREW_SESSION_KEY"] == "dashboard:k"
    await ws.close()


@pytest.mark.asyncio
async def test_a_chat_that_says_nothing_of_itself_keeps_its_tools_on_the_computer(
    trial: _Trial, gateway: _Gateway
) -> None:
    ws = await trial.leg()
    msg = {"jsonrpc": "2.0", "id": 1, "method": "session/new"}
    msg["params"] = {"cwd": "/pc", "mcpServers": [_placeholder("kirocrew-core")]}
    await ws.send_str(
        json.dumps({"type": "acp", "session": "s-1", "harness": "claude", "msg": msg})
    )
    await _until(ws, lambda f: f["type"] == "acp" and f["msg"].get("id") == 1)
    [core] = trial.host.sessions["s-1"].mcp_servers
    assert "session_mcp_bridge" in " ".join(core["args"])
    assert gateway.starts == 0
    await ws.close()


@pytest.mark.asyncio
async def test_new_secrets_reach_the_threads_of_a_running_chat(
    trial: _Trial, gateway: _Gateway
) -> None:
    ws = await trial.leg()
    await _start_chat(ws)
    assert "FOO" not in gateway.adopted[-1]["env"]
    status, body, _ = await trial.w.ada.post(
        "/api/v1/me/secrets",
        {"name": "foo", "kind": "env", "fields": {"variable": "FOO", "value": "bar"}},
    )
    assert status == 201, body
    seen = len(gateway.adopted)
    await ws.send_str(_acp(3, "session/prompt", {}))
    ask = await _until(ws, _is_ask)
    assert len(gateway.adopted) > seen and gateway.adopted[-1]["env"]["FOO"] == "bar"
    answer = {"jsonrpc": "2.0", "id": ask["msg"]["id"], "result": {}}
    await ws.send_str(json.dumps({"type": "acp", "session": "s-1", "msg": answer}))
    await _until(ws, lambda f: f["type"] == "acp" and f["msg"].get("id") == 3)
    await ws.close()


@pytest.mark.asyncio
async def test_the_chats_kiro_crew_works_signed_in_without_the_sign_in(
    trial: _Trial, gateway: _Gateway
) -> None:
    status, body, _ = await trial.w.ada.request(
        "PUT",
        "/api/v1/me/harness-sign-ins/claude",
        json_body={"env": {"ANTHROPIC_API_KEY": "sk-ada"}},
    )
    assert status == 200, body
    ws = await trial.leg()
    await _start_chat(ws)
    assert gateway.adopted[-1]["env"] == {
        "ANTHROPIC_API_KEY": PLACEHOLDER,
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:7/claude",
    }
    await ws.close()


@pytest.mark.asyncio
async def test_work_the_chat_started_keeps_its_lease_from_going_idle(
    trial: _Trial, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await trial.leg()
    await _start_chat(ws)
    assert await trial.host.crew.busy() is False
    gateway.busy = True
    assert await trial.host.crew.busy() is True
    trial.host._crew_busy = True
    await trial.host._send_state()
    state = await _until(ws, lambda f: f["type"] == "state" and f.get("crew_busy"))
    assert not any(s["running"] for s in state["sessions"].values())
    await ws.close()


def test_kiro_crews_servers_run_in_the_lease_and_any_other_stays_a_bridge() -> None:
    async def send(_frame: dict[str, Any]) -> None:
        return None

    tunnels = McpTunnels(LeaseShell("l-abc", Path("/tmp")), send, lambda _k: None)
    tunnels.address = "tcp:127.0.0.1:4000"
    tunnels._server = object()  # type: ignore[assignment] -- listening, for the rewrite
    own = {
        name: {"command": "kirocrew", "args": [name], "env": {"KIROCREW_HOME": "/h"}}
        for name in ("kirocrew-core", "kirocrew-cron")
    }
    servers = [_placeholder(n) for n in ("kirocrew-core", "kirocrew-cron", "github")]
    out = {e["name"]: e for e in tunnels.rewrite("s-1", {"mcpServers": servers}, own)["mcpServers"]}
    assert out["kirocrew-cron"]["command"] == "kirocrew"
    # The core server runs here too, beside a way to the person for the few tools
    # that need them.
    assert out["kirocrew-core"]["args"][-3:] == ["--", "kirocrew", "kirocrew-core"]
    assert "session_mcp_bridge" in " ".join(out["github"]["args"])
    reach = out[contract.CLIENT_TOOLS_SERVER]["args"]
    assert "kirocrew-core=m-kirocrew-core" in reach and "kirocrew-cron=m-kirocrew-cron" in reach


# -- the computer's side --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_computer_reads_the_chats_kiro_crew_through_a_local_port(
    trial: _Trial, signed_in: str, free_port: int
) -> None:
    from kiro_crew.instances.runner_tunnel import RunnerTunnel
    from kiro_crew.instances.ssh_tunnel_manager_child import TunnelState

    ws = await trial.leg()
    await _start_chat(ws)
    ended: list[str] = []
    tunnel = RunnerTunnel(
        "runner-1", "", free_port, 5476, runner_lease=signed_in, on_exit=ended.append
    )
    assert await tunnel.start() is True, tunnel.status.error
    assert tunnel.pid is None
    assert await tunnel.mint({"ttl": "20h"}) == "signed-20h"
    async with aiohttp.ClientSession() as http:
        async with http.get(f"http://127.0.0.1:{free_port}/big") as answer:
            assert len(await answer.read()) == 700_000
    # The stream's client is nobody to ask: a permission ask goes to the chat's own.
    await ws.send_str(_acp(3, "session/prompt", {}))
    await _until(ws, _is_ask)
    assert len(trial.host.clients) == 1
    await trial.host.stop()

    async def refused() -> bool:
        try:
            await tunnel.mint({})
        except ConnectionError:
            return True
        return False

    await async_wait_until(refused, describe=lambda: "a stopped runner still signs in")
    await tunnel.stop()
    assert tunnel.status.state != TunnelState.CONNECTED and ended == []
    await ws.close()


@pytest_asyncio.fixture
async def free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state, code",
    [("held", "runner_asleep"), ("ended", "runner_ended"), ("active", "")],
)
async def test_a_lease_off_its_runner_is_never_dialed(
    monkeypatch: pytest.MonkeyPatch, state: str, code: str, free_port: int
) -> None:
    """Attaching would wake a sleeping runner, so only the chat itself does that."""
    from kiro_crew.connected_servers import runner_session
    from kiro_crew.instances.runner_tunnel import RunnerTunnel

    row = {"id": "srv", "url": "http://127.0.0.1:1", "name": "Corp"}
    monkeypatch.setattr(store, "server", lambda _s: row)
    monkeypatch.setattr(store, "connection", lambda _s: store.Connection("t", "t", "A", "a@b"))
    monkeypatch.setattr(lease_secrets, "recall", lambda _u, _l: None)
    dialed: list[str] = []

    async def get_lease(_url: str, _token: str, _lease: str) -> dict[str, Any]:
        return {"state": state}

    async def client_leg(*args: Any) -> Any:
        dialed.append(args[3])
        raise OSError("refused")

    monkeypatch.setattr(pool_client, "get_lease", get_lease)
    monkeypatch.setattr(runner_session, "client_leg", client_leg)
    tunnel = RunnerTunnel("runner-1", "", free_port, 5476, runner_lease="srv/l-1")
    assert await tunnel.start() is False
    assert tunnel.status.error_code == code and tunnel.status.error
    assert dialed == (["l-1"] if state == "active" else [])


def test_the_computers_governance_goes_with_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    assert runner_crew.policy_files() == {}
    (tmp_path / "security_policy.json").write_text('{"a": 1}', encoding="utf-8")
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "p.json").write_text("{}", encoding="utf-8")
    assert runner_crew.policy_files() == {
        "security_policy.json": '{"a": 1}',
        "profiles": {"p.json": "{}"},
    }
    # One that cannot be read whole stops the start rather than being left out.
    (tmp_path / "denied_commands.json").write_bytes(b"x" * (runner_crew._MAX_POLICY_BYTES + 1))
    with pytest.raises(OSError):
        runner_crew.policy_files()


# -- a shared folder ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_shared_folders_lease_never_takes_crew_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.kirocrew_server import folders

    session = SimpleNamespace(id="fs-1", folder_id="f-1")

    class Store:
        async def call(self, function: Any, *args: Any) -> Any:
            return function(*args)

        def folder_for_lease(self, lease_id: str) -> Any:
            return SimpleNamespace(id="f-1") if lease_id == "l-shared" else None

        def folder_session(self, _key: str) -> Any:
            return session

    async def fallback(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(folders, "may_open", lambda *_args: True)
    monkeypatch.setattr(folders.ids, "FOLDER_SESSION_RE", re.compile("fs-1"))
    ctx: Any = SimpleNamespace(store=Store())
    admit = folders.admit_for(ctx, fallback)
    shared, own = SimpleNamespace(id="l-shared"), SimpleNamespace(id="l-own")
    crew = {"type": contract.TYPE_CREW, "op": contract.CREW_OPEN}
    assert await admit(shared, None, dict(crew)) is False
    assert await admit(own, None, dict(crew)) is True
    turn = {"type": "acp", "session": "fs-1", contract.FIELD_CREW: {"title": "x"}, "msg": {}}
    assert await admit(shared, None, turn) is True
    assert contract.FIELD_CREW not in turn  # so its host starts no gateway


@pytest.mark.asyncio
async def test_a_chat_that_keeps_its_tools_here_gets_them_back_from_the_runner(
    trial: _Trial, gateway: _Gateway
) -> None:
    ws = await trial.leg()
    await _start_chat(ws)
    session = trial.host.sessions["s-1"]
    first = session.proc

    def tools() -> dict[str, str]:
        return {e["name"]: " ".join(e["args"]) for e in session.mcp_servers}

    assert tools()["kirocrew-dashboard"].endswith("-- kirocrew mcp-dashboard")
    params = {"sessionId": "acp-1", "mcpServers": [_placeholder("kirocrew-dashboard")]}
    for n in (3, 4):
        msg = {"jsonrpc": "2.0", "id": n, "method": "session/load", "params": params}
        frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}
        await ws.send_str(json.dumps({**frame, contract.FIELD_TOOLS: contract.TOOLS_COMPUTER}))
        await _until(ws, lambda f, n=n: f["type"] == "acp" and f["msg"].get("id") == n)
        if n == 3:
            second = session.proc
    assert set(tools()) == {"kirocrew-dashboard"}
    assert "session_mcp_bridge" in tools()["kirocrew-dashboard"]
    # The same conversation, opened again once.
    assert session.acp_session == "acp-1" and second is not first
    assert session.proc is second
    await ws.close()


# -- the rows on the computer ---------------------------------------------------------------


class _Manager:
    def __init__(self) -> None:
        self.connected: list[str] = []
        self.states: dict[str, Any] = {}

    def status(self, iid: str) -> Any:
        return self.states.get(iid)

    async def connect(self, iid: str, *, only_if_intended: bool = False) -> None:
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState

        assert only_if_intended
        self.connected.append(iid)
        self.states[iid] = SimpleNamespace(state=TunnelState.CONNECTED)

    async def disconnect(self, iid: str) -> None:
        self.states.pop(iid, None)


@pytest.fixture
def rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.dashboard import runner_crew_rows
    from kiro_crew.instances.registry import InstancesRegistry

    slot = SimpleNamespace(
        key="chat-1", display_title="Plan the release", agent="kirocrew", linked_session_key=""
    )
    refreshed: list[str] = []
    state = SimpleNamespace(
        _slots={"chat-1": slot},
        _background_tasks=set(),
        instances_registry=InstancesRegistry(tmp_path / "instances.json"),
        instances_manager=_Manager(),
        push_refresh=refreshed.append,
    )
    leases = {"srv/l-1": "active"}

    async def lease_state(ref: str) -> str:
        return leases.get(ref, "")

    monkeypatch.setattr(runner_crew_rows, "_lease_state", lease_state)
    made = runner_crew_rows.RunnerCrewRows(state)  # type: ignore[arg-type]
    monkeypatch.setattr(made, "_slot", lambda _key: slot)
    return SimpleNamespace(it=made, state=state, slot=slot, leases=leases, refreshed=refreshed)


async def _settle(state: Any) -> None:
    while state._background_tasks:
        await asyncio.gather(*list(state._background_tasks))
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_serving_chat_gets_one_connected_row_that_follows_its_title(rows: Any) -> None:
    for _ in range(3):  # every state frame says it again
        rows.it.serving("dashboard:chat-1", "srv", "l-1")
    await _settle(rows.state)
    [row] = rows.state.instances_registry.list()
    assert (row.name, row.connection_method) == ("Plan the release", "runner")
    assert row.runner_lease == "srv/l-1" and row.was_connected
    assert rows.state.instances_manager.connected == [row.id]
    assert rows.refreshed == ["instances"]
    rows.slot.display_title = "Ship it"
    rows.it.serving("dashboard:chat-1", "srv", "l-1")
    await _settle(rows.state)
    [again] = rows.state.instances_registry.list()
    assert (again.id, again.name) == (row.id, "Ship it")
    assert rows.state.instances_manager.connected == [row.id]


@pytest.mark.asyncio
async def test_a_row_the_person_disconnected_is_left_alone(rows: Any) -> None:
    rows.it.serving("dashboard:chat-1", "srv", "l-1")
    await _settle(rows.state)
    [row] = rows.state.instances_registry.list()
    rows.state.instances_registry.update(row.id, was_connected=False)
    rows.state.instances_manager.states.clear()
    rows.it.serving("dashboard:chat-1", "srv", "l-1")
    await _settle(rows.state)
    assert rows.state.instances_manager.connected == [row.id]


@pytest.mark.asyncio
async def test_a_restart_drops_ended_leases_and_connects_the_rest(rows: Any) -> None:
    for lease in ("l-1", "l-2", "l-3"):
        rows.leases[f"srv/{lease}"] = "active"
        rows.it.serving("dashboard:chat-1", "srv", lease)
        await _settle(rows.state)
    manager = rows.state.instances_manager
    manager.states.clear()
    manager.connected.clear()
    rows.leases.update({"srv/l-2": "ended", "srv/l-3": "held"})
    await rows.it.revive()
    left = {r.runner_lease: r.id for r in rows.state.instances_registry.list()}
    assert set(left) == {"srv/l-1", "srv/l-3"}
    assert manager.connected == [left["srv/l-1"]]  # a sleeping one is not woken


class _Tree:
    def ensure_seeded(self) -> None:
        return None


@pytest.fixture
def kept(rows: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A chat started after runners had a Kiro Crew, on a lease, with nothing here."""
    from kiro_crew import session_environment, work_ledger
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.crew_log import emit
    from kiro_crew.crew_log import session_tree_projection as tree

    choices = SessionEnvironmentChoices(tmp_path / "choices.json")
    lease = {"server": "srv", "pool": "p", "lease": "l-1"}
    choices.set("dashboard:chat-1", "srv--p", "connected_server_pool", placement=lease)
    monkeypatch.setattr(session_environment, "_choices", lambda: choices)
    rows.slot._created_by = ""
    boards: dict[str, Any] = {}
    children: dict[str, tuple[str, ...]] = {}
    monkeypatch.setattr(work_ledger, "read_conductor", lambda key, strict: boards.get(key))
    monkeypatch.setattr(emit, "enabled", lambda: True)
    monkeypatch.setattr(tree, "projection", _Tree)
    monkeypatch.setattr(tree, "created_children", lambda key: children.get(key, ()))
    rows.choices, rows.boards, rows.children = choices, boards, children
    rows.keeps = lambda: rows.it.keeps("dashboard:chat-1", "srv", "l-1")
    return rows


@pytest.mark.asyncio
async def test_a_chat_with_nothing_here_is_the_runners_for_good(kept: Any) -> None:
    assert await kept.keeps() is False
    placement = kept.choices.placement("dashboard:chat-1")
    assert (placement["tools"], placement["lease"]) == ("runner", "l-1")
    kept.boards["chat-1"] = object()  # made here later, through the computer's tools
    assert await kept.keeps() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["board", "thread", "open thread", "worker", "unread"])
async def test_a_chat_with_records_here_keeps_its_tools_here(
    kept: Any, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import work_ledger

    def unreadable(*_a: Any, **_k: Any) -> Any:
        raise OSError("busy")

    if why == "board":
        kept.boards["chat-1"] = object()
    elif why == "thread":
        kept.children["chat-1"] = ("chat-2",)
    elif why == "open thread":
        kept.state._slots["chat-2"] = SimpleNamespace(key="chat-2", _created_by="chat-1")
    elif why == "worker":
        kept.slot._created_by = "chat-0"
    else:
        monkeypatch.setattr(work_ledger, "read_conductor", unreadable)
    kept.it.serving("dashboard:chat-1", "srv", "l-1")
    await _settle(kept.state)
    assert await kept.keeps() is True
    assert "tools" not in kept.choices.placement("dashboard:chat-1")
    # The empty Kiro Crew on its runner is not listed.
    assert kept.state.instances_registry.list() == []


@pytest.mark.asyncio
async def test_the_relay_says_where_the_chats_tools_are(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.acp import remote_engine
    from kiro_crew.connected_servers import runner_engine, runner_session

    monkeypatch.setattr(runner_crew, "policy_files", dict)
    monkeypatch.setattr(remote_engine, "set_remote_engine", lambda *_a: None)
    made: list[Any] = []

    async def start(self: Any) -> int:
        made.append(self)
        return 0

    monkeypatch.setattr(runner_session.RunnerSessionRelay, "start", start)
    about = {"title": "Plan", "agent": "kirocrew", "mode": "normal"}
    prepared = runner_session.PreparedRunnerSession("srv", "Corp", "u", "l-1", "dashboard:k", "p")
    runtime = SimpleNamespace(acp_backend="claude", _process=object(), is_alive=lambda: False)
    for here in (True, False):

        async def keeps(*asked: str, here: bool = here) -> bool:
            assert asked == ("dashboard:k", "srv", "l-1")
            return here

        runner_crew.install(lambda _k: dict(about), None, keeps)
        await runner_engine.attach_runner_engine(runtime, prepared, "dashboard:k")
        frame = made[-1]._frame({"id": 1, "method": "session/load"})
        assert (contract.FIELD_CREW in frame) is not here
        assert frame.get(contract.FIELD_TOOLS) == ("computer" if here else None)


def test_the_dashboard_starts_with_the_rows_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The startup hook reads its names from ``dashboard.server``, as its siblings do."""
    from kiro_crew.dashboard import server

    assert server.RunnerCrewRows is not None and server.RUNNER_METHOD == "runner"


def test_a_runner_row_is_never_added_by_hand(tmp_path: Path) -> None:
    from kiro_crew.instances.registry import InstancesRegistry, InvalidInstanceError

    reg = InstancesRegistry(tmp_path / "instances.json")
    with pytest.raises(InvalidInstanceError):
        reg.add(name="x", connection_method="runner")
    made = reg.add(name="x", connection_method="runner", runner_lease="srv/l-1")
    assert InstancesRegistry(tmp_path / "instances.json").get(made.id).runner_lease == "srv/l-1"


@pytest.mark.asyncio
async def test_runner_chats_are_listed_apart_from_the_persons_crews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from instances_helpers import _body, _ConnectedMgr, _enable, _FakeReq, _State

    from kiro_crew.dashboard import handlers_instances as handlers
    from kiro_crew.instances.registry import InstancesRegistry

    _enable(tmp_path, monkeypatch)
    reg = InstancesRegistry(tmp_path / "instances.json")
    reg.add(name="box", ssh_host="box")
    reg.add(name="Plan", connection_method="runner", runner_lease="srv/l-1")
    body = _body(await handlers.api_instances_list(_FakeReq(_State(reg, _ConnectedMgr([])))))
    assert [i["name"] for i in body["instances"]] == ["box"]
    assert [i["name"] for i in body["runner_chats"]] == ["Plan"]


# -- the gateway in the lease ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_secret_taken_back_leaves_the_gateway_and_restarts_its_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    from kiro_crew.connected_servers import hosted_sessions
    from kiro_crew.dashboard.handlers import runner_host

    monkeypatch.setattr(runner_host, "_GIVEN", {})
    hosted = hosted_sessions.HostedSession("dashboard:k", "s-1", "tcp:x", "key")
    monkeypatch.setattr(hosted_sessions, "HOSTED", {"dashboard:k": hosted})
    for name in ("RC_A", "RC_B"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    reset: list[list[str]] = []

    class Sessions:
        async def refresh_defaults(self) -> None:
            return None

        async def reset_after_turns(self, keys: list[str]) -> None:
            reset.append(keys)

        def session_keys(self) -> frozenset[str]:
            return frozenset({"dashboard:k", "dashboard:chat-2"})

    state: Any = SimpleNamespace(sessions=Sessions())
    await runner_host._take_env(state, {"RC_A": "1", "RC_B": "1"})
    await runner_host._take_env(state, {"RC_A": "1", "RC_B": "1"})
    assert reset == [] and os.environ["RC_B"] == "1"
    await runner_host._take_env(state, {"RC_A": "2"})
    # The chat's own conversation is the host's to restart.
    assert reset == [["dashboard:chat-2"]]
    assert os.environ["RC_A"] == "2" and "RC_B" not in os.environ
    await runner_host._take_env(state, {})


@pytest.mark.asyncio
async def test_a_runner_chat_has_a_log_for_its_board_before_any_turn_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.crew_log import emit
    from kiro_crew.crew_log.resolve import unit_for_client, unit_for_session_key
    from kiro_crew.dashboard import chat_runner  # noqa: F401 -- binds the log helpers
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.handlers import runner_host
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("runner-s-1")
    key = effective_session_key(slot)
    live: dict[str, Any] = {}

    class Sessions:
        def get_provider(self, asked: str) -> Any:
            return live.get(asked)

        def mapped_sid(self, _key: str) -> str:
            return ""

    async def slot_for(*_a: Any) -> Any:
        return slot

    async def nothing(*_a: Any) -> str:
        return "t"

    monkeypatch.setattr(runner_host, "_slot_for", slot_for)
    for name in ("_set_mode", "_identity", "_take_env"):
        monkeypatch.setattr(runner_host, name, nothing)
    opened: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(emit, "enabled", lambda: True)
    monkeypatch.setattr(emit, "slot_previous_store", lambda _k: ("", True, True))
    monkeypatch.setattr(emit, "on_session_opened", lambda sid, **kw: opened.append((sid, kw)))
    state: Any = SimpleNamespace(sessions=Sessions())

    async def adopt(conversation: str) -> None:
        body = {"session": "s-1", "connect": "tcp:x", "key": "k", "conversation": conversation}

        async def read(_request: Any) -> Any:
            return body, None

        monkeypatch.setattr(runner_host, "read_bounded_json", read)

        class Request(dict):  # type: ignore[type-arg]
            app = {"state": state}

        answer = await runner_host.api_runner_host_adopt(Request(internal_auth=True))  # type: ignore[arg-type]
        assert answer.status == 200

    await adopt("")
    assert opened == [] and unit_for_session_key(state.sessions, key) == ""
    await adopt("acp-1")
    await adopt("acp-1")
    [(sid, said)] = opened
    assert (sid, said["slot"], said["session_key"]) == ("acp-1", "runner-s-1", key)
    assert said["resumed"] is False
    # The board's routes name the chat by its slot, other callers by its session key.
    assert unit_for_session_key(state.sessions, "runner-s-1") == "acp-1"
    assert unit_for_session_key(state.sessions, key) == "acp-1"
    assert unit_for_client(None, key) == "acp-1"
    # Started over: its next log follows the first.
    await adopt("acp-2")
    assert (opened[-1][0], opened[-1][1]["previous_sid"]) == ("acp-2", "acp-1")
    # A runtime attached here names its own.
    live[key] = SimpleNamespace(session_id="acp-live")
    assert unit_for_session_key(state.sessions, "runner-s-1") == "acp-live"


@pytest.mark.asyncio
async def test_a_restarted_gateway_takes_a_chats_log_up_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import runner_host

    calls: list[bool] = []

    async def open_log(*_a: Any, resumed: bool) -> None:
        calls.append(resumed)

    async def slot_for(*_a: Any) -> Any:
        return SimpleNamespace(key="runner-s-1", linked_session_key="")

    async def nothing(*_a: Any) -> str:
        return "t"

    async def read(_request: Any) -> Any:
        return {"session": "s-1", "connect": "tcp:x", "key": "k", "conversation": "acp-1"}, None

    monkeypatch.setattr(runner_host, "_open_log", open_log)
    monkeypatch.setattr(runner_host, "_slot_for", slot_for)
    monkeypatch.setattr(runner_host, "read_bounded_json", read)
    for name in ("_set_mode", "_identity", "_take_env"):
        monkeypatch.setattr(runner_host, name, nothing)

    class Request(dict):  # type: ignore[type-arg]
        app = {"state": SimpleNamespace()}

    for _ in range(2):
        await runner_host.api_runner_host_adopt(Request(internal_auth=True))  # type: ignore[arg-type]
    assert calls == [True]


@pytest.mark.asyncio
async def test_only_the_session_host_may_hand_over_a_chat() -> None:
    from kiro_crew.dashboard.handlers import runner_host

    request: Any = {}
    assert (await runner_host.api_runner_host_adopt(request)).status == 403
    assert (await runner_host.api_runner_host_activity(request)).status == 403


def test_the_lease_gateway_answers_to_the_computers_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.connected_servers import lease_gateway

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    policy = {
        "security_policy.json": '{"version": 1}',
        "profiles": {"a.json": "{}", "../b.json": "{}", ".c.json": "{}"},
        "config.json": '{"nope": true}',
    }
    lease_gateway.write_settings(tmp_path, {"harness": "claude", "policy": policy})
    assert (tmp_path / "security_policy.json").read_text("utf-8") == '{"version": 1}'
    assert [p.name for p in (tmp_path / "profiles").iterdir()] == ["a.json"]
    config = json.loads((tmp_path / "config.json").read_text("utf-8"))
    assert config["agent"]["acp_backend"] == "claude" and "nope" not in config
    assert config["agent"]["sandbox_allow_unsandboxed_exec"] is True


def test_the_persons_desktop_and_keys_stay_on_their_computer() -> None:
    from kiro_crew.connected_servers import lease_gateway

    own = set(lease_gateway.own_servers())
    assert "kirocrew-core" in own and "kirocrew-dashboard" in own
    assert not own & lease_gateway.COMPUTER_SERVERS


def test_a_restarted_lease_gateway_keeps_its_port(tmp_path: Path) -> None:
    from kiro_crew.connected_servers import lease_gateway

    assert lease_gateway.pick_port(tmp_path) == lease_gateway.pick_port(tmp_path)


def test_a_lease_gateway_that_had_connections_keeps_its_port(tmp_path: Path) -> None:
    from kiro_crew.connected_servers import lease_gateway

    port = lease_gateway.pick_port(tmp_path)
    with socket.socket() as gateway:
        if sys.platform != "win32":
            gateway.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        gateway.bind(("127.0.0.1", port))
        gateway.listen()
        with socket.create_connection(("127.0.0.1", port)) as tool:
            served, _addr = gateway.accept()
            # Closed from this side first, as a gateway that stops does: the system
            # keeps such a connection's port for a while.
            served.close()
            assert tool.recv(1) == b""
    assert lease_gateway.pick_port(tmp_path) == port


def test_a_lease_gateway_does_not_take_a_port_in_use(tmp_path: Path) -> None:
    from kiro_crew.connected_servers import lease_gateway

    port = lease_gateway.pick_port(tmp_path)
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        assert lease_gateway.pick_port(tmp_path) != port


@pytest.mark.asyncio
async def test_loops_and_folders_apply_in_the_lease_and_the_rest_reach_the_computer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.connected_servers import hosted_sessions
    from kiro_crew.dashboard import session_directive_apply

    applied: list[str] = []

    async def apply(_state: Any, _slot: Any, _key: str, kind: str, _args: Any) -> str:
        applied.append(kind)
        return "done"

    monkeypatch.setattr(session_directive_apply, "apply_session_directive", apply)
    hosted = hosted_sessions.HostedSession("dashboard:k", "s-1", "tcp:x", "key")
    monkeypatch.setattr(hosted_sessions, "HOSTED", {"dashboard:k": hosted})
    run = hosted_sessions.apply_runner_directive
    assert await run(None, object(), "dashboard:k", "monitor_start", {}) == "done"
    assert await run(None, object(), "dashboard:k", "ask_question", {}) is None
    assert await run(None, object(), "dashboard:other", "monitor_start", {}) is None
    assert applied == ["monitor_start"]
