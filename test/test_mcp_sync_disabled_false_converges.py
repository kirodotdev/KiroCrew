"""A source ``"disabled": false`` (Kiro's documented shape) is not re-offered after a rebuild.

Each case drives the real ``install_agent`` merge, then the real discovery over its output.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from kiro_crew import mcp_discovery
from kiro_crew.agent import install_agent


def _flagged_after_rebuild(
    tmp_path: Path, monkeypatch, kiro_servers: dict, kirocrew_servers: dict | None = None
) -> tuple[list[str], dict]:
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(
        tmp_path,
        cfg_dir,
        cc_servers={},
        kiro_servers=kiro_servers,
        kirocrew_servers=kirocrew_servers,
    ) as kiro_mcp:
        written = install_agent()
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        own = () if kirocrew_servers is None else (tmp_path / "kirocrew_home" / "mcp.json",)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (*own, kiro_mcp))
        agent_servers = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
        flagged = [s.name for s in mcp_discovery.discover_servers_to_sync()]
    return flagged, agent_servers


_DOC_SHAPE = {"command": "srv", "args": ["a"], "env": {"K": "v"}, "disabled": False}


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param({"command": "srv", "disabled": False}, id="local"),
        pytest.param({**_DOC_SHAPE, "autoApprove": []}, id="local-kiro-doc-shape"),
        pytest.param({"url": "https://mcp.example.com/mcp", "disabled": False}, id="remote"),
    ],
)
def test_an_explicit_disabled_false_is_not_re_synced(tmp_path, monkeypatch, spec) -> None:
    flagged, agent_servers = _flagged_after_rebuild(tmp_path, monkeypatch, {"srv": spec})
    assert "srv" in agent_servers
    assert "disabled" not in agent_servers["srv"]
    assert flagged == []


@pytest.mark.parametrize("mute", [{}, {"disabled": True}], ids=["no-disabled-key", "muted"])
def test_no_disabled_key_and_a_muted_source_are_not_offered(tmp_path, monkeypatch, mute) -> None:
    flagged, _ = _flagged_after_rebuild(tmp_path, monkeypatch, {"srv": {"command": "srv", **mute}})
    assert flagged == []


def test_a_timeout_edit_is_still_flagged(tmp_path, monkeypatch) -> None:
    flagged, _ = _flagged_after_rebuild(
        tmp_path, monkeypatch, {"srv": {"command": "srv", "timeout": 5000}}
    )
    assert flagged == []
    edited = {"srv": {"command": "srv", "timeout": 9000}}
    with monkeypatch.context() as m:
        m.setattr(mcp_discovery, "_load_mcp_json", lambda: edited)
        assert [s.name for s in mcp_discovery.discover_servers_to_sync()] == ["srv"]


def test_a_spec_muted_by_another_scope_is_compared_as_on_the_pin() -> None:
    info = mcp_discovery.McpServerInfo(name="srv", command="srv", source_owned={"disabled": False})
    assert mcp_discovery._source_owned_diverged({"command": "srv", "disabled": True}, info)
