"""Crew's own MCP servers on a KAS session of an MCP-registry account.

Covers the pointer marking, the session table, finding the engine below the
process the gateway started, and the loopback site end to end against a stdio
MCP child with the live peer lookup.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew import loopback_peer
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout

# The live cases each need a process tree of their own shape (a caller one, two or
# four processes below the recorded one, a child of the engine), so no one child
# can serve them all. One worker runs them one after another instead, together
# with the identity module's real gatewayd, so no two of them cold-start at once.
pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")


def _element(name: str = "kirocrew-core", token: str = "tok-a", **extra):
    return {
        "name": name,
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": token}],
        "type": "stdio",
        **extra,
    }


# ── engine gate and marking ──


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.66.117-node22.23.4", True),
        ("0.66.117", True),
        ("0.66.135", True),
        ("0.66.62", False),
        ("", False),
        (None, False),
        ("garbage", False),
    ],
)
def test_engine_gate(version, expected):
    assert reg.engine_resolves_session_pointers(version) is expected


def test_marks_only_crew_stdio_elements_and_keeps_their_meta():
    pinned = _element(_meta={"kiro": {"versionNegotiation": "legacy", "timeout": 120000}})
    user = {"name": "github", "command": "npx", "args": [], "env": [], "type": "stdio"}
    remote = {"name": "kirocrew-core", "type": "http", "url": "https://x", "headers": []}
    out = reg.mark_control_plane_pointers([pinned, user, remote])
    assert out[0]["_meta"]["kiro"] == {
        "versionNegotiation": "legacy",
        "timeout": 120000,
        "type": "registry",
    }
    assert out[0]["command"] == pinned["command"] and out[0]["env"] == pinned["env"]
    assert out[1] is user and out[2] is remote
    assert "type" not in pinned["_meta"]["kiro"], "the input is not mutated"


# ── session table ──


def test_register_resolve_forget():
    marked = reg.mark_control_plane_pointers([_element(), _element("kirocrew-cron")])
    assert reg.register(os.getpid(), marked, "/work") == 2
    launch = reg.resolve(os.getpid(), "kirocrew-core")
    assert launch is not None and launch.token == "tok-a" and launch.cwd == "/work"
    assert (STUB_SESSION_TOKEN_ENV, "tok-a") in launch.env
    assert reg.resolve(os.getpid(), "kirocrew-guide") is None
    reg.forget("tok-a")
    assert reg.resolve(os.getpid(), "kirocrew-core") is None
    assert reg.candidate_pids() == {}


def test_unmarked_or_tokenless_elements_are_not_recorded():
    assert reg.register(os.getpid(), [_element()], "/w") == 0
    tokenless = reg.mark_control_plane_pointers([_element(token="")])
    assert reg.register(os.getpid(), tokenless, "/w") == 0
    assert reg.register(None, reg.mark_control_plane_pointers([_element()]), "/w") == 0


def test_an_engine_process_with_two_sessions_is_refused():
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.name_session("a", "sess-a")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core") is None
    reg.forget("b")
    assert reg.resolve(pid, "kirocrew-core").token == "a"


def test_a_reload_of_the_same_session_replaces_its_record():
    """``session/load`` after an MCP change mints a new token for the same chat."""
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.name_session("a", "sess-1")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w", "sess-1")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    assert not reg.token_live(pid, "a")
    # A load of ANOTHER session on the same engine is a second session.
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="c")]), "/w", "sess-2")
    assert reg.resolve(pid, "kirocrew-core") is None


def test_a_load_the_host_refused_leaves_no_record_beside_its_replacement():
    """The load is evicted, then the chat starts fresh on the same runtime."""
    from types import SimpleNamespace

    from kiro_crew.acp import runtime_session_registry

    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w", "sess-1")
    runtime = SimpleNamespace(
        pid=pid,
        _session_queues={},
        _session_cwds={},
        _mcp_reports=dict,
        _switched_model_record=dict,
        _session_activity_at={},
        _mcp_sign_in_ended_hooks={},
        _mcp_consent_hooks={},
        _mcp_sign_in_offers={},
        _routed_requests={},
        _turn_active_sessions=set(),
        _announced_children={},
        _announced_overflow=0,
        _subagent_owner=None,
    )
    runtime_session_registry.unregister_session(runtime, "sess-1")
    assert not reg.token_live(pid, "a")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core").token == "b"


def test_forgetting_a_token_keeps_a_start_still_in_flight():
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.forget("another-token")
    assert reg.resolve(pid, "kirocrew-core").token == "a"


def test_a_session_one_runtime_lets_go_stays_recorded_on_another():
    """A chat moving runtimes loads on the new one before the old one lets it go."""
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w", "sess-1")
    reg.forget(pid=pid + 1, session_id="sess-1")
    assert reg.resolve(pid, "kirocrew-core").token == "a"


@pytest.mark.asyncio
async def test_the_claim_carries_the_channel_the_session_started_with(monkeypatch):
    """A claim replaces the caller whole, and cron's thread inheritance reads its channel.

    From the first claim on: gatewayd keeps the caller a session key was first
    claimed with, so the channel is recorded with the session, not learned on a
    later turn. Only a re-key, which changes the key too, names another.
    """
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import kiro_crew.acp.session_provider as sp_mod
    from kiro_crew.dashboard import registry_loopback_site as site
    from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args

    sent: list[tuple] = []

    async def _send_claim(*args):
        sent.append(args)
        return True

    monkeypatch.setattr(site, "send_claim", _send_claim)
    monkeypatch.setattr(site, "verify_session_token", lambda token: f"session-of-{token}")
    monkeypatch.setattr(sp_mod, "schedule_claim", lambda *_a, **_k: None)
    monkeypatch.setattr(sp_mod, "schedule_session_token_publish", lambda *_a, **_k: None)
    pid = os.getpid()
    marked = reg.mark_control_plane_pointers([_element(token="tok")])
    reg.register(pid, marked, "/w", channel_id="C123")
    flags = encode_target_args(["--socket", "/run/gw.sock"])
    launch = reg.Launch("python", ("-m", "stub", f"{STUB_FLAGS_FLAG}={flags}"), (), "", "tok")
    bridge = site._Bridge(server="kirocrew-cron", pid=pid, launch=launch)
    bridge.proc = SimpleNamespace(pid=UNALLOCATABLE_PID)
    await bridge.claim()

    # A turn's own re-claim leaves the record alone; a re-key names the new chat's channel.
    provider = sp_mod.AcpSessionProvider.__new__(sp_mod.AcpSessionProvider)
    provider._handle = MagicMock(stub_session_token="tok")
    provider._runtime = MagicMock()
    provider._session_key, provider._channel_id = "session-of-tok", "C-other"
    provider.reclaim()
    await bridge.claim()
    provider.rekey("session-two", "C999")
    await bridge.claim()

    assert [claim[3] for claim in sent] == ["C123", "C123", "C999"]
    assert sent[0] == ("/run/gw.sock", UNALLOCATABLE_PID, "session-of-tok", "C123")


def test_a_start_that_never_finished_does_not_count_as_a_session():
    """A failed ``session/new`` leaves a record with no session id; the retry replaces it."""
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="c")]), "/w", "sess-9")
    assert reg.resolve(pid, "kirocrew-core").token == "c"


def test_a_dead_engine_pid_is_pruned():
    dead = 2**22 + 12345  # above the default pid_max, never a live process
    reg.register(dead, reg.mark_control_plane_pointers([_element()]), "/w")
    assert dead not in reg.candidate_pids()


def test_a_pid_that_now_names_another_process_is_pruned(monkeypatch):
    from kiro_crew import platform_compat

    pid = os.getpid()
    marked = reg.mark_control_plane_pointers([_element()])
    reg.register(pid, marked, "/w", started=platform_compat.get_process_start_id(pid))
    assert pid in reg.candidate_pids()
    # The runtime ended and the host handed its pid to a process started later.
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: "a-later-start")
    assert pid not in reg.candidate_pids()
    assert reg.resolve(pid, "kirocrew-core") is None


def test_a_runtime_started_under_a_reused_pid_does_not_inherit_the_old_sessions():
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w", started="1")
    reg.name_session("a", "sess-a")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w", started="2")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    assert not reg.token_live(pid, "a")


@pytest.mark.parametrize("windows", [False, True])
def test_servers_are_marked_only_where_the_site_would_answer(monkeypatch, windows):
    # The site finds the engine below kiro-cli on Windows too (loopback_peer).
    monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", windows)
    # The listener is not held: a host with no registry declared, or a port
    # another process holds, where a pointer would reach whoever holds it.
    assert not reg.marks_pointers("0.66.117") and not reg.host_is_registry_governed()
    reg.set_listening(True)
    assert reg.marks_pointers("0.66.117") and reg.marks_pointers("0.66.145")
    assert reg.host_is_registry_governed()
    assert not reg.marks_pointers("0.66.62"), "an engine that drops the mark"


def test_crews_own_projection_under_a_registry_reaches_the_site(monkeypatch):
    """Registry mode on, through Crew's own spec writer, projection, hoist and harness.

    Every other test here hands ``register`` an element built by hand. The real
    path marks Crew's servers in the agent's block, and the hoist left a marked
    entry there, so the session-level array, the only thing the site's record
    is built from, went out empty: the site refused the chat's own engine.
    """
    from kiro_crew.acp import kas_agents
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.agent_materialization import managed_mcp

    # The agent spec as Crew writes it with agent.mcp_registry_mode on.
    servers: dict = {}
    managed_mcp.emit_managed_servers(servers, gated_off=frozenset(), registry_mode=True)
    assert servers and all(entry["type"] == "registry" for entry in servers.values())
    spec = {
        "name": "kirocrew",
        "description": "the crew agent",
        "prompt": "p",
        "tools": [f"@{name}" for name in servers],
        "mcpServers": servers,
    }
    monkeypatch.setattr(kas_agents, "_registry_governed", lambda: True)
    agent = kas_agents.to_client_custom_agent("kirocrew", spec, "p", session_key="dashboard:chat-1")
    declared = set(agent["mcpServers"])
    assert "kirocrew-core" in declared
    assert {e["type"] for e in agent["mcpServers"].values()} == {"registry"}, "marked in the block"

    reg.set_listening(True)
    harness = KasHarness()
    monkeypatch.setattr(harness, "bundle_engine_version", "0.66.117", raising=False)
    pid = os.getpid()

    def sent(**hoist):
        agents, array = kas_agents.hoist_servers_for_session(
            [agent], "kirocrew", [], session_token="tok", **hoist
        )
        return agents, harness.session_mcp_servers(array, agent_capabilities={})

    # What went out before: nothing at session level, so nothing to record.
    _, wire = sent()
    assert wire == [] and reg.register(pid, wire, "/w") == 0
    assert reg.resolve(pid, "kirocrew-core") is None

    # Where this gateway serves the site, Crew's own launches move and are recorded.
    agents, wire = sent(registry_pointers=reg.harness_marks_pointers(harness))
    assert {e["name"] for e in wire} == declared
    assert all(e["_meta"]["kiro"]["type"] == "registry" for e in wire)
    assert "mcpServers" not in agents[0], "no second pointer is left in the block"
    assert reg.register(pid, wire, "/w") == len(declared)
    launch = reg.resolve(pid, "kirocrew-core")
    assert launch is not None and launch.token == "tok" and launch.command

    # A gateway that does not serve the site sends what it sent before.
    reg.set_listening(False)
    assert not reg.harness_marks_pointers(harness)


def test_an_engine_gets_the_loopback_bypass_only_where_the_site_is_served():
    from kiro_crew.acp.harness.kas import KasHarness

    env = {"NO_PROXY": "corp.example"}
    KasHarness().apply_spawn_env(env)
    assert env["NO_PROXY"] == "corp.example" and "no_proxy" not in env
    reg.set_listening(True)
    KasHarness().apply_spawn_env(env)
    assert env["NO_PROXY"] == env["no_proxy"] == "corp.example,127.0.0.1,localhost"


# ── the loopback site, end to end (Linux: the peer lookup is live) ──

_ECHO_SERVER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            # Says something of its own, which no request is waiting for.
            print(json.dumps({"jsonrpc": "2.0", "method": "notifications/echo"}), flush=True)
            continue
        if msg.get("method") == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "serverInfo": {"name": "echo", "version": "1"}}
        else:
            result = {"token": os.environ.get("KIROCREW_STUB_SESSION_TOKEN", "")}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


def _sse_messages(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_site_serves_the_attested_session_and_refuses_the_rest():
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    try:
        async with ClientSession() as http:
            # Nothing recorded for this process: refused.
            async with http.post(url, json=init) as resp:
                assert resp.status == 403

            element = _element(token="tok-live")
            element["args"] = ["-c", _ECHO_SERVER]
            reg.register(
                os.getpid(),
                reg.mark_control_plane_pointers([element]),
                os.getcwd(),
                sandbox=SandboxCommand(),
            )
            reg.name_session("tok-live", "sess-live")

            async with http.post(url, json=init) as resp:
                assert resp.status == 200
                sid = resp.headers[site.SESSION_HEADER]
                assert _sse_messages(await resp.text())[0]["result"]["serverInfo"]["name"] == "echo"

            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}}
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert _sse_messages(await resp.text())[0]["result"]["token"] == "tok-live"

            # A notification is accepted without a stream.
            note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            async with http.post(url, json=note, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 202

            # What the server says with nobody waiting is held, and the GET stream gets it.
            bridge = site._BRIDGES[sid]
            await async_wait_until(
                lambda: bridge.backlog, describe=lambda: "the server's own message never arrived"
            )
            async with http.get(url, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 200
                event = await asyncio.wait_for(resp.content.readuntil(b"\n\n"), default_timeout())
                assert _sse_messages(event.decode())[0]["method"] == "notifications/echo"
            # A stream needs a session to read from.
            async with http.get(url) as resp:
                assert resp.status == 405

            # A body that is not JSON-RPC, and a call that names no session, start nothing.
            json_type = {"Content-Type": "application/json"}
            async with http.post(
                url, data=b"{", headers={site.SESSION_HEADER: sid, **json_type}
            ) as resp:
                assert resp.status == 400
            async with http.post(url, json=[1], headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 400
            async with http.post(url, json=call) as resp:
                assert resp.status == 400

            # The client ends a session of its own: its child goes with it.
            async with http.post(url, json=init) as resp:
                other = resp.headers[site.SESSION_HEADER]
                await resp.read()
            async with http.delete(url, headers={site.SESSION_HEADER: other}) as resp:
                assert resp.status == 200
            assert other not in site._BRIDGES and sid in site._BRIDGES

            # A second session on the same engine process: every request refused,
            # the open MCP session's included.
            reg.register(
                os.getpid(),
                reg.mark_control_plane_pointers([_element(token="b")]),
                "/",
                sandbox=SandboxCommand(),
            )
            async with http.post(url, json=init) as resp:
                assert resp.status == 403
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 403
            reg.forget("b")

            # The session is torn down: its MCP session is gone.
            reg.forget("tok-live")
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status in (403, 404)
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
        await asyncio.sleep(0)


# ── the engine below the recorded pid (sandbox launcher, kiro-cli relay) ──

_LINUX_ONLY = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc walk")

# What a process named `node` runs here: say its pid, then wait for stdin to close.
_SAY_PID_AND_WAIT = "echo $$; read line"


def _node_stand_in(tmp_path) -> str:
    """A copy of the shell called ``node``: a real process under the engine's executable name."""
    path = tmp_path / "node"
    shutil.copy(os.path.realpath("/bin/sh"), path)
    return str(path)


