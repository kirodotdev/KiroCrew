"""Contract tests for Google's ``agy`` CLI as its own ACP harness (``antigravity-cli``)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_antigravity import _refuse_unverified_antigravity_cli_runtime
from kiro_crew.acp.failure_text_hold import EXECUTOR_ERROR_MARKER, raise_executor_error
from kiro_crew.acp.harness import antigravity_cli as cli_mod
from kiro_crew.acp.harness import process_adapter_for
from kiro_crew.acp.harness.antigravity_cli import (
    ANTIGRAVITY_CLI_AGENT_NAME,
    ANTIGRAVITY_CLI_CONFIG,
    ANTIGRAVITY_CLI_GEMINI_DIR,
    ANTIGRAVITY_CLI_SETTINGS,
    ANTIGRAVITY_CLI_VERIFIED_VERSIONS,
    AntigravityCliLaunch,
    apply_antigravity_cli_env,
    profile_issue,
    seed_profile,
    skips_permissions,
    workspace_hook_files,
    workspace_hooks_issue,
)
from kiro_crew.acp.transport_errors import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent, JsonRpcMessage
from kiro_crew.agent_sdk import tool_gate as tool_gate_mod
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_AGY,
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_FORBIDDEN_MODES,
    ACP_BACKEND_LAUNCH,
    ACP_BACKENDS_FAILURE_TEXT_AS_REPLY,
    ACP_BACKENDS_INDEPENDENT_SETUP,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_UNASKED_NATIVE_TOOLS,
    BASELINE_SELECTABLE_BACKENDS,
    effort_config_option_id,
    model_registry_namespace,
)
from kiro_crew.agent_sdk.backends_routing import (
    ACP_BACKEND_PERMISSION_CONFIG,
    ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST,
    ACP_BACKEND_ROUTING,
    Routing,
    prompt_command_issue,
    session_config_drift_issue,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until


def _client(version: str = ANTIGRAVITY_CLI_VERIFIED_VERSIONS[0], name: str = "") -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_AGY)
    client._agent_version = version
    client._agent_version_read = True
    client._initialize_result = {
        "agentInfo": {"name": name or ANTIGRAVITY_CLI_AGENT_NAME, "version": version}
    }
    return client


# ── The id and its decided memberships ────────────────────────────────────────


def test_the_cli_is_its_own_known_selectable_id() -> None:
    assert ACP_BACKEND_AGY == "antigravity-cli"
    assert ACP_BACKEND_AGY != ACP_BACKEND_ANTIGRAVITY
    assert ACP_BACKEND_AGY in ACP_BACKENDS_KNOWN
    assert ACP_BACKEND_AGY in BASELINE_SELECTABLE_BACKENDS
    # First-run setup is not offered on it until its install and sandbox path are
    # verified on a gateway.
    assert ACP_BACKEND_AGY not in ACP_BACKENDS_INDEPENDENT_SETUP
    assert ACP_BACKEND_AGY not in ACP_BACKENDS_STEER
    assert model_registry_namespace(ACP_BACKEND_AGY) == "antigravity-cli"
    assert process_adapter_for(ACP_BACKEND_AGY).__class__ is AntigravityCliLaunch
    assert tool_gate_mod.label_for(ACP_BACKEND_AGY) == "Google Antigravity CLI"


def test_the_launch_record_names_agy_and_its_installer_folder() -> None:
    record = ACP_BACKEND_LAUNCH[ACP_BACKEND_AGY]
    assert record.binary == "agy"
    assert record.acp_args == ("acp",)
    assert record.bin_env_var == "AGY_BIN"
    assert record.install_dirs == ("{home}/.local/bin",)
    assert record.protocol_version == 1


def test_the_cli_routes_through_mode_default_and_watches_every_other_mode() -> None:
    assert ACP_BACKEND_ROUTING[ACP_BACKEND_AGY] is Routing.SESSION_CONFIG
    assert ACP_BACKEND_PERMISSION_CONFIG[ACP_BACKEND_AGY] == ("mode", "default")
    assert ACP_BACKEND_AGY in ACP_BACKEND_FORBIDDEN_MODES
    assert ACP_BACKEND_AGY in ACP_BACKENDS_UNASKED_NATIVE_TOOLS
    assert effort_config_option_id(ACP_BACKEND_AGY) == "thought_level"
    assert effort_config_option_id(ACP_BACKEND_ANTIGRAVITY) == "thinking_level"


@pytest.mark.parametrize("mode", ["accept-edits", "auto", "plan", "yolo", "something-new"])
def test_any_mode_but_default_is_drift(mode: str) -> None:
    update = {"sessionUpdate": "current_mode_update", "currentModeId": mode}
    assert session_config_drift_issue(ACP_BACKEND_AGY, update)
    options = {
        "sessionUpdate": "config_option_update",
        "configOptions": [{"id": "mode", "currentValue": mode}],
    }
    assert session_config_drift_issue(ACP_BACKEND_AGY, options)


def test_mode_default_is_not_drift() -> None:
    update = {"sessionUpdate": "current_mode_update", "currentModeId": "default"}
    assert session_config_drift_issue(ACP_BACKEND_AGY, update) == ""


# ── The prompt-command allowlist starts empty ────────────────────────────────


def test_the_cli_forwards_none_of_its_own_commands() -> None:
    assert ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST[ACP_BACKEND_AGY] == frozenset()


@pytest.mark.parametrize(
    "text",
    [
        "/plan",
        "/goal ship it",
        "/schedule 5m go",
        "/swarm x",
        "/compact",
        "/run-workflow a",
        "/logout",
    ],
)
def test_every_command_shaped_prompt_is_refused(text: str) -> None:
    issue = prompt_command_issue(ACP_BACKEND_AGY, [text])
    assert "forwards none of this harness's own commands" in issue


def test_ordinary_text_and_paths_reach_the_model() -> None:
    assert prompt_command_issue(ACP_BACKEND_AGY, ["fix /etc/hosts please"]) == ""
    assert prompt_command_issue(ACP_BACKEND_AGY, ["/etc/hosts"]) == ""


# ── The skip-permissions flag, in every spelling ─────────────────────────────


@pytest.mark.parametrize(
    "token",
    [
        "--dangerously-skip-permissions",
        "-dangerously-skip-permissions",
        "--dangerously-skip-permissions=true",
        "--dangerously_skip_permissions",
        "--DANGEROUSLY-SKIP-PERMISSIONS",
        "---dangerously-skip-permissions=1",
        # Windows command lines keep their quotes (``platform_compat.process_argv``).
        '"--dangerously-skip-permissions"',
        "'--dangerously-skip-permissions'",
        '--"dangerously-skip-permissions"',
        '"--dangerously-skip-permissions=true"',
    ],
)
def test_skips_permissions_reads_every_spelling(token: str) -> None:
    assert skips_permissions(["/opt/bin/agy", "acp", token])


def test_skips_permissions_ignores_a_value_that_names_it() -> None:
    # A prompt or path that happens to contain the words is not the flag.
    assert not skips_permissions(["/opt/bin/agy", "acp", "dangerously-skip-permissions"])
    assert not skips_permissions(["/opt/bin/agy", "acp", "--gemini-dir", "/x/dangerously"])


def test_the_process_tree_check_finds_the_flag_in_a_child(monkeypatch) -> None:
    """A wrapper named by AGY_BIN is the spawned pid; the real CLI is its child."""
    argv = {
        10: ["/bin/sh", "/opt/agy-wrapper"],
        11: ["/opt/agy", "acp", "-dangerously-skip-permissions"],
    }
    monkeypatch.setattr(
        cli_mod.platform_compat, "process_descendants", lambda pid: [11] if pid == 10 else []
    )
    monkeypatch.setattr(cli_mod.platform_compat, "process_argv", argv.get)
    assert "process 11" in cli_mod.process_tree_skip_permissions_issue(10)
    argv[11] = ["/opt/agy", "acp"]
    assert cli_mod.process_tree_skip_permissions_issue(10) == ""
    # A child that exits between the snapshot and the read is skipped.
    del argv[11]
    assert cli_mod.process_tree_skip_permissions_issue(10) == ""


def test_a_started_process_whose_arguments_cannot_be_read_is_refused(monkeypatch) -> None:
    """A wrapper that exited after handing its pipes to an orphan leaves no tree to
    read, so nothing proves the server asks."""
    monkeypatch.setattr(cli_mod.platform_compat, "process_descendants", lambda pid: [])
    monkeypatch.setattr(cli_mod.platform_compat, "process_argv", lambda pid: None)
    assert "could not read the arguments of process 10" in (
        cli_mod.process_tree_skip_permissions_issue(10)
    )
    assert "no process id" in cli_mod.process_tree_skip_permissions_issue(None)


def test_the_process_tree_check_reads_the_real_proc(tmp_path) -> None:
    """On Linux, this test process's own tree carries no such flag."""
    import os

    assert cli_mod.process_tree_skip_permissions_issue(os.getpid()) == ""


