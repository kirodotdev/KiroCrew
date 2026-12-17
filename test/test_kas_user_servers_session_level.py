"""On KAS, the agent's own stdio MCP servers start once, not twice.

KAS ignores ``versionNegotiation`` in a ``customAgents`` block and probes every block
server with ``server/discover`` first, so a server that speaks only the classic
``initialize`` is started, killed and started again. On an engine that reads a
session-level element's ``_meta.kiro.timeout``, ``hoist_servers_for_session`` moves
those servers to the session-level array pinned to ``legacy`` with the block's start
budget; anything it cannot carry exactly keeps the block.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_agents import hoist_servers_for_session
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.mcp_start_wait import first_prompt_brief_wait, left_to_first_turn
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD, METHOD_SESSION_NEW
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.start_priority import StartPriority

#: What ``kas_settings_mcp.stamp_settings_mcp`` puts on the active entry.
_STAMP = {"timeout": 150_000, "fileServers": {}, "declared": [], "legacy": False, "optedIn": False}


def _active(servers, *, stamp=_STAMP, **over):
    entry = {"id": "kirocrew", "prompt": "p", "tools": ["*"], "mcpServers": servers, **over}
    return {**entry, CREW_SETTINGS_MCP_KEY: stamp} if stamp is not None else entry


def _element(array, name):
    return next((e for e in array if e.get("name") == name), None)


@pytest.fixture(autouse=True)
def _mcp_free_drain(_floor_monkeypatch):
    """No MCP server starts here, so the drain ends once the queue goes quiet."""
    import kiro_crew.acp.session_handle as sh

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)


def test_a_user_stdio_server_moves_pinned_to_legacy_with_the_block_budget():
    servers = {
        "plain": {"command": "p-mcp", "args": ["serve"], "env": {"MODE": "x"}},
        "slow": {"command": "s-mcp", "timeout": 200_000},  # flake-ok: server spec data
        "aliased": {"command": "a-mcp", "timeoutMs": 90_000},
        "secs": {"command": "c-mcp", "timeout": 60},
        "modern": {"command": "m-mcp", "versionNegotiation": "auto"},
        "noop": {"command": "n-mcp", "disabled": False, "disabledTools": []},
    }
    active = _active(servers)
    before = json.loads(json.dumps(active))
    agents, array = hoist_servers_for_session([active], "kirocrew", [], user_servers=True)

    assert active == before, "the projection is not mutated"
    assert "mcpServers" not in agents[0], "every one of them left the block"
    assert _element(array, "plain") == {
        "name": "plain",
        "command": "p-mcp",
        "args": ["serve"],
        "env": [{"name": "MODE", "value": "x"}],
        "type": "stdio",
        "_meta": {"kiro": {"versionNegotiation": "legacy", "timeout": 150_000}},
    }
    meta = {e["name"]: e["_meta"]["kiro"] for e in array}
    assert meta["slow"] == {"versionNegotiation": "legacy", "timeout": 200_000}
    assert meta["aliased"] == {"versionNegotiation": "legacy", "timeout": 90_000}
    assert meta["secs"] == {"versionNegotiation": "legacy", "timeout": 150_000}
    assert meta["modern"] == {"versionNegotiation": "auto", "timeout": 150_000}
    assert meta["noop"] == {"versionNegotiation": "legacy", "timeout": 150_000}
    assert STUB_SESSION_TOKEN_ENV not in json.dumps(array), "a user server gets no token"


@pytest.mark.parametrize(
    ("entry", "batch", "over", "why"),
    [
        ({"command": "u", "env": {"K": "${K}"}}, None, {}, "a reference KAS expands only there"),
        ({"command": "u", "cwd": "/w"}, None, {}, "a key the element does not reproduce"),
        ({"command": "u", "disabled": "no"}, None, {}, "a key the element does not reproduce"),
        ({"command": "u", "versionNegotiation": "bogus"}, None, {}, "a value KAS rejects"),
        ({"command": "u", "versionNegotiation": ["legacy"]}, None, {}, "a value KAS rejects"),
        ({"type": "http", "url": "https://x"}, None, {}, "a remote server"),
        ({"command": "u"}, "file", {}, "a same-named mcp.json server"),
        ({"command": "u"}, "other", {}, "a same-named server another agent declares"),
        ({"command": "u"}, "caller", {}, "a name the caller's array carries"),
        ({"command": "u"}, "unstamped", {}, "no stamp to tell a same-named mcp.json server"),
        ({"command": "u"}, None, {"tools": ["@u/one"]}, "the agent mounts one tool of it"),
        ({"command": "u"}, None, {"excludedTools": ["@mcp", "@powers"]}, "every MCP tool held"),
        ({"command": "u"}, None, {"excludedTools": ["@*/two"]}, "a glob may cover a tool"),
        ({"command": "u"}, None, {"excludedTools": ["@u*"]}, "a glob may cover the server"),
        ({"command": "u"}, None, {"excludedTools": ["*delete*"]}, "a glob may cross the slash"),
        ({"command": "u"}, None, {"excludedTools": ["@u/delete_*"]}, "a glob on its own tools"),
        ({"command": "u"}, None, {"excludedTools": ["@?/two"]}, "a one-character server glob"),
        ({"command": "u"}, None, {"excludedTools": ["@u"]}, "the agent holds the server back"),
        ({"command": "u"}, None, {"excludedTools": ["@m*"]}, "a glob may match the mcp tag"),
        ({"command": "u"}, None, {"excludedTools": ["@mc?"]}, "a ? glob may match the tag"),
        ({"command": "u"}, None, {"excludedTools": ["mcp_*"]}, "a glob may match a tool id"),
        ({"command": "u"}, None, {"excludedTools": ["mcp_u_two"]}, "the id of one of its tools"),
    ],
)
def test_a_user_server_keeps_the_block_when_it_cannot_move_exactly(entry, batch, over, why):
    stamp = {**_STAMP, "fileServers": {"u": []}} if batch == "file" else _STAMP
    active = _active({"u": entry}, stamp=None if batch == "unstamped" else stamp, **over)
    other = {"id": "helper", "prompt": "h", "mcpServers": {"u": {"command": "theirs"}}}
    custom = [active, other] if batch == "other" else [active]
    caller = [{"name": "u", "command": "stub", "args": [], "env": []}] if batch == "caller" else []
    agents, array = hoist_servers_for_session(custom, "kirocrew", caller, user_servers=True)
    assert agents[0]["mcpServers"] == {"u": entry}, why
    assert [e for e in array if e not in caller] == [], why


def test_a_tool_the_agent_holds_back_by_name_moves_with_the_server_switched_off():
    # A disabledTools list lands in excludedTools as @<server>/<tool>; the moved
    # element carries it where KAS applies it to every agent, sub-agents included.
    active = _active({"u": {"command": "u"}}, excludedTools=["@u/two", "@other/x"])
    agents, array = hoist_servers_for_session([active], "kirocrew", [], user_servers=True)
    assert "mcpServers" not in agents[0]
    assert _element(array, "u")["_meta"]["kiro"]["disabledTools"] == ["two"]
    assert agents[0]["excludedTools"] == ["@u/two", "@other/x"]


def test_an_exclusion_of_another_server_or_a_built_in_still_moves_it():
    over = {"excludedTools": ["@other/x", "@builtin/fs_write", "execute_bash"]}
    agents, array = hoist_servers_for_session(
        [_active({"u": {"command": "u"}}, **over)], "kirocrew", [], user_servers=True
    )
    assert _element(array, "u") is not None and "mcpServers" not in agents[0]


@pytest.mark.parametrize(
    "excluded",
    [
        ["@powers"],
        ["shell*"],
        ["fs_?rite"],
        ["delete_*"],
        ["@other/delete_*"],
        ["@o*/x"],
        ["@u2/x", "@uu*"],
    ],
)
def test_a_tag_or_glob_that_cannot_match_its_tools_still_moves_it(excluded):
    # The engine matches an entry against ``mcp_u_<tool>``, ``@u/<tool>``, ``@u``
    # and ``@mcp``; none of these can match one of those.
    agents, array = hoist_servers_for_session(
        [_active({"u": {"command": "u"}}, excludedTools=excluded)],
        "kirocrew",
        [],
        user_servers=True,
    )
    assert _element(array, "u") is not None and "mcpServers" not in agents[0], excluded


def test_without_the_engine_flag_user_servers_stay_in_the_block():
    active = _active({"u": {"command": "u"}})
    agents, array = hoist_servers_for_session([active], "kirocrew", [])
    assert agents == [active] and array == []


def test_every_other_agent_of_the_batch_excludes_a_moved_user_server():
    # The session-level array reaches every agent of the batch; a target never saw
    # the server in the active agent's block.
    target = {"id": "helper", "prompt": "h", "tools": ["*"], "excludedTools": ["@x/y"]}
    agents, array = hoist_servers_for_session(
        [_active({"u": {"command": "u"}}), target], "kirocrew", [], user_servers=True
    )
    assert _element(array, "u") is not None
    assert agents[1]["excludedTools"] == ["@x/y", "@u"]
    assert "excludedTools" not in agents[0], "the active agent keeps its server"
    assert target["excludedTools"] == ["@x/y"], "the caller's entry is copied, never mutated"


def test_a_moved_user_server_is_still_left_to_the_first_turn_when_a_person_waits():
    agents, array = hoist_servers_for_session(
        [_active({"u": {"command": "u"}})], "kirocrew", [], user_servers=True
    )
    params = {"mcpServers": array, "_meta": {"kiro": {"customAgents": agents}}}
    person = StartPriority.FOREGROUND
    assert first_prompt_brief_wait(params, "kirocrew", (), person) == ()
    assert left_to_first_turn(params, "kirocrew", (), person) == (("u",), 0)
    # Nobody waiting: the start waits for the agent's own servers, as it did in the block.
    assert first_prompt_brief_wait(params, "kirocrew", (), StartPriority.BACKGROUND) == ("u",)


@pytest.mark.parametrize(
    ("bundle", "relay", "reads"),
    [
        ("0.66.111", "", True),
        ("", "0.66.117", False),  # a relay reading is no engine Crew runs
        ("3.0.0", "", True),
        ("0.66.110", "", False),
        ("", "0.66.102", False),
        ("", "", False),
    ],
)
def test_the_engine_flag_follows_the_spawned_engine(bundle, relay, reads):
    # Imported here, so prove.py's revert of the production hunks fails this test
    # rather than the whole file's collection.
    from kiro_crew.acp.kas_engine_features import engine_reads_session_mcp_timeout

    harness = SimpleNamespace(bundle_engine_version=bundle, relay_engine_version=relay)
    assert engine_reads_session_mcp_timeout(harness) is reads


def test_another_backends_harness_has_no_engine_flag():
    from kiro_crew.acp.kas_engine_features import engine_reads_session_mcp_timeout

    assert engine_reads_session_mcp_timeout(object()) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("built", "engine", "remote", "hoists"),
    [
        ([{"id": "probe"}], "0.66.117", None, True),
        ([{"id": "probe"}], "0.66.102", None, False),
        ([{"id": "probe"}], "0.66.117", {"server": {}, "workdir": "/w"}, False),
        (None, "0.66.117", None, False),
    ],
    ids=["kas", "old-engine", "remote-workspace", "no-payload"],
)
async def test_the_payload_seam_sets_the_flag_from_the_spawned_engine(
    monkeypatch, built, engine, remote, hoists
):
    rt, _, _ = _make_runtime()
    extras = SessionExtras(custom_agents=built)
    rt._harness_resolved = SimpleNamespace(
        session_extras=AsyncMock(return_value=extras), bundle_engine_version=engine
    )
    rt._remote_workspace = remote
    monkeypatch.setattr(rt, "_refuse_if_loader_unreachable", lambda agent, agents: None)
    assert (await rt._kas_custom_agents("probe")).hoist_user_servers is hoists


@pytest.mark.asyncio
@pytest.mark.parametrize("served", [True, False], ids=["site-served", "site-not-served"])
async def test_the_payload_seam_moves_crews_registry_pointers_only_where_the_site_is_served(
    monkeypatch, served
):
    """Under an MCP registry the hoist is told to move Crew's own marked servers."""
    from kiro_crew import kas_registry_loopback

    rt, _, _ = _make_runtime()
    rt._harness_resolved = SimpleNamespace(
        session_extras=AsyncMock(return_value=SessionExtras(custom_agents=[{"id": "probe"}])),
        bundle_engine_version="0.66.117",
    )
    monkeypatch.setattr(rt, "_refuse_if_loader_unreachable", lambda agent, agents: None)
    kas_registry_loopback.set_listening(served)
    assert (await rt._kas_custom_agents("probe")).hoist_registry_pointers is served


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["new", "load"])
@pytest.mark.parametrize("moves", [True, False], ids=["engine-reads", "older-engine"])
async def test_the_request_sends_the_user_server_session_level_on_new_and_load(
    monkeypatch, resume, moves
):
    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    sent: list[tuple[str, dict]] = []

    async def _fake_send(method, params, timeout=None):
        sent.append((method, params))
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "sid-kas-new"}
        return {}

    async def _fake_extras(agent, **_kw):
        # ``@external``, not ``"*"``: a ``"*"`` agent mounts the sub-agent tool, and
        # then no start agent is registered (``kas_start_agent.with_start_agent``).
        return SessionExtras(
            custom_agents=[_active({"external": {"command": "ext"}}, tools=["@external"])]
        )

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    # Readiness is its own concern; this test is about what the request carried.
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", AsyncMock(return_value=None))
    monkeypatch.setattr(AcpSessionHandle, "wait_mounted_mcp", AsyncMock(return_value=None))
    rt._acp_backend = ACP_BACKEND_KAS
    # The real payload seam (``_kas_custom_agents``) sets the flag from the engine
    # the harness spawned; only the harness's payload build is stubbed.
    harness = rt._harness
    monkeypatch.setattr(harness, "session_extras", _fake_extras)
    monkeypatch.setattr(harness, "bundle_engine_version", "0.66.117" if moves else "0.66.102")
    monkeypatch.setattr(rt, "_refuse_if_loader_unreachable", lambda agent, agents: None)

    if resume:
        await rt.load_session("", "sid-kas-load", cwd="/work", agent="kirocrew")
        method = METHOD_SESSION_LOAD
    else:
        await rt.create_session(cwd="/work", agent="kirocrew")
        method = METHOD_SESSION_NEW
    params = next(p for m, p in sent if m == method)
    agent_block, *rest = params["_meta"]["kiro"]["customAgents"]
    # The start agent is registered only while the block still holds a server to queue.
    assert [a["id"] for a in rest] == ([] if moves else [START_AGENT_ID])
    element = _element(params["mcpServers"], "external")
    if moves:
        assert element is not None and element["_meta"]["kiro"] == {
            "versionNegotiation": "legacy",
            "timeout": 150_000,
        }
        assert "external" not in agent_block.get("mcpServers", {})
    else:
        assert element is None
        assert "external" in agent_block["mcpServers"]
