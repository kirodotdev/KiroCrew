"""On Windows the ssh-to-self floor also reads a command with its in-word escapes dropped.

cmd drops a ``^`` and PowerShell a backtick that sits inside a word, so ``s^sh`` runs
``ssh`` there. On Windows the floor also reads the submitted command with each such
escape between two ASCII letters or digits dropped, and refuses when either reading
refuses; elsewhere it reads the command as written.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor as _argv_floor

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"

_IN_WORD_ESCAPE_TO_SELF = [
    "s^sh -p 22 localhost id",
    "ss^h -p 22 localhost id",
    "ssh -p 22 local^host id",
    "s`sh -p 22 localhost id",
    "ssh -p 22 local`host id",
    "s^cp -P 22 f localhost:/tmp/f",
    "cmd /c s^sh -p 22 localhost id",
    # Read on the line PowerShell and cmd end at a trailing backslash too.
    "echo a \\\ns^sh -p 22 localhost id",
]


@pytest.fixture(autouse=True)
def _remote_names_are_not_self(_floor_monkeypatch):
    # Steady state with no DNS: the own-host set is resolved, the address table has
    # published, and a name the textual layers cannot place is not this host.
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", frozenset())
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.mark.parametrize("cmd", _IN_WORD_ESCAPE_TO_SELF)
def test_on_windows_an_in_word_escape_of_a_self_connection_is_refused(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize(
    "cmd", ["ssh -p 22 localhost id", "s''sh -p 22 localhost id", "s\\sh -p 22 localhost id"]
)
def test_the_spellings_refused_before_stay_refused(windows, cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "windows, cmd",
    [(False, cmd) for cmd in _IN_WORD_ESCAPE_TO_SELF]
    + [
        (True, "echo s^sh"),
        (True, "g^it status"),
        (True, "echo s`sh -p 22 localhost id"),
        (True, "s^sh -p 22 example.com id"),
    ],
)
def test_a_command_that_makes_no_connection_here_stays_allowed(windows, cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _denied_by(cmd) is None


# The fold reads no quotes and no shell, so on Windows a substitution a POSIX shell would
# split at these backticks is read whole and refused; elsewhere it stays allowed.
_FOLDED_SUBSTITUTION = "echo '`' \"`date`echo q; ssh -p 22 localhost id`whoami`\""


@pytest.mark.parametrize("windows, refused", [(False, None), (True, _RULE)])
def test_a_substitution_split_at_in_word_backticks_is_refused_only_on_windows(
    windows, refused, _floor_monkeypatch
):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _denied_by(_FOLDED_SUBSTITUTION) == refused
