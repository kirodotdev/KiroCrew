"""An app's agent with tools joins the KAS process of the gateway's one pool.

KAS takes Tool Search settings once per process, so a spec that grants no loader
keyed its own agent and spec (``agent_pins_tool_surface``). App agents are written
with a short tools list and no loader, so every app turn founded a KAS process of
its own: a person's two chats and the meetings app's three agents ran on four
processes. An app's agent with tools now gets the ``tool_search`` loader on KAS and
shares; a spec that mounts nothing, an explicit exclusion and a non-app agent are
unchanged, and an app's turn is an origin that shares, as a chat is.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp import chat_runtime_sharing as crs
from kiro_crew.acp import chat_runtime_sharing_fabric as crs_fabric
from kiro_crew.acp.harness import kas
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings, spec_grants_tool_search
from kiro_crew.config import paths

APP_AGENT = "meetings--meetings-note-taker"
TOOLS = ["fs_read", "fs_write", "grep", "glob"]
ON = ToolSearchSettings(True)


@pytest.fixture
def agents(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.acp.mcp_start_wait.owning_app_for_start",
        lambda agent: "meetings" if agent.startswith("meetings--") else "",
    )
    folder = paths.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)

    def write(name: str, **spec: object) -> None:
        body = {"name": name, "prompt": "x", **spec}
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")

    return write


def test_an_app_agent_with_tools_shares_the_pool_s_process(agents, runtime_fabric_on):
    agents(APP_AGENT, tools=TOOLS)
    assert crs.agent_pins_tool_surface(None, APP_AGENT, ON) is False
    spec, _ = kas.resolve_projected_spec(paths.kiro_agents_dir(), APP_AGENT, None)
    assert spec_grants_tool_search(spec)
    assert spec["tools"][: len(TOOLS)] == TOOLS
    assert spec["tools"][-1] == "tool_search" and spec["tools"].count("tool_search") == 1


def test_what_keeps_its_own_process_still_does(agents):
    agents("meetings--toolless", tools=[], mcpServers={}, includeMcpJson=False)
    agents("meetings--no-loader", tools=TOOLS, excludedTools=["tool_search"])
    agents("my-own-agent", tools=TOOLS)
    for name in ("meetings--toolless", "meetings--no-loader", "my-own-agent"):
        assert crs.agent_pins_tool_surface(None, name, ON) is True, name


def test_an_app_turn_is_an_origin_that_shares():
    origin = crs.telemetry_channel_of(f"meetings-{APP_AGENT}-abc")
    assert origin in crs_fabric.SHAREABLE_ORIGINS