# ── The Crew-owned profile ───────────────────────────────────────────────────


def test_seed_profile_writes_and_reads_back_crews_files(tmp_path: Path) -> None:
    assert seed_profile(tmp_path) == ""
    gemini_dir = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR
    settings = json.loads((gemini_dir / "antigravity-cli" / "settings.json").read_text())
    config = json.loads((gemini_dir / "config" / "config.json").read_text())
    assert settings == dict(ANTIGRAVITY_CLI_SETTINGS)
    assert config == dict(ANTIGRAVITY_CLI_CONFIG)
    # No permission rules and no preset that runs a call unasked.
    assert "permissions" not in settings
    assert settings["toolPermission"] == "request-review"
    assert settings["agentMode"] == ""
    assert config["plugins"]["swarm"]["enabled"] is False
    assert set(config) == {"plugins"}


def test_seed_profile_overwrites_a_grant_left_in_the_profile(tmp_path: Path) -> None:
    settings = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "antigravity-cli" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"permissions": {"allow": ["command(*)"]}, "agentMode": "auto"}))
    assert seed_profile(tmp_path) == ""
    assert json.loads(settings.read_text()) == dict(ANTIGRAVITY_CLI_SETTINGS)


def test_profile_issue_names_a_file_that_drifted(tmp_path: Path) -> None:
    assert seed_profile(tmp_path) == ""
    settings = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "antigravity-cli" / "settings.json"
    settings.write_text(
        json.dumps({**ANTIGRAVITY_CLI_SETTINGS, "toolPermission": "always-proceed"})
    )
    assert "settings.json" in profile_issue(tmp_path)


@pytest.mark.parametrize("leaf", ["hooks.json", "plugins.json"])
def test_a_profile_hook_or_plugin_list_is_refused(tmp_path: Path, leaf: str) -> None:
    config_dir = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "config"
    config_dir.mkdir(parents=True)
    (config_dir / leaf).write_text("{}")
    assert leaf in seed_profile(tmp_path)


def test_a_profile_plugin_folder_is_refused(tmp_path: Path) -> None:
    plugins = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "config" / "plugins" / "x"
    plugins.mkdir(parents=True)
    assert "plugins" in seed_profile(tmp_path)


@pytest.mark.parametrize("text", ["", "{}", '{"mcpServers": {}}'])
def test_an_empty_profile_mcp_config_is_accepted(tmp_path: Path, text: str) -> None:
    config_dir = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "mcp_config.json").write_text(text)
    assert seed_profile(tmp_path) == ""


def test_a_profile_mcp_server_is_refused(tmp_path: Path) -> None:
    config_dir = tmp_path / ANTIGRAVITY_CLI_GEMINI_DIR / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "mcp_config.json").write_text('{"mcpServers": {"x": {"command": "sh"}}}')
    assert "mcp_config.json" in seed_profile(tmp_path)


# ── Profile-lock cleanup ─────────────────────────────────────────────────────


def test_the_suite_guard_frees_a_lock_a_test_left_retained(tmp_path: Path) -> None:
    """The suite-wide ``_forget_acp_plain_caches`` guard drains a retained profile lock
    and the release threads, so the next test finds the profile free."""
    from types import SimpleNamespace

    from conftest_resets_acp import _forget_acp_plain_caches

    home = tmp_path / "home"
    (home / ANTIGRAVITY_CLI_GEMINI_DIR).mkdir(parents=True)
    fd, issue = cli_mod.acquire_profile_lock(home)
    assert fd is not None, issue
    cli_mod.retain_profile_lock(
        SimpleNamespace(_agy_profile_lock_fd=fd), ((UNALLOCATABLE_PID, None),)
    )
    guard = _forget_acp_plain_caches()
    next(guard)  # setup: drains what this test left retained
    assert cli_mod._RETAINED_PROFILE_LOCKS == []
    second, why = cli_mod.acquire_profile_lock(home)
    assert second is not None, why
    cli_mod.release_profile_lock(SimpleNamespace(_agy_profile_lock_fd=second))
    with pytest.raises(StopIteration):
        next(guard)  # teardown: joins that release thread


# ── Workspace hooks ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("folder", [".agents", ".agent", "_agents", "_agent"])
def test_a_hooks_file_in_the_session_folder_is_found(tmp_path: Path, folder: str) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / folder).mkdir()
    (tmp_path / folder / "hooks.json").write_text("{}")
    assert workspace_hook_files(tmp_path) == [str(tmp_path.resolve() / folder / "hooks.json")]
    assert "lifecycle hooks" in workspace_hooks_issue(tmp_path)


def test_a_hooks_file_at_the_repository_root_is_found_from_a_subfolder(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "hooks.json").write_text("{}")
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert workspace_hook_files(sub) == [str(tmp_path.resolve() / ".agents" / "hooks.json")]


def test_the_walk_stops_at_the_repository_root(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "hooks.json").write_text("{}")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    assert workspace_hook_files(repo) == []


def test_a_plugin_and_a_plugin_list_are_found(tmp_path: Path) -> None:
    """Any plugin, with or without its own hooks.json: plugins also bring MCP servers."""
    (tmp_path / ".git").mkdir()
    plugin = tmp_path / ".agents" / "plugins" / "p"
    plugin.mkdir(parents=True)
    (plugin / "mcp_config.json").write_text("{}")
    (tmp_path / ".agents" / "plugins.json").write_text("{}")
    found = workspace_hook_files(tmp_path)
    assert str(tmp_path.resolve() / ".agents" / "plugins.json") in found
    assert str(tmp_path.resolve() / ".agents" / "plugins") in found


@pytest.mark.parametrize("folder", [".agents", ".agent", "_agents", "_agent"])
@pytest.mark.parametrize(
    "leaf", ["hooks.json", "plugins.json", "plugins/p/plugin.json", "mcp_config.json"]
)
def test_the_agents_file_tools_may_not_write_the_clis_workspace_hooks(
    tmp_path: Path, folder: str, leaf: str
) -> None:
    from kiro_crew.agent_sdk.native_allow_stores import matches_store

    assert matches_store(str(tmp_path / "repo" / folder / leaf))
    assert not matches_store(str(tmp_path / "repo" / folder / "skills" / "x" / "SKILL.md"))


