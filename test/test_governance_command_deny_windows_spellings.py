"""On Windows a governance ``commands`` deny reads the spellings Windows runs as one program.

cmd.exe, CreateProcess and PowerShell find a program without regard to letter case and
accept its ``.exe`` suffix, so ``GIT push`` and ``git.exe push`` run ``git push``. A deny
pattern is matched against that reading of a bare program word too. On POSIX they are
other files, and the command is matched as written.
"""

from __future__ import annotations

import pytest
from governance_policy_helpers import _policy_body

from kiro_crew import platform_compat
from kiro_crew.platform.governance import gate_decision, parse_policy


def _decision(command: str, pattern: str = "git push*"):
    ceiling = parse_policy(_policy_body(commands={"mode": "deny", "deny": [pattern]}))
    return gate_decision(ceiling, None, f"Running: {command}")


@pytest.mark.parametrize(
    "command",
    [
        "GIT push origin main",
        "git.exe push origin main",
        "Git.Cmd push origin",
    ],
)
def test_on_windows_a_case_or_suffix_spelling_is_denied(monkeypatch, command) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not _decision(command).permitted


@pytest.mark.parametrize("command", ["git push origin main", "git status", "GIT status"])
def test_on_windows_the_as_written_verdicts_hold(monkeypatch, command) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _decision(command).permitted is ("push" not in command)


@pytest.mark.parametrize(
    ("command", "pattern"),
    [
        ('"C:\\Program Files\\Git\\cmd\\git.exe"', "git*"),
        ("Get-Item\tC:\\Tools\\git.exe", "git*"),
        ("./scripts/install --help", "install *"),
        ("echo GIT push", "git push*"),
        ("GITHUB_TOKEN=X make", "git*"),
        ("Grep", "grep*"),
    ],
)
def test_on_windows_a_path_or_data_word_is_not_read_as_a_program(
    monkeypatch, command, pattern
) -> None:
    """A guard: only a bare program word is folded, so these keep main's verdict."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _decision(command, pattern).permitted


def test_posix_matches_the_command_as_written(monkeypatch) -> None:
    """A guard: on POSIX ``GIT`` is another program, as on main."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _decision("GIT push origin main").permitted
    assert not _decision("git push origin main").permitted
