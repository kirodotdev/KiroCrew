"""On KAS, a server every prompt waits for is not queued behind the agent's moved servers.

KAS connects a process's MCP servers a few at a time in the order they are
declared, and queues the session-level ``mcpServers`` array before the active
agent's own block when the session starts in the start agent
(``kas_start_agent``). ``hoist_servers_for_session`` moves the agent's own stdio
servers into that array, but an entry that sets ``waitForReady`` keeps the block.
Each prompt waits for that server only for its own ``timeout``, so with every
other server ahead of it the wait ends first and the prompt is refused.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp.kas_agents import hoist_servers_for_session
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY

#: What ``kas_settings_mcp.stamp_settings_mcp`` puts on the active entry.
_STAMP = {"timeout": 150_000, "fileServers": {}, "declared": [], "legacy": False, "optedIn": False}

_PLAIN = {f"u{i}": {"command": f"u{i}-mcp"} for i in range(6)}


def _waited(wait=True):
    entry = {"command": "node", "args": ["waited.mjs"], "waitForReady": wait}
    return {**entry, "timeout": 10_000}  # flake-ok: server spec data


def _active(servers, **over):
    entry = {"id": "kirocrew", "prompt": "p", "tools": ["*"], "mcpServers": servers, **over}
    return {**entry, CREW_SETTINGS_MCP_KEY: _STAMP}


def _hoist(servers, **over):
    active = _active(servers, **over)
    before = json.loads(json.dumps(active))
    agents, array = hoist_servers_for_session([active], "kirocrew", [], user_servers=True)
    assert active == before, "the projection is not mutated"
    return agents[0].get("mcpServers", {}), [element["name"] for element in array]


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({}, id="mounted-whole"),
        pytest.param({"excludedTools": ["@waited/login"]}, id="one-tool-held-back"),
    ],
)
def test_no_user_server_moves_ahead_of_a_server_every_prompt_waits_for(over):
    servers = {"waited": _waited(), **_PLAIN}
    block, moved = _hoist(servers, **over)
    assert moved == [], f"{moved} would connect before the server every prompt waits for"
    assert list(block) == list(servers), "the block keeps its author's start order"
    assert block["waited"] == servers["waited"]


def test_the_waited_server_holds_the_others_wherever_it_sits_in_the_map():
    block, moved = _hoist({**_PLAIN, "waited": _waited()})
    assert moved == [] and list(block) == [*_PLAIN, "waited"]


def test_a_server_that_does_not_ask_to_be_waited_for_holds_nothing_back():
    block, moved = _hoist({"unwaited": _waited(wait=False), **_PLAIN})
    assert moved == sorted(_PLAIN), "the agent's other servers still start once"
    assert list(block) == ["unwaited"], "its extra key keeps only itself in the block"


def test_without_a_waited_server_every_user_server_still_moves():
    block, moved = _hoist(dict(_PLAIN))
    assert moved == sorted(_PLAIN) and block == {}


def test_another_agents_waited_server_holds_nothing_back():
    helper = {"id": "helper", "prompt": "h", "mcpServers": {"waited": _waited()}}
    active = _active(dict(_PLAIN))
    agents, array = hoist_servers_for_session([active, helper], "kirocrew", [], user_servers=True)
    assert [element["name"] for element in array] == sorted(_PLAIN)
    assert agents[1]["mcpServers"] == helper["mcpServers"]