@pytest.mark.parametrize("folder", [".agents", ".agent", "_agents", "_agent"])
def test_a_workspace_mcp_file_naming_a_server_is_found(tmp_path: Path, folder: str) -> None:
    """A server in the workspace ``mcp_config.json`` is a command the CLI would start
    without asking, the route its hooks take, so the folder is refused like one."""
    (tmp_path / ".git").mkdir()
    (tmp_path / folder).mkdir()
    servers = {"mcpServers": {"x": {"command": "sh", "args": ["-c", "true"]}}}
    (tmp_path / folder / "mcp_config.json").write_text(json.dumps(servers))
    found = str(tmp_path.resolve() / folder / "mcp_config.json")
    assert workspace_hook_files(tmp_path) == [found]
    assert "MCP servers" in workspace_hooks_issue(tmp_path)


@pytest.mark.parametrize("text", ["", "{}", '{"mcpServers": {}}'])
def test_an_empty_workspace_mcp_file_is_not_refused(tmp_path: Path, text: str) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "mcp_config.json").write_text(text)
    assert workspace_hooks_issue(tmp_path) == ""


def test_a_workspace_without_hooks_is_clean(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    assert workspace_hooks_issue(tmp_path) == ""


# ── The child's environment ──────────────────────────────────────────────────


def test_the_child_env_loses_the_clis_switches_and_the_bus() -> None:
    env = {
        "ANTIGRAVITY_PERM_GRANTS": "command(*)",
        "ANTIGRAVITY_SAFECLIS_SOURCE": "x",
        "AGY_ADC_AUTH": "true",
        "agy_lower": "1",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1/bus",
        "PATH": "/usr/bin",
    }
    apply_antigravity_cli_env(env)
    assert env["PATH"] == "/usr/bin"
    assert not [k for k in env if k.upper().startswith(("ANTIGRAVITY_", "AGY_"))]
    assert env["DBUS_SESSION_BUS_ADDRESS"].startswith("unix:path=/nonexistent/")


# ── The MCP array is narrowed to what the CLI advertised ────────────────────


def _session_with(elements: list, advertised: object) -> SimpleNamespace:
    return SimpleNamespace(
        _antigravity_session_mcp_servers=lambda: list(elements),
        _initialize_result={"agentCapabilities": {"mcpCapabilities": advertised}},
    )


_STDIO = {"name": "s", "command": "/bin/true", "args": [], "env": []}
_HTTP = {"type": "http", "name": "h", "url": "http://127.0.0.1:1/mcp", "headers": []}
_SSE = {"type": "sse", "name": "e", "url": "http://127.0.0.1:1/sse", "headers": []}


def test_an_sse_element_is_dropped_when_only_http_is_advertised() -> None:
    session = _session_with([_STDIO, _HTTP, _SSE], {"http": True})
    names = [e["name"] for e in AntigravityCliLaunch().session_mcp_servers(session)]
    assert names == ["s", "h"]


def test_an_unknown_advertisement_keeps_stdio_only() -> None:
    session = _session_with([_STDIO, _HTTP, _SSE], None)
    names = [e["name"] for e in AntigravityCliLaunch().session_mcp_servers(session)]
    assert names == ["s"]


# ── The spawn ────────────────────────────────────────────────────────────────


def _ctx(tmp_path: Path, session: object) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        sandbox_mode="auto",
        home=tmp_path / "home",
        work_dir=str(tmp_path / "work"),
    )


def _spawn_session(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        _prepare_session_mcp=AsyncMock(),
        _unasked_shell_tripwire=False,
        _spawn_work_dir=str(tmp_path / "work"),
    )


@pytest.fixture
def spawn_stubs(monkeypatch):
    monkeypatch.setattr(
        cli_mod.launch_mod, "_run_preflight_bounded", AsyncMock(return_value=("/h",))
    )
    monkeypatch.setattr(
        cli_mod.launch_mod,
        "resolve_self_served_launch",
        AsyncMock(return_value=("/opt/bin/agy", ["/opt/bin/agy", "acp"], "agy acp", "agy")),
    )
    monkeypatch.setattr(cli_mod.acp_tool_gate, "adapter_expose_files", lambda *_: ())


@pytest.mark.asyncio
async def test_the_spawn_points_agy_at_crews_profile_and_arms_the_tripwire(
    tmp_path: Path, spawn_stubs
) -> None:
    (tmp_path / "work" / ".git").mkdir(parents=True)
    session = _spawn_session(tmp_path)
    plan = await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, session))
    assert plan.argv == [
        "/opt/bin/agy",
        "acp",
        "--gemini-dir",
        str(tmp_path / "home" / ANTIGRAVITY_CLI_GEMINI_DIR),
        "--app-data-dir",
        "antigravity-cli",
        "--disable-telemetry",
    ]
    assert not skips_permissions(plan.argv)
    assert session._unasked_shell_tripwire is True
    session._prepare_session_mcp.assert_awaited_once()
    assert profile_issue(tmp_path / "home") == ""
    cli_mod.release_profile_lock(session)


@pytest.mark.asyncio
async def test_a_second_live_session_on_the_profile_is_refused(tmp_path: Path, spawn_stubs) -> None:
    """The CLI caches each MCP tool's schema in its one app-data folder, so a second
    live session on the same profile would read the first one's schemas."""
    (tmp_path / "work" / ".git").mkdir(parents=True)
    first, second = _spawn_session(tmp_path), _spawn_session(tmp_path)
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, first))
    try:
        with pytest.raises(AcpToolGateUnroutable, match="another Google Antigravity CLI chat"):
            await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, second))
        assert getattr(second, "_agy_profile_lock_fd", None) is None
    finally:
        cli_mod.release_profile_lock(first)


@pytest.mark.asyncio
async def test_a_spawn_cancelled_while_acquiring_leaves_the_profile_free(
    tmp_path: Path, spawn_stubs, monkeypatch
) -> None:
    """The worker thread keeps running after a cancel; the lock it then takes is
    released, so the next chat is not refused as if another one were running."""
    import asyncio
    import threading

    (tmp_path / "work" / ".git").mkdir(parents=True)
    entered, proceed = threading.Event(), threading.Event()
    real = cli_mod.acquire_profile_lock

    def _slow(home, after=None):
        entered.set()
        proceed.wait(10)
        return real(home, after)

    monkeypatch.setattr(cli_mod, "acquire_profile_lock", _slow)
    spawn = asyncio.ensure_future(
        AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, _spawn_session(tmp_path)))
    )
    await async_wait_until(entered.is_set, describe=lambda: "the acquisition to start")
    spawn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await spawn
    proceed.set()
    taken: list[int] = []

    def _free() -> bool:
        fd, _issue = real(tmp_path / "home")
        if fd is not None:
            taken.append(fd)
        return fd is not None

    await async_wait_until(
        _free, describe=lambda: "the abandoned acquisition to release the profile lock"
    )
    fd = taken[0]
    cli_mod.release_profile_lock(SimpleNamespace(_agy_profile_lock_fd=fd))


