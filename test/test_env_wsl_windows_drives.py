"""On WSL the Node and MCP resolvers drop the Windows drive folders WSL appends.

Every builder is fed one PATH shaped like WSL's: Linux folders, then the
``/mnt/c/...`` folders ``appendWindowsPath`` adds. On a WSL host the Node tool
resolver and the gateway-derived part of an MCP server's PATH lose them. The
agent shell's PATH, the service unit's PATH, a spec's own ``env.PATH`` entries
and contributed MCP dirs keep them, so Windows tools still run by name there.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew import env, sandbox_probe
from kiro_crew.service import common

pytestmark = pytest.mark.skipif(os.name != "posix", reason="WSL PATHs are colon-joined")

WINDOWS = ["/mnt/c/Program Files/nodejs", "/mnt/c/Windows/System32", "/mnt/d"]
LINUX = ["/usr/local/bin", "/usr/bin", "/bin"]
INHERITED = os.pathsep.join([*LINUX, *WINDOWS])
#: A folder an operator names on purpose: in a spec's env.PATH or mcp.extra_path_dirs.
NAMED = "/mnt/e/tools/bin"


@pytest.fixture
def wsl(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in (
        "MISE_DATA_DIR",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "NVM_DIR",
        "KIROCREW_NODE_BIN_DIR",
        "SUDO_USER",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setattr(common.sys, "platform", "linux")
    monkeypatch.setattr(env, "_PINNED_GATEWAY_SPEC_PATH", None)
    monkeypatch.setattr(env, "_handed_path_dirs", ())
    monkeypatch.setattr(env, "_extra_mcp_path_dirs", lambda: [])
    monkeypatch.setenv("PATH", INHERITED)
    env.node_bin_dirs.cache_clear()
    env._node_all_bin_dirs.cache_clear()
    try:
        yield
    finally:
        env.node_bin_dirs.cache_clear()
        env._node_all_bin_dirs.cache_clear()


def _entries(path: str) -> list[str]:
    return path.split(os.pathsep)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: env.node_augmented_path(INHERITED), id="node_augmented_path"),
        pytest.param(lambda: env.gateway_spec_path(), id="gateway_spec_path"),
        pytest.param(lambda: env.mcp_runtime_path(INHERITED), id="mcp_runtime_path"),
        pytest.param(lambda: env.mcp_search_path(""), id="mcp_search_path"),
        pytest.param(lambda: env.spec_env_path(NAMED), id="spec_env_path"),
    ],
)
def test_wsl_resolvers_drop_the_inherited_windows_drive_folders(wsl, build):
    entries = _entries(build())
    assert not any(entry in entries for entry in WINDOWS)
    assert "/usr/bin" in entries


def test_wsl_mcp_search_path_drops_them_with_contributed_dirs_too(wsl, monkeypatch):
    monkeypatch.setattr(env, "_extra_mcp_path_dirs", lambda: [NAMED])
    entries = _entries(env.mcp_search_path(""))
    assert NAMED in entries
    assert not any(entry in entries for entry in WINDOWS)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: env.augmented_path(INHERITED), id="augmented_path"),
        pytest.param(lambda: common.service_path(os.environ["HOME"]), id="service_path"),
    ],
)
def test_wsl_agent_and_service_paths_keep_windows_tools(wsl, build):
    entries = _entries(build())
    assert all(entry in entries for entry in WINDOWS)


def test_wsl_keeps_a_spec_own_and_a_contributed_drive_folder(wsl, monkeypatch):
    assert _entries(env.spec_env_path(NAMED))[0] == NAMED
    assert _entries(env.mcp_search_path(NAMED))[0] == NAMED
    monkeypatch.setattr(env, "_extra_mcp_path_dirs", lambda: [NAMED])
    assert _entries(env.mcp_runtime_path(INHERITED))[0] == NAMED


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: env.gateway_spec_path(), id="gateway_spec_path"),
        pytest.param(lambda: env.mcp_runtime_path(INHERITED), id="mcp_runtime_path"),
        pytest.param(lambda: env.mcp_search_path(""), id="mcp_search_path"),
    ],
)
def test_wsl_mcp_paths_keep_a_node_override_on_a_drive(wsl, monkeypatch, build):
    monkeypatch.setattr(env.env_node_pins, "override_bin_dirs", lambda *_: [NAMED])
    entries = _entries(build())
    assert NAMED in entries
    assert not any(entry in entries for entry in WINDOWS)


def test_a_mnt_folder_that_is_no_drive_letter_stays(wsl):
    from kiro_crew import env_wsl

    kept = ["/mnt/data/bin", "/mnt/wsl/bin", "/mntc/bin"]
    assert env_wsl.without_windows_drives([*kept, "/mnt/C", "/mnt/c/"]) == kept


def test_off_wsl_the_entries_come_back_unchanged(wsl, monkeypatch):
    from kiro_crew import env_wsl

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    entries = ["", *LINUX, *WINDOWS]
    assert env_wsl.without_windows_drives(entries) == entries
    for path in (env.node_augmented_path(INHERITED), env.mcp_runtime_path(INHERITED)):
        assert all(entry in _entries(path) for entry in WINDOWS)
