"""The self-protection subcommand floors read a Windows backslash path to the CLI as the CLI.

On Windows PowerShell runs the line, and a backslash there separates path components
instead of escaping the next character. These floors read the line a second time with
those backslashes as ``/``, and refuse when either reading refuses.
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


@pytest.mark.parametrize(
    ("cmd", "rule_id"),
    [
        (r"D:\tools\kirocrew.exe restart", "self-protection-restart"),
        (r".\kirocrew.exe restart", "self-protection-restart"),
        (r"D:\tools\kirocrew.exe update", "self-protection-update"),
        (r".\kirocrew.exe update", "self-protection-update"),
        (r"cd D:\work; .\kirocrew.exe gateway restart", "self-protection-gateway-restart"),
        (r"D:\tools\kirocrew.exe stop", "self-protection-stop"),
        (r"D:\tools\kirocrew.exe cron remove job-1", "self-protection-cron-remove"),
        (r"D:\x\kirocrew-bin\kirocrew.cmd restart", "self-protection-restart"),
        # A quoted backslash path keeps its backslashes, which the program basename
        # splits on only on Windows; the path reading refuses it on every platform.
        (r'"D:\tools\kirocrew.exe" restart', "self-protection-restart"),
        (r'& "D:\tools\kirocrew.exe" restart', "self-protection-restart"),
        # The spellings refused without the path reading keep their rule.
        ("kirocrew restart", "self-protection-restart"),
        ("kirocrew update", "self-protection-update"),
        ("D:/tools/kirocrew.exe restart", "self-protection-restart"),
        # A line refused as written keeps the rule that refused it.
        (r"kirocrew stop; D:\tools\kirocrew.exe restart", "self-protection-stop"),
    ],
)
def test_a_windows_path_to_the_cli_is_refused_like_the_bare_name(cmd, rule_id):
    assert _refused_by(cmd) == rule_id


@pytest.mark.parametrize(
    "cmd",
    [
        r"D:\tools\kirocrew.exe status",
        r"D:\tools\kirocrew-helper.exe restart",
        # An argument is a file name, not a program path: only the word where a
        # command starts gets the path reading.
        r"git add tools\kirocrew.exe",
        r"echo D:\tools\kirocrew.exe restart",
        r"type D:\docs\notes.txt",
    ],
)
def test_a_windows_path_that_runs_no_protected_verb_is_allowed(cmd):
    assert is_denied(cmd) is None