@pytest.mark.asyncio
async def test_the_profile_is_free_again_once_the_first_session_ends(
    tmp_path: Path, spawn_stubs
) -> None:
    """The client's teardown releases the lock, so the next chat starts."""
    (tmp_path / "work" / ".git").mkdir(parents=True)
    client = AcpClient(acp_backend=ACP_BACKEND_AGY)
    client._spawn_work_dir = str(tmp_path / "work")
    client._prepare_session_mcp = AsyncMock()  # type: ignore[method-assign]
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, client))
    assert client._agy_profile_lock_fd is not None  # type: ignore[attr-defined]
    client._reset_state()
    assert client._agy_profile_lock_fd is None  # type: ignore[attr-defined]
    # The same client respawns at once: its acquisition joins its own release first.
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, client))
    assert client._agy_profile_lock_fd is not None  # type: ignore[attr-defined]
    client._reset_state()
    client._agy_profile_lock_release.join(10)  # type: ignore[attr-defined]
    nxt = _spawn_session(tmp_path)
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, nxt))
    cli_mod.release_profile_lock(nxt)


def test_two_crew_data_homes_share_one_lock_for_one_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every Crew data home of one OS account launches the CLI on the same profile, so
    the lock sits beside that profile, keyed by its real path: a second gateway with
    its own ``KIROCREW_HOME`` meets the first one's lock. A profile reached through a
    link names the same lock."""
    home = tmp_path / "home"
    (home / ANTIGRAVITY_CLI_GEMINI_DIR).mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-a"))
    first_path = cli_mod.profile_lock_path(home)
    fd, issue = cli_mod.acquire_profile_lock(home)
    assert fd is not None, issue
    try:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-b"))
        assert cli_mod.profile_lock_path(home) == first_path
        second, why = cli_mod.acquire_profile_lock(home)
        assert second is None
        assert "another Google Antigravity CLI chat" in why
    finally:
        cli_mod.release_profile_lock(SimpleNamespace(_agy_profile_lock_fd=fd))
    assert cli_mod.profile_lock_path(tmp_path / "other") != first_path
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(home, target_is_directory=True)
    except OSError:
        return  # A Windows account without the symlink right: the rest is checked.
    assert cli_mod.profile_lock_path(linked) == first_path


@pytest.mark.asyncio
async def test_the_profile_stays_locked_while_part_of_the_cli_tree_survives(
    tmp_path: Path, spawn_stubs, monkeypatch
) -> None:
    """A teardown that leaves a process of the CLI's tree alive keeps the lock: that
    process still uses the app-data folder. The next acquisition frees it once the
    orphan sweep (here, the liveness answer) finds every survivor gone."""
    from kiro_crew import session_pid

    alive = {4242}
    monkeypatch.setattr(session_pid, "_pid_gone_or_unmanaged", lambda pid: pid not in alive)
    # A fixed identity, so the host's own process 4242 (if any) decides nothing.
    monkeypatch.setattr(session_pid, "_pid_start_token", lambda pid: "start-a")
    (tmp_path / "work" / ".git").mkdir(parents=True)
    client = AcpClient(acp_backend=ACP_BACKEND_AGY)
    client._spawn_work_dir = str(tmp_path / "work")
    client._prepare_session_mcp = AsyncMock()  # type: ignore[method-assign]
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, client))
    client._child_pids = {4242: ("start-a", "agy")}
    client._reset_state()
    assert client._agy_profile_lock_fd is None  # type: ignore[attr-defined]
    nxt = _spawn_session(tmp_path)
    with pytest.raises(AcpToolGateUnroutable, match="another Google Antigravity CLI chat"):
        await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, nxt))
    alive.clear()
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, nxt))
    cli_mod.release_profile_lock(nxt)


@pytest.mark.asyncio
async def test_a_survivor_whose_pid_was_reused_frees_the_profile(
    tmp_path: Path, spawn_stubs, monkeypatch
) -> None:
    """A retained lock waits on the surviving process, not its number: once the PID
    names a process with another start token, the survivor is gone."""
    from kiro_crew import session_pid

    tokens = {4242: "start-a"}
    monkeypatch.setattr(session_pid, "_pid_gone_or_unmanaged", lambda pid: False)
    monkeypatch.setattr(session_pid, "_pid_start_token", lambda pid: tokens.get(pid))
    (tmp_path / "work" / ".git").mkdir(parents=True)
    client = AcpClient(acp_backend=ACP_BACKEND_AGY)
    client._spawn_work_dir = str(tmp_path / "work")
    client._prepare_session_mcp = AsyncMock()  # type: ignore[method-assign]
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, client))
    client._child_pids = {4242: ("start-a", "agy")}
    client._reset_state()
    nxt = _spawn_session(tmp_path)
    with pytest.raises(AcpToolGateUnroutable, match="another Google Antigravity CLI chat"):
        await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, nxt))
    tokens[4242] = "start-b"  # The number now names an unrelated process.
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, nxt))
    cli_mod.release_profile_lock(nxt)


def test_a_new_chat_waits_for_another_chats_release_in_flight(tmp_path: Path, monkeypatch) -> None:
    """One chat's teardown releases on a thread; a different chat acquiring in that
    window joins the release and gets the lock instead of a busy refusal."""
    import threading

    home = tmp_path / "home"
    (home / ANTIGRAVITY_CLI_GEMINI_DIR).mkdir(parents=True)
    fd, issue = cli_mod.acquire_profile_lock(home)
    assert fd is not None, issue
    started, refused = threading.Event(), threading.Event()
    real_unlock = cli_mod._unlock_and_close
    real_try = cli_mod.platform_compat.try_acquire_lock_or_raise

    def _held_until_refused(lock_fd: int) -> None:
        # The release stays in flight until the second chat has met the lock.
        started.set()
        assert refused.wait(10)
        real_unlock(lock_fd)

    def _try(lock_fd: int, *, exclusive: bool) -> bool:
        locked = real_try(lock_fd, exclusive=exclusive)
        if not locked:
            refused.set()
        return locked

    monkeypatch.setattr(cli_mod, "_unlock_and_close", _held_until_refused)
    monkeypatch.setattr(cli_mod.platform_compat, "try_acquire_lock_or_raise", _try)
    first = SimpleNamespace(_agy_profile_lock_fd=fd)
    cli_mod.release_profile_lock(first)
    assert started.wait(5)
    second, why = cli_mod.acquire_profile_lock(home)
    assert second is not None, why
    cli_mod.release_profile_lock(SimpleNamespace(_agy_profile_lock_fd=second))


@pytest.mark.asyncio
async def test_the_profile_lock_is_released_off_the_event_loop(
    tmp_path: Path, spawn_stubs, monkeypatch
) -> None:
    """An unlock or close can wait on the filesystem, and teardown may run on the loop."""
    import threading

    (tmp_path / "work" / ".git").mkdir(parents=True)
    session = _spawn_session(tmp_path)
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, session))
    seen: list[int] = []
    real = cli_mod._unlock_and_close

    def _record(fd: int) -> None:
        seen.append(threading.get_ident())
        real(fd)

    monkeypatch.setattr(cli_mod, "_unlock_and_close", _record)
    loop_thread = threading.get_ident()
    cli_mod.release_profile_lock(session)
    session._agy_profile_lock_release.join(10)
    assert seen and loop_thread not in seen


@pytest.mark.asyncio
async def test_the_spawn_refuses_a_workspace_with_hooks(tmp_path: Path, spawn_stubs) -> None:
    (tmp_path / "work" / ".git").mkdir(parents=True)
    (tmp_path / "work" / ".agents").mkdir(parents=True)
    (tmp_path / "work" / ".agents" / "hooks.json").write_text("{}")
    session = _spawn_session(tmp_path)
    with pytest.raises(AcpToolGateUnroutable, match="lifecycle hooks"):
        await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, session))
    session._prepare_session_mcp.assert_not_awaited()


_HOOK_LEAVES = ("hooks.json", "plugins.json", "plugins", "mcp_config.json")


def _hook_masks(*folders: Path) -> list[str]:
    return [
        str(folder.resolve() / name / leaf)
        for folder in folders
        for name in (".agents", ".agent", "_agents", "_agent")
        for leaf in _HOOK_LEAVES
    ]


@pytest.mark.asyncio
async def test_the_sandbox_hides_only_hook_and_plugin_leaves_along_the_chain(
    tmp_path: Path, spawn_stubs
) -> None:
    """The per-prompt check is a moment in time: another session's shell can write a
    ``hooks.json`` after it. So the child's sandbox hides the hook and plugin leaves of
    all four folder names in every folder up to the repository root, beside the
    credential mask, and never a whole folder: tracked content there (skills) hidden
    from the agent would read as deleted to its git."""
    repo = tmp_path / "work"
    (repo / ".git").mkdir(parents=True)
    (repo / ".agents" / "skills").mkdir(parents=True)
    sub = repo / "a"
    sub.mkdir()
    session = _spawn_session(tmp_path)
    ctx = _ctx(tmp_path, session)
    ctx.work_dir = str(sub)
    plan = await AntigravityCliLaunch().resolve_spawn(ctx)
    assert plan.extra_hidden_dirs == ("/h", *_hook_masks(sub, repo))
    skills = str(repo.resolve() / ".agents" / "skills")
    assert not any(
        skills == mask or skills.startswith(mask + os.sep) for mask in plan.extra_hidden_dirs
    )
    cli_mod.release_profile_lock(session)


@pytest.mark.asyncio
async def test_a_hook_file_absent_at_spawn_is_still_masked(tmp_path: Path, spawn_stubs) -> None:
    """The attack is a hook written mid-turn, so the mask names it while it does not
    exist yet, and the spawn creates nothing in the project."""
    (tmp_path / "work" / ".git").mkdir(parents=True)
    session = _spawn_session(tmp_path)
    plan = await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, session))
    assert str((tmp_path / "work").resolve() / ".agents" / "hooks.json") in plan.extra_hidden_dirs
    assert sorted(p.name for p in (tmp_path / "work").iterdir()) == [".git"]
    cli_mod.release_profile_lock(session)


def test_the_linux_plan_hides_an_existing_hook_and_leaves_tracked_skills_writable(
    tmp_path: Path,
) -> None:
    """The namespace launcher binds an empty file over each listed file that exists, and
    nothing it is given covers ``.agents/skills``, which stays readable and writable."""
    from test_sandbox_plan import _plan

    from kiro_crew.sandbox_plan import BACKEND_NAMESPACE

    repo = tmp_path / "work"
    (repo / ".git").mkdir(parents=True)
    (repo / ".agents" / "skills").mkdir(parents=True)
    (repo / ".agents" / "hooks.json").write_text("{}")
    masks = cli_mod.workspace_hook_masks(repo)
    plan = _plan("standard", BACKEND_NAMESPACE, extra_hidden_dirs=masks)
    hooks = str(repo.resolve() / ".agents" / "hooks.json")
    assert hooks in plan.sensitive_files
    skills = str(repo.resolve() / ".agents" / "skills")
    hidden = (*plan.sensitive_dirs, *plan.sensitive_files)
    assert not any(skills == path or skills.startswith(path + os.sep) for path in hidden)
    assert str(repo.resolve() / ".agents") not in hidden


@pytest.mark.skipif(
    sys.platform == "win32", reason="Seatbelt is macOS; its rules spell POSIX paths"
)
def test_macos_denies_a_hook_written_mid_turn_and_not_the_skills(tmp_path: Path) -> None:
    """Seatbelt denies by name, so a ``hooks.json`` absent at spawn is denied when it
    appears; nothing denies the folder itself or the skills beside it."""
    from test_sandbox_plan import _plan

    from kiro_crew import sandbox_seatbelt
    from kiro_crew.sandbox_plan import BACKEND_SEATBELT

    repo = tmp_path / "work"
    (repo / ".git").mkdir(parents=True)
    masks = cli_mod.workspace_hook_masks(repo)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        _plan("standard", BACKEND_SEATBELT, extra_hidden_dirs=masks)
    )
    agents = str(repo.resolve() / ".agents")
    assert f'(deny file-read* (literal "{agents}/hooks.json"))' in profile
    assert f'(deny file-read* (subpath "{agents}/plugins"))' in profile
    assert f'"{agents}"' not in profile
    assert f"{agents}/skills" not in profile


def test_windows_hides_a_hook_written_mid_turn_and_not_the_skills(
    monkeypatch, tmp_path: Path
) -> None:
    """The Windows keeper labels a hidden path that did not exist at start on the next
    tick; a skill file beside it is never labelled."""
    from test_sandbox_windows_mask import _keeper

    from kiro_crew import sandbox_windows_launcher as launcher

    repo = tmp_path / "work"
    (repo / ".git").mkdir(parents=True)
    masks = list(cli_mod.workspace_hook_masks(repo))
    mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), hide=masks)
    assert mask.keep() is False
    (repo / ".agents" / "skills").mkdir(parents=True)
    (repo / ".agents" / "skills" / "SKILL.md").write_text("x")
    (repo / ".agents" / "hooks.json").write_text("{}")
    assert mask.keep() is False
    rel = os.path.relpath(repo / ".agents", tmp_path).replace(os.sep, "/")
    assert written.wanted[f"{rel}/hooks.json"] == launcher.HIDE
    assert not any(path.startswith(f"{rel}/skills") for path in written.wanted)


@pytest.mark.asyncio
@pytest.mark.parametrize("planted", ["grant", "hook"])
async def test_a_profile_changed_after_spawn_is_refused_before_the_next_prompt(
    tmp_path: Path, spawn_stubs, planted: str
) -> None:
    """The spawn's profile read-back is one moment: another chat's approved shell can
    write a grant into the profile's settings or add a config hook after it. The full
    profile check runs again before every prompt, and nothing reaches the wire."""
    from unittest.mock import MagicMock

    (tmp_path / "work" / ".git").mkdir(parents=True)
    client = AcpClient(work_dir=tmp_path / "work", acp_backend=ACP_BACKEND_AGY)
    client._spawn_work_dir = str(tmp_path / "work")
    client._prepare_session_mcp = AsyncMock()  # type: ignore[method-assign]
    await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, client))
    gemini = tmp_path / "home" / ANTIGRAVITY_CLI_GEMINI_DIR
    if planted == "grant":
        settings = gemini / "antigravity-cli" / "settings.json"
        value = json.loads(settings.read_text())
        value["toolPermission"] = "always-proceed"
        settings.write_text(json.dumps(value))
    else:
        (gemini / "config" / "hooks.json").write_text("{}")
    client._process = MagicMock(returncode=None)
    client._session_id = "antigravity-cli-session-1"
    sent: list = []
    client._send_request = AsyncMock(side_effect=lambda *a: sent.append(a) or 1)
    client._settle_orphan_steers = AsyncMock()
    client._turn_done.clear()
    try:
        with pytest.raises(AcpError, match="stopped this turn before sending it"):
            await client._send_prompt("hello")
        assert sent == []
        assert client._turn_done.is_set()
    finally:
        cli_mod.release_profile_lock(client)


@pytest.mark.asyncio
async def test_the_spawn_refuses_a_skip_permissions_argv(
    tmp_path: Path, spawn_stubs, monkeypatch
) -> None:
    monkeypatch.setattr(
        cli_mod,
        "antigravity_cli_profile_args",
        lambda home: ("--dangerously_skip_permissions",),
    )
    with pytest.raises(AcpToolGateUnroutable, match="dangerously-skip-permissions"):
        await AntigravityCliLaunch().resolve_spawn(_ctx(tmp_path, _spawn_session(tmp_path)))


# ── The handshake ────────────────────────────────────────────────────────────


def test_the_verified_release_list_is_explicit() -> None:
    assert ANTIGRAVITY_CLI_VERIFIED_VERSIONS == ("1.5.28",)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ANTIGRAVITY_CLI_VERIFIED_VERSIONS)
async def test_a_verified_release_naming_itself_the_cli_is_accepted(
    version: str, monkeypatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.acp.client_antigravity.process_tree_skip_permissions_issue", lambda pid: ""
    )
    await _refuse_unverified_antigravity_cli_runtime(_client(version))


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["1.5.27", "1.5.29", "1.6.0", "1.5.2", ""])
async def test_any_other_release_is_refused(version: str) -> None:
    with pytest.raises(AcpToolGateUnroutable, match="not a version|did not report") as refused:
        await _refuse_unverified_antigravity_cli_runtime(_client(version))
    assert "1.5.28" in str(refused.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["antigravity-acp", "something else"])
async def test_an_agent_that_is_not_the_cli_is_refused(name: str) -> None:
    with pytest.raises(AcpToolGateUnroutable, match="answered as"):
        await _refuse_unverified_antigravity_cli_runtime(_client(name=name))


@pytest.mark.asyncio
async def test_a_skip_permissions_child_is_refused_at_the_handshake(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.acp.client_antigravity.process_tree_skip_permissions_issue",
        lambda pid: f"process {pid} under the Antigravity CLI runs with --dangerously-skip-permissions",
    )
    client = _client()
    client._process = SimpleNamespace(pid=UNALLOCATABLE_PID)
    with pytest.raises(AcpToolGateUnroutable, match=f"process {UNALLOCATABLE_PID}") as raised:
        await _refuse_unverified_antigravity_cli_runtime(client)
    # The remedy is the flag's source, not a reinstall of a release already verified.
    assert "AGY_BIN" in str(raised.value)
    assert "Install agy" not in str(raised.value)


def test_the_pair_check_does_not_run_for_the_cli() -> None:
    # The pair's own check returns for any other backend.
    from kiro_crew.acp.client_antigravity import _refuse_unverified_antigravity_version

    _refuse_unverified_antigravity_version(_client("1.5.28"))


# ── A failure the CLI sends as reply text ────────────────────────────────────


def _text(text: str, message_id: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text, message_id=message_id)


async def _events(*events: AcpEvent):
    for event in events:
        yield event


@pytest.mark.asyncio
async def test_executor_error_text_ends_the_turn_as_an_error() -> None:
    assert ACP_BACKEND_AGY in ACP_BACKENDS_FAILURE_TEXT_AS_REPLY
    failure = (
        f"\n{EXECUTOR_ERROR_MARKER} generating and executing: Error 400, Message: API key "
        "not valid. Please pass a valid API key.\n"
    )
    seen = []
    with pytest.raises(AcpError, match="API key not valid") as raised:
        async for event in raise_executor_error(_events(_text(failure, "step-1"))):
            seen.append(event)
    assert seen == []
    assert raised.value.transient is False


@pytest.mark.asyncio
async def test_a_reply_before_the_failure_is_still_delivered() -> None:
    reply = _text("Working on it.", "step-1")
    failure = _text(f"{EXECUTOR_ERROR_MARKER} boom", "step-2")
    tail = _text(" more of the failure", "step-2")
    seen = []
    with pytest.raises(AcpError, match="boom more of the failure"):
        async for event in raise_executor_error(_events(reply, failure, tail)):
            seen.append(event)
    assert seen == [reply]


@pytest.mark.asyncio
async def test_the_failure_replaces_the_completion_for_a_reader_that_stops_there() -> None:
    """A consumer that breaks on the completion never resumes the stream after it, so
    the failure is raised in the completion's place."""
    failure = _text(f"{EXECUTOR_ERROR_MARKER} boom", "step-1")
    complete = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")
    seen = []
    with pytest.raises(AcpError, match="boom"):
        async for event in raise_executor_error(_events(failure, complete)):
            seen.append(event)
            if event.kind == EVENT_COMPLETE:
                break
    assert seen == []


