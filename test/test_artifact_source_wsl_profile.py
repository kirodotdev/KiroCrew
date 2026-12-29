"""Under WSL a Windows profile is a home for the artifact copy-or-link rule.

``project_root_marker`` refuses a home as a project root, and a Windows profile
(``/mnt/c/Users/<user>``) ships markers (``.vscode``, ``.kiro``) that no home channel of
``_home_dirs`` names under WSL. Loose profile files, and the profile's Downloads and
Desktop, are copied as files in ``~`` are; a real project folder under the profile
still links.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from wsl_windows_profile_helpers import _path_gate_defaults  # noqa: F401 - autouse

from conftest import cap_project_root_walk
from kiro_crew import artifact_source, sandbox_probe, security
from kiro_crew.artifact_source import COPY, LINK, classify_source, is_verifiable_root
from kiro_crew.security import paths as security_paths
from kiro_crew.security.paths_resolver import PathResolutionStalled

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


@pytest.fixture
def profile(tmp_path: Path, monkeypatch) -> Path:
    """A marked Windows profile ``alice`` under a users folder; the host reads as WSL."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    users = tmp_path / "Users"
    alice = users / "alice"
    for folder in (".vscode", ".kiro", "Documents", "Downloads", "Desktop"):
        (alice / folder).mkdir(parents=True)
    for rel in ("notes.md", "Documents/n.md", "Downloads/r.md", "Desktop/t.md"):
        (alice / rel).write_text("x", encoding="utf-8")
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(users), raising=False)
    monkeypatch.setattr(security_paths, "_MOUNTINFO", str(tmp_path / "mountinfo"), raising=False)
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", 0.0, raising=False)
    security._home_targets_cache.clear()
    # tmp_path sits in the system temp dir, which is disposable: narrow it so the
    # fixture tree is ordinary, and let nothing above tmp_path be a project.
    _ordinary(tmp_path, monkeypatch)
    return alice


def _ordinary(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    scratch = tmp_path / "tmp"
    scratch.mkdir(exist_ok=True)
    monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(scratch))
    cap_project_root_walk(monkeypatch, tmp_path)


@pytest.mark.parametrize("rel", ["notes.md", "Documents/n.md", "Downloads/r.md", "Desktop/t.md"])
def test_a_loose_profile_file_is_copied(profile, rel) -> None:
    assert classify_source(str(profile / rel)) == (COPY, "")


def test_the_profile_is_not_a_verifiable_root(profile) -> None:
    assert is_verifiable_root(str(profile)) is False


def test_a_project_under_the_profile_still_links(profile) -> None:
    """A guard: main links it too."""
    project = profile / "src" / "app"
    (project / ".git").mkdir(parents=True)
    (project / "README.md").write_text("x", encoding="utf-8")
    verdict, root = classify_source(str(project / "README.md"))
    assert verdict == LINK
    assert os.path.realpath(root) == os.path.realpath(project)


def test_a_stalled_listing_proves_no_root(profile, monkeypatch) -> None:
    """A profile that could not be listed in time must not pass as a project root."""

    def stalled():
        raise PathResolutionStalled("/mnt/c/Users", "/mnt/c")

    monkeypatch.setattr(artifact_source, "_list_wsl_profiles", stalled)
    assert is_verifiable_root(str(profile)) is False
    assert classify_source(str(profile / "notes.md")) == (COPY, "")


def test_a_profile_moved_with_a_junction_is_a_home_at_its_target(profile, tmp_path) -> None:
    moved = tmp_path / "D" / "Profiles" / "bob"
    (moved / ".vscode").mkdir(parents=True)
    (moved / "notes.md").write_text("x", encoding="utf-8")
    (profile.parent / "bob").symlink_to(moved, target_is_directory=True)
    assert classify_source(str(profile.parent / "bob" / "notes.md")) == (COPY, "")
    assert is_verifiable_root(str(moved)) is False


def test_windows_own_all_users_link_adds_no_home_at_its_target(profile, tmp_path) -> None:
    """A guard: ``All Users`` points at ProgramData, no profile, so it is judged as on main."""
    program_data = tmp_path / "ProgramData"
    (program_data / "tool" / ".git").mkdir(parents=True)
    (program_data / "tool" / "README.md").write_text("x", encoding="utf-8")
    (program_data / ".git").mkdir()
    (profile.parent / "All Users").symlink_to(program_data, target_is_directory=True)
    assert is_verifiable_root(str(program_data)) is True


@pytest.mark.parametrize("rel", ["notes.md", "Downloads/r.md"])
def test_a_profile_spelled_in_another_case_is_still_a_home(tmp_path, monkeypatch, rel) -> None:
    """DrvFs is case-insensitive: ``/mnt/c/users/alice`` names the listed ``Users/alice``."""
    typed = tmp_path / "c" / "users" / "alice"
    for folder in (".vscode", "Downloads"):
        (typed / folder).mkdir(parents=True)
    (typed / rel).write_text("x", encoding="utf-8")
    listed = str(tmp_path / "c" / "Users" / "alice")
    monkeypatch.setattr(artifact_source, "_list_wsl_profiles", lambda: (listed,))
    _ordinary(tmp_path, monkeypatch)
    assert classify_source(str(typed / rel)) == (COPY, "")
    assert is_verifiable_root(str(typed)) is False


def test_a_marker_above_the_profile_does_not_link_a_loose_file(profile) -> None:
    """A drive root's marker stops at the profile: the loose file is copied."""
    (profile.parent.parent / ".editorconfig").write_text("", encoding="utf-8")
    assert classify_source(str(profile / "notes.md")) == (COPY, "")
