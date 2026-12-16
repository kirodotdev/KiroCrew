"""A Windows backslash path to a shell carries its ``-c`` script to the floors.

The POSIX tokenizer drops each unquoted backslash, so ``C:\\Git\\bin\\bash.exe`` read as
``C:Gitbinbash.exe``: no shell, so no script for the push, mint and kill floors to judge.
The shared payload walk also reads each command's first word with those backslashes as
``/``, so the script is judged as it is under plain ``bash -c``. Text is only judged here;
nothing runs.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import denied_rules, is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CLI = "kiro" + "crew"
_PUSH = "git push origin main"
_MINT = f"{_CLI} token"
_KILL = f"pkill -f {_CLI}"

_WRAPPERS = [
    'C:\\Git\\bin\\bash.exe -c "{inner}"',
    'C:\\Git\\bin\\sh.exe -c "{inner}"',
    '"C:\\Git\\bin\\bash.exe" -c "{inner}"',
    '.\\bash.exe -c "{inner}"',
    'echo ok; C:\\Git\\bin\\bash.exe -c "{inner}"',
]
# The spellings refused before the walk read the path keep their refusal.
_REFUSED_BEFORE = ["{inner}", 'bash -c "{inner}"', 'C:/Git/bin/bash.exe -c "{inner}"']


def _first_line(cmd: str) -> "str | None":
    reason = is_denied(cmd)
    if reason is None:
        return None
    return reason.splitlines()[0].removeprefix(security.DENY_REASON_PREFIX)


@pytest.mark.parametrize("shape", _WRAPPERS + _REFUSED_BEFORE)
def test_a_protected_push_a_backslash_shell_path_runs_is_refused(shape):
    assert _first_line(shape.format(inner=_PUSH)) == "git-publish-push-protected-branch-name"


@pytest.mark.parametrize("shape", _WRAPPERS + _REFUSED_BEFORE)
@pytest.mark.parametrize(
    ("inner", "rule_id"),
    [(_MINT, "credential-exfil-kirocrew-token"), (_KILL, "self-protection-kill")],
)
def test_a_mint_or_self_kill_a_backslash_shell_path_runs_is_refused(shape, inner, rule_id):
    pattern = denied_rules._SELF_PROTECTION_FLOOR_BY_ID[rule_id]
    assert _first_line(shape.format(inner=inner)) == pattern


@pytest.mark.parametrize(
    "cmd",
    [
        'C:\\Git\\bin\\bash.exe -c "git push origin feature-x"',
        'C:\\Git\\bin\\bash.exe -c "echo hi"',
        # An argument is a file name, not a program path: only the word where a
        # command starts gets the path reading.
        'echo C:\\Git\\bin\\bash.exe -c "git status"',
    ],
)
def test_a_backslash_shell_path_running_nothing_refused_is_allowed(cmd):
    assert is_denied(cmd) is None
