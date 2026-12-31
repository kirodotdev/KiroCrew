"""``host_local.trusted_system_bin`` and ``host_local.trusted_git_bin``.

What is pinned, as Kiro Crew's ``test_platform_compat_trusted_bins.py`` pins it for the
host's copy: the lookup reads only the fixed folders, never ``PATH``; a non-executable
file is no tool; a miss is ``None`` and logged once per name; on Windows the system
folder comes from ``GetSystemDirectoryW`` and the environment is read ONLY when that call
fails; Git for Windows is found only under its fixed install roots.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import types
from pathlib import Path

import pytest
from kirocrew_client.host_local import tools, trusted_git_bin, trusted_system_bin

from .host_local_modules import own_view


def _tool(folder: Path, name: str, *, executable: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755 if executable else 0o644)
    return path


@pytest.fixture()
def fixed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "fixed"
    folder.mkdir()
    monkeypatch.setattr(tools, "IS_WINDOWS", False)
    monkeypatch.setattr(tools, "_TRUSTED_SYSTEM_BIN_DIRS", (str(folder),))
    monkeypatch.setattr(tools, "_UNPINNED_TOOL_PROBED", set())
    return folder


def test_a_tool_on_path_only_is_not_found(
    fixed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    planted = _tool(tmp_path / "agent-bin", "lsof")
    monkeypatch.setenv("PATH", str(planted.parent))
    # The PATH answer is the host's lookup rules (Windows wants an extension), so it is
    # stubbed: what is pinned is that the fixed folders, not PATH, decide.
    monkeypatch.setattr(
        own_view(monkeypatch, tools, "shutil"),
        "which",
        lambda name: str(planted) if name == "lsof" else None,
    )
    caplog.set_level(logging.WARNING, logger="kirocrew_client.host_local")
    assert trusted_system_bin("lsof") is None
    assert trusted_system_bin("lsof") is None
    lines = [r.getMessage() for r in caplog.records if "lsof is on PATH" in r.getMessage()]
    assert len(lines) == 1 and str(planted) in lines[0]


def test_a_tool_in_the_fixed_folder_is_found_whatever_path_says(
    fixed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _tool(fixed, "ps")
    _tool(tmp_path / "agent-bin", "ps")
    monkeypatch.setenv("PATH", str(tmp_path / "agent-bin"))
    assert trusted_system_bin("ps") == str(real)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows has no execute bit: os.access(X_OK) is existence"
)
def test_a_file_that_is_not_executable_is_no_tool(fixed: Path) -> None:
    _tool(fixed, "taskkill", executable=False)
    assert trusted_system_bin("taskkill") is None


@pytest.mark.parametrize("qualified", ["absolute", "sub/ps", "..", ""])
def test_a_name_with_a_folder_in_it_is_never_found(
    qualified: str, fixed: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # os.path.join drops the fixed folder for an absolute name and walks out of it for a
    # relative one: either would hand back a file outside the trusted folders.
    outside = _tool(tmp_path / "elsewhere", "ps")
    _tool(fixed / "sub", "ps")
    name = str(outside) if qualified == "absolute" else qualified
    caplog.set_level(logging.WARNING, logger="kirocrew_client.host_local")
    assert trusted_system_bin(name) is None
    assert tools.trusted_system_bin_quiet(name) is None
    assert not [r for r in caplog.records if r.name.startswith("kirocrew_client.host_local")]


def test_git_comes_from_the_fixed_folders_too(
    fixed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(_tool(tmp_path / "agent-bin", "git").parent))
    assert trusted_git_bin() is None
    real = _tool(fixed, "git")
    assert trusted_git_bin() == str(real)


def test_windows_git_falls_back_only_to_the_fixed_install_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Program Files" / "Git" / "cmd"
    monkeypatch.setattr(tools, "IS_WINDOWS", True)
    monkeypatch.setattr(tools, "_trusted_bin_search", lambda: ((), ("", ".exe", ".com")))
    monkeypatch.setattr(tools, "_UNPINNED_TOOL_PROBED", set())
    monkeypatch.setattr(tools, "_WINDOWS_GIT_DIRS", (str(root),))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "elsewhere"))
    assert trusted_git_bin() is None
    found = _tool(root, "git.exe")
    assert trusted_git_bin() == str(found)


def test_windows_system_folders_come_from_the_api_and_ignore_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get_system_directory(buf: ctypes.Array[ctypes.c_wchar], size: int) -> int:
        buf.value = r"C:\Windows\System32"
        return len(buf.value)

    kernel32 = types.SimpleNamespace(GetSystemDirectoryW=get_system_directory)
    fake = types.SimpleNamespace(kernel32=kernel32)
    monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    monkeypatch.setenv("SystemRoot", r"C:\Users\me\AppData\Local\Temp\evil")
    dirs = tools._windows_system_dirs()
    assert dirs[0] == r"C:\Windows\System32"
    assert not any("evil" in d for d in dirs)
    assert os.path.join(r"C:\Windows\System32", "OpenSSH") in dirs


def test_windows_system_folders_read_the_environment_only_when_the_api_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(ctypes, "windll", raising=False)
    monkeypatch.setenv("SystemRoot", "D:\\Win")
    dirs = tools._windows_system_dirs()
    assert dirs[:2] == (os.path.join("D:\\Win", "System32"), r"C:\Windows\System32")
