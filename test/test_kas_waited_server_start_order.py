"""On KAS, a server every prompt waits for is not queued behind the agent's other servers.

KAS connects a process's MCP servers a few at a time in the order they are
declared. A session that starts in the start agent (``kas_start_agent``) queues
the session-level ``mcpServers`` array before the active agent's own block; one
that starts in its own agent queues the block first, in the order it is sent.
``hoist_servers_for_session`` moves the agent's own stdio servers into that
array, but an entry that sets ``waitForReady`` keeps the block. Each prompt
waits for that server only for its own ``timeout``, so with every other server
ahead of it the wait ends first and the prompt is refused.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_agents import KAS_MAX_CUSTOM_AGENTS, hoist_servers_for_session
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.kas_start_agent import with_start_agent
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD, METHOD_SESSION_NEW

#: What ``kas_settings_mcp.stamp_settings_mcp`` puts on the active entry.
_STAMP = {"timeout": 150_000, "fileServers": {}, "declared": [], "legacy": False, "optedIn": False}

_PLAIN = {f"u{i}": {"command": f"u{i}-mcp"} for i in range(6)}


def _waited(wait=True):
    entry = {"command": "node", "args": ["waited.mjs"], "waitForReady": wait}
    return {**entry, "timeout": 10_000}  # flake-ok: server spec data


def _active(servers, **over):
    # Each server named whole and no ``*``: the agent reaches every server whole
    # and does not mount the engine's sub-agent tool, so it gets the start agent.
    tools = [f"@{name}" for name in servers]
    entry = {"id": "kirocrew", "prompt": "p", "tools": tools, "mcpServers": servers, **over}
    return {**entry, CREW_SETTINGS_MCP_KEY: _STAMP}


def _hoist(servers, *others, **over):
    batch = [_active(servers, **over), *others]
    before = json.loads(json.dumps(batch))
    agents, array = hoist_servers_for_session(batch, "kirocrew", [], user_servers=True)
    assert batch == before, "the projection is not mutated"
    block = agents[0].get("mcpServers", {})
    return block, [element["name"] for element in array], with_start_agent(agents) is not None


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({}, id="mounted-whole"),
        pytest.param({"excludedTools": ["@waited/login"]}, id="one-tool-held-back"),
    ],
)
def test_no_user_server_moves_ahead_of_a_server_every_prompt_waits_for(over):
    servers = {"waited": _waited(), **_PLAIN}
    block, moved, start_agent = _hoist(servers, **over)
    assert start_agent, "the array is queued before the block"
    assert moved == [], f"{moved} would connect before the server every prompt waits for"
    assert list(block) == list(servers)
    assert block["waited"] == servers["waited"]


def test_the_block_starts_its_waited_servers_first_wherever_they_sit_in_the_map():
    servers = {"u0": _PLAIN["u0"], "w1": _waited(), "u1": _PLAIN["u1"], "w2": _waited()}
    block, moved, _start_agent = _hoist(servers)
    assert moved == []
    assert list(block) == ["w1", "w2", "u0", "u1"]
    assert block == servers, "the same entries, in another order"


@pytest.mark.parametrize(
    "tools",
    ["*", ["*"], ["@builtin", "@waited", *(f"@{name}" for name in _PLAIN)]],
    ids=["all-tools", "all-tools-in-a-list", "builtin-tools"],
)
def test_a_session_that_starts_in_its_own_agent_connects_the_waited_server_first(tools):
    """It queues the block ahead of the array, in the order the block is sent."""
    block, moved, start_agent = _hoist({**_PLAIN, "waited": _waited()}, tools=tools)
    assert not start_agent, "an agent with the sub-agent tool starts in itself"
    assert moved == [], "the waited server holds the others wherever it sits in the map"
    assert list(block) == ["waited", *_PLAIN]


def test_a_full_batch_starts_in_its_own_agent_with_the_waited_server_first():
    others = [{"id": f"target-{i}", "prompt": "p"} for i in range(KAS_MAX_CUSTOM_AGENTS - 1)]
    block, moved, start_agent = _hoist({**_PLAIN, "waited": _waited()}, *others)
    assert not start_agent
    assert moved == [] and list(block) == ["waited", *_PLAIN]


def test_servers_that_cannot_move_start_behind_the_waited_one_too():
    stuck = {f"s{i}": {"command": f"s{i}-mcp", "cwd": "/w"} for i in range(4)}
    block, _moved, _start_agent = _hoist({**stuck, "waited": _waited()}, tools="*")
    assert list(block) == ["waited", *stuck]


def test_a_server_that_does_not_ask_to_be_waited_for_holds_nothing_back():
    block, moved, _start_agent = _hoist({"unwaited": _waited(wait=False), **_PLAIN})
    assert moved == sorted(_PLAIN), "the agent's other servers still start once"
    assert list(block) == ["unwaited"], "its extra key keeps only itself in the block"


def test_without_a_waited_server_every_user_server_still_moves():
    block, moved, _start_agent = _hoist(dict(_PLAIN))
    assert moved == sorted(_PLAIN) and block == {}


def test_another_agents_waited_server_holds_nothing_back():
    helper = {"id": "helper", "prompt": "h", "mcpServers": {"waited": _waited()}}
    active = _active(dict(_PLAIN))
    agents, array = hoist_servers_for_session([active, helper], "kirocrew", [], user_servers=True)
    assert [element["name"] for element in array] == sorted(_PLAIN)
    assert agents[1]["mcpServers"] == helper["mcpServers"]


@pytest.fixture
def _mcp_free_drain(_floor_monkeypatch):
    """No MCP server starts here, so the drain ends once the queue goes quiet."""
    import kiro_crew.acp.session_handle as sh

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["new", "load"])
async def test_the_request_of_an_all_tools_agent_puts_the_waited_server_first(
    monkeypatch, _mcp_free_drain, resume
):
    """What ``session/new`` and ``session/load`` carry for an agent that starts in itself."""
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
        servers = {"u0": _PLAIN["u0"], "u1": _PLAIN["u1"], "waited": _waited()}
        return SessionExtras(custom_agents=[_active(servers, tools=["*"])])

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    # Readiness is its own concern; this test is about what the request carried.
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", AsyncMock(return_value=None))
    monkeypatch.setattr(AcpSessionHandle, "wait_mounted_mcp", AsyncMock(return_value=None))
    rt._acp_backend = ACP_BACKEND_KAS
    harness = rt._harness
    monkeypatch.setattr(harness, "session_extras", _fake_extras)
    monkeypatch.setattr(harness, "bundle_engine_version", "0.66.117")
    monkeypatch.setattr(rt, "_refuse_if_loader_unreachable", lambda agent, agents: None)

    if resume:
        await rt.load_session("", "sid-kas-load", cwd="/work", agent="kirocrew")
    else:
        await rt.create_session(cwd="/work", agent="kirocrew")
    params = next(p for m, p in sent if m in (METHOD_SESSION_LOAD, METHOD_SESSION_NEW))
    batch = params["_meta"]["kiro"]["customAgents"]
    assert [a["id"] for a in batch] == ["kirocrew"], "no start agent beside the sub-agent tool"
    assert list(batch[0]["mcpServers"]) == ["waited", "u0", "u1"]
    assert not [e["name"] for e in params["mcpServers"] if e["name"] in ("u0", "u1")]
