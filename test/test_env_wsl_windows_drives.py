"""On WSL ``find_node_tool`` skips the Windows drive folders WSL appends.

The gateway's inherited PATH is shaped like WSL's: Linux folders, then the
``/mnt/c/...`` folders ``appendWindowsPath`` adds. On a WSL host
``find_node_tool``'s default search drops them, so ``npx`` and ``npm`` resolve to
a Linux copy or to nothing. A ``base_path`` a caller passes is searched as given.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew import env, sandbox_probe

pytestmark = pytest.mark.skipif(os.name != "posix", reason="WSL PATHs are colon-joined")

WINDOWS = ["/mnt/c/Program Files/nodejs", "/mnt/c/Windows/System32", "/mnt/d"]
LINUX = ["/usr/local/bin", "/usr/bin", "/bin"]
INHERITED = os.pathsep.join([*LINUX, *WINDOWS])


@pytest.fixture
def searched(monkeypatch, tmp_path):
    """The PATH each ``find_node_tool`` call hands ``shutil.which``, on a WSL host."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MISE_DATA_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "NVM_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setenv("PATH", INHERITED)
    paths: list[str] = []

    def which(name, path=None):
        paths.append(path or "")
        return None

    monkeypatch.setattr(env.shutil, "which", which)
    env.node_bin_dirs.cache_clear()
    env._node_all_bin_dirs.cache_clear()
    try:
        yield paths
    finally:
        env.node_bin_dirs.cache_clear()
        env._node_all_bin_dirs.cache_clear()


def test_wsl_default_search_drops_the_windows_drive_folders(searched):
    assert env.find_node_tool("npx") is None
    entries = searched[-1].split(os.pathsep)
    assert not any(entry in entries for entry in WINDOWS)
    assert "/usr/bin" in entries


def test_wsl_an_explicit_drive_base_path_is_searched_as_given(searched):
    env.find_node_tool("npm", base_path="/mnt/d/toolchain/bin")
    assert "/mnt/d/toolchain/bin" in searched[-1].split(os.pathsep)


def test_off_wsl_the_default_search_keeps_them(searched, monkeypatch):
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    env.find_node_tool("npx")
    entries = searched[-1].split(os.pathsep)
    assert all(entry in entries for entry in WINDOWS)


def test_a_mnt_folder_that_is_no_drive_letter_stays(searched):
    from kiro_crew import env_wsl

    kept = ["/mnt/data/bin", "/mnt/wsl/bin", "/mntc/bin"]
    assert env_wsl.without_windows_drives([*kept, "/mnt/C", "/mnt/c/"]) == kept


def test_off_wsl_the_helper_returns_the_entries_unchanged(searched, monkeypatch):
    from kiro_crew import env_wsl

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    entries = ["", *LINUX, *WINDOWS]
    assert env_wsl.without_windows_drives(entries) == entries
