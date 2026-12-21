"""On Windows, a harness installed with ``npm i -g`` while the gateway runs is found.

npm writes the shims (``strands``, ``strands.cmd``, ``strands.ps1``) into its global
prefix, ``%APPDATA%\\npm`` by default, and puts that folder on PATH for new shells only.
The gateway's PATH is the one it started with, so ``_resolve_self_served_bin`` searches
the folder itself, after PATH and mise, for every row whose install command is
``npm i -g``. POSIX is unchanged.

Windows is simulated by setting ``platform_compat.IS_WINDOWS``; the augmented PATH and
mise are pinned so the host's own install of a harness cannot answer.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import _resolve_self_served_bin
from kiro_crew.agent_sdk.backends_launch import (
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_LAUNCH,
    ACP_BACKEND_STRANDS,
)

_NPM_ROWS = sorted(b for b, row in ACP_BACKEND_LAUNCH.items() if row.installs_with_npm_global)


def _shims(folder: Path, binary: str) -> Path:
    """The files ``npm i -g`` leaves in its prefix, plus a POSIX-runnable stand-in."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{binary}.cmd").write_text("@echo off\r\necho 0\r\n", encoding="utf-8")
    (folder / f"{binary}.ps1").write_text("Write-Output 0\n", encoding="utf-8")
    posix = folder / binary
    posix.write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    posix.chmod(0o755)
    return folder


@pytest.fixture
def start_path(tmp_path, monkeypatch):
    """A start-time PATH that holds no harness, with no override and no mise answer."""
    start = tmp_path / "start"
    start.mkdir()
    for row in ACP_BACKEND_LAUNCH.values():
        monkeypatch.delenv(row.bin_env_var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    # The shims are ``.cmd`` files: a Windows host whose PATHEXT lists only ``.EXE``
    # would not see them. POSIX lookup ignores PATHEXT.
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setattr(acp_client, "_mise_which", lambda _tool: None)
    monkeypatch.setattr(acp_client, "augmented_path", lambda _path: str(start))
    return start


@pytest.fixture
def npm_dir(tmp_path) -> Path:
    return tmp_path / "roaming" / "npm"


def _entries(searched: str) -> list[str]:
    return [os.path.normcase(e) for e in searched.split(os.pathsep)]


def test_the_npm_rows_are_the_ones_that_install_with_npm():
    """The rule is read from the install command, so each npm row is covered."""
    assert _NPM_ROWS
    for backend in _NPM_ROWS:
        assert ACP_BACKEND_LAUNCH[backend].install_command.startswith("npm i -g ")
    assert ACP_BACKEND_STRANDS in _NPM_ROWS
    assert ACP_BACKEND_GOOSE not in _NPM_ROWS


@pytest.mark.parametrize("backend", _NPM_ROWS)
def test_windows_finds_an_npm_install_the_start_path_lacks(
    backend, start_path, npm_dir, monkeypatch
):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _shims(npm_dir, ACP_BACKEND_LAUNCH[backend].binary)

    found, searched = _resolve_self_served_bin(backend)

    assert found is not None
    assert Path(found).resolve().parent == npm_dir.resolve()
    entries = _entries(searched)
    assert os.path.normcase(str(npm_dir)) in entries
    # Behind the PATH the gateway started with.
    assert entries.index(os.path.normcase(str(start_path))) < entries.index(
        os.path.normcase(str(npm_dir))
    )


def test_windows_a_binary_on_path_still_wins(start_path, npm_dir, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    binary = ACP_BACKEND_LAUNCH[ACP_BACKEND_STRANDS].binary
    _shims(npm_dir, binary)
    _shims(start_path, binary)

    found, _searched = _resolve_self_served_bin(ACP_BACKEND_STRANDS)

    assert found is not None
    assert Path(found).resolve().parent == start_path.resolve()


def test_windows_the_override_still_wins(start_path, npm_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    row = ACP_BACKEND_LAUNCH[ACP_BACKEND_STRANDS]
    _shims(npm_dir, row.binary)
    override = _shims(tmp_path / "elsewhere", row.binary) / row.binary
    monkeypatch.setenv(row.bin_env_var, str(override))
    monkeypatch.setattr(
        acp_client.platform_compat, "is_executable_file", lambda p: p == str(override)
    )

    found, _searched = _resolve_self_served_bin(ACP_BACKEND_STRANDS)

    assert found is not None
    assert Path(found).resolve() == override.resolve()


def test_windows_a_row_that_does_not_install_with_npm_is_unchanged(
    start_path, npm_dir, monkeypatch
):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _shims(npm_dir, ACP_BACKEND_LAUNCH[ACP_BACKEND_GOOSE].binary)

    found, searched = _resolve_self_served_bin(ACP_BACKEND_GOOSE)

    assert found is None
    assert os.path.normcase(str(npm_dir)) not in _entries(searched)


def test_posix_search_is_unchanged(start_path, npm_dir, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _shims(npm_dir, ACP_BACKEND_LAUNCH[ACP_BACKEND_STRANDS].binary)

    found, searched = _resolve_self_served_bin(ACP_BACKEND_STRANDS)

    assert found is None
    assert searched == str(start_path)


def test_windows_an_appdata_carrying_a_path_separator_adds_no_entry(
    start_path, tmp_path, monkeypatch
):
    """A root holding ``os.pathsep`` would put two PATH entries in one: it is dropped."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setenv("APPDATA", f"{tmp_path / 'roaming'}{os.pathsep}{tmp_path / 'evil'}")

    _found, searched = _resolve_self_served_bin(ACP_BACKEND_STRANDS)

    assert searched == str(start_path)
