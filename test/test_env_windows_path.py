"""``env_windows_path``: the saved Windows PATH, read fresh for Check again."""

from __future__ import annotations

import os
import sys
import types

import pytest

from kiro_crew import env_windows_path, platform_compat


def test_off_windows_nothing_is_read(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)

    def _read():
        raise AssertionError("the registry must not be read off Windows")

    assert env_windows_path.persisted_path_additions(_read) == ()


def test_saved_folders_come_back_absolute_and_deduped(monkeypatch, tmp_path):
    """User value first, then the machine's; a relative, unexpanded or repeated entry drops."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    npm = str(tmp_path / "npm")
    node = str(tmp_path / "nodejs")
    values = [f"{npm};;relative\\bin;%UNSET%\\bin", f"{node};{npm}"]

    assert env_windows_path.persisted_path_additions(lambda: values) == (npm, node)


def test_an_unreadable_registry_is_a_failed_read_not_an_empty_one(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def _read():
        raise PermissionError("access denied")

    assert env_windows_path.persisted_path_additions(_read) is None
    assert env_windows_path.persisted_path_additions(lambda: []) == ()


def test_the_default_reader_expands_saved_values_and_skips_missing_ones(monkeypatch):
    """User value read and expanded; a missing machine key or a non-text value is skipped."""
    saved = {"Environment": "%APPDATA%\\npm", "Other": 42}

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
        OpenKey=_open,
        QueryValueEx=lambda handle, name: (saved[handle.name], 2),
        ExpandEnvironmentStrings=lambda v: v.replace("%APPDATA%", "C:\\Users\\u\\AppData\\Roaming"),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(env_windows_path.sys, "platform", "win32")

    assert env_windows_path._read_registry_paths() == ["C:\\Users\\u\\AppData\\Roaming\\npm"]

    monkeypatch.setattr(env_windows_path, "_USER_KEY", "Other")
    assert env_windows_path._read_registry_paths() == []


@pytest.mark.skipif(os.name == "nt", reason="this host has a registry to read")
def test_the_default_reader_is_empty_without_a_registry():
    """The real reader answers ``[]`` on a host with no ``winreg``, never raising."""
    assert env_windows_path._read_registry_paths() == []
