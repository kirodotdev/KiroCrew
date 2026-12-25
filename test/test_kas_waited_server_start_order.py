"""On KAS, a server every prompt waits for is not queued behind the agent's other servers.

KAS connects a process's MCP servers a few at a time in the order they are
declared. A session that starts in the start agent (``kas_start_agent``) queues
the session-level ``mcpServers`` array before the active agent's own block; one
that starts in its own agent queues the block first, in the order it is sent.
``hoist_servers_for_session`` moves the agent's own stdio servers into that
array, a waited one right after Crew's own with ``waitForReady`` in its
``_meta.kiro`` (the only place KAS reads it there), and only when every server
of the block moves. Each prompt waits for that server only for its own
``timeout``, so with other servers ahead of it the wait ends first and the
prompt is refused.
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
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
)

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


def _hoist_raw(servers, *others, session_servers=(), **over):
    batch = [_active(servers, **over), *others]
    before = json.loads(json.dumps(batch))
    agents, array = hoist_servers_for_session(
        batch, "kirocrew", list(session_servers), user_servers=True
    )
    assert batch == before, "the projection is not mutated"
    return agents, array


def _hoist(servers, *others, **over):
    agents, array = _hoist_raw(servers, *others, **over)
    block = agents[0].get("mcpServers", {})
    return block, [element["name"] for element in array], with_start_agent(agents) is not None


def _waits(element):
    return element.get("_meta", {}).get("kiro", {}).get("waitForReady")


def test_a_waited_server_moves_first_when_every_server_of_the_block_moves():
    agents, array = _hoist_raw({**_PLAIN, "waited": _waited()})
    assert "mcpServers" not in agents[0], "the agent's other servers start once too"
    assert with_start_agent(agents) is None, "an empty block queues nothing behind the array"
    assert [e["name"] for e in array] == ["waited", *sorted(_PLAIN)]
    assert _waits(array[0]) is True and array[0]["_meta"]["kiro"]["timeout"] == 10_000
    assert "waitForReady" not in array[0], "KAS drops the key at the top level"
    assert not [e for e in array[1:] if _waits(e)]


def test_a_waited_server_with_named_tools_held_back_moves_and_carries_them():
    # A disabledTools list reaches the hoist as @<server>/<tool> refs. Left in the
    # block, the waited server queued behind every pooled stub of the array.
    servers = {"waited": _waited(), **_PLAIN}
    held = ["@waited/login", "@waited/share_link", "@waited/login"]
    agents, array = _hoist_raw(servers, excludedTools=held)
    assert "mcpServers" not in agents[0]
    assert [e["name"] for e in array] == ["waited", *sorted(_PLAIN)]
    kiro = array[0]["_meta"]["kiro"]
    assert kiro["disabledTools"] == ["login", "share_link"], "off for every agent, sub-agents too"
    assert kiro["waitForReady"] is True
    assert agents[0]["excludedTools"] == held, "the agent's own list is unchanged"
    assert not [e for e in array[1:] if "disabledTools" in e["_meta"]["kiro"]]


@pytest.mark.parametrize("ref", ["@waited/share_*", "@waited", "@mcp", "mcp_*"])
def test_no_user_server_moves_while_a_waited_one_keeps_the_block(ref):
    servers = {"waited": _waited(), **_PLAIN}
    block, moved, start_agent = _hoist(servers, excludedTools=["@waited/login", ref])
    assert start_agent
    assert moved == [], f"{moved} would connect before the server every prompt waits for"
    assert list(block) == list(servers)
    assert block["waited"] == servers["waited"]


def test_a_server_the_agent_launches_starts_before_every_pooled_stub():
    crew = {"name": "kirocrew-core", "command": "kc", "args": [], "env": []}
    servers = {"waited": _waited(), "u0": _PLAIN["u0"]}
    _agents, array = _hoist_raw(
        servers, excludedTools=["@waited/login"], session_servers=[_stub("aa"), crew, _stub("bb")]
    )
    assert [e["name"] for e in array] == ["kirocrew-core", "waited", "u0", "aa", "bb"]


def test_the_block_starts_its_waited_servers_first_wherever_they_sit_in_the_map():
    stuck = {"command": "s-mcp", "cwd": "/w"}
    servers = {"u0": _PLAIN["u0"], "w1": _waited(), "s": stuck, "w2": _waited(), "u1": _PLAIN["u1"]}
    block, moved, _start_agent = _hoist({**servers, "w2": {**_waited(), "cwd": "/w"}})
    assert moved == ["w1"], "a server that cannot move keeps the others in the block"
    assert list(block) == ["w2", "u0", "s", "u1"]
    assert block["s"] == stuck and block["u0"] == servers["u0"]


def test_a_waited_server_moves_alone_ahead_of_the_stubs_when_another_cannot_move():
    # The internal default agent's shape: a credential vendor's env holds a ${NAME}
    # reference, so it cannot leave the block, and the session starts in the start
    # agent, which queues the array, pooled stubs included, before the block.
    crew = {"name": "kirocrew-core", "command": "kc", "args": [], "env": []}
    vendor = {"command": "creds", "env": {"URL": "${CREDS_URL}"}}
    servers = {"vendor": vendor, "waited": _waited(), "u0": _PLAIN["u0"]}
    agents, array = _hoist_raw(
        servers, excludedTools=["@waited/login"], session_servers=[_stub("aa"), crew]
    )
    assert [e["name"] for e in array] == ["kirocrew-core", "waited", "aa"]
    assert array[1]["_meta"]["kiro"]["disabledTools"] == ["login"] and _waits(array[1])
    assert agents[0]["mcpServers"] == {"vendor": vendor, "u0": _PLAIN["u0"]}
    assert with_start_agent(agents) is not None, "the block still queues behind the array"


def _stub(name, **keys):
    from kiro_crew.mcp_gateway import STUB_MODULE

    args = ["-m", STUB_MODULE, "--server", name, "--agent", "kirocrew"]
    return {"name": name, "command": "/usr/bin/python3", "args": args, "env": [], **keys}


def test_a_pooled_waited_server_is_waited_for_and_goes_right_after_crews_own():
    from kiro_crew.acp.kas_agents_session_hoist import waited_start_secs

    crew = {"name": "kirocrew-core", "command": "kc", "args": [], "env": []}
    pooled = [_stub("aa"), _stub("zz-waited", waitForReady=True), crew, _stub("bb")]
    _agents, array = _hoist_raw({}, session_servers=pooled)
    assert [e["name"] for e in array] == ["kirocrew-core", "zz-waited", "aa", "bb"]
    assert _waits(array[1]) is True, "KAS reads the key only in _meta.kiro"
    assert [_waits(e) for e in array[2:]] == [None, None]
    assert waited_start_secs({"mcpServers": array}) == 150.0, "the agent block's default"


def test_crews_two_longest_lists_start_last_of_crews_own():
    """A Bot chat's seven: dashboard and panel arrive pooled ahead of the rest, and KAS
    would start dashboard and core in its first four slots without the rank."""
    names = ["dashboard", "panel", "core", "cron", "guide", "mate", "work"]
    crew = [{"name": f"kirocrew-{n}", "command": "kc", "args": [], "env": []} for n in names]
    _agents, array = _hoist_raw({}, session_servers=[_stub("aa"), *crew])
    order = ["panel", "cron", "guide", "mate", "work", "dashboard", "core"]
    assert [e["name"] for e in array] == [*(f"kirocrew-{n}" for n in order), "aa"]


def test_a_pooled_waited_server_the_active_agent_does_not_load_holds_nothing_back():
    from kiro_crew.acp.kas_agents_session_hoist import waited_start_secs

    # A settings-file server only a sub-agent target loads keeps its stub in the array.
    active = {**_active({}), CREW_SETTINGS_MCP_KEY: {**_STAMP, "fileServers": {"zz-waited": []}}}
    crew = {"name": "kirocrew-core", "command": "kc", "args": [], "env": []}
    pooled = [crew, _stub("aa"), _stub("zz-waited", waitForReady=True)]
    _agents, array = hoist_servers_for_session([active], "kirocrew", pooled, user_servers=True)
    assert [e["name"] for e in array] == ["kirocrew-core", "aa", "zz-waited"]
    assert _waits(array[2]) is None and array[2]["_meta"]["kiro"]["timeout"] == 150_000
    assert waited_start_secs({"mcpServers": array}) == 0


def _element(kiro):
    return {"name": "s", "command": "s", "args": [], "env": [], "_meta": {"kiro": kiro}}


_WAITED_20S = _element({"waitForReady": True, "timeout": 20_000})


@pytest.mark.parametrize(
    ("array", "block", "secs"),
    [
        pytest.param([_element({"timeout": 150_000})], {}, 0, id="nothing-waited"),
        pytest.param([_WAITED_20S], {}, 20, id="its-budget"),
        pytest.param([_element({"waitForReady": True})], {}, 60, id="kas-default"),
        pytest.param([_element({"waitForReady": True, "timeout": 900_000})], {}, 600, id="kas-cap"),
        pytest.param(
            [_WAITED_20S],
            {"w": {"command": "w", "waitForReady": True, "timeout": 200_000}},
            200,
            id="the-starting-agents-block-too",
        ),
        pytest.param([], {"w": {"command": "w", "waitForReady": True}}, 0, id="block-only"),
    ],
)
def test_session_new_waits_as_long_as_kas_holds_it(array, block, secs):
    """KAS holds session/new for every waited server once the array carries one."""
    from kiro_crew.acp.kas_agents_session_hoist import waited_start_secs

    other = {"id": "helper", "mcpServers": {"h": {"waitForReady": True, "timeout": 500_000}}}
    agents = [{"id": "kirocrew", "mcpServers": block}, other]
    params = {
        "mcpServers": array,
        "_meta": {"kiro": {"customAgents": agents, "modeId": "kirocrew"}},
    }
    assert waited_start_secs(params) == secs, "another agent's block is not started"


@pytest.mark.parametrize(
    "tools",
    ["*", ["*"], ["@builtin", "@waited", *(f"@{name}" for name in _PLAIN)]],
    ids=["all-tools", "all-tools-in-a-list", "builtin-tools"],
)
def test_a_session_that_starts_in_its_own_agent_connects_the_waited_server_first(tools):
    """It queues the block ahead of the array: here the block is left with none of them."""
    block, moved, start_agent = _hoist({**_PLAIN, "waited": _waited()}, tools=tools)
    assert not start_agent, "an agent with the sub-agent tool starts in itself"
    assert block == {} and moved == ["waited", *sorted(_PLAIN)]


def test_a_full_batch_starts_in_its_own_agent_with_the_waited_server_first():
    others = [{"id": f"target-{i}", "prompt": "p"} for i in range(KAS_MAX_CUSTOM_AGENTS - 1)]
    block, moved, start_agent = _hoist({**_PLAIN, "waited": _waited()}, *others)
    assert not start_agent
    assert block == {} and moved == ["waited", *sorted(_PLAIN)]


def test_servers_that_cannot_move_start_behind_the_waited_one_too():
    stuck = {f"s{i}": {"command": f"s{i}-mcp", "cwd": "/w"} for i in range(4)}
    block, moved, _start_agent = _hoist({**stuck, "waited": _waited(), **_PLAIN}, tools="*")
    assert moved == [], "moved, the waited server would connect behind the block's"
    assert list(block) == ["waited", *stuck, *_PLAIN]


def test_a_server_that_does_not_ask_to_be_waited_for_holds_nothing_back():
    agents, array = _hoist_raw({"unwaited": _waited(wait=False), **_PLAIN})
    assert [e["name"] for e in array] == sorted(["unwaited", *_PLAIN]), "each starts once"
    assert "mcpServers" not in agents[0] and not [e for e in array if _waits(e)]


def test_a_waited_entry_that_is_not_a_bool_keeps_only_itself_in_the_block():
    servers = {"odd": {**_waited(), "waitForReady": "true"}, **_PLAIN}
    block, moved, _start_agent = _hoist(servers)
    assert block == {"odd": servers["odd"]} and moved == sorted(_PLAIN)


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

    timeouts: dict[str, float | None] = {}

    async def _fake_send(method, params, timeout=None):
        sent.append((method, params))
        timeouts[method] = timeout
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
    method, params = next((m, p) for m, p in sent if m in (METHOD_SESSION_LOAD, METHOD_SESSION_NEW))
    batch = params["_meta"]["kiro"]["customAgents"]
    assert [a["id"] for a in batch] == ["kirocrew"], "no start agent beside the sub-agent tool"
    assert "mcpServers" not in batch[0], "every server of the block moved"
    user = [e for e in params["mcpServers"] if e["name"] in ("u0", "u1", "waited")]
    assert [e["name"] for e in user] == ["waited", "u0", "u1"]
    assert _waits(user[0]) is True
    budget = await rt._session_start_budget()
    # KAS holds session/new, not session/load or set_mode, while the waited one connects.
    assert timeouts[method] == budget + (10 if method == METHOD_SESSION_NEW else 0)
    if method == METHOD_SESSION_NEW:
        assert timeouts[METHOD_SET_MODE] == budget