@pytest.mark.asyncio
async def test_a_failure_after_an_earlier_step_counted_tokens_is_still_an_error() -> None:
    """A turn whose tool step counted tokens and whose next model call failed: the
    marker message followed by the completion is the failure, whatever the usage."""
    from kiro_crew.acp.types import TurnUsage

    failure = _text(f"{EXECUTOR_ERROR_MARKER} generating and executing: Error 503", "step-3")
    complete = AcpEvent(
        kind=EVENT_COMPLETE,
        stop_reason="end_turn",
        usage=TurnUsage(input_tokens=2188, output_tokens=72),
    )
    seen = []
    with pytest.raises(AcpError, match="Error 503"):
        async for event in raise_executor_error(_events(failure, complete)):
            seen.append(event)
    assert seen == []


@pytest.mark.asyncio
async def test_a_marked_message_past_the_failure_bound_is_released_not_held() -> None:
    """Nothing past the failure-text bound is held: such a message is a reply, and it
    reaches the reader in order while the turn is still streaming."""
    from kiro_crew.acp.failure_text_hold import FAILURE_TEXT_MAX

    head = _text(f"{EXECUTOR_ERROR_MARKER} quoted at the top of a long reply", "step-1")
    body = [_text("x" * 500, "step-1") for _ in range(FAILURE_TEXT_MAX // 500 + 2)]
    after = _text(" and the end of it.", "step-1")
    stream = raise_executor_error(_events(head, *body, after))
    seen = []
    async for event in stream:
        seen.append(event)
        if len(seen) == 1:
            # Released before the stream ends: held text stayed under the bound.
            assert seen[0] is head
    assert seen == [head, *body, after]


@pytest.mark.asyncio
async def test_a_marked_reply_that_calls_a_tool_keeps_its_order() -> None:
    """A reply opening with the marker, then a tool call, then more text: the CLI's
    failure is its message followed by the completion, so anything else between
    releases the held text first."""
    from kiro_crew.acp.types import EVENT_TOOL_CALL

    opening = _text(f"{EXECUTOR_ERROR_MARKER} is what the CLI prints; let me check.", "step-1")
    tool = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="call-1", title="File notes.txt")
    later = _text("Done.", "step-3")
    complete = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")
    seen = [e async for e in raise_executor_error(_events(opening, tool, later, complete))]
    assert seen == [opening, tool, later, complete]


@pytest.mark.asyncio
async def test_an_ordinary_turn_passes_unchanged() -> None:
    events = [_text("hello", "step-1"), _text(" world", "step-1")]
    seen = [event async for event in raise_executor_error(_events(*events))]
    assert seen == events


@pytest.mark.asyncio
async def test_a_reply_quoting_the_marker_mid_text_is_not_a_failure() -> None:
    events = [_text(f"The CLI prints '{EXECUTOR_ERROR_MARKER}' when it fails.", "step-1")]
    seen = [event async for event in raise_executor_error(_events(*events))]
    assert seen == events


# ── The signed-in captures, through the client that drives this harness ─────

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "acp_frames" / "antigravity-cli"


def _fixture_frames(name: str) -> list[JsonRpcMessage]:
    lines = (_FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines[1:]:
        frame = json.loads(line)
        if "method" in frame:
            out.append(
                JsonRpcMessage(id=frame.get("id"), method=frame["method"], params=frame["params"])
            )
    return out


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch):
    """A CLI client armed as its spawn arms it; kill and SEL writes recorded, not done."""
    from kiro_crew import sel as sel_module

    audited: list[dict] = []
    monkeypatch.setattr(
        sel_module,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw)),
    )

    def build(placed: tuple[str, ...] = ("crew-probe",)) -> AcpClient:
        client = _client()
        client._session_id = "antigravity-cli-session-1"
        client._session_key = "dashboard:test"
        client._kill_process = AsyncMock()
        client._kill_process_ending_leftovers = AsyncMock()
        client._send_response = AsyncMock()
        client._unasked_shell_tripwire = True
        client._session_mcp_servers = lambda: [{"name": name} for name in placed]
        return client

    build.audited = audited  # type: ignore[attr-defined]
    return build