def _under_sh(argv: list[str], wrappers: int) -> list[str]:
    """*argv* below *wrappers* shells that each fork it and wait, as a launcher does."""
    for _ in range(wrappers):
        argv = ["/bin/sh", "-c", '"$@"; exit $?', "sh", *argv]
    return argv


@contextlib.contextmanager
def _tree(argv: list[str], cwd):
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        yield proc
    finally:
        proc.stdin.close()  # every stand-in below it reads this pipe, so all of them end
        proc.wait(timeout=30)
        proc.stdout.close()


@_LINUX_ONLY
@pytest.mark.parametrize("wrappers", [0, 1, 2, 4])
def test_engine_pid_is_the_node_process_below_the_recorded_pid(tmp_path, wrappers):
    node = _node_stand_in(tmp_path)
    with _tree(_under_sh([node, "-c", _SAY_PID_AND_WAIT], wrappers), tmp_path) as proc:
        engine = int(proc.stdout.readline())
        assert (engine == proc.pid) is (wrappers == 0)
        assert loopback_peer.engine_pid(proc.pid) == engine


@_LINUX_ONLY
def test_engine_pid_never_names_a_process_the_engine_started(tmp_path):
    node = _node_stand_in(tmp_path)
    # launcher -> node (the engine) -> node (something the engine started).
    inner = f"echo $$; '{node}' -c '{_SAY_PID_AND_WAIT}'; exit $?"
    with _tree(_under_sh([node, "-c", inner], 1), tmp_path) as proc:
        engine, child = int(proc.stdout.readline()), int(proc.stdout.readline())
        assert engine != child
        assert loopback_peer.engine_pid(proc.pid) == engine
        assert loopback_peer.engine_pid(engine) == engine


