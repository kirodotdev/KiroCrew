"""The Windows harness mask in a case-sensitive folder holding ``Hooks`` and ``hooks``.

Windows can turn case sensitivity on per folder, and then two entries whose names
fold to one name are two entries. These tests pin that the configured hooks folder,
and a Kiro folder a project must not be, do not reach their case sibling: the sibling
is neither labelled read-only nor refused as a project. The keeper stand-in is
``test_sandbox_windows_mask``'s.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from test_sandbox_windows_mask import _keeper

from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def repo(monkeypatch, tmp_path):
    """``home/repo`` holding the distinct folders ``Hooks`` and ``hooks``, with names
    folded as Windows folds them. On Windows ``home/repo`` is made case-sensitive, so
    the file IDs Windows gives the two folders are what tells them apart; elsewhere a
    case-sensitive volume holds them, and only the folding is Windows'. A folder that
    still folds names is skipped."""
    repo = tmp_path / "home" / "repo"
    repo.mkdir(parents=True)
    fsutil = ""
    if sys.platform == "win32":
        made = subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(repo), "enable"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        fsutil = f" (fsutil exit {made.returncode}: {(made.stdout + made.stderr).strip()})"
    (repo / "Hooks").mkdir()
    if (repo / "hooks").exists():
        pytest.skip(f"this folder folds names, so it cannot hold Hooks and hooks apart{fsutil}")
    for name in ("Hooks", "hooks"):
        (repo / name / "lib").mkdir(parents=True, exist_ok=True)
        (repo / name / "guard.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(os.path, "normcase", str.lower)
    return repo


def test_a_project_at_the_hooks_folders_case_sibling_starts(repo, tmp_path) -> None:
    """Only ``Hooks`` is a folder Kiro loads from, so its sibling ``hooks`` is judged
    like any project, while ``Hooks``, a folder in it, and a name that folds to it but
    does not exist yet stay refused."""
    home, data = str(tmp_path / "home"), str(tmp_path / "data")
    rules = {"kiro_cli": [str(repo / "Hooks")]}
    for folder in (repo / "hooks", repo / "hooks" / "lib"):
        assert launcher.project_refusal(str(folder), home, data, **rules) == ""
    for folder in (repo / "Hooks", repo / "Hooks" / "lib", repo / "HOOKS"):
        assert "Kiro" in launcher.project_refusal(str(folder), home, data, **rules)


def _hooks_mask(monkeypatch, tmp_path, repo, project):
    real = os.path.realpath(str(repo / "Hooks"))
    return _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(project),
        write=[str(project)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )


@pytest.mark.parametrize("project", ["repo", "repo/hooks"])
def test_only_the_configured_hooks_folder_and_not_its_case_sibling_is_read_only(
    monkeypatch, tmp_path, repo, project
) -> None:
    """With ``Hooks`` the configured hooks folder, ``Hooks`` and what is in it keep Low
    out and ``hooks`` is writable, whether the project holds both or is ``hooks``, where
    no write folder holds ``Hooks``."""
    mask, written, _home = _hooks_mask(monkeypatch, tmp_path, repo, tmp_path / "home" / project)
    mask.apply(b"user")
    for name in ("Hooks", "Hooks/lib", "Hooks/guard.json"):
        assert written.wanted.get(f"home/repo/{name}") == launcher.EXPOSE
    for name in ("hooks", "hooks/lib", "hooks/guard.json"):
        assert written.wanted.get(f"home/repo/{name}") == launcher.WRITABLE
