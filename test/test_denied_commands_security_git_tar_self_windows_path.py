"""On Windows the git/tar self floor reads a backslash path to ``git.exe`` as that program.

PowerShell reads a backslash in a program path as a path separator, while the POSIX
tokenizer drops each unquoted one. On Windows the floor judges the line once more with
those backslashes read as ``/``, as the ssh floor does; POSIX keeps its verdicts.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-git-tar-self"


@pytest.fixture(autouse=True)
def _remote_names_are_not_self(_floor_monkeypatch):
    # Steady state with no DNS: the own-host set is resolved, the address table has
    # published, and a name the textual layers cannot place is not this host.
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", frozenset())
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.mark.parametrize(
    "cmd",
    [
        r"C:\Git\cmd\git.exe clone ssh://localhost/x",
        r".\git.exe clone ssh://localhost/x",
        r"C:\Git\cmd\git.exe fetch localhost:repo",
        # A glob or a quote splice in the program word is read as git, as elsewhere.
        r"C:\Tools\g?t.exe clone ssh://localhost/x",
        r"C:\Tools\gi''t.exe clone ssh://localhost/x",
    ],
)
def test_on_windows_a_backslash_path_to_git_aimed_here_is_refused(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        r"C:/Git/cmd/git.exe clone ssh://localhost/x",
        r"git.exe clone ssh://localhost/x",
    ],
)
def test_the_spellings_refused_without_the_path_reading_stay_refused(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        r"C:\Git\cmd\git.exe clone ssh://example.com/x",
        r"C:\Git\cmd\git.exe status",
        # An argument is a file name, not a program path.
        r"git add tools\git.exe README.md",
        # Text inside a quoted argument or a here-document body starts no command.
        "git commit -m 'note: C:\\Git\\cmd\\git.exe clone ssh://localhost/x'",
        "cat <<'EOF'\nC:\\Git\\cmd\\git.exe clone ssh://localhost/x\nEOF",
    ],
)
def test_on_windows_a_backslash_path_that_does_not_dial_here_is_allowed(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _denied_by(cmd) is None


def test_posix_does_not_read_the_backslash_path(_floor_monkeypatch):
    """A guard: off Windows the line keeps its POSIX reading, as on main."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
    assert _denied_by(r"C:\Git\cmd\git.exe clone ssh://localhost/x") is None


def test_a_line_only_a_remote_sh_runs_keeps_its_posix_reading(_floor_monkeypatch):
    """A guard: a remote workspace's ``sh`` drops the backslashes, as on main."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    cmd = r"C:\Git\cmd\git.exe clone ssh://localhost/x"
    assert is_denied(cmd, posix_shell_only=True) is None
