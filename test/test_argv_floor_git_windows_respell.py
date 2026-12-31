"""On Windows the git publish floor refuses a push word cmd or PowerShell rewrites.

cmd drops a ``^`` before git runs, and PowerShell drops a ``<# #>`` block comment, so
``git push origin ma^in`` pushes ``main`` there while no word the floor reads spells it.
Such a word is judged as the shell runs it. A ``^`` on the source side, a cmd ``%X%`` (not
read: its value is not known) and ordinary feature branches keep working.
Text is only judged here; nothing runs.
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


_RESPELLED = [
    "git push origin ma^in",
    "git push origin main^",
    "git push origin ^main",
    "git push origin HEAD:ma^in",
    "git push origin main<#x#>",
    "git push origin ma<#x#>in",
    "git push origin m<#c#>ain",
    "git push origin HEAD:ma<#c#>in",
    "git push origin refs/heads/ma<#c#>in",
    # A comment holding a blank or a newline spans words the floor reads apart.
    "git push origin ma<#x #>in",
    "git push origin ma<# #>in",
    "git push origin ma<# a b c #>in",
    "git push origin m<#\n#>ain",
    "git push origin HEAD:ma<# x #>in",
    "cmd /c git push origin ma^in",
    # A ``://`` in the source side does not hide the destination's caret.
    "git push origin :/x://y:ma^in",
]


@pytest.mark.parametrize("cmd", _RESPELLED)
def test_on_windows_a_respelled_protected_push_is_refused(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _refused_by(cmd) is not None


@pytest.mark.parametrize("windows", [False, True])
def test_the_plain_protected_push_keeps_its_refusal(windows, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _refused_by("git push origin main") == "git-publish-push-protected-branch-name"


_LEGIT = [
    "git push origin feat/x",
    "git push -u origin feature-x",
    "git push origin HEAD^:feat/x",
    "git push origin HEAD~1:feat/x",
    "git push origin feat/100%-done",
    "git push origin fix-50%-to-75%",
    "git push origin release-v1.2",
    "git push --force-with-lease origin feat/x",
    "git push origin feat/x:feat/x",
    "git push origin v1.0.0",
    # A remote URL's percent-encoding is not a cmd expansion.
    "git push https://example.com/r%E2%80%93x.git feat/x",
    "git push https://example.com/a%20b/r.git feat/x",
    # A PowerShell block comment in a feature branch word: read as ``feat/x``.
    "git push origin feat/x<#note#>",
    "git push origin feat/x <#note#>",
    "git push origin HEAD:feat/<#c#>x",
    # A cmd variable is not read (its value is not known): main's verdict.
    "git push origin HEAD:users/%USERNAME%/wip",
    "git push origin feat/%ISSUE_ID%-fix",
    "git push origin %BRANCH_NAME%",
    "git push origin HEAD:%BRANCH_NAME%",
    # A cmd caret continuation before the refspec: the line ends in a lone ``^``.
    "git push origin ^\nHEAD:refs/heads/feat/example",
    "git push origin ^\r\nfeat/x",
]


@pytest.mark.parametrize("cmd", _LEGIT)
@pytest.mark.parametrize("windows", [False, True])
def test_a_feature_push_stays_allowed(cmd, windows, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _refused_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # An option's value is not a refspec: the caret changes only the title.
        "git push -o merge_request.title=x^2 origin feat/x",
        "git push --push-option ci.note=50%X% origin feat/x",
    ],
)
def test_on_windows_an_option_value_is_not_read_as_a_refspec(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _refused_by(cmd) is None


def test_a_push_only_a_posix_guest_runs_reads_the_word_as_written(_floor_monkeypatch):
    """A placed workspace's ``sh`` hands git ``ma^in`` as written."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    cmd = "git push origin ma^in"
    assert _refused_by(cmd) is not None
    assert is_denied(cmd, posix_shell=True, posix_shell_only=True) is None


def test_an_unplaced_call_this_host_may_run_keeps_the_windows_reading(_floor_monkeypatch):
    """``posix_shell`` alone marks a call the gateway may still run itself."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert is_denied("git push origin ma^in", posix_shell=True) is not None


@pytest.mark.parametrize("cmd", ["git push origin ma%X%in", "git push origin feat^x"])
def test_off_windows_the_word_is_read_as_written(cmd, _floor_monkeypatch):
    """A POSIX shell hands git the word as written, which names no protected branch."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
    assert _refused_by(cmd) is None
