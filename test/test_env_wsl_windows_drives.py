"""On WSL the Node tool resolver drops the Windows drive folders WSL appends.

The resolver is fed one PATH shaped like WSL's: Linux folders, then the
``/mnt/c/...`` folders ``appendWindowsPath`` adds. On a WSL host
``node_augmented_path`` (and so ``find_node_tool``) loses them. Every other PATH
builder keeps them, so Windows tools still run by name there.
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


def test_wsl_node_resolver_drops_the_windows_drive_folders(wsl):
    entries = _entries(env.node_augmented_path(INHERITED))
    assert not any(entry in entries for entry in WINDOWS)
    assert "/usr/bin" in entries


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: env.augmented_path(INHERITED), id="augmented_path"),
        pytest.param(lambda: env.gateway_spec_path(), id="gateway_spec_path"),
        pytest.param(lambda: env.mcp_runtime_path(INHERITED), id="mcp_runtime_path"),
        pytest.param(lambda: env.mcp_search_path(""), id="mcp_search_path"),
        pytest.param(lambda: common.service_path(os.environ["HOME"]), id="service_path"),
    ],
)
def test_wsl_other_path_builders_keep_windows_tools(wsl, build):
    entries = _entries(build())
    assert all(entry in entries for entry in WINDOWS)


def test_a_mnt_folder_that_is_no_drive_letter_stays(wsl):
    from kiro_crew import env_wsl

    kept = ["/mnt/data/bin", "/mnt/wsl/bin", "/mntc/bin"]
    assert env_wsl.without_windows_drives([*kept, "/mnt/C", "/mnt/c/"]) == kept


def test_off_wsl_the_entries_come_back_unchanged(wsl, monkeypatch):
    from kiro_crew import env_wsl

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    entries = ["", *LINUX, *WINDOWS]
    assert env_wsl.without_windows_drives(entries) == entries
    assert all(entry in _entries(env.node_augmented_path(INHERITED)) for entry in WINDOWS)