@_LINUX_ONLY
def test_engine_pid_keeps_the_recorded_pid_unless_exactly_one_engine_is_below(tmp_path):
    from kiro_crew import platform_compat

    node = _node_stand_in(tmp_path)
    # No node process below this one.
    assert loopback_peer.engine_pid(os.getpid()) == os.getpid()
    # Two side by side: neither is named. A POSIX shell (dash) gives a background
    # job /dev/null as stdin even under `<&0`, so each stand-in reads the pipe on
    # fd 3 and stays alive until the pipe closes.
    one = f"'{node}' -c 'echo $$; read line <&3' &"
    with _tree(["/bin/sh", "-c", f"exec 3<&0; {one} {one} wait"], tmp_path) as proc:
        both = sorted(int(proc.stdout.readline()) for _ in range(2))
        assert both[0] != both[1]
        assert loopback_peer.engine_pid(proc.pid) == proc.pid
        assert platform_compat._direct_child_pids_for_identity_walk(proc.pid, None) == both


def test_engine_pid_keeps_the_recorded_pid_where_the_host_cannot_look_below(monkeypatch):
    from kiro_crew import platform_compat

    # A POSIX host with no executable path and no child list for another process.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "process_executable_path", lambda pid: None)
    monkeypatch.setattr(
        platform_compat, "_direct_child_pids_for_identity_walk", lambda pid, proc_root: None
    )
    assert loopback_peer.engine_pid(4242) == 4242


