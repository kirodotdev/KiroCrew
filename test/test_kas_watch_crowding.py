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


def test_a_total_below_the_limit_is_not_named(home, tmp_path) -> None:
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


def test_the_limit_is_per_process_so_directories_are_added_up(home, tmp_path) -> None:
    for name in ("prompts", "skills", "steering"):
        _fill(home / name, 2)
    found = crowding.crowded_directories(tmp_path / "work")
    assert {entry.path.name for entry in found} == {"prompts", "skills", "steering"}


def test_files_held_directly_in_the_directory_name_the_directory(home, tmp_path) -> None:
    _fill(home / "skills", 6)
    (found,) = crowding.crowded_directories(tmp_path / "work")
    assert found.heaviest == found.path == home / "skills"


def test_a_workspace_directory_is_scanned_too(home, tmp_path) -> None:
    work = tmp_path / "work"
    _fill(work / ".kiro" / "steering", 6)
    (found,) = crowding.crowded_directories(work)
    assert found.path == work / ".kiro" / "steering"


def test_the_kiro_home_read_as_the_workspace_is_counted_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / ".kiro"))
    monkeypatch.setattr(crowding, "CROWDED_FILE_COUNT", 5)
    _fill(tmp_path / ".kiro" / "prompts", 6)
    found = crowding.crowded_directories(tmp_path)
    assert [entry.path for entry in found] == [tmp_path / ".kiro" / "prompts"]
    assert found[0].files == 6


def test_a_directory_outside_the_watched_set_is_ignored(home, tmp_path) -> None:
    _fill(home / "sessions", 50)
    assert crowding.crowded_directories(tmp_path / "work") == []


def test_the_walk_stops_at_its_entry_cap_and_says_so(home, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(crowding, "SCAN_ENTRY_CAP", 8)
    _fill(home / "prompts" / "project", 40)
    (found,) = crowding.crowded_directories(tmp_path / "work")
    assert found.truncated
    assert found.files < 40
    assert "at least" in crowding.describe(found)


def test_directories_count_against_the_entry_cap(home, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(crowding, "SCAN_ENTRY_CAP", 20)
    for index in range(100):
        (home / "prompts" / f"d{index}").mkdir(parents=True)
    assert crowding.crowded_directories(tmp_path / "work") == []


def test_a_linked_watched_directory_is_not_entered(home, tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _fill(elsewhere, 10)
    try:
        (home / "skills").symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    assert crowding.crowded_directories(tmp_path / "work") == []


def test_the_start_failure_names_the_directory_and_keeps_the_restart_advice(home, tmp_path) -> None:
    _fill(home / "prompts" / "project", 6)
    crowded = crowding.crowded_directories(tmp_path / "work")
    hint = _spawn_ebadf_hint(EBADF, crowded)
    assert str(home / "prompts") in hint
    assert "node_modules" in hint
    assert "restart Kiro Crew" in hint


def test_a_crowded_agents_directory_keeps_the_restart_advice(home, tmp_path) -> None:
    _fill(home / "agents", 6)
    hint = _spawn_ebadf_hint(EBADF, crowding.crowded_directories(tmp_path / "work"))
    assert hint.startswith(". The agent engine watches every file in")
    assert "Restart Kiro Crew" in hint
    assert "moves and deletes nothing" not in hint


def test_the_hint_without_a_crowded_directory_is_the_restart_advice() -> None:
    assert _spawn_ebadf_hint(EBADF, []) == ". Restart Kiro Crew, then try again."
    assert _spawn_ebadf_hint(EBADF) == ". Restart Kiro Crew, then try again."


def test_the_hint_is_silent_for_any_other_failure() -> None:
    assert _spawn_ebadf_hint("kirocrew-core: failed (timeout)", []) == ""


@pytest.fixture
def kas_on_a_mac(monkeypatch):
    from kiro_crew.agent_sdk import kas_bundle

    monkeypatch.setattr(resources.sys, "platform", "darwin")
    monkeypatch.setattr(kas_bundle, "kas_selected_for_a_role", lambda: True)


def test_doctor_names_a_crowded_directory_and_counts_it_as_an_issue(
    home, kas_on_a_mac, tmp_path, monkeypatch, capsys
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    _fill(home / "prompts" / "project", 6)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    out = capsys.readouterr().out
    assert resources.render._safe_display(str(home / "prompts")).strip("'") in out
    assert issues == ["KAS-watched directories hold too many files"]


def test_doctor_escapes_a_name_a_workspace_chose(
    home, kas_on_a_mac, tmp_path, monkeypatch, capsys
) -> None:
    work = tmp_path / "work"
    hostile = work / ".kiro" / "steering" / "a\x1b]0;owned\x07b"
    try:
        _fill(hostile, 6)
    except OSError:
        pytest.skip("the file system refuses control characters in a name")
    monkeypatch.chdir(work)
    resources._doctor_kas_watched_dirs([])
    assert "\x1b" not in capsys.readouterr().out


def test_doctor_is_silent_when_nothing_is_crowded(
    home, kas_on_a_mac, tmp_path, monkeypatch, capsys
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    assert capsys.readouterr().out == ""
    assert issues == []


def test_doctor_does_not_run_off_macos(home, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(resources.sys, "platform", "linux")
    _fill(home / "prompts", 6)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    assert capsys.readouterr().out == ""
    assert issues == []


def test_doctor_does_not_run_when_no_role_selects_kas(home, tmp_path, monkeypatch, capsys) -> None:
    from kiro_crew.agent_sdk import kas_bundle

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(resources.sys, "platform", "darwin")
    monkeypatch.setattr(kas_bundle, "kas_selected_for_a_role", lambda: False)
    _fill(home / "prompts", 6)
    issues: list[str] = []
    resources._doctor_kas_watched_dirs(issues)
    assert capsys.readouterr().out == ""
    assert issues == []
