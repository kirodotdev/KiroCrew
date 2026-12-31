"""On Windows a workspace root created outside the profile gets an access list of its own.

A folder outside the profile inherits its parent's access list, which on a secondary
NTFS drive lets every other local account write it. The root is the folder the session
folders and the outbox inherit from, so a root Kiro Crew creates there is made by
``mkdir_with_user_entry``, which sets the list in the create call. The Windows call is
stubbed: this runs on every host.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import cli_setup, platform_compat
from kiro_crew.config import loader


@pytest.fixture
def created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Act as Windows with a profile at ``tmp_path/profile``; record each root given its own list."""
    calls: list[Path] = []

    def mkdir_with_user_entry(path: Path) -> None:
        os.mkdir(path)
        calls.append(Path(path))

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "mkdir_with_user_entry", mkdir_with_user_entry)
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("HOME", str(profile))
    monkeypatch.setenv("USERPROFILE", str(profile))
    return calls


@pytest.mark.parametrize(
    ("case", "own_list"),
    [
        ("a new root outside the profile", True),
        ("a new root kirocrew setup saves", True),
        ("an existing root outside the profile", False),
        ("a new root under the profile", False),
        ("a new root on POSIX", False),
    ],
)
def test_only_a_new_windows_root_outside_the_profile_gets_its_own_list(
    case: str,
    own_list: bool,
    created: list[Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_POSIX", case == "a new root on POSIX")
    root = tmp_path / "drive" / "kirocrew-workspace"
    if case == "an existing root outside the profile":
        root.mkdir(parents=True)
    elif case == "a new root under the profile":
        root = tmp_path / "profile" / "workplace" / "kirocrew-workspace"

    if case == "a new root kirocrew setup saves":
        saved = tmp_path / "workspace_dir"
        monkeypatch.setattr(cli_setup, "_workspace_dir_file", lambda: saved)
        monkeypatch.setattr(cli_setup, "dashboard_chat_folder_lines", lambda: [])
        monkeypatch.setattr("builtins.input", lambda _prompt="": str(root))
        cli_setup._setup_workspace_dir()
        assert saved.read_text(encoding="utf-8") == f"{root}\n"
    else:
        loader._resolve_workspace_root(root)

    assert root.is_dir()
    assert created == ([root] if own_list else [])


def test_a_file_at_the_root_name_is_still_named_as_the_blocker(
    created: list[Path], tmp_path: Path
) -> None:
    root = tmp_path / "drive" / "kirocrew-workspace"
    root.parent.mkdir()
    root.write_text("", encoding="utf-8")

    with pytest.raises(NotADirectoryError) as raised:
        loader._resolve_workspace_root(root)

    assert raised.value.filename == str(root)
    assert created == []


def test_a_setup_answer_with_a_null_character_creates_and_saves_nothing(
    created: list[Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Windows create call would stop at the NUL and make ``kirocrew`` instead.
    answer = str(tmp_path / "drive" / "kirocrew\x00workspace")
    saved = tmp_path / "workspace_dir"
    monkeypatch.setattr(cli_setup, "_workspace_dir_file", lambda: saved)
    monkeypatch.setattr(cli_setup, "dashboard_chat_folder_lines", lambda: [])
    monkeypatch.setattr(cli_setup, "_stdio_is_interactive", lambda: False)  # one answer, no re-ask
    monkeypatch.setattr("builtins.input", lambda _prompt="": answer)

    cli_setup._setup_workspace_dir()

    assert not saved.exists()
    assert created == []
    assert not (tmp_path / "drive").exists()