# The caller: `below` levels of engine above it, then one initialize POST. It says
# "ready" once it runs and posts when a line arrives, so the test registers in between.
_CALLER = textwrap.dedent("""
    import subprocess, sys, urllib.error, urllib.request
    url, below = sys.argv[1], int(sys.argv[2])
    if below:
        sys.exit(subprocess.call([sys.executable, __file__, url, str(below - 1)]))
    print("ready", flush=True)
    sys.stdin.readline()
    body = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=60) as resp:
            print(resp.status, " ".join(resp.read().decode().split()), flush=True)
    except urllib.error.HTTPError as exc:
        print(exc.code, flush=True)
    """)

# Answers initialize with the session token it was started with.
_TOKEN_SERVER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" in msg:
            info = {"name": os.environ.get("KIROCREW_STUB_SESSION_TOKEN", ""), "version": "1"}
            result = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": info}
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


class _Callers:
    """Caller processes started below shells, against one loopback site."""

    def __init__(self, tmp_path, url: str) -> None:
        self.tmp_path, self.url, self.procs = tmp_path, url, []
        (tmp_path / "caller.py").write_text(_CALLER, encoding="utf-8")

    async def start(self, wrappers: int, below: int = 0):
        """A caller *wrappers* shells below the returned process, *below* engines above it."""
        argv = [sys.executable, str(self.tmp_path / "caller.py"), self.url, str(below)]
        proc = await asyncio.create_subprocess_exec(
            *_under_sh(argv, wrappers),
            cwd=self.tmp_path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        self.procs.append(proc)
        ready = await asyncio.wait_for(proc.stdout.readline(), default_timeout())
        assert ready.strip() == b"ready"
        return proc

    def register(self, proc, token: str) -> None:
        element = _element(token=token)
        element["args"] = ["-c", _TOKEN_SERVER]
        marked = reg.mark_control_plane_pointers([element])
        assert reg.register(proc.pid, marked, str(self.tmp_path), sandbox=SandboxCommand()) == 1

    async def answer(self, proc) -> str:
        """What the site answered the caller: ``"403"``, or ``"200 <body>"``."""
        proc.stdin.write(b"go\n")
        await proc.stdin.drain()
        answer = await asyncio.wait_for(proc.stdout.readline(), default_timeout())
        return answer.decode().strip()


@contextlib.asynccontextmanager
async def _site_and_callers(tmp_path, monkeypatch):
    """A loopback site, and callers whose engine stand-in is this Python executable."""
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    python = os.path.basename(os.readlink("/proc/self/exe"))
    monkeypatch.setattr(loopback_peer, "ENGINE_EXE_NAMES", frozenset({python}))
    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    callers = _Callers(tmp_path, f"http://127.0.0.1:{server.port}/mcp/kirocrew-core")
    try:
        yield callers
    finally:
        for proc in callers.procs:
            if proc.returncode is None:
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), default_timeout())
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()


