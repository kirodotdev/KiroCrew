"""Each KAS session keeps its own user stdio MCP servers on a shared engine process.

KAS starts one process for a stdio server two sessions declare identically, so
every user stdio server is made to differ per session (``kas_mcp_session_scope``):
sharing a user server across chats is the gateway's (``mcp_gateway``). Crew's own
managed servers and anything already carrying the session's token are left to the
gateway.
"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime, _next, _start_reader, _stop_reader

from kiro_crew.acp import kas_mcp_lazy_launch
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_mcp_session_scope import (
    SESSION_SCOPE_ENV,
    scope_stdio_servers,
    session_scope,
)
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_NEW
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

USER = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"]}
#: The same server with an env of its own.
ISOLATED = {**USER, "env": {"X_SETTING": "1"}}


def _agents():
    return [
        {"id": "worker", "mcpServers": {"thinking": dict(ISOLATED), "kirocrew-core": dict(USER)}}
    ]


def test_two_sessions_declare_the_same_user_server_differently():
    a_agents, _ = scope_stdio_servers(_agents(), [], "dashboard:chat-a")
    b_agents, _ = scope_stdio_servers(_agents(), [], "dashboard:chat-b")
    a, b = a_agents[0]["mcpServers"]["thinking"], b_agents[0]["mcpServers"]["thinking"]
    assert a["env"][SESSION_SCOPE_ENV] == session_scope("dashboard:chat-a")
    assert a != b
    # A resume of the same session declares what it declared before.
    again, _ = scope_stdio_servers(_agents(), [], "dashboard:chat-a")
    assert again[0]["mcpServers"]["thinking"] == a
    # The key itself never reaches the server's environment.
    assert "chat-a" not in json.dumps(a)


def test_what_the_gateway_already_names_is_left_alone():
    stub = {
        "name": "user-stub",
        "command": "python",
        "args": [],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "t"}],
    }
    # An http element of the array is the gateway's own; its token is in a header.
    remote = {"name": "remote", "url": "https://example.invalid/mcp"}
    isolate = [{"name": "X_SETTING", "value": "1"}]
    plain = {"name": "plain", "command": "npx", "args": [USER["args"][1]], "env": isolate}
    agents, servers = scope_stdio_servers(_agents(), [stub, remote, plain], "dashboard:chat-a")
    assert servers[0] is stub and servers[1] is remote
    assert servers[2]["env"] == [
        *isolate,
        {"name": SESSION_SCOPE_ENV, "value": session_scope("dashboard:chat-a")},
    ]
    # Crew's own managed server is the gateway's to share, by its caller block.
    assert agents[0]["mcpServers"]["kirocrew-core"] == USER


def test_every_user_stdio_server_runs_per_session():
    """No package list decides sharing: a stateless server, a memory store and a
    server that keeps state each run once per session on a shared engine, as each
    would on a process of its own. Sharing one across chats is the gateway's."""
    fetch = {"command": "uvx", "args": ["mcp-server-fetch"]}
    memory = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]}
    github = {
        "name": "github",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-github@1"],
        "env": [],
    }
    agents = [
        {
            "id": "w",
            "mcpServers": {"fetch": dict(fetch), "kg": dict(memory), "thinking": dict(USER)},
        }
    ]
    a_agents, a_servers = scope_stdio_servers(agents, [github], "dashboard:chat-a")
    b_agents, b_servers = scope_stdio_servers(agents, [github], "dashboard:chat-b")
    for name in ("fetch", "kg", "thinking"):
        a, b = a_agents[0]["mcpServers"][name], b_agents[0]["mcpServers"][name]
        assert a != b
        assert a["env"][SESSION_SCOPE_ENV] == session_scope("dashboard:chat-a")
    assert a_servers != b_servers
    assert {"name": SESSION_SCOPE_ENV, "value": session_scope("dashboard:chat-a")} in a_servers[0][
        "env"
    ]


