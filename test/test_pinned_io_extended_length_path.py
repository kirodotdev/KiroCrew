"""The file viewer reaches a Windows path past ``MAX_PATH`` by its ``\\\\?\\`` spelling.

A Bot worktree sits deep enough that git checks out files whose full path passes
260 characters. With ``LongPathsEnabled`` at 0 an ordinary Win32 call reports such
a file as absent, so the panel showed it as missing. ``_extended_length_path``
gives the open its extended-length spelling. ``os.name`` is patched so the Windows
branch runs on every CI host; the helper reads paths with ``ntpath`` itself.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew.dashboard.file_api import pinned_io

_LONG = "C:\\Users\\me\\.kiro\\crew\\worktrees\\" + "deep\\" * 50 + "file.txt"


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "nt")


def test_a_path_past_max_path_gets_the_extended_prefix(windows: None) -> None:
    assert len(_LONG) >= 260
    assert pinned_io._extended_length_path(_LONG) == "\\\\?\\" + _LONG


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\me\\notes.md",  # short: keeps the plain spelling
        "\\\\host\\share\\" + "deep\\" * 50 + "f.txt",  # UNC: the prefix needs \\?\UNC\
        "\\\\?\\" + _LONG,  # already extended
    ],
)
def test_other_windows_paths_are_unchanged(windows: None, path: str) -> None:
    assert pinned_io._extended_length_path(path) == path


def test_posix_paths_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "posix")
    long_posix = "/home/me/" + "deep/" * 60 + "file.txt"
    assert pinned_io._extended_length_path(long_posix) == long_posix
