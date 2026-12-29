"""A server a change card put on the MCP page is mounted, and its tools still ask.

The ``mcp.server`` card's add writes the MCP page's store through
``POST /api/mcp/custom`` with ``mount_only``, which stamps the entry
``MOUNT_ONLY_KEY``. A page add earns the whole-server ``@server`` grant on the
next rebuild; a stamped entry must not, on any rebuild, from any scope that
lists it. A server added on the MCP page itself keeps its grant.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.agent_materialization import mcp_sources
from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY, mount_only_entry_names

#: A command every machine running the suite has, so the rebuild resolves it.
_ENTRY = {"command": sys.executable, "args": ["-c", "pass"]}


@pytest.fixture()
def env(tmp_path, monkeypatch) -> dict[str, Path]:
    """A throwaway project, data home and agents dir for ``rebuild_agent_config``."""
    from kiro_crew.apps import bridges

    project = tmp_path / "project" / "agents"
    project.mkdir(parents=True)
    (project / "defaults.json").write_text(
        json.dumps({"name": "kirocrew", "tools": ["@kirocrew-core"]}), encoding="utf-8"
    )
    (project / "prompt.md").write_text("prompt", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "project"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    kiro_dir = tmp_path / ".kiro" / "agents"
    kiro_dir.mkdir(parents=True)
    spec_path = kiro_dir / "kirocrew.json"
    kiro_cli_file = tmp_path / "kiro-cli-mcp.json"
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", kiro_dir)
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: kiro_dir)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_cli_file)
    monkeypatch.setattr(agent_mod, "_CC_MCP_JSON", tmp_path / "absent-cc.json")
    monkeypatch.setattr(bridges, "_mcp_json_path", lambda: spec_path)
    return {"spec": spec_path, "store": home / "mcp.json", "kiro_cli": kiro_cli_file}


def _write_servers(path: Path, servers: dict) -> None:
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _rebuilt(env: dict[str, Path]) -> dict:
    agent_mod.rebuild_agent_config()
    return json.loads(env["spec"].read_text(encoding="utf-8"))


def test_a_card_added_server_is_mounted_and_never_granted_on_any_rebuild(env):
    _write_servers(env["store"], {"weather": {**_ENTRY, MOUNT_ONLY_KEY: True}})
    for _ in range(2):
        spec = _rebuilt(env)
        assert "weather" in spec["mcpServers"]
        assert "@weather" in spec["tools"]
        assert "@weather" not in spec.get("allowedTools", [])


def test_a_server_added_on_the_mcp_page_keeps_its_grant(env):
    _write_servers(env["store"], {"weather": dict(_ENTRY)})
    spec = _rebuilt(env)
    assert "@weather" in spec["tools"]
    assert "@weather" in spec["allowedTools"]


def test_a_grant_written_before_the_stamp_is_taken_back(env):
    """A spec rebuilt on top of itself: an earlier ``@weather`` grant goes."""
    _write_servers(env["store"], {"weather": dict(_ENTRY)})
    assert "@weather" in _rebuilt(env)["allowedTools"]
    _write_servers(env["store"], {"weather": {**_ENTRY, MOUNT_ONLY_KEY: True}})
    assert "@weather" not in _rebuilt(env).get("allowedTools", [])


def test_an_unstamped_copy_in_kiro_clis_file_does_not_hand_back_the_grant(env):
    """The card's ``target: kiro-cli`` also copies the entry into kiro-cli's file,
    which the rebuild reads first."""
    _write_servers(env["store"], {"weather": {**_ENTRY, MOUNT_ONLY_KEY: True}})
    _write_servers(env["kiro_cli"], {"weather": dict(_ENTRY)})
    spec = _rebuilt(env)
    assert "@weather" in spec["tools"]
    assert "@weather" not in spec.get("allowedTools", [])


def test_the_stamp_keeps_a_per_tool_grant_the_user_wrote() -> None:
    config = {
        "mcpServers": {"weather": dict(_ENTRY)},
        "tools": [],
        "allowedTools": ["@weather", "@weather/forecast"],
    }
    stamped = {"weather": {**_ENTRY, MOUNT_ONLY_KEY: True}}
    sources = mcp_sources.McpSources(
        kirocrew=stamped, kiro_global={}, provider_global={}, managed_names=set()
    )
    mount_only = mount_only_entry_names(sources.kirocrew, {"other": dict(_ENTRY)})
    assert mount_only == {"weather"}
    mcp_sources.sync_shared_server_refs(
        config, sources, {"weather": "weather"}, mount_only=mount_only
    )
    assert config["tools"] == ["@weather"]
    assert config["allowedTools"] == ["@weather/forecast"]


def test_a_stamped_and_an_unstamped_entry_with_one_launch_share_one_ungranted_alias(env):
    """The stamp is no launch input, so the two collapse, and withholding wins."""
    _write_servers(
        env["store"],
        {"ns/notes": {**_ENTRY, MOUNT_ONLY_KEY: True}, "ns-notes": dict(_ENTRY)},
    )
    for _ in range(2):
        spec = _rebuilt(env)
        aliases = [k for k in spec["mcpServers"] if k.startswith("ns-notes") or "/" in k]
        assert aliases == ["ns-notes"]
        assert spec["mcpServers"]["ns-notes"][MOUNT_ONLY_KEY] is True
        assert "@ns-notes" in spec["tools"]
        assert not any(t.startswith("@ns-notes") for t in spec.get("allowedTools", []))
