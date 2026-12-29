"""On Windows a governance ``commands`` deny reads the spellings Windows runs as one program.

cmd.exe, CreateProcess and PowerShell find a program without regard to letter case and
accept its ``.exe`` suffix, so ``GIT push`` and ``git.exe push`` run ``git push``. A deny
pattern is matched against those readings too (``spec_denied_gate.deny_readings``). On
POSIX they are other files, and the command is matched as written.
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
        r"C:\Git\cmd\Git.EXE push origin",
        # The line a ``cmd /c`` runs is read the same way.
        'cmd /c "Git.EXE push origin"',
    ],
)
def test_on_windows_a_case_or_suffix_spelling_is_denied(monkeypatch, command) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not _decision(command).permitted


@pytest.mark.parametrize("command", ["git push origin main", "git status", "GIT status"])
def test_on_windows_the_as_written_verdicts_hold(monkeypatch, command) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _decision(command).permitted is ("push" not in command)


def test_on_windows_a_quoted_path_that_may_only_be_printed_is_not_denied(monkeypatch) -> None:
    """A guard: the doubtful program-path reading denies nothing, as on main."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _decision('"C:\\Program Files\\Git\\cmd\\git.exe"', "git*").permitted


def test_posix_matches_the_command_as_written(monkeypatch) -> None:
    """A guard: on POSIX ``GIT`` is another program, as on main."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _decision("GIT push origin main").permitted
    assert not _decision("git push origin main").permitted
