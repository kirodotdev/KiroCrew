"""On KAS, a registered sub-agent's own stdio MCP servers start once, not twice.

KAS probes every ``customAgents`` block server with ``server/discover`` first, so
``hoist_servers_for_session`` moves a registered sub-agent's stdio servers to the
session-level array pinned to ``legacy``, when no agent outside the batch can run,
and every other entry of the batch excludes them.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp.kas_agents import hoist_servers_for_session
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.mcp_start_wait import first_prompt_brief_wait, left_to_first_turn
from kiro_crew.start_priority import StartPriority

_STAMP = {"timeout": 150_000, "fileServers": {}, "declared": [], "legacy": False, "optedIn": False}
#: What ``availableAgents: ["helper"]`` projects on the session's own entry.
_ONLY_HELPER = {"capability": "subagent", "match": ["*"], "exclude": ["helper"], "effect": "deny"}


def _active(servers=None, rules=(_ONLY_HELPER,), **over):
    entry = {"id": "kirocrew", "prompt": "p", "tools": ["*"], CREW_SETTINGS_MCP_KEY: _STAMP}
    if servers is not None:
        entry["mcpServers"] = servers
    return {**entry, "permissions": {"rules": list(rules)}, **over}


def _target(servers, **over):
    entry = {"id": "helper", "prompt": "h", "tools": ["read", "@u"], "mcpServers": servers}
    return {**entry, CREW_SETTINGS_MCP_KEY: _STAMP, **over}


def _element(array, name):
    return next((e for e in array if e.get("name") == name), None)


def test_a_targets_stdio_server_moves_pinned_to_legacy_and_others_exclude_it():
    exclude = {**_ONLY_HELPER, "exclude": ["helper", "other"]}
    shell = {"capability": "shell", "effect": "deny"}
    # "other" does not name ``v`` in its tools, so ``v`` stays in its block.
    other = _target({"v": {"command": "v-mcp"}}, id="other", tools=["read"])
    batch = [
        _active({"own": {"command": "o"}}, rules=(shell, exclude)),
        _target({"u": {"command": "u-mcp"}}),
        other,
    ]
    before = json.loads(json.dumps(batch))
    agents, array = hoist_servers_for_session(batch, "kirocrew", [], user_servers=True)

    assert batch == before, "the projection is not mutated"
    assert _element(array, "u") == {
        "name": "u",
        "command": "u-mcp",
        "args": [],
        "env": [],
        "type": "stdio",
        "_meta": {"kiro": {"versionNegotiation": "legacy", "timeout": 150_000}},
    }
    assert "mcpServers" not in agents[1]
    assert agents[1]["excludedTools"] == ["@own"], "the target keeps its server"
    assert agents[0]["excludedTools"] == ["@u"], "the session's own agent never reached it"
    assert _element(array, "own") is not None and "mcpServers" not in agents[0]
    assert agents[2]["mcpServers"] == {"v": {"command": "v-mcp"}}
    assert sorted(agents[2]["excludedTools"]) == ["@own", "@u"]


@pytest.mark.parametrize(
    ("active_over", "target_over", "servers", "why"),
    [
        ({"rules": ()}, {}, None, "the engine's roster answers the session's own agent"),
        ({"rules": ({**_ONLY_HELPER, "exclude": ["help*"]},)}, {}, None, "a pattern"),
        ({"rules": ({**_ONLY_HELPER, "exclude": ["other"]},)}, {}, None, "an agent off the batch"),
        ({}, {"tools": "*"}, None, "the target may run an agent of the roster"),
        ({}, {"tools": ["@u", "subagent_x"]}, None, "the target may run an agent"),
        ({}, {"tools": ["@u/one"]}, None, "the target mounts one tool of it"),
        ({}, {CREW_SETTINGS_MCP_KEY: None}, None, "no stamp to tell a mcp.json server"),
        ({}, {CREW_SETTINGS_MCP_KEY: {**_STAMP, "fileServers": {"u": []}}}, None, "mcp.json"),
        ({}, {}, {"u": {"command": "theirs"}}, "the session's own agent declares it too"),
    ],
)
def test_a_targets_server_keeps_the_block_when_it_cannot_move(
    active_over, target_over, servers, why
):
    target = _target({"u": {"command": "u-mcp"}}, **target_over)
    batch = [_active(servers, **active_over), target]
    agents, array = hoist_servers_for_session(batch, "kirocrew", [], user_servers=True)
    assert agents[1]["mcpServers"] == {"u": {"command": "u-mcp"}}, why
    assert _element(array, "u") is None or servers is not None, why
    assert "excludedTools" not in agents[0] or "@u" not in agents[0]["excludedTools"], why


def test_an_entry_denied_every_sub_agent_does_not_hold_the_move_back():
    deny_all = {"capability": "subagent", "effect": "deny"}
    batch = [_active(rules=(deny_all,)), _target({"u": {"command": "u-mcp"}})]
    agents, array = hoist_servers_for_session(batch, "kirocrew", [], user_servers=True)
    assert _element(array, "u") is not None and "mcpServers" not in agents[1]


def test_without_the_engine_flag_a_targets_servers_stay_in_the_block():
    batch = [_active(), _target({"u": {"command": "u-mcp"}})]
    agents, array = hoist_servers_for_session(batch, "kirocrew", [])
    assert agents[1]["mcpServers"] == {"u": {"command": "u-mcp"}} and array == []


def test_no_start_waits_for_a_targets_moved_server_and_no_turn_is_told_of_it():
    batch = [_active(), _target({"u": {"command": "u-mcp"}})]
    agents, array = hoist_servers_for_session(batch, "kirocrew", [], user_servers=True)
    params = {"mcpServers": array, "_meta": {"kiro": {"customAgents": agents}}}
    assert first_prompt_brief_wait(params, "kirocrew", (), StartPriority.BACKGROUND) == ()
    assert first_prompt_brief_wait(params, "kirocrew", (), StartPriority.FOREGROUND) == ()
    assert left_to_first_turn(params, "kirocrew", (), StartPriority.FOREGROUND) == ((), 0)
