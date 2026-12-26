"""A saved MCP command inside the desktop app's runtime survives a payload rename.

The universal macOS app keeps its runtime in ``backend-dist/kirocrew-backend-arm64``
and the single-arch app it updates onto keeps it in ``backend-dist/kirocrew-backend``.
A server saved with the app's own ``python3.12`` names the first directory, which the
update removes. Each test plants that layout: the old payload gone, the current one
holding the same file.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

from kiro_crew import agent, mcp_discovery_probe, platform_compat
from kiro_crew import template_mcp_additions as tma
from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME
from kiro_crew.dashboard.handlers.request_server_page import missing_command
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.mcp_discovery import McpServerInfo, _commands_diverged, probe_server
from kiro_crew.mcp_gateway import launch_resolve
from kiro_crew.mcp_gateway.launch_approval import env_fingerprint, launch_fingerprint

_OLD = "kirocrew-backend-arm64"
_NEW = "kirocrew-backend"


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture()
def dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The app's ``backend-dist`` after the update, with the gateway running from it."""
    root = tmp_path.resolve() / "KiroCrew.app" / "Contents" / "Resources" / "backend-dist"
    monkeypatch.setattr(sys, "executable", str(_executable(root / _NEW / "bin" / "python3.12")))
    return root


def _python(dist: Path, payload: str) -> str:
    return str(dist / payload / "bin" / "python3.12")


def test_an_approved_server_launches_from_the_current_payload(
    dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record keeps the line that was approved; the installed spec must start."""
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents)
    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setattr(
        agent,
        "build_agent_config",
        lambda: {"name": "kirocrew", "mcpServers": {}, "tools": [], "allowedTools": []},
    )
    monkeypatch.setattr(agent, "_kirocrew_mcp_invocation", lambda sub: ("/opt/kirocrew", [sub]))
    entry = {"command": _python(dist, _OLD), "args": ["/srv/server.py"], "env": {"A": "1"}}
    tma.add_addition("kirocrew-conductor", "workbench", entry, approved_by="o", card_id="c")

    assert agent._install_conductor_agent() is True

    spec = json.loads((agents / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    assert spec["mcpServers"]["workbench"] == {**entry, "command": _python(dist, _NEW)}
    assert tma.read_additions("kirocrew-conductor")["workbench"].entry == entry


def test_a_server_in_mcp_json_is_kept_on_the_current_payload(dist: Path, tmp_path: Path) -> None:
    config = run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={"workbench": {"command": _python(dist, _OLD), "args": ["/srv/server.py"]}},
        which_side_effect=shutil.which,
    )
    assert config["mcpServers"]["workbench"]["command"] == _python(dist, _NEW)
    assert config["mcpServers"]["workbench"]["args"] == ["/srv/server.py"]


def test_a_card_that_kept_the_saved_line_matches_the_rebuilt_launch(dist: Path) -> None:
    """Sharing is approved against the launch the rebuild wrote, on the current payload."""
    current = _python(dist, _NEW)
    args = ["/srv/server.py"]
    launch = launch_resolve.ResolvedLaunch(
        fingerprint=launch_fingerprint(current, args, {}),
        command=current,
        args=tuple(args),
        derived_env=frozenset({env_fingerprint({})}),
    )
    saved = {"command": _python(dist, _OLD), "args": args}
    assert launch_resolve.matches_entry(saved, [launch])
    assert not launch_resolve.matches_entry({**saved, "args": ["/srv/other.py"]}, [launch])
    assert missing_command(saved) == ""
    gone = {"command": str(dist / _OLD / "bin" / "python3.11"), "args": args}
    assert missing_command(gone) == gone["command"]


@pytest.mark.asyncio
async def test_the_probe_starts_what_a_session_starts(
    dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read at the sandbox seam, so the host needs no working sandbox."""
    prepared: list[list[str]] = []

    def prepare(argv: list[str], **_: object) -> tuple[list[str], dict[str, str], str | None]:
        prepared.append(list(argv))
        raise OSError("stop before the spawn")

    monkeypatch.setattr(mcp_discovery_probe, "sandboxed_spawn_argv", prepare)
    server = McpServerInfo(name="workbench", command=_python(dist, _OLD), args=["/srv/server.py"])
    await probe_server(server)
    assert prepared == [[_python(dist, _NEW), "/srv/server.py"]]


def test_a_followed_command_is_in_sync_and_a_stale_pin_is_not(dist: Path) -> None:
    """The saved line stays old, so comparing it as written would re-sync on every pass."""
    assert _commands_diverged(_python(dist, _OLD), _python(dist, _NEW)) is False
    assert _commands_diverged(_python(dist, _OLD), _python(dist, _OLD)) is True


class TestCurrentBundleCommand:
    @pytest.mark.parametrize("old", [_OLD, "kirocrew-backend-x64"])
    def test_a_removed_payload_maps_to_the_running_one(self, dist: Path, old: str) -> None:
        assert platform_compat.current_bundle_command(_python(dist, old)) == _python(dist, _NEW)

    def test_the_rename_is_followed_in_the_other_direction(
        self, dist: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        universal = _executable(dist / _OLD / "bin" / "python3.12")
        (dist / _NEW / "bin" / "python3.12").unlink()
        monkeypatch.setattr(sys, "executable", str(universal))
        assert platform_compat.current_bundle_command(_python(dist, _NEW)) == str(universal)

    def test_a_command_that_still_exists_is_left_alone(self, dist: Path) -> None:
        old = str(_executable(dist / _OLD / "bin" / "python3.12"))
        assert platform_compat.current_bundle_command(old) == old

    def test_a_file_the_current_payload_lacks_stays_missing(self, dist: Path) -> None:
        gone = str(dist / _OLD / "bin" / "python3.11")
        assert platform_compat.current_bundle_command(gone) == gone

    def test_only_this_apps_runtime_directories_are_followed(
        self, dist: Path, tmp_path: Path
    ) -> None:
        other_app = tmp_path / "Other.app" / "backend-dist" / _OLD / "bin" / "python3.12"
        for command in (
            str(other_app),
            str(dist / "kas" / "bin" / "python3.12"),
            str(dist / _OLD / ".." / "x" / "bin" / "python3.12"),
            str(dist / _OLD),
            "python3.12",
            "",
        ):
            assert platform_compat.current_bundle_command(command) == command

    def test_a_gateway_outside_the_desktop_app_changes_nothing(
        self, dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "executable", str(_executable(tmp_path / "venv/bin/python3.12")))
        old = _python(dist, _OLD)
        assert platform_compat.current_bundle_command(old) == old
