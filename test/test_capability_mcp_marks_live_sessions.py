"""A capability-manager MCP install or uninstall reaches the open chats that apply it at their next turn.

The MCP Servers routes (switch, remove, ``PUT``/``DELETE /api/mcp/servers``, custom
add) call ``_mark_live_sessions`` once their write to the agent spec has landed, so
a live KAS chat (re-inject) or Strands chat (relaunch) takes the new server set at
its next message. Those routes never reset a session, and neither do the edition
capability-manager routes: ``POST /api/capability/mcp/install`` and
``/uninstall`` write the same spec: an install through the agent-spec rebuild that
mounts a switched-on server, an uninstall through ``_sync_mcp_to_agent``. This test
drives the real routes against a temporary agent spec
and global ``mcp.json``, with one re-injecting provider open, and counts the marks
that provider received.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Run as the dashboard owner: the owner boundary has its own coverage."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


class _ReinjectingProvider:
    """A live KAS-like chat: it re-sends its MCP projection when marked.

    Each mark keeps the agent spec as it was then, so a test can check that the
    mark came after the write: a chat marked before it would re-send the old set.
    """

    mcp_config_wire_reinject = True

    def __init__(self, spec_path: Path) -> None:
        self.spec_path = spec_path
        self.seen: list[dict] = []

    @property
    def marks(self) -> int:
        return len(self.seen)

    def mark_mcp_config_changed(self) -> None:
        self.seen.append(json.loads(self.spec_path.read_text(encoding="utf-8")))


def _fake_rebuild(agent_cfg: Path, mcp_json: Path):
    """Stand in for the agent-spec rebuild: mount every server ``mcp.json`` holds."""

    def rebuild(_context: str) -> bool:
        spec = json.loads(agent_cfg.read_text(encoding="utf-8"))
        for name, entry in json.loads(mcp_json.read_text(encoding="utf-8"))["mcpServers"].items():
            spec["mcpServers"][name] = entry
            if f"@{name}" not in spec["tools"]:
                spec["tools"].append(f"@{name}")
        agent_cfg.write_text(json.dumps(spec), encoding="utf-8")
        return True

    return rebuild


@pytest.fixture()
def env(tmp_path: Path):
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    agent_cfg.write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {"meetings-mcp": {"command": "meetings-mcp"}},
                "tools": ["@meetings-mcp"],
                "allowedTools": [],
            }
        ),
        encoding="utf-8",
    )
    mcp_json.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "meetings-mcp": {"command": "meetings-mcp"},
                    "slack-mcp": {"command": "slack-mcp", "args": []},
                }
            }
        ),
        encoding="utf-8",
    )
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
        patch("kiro_crew.dashboard.handlers.mcp.may_skip_gate_now", lambda ref: True),
        patch(
            "kiro_crew.dashboard.handlers._shared.rebuild_agent_spec",
            _fake_rebuild(agent_cfg, mcp_json),
        ),
    ):
        yield agent_cfg


def _mgr():
    from kiro_crew.platform.interfaces import CapabilityResult

    m = MagicMock()
    m.available.return_value = True
    m.install_mcp = AsyncMock(return_value=CapabilityResult(ok=True, message=""))
    m.uninstall_mcp = AsyncMock(return_value=CapabilityResult(ok=True, message=""))
    return m


def _request(body: dict, provider: _ReinjectingProvider, fences: list):
    state = MagicMock()
    state._agent_folder_signatures = {}
    state.sessions = SimpleNamespace(
        active_providers=lambda: [provider],
        warm_providers=lambda: [],
        mark_mcp_config_changed=lambda: fences.append(1),
    )
    req = MagicMock()
    req.json = AsyncMock(return_value=body)
    req.app = {"state": state}
    return req


@pytest.mark.asyncio
async def test_capability_install_marks_the_open_chat(env):
    from kiro_crew.dashboard.handlers.agents import api_capability_mcp_install

    provider, fences = _ReinjectingProvider(env), []
    req = _request({"server_id": "slack-mcp"}, provider, fences)
    with patch("kiro_crew.dashboard.handlers.agents._capability_manager", return_value=_mgr()):
        resp = await api_capability_mcp_install(req)

    assert resp.status == 200, resp.text
    spec = json.loads(env.read_text(encoding="utf-8"))
    assert "@slack-mcp" in spec["tools"]  # the spec took the new server
    # ...so the open chat that applies a change at its next turn must be told.
    assert provider.marks == 1, f"open chat marked {provider.marks} times, want 1"
    assert "@slack-mcp" in provider.seen[0]["tools"], "the chat was marked before the write"
    assert len(fences) == 1, f"warm-pool fence bumped {len(fences)} times, want 1"


@pytest.mark.asyncio
async def test_capability_uninstall_marks_the_open_chat(env):
    from kiro_crew.dashboard.handlers.agents import api_capability_mcp_uninstall

    provider, fences = _ReinjectingProvider(env), []
    req = _request({"server_id": "meetings-mcp"}, provider, fences)
    with patch("kiro_crew.dashboard.handlers.agents._capability_manager", return_value=_mgr()):
        resp = await api_capability_mcp_uninstall(req)

    assert resp.status == 200, resp.text
    spec = json.loads(env.read_text(encoding="utf-8"))
    assert "meetings-mcp" not in spec["mcpServers"]  # the spec dropped the server
    assert provider.marks == 1, f"open chat marked {provider.marks} times, want 1"
    assert "meetings-mcp" not in provider.seen[0]["mcpServers"], "marked before the write"
    assert len(fences) == 1, f"warm-pool fence bumped {len(fences)} times, want 1"


@pytest.mark.asyncio
async def test_discover_capability_install_marks_the_open_chat(env):
    """The sibling door into the same seam: MCP discovery's provider=capability install."""
    from kiro_crew.dashboard.handlers import mcp_discover

    provider, fences = _ReinjectingProvider(env), []
    req = _request({"provider": "capability", "id": "slack-mcp"}, provider, fences)
    registry = {"capability": SimpleNamespace(is_available=lambda: True)}
    with (
        patch("kiro_crew.dashboard.handlers._shared._capability_manager", return_value=_mgr()),
        patch.object(mcp_discover, "_get_registry", lambda: registry),
    ):
        resp = await mcp_discover.api_mcp_discover_install(req)

    assert resp.status == 200, resp.text
    spec = json.loads(env.read_text(encoding="utf-8"))
    assert "@slack-mcp" in spec["tools"]
    assert provider.marks == 1, f"open chat marked {provider.marks} times, want 1"
    assert "@slack-mcp" in provider.seen[0]["tools"], "the chat was marked before the write"
    assert len(fences) == 1, f"warm-pool fence bumped {len(fences)} times, want 1"
