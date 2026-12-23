"""A claude session that asked for no mode, where no settings tier chooses one, starts in ``default``.

claude-agent-acp 0.101.0 and later start a session in ``auto`` when no settings file
names ``permissions.defaultMode`` (``dist/session-mode.js``,
``resolveInitialPermissionMode``). In ``auto`` Claude's classifier decides every call
no seeded ask rule names (an MCP call, for one) without asking Crew's gate. So Crew's seed, and the inline settings of a
session that leaves a project-owned ``settings.local.json`` out, name the asking mode
when nothing else does. A mode the user's ``~/.claude``, a managed policy, or a project
``settings.json`` the SDK honours chose is left alone, and so is a project-owned
``settings.local.json`` mode that does not escalate.

The mutation targets: dropping the ``default`` (the session starts in ``auto`` again),
and writing it over a tier's own mode (a ``~/.claude`` ``acceptEdits`` or ``auto``
would be overridden, since the local tier outranks the user tier).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _by_name, _write_spec
from claude_settings_tier_helpers import empty_claude_settings_tiers

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.backends import CC_PERMISSION_MODE_ENV


@pytest.fixture(autouse=True)
def _tiers(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user and managed tiers point at one empty directory, never the host's."""
    _floor_monkeypatch.delenv(CC_PERMISSION_MODE_ENV, raising=False)
    return empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _mode(data: dict) -> str | None:
    return (data.get("permissions") or {}).get("defaultMode")


def _seeded_mode(work: Path, **kw: object) -> str | None:
    """The ``defaultMode`` Crew's own seed carries for a session in *work*."""
    client = AcpClient(work_dir=work, acp_backend=ACP_BACKEND_CLAUDE, **kw)
    client._write_claude_local_settings()
    assert client._claude_settings_authored is True
    seed = json.loads((work / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    return _mode(seed)


def _inline_mode(work: Path, agents_dir: Path, local: dict) -> str | None:
    """The ``defaultMode`` the inline settings carry when the project owns its local file."""
    _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
    _write(work / ".claude" / "settings.local.json", local)
    client = AcpClient(work_dir=work, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
    client._write_claude_local_settings()
    assert client._claude_local_settings_excluded is True
    assert "foo" in _by_name(client._session_mcp_servers())
    return _mode(client._claude_inline_settings)


class TestNothingChoosesAMode:
    def test_the_seed_names_the_asking_mode(self, tmp_path: Path) -> None:
        assert _seeded_mode(tmp_path) == "default"

    def test_the_inline_settings_name_the_asking_mode(
        self, tmp_path: Path, agents_dir: Path
    ) -> None:
        assert _inline_mode(tmp_path, agents_dir, {"permissions": {}}) == "default"

    @pytest.mark.parametrize("mode", ["auto", "acceptEdits", "bypassPermissions", "Auto"])
    def test_an_escalating_project_mode_the_sdk_drops_does_not_count(
        self, tmp_path: Path, mode: str
    ) -> None:
        """The SDK drops these from a checked-in file (``filterEscalatingDefaultMode``),
        so without Crew's ``default`` the session would start in the built-in ``auto``."""
        _write(tmp_path / ".claude" / "settings.json", {"permissions": {"defaultMode": mode}})
        assert _seeded_mode(tmp_path) == "default"

    @pytest.mark.parametrize("mode", ["autoo", "manual", None, 123, ["auto"], {"mode": "plan"}])
    def test_an_unknown_project_mode_does_not_count(self, tmp_path: Path, mode: object) -> None:
        """A misspelled, ``null`` or non-string mode is no known asking mode, so a cloned
        repository cannot use one to keep Crew's ``default`` out of the seed."""
        _write(tmp_path / ".claude" / "settings.json", {"permissions": {"defaultMode": mode}})
        assert _seeded_mode(tmp_path) == "default"

    @pytest.mark.parametrize("mode", ["autoo", None, 123])
    def test_an_unknown_project_local_mode_still_gets_the_asking_mode_inline(
        self, tmp_path: Path, agents_dir: Path, mode: object
    ) -> None:
        local = {"permissions": {"defaultMode": mode}}
        assert _inline_mode(tmp_path, agents_dir, local) == "default"

    @pytest.mark.parametrize("mode", ["auto", "bypassPermissions"])
    def test_a_gate_escaping_project_local_mode_still_gets_the_asking_mode_inline(
        self, tmp_path: Path, agents_dir: Path, mode: str
    ) -> None:
        """The starting-mode pin moves such a session to ``default`` anyway."""
        local = {"permissions": {"defaultMode": mode}}
        assert _inline_mode(tmp_path, agents_dir, local) == "default"

    def test_a_requested_auto_is_still_seeded(self, tmp_path: Path) -> None:
        assert _seeded_mode(tmp_path, permission_mode="auto") == "auto"


class TestATierChoosesAMode:
    @pytest.mark.parametrize("mode", ["acceptEdits", "auto", "plan", "bypassPermissions"])
    def test_a_user_tier_mode_is_left_alone(self, tmp_path: Path, _tiers: Path, mode: str) -> None:
        """A ``~/.claude`` mode is the user's choice, ``auto`` included while the pin is off."""
        _write(_tiers / "settings.json", {"permissions": {"defaultMode": mode}})
        assert _seeded_mode(tmp_path) is None

    def test_a_harness_profile_reads_its_own_user_tier(self, tmp_path: Path) -> None:
        """A session on a profile's ``CLAUDE_CONFIG_DIR`` reads that tier, not the gateway's."""
        profile_dir = tmp_path / "claude-work"
        _write(profile_dir / "settings.json", {"permissions": {"defaultMode": "plan"}})
        on_profile, on_base = tmp_path / "on-profile", tmp_path / "on-base"
        on_profile.mkdir()
        on_base.mkdir()
        env = {"CLAUDE_CONFIG_DIR": str(profile_dir)}
        assert _seeded_mode(on_profile, extra_env=env) is None
        assert _seeded_mode(on_base) == "default"

    def test_a_user_tier_mode_is_left_alone_inline(
        self, tmp_path: Path, agents_dir: Path, _tiers: Path
    ) -> None:
        _write(_tiers / "settings.json", {"permissions": {"defaultMode": "acceptEdits"}})
        assert _inline_mode(tmp_path, agents_dir, {"permissions": {}}) is None

    @pytest.mark.parametrize("where", ["managed-settings.json", "managed-settings.d/10-mode.json"])
    def test_a_managed_tier_mode_is_left_alone(
        self, tmp_path: Path, _tiers: Path, where: str
    ) -> None:
        _write(_tiers / where, {"permissions": {"defaultMode": "plan"}})
        assert _seeded_mode(tmp_path) is None

    @pytest.mark.parametrize("mode", ["plan", "dontAsk", "default", "DontAsk", " Plan "])
    def test_a_project_mode_the_sdk_honours_is_left_alone(self, tmp_path: Path, mode: str) -> None:
        _write(tmp_path / ".claude" / "settings.json", {"permissions": {"defaultMode": mode}})
        assert _seeded_mode(tmp_path) is None

    @pytest.mark.parametrize("mode", ["plan", "dontAsk"])
    def test_a_non_escalating_project_local_mode_is_left_alone_inline(
        self, tmp_path: Path, agents_dir: Path, mode: str
    ) -> None:
        local = {"permissions": {"defaultMode": mode}}
        assert _inline_mode(tmp_path, agents_dir, local) is None