@_LINUX_ONLY
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wrappers", "below", "served"),
    [
        # The engine as the very process Crew started is the attested-session test above.
        (1, 0, True),  # sandbox launcher -> engine, or kiro-cli -> engine
        (2, 0, True),  # sandbox launcher -> kiro-cli -> engine
        (4, 0, True),  # the same below a host's own kiro-cli shims
        (0, 1, False),  # a child of the engine
        (1, 1, False),  # a child of the engine, below a launcher
        (2, 2, False),  # a grandchild of the engine, below two
    ],
)
async def test_site_serves_the_engine_below_the_recorded_pid_only(
    tmp_path, monkeypatch, wrappers, below, served
):
    async with _site_and_callers(tmp_path, monkeypatch) as callers:
        proc = await callers.start(wrappers, below)
        callers.register(proc, "tok-tree")
        answer = await callers.answer(proc)
        if served:
            assert answer.startswith("200 ") and '"name": "tok-tree"' in answer
        else:
            assert answer == "403"


@_LINUX_ONLY
@pytest.mark.asyncio
async def test_site_keeps_each_runtime_to_its_own_session(tmp_path, monkeypatch):
    async with _site_and_callers(tmp_path, monkeypatch) as callers:
        first = await callers.start(wrappers=2)
        second = await callers.start(wrappers=1)
        outsider = await callers.start(wrappers=1)
        callers.register(first, "tok-first")
        callers.register(second, "tok-second")
        # Another chat's engine gets its own chat, never this one's.
        assert '"name": "tok-second"' in await callers.answer(second)
        assert '"name": "tok-first"' in await callers.answer(first)
        # A process tree nobody registered is refused.
        assert await callers.answer(outsider) == "403"


