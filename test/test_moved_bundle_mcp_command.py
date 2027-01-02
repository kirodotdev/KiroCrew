"""A saved MCP command inside the desktop app's runtime survives a payload rename.

The universal macOS app keeps its runtime in ``backend-dist/kirocrew-backend-arm64``
and the single-arch app it updates onto keeps it in ``backend-dist/kirocrew-backend``.
A server saved with the app's own ``python3.12`` names the first directory, which the
update removes. Each test plants that layout: the old payload gone, the current one
holding the same file.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401
from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

from kiro_crew import (
    agent,
    mcp_discovery,
    mcp_discovery_probe,
    mcp_server_policy,
    platform_compat,
)
from kiro_crew import template_mcp_additions as tma
from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME
from kiro_crew.agent_materialization import mcp_aliases, mcp_sources
from kiro_crew.dashboard.handlers.request_server_page import missing_command
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.mcp_discovery import (
    McpServerInfo,
    _commands_diverged,
    probe_server,
    same_process_lock,
)
from kiro_crew.mcp_gateway import launch_resolve
from kiro_crew.mcp_gateway.evaluate import identity_for
from kiro_crew.mcp_gateway.launch_approval import env_fingerprint, launch_fingerprint
from kiro_crew.mcp_provenance import COPIED_KEY
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.testing.wait import async_wait_until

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


@pytest.fixture(params=["absolute", "home"])
def saved(
    request: pytest.FixtureRequest, dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    """The removed command as the owner may have saved it: in full, or under ``${HOME}``."""
    if request.param == "absolute":
        return _python(dist, _OLD)
    home = str(tmp_path.resolve())
    monkeypatch.setenv("HOME", home)
    return _python(dist, _OLD).replace(home, "${HOME}")


def test_an_approved_server_launches_from_the_current_payload(
    dist: Path, saved: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    entry = {"command": saved, "args": ["/srv/server.py"], "env": {"A": "1"}}
    tma.add_addition("kirocrew-conductor", "workbench", entry, approved_by="o", card_id="c")

    assert agent._install_conductor_agent() is True

    spec = json.loads((agents / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    assert spec["mcpServers"]["workbench"] == {**entry, "command": _python(dist, _NEW)}
    assert tma.read_additions("kirocrew-conductor")["workbench"].entry == entry


def test_an_approved_command_that_did_not_move_is_installed_as_saved(
    dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    entry = {"command": "${HOME}/bin/tool", "args": []}
    tma.add_addition("kirocrew-conductor", "tool", entry, approved_by="o", card_id="c")
    assert tma.merge_into("kirocrew-conductor", {})["tool"] == entry


def test_a_server_in_mcp_json_is_kept_on_the_current_payload(
    dist: Path, saved: str, tmp_path: Path
) -> None:
    config = run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={"workbench": {"command": saved, "args": ["/srv/server.py"]}},
        which_side_effect=shutil.which,
    )
    assert config["mcpServers"]["workbench"]["command"] == _python(dist, _NEW)
    assert config["mcpServers"]["workbench"]["args"] == ["/srv/server.py"]


def test_the_first_rebuild_after_the_update_keeps_a_servers_grants(
    dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slash-named store entry is rendered under its alias, which holds the grants."""
    store = {"acme/tool": {"command": _python(dist, _OLD), "args": ["/srv/server.py"]}}
    defaults = bundled_defaults(tmp_path)

    def rebuild() -> dict:
        return run_install_mcp_merge(
            tmp_path,
            defaults,
            cc_servers={},
            kiro_servers={},
            kirocrew_servers=store,
            which_side_effect=shutil.which,
        )

    current = Path(sys.executable)
    monkeypatch.setattr(sys, "executable", str(_executable(Path(_python(dist, _OLD)))))
    alias = mcp_server_alias("acme/tool")
    spec = rebuild()
    assert spec["mcpServers"][alias]["command"] == _python(dist, _OLD)
    written = tmp_path / "kiro_agents" / "kirocrew.json"
    spec["allowedTools"].append(f"@{alias}/read")
    written.write_text(json.dumps(spec), encoding="utf-8")

    shutil.rmtree(dist / _OLD)
    monkeypatch.setattr(sys, "executable", str(current))
    spec = rebuild()
    assert spec["mcpServers"][alias]["command"] == _python(dist, _NEW)
    assert f"@{alias}/read" in spec["allowedTools"]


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
    dist: Path, saved: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read at the sandbox seam, so the host needs no working sandbox."""
    prepared: list[list[str]] = []

    def prepare(argv: list[str], **_: object) -> tuple[list[str], dict[str, str], str | None]:
        prepared.append(list(argv))
        raise OSError("stop before the spawn")

    monkeypatch.setattr(mcp_discovery_probe, "sandboxed_spawn_argv", prepare)
    server = McpServerInfo(name="workbench", command=saved, args=["/srv/server.py"])
    await probe_server(server)
    assert prepared == [[_python(dist, _NEW), "/srv/server.py"]]


def test_a_followed_command_is_in_sync_and_a_stale_pin_is_not(dist: Path, saved: str) -> None:
    """The saved line stays old, so comparing it as written would re-sync on every pass."""
    assert _commands_diverged(saved, _python(dist, _NEW)) is False
    assert _commands_diverged(saved, _python(dist, _OLD)) is True


@pytest.mark.parametrize("source", [_OLD, _NEW])
def test_a_rendering_on_the_removed_payload_is_still_the_same_server(
    dist: Path, source: str
) -> None:
    """The first rebuild after the update keeps the alias, and so its grants."""
    declared = {"command": _python(dist, source), "args": ["/srv/server.py"]}
    mount = {**declared, "command": _python(dist, _OLD), COPIED_KEY: True}
    same = mcp_sources._same_launch
    assert same(mount, declared, server="acme-tool")
    assert not mcp_aliases.stale_copy({"acme-tool": mount}, "acme-tool", declared, [], same)
    assert not same(mount, {**declared, "args": ["/srv/other.py"]}, server="acme-tool")
    other = {**declared, "command": str(dist / _OLD / "bin" / "node")}
    assert not same(mount, other, server="acme-tool")


@pytest.mark.asyncio
@pytest.mark.parametrize(("allowed", "starts"), [(_OLD, False), (_NEW, True)])
async def test_the_policy_judges_the_file_the_probe_starts(
    dist: Path, saved: str, monkeypatch: pytest.MonkeyPatch, allowed: str, starts: bool
) -> None:
    """An allow-list that names only the removed path does not admit its replacement."""
    rule = f"command:{_python(dist, allowed)} *"
    _install({"version": 1, "boot": {}, "mcp_servers": {"mode": "allow", "allow": [rule]}})
    prepared: list[str] = []

    def prepare(argv: list[str], **_: object) -> tuple[list[str], dict[str, str], str | None]:
        prepared.append(argv[0])
        raise OSError("stop before the spawn")

    monkeypatch.setattr(mcp_discovery_probe, "sandboxed_spawn_argv", prepare)
    server = McpServerInfo(name="workbench", command=saved, args=["/srv/server.py"])
    assert mcp_server_policy.policy_refuses(server) is not starts
    await probe_server(server)
    assert prepared == ([_python(dist, _NEW)] if starts else [])


@pytest.mark.asyncio
async def test_two_rows_that_start_one_file_are_probed_in_turn(dist: Path, saved: str) -> None:
    old, new = (
        McpServerInfo(name=name, command=command, args=["/srv/server.py"])
        for name, command in (("old", saved), ("new", _python(dist, _NEW)))
    )
    entered = asyncio.Event()

    async def second() -> None:
        async with same_process_lock(new):
            entered.set()

    async with same_process_lock(old):
        waiting = asyncio.create_task(second())
        await async_wait_until(
            lambda: entered.is_set() or 2 in mcp_discovery._same_process_users.values(),
        )
        assert not entered.is_set()
    await waiting
    assert entered.is_set()


def test_a_measurement_expires_when_the_followed_file_changes(dist: Path, saved: str) -> None:
    server = McpServerInfo(name="workbench", command=saved, args=["-V"])
    before = identity_for(server)
    current = Path(_python(dist, _NEW))
    current.write_text("#!/bin/sh\nexit 1 # replaced\n", encoding="utf-8")
    after = identity_for(server)
    assert before.binary_version != after.binary_version
    assert before.command_args_hash == after.command_args_hash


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

    def test_another_spelling_of_this_app_is_followed(self, dist: Path, tmp_path: Path) -> None:
        """A case-insensitive volume accepts ``kirocrew.app``; the directory is the same."""
        spelled = tmp_path.resolve() / "kirocrew.app" / "Contents" / "Resources" / "backend-dist"
        if not spelled.exists():
            pytest.skip("this volume is case-sensitive")
        old = str(spelled / _OLD / "bin" / "python3.12")
        assert platform_compat.current_bundle_command(old) == _python(dist, _NEW)

    def test_a_gateway_outside_the_desktop_app_changes_nothing(
        self, dist: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "executable", str(_executable(tmp_path / "venv/bin/python3.12")))
        old = _python(dist, _OLD)
        assert platform_compat.current_bundle_command(old) == old