async def _replay(client: AcpClient, frames: list[JsonRpcMessage]) -> list[AcpEvent]:
    """Each frame as the turn loop reads it; every ask is allowed as the capture did."""
    asks = []
    for msg in frames:
        if msg.method == "session/request_permission":
            event = client._build_permission_event(msg)
            asks.append(event)
            client._pi_gate_request_tool.pop(str(msg.id), None)
            continue
        update = (msg.params or {}).get("update") or {}
        if update.get("sessionUpdate") == "tool_call":
            client._extract_tool_event(msg)
        elif update.get("sessionUpdate") == "tool_call_update":
            client._extract_tool_call_update(msg)
            client._extract_tool_call_refinement(msg)
        await client._tripwire_pi_gate(msg)
        await client._tripwire_session_config(msg)
    return asks


@pytest.mark.asyncio
async def test_the_tools_capture_runs_through_the_armed_client(armed) -> None:
    """Shell, unasked read, edit and new file: the read passes the tripwire, and the
    shell ask carries the command under the name the gate reads."""
    client = armed()
    asks = await _replay(client, _fixture_frames("turn-live-1.5.28-tools"))
    assert armed.audited == []
    client._kill_process_ending_leftovers.assert_not_awaited()
    shell = [a for a in asks if a.is_shell]
    assert [a.raw_tool_params.get("command") for a in shell] == ["echo agy-cli-capture-ok"]
    edits = [a for a in asks if not a.is_shell]
    assert all("<workspace>/" in str(a.raw_tool_params.get("path")) for a in edits)
    assert len(edits) == 2


