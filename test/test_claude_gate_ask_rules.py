"""Claude Code's shell, file-write and web-fetch calls reach Crew's gate.

An ``allow`` rule in the user's or a project's Claude settings (``Bash(*)``), or a mode
that approves on its own, runs a Claude call with no ``session/request_permission``, so
the denied commands, the floors and soft confirm never see it. An ``ask`` rule outranks
both, so every settings payload Crew renders carries one for ``Bash``, the file-write
tools and ``WebFetch``, and Crew's approval mode answers the call as on Kiro. A session
that requested Claude's own ``auto`` mode is left to its classifier. ``dontAsk`` would
turn each of those asks into a refusal, so a session that starts there is moved to
``default`` before its first prompt.
"""

from __future__ import annotations

import json

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _adapter_transport, _write_spec

from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.acp.client import AcpClient, AcpToolGateUnroutable
from kiro_crew.acp.client_claude_session import CLAUDE_ACP_TESTED_INSTALL
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, CC_PERMISSION_MODE_AUTO

_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]


@pytest.fixture(autouse=True)
def _cold_cache(_floor_monkeypatch):
    """No advertised models, so the payload carries only the permission keys."""
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _envelope_asks(client) -> list[str]:
    options = client._claude_session_meta()["claudeCode"]["options"]
    return list(options.get("settings", {}).get("permissions", {}).get("ask", []))


def test_an_ordinary_chat_seed_asks_about_the_shell_edits_and_fetches(tmp_path):
    _client(tmp_path)._write_claude_local_settings()
    ask = _seed(tmp_path)["permissions"]["ask"]
    assert [rule for rule in ask if rule in _GATE_ASKS] == _GATE_ASKS


def test_an_ordinary_chat_envelope_carries_them(tmp_path):
    client = _client(tmp_path)
    assert [rule for rule in _envelope_asks(client) if rule in _GATE_ASKS] == _GATE_ASKS


def test_a_requested_auto_chat_is_left_to_claudes_classifier(tmp_path):
    client = _client(tmp_path, permission_mode=CC_PERMISSION_MODE_AUTO)
    client._write_claude_local_settings()
    assert not set(_GATE_ASKS) & set(_seed(tmp_path)["permissions"]["ask"])
    assert not set(_GATE_ASKS) & set(_envelope_asks(client))


class TestDontAskStart:
    """A start in ``dontAsk`` would refuse every call the asks above send to Crew."""

    _adapter_transport = staticmethod(_adapter_transport)

    def _seeded(self, tmp_path, agents_dir, **kw):
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = AcpClient(
            work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, **kw
        )
        client._write_claude_local_settings()
        return client

    @pytest.mark.asyncio
    async def test_is_moved_to_default_with_the_inherited_mode_pin_off(
        self, tmp_path, agents_dir, monkeypatch
    ):
        client = self._seeded(tmp_path, agents_dir)
        seeded = json.loads((tmp_path / ".claude" / "settings.local.json").read_text())
        assert "Bash" in seeded["permissions"]["ask"]
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="dontAsk")
        await client._initialize_session()
        assert killed == []
        assert [p for m, p in sent if m == "session/set_mode"] == [
            {"sessionId": "s-new", "modeId": "default"}
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "started_mode", ["default", "plan", "acceptEdits", "bypassPermissions"]
    )
    async def test_any_other_start_is_kept_with_the_pin_off(
        self, tmp_path, agents_dir, monkeypatch, started_mode
    ):
        client = self._seeded(tmp_path, agents_dir)
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode=started_mode)
        await client._initialize_session()
        assert killed == []
        assert "session/set_mode" not in [m for m, _ in sent]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("version", "named"),
        [
            ("0.33.1", "claude-agent-acp 0.33.1 is older than 0.84.0"),
            (None, "This claude-agent-acp is not verified to be 0.84.0 or newer"),
        ],
    )
    async def test_is_stopped_with_an_upgrade_step_on_an_adapter_below_the_floor(
        self, tmp_path, agents_dir, monkeypatch, version, named
    ):
        # An adapter below the floor is never pinned, so a ``dontAsk`` start would
        # refuse every call with no card; the chat is stopped and says how to fix it.
        client = self._seeded(tmp_path, agents_dir)
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="dontAsk", version=version
        )
        with pytest.raises(AcpToolGateUnroutable) as raised:
            await client._initialize_session()
        assert killed
        assert "session/set_mode" not in [m for m, _ in sent]
        text = str(raised.value)
        assert named in text and "dontAsk" in text
        assert CLAUDE_ACP_TESTED_INSTALL in text

    @pytest.mark.asyncio
    async def test_an_asking_start_still_runs_on_an_adapter_below_the_floor(
        self, tmp_path, agents_dir, monkeypatch
    ):
        client = self._seeded(tmp_path, agents_dir)
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="default", version="0.33.1"
        )
        await client._initialize_session()
        assert killed == []
        assert "session/set_mode" not in [m for m, _ in sent]
