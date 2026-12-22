"""The KAS-watched directories that hold too many files to spawn from.

The engine keeps one descriptor per watched file, so a directory with enough files
makes every ``spawn`` fail with ``EBADF``. These tests shrink the threshold so no test
has to create thousands of files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.acp import kas_watch_crowding as crowding
from kiro_crew.acp.session_handle_mcp import _spawn_ebadf_hint
from kiro_crew.doctor_checks import resources

EBADF = "kirocrew-core: failed (spawn EBADF)"


def _fill(directory: Path, count: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        (directory / f"f{index}.md").write_text("x", encoding="utf-8")


@pytest.fixture
def home(tmp_path, monkeypatch):
    kiro = tmp_path / "kiro"
    kiro.mkdir()
    monkeypatch.setenv("KIRO_HOME", str(kiro))
    monkeypatch.setattr(crowding, "CROWDED_FILE_COUNT", 5)
    return kiro


def test_a_directory_below_the_limit_is_not_named(home, tmp_path) -> None:
    _fill(home / "prompts" / "project", 4)
    assert crowding.crowded_directories(tmp_path / "work") == []


def test_the_crowded_directory_and_its_heaviest_child_are_named(home, tmp_path) -> None:
    _fill(home / "prompts" / "project" / "node_modules", 6)
    _fill(home / "prompts" / "project" / "src", 2)
    (found,) = crowding.crowded_directories(tmp_path / "work")
    assert found.path == home / "prompts"
    assert found.files == 8
    assert found.heaviest == home / "prompts" / "project"
    assert str(home / "prompts") in crowding.describe(found)
    assert str(found.heaviest) in crowding.describe(found)


def test_files_held_directly_in_the_directory_name_the_directory(home, tmp_path) -> None:
    _fill(home / "skills", 6)
    (found,) = crowding.crowded_directories(tmp_path / "work")
    assert found.heaviest == found.path == home / "skills"


def test_a_workspace_directory_is_scanned_too(home, tmp_path) -> None:
    work = tmp_path / "work"
    _fill(work / ".kiro" / "steering", 6)
    (found,) = crowding.crowded_directories(work)
    assert found.path == work / ".kiro" / "steering"


def test_a_directory_outside_the_watched_set_is_ignored(home, tmp_path) -> None:
    _fill(home / "sessions", 50)
    assert crowding.crowded_directories(tmp_path / "work") == []


def test_the_walk_stops_at_its_entry_cap(home, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(crowding, "SCAN_ENTRY_CAP", 8)
    _fill(home / "prompts" / "project", 40)
    (found,) = crowding.crowded_directories(tmp_path / "work")
    assert found.files < 40


def test_the_start_failure_names_the_directory_and_keeps_the_restart_advice(home, tmp_path) -> None:
    _fill(home / "prompts" / "project", 6)
    crowded = crowding.crowded_directories(tmp_path / "work")
    hint = _spawn_ebadf_hint(EBADF, crowded)
    assert str(home / "prompts") in hint
    assert "node_modules" in hint
    assert "restart Kiro Crew" in hint


def test_the_hint_without_a_crowded_directory_is_the_restart_advice() -> None:
    assert _spawn_ebadf_hint(EBADF, []) == ". Restart Kiro Crew, then try again."
    assert _spawn_ebadf_hint(EBADF) == ". Restart Kiro Crew, then try again."


def test_the_hint_is_silent_for_any_other_failure() -> None:
    assert _spawn_ebadf_hint("kirocrew-core: failed (timeout)", []) == ""


def test_doctor_names_a_crowded_directory_and_counts_it_as_an_issue(
    home, tmp_path, monkeypatch, capsys
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    _fill(home / "prompts" / "project", 6)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    out = capsys.readouterr().out
    assert str(home / "prompts") in out
    assert issues == ["KAS-watched directory holds too many files"]


def test_doctor_is_silent_when_nothing_is_crowded(home, tmp_path, monkeypatch, capsys) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    assert capsys.readouterr().out == ""
    assert issues == []