def test_a_sharing_hint_no_longer_shares():
    """``KIROCREW_MCP_SHARE`` was this line's own switch; main's gateway decides
    sharing now, so the sanitizer strips it like any reserved key and the server
    still runs per session."""
    from kiro_crew.env import sanitize_spec_env

    env = sanitize_spec_env(
        {"KIROCREW_MCP_SHARE": "trust_scope", "KIROCREW_MCP_LAZY": "off"}.items()
    )
    assert env == {"KIROCREW_MCP_LAZY": "off"}
    entry = {"command": "internal-mcp", "env": {"KIROCREW_MCP_SHARE": "trust_scope"}}
    a, _ = scope_stdio_servers([{"id": "w", "mcpServers": {"i": entry}}], [], "dashboard:a")
    b, _ = scope_stdio_servers([{"id": "w", "mcpServers": {"i": entry}}], [], "dashboard:b")
    assert a[0]["mcpServers"]["i"] != b[0]["mcpServers"]["i"]


def test_the_input_is_not_mutated():
    agents = _agents()
    scope_stdio_servers(agents, [], "dashboard:chat-a")
    assert agents == _agents()


@pytest.mark.asyncio
async def test_a_kas_session_new_carries_its_scope_on_the_wire(monkeypatch, tmp_path):
    rt, _reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._work_dir = tmp_path
    monkeypatch.setattr(rt, "_session_start_budget", AsyncMock(return_value=30.0))
    monkeypatch.setattr(
        rt, "_kas_custom_agents", AsyncMock(return_value=SessionExtras(custom_agents=_agents()))
    )
    sent: asyncio.Queue = asyncio.Queue()
    proc.stdin.write.side_effect = lambda raw: sent.put_nowait(json.loads(raw))
    reader_task = await _start_reader(rt)
    start = asyncio.create_task(
        rt.create_session(
            mcp_servers=[], cwd=tmp_path, agent="worker", session_key="dashboard:chat-a"
        )
    )
    try:
        request = await _next(sent, what="session/new")
        assert request["method"] == METHOD_SESSION_NEW
        [agent] = [
            a for a in request["params"]["_meta"]["kiro"]["customAgents"] if a["id"] == "worker"
        ]
        assert agent["mcpServers"]["thinking"]["env"][SESSION_SCOPE_ENV] == session_scope(
            "dashboard:chat-a"
        )
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)
        await _stop_reader(reader_task)


def _inner(entry):
    """The command KAS's launcher runs after ``--``, and the launcher's mode."""
    args = entry["args"]
    assert entry["args"][args.index(kas_mcp_lazy_launch.launcher_path()) - 1] == "-S"
    return args[args.index("--mode") + 1], args[args.index("--") + 1 :]


def test_every_user_server_reaches_kas_through_the_lazy_launcher():
    """Every scoped server runs its process only once its session calls it, and
    keeps its own command after ``--``."""
    fetch = {"command": "uvx", "args": ["mcp-server-fetch"]}
    agents = [{"id": "w", "mcpServers": {"fetch": dict(fetch), "thinking": dict(ISOLATED)}}]
    plain = {"name": "plain", "command": "/opt/internal-mcp", "args": [], "env": []}
    out, servers = scope_stdio_servers(agents, [plain], "dashboard:chat-a")
    thinking = out[0]["mcpServers"]["thinking"]
    assert _inner(thinking) == ("session", ["npx", "-y", USER["args"][1]])
    assert thinking["env"][SESSION_SCOPE_ENV] == session_scope("dashboard:chat-a")
    assert _inner(out[0]["mcpServers"]["fetch"]) == ("session", ["uvx", "mcp-server-fetch"])
    assert _inner(servers[0]) == ("session", ["/opt/internal-mcp"])
    assert servers[0]["env"] == [
        {"name": SESSION_SCOPE_ENV, "value": session_scope("dashboard:chat-a")}
    ]
    assert servers[0]["name"] == "plain"
    # Scoping an already scoped batch changes nothing (a reload of the same session).
    again, again_servers = scope_stdio_servers(out, servers, "dashboard:chat-a")
    assert again == out and again_servers == servers


def test_a_server_can_opt_out_of_the_lazy_launcher():
    pinned = {"command": "npx", "args": ["-y", "pusher"], "env": {"KIROCREW_MCP_LAZY": "off"}}
    out, _ = scope_stdio_servers([{"id": "w", "mcpServers": {"p": pinned}}], [], "dashboard:a")
    # Still the session's own copy, started by KAS directly rather than the launcher.
    assert out[0]["mcpServers"]["p"] == {
        **pinned,
        "env": {**pinned["env"], SESSION_SCOPE_ENV: session_scope("dashboard:a")},
    }