# ── when the site binds ──


@pytest.mark.asyncio
async def test_sessions_are_marked_only_while_the_site_holds_its_port(monkeypatch):
    from kiro_crew.dashboard import registry_loopback_site as site

    monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(reg, "LOOPBACK_PORT", 0)  # any free port, not the fixed one
    assert not reg.marks_pointers("0.66.117")
    try:
        assert await site.start() is True
        assert reg.marks_pointers("0.66.117") and reg.host_is_registry_governed()
    finally:
        await site.stop()
    assert not reg.marks_pointers("0.66.117")
    assert not reg.host_is_registry_governed()


@pytest.mark.asyncio
async def test_the_site_starts_only_where_registry_mode_is_declared(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import registry_loopback_boot as registry_loopback
    from kiro_crew.dashboard import registry_loopback_site as site

    started: list[bool] = []

    async def _start() -> bool:
        started.append(True)
        return True

    monkeypatch.setattr(site, "start", _start)
    for undeclared in (False, None, "true"):
        cfg = SimpleNamespace(agent=SimpleNamespace(mcp_registry_mode=undeclared))
        await registry_loopback.start_if_declared(cfg)
    assert started == []
    await registry_loopback.start_if_declared(
        SimpleNamespace(agent=SimpleNamespace(mcp_registry_mode=True))
    )
    assert started == [True]


def test_both_gateway_entrypoints_start_and_stop_the_site():
    """A ``--slack-only`` gateway runs KAS sessions too, so it needs the site as well."""
    import inspect

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.server_runtime import api_entrypoint

    for entrypoint in (server.start_dashboard, api_entrypoint.start_api_server):
        source = inspect.getsource(entrypoint)
        assert "registry_loopback.register_shutdown(app)" in source, entrypoint.__name__
        assert "registry_loopback.start_if_declared(_cfg)" in source, entrypoint.__name__


@pytest.mark.asyncio
async def test_a_port_another_process_holds_leaves_sessions_unmarked(monkeypatch):
    from kiro_crew.dashboard import registry_loopback_site as site

    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    monkeypatch.setattr(reg, "LOOPBACK_PORT", held.getsockname()[1])
    try:
        assert await site.start() is False
        assert not reg.marks_pointers("0.66.117")
    finally:
        await site.stop()
        held.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_a_child_nothing_reads_any_more_is_dropped_not_waited_on():
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
    element = _element(token="tok-read")
    element["args"] = ["-c", _ECHO_SERVER]
    reg.register(
        os.getpid(),
        reg.mark_control_plane_pointers([element]),
        os.getcwd(),
        sandbox=SandboxCommand(),
    )
    try:
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with http.post(url, json=init) as resp:
                assert resp.status == 200
                sid = resp.headers[site.SESSION_HEADER]
                await resp.text()
            # The reader ends while the child lives on, as it does on an over-long line.
            reader = site._BRIDGES[sid].reader
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}}
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 404, "the client is told to start over"
            assert sid not in site._BRIDGES
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
