"""On Windows the subcommand floors also read a command with its continued lines joined.

cmd joins a line that ends in ``^`` to the next line and PowerShell one that ends in a
blank and a backtick, so ``kirocrew ^`` with ``stop`` on the next line runs ``kirocrew stop``
there. On Windows these floors also judge each reading with those lines joined; elsewhere
they read the command as written.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _refused_by(cmd: str) -> "str | None":
    reason = is_denied(cmd)
    if reason is None:
        return None
    return reason.splitlines()[0].removeprefix(security.DENY_REASON_PREFIX)


_CONTINUED = [
    ("kirocrew ^\nstop", "self-protection-stop"),
    ("kirocrew `\nstop", "self-protection-stop"),
    ("kirocrew ^\r\nrestart", "self-protection-restart"),
    ("kirocrew `\r\nupdate", "self-protection-update"),
    ("kiro^\ncrew stop", "self-protection-stop"),
    ("kirocrew `\n  gateway `\n  restart", "self-protection-gateway-restart"),
    ("kirocrew cron `\nremove job-1", "self-protection-cron-remove"),
    (".\\kirocrew.exe ^\nrestart", "self-protection-restart"),
]


@pytest.mark.parametrize(("cmd", "rule_id"), _CONTINUED)
def test_on_windows_a_continued_subcommand_is_refused(cmd, rule_id, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _refused_by(cmd) == rule_id


@pytest.mark.parametrize("windows", [False, True])
def test_the_plain_subcommand_stays_refused(windows, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _refused_by("kirocrew stop") == "self-protection-stop"


@pytest.mark.parametrize(
    ("windows", "cmd"),
    [
        (False, "kirocrew ^\nstop"),
        (False, "kirocrew ^\r\nrestart"),
        (True, "kirocrew status ^\n--json"),
        (True, "kirocrew status `\n  --json"),
        (True, "kiro`\ncrew stop"),
        # A backtick right after a word escapes the next character (LF, or CRLF's CR) into it.
        (True, "kirocrew`\nstop"),
        (True, "kirocrew`\r\nrestart"),
        (True, "kirocrew ^^\nstop"),
        (True, "python - <<'PY'\nx = (1 ^\n     2)\nprint('done')\nPY"),
        (True, "echo kirocrew ^\nstop"),
        (True, "Get-ChildItem `\n  -Recurse"),
        (True, "git commit -F - <<'EOF'\nfix: the `kirocrew`\nrestart path\nEOF"),
        (True, "git commit -m \"$(cat <<'EOF'\nfix: the `kirocrew`\nrestart path\nEOF\n)\""),
        (True, "gh pr create --body-file - <<'EOF'\nThe `kirocrew`\nstop now waits.\nEOF"),
    ],
)
def test_a_command_that_runs_no_refused_subcommand_stays_allowed(windows, cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _refused_by(cmd) is None


def test_a_command_only_a_remote_workspace_runs_is_read_as_written(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert is_denied("kirocrew ^\nstop", posix_shell=True, posix_shell_only=True) is None
    reason = is_denied("kirocrew ^\nstop", posix_shell=True)
    assert reason is not None and "self-protection-stop" in reason.splitlines()[0]
