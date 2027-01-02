"""On macOS every protected row meets a request spelled in another Unicode form.

APFS and HFS+ open a name in any canonically equivalent spelling, so the file-tool gate
compares both sides in one form there. Each row builder is checked with a folder name
that mixes the composed and decomposed forms, asked in the reverse mixture, and with a
name whose combining marks are written out of canonical order.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew.security import (
    is_sensitive_path,
    is_sensitive_write_path,
    path_contains_sensitive,
    paths_targets,
)

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_SPELLINGS = [
    # Each name mixes the forms, so neither is wholly composed or decomposed.
    pytest.param("Caf\u00e9Noe\u0308l", "Cafe\u0301No\u00ebl", id="mixed-forms"),
    # U+0345 folds to U+03B9, which sorts differently from the mark it folds from.
    pytest.param("a\u0345\u0301", "a\u0301\u0345", id="marks-out-of-order"),
]


@pytest.fixture
def as_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """The macOS comparison: forced off macOS, the real switch on it."""
    if sys.platform != "darwin":
        monkeypatch.setattr(paths_targets, "_NAMES_OPEN_IN_EITHER_UNICODE_FORM", True)
    security._home_targets_cache.clear()
    yield
    security._home_targets_cache.clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="the real macOS switch")
def test_macos_compares_names_in_one_unicode_form() -> None:
    assert paths_targets._NAMES_OPEN_IN_EITHER_UNICODE_FORM


@_POSIX_ONLY
@pytest.mark.parametrize(("folder_name", "asked_name"), _SPELLINGS)
def test_the_home_rows_meet_a_request_in_another_unicode_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    as_on_macos: None,
    folder_name: str,
    asked_name: str,
) -> None:
    (tmp_path / folder_name / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / folder_name))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    asked = tmp_path / asked_name

    assert is_sensitive_path(str(asked / ".ssh" / "id_rsa"))
    assert is_sensitive_write_path(str(asked / ".ssh" / "id_rsa"))
    assert path_contains_sensitive(str(asked))
    assert is_sensitive_write_path(str(asked / ".kiro" / "crew" / "anything.tmp"))


@_POSIX_ONLY
@pytest.mark.parametrize(("folder_name", "asked_name"), _SPELLINGS)
def test_the_machine_token_meets_a_request_in_another_unicode_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    as_on_macos: None,
    folder_name: str,
    asked_name: str,
) -> None:
    from kiro_crew.agent_sdk import kas_machine

    (tmp_path / folder_name).mkdir()
    token = tmp_path / folder_name / "machine-token"
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(token))
    asked = str(tmp_path / asked_name / "machine-token")

    assert is_sensitive_path(asked)
    assert is_sensitive_write_path(asked)
    assert path_contains_sensitive(str(tmp_path / asked_name))


@_POSIX_ONLY
@pytest.mark.parametrize(("folder_name", "asked_name"), _SPELLINGS)
def test_the_install_tree_meets_a_write_in_another_unicode_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    as_on_macos: None,
    folder_name: str,
    asked_name: str,
) -> None:
    from kiro_crew import sandbox

    root = tmp_path / folder_name / "site-packages" / "kiro_crew"
    root.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    monkeypatch.setattr(sandbox, "_resolved_install_root_targets", lambda: [str(root)])

    asked = tmp_path / asked_name / "site-packages" / "kiro_crew" / "server.py"
    assert is_sensitive_write_path(str(asked))


@_POSIX_ONLY
@pytest.mark.parametrize(("folder_name", "asked_name"), _SPELLINGS)
def test_the_gateway_git_files_meet_a_write_in_another_unicode_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    as_on_macos: None,
    folder_name: str,
    asked_name: str,
) -> None:
    from kiro_crew import sandbox_git_control

    checkout = tmp_path / folder_name / "repo"
    (checkout / ".git" / "hooks").mkdir(parents=True)
    pairs = [(str(checkout), str(checkout / ".git"))]
    monkeypatch.setattr(sandbox_git_control, "_gateway_git_dirs", lambda: pairs)

    asked = tmp_path / asked_name / "repo" / ".git" / "hooks" / "pre-commit"
    assert sandbox_git_control.git_control_write(str(asked))
    assert is_sensitive_write_path(str(asked))


@_POSIX_ONLY
@pytest.mark.skipif(sys.platform == "darwin", reason="macOS opens either form")
def test_off_macos_a_name_in_another_unicode_form_is_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import kas_machine

    (tmp_path / "Caf\u00e9").mkdir()
    token = tmp_path / "Caf\u00e9" / "machine-token"
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(token))

    assert is_sensitive_path(str(token))
    assert not is_sensitive_path(os.path.join(tmp_path, "Cafe\u0301", "machine-token"))