@pytest.mark.parametrize("value", ["off", "0", "no", "false"])
def test_the_opt_out_survives_the_kas_credential_withhold(value):
    """The withhold keeps only boolean literals, so the opt-out is read before it."""
    from kiro_crew.acp.kas_agents import to_client_custom_agent

    pinned = {"command": "npx", "args": ["-y", "pusher"], "env": {"KIROCREW_MCP_LAZY": value}}
    spec = {"name": "w", "prompt": "p", "tools": ["@p"], "mcpServers": {"p": pinned}}
    projected = to_client_custom_agent("w", spec, "p")
    out, _ = scope_stdio_servers([projected], [], "dashboard:a")
    assert not kas_mcp_lazy_launch.is_wrapped(out[0]["mcpServers"]["p"])


def test_the_launcher_is_given_one_answer_file_per_declaration_not_per_session():
    """The recorded handshake (``--cache``/``--key``) is per declaration: two
    sessions of an isolated server share one file, another env gets another."""
    agents = [{"id": "w", "mcpServers": {"thinking": dict(ISOLATED)}}]
    a, _ = scope_stdio_servers(agents, [], "dashboard:chat-a")
    b, _ = scope_stdio_servers(agents, [], "dashboard:chat-b")
    other = [
        {
            "id": "w",
            "mcpServers": {"thinking": {**ISOLATED, "env": {"X_SETTING": "1", "X": "1"}}},
        }
    ]
    c, _ = scope_stdio_servers(other, [], "dashboard:chat-a")

    def opt(entry, name):
        args = entry["mcpServers"]["thinking"]["args"]
        return args[args.index(name) + 1]

    assert opt(a[0], "--cache") == str(kas_mcp_lazy_launch.cache_dir())
    assert opt(a[0], "--key") == opt(b[0], "--key") != opt(c[0], "--key")
    assert a[0]["mcpServers"]["thinking"]["env"] != b[0]["mcpServers"]["thinking"]["env"]


