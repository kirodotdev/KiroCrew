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
from kiro_crew.apps import manager
from kiro_crew.config import paths

APP_AGENT = "meetings--meetings-note-taker"
TOOLS = ["fs_read", "fs_write", "grep", "glob"]
ON = ToolSearchSettings(True)


@pytest.fixture
def agents(monkeypatch):
    stems = ("meetings--meetings-note-taker", "meetings--toolless", "meetings--no-loader")
    root = manager.app_dir("meetings")
    (root / "agents").mkdir(parents=True)
    names = [stem.removeprefix("meetings--") for stem in stems]
    for name in names:
        (root / "agents" / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    manifest = {"name": "meetings", "version": "1.0.0", "displayName": "Meetings"}
    manifest["agents"] = [f"agents/{name}.json" for name in names]
    (root / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    manager._write_installed("meetings", manager.InstalledApp(name="meetings", version="1.0.0"))
    folder = paths.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)

    def write(stem: str, **spec: object) -> None:
        body = {"name": stem, "prompt": "x", **spec}
        (folder / f"{stem}.json").write_text(json.dumps(body), encoding="utf-8")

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


def _granted(agent: str, work_dir: str | None = None) -> bool:
    spec, _ = kas.resolve_projected_spec(paths.kiro_agents_dir(), agent, work_dir)
    return spec_grants_tool_search(spec)


def test_rf_row_36_the_app_s_own_file_gets_the_loader_under_its_bare_name(
    agents, runtime_fabric_on
):
    agents(APP_AGENT, name="meetings-note-taker", tools=TOOLS)
    assert _granted("meetings-note-taker")


def test_rf_row_36_a_persons_agent_of_the_same_name_is_not_changed(agents, runtime_fabric_on):
    """The app is installed and its agent is not registered (it is off): the only file of
    that name is the person's own."""
    agents("meetings-note-taker", tools=TOOLS)
    assert not _granted("meetings-note-taker")
    assert crs.agent_pins_tool_surface(None, "meetings-note-taker", ON) is True


def test_rf_row_36_a_checkouts_agent_of_the_same_name_is_not_changed(
    agents, runtime_fabric_on, tmp_path
):
    folder = tmp_path / ".kiro" / "agents"
    folder.mkdir(parents=True)
    body = {"name": "meetings-note-taker", "prompt": "x", "tools": TOOLS}
    (folder / f"{APP_AGENT}.json").write_text(json.dumps(body), encoding="utf-8")
    assert not _granted("meetings-note-taker", str(tmp_path))


def test_rf_row_36_a_file_named_like_an_app_s_that_no_app_declares_is_a_persons(
    agents, runtime_fabric_on
):
    agents("meetings--mine", name="mine", tools=TOOLS)
    agents("nobody--mine2", name="mine2", tools=TOOLS)
    assert not _granted("mine") and not _granted("mine2")


def test_rf_row_36_off_gives_no_app_agent_the_loader(agents, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    agents(APP_AGENT, name="meetings-note-taker", tools=TOOLS)
    assert not _granted("meetings-note-taker")
