"""The writers of the agent spec and the shared mcp.json never widen the file's mode.

``kirocrew.json`` and ``~/.kiro/settings/mcp.json`` can hold MCP credentials (inline
``env`` values, remote ``headers``). Both live outside the data home, where
``atomic_write``'s default is the umask mode, so a writer that passes no mode turned a
0600 file into 0644 (0664 under umask 002). These tests pin each writer outside the
spec rebuild: the app MCP writer, the legacy shared-file scrub and the doctor auto-fix.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from cli_helpers import _write_agent_config

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")

_TOKEN = "ghp_EXAMPLEEXAMPLE"


@pytest.fixture(params=[0o022, 0o002], ids=["umask022", "umask002"])
def umask(request: pytest.FixtureRequest) -> Iterator[int]:
    old = os.umask(request.param)
    try:
        yield request.param
    finally:
        os.umask(old)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _spec_with_token() -> dict:
    return {"mcpServers": {"github": {"command": "gh-mcp", "env": {"GITHUB_TOKEN": _TOKEN}}}}


def test_the_app_mcp_writer_keeps_an_owner_only_spec_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, umask: int
) -> None:
    from kiro_crew.apps import bridges_mcp_config

    spec = tmp_path / "home" / ".kiro" / "agents" / "kirocrew.json"
    spec.parent.mkdir(parents=True)
    spec.write_text("{}", encoding="utf-8")
    spec.chmod(0o600)
    monkeypatch.setattr(bridges_mcp_config, "_mcp_json_path", lambda: spec)

    bridges_mcp_config._write_mcp_json_unlocked(_spec_with_token())

    assert _TOKEN in spec.read_text(encoding="utf-8")
    assert _mode(spec) == 0o600


def test_the_app_mcp_writer_drops_group_and_other_bits_and_creates_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, umask: int
) -> None:
    from kiro_crew.apps import bridges_mcp_config

    agents = tmp_path / "home" / ".kiro" / "agents"
    agents.mkdir(parents=True)
    wide = agents / "wide.json"
    wide.write_text("{}", encoding="utf-8")
    wide.chmod(0o644)
    fresh = agents / "fresh.json"

    for path in (wide, fresh):
        monkeypatch.setattr(bridges_mcp_config, "_mcp_json_path", lambda p=path: p)
        bridges_mcp_config._write_mcp_json_unlocked(_spec_with_token())
        assert _mode(path) == 0o600, path.name


def test_the_legacy_shared_scrub_keeps_the_files_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, umask: int
) -> None:
    from kiro_crew.apps import bridges as bridges_mod

    legacy = tmp_path / "home" / ".kiro" / "settings" / "mcp.json"
    legacy.parent.mkdir(parents=True)
    data = _spec_with_token()
    data["mcpServers"]["someapp:srv"] = {"command": "x"}
    monkeypatch.setattr(bridges_mod, "_LEGACY_SHARED_MCP_PATH", legacy)

    # The file is kiro-cli's: the scrub carries the mode it had, narrow or wide.
    for mode in (0o600, 0o640):
        legacy.write_text(json.dumps(data), encoding="utf-8")
        legacy.chmod(mode)
        assert bridges_mod._scrub_legacy_shared_mcp("someapp") == 1
        kept = json.loads(legacy.read_text(encoding="utf-8"))["mcpServers"]
        assert "someapp:srv" not in kept
        assert kept["github"]["env"]["GITHUB_TOKEN"] == _TOKEN
        assert _mode(legacy) == mode


def test_the_legacy_shared_scrub_replaces_a_symlinks_target_and_keeps_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, umask: int
) -> None:
    from kiro_crew.apps import bridges as bridges_mod

    real = tmp_path / "dotfiles" / "mcp.json"
    real.parent.mkdir(parents=True)
    data = _spec_with_token()
    data["mcpServers"]["someapp:srv"] = {"command": "x"}
    real.write_text(json.dumps(data), encoding="utf-8")
    real.chmod(0o600)
    legacy = tmp_path / "home" / ".kiro" / "settings" / "mcp.json"
    legacy.parent.mkdir(parents=True)
    legacy.symlink_to(real)
    monkeypatch.setattr(bridges_mod, "_LEGACY_SHARED_MCP_PATH", legacy)

    assert bridges_mod._scrub_legacy_shared_mcp("someapp") == 1
    assert legacy.is_symlink() and legacy.resolve() == real.resolve()
    assert "someapp:srv" not in json.loads(real.read_text(encoding="utf-8"))["mcpServers"]
    assert _mode(real) == 0o600


def test_the_doctor_auto_fix_keeps_an_owner_only_spec_owner_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], umask: int
) -> None:
    from kiro_crew.cli_doctor import _doctor_mcp_tools
    from kiro_crew.mcp_discovery import McpServerInfo

    agent_path = tmp_path / "home" / ".kiro" / "agents" / "kirocrew.json"
    agent_path.parent.mkdir(parents=True)
    _write_agent_config(
        agent_path,
        tools=[],
        allowed=[],
        servers={
            "kirocrew-core": {"command": "/bin/kirocrew", "args": ["mcp-core"]},
            "kirocrew-cron": {"command": "/bin/kirocrew", "args": ["mcp-cron"]},
            "github": {"command": "gh-mcp", "env": {"GITHUB_TOKEN": _TOKEN}},
        },
    )
    agent_path.chmod(0o600)

    async def fake(target: McpServerInfo) -> McpServerInfo:
        target.status = "ok"
        return target

    with patch("kiro_crew.cli_doctor.probe_server", side_effect=fake):
        _doctor_mcp_tools(agent_path, [])

    assert "Auto-fixed agent config" in capsys.readouterr().out
    assert _TOKEN in agent_path.read_text(encoding="utf-8")
    assert _mode(agent_path) == 0o600


def test_a_refused_doctor_auto_fix_is_reported_and_the_doctor_goes_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import bridges as bridges_mod
    from kiro_crew.cli_doctor import _doctor_mcp_tools
    from kiro_crew.mcp_discovery import McpServerInfo

    agent_path = tmp_path / "home" / ".kiro" / "agents" / "kirocrew.json"
    agent_path.parent.mkdir(parents=True)
    _write_agent_config(
        agent_path,
        tools=[],
        allowed=[],
        servers={
            "kirocrew-core": {"command": "/bin/kirocrew", "args": ["mcp-core"]},
            "kirocrew-cron": {"command": "/bin/kirocrew", "args": ["mcp-cron"]},
        },
    )
    before = agent_path.read_bytes()

    def refuse(path: Path, payload: bytes) -> None:
        raise OSError("linked parent refused")

    monkeypatch.setattr(bridges_mod, "write_owner_only", refuse)
    probed: list[str] = []

    async def fake(target: McpServerInfo) -> McpServerInfo:
        probed.append(target.name)
        target.status = "ok"
        return target

    with patch("kiro_crew.cli_doctor.probe_server", side_effect=fake):
        _doctor_mcp_tools(agent_path, [])

    out = capsys.readouterr().out
    assert "Auto-fix skipped: linked parent refused" in out
    assert "Auto-fixed agent config" not in out
    assert agent_path.read_bytes() == before
    assert probed  # the probes after the repair still ran