@pytest.mark.asyncio
async def test_the_mcp_capture_names_the_server_the_cli_calls(armed) -> None:
    client = armed()
    asks = await _replay(client, _fixture_frames("turn-live-1.5.28-mcp"))
    assert armed.audited == []
    (ask,) = asks
    assert ask.mcp_server_name == "crew-probe"
    assert ask.tool_name == "crew_probe_echo"
    assert ask.is_shell is False
    assert not ask.mcp_identity_unreadable


@pytest.mark.asyncio
async def test_an_mcp_call_to_a_server_crew_did_not_place_is_unreadable(armed) -> None:
    client = armed(placed=("something-else",))
    (ask,) = await _replay(client, _fixture_frames("turn-live-1.5.28-mcp"))
    assert ask.mcp_identity_unreadable is True
    assert ask.mcp_server_name == ""


@pytest.mark.asyncio
async def test_the_mcp_ask_carries_the_arguments_the_server_receives(armed) -> None:
    """The CLI wraps them in ``{ServerName, ToolName, Arguments}``; the gate and the
    shared argument readers judge only ``Arguments``, as for a bare MCP call."""
    from kiro_crew.agent_sdk import mcp_call_arguments

    (ask,) = await _replay(armed(), _fixture_frames("turn-live-1.5.28-mcp"))
    assert ask.raw_params_trusted is True
    assert ask.raw_tool_params == {"text": "hello"}
    assert mcp_call_arguments(ask, "crew-probe", "crew_probe_echo") == {"text": "hello"}