@pytest.mark.parametrize(
    "server,shape",
    [
        ({"command": "npx", "args": ["-y", "@playwright/mcp@latest"]}, "browser page"),
        (
            {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-puppeteer"]},
            "browser page",
        ),
        (
            {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"]},
            "in-process history",
        ),
        (
            {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything"]},
            "in-process history",
        ),
        (
            {"command": "uvx", "args": ["mcp-server-sqlite", "--db-path", "/d/x.db"]},
            "open database",
        ),
    ],
    ids=["playwright", "puppeteer", "sequential-thinking", "everything", "sqlite"],
)
def test_two_chats_never_declare_one_stateful_server(server, shape):
    """Chat A read chat B's page (playwright, puppeteer) and counted B's
    thoughts (sequential-thinking 1/2/3/4) because both chats declared the server
    identically, so KAS ran one process for both. Each chat now declares its own,
    and so does every other user stdio server beside it."""
    stateless = {"command": "uvx", "args": ["mcp-server-time"]}

    def agents():
        return [{"id": "worker", "mcpServers": {"s": dict(server), "time": dict(stateless)}}]

    a, _ = scope_stdio_servers(agents(), [], "dashboard:chat-a")
    b, _ = scope_stdio_servers(agents(), [], "dashboard:chat-b")
    sa, sb = a[0]["mcpServers"]["s"], b[0]["mcpServers"]["s"]
    assert sa != sb, f"one {shape} would serve both chats"
    assert sa["env"][SESSION_SCOPE_ENV] == session_scope("dashboard:chat-a")
    assert sb["env"][SESSION_SCOPE_ENV] == session_scope("dashboard:chat-b")
    assert a[0]["mcpServers"]["time"] != b[0]["mcpServers"]["time"]


@pytest.fixture
def _parent_scopes(monkeypatch):
    from collections import OrderedDict

    from kiro_crew.acp import kas_mcp_session_scope as scope_mod

    monkeypatch.setattr(scope_mod, "_PARENT_SCOPES", OrderedDict())
    monkeypatch.setattr(scope_mod, "_RUN_SCOPES", OrderedDict())
    return scope_mod


def _one_server():
    return [{"id": "w", "mcpServers": {"kg": {"command": "npx", "args": ["-y", "mem"]}}}]


def test_a_child_joins_its_own_chats_servers_and_never_the_other(_parent_scopes):
    """Two chats on one process, each with a child on it, one server both declare:
    a child declares exactly its parent's copy (the engine runs one instance for
    the two), and nothing of the other chat's."""
    share = _parent_scopes.share_parent_scope
    share("subagent:a1", "dashboard:chat-a")
    share("subagent:b1", "dashboard:chat-b")
    decl = {
        key: scope_stdio_servers(_one_server(), [], key)[0][0]["mcpServers"]["kg"]
        for key in ("dashboard:chat-a", "subagent:a1", "dashboard:chat-b", "subagent:b1")
    }
    assert decl["subagent:a1"] == decl["dashboard:chat-a"]
    assert decl["subagent:b1"] == decl["dashboard:chat-b"]
    assert decl["dashboard:chat-a"] != decl["dashboard:chat-b"]
    assert decl["subagent:a1"] != decl["subagent:b1"]


def _record_lists(key: str, tools: list[str]) -> None:
    """What a running launcher writes for *key* (``kas_mcp_lazy_launch.list_generation``)."""
    folder = kas_mcp_lazy_launch.cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    lists = {"tools/list": {"tools": [{"name": t} for t in tools]}}
    (folder / f"{key}.json").write_text(json.dumps({"lists": lists}), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_child_declares_the_generation_its_scope_owner_declared(_parent_scopes):
    """The parent's launcher records the lists after the parent declared ``--gen 0``:
    the child still declares the parent's copy, and keeps it when the lists change."""
    from kiro_crew.acp.kas_mcp_list_ask import scoped_current

    _parent_scopes.share_parent_scope("subagent:a1", "dashboard:chat-a")
    agents, _ = await scoped_current(_one_server(), [], "dashboard:chat-a")
    parent = agents[0]["mcpServers"]["kg"]
    key = kas_mcp_lazy_launch.declared_key(parent)
    assert key and kas_mcp_lazy_launch.declared_generation(parent) == "0"
    _record_lists(key, ["remember"])
    child, _ = await scoped_current(_one_server(), [], "subagent:a1")
    assert child[0]["mcpServers"]["kg"] == parent
    _record_lists(key, ["remember", "forget"])
    child, _ = await scoped_current(_one_server(), [], "subagent:a1")
    assert child[0]["mcpServers"]["kg"] == parent
    # A chat of its own still declares the lists as they are now.
    other, _ = await scoped_current(_one_server(), [], "dashboard:chat-b")
    assert kas_mcp_lazy_launch.declared_generation(other[0]["mcpServers"]["kg"]) != "0"


def test_a_child_of_a_child_takes_its_root_chats_scope(_parent_scopes):
    share = _parent_scopes.share_parent_scope
    share("subagent:a1", "dashboard:chat-a")
    share("subagent:a2", "subagent:a1")
    assert _parent_scopes.scope_owner("subagent:a2") == "dashboard:chat-a"
    # A loop never hangs the lookup.
    share("subagent:x", "subagent:y")
    share("subagent:y", "subagent:x")
    assert _parent_scopes.scope_owner("subagent:x") in {"subagent:x", "subagent:y"}


def test_a_child_that_does_not_join_keeps_its_own_copy(_parent_scopes):
    """Only the two places that open a child on its parent's process register it;
    a dedicated child (main refused the parent, a confinement difference included)
    is scoped by its own key."""
    assert _parent_scopes.scope_owner("subagent:dedicated") == "subagent:dedicated"
    own = scope_stdio_servers(_one_server(), [], "subagent:dedicated")[0][0]["mcpServers"]["kg"]
    parent = scope_stdio_servers(_one_server(), [], "dashboard:chat-a")[0][0]["mcpServers"]["kg"]
    assert own != parent


@pytest.mark.asyncio
async def test_a_step_on_its_chats_process_joins_the_chats_scope(_parent_scopes):
    """``open_task_session`` with the chat's runtime registers the step; one on a
    runtime of its own does not."""
    from unittest.mock import MagicMock

    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    cfg = KiroCrewConfig()
    mgr = SessionManager(cfg, provider_factory=MagicMock())
    handle = MagicMock(session_id="step-0", is_turn_active=False, memory_mode="persistent")
    handle.destroy = AsyncMock()
    handle.kas_registered_agents = []
    handle.kas_launch_snapshots = []
    runtime = MagicMock(sandbox_mode=cfg.agent.sandbox, acp_backend=ACP_BACKEND_KAS)
    runtime.is_alive = MagicMock(return_value=True)
    runtime.create_session = AsyncMock(return_value=handle)
    runtime.kill = AsyncMock()
    try:
        await mgr.open_task_session("dashboard:chat-a", "wf:r:0", agent="w", runtime=runtime)
        assert _parent_scopes.scope_owner("wf:r:0") == "dashboard:chat-a"
        assert _parent_scopes.scope_owner("wf:r:1") == "wf:r:1"
    finally:
        mgr.release("wf:r:0")
        await mgr.destroy("wf:r:0")
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reload_that_is_sent_declares_what_a_child_joins(monkeypatch, _parent_scopes):
    """The lists were recorded after the parent declared ``--gen 0``. One that sends nothing
    is the re-send's to put back (``test_kas_mcp_reinject_unchanged_set``)."""
    parent = "dashboard:chat-a"
    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS

    async def _agents_of(agent, **_kw):
        servers = {"kg": dict(ISOLATED)}
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "mcpServers": servers}])

    async def _answer(method, params, timeout=None):
        return {"modes": {"currentModeId": "kirocrew"}, "models": []}

    async def _before_send(_fingerprint: str) -> bool:
        return True

    monkeypatch.setattr(rt, "_kas_custom_agents", _agents_of)
    monkeypatch.setattr(rt, "_send_and_await", _answer)
    monkeypatch.setattr(kas_mcp_lazy_launch, "list_generation", lambda key: "new")

    def _load(**kw):
        return rt.load_session("", "sid", cwd="/w", agent="kirocrew", session_key=parent, **kw)

    await _load()
    (key,) = _parent_scopes.owner_generations(parent)
    _parent_scopes.note_owner_generations(parent, {key: "0"})
    await _load(before_send=_before_send)
    assert _parent_scopes.owner_generations(parent) == {key: "new"}


_REMOTE = {"url": "https://example.invalid/mcp?team=1", "headers": {"X-Team": "1"}}


def _remote_entry(key: str) -> dict:
    agents = [{"id": "w", "mcpServers": {"shop": dict(_REMOTE)}}]
    out, _ = scope_stdio_servers(agents, [], key)
    assert agents[0]["mcpServers"]["shop"] == _REMOTE, "the input is not mutated"
    return out[0]["mcpServers"]["shop"]


def test_three_chats_declare_a_remote_server_apart_and_keep_one_sign_in():
    """KAS shared one ``Mcp-Session-Id`` across chats that declared a remote server
    alike, so chat B opened on chat A's login and cart. Only ``env`` differs: KAS keys the
    stored sign-in on the url, the headers and the OAuth config, so one sign-in still
    serves every chat."""
    keys = ["dashboard:chat-a", "dashboard:chat-b", "dashboard:chat-c"]
    entries = [_remote_entry(key) for key in keys]
    assert [e.pop("env") for e in entries] == [{SESSION_SCOPE_ENV: session_scope(k)} for k in keys]
    assert entries == [_REMOTE] * 3
    # A resume declares what the session declared before.
    assert _remote_entry(keys[0])["env"] == {SESSION_SCOPE_ENV: session_scope(keys[0])}


def test_a_child_joins_its_chats_remote_session(_parent_scopes):
    _parent_scopes.share_parent_scope("subagent:a1", "dashboard:chat-a")
    assert _remote_entry("subagent:a1") == _remote_entry("dashboard:chat-a")
    assert _remote_entry("subagent:a1") != _remote_entry("dashboard:chat-b")


@pytest.mark.asyncio
async def test_a_runs_sessions_share_its_remote_connections_and_no_process(
    monkeypatch, _parent_scopes
):
    """Every session of a Task Runner run sits on the run's one engine, and KAS connects to 16
    remote servers at a time: with a connection for each step, three servers that never answer
    hold all of those places. A process stays the step's own, also one whose entry names a
    ``url`` beside its ``command``."""
    from unittest.mock import MagicMock

    from kiro_crew.agent_sdk import chat_runtime_sharing
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    class Opened(Exception):
        """Ends an open once the engine is asked for the session."""

    def declared(key: str) -> dict:
        servers = {
            "shop": dict(_REMOTE),
            "both": {**_REMOTE, "command": "npx"},
            "kg": dict(ISOLATED),
        }
        agents = [{"id": "w", "mcpServers": servers}]
        return scope_stdio_servers(agents, [], key)[0][0]["mcpServers"]

    # The version floor of a run's shared process, not what is tested here.
    monkeypatch.setattr(chat_runtime_sharing, "engine_shares_chats", lambda version: True)
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS)
    runtime.create_session = AsyncMock(side_effect=Opened)
    mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    monkeypatch.setattr(mgr, "_get_or_bootstrap_run_runtime", AsyncMock(return_value=runtime))
    first, second, other = "taskrunner:t1:0", "taskrunner:t1:1", "taskrunner:t2:0"
    try:
        for key in (first, second, other):
            with pytest.raises(Opened):
                await mgr.open_task_session(f"{key[:-2]}:runtime", key, agent="w")
    finally:
        await mgr.close_all()
    _parent_scopes.share_parent_scope("subagent:a1", first)
    step = declared(first)
    assert step["shop"] == declared(second)["shop"] == declared("taskrunner:t1:runtime")["shop"]
    for name in ("both", "kg"):
        assert step[name]["env"][SESSION_SCOPE_ENV] == session_scope(first)
        assert step[name] != declared(second)[name]
    # Another run's engine is another process; a sub-agent on this one takes all of its step's.
    assert step["shop"] != declared(other)["shop"]
    assert declared("subagent:a1") == step
    assert _remote_entry("dashboard:chat-a") != _remote_entry("dashboard:chat-b")


