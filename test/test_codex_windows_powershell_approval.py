"""Codex's approval on Windows names the PowerShell that runs the script.

codex-acp on Windows asks to approve the PowerShell command line it starts for a
script, while its tool call carries the script itself. These tests pin that the
cached call still matches that approval and that a reused id stays refused.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp._dispatch_parts import permission_requests

_SCRIPT = "git status; Get-Content 'a b.txt'"
_WRAPPED = (
    '"C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" '
    f'-Command "{_SCRIPT}"'
)


def test_the_measured_windows_approval_is_the_cached_call() -> None:
    """Frames from codex-acp 2.12.1 on Windows: the tool_call carries the script, the
    approval the PowerShell command line codex starts for it."""
    cached = {"command": _SCRIPT, "cwd": "C:\\proj"}
    own = {"command": _WRAPPED, "cwd": "C:\\proj"}
    assert not permission_requests._args_name_another_call(own, cached)


@pytest.mark.parametrize(
    "command",
    [
        _WRAPPED.replace("git status", "git push"),
        _WRAPPED.replace("powershell.exe", "other.exe"),
        _WRAPPED.replace("-Command", "-EncodedCommand"),
        _WRAPPED.replace("-Command", "-File x -Command"),
        f"{_WRAPPED} ; del x",
        f'cmd /c "{_SCRIPT}"',
    ],
    ids=["other-script", "other-shell", "other-flag", "extra-flag", "trailing-words", "cmd"],
)
def test_a_reused_id_is_still_refused_under_the_powershell_spelling(command) -> None:
    cached = {"command": _SCRIPT}
    assert permission_requests._args_name_another_call({"command": command}, cached)


def test_the_profile_flags_codex_may_add_are_accepted() -> None:
    command = f'pwsh -NoLogo -NoProfile -Command "{_SCRIPT}"'
    assert permission_requests._is_cached_command(command, _SCRIPT)
    # The spelling every platform already accepted: the script as one quoted word.
    assert permission_requests._is_cached_command("'git status'", "git status")
