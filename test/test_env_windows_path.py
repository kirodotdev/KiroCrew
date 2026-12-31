"""``env_windows_path``: the saved Windows PATH, read fresh for Check again."""

from __future__ import annotations

import os
import sys
import types

import pytest

from kiro_crew import env_windows_path


def test_saved_folders_come_back_absolute_and_deduped(monkeypatch, tmp_path):
    """Order is kept and quotes come off; a relative, unexpanded, half-quoted or repeated entry drops."""
    npm = str(tmp_path / "npm")
    node = str(tmp_path / "nodejs")
    tools = str(tmp_path / "Agent Tools")
    values = [f'{npm};;relative\\bin;%UNSET%\\bin;"{node}x', f'{node}; "{tools}" ;"{npm}"']

    monkeypatch.setattr(env_windows_path, "_read_registry_paths", lambda: values)
    assert env_windows_path.persisted_path_additions() == (npm, node, tools)


def test_on_windows_only_a_folder_with_its_drive_or_share_is_kept(monkeypatch):
    """The shared check is stubbed to pass everything: Python 3.12's passes ``\\Tools`` on Windows."""
    saved = "\\Tools;C:\\Tools;C:Tools;Tools;\\\\server\\share\\bin"
    monkeypatch.setattr(env_windows_path, "_read_registry_paths", lambda: [saved])
    monkeypatch.setattr(env_windows_path, "_validated_bin_dir", lambda entry: entry)
    monkeypatch.setattr(env_windows_path.sys, "platform", "win32")
    assert env_windows_path.persisted_path_additions() == ("C:\\Tools", "\\\\server\\share\\bin")


def test_an_unreadable_registry_is_a_failed_read_not_an_empty_one(monkeypatch):
    def _read():
        raise PermissionError("access denied")

    monkeypatch.setattr(env_windows_path, "_read_registry_paths", _read)
    assert env_windows_path.persisted_path_additions() is None


def test_the_default_reader_expands_saved_values_and_skips_missing_ones(monkeypatch):
    """Machine value before the user's; saved variables expand, a missing or non-text one is skipped."""
    machine = env_windows_path._MACHINE_KEY
    # The reader sees these variables only, never the ones of the host running the test.
    started = {"APPDATA": "C:\\Roaming", "USERNAME": "u", "TOOLS": "C:\\old"}
    environ = dict(started)
    monkeypatch.setattr(env_windows_path, "os", types.SimpleNamespace(environ=environ))
    saved = {
        "Environment": [
            ("Path", "%APPDATA%\\npm;%Npm_Prefix%;%UNSET%\\x", 2),
            ("NPM_PREFIX", "%TOOLS%\\npm-%USERNAME%", 2),
            ("TOOLS", "D:\\tools", 1),
        ],
        machine: [("USERNAME", "SYSTEM", 1), ("Path", "C:\\nodejs", 2)],
        "Other": [("Path", 42, 4)],
    }

    class _Key:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def _open(hive, key):
        if key not in saved:
            raise FileNotFoundError(key)
        return _Key(key)

    fake = types.SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        HKEY_LOCAL_MACHINE="HKLM",
        REG_EXPAND_SZ=2,
        OpenKey=_open,
        QueryInfoKey=lambda handle: (0, len(saved[handle.name]), 0),
        EnumValue=lambda handle, i: saved[handle.name][i],
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(env_windows_path.sys, "platform", "win32")

    npm = "C:\\Roaming\\npm;D:\\tools\\npm-u;%UNSET%\\x"
    assert env_windows_path._read_registry_paths() == ["C:\\nodejs", npm]
    assert environ == started

    # A plain (REG_SZ) Path is literal: Windows expands no variable in it.
    saved[machine] = [("Path", "C:\\%TOOLS%\\bin", 1)]
    assert env_windows_path._read_registry_paths() == ["C:\\%TOOLS%\\bin", npm]

    del saved[machine]
    assert env_windows_path._read_registry_paths() == [npm]

    monkeypatch.setattr(env_windows_path, "_USER_KEY", "Other")
    assert env_windows_path._read_registry_paths() == []


@pytest.mark.skipif(os.name == "nt", reason="this host has a registry to read")
def test_off_windows_there_is_nothing_to_add():
    assert env_windows_path.persisted_path_additions() == ()