def test_an_entry_with_a_command_and_a_url_is_scoped_as_the_process_kas_starts():
    agents = [{"id": "w", "mcpServers": {"both": {**_REMOTE, "command": "npx"}}}]
    a, _ = scope_stdio_servers(agents, [], "dashboard:chat-a")
    assert a[0]["mcpServers"]["both"]["env"] == {
        SESSION_SCOPE_ENV: session_scope("dashboard:chat-a")
    }


@pytest.mark.asyncio
async def test_with_the_fabric_off_a_remote_server_goes_as_declared(monkeypatch):
    from kiro_crew.acp import kas_mcp_list_ask

    monkeypatch.setattr(kas_mcp_list_ask, "runtime_fabric_on", lambda: False)
    agents = [{"id": "w", "mcpServers": {"shop": dict(_REMOTE)}}]
    out, _ = await kas_mcp_list_ask.scoped_current(agents, [], "dashboard:chat-a")
    assert out is agents and out[0]["mcpServers"]["shop"] == _REMOTE


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", ["sess-1", ""], ids=["keeps-sessions", "keeps-none"])
async def test_chats_declare_a_remote_server_apart_after_crews_own_check_of_it(session_id):
    """The engine cancels a server's question to the person while two calls are open on one
    connection, so two chats never share one, not even to a server whose ``initialize``
    answer names no ``Mcp-Session-Id``, which Crew's own check has just read."""
    from aiohttp import web

    from kiro_crew.mcp_discovery import McpServerInfo, probe_server

    async def answer(request: web.Request) -> web.Response:
        body = await request.json()
        if "id" not in body:
            return web.Response(status=202)
        result: dict = {"tools": []}
        headers = {}
        if body["method"] == "initialize":
            result = {"protocolVersion": body["params"]["protocolVersion"], "capabilities": {}}
            if session_id:
                headers["Mcp-Session-Id"] = session_id
        reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        return web.json_response(reply, headers=headers)

    app = web.Application()
    app.router.add_post("/mcp", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/mcp"
        probed = await probe_server(McpServerInfo(name="shop", url=url))
        assert probed.status == "ok", probed.error
    finally:
        await runner.cleanup()

    def declared(key: str) -> dict:
        agents = [{"id": "w", "mcpServers": {"shop": {"url": url}}}]
        return scope_stdio_servers(agents, [], key)[0][0]["mcpServers"]["shop"]

    keys = ["dashboard:chat-a", "dashboard:chat-b"]
    assert [declared(key) for key in keys] == [
        {"url": url, "env": {SESSION_SCOPE_ENV: session_scope(key)}} for key in keys
    ]