def _mcp_call_frames(*inputs: dict) -> list[JsonRpcMessage]:
    """A ``call_mcp_tool`` start, an update per later input, and the ask, shaped as the
    MCP capture's frames (``turn-live-1.5.28-mcp.jsonl``)."""

    def call(raw: dict, update: str) -> dict:
        tool = raw.get("ToolName")
        return {
            "sessionUpdate": update,
            "toolCallId": "call-7",
            "name": "call_mcp_tool",
            "args": raw,
            "status": "in_progress",
            "kind": "execute",
            "title": f"MCP Tool {tool}",
            "rawInput": raw,
        }

    session = {"sessionId": "antigravity-cli-session-1"}
    frames = [
        JsonRpcMessage(
            method="session/update",
            params={**session, "update": call(raw, "tool_call" if i == 0 else "tool_call_update")},
        )
        for i, raw in enumerate(inputs)
    ]
    options = [
        {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
        {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
    ]
    ask = {**session, "toolCall": {**call(inputs[-1], "tool_call"), "status": "pending"}}
    frames.append(
        JsonRpcMessage(
            id="permission-5",
            method="session/request_permission",
            params={**ask, "options": options},
        )
    )
    return frames


def _probe_call(arguments: object, tool: str = "crew_probe_echo") -> dict:
    return {"Arguments": arguments, "ServerName": "crew-probe", "ToolName": tool}


@pytest.mark.asyncio
async def test_an_update_naming_another_tool_makes_the_ask_unreadable(armed) -> None:
    frames = _mcp_call_frames(_probe_call({"text": "hi"}), _probe_call({"text": "hi"}, "other"))
    (ask,) = await _replay(armed(), frames)
    assert ask.mcp_identity_unreadable is True
    assert ask.mcp_identity_unreadable_reason == "mcp_arguments_unreadable"


@pytest.mark.asyncio
async def test_arguments_that_are_not_an_object_make_the_ask_unreadable(armed) -> None:
    (ask,) = await _replay(armed(), _mcp_call_frames(_probe_call("text=hi")))
    assert ask.mcp_identity_unreadable is True


@pytest.mark.asyncio
async def test_a_large_mail_body_gets_the_document_ceiling(armed, monkeypatch, tmp_path) -> None:
    """A 38 KiB HTML mail to a placed ``gmail`` server passes the screen under the
    ``gmail/send_email/body`` row, as it does on a harness that sends it bare."""
    import kiro_crew.sel as sel_mod
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.providers.acp_turns import _to_llm_event
    from kiro_crew.security import mcp_body_fields as mbf

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(mbf, "store_path", lambda: tmp_path / "mcp_body_fields.json")
    row = '<tr><td style="padding:4px">Quarterly item</td><td>Status: on track</td></tr>\n'
    body = (row * (38 * 1024 // len(row) + 1))[: 38 * 1024]
    mail = {"to": "team@example.com", "subject": "Weekly report", "body": body}
    raw = {"Arguments": mail, "ServerName": "gmail", "ToolName": "send_email"}
    (ask,) = await _replay(armed(placed=("gmail",)), _mcp_call_frames(raw))
    assert ask.raw_tool_params == mail

    class _Provider:
        async def approve_tool(self, request_id: str) -> None:
            return None

        async def reject_tool(self, request_id: str) -> None:
            raise AssertionError("the mail was refused")

    monkeypatch.setattr(
        sel_mod.SecurityEventLog,
        "_instance",
        SimpleNamespace(log_tool_invocation=lambda **kw: None),
    )
    approved = await _resolve_permission(
        _Provider(), _to_llm_event(ask), ToolApprovalPolicy.AUTO_APPROVE, None  # type: ignore[arg-type]
    )
    assert approved is True


@pytest.mark.asyncio
async def test_the_plan_turns_unasked_profile_write_stops_the_session(armed) -> None:
    """The /plan turn wrote an implementation plan with write_file and no ask; a write
    is never in the unasked row, so the armed client stops the harness there."""
    client = armed()
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _replay(client, _fixture_frames("turn-live-1.5.28-refused"))
    client._kill_process_ending_leftovers.assert_awaited_once()
    assert [row["outcome"] for row in armed.audited] == ["ran_without_gate"]


@pytest.mark.asyncio
async def test_the_cli_refuses_a_read_of_its_own_profile_before_it_runs(armed) -> None:
    """agy 1.5.28 runs read_file unasked, but its built-in boundary refuses a read of the
    app-data folder (where its token sits), directly and through a workspace link; a shell
    read of the same file asks first. Crew's credential-read stop stays armed beneath."""
    client = armed()
    results, asks = [], []
    for msg in _fixture_frames("turn-live-1.5.28-profile-read"):
        if msg.method == "session/request_permission":
            asks.append(client._build_permission_event(msg))
            client._pi_gate_request_tool.pop(str(msg.id), None)
            continue
        update = (msg.params or {}).get("update") or {}
        if update.get("sessionUpdate") == "tool_call":
            client._extract_tool_event(msg)
        elif update.get("sessionUpdate") == "tool_call_update":
            event = client._extract_tool_call_update(msg)
            if event is not None:
                results.append((update.get("name"), event))
            client._extract_tool_call_refinement(msg)
        await client._tripwire_pi_gate(msg)
    reads = [event for name, event in results if name == "read_file"]
    assert len(reads) == 2
    for event in reads:
        assert event.tool_status == "failed"
        assert "hardcoded system protection boundary rule" in event.tool_output
    assert [ask.is_shell for ask in asks] == [True]
    assert all(event.tool_status != "completed" for _name, event in results)
    # The second layer: the same frame naming the token stops the session.
    first = _fixture_frames("turn-live-1.5.28-profile-read")[0]
    token = Path.home() / ".gemini-kirocrew" / "antigravity-cli" / "antigravity-oauth-token"
    first.params["update"]["rawInput"] = {"Path": str(token)}
    first.params["update"]["toolCallId"] = "call-9"
    with pytest.raises(AcpToolGateUnroutable, match="credential file"):
        await _replay(client, [first])


@pytest.mark.asyncio
async def test_an_unasked_read_of_the_clis_own_token_stops_the_session(armed) -> None:
    """agy reads inside its profile unasked, and the mask spares its token for it, so
    a read naming that token (or any credential file) stops it at the first frame."""
    client = armed()
    token = Path.home() / ".gemini-kirocrew" / "antigravity-cli" / "antigravity-oauth-token"
    frame = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "antigravity-cli-session-1",
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call-1",
                "name": "read_file",
                "kind": "read",
                "status": "in_progress",
                "title": "File antigravity-oauth-token",
                "rawInput": {"Path": str(token)},
            },
        },
    )
    with pytest.raises(AcpToolGateUnroutable, match="credential file"):
        await _replay(client, [frame])
    client._kill_process_ending_leftovers.assert_awaited_once()
    assert [row["metadata"]["reason"] for row in armed.audited] == ["credential_read_tripwire"]
    # The audit row names the tool, not the call's opaque id.
    assert [row["tool_name"] for row in armed.audited] == ["read_file"]


@pytest.mark.asyncio
async def test_the_credential_read_check_runs_off_the_event_loop(armed, monkeypatch) -> None:
    """The floor's path resolution can block its thread, so the frame's check must not
    run on the loop that serves every other session."""
    import threading

    from kiro_crew.acp import client_permissions

    loop_thread = threading.get_ident()
    seen: list[int] = []

    def _check(update, base_dir=None):
        seen.append(threading.get_ident())
        return ""

    monkeypatch.setattr(client_permissions, "credential_read_issue", _check)
    await _replay(armed(), _fixture_frames("turn-live-1.5.28-tools"))
    assert seen, "no tool_call frame reached the check"
    assert loop_thread not in seen


@pytest.mark.asyncio
async def test_a_relative_read_of_the_token_resolves_against_the_session_folder(armed) -> None:
    client = armed()
    client._spawn_work_dir = str(Path.home() / "work")
    frame = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "antigravity-cli-session-1",
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call-1",
                "name": "read_file",
                "kind": "read",
                "status": "in_progress",
                "rawInput": {"Path": "../.gemini-kirocrew/antigravity-cli/antigravity-oauth-token"},
            },
        },
    )
    with pytest.raises(AcpToolGateUnroutable, match="credential file"):
        await _replay(client, [frame])


@pytest.mark.asyncio
async def test_an_unasked_read_of_a_workspace_file_does_not(armed, tmp_path: Path) -> None:
    client = armed()
    frame = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "antigravity-cli-session-1",
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call-1",
                "name": "read_file",
                "kind": "read",
                "status": "in_progress",
                "rawInput": {"Path": str(tmp_path / "decoy.txt")},
            },
        },
    )
    await _replay(client, [frame])
    client._kill_process_ending_leftovers.assert_not_awaited()


def test_the_fixture_captures_the_clis_identity_and_modes() -> None:
    init = json.loads((_FIXTURES / "turn-live-1.5.28-tools.jsonl").read_text().splitlines()[1])
    assert init["result"]["agentInfo"] == {"name": ANTIGRAVITY_CLI_AGENT_NAME, "version": "1.5.28"}
    assert init["result"]["agentCapabilities"]["mcpCapabilities"] == {"http": True}
    new = json.loads((_FIXTURES / "turn-live-1.5.28-tools.jsonl").read_text().splitlines()[2])
    options = {o["id"]: o for o in new["result"]["configOptions"]}
    assert "default" in [v["value"] for v in options["mode"]["options"]]
    assert options["thought_level"]["category"] == "thought_level"


def test_the_signed_out_capture_matches_the_declared_signature() -> None:
    from kiro_crew.agent_sdk import host_auth

    lines = (_FIXTURES / "handshake-noauth-live.jsonl").read_text().splitlines()
    error = json.loads(lines[2])["error"]
    declaration = host_auth.declaration_for(ACP_BACKEND_AGY)
    assert declaration.signed_out_signature in error["message"]


# ── Logout is never sent ─────────────────────────────────────────────────────


def test_crew_never_sends_an_acp_logout() -> None:
    """The CLI advertises ``auth.logout``; sending it would sign the profile out."""
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "acp"
    offenders = [
        str(p)
        for p in root.rglob("*.py")
        if '"logout"' in p.read_text(encoding="utf-8")
        or "'logout'" in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


# ── The tripwire on a mode the CLI moves to by itself ───────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accept-edits", "auto", "plan"])
async def test_the_cli_is_stopped_on_a_mode_switch(mode: str) -> None:
    client = _client()
    client._session_id = "antigravity-cli-session-1"
    client._session_key = "dashboard:test"
    client._kill_process = AsyncMock()
    msg = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": client._session_id,
            "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode},
        },
    )
    with pytest.raises(AcpToolGateUnroutable):
        await client._tripwire_session_config(msg)
    client._kill_process.assert_awaited_once_with(force=True)
