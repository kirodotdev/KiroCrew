"""The folder a session joining a shared process needs (``acp.joined_session_folder``).

Only a missing folder whose parent is the workspace root is made; any other folder is
left as it is, and an unreadable root makes nothing and raises nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.acp.joined_session_folder import (
    _ensure_joined_session_folder,
    _may_be_crew_folder,
)
from kiro_crew.config import loader_locations


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(loader_locations, "workspace_root", lambda create=True: workspace)
    return workspace


def _unreadable_root(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(create: bool = True) -> Path:
        raise OSError("no workspace root")

    monkeypatch.setattr(loader_locations, "workspace_root", refuse)


def test_a_child_of_the_workspace_root_may_be_a_crew_folder(root: Path) -> None:
    assert _may_be_crew_folder(root / "cron_job") is True
    assert _may_be_crew_folder(str(root / "cron_job")) is True


def test_a_folder_elsewhere_or_deeper_is_not_a_crew_folder(root: Path, tmp_path: Path) -> None:
    assert _may_be_crew_folder(tmp_path / "elsewhere") is False
    assert _may_be_crew_folder(root / "cron_job" / "nested") is False


def test_an_unreadable_root_makes_no_crew_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    _unreadable_root(monkeypatch)
    assert _may_be_crew_folder("/any/where") is False


def test_a_missing_folder_under_the_workspace_root_is_made(root: Path) -> None:
    folder = root / "cron_job"
    _ensure_joined_session_folder(folder)
    assert folder.is_dir()


def test_a_missing_folder_elsewhere_is_left_missing(root: Path, tmp_path: Path) -> None:
    folder = tmp_path / "persons-own" / "project"
    _ensure_joined_session_folder(folder)
    assert not folder.exists()


def test_a_folder_that_exists_is_left_as_it_is(root: Path) -> None:
    folder = root / "cron_job"
    folder.mkdir()
    (folder / "kept.txt").write_text("kept", encoding="utf-8")
    _ensure_joined_session_folder(str(folder))
    assert (folder / "kept.txt").read_text(encoding="utf-8") == "kept"


def test_an_unreadable_root_makes_nothing_and_raises_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unreadable_root(monkeypatch)
    folder = tmp_path / "cron_job"
    _ensure_joined_session_folder(folder)
    assert not folder.exists()
