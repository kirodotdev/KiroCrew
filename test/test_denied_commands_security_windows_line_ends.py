"""On Windows the ssh-to-self floor reads the line after a trailing backslash as its own.

PowerShell and cmd end a statement at a newline that follows a backslash, where bash
joins the two lines. On Windows the floor also reads the submitted command with a second
newline after that one outside single quotes and each here-document body it reads as data blanked,
and refuses when either reading refuses; elsewhere it reads the line joined, as bash runs it.
"""

from __future__ import annotations

import time

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security.deny_gate import _windows_line_ends

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"

_SECOND_LINE_TO_SELF = [
    "echo a \\\nssh -p 22 localhost id",
    "echo a \\\nssh -l u localhost id",
    "echo a \\\nscp -P 22 f localhost:/tmp/f",
    # A ``<<`` in a comment opens no here-document.
    "echo a \\\nssh -p 22 localhost id #<<",
    # A here-document, wherever it opens, keeps no continuation outside its body joined.
    "echo a \\\nssh -p 22 localhost id <#\n<<EOF\n#>",
    "<#\ncat <<EOF\nhello\nEOF\n#>\necho a \\\nssh -p 22 localhost id",
    "echo a \\\nssh -p 22 localhost id --% <<EOF\necho b",
    # A quote in a here-document body, a nested one's included, pairs with nothing after it.
    "cat > a <<A\nx $(cat <<B\nb\nB\n) it's\nA\necho a \\\nssh -p 22 localhost id",
    # A body the joined reading reads as commands keeps its lines.
    "echo --% <<EOF\necho a \\\nssh -p 22 localhost id",
    "echo --% <<EOF\necho a \\\nssh -p 22 localhost id\nEOF",
    # So does one whose ``<<`` line ends in a backslash.
    "tee -a notes.md <<'EOF' \\\n  >/dev/null\necho a \\\nssh -p 22 localhost id\nEOF",
    "cat <<'EOF' \\\n  2>/dev/null\necho a \\\nssh -p 22 localhost id\nEOF",
    # A double-quoted ``$( )`` body, a nested one's included, pairs its quotes inside itself.
    'Write-Output "$(Write-Output "it\'s")"\necho a \\\nssh -p 22 localhost id',
    'Write-Output "$(Write-Output \'it"s\')"\necho a \\\nssh -p 22 localhost id',
    'echo "$(echo "it\'s")" \\\nssh -p 22 localhost id',
    'echo "$(echo "it\'s")" \\\nscp -P 22 f localhost:/tmp/f',
    'echo "$(echo "$(echo "it\'s")")" \\\nssh -p 22 localhost id',
    'bash <<\'EOF\'\necho "$(echo "it\'s")" \\\nssh -p 22 localhost id\nEOF',
    # A continuation INSIDE a ``$( )`` or backtick command substitution is a new statement on
    # PowerShell, where a newline ends a statement inside the subexpression, so the line after
    # it runs. Split and refuse it even though the whole construct sits in double quotes; a
    # plain double-quoted operand (no substitution) stays allowed, in the list below.
    'echo "$(echo a \\\nssh -p 22 localhost id)"',
    'Write-Output "$(echo a \\\nssh -p 22 localhost id)"',
    'echo "`echo a \\\nssh -p 22 localhost id`"',
    # A PowerShell backtick escapes the ``)`` so the ``$( )`` is still open and the next line
    # runs inside it; the Windows reading splits every continuation outside single quotes, so the
    # escape cannot matter.
    'Write-Output "$(Write-Output x`) \\\nssh -p 22 localhost id)"',
    # A bash backslash before ``$(`` is literal to PowerShell, which still runs the subexpression;
    # the Windows reading splits it anyway because the continuation is not inside single quotes.
    'echo "\\$(echo a \\\nssh -p 22 localhost id)"',
    # An inner ``(echo x)`` group does not end PowerShell's ``$( )``; the continuation after it is
    # still outside single quotes, so the Windows reading splits and refuses it.
    'echo "$( (echo x); echo "x"; echo a \\\nssh -p 22 localhost id)"',
    # DECLARED Windows-only over-refusals: a self-shaped program on the line after a continuation
    # inside a ``bash -c`` double-quoted payload. bash folds the continuation and the program is a
    # printf operand, so Linux allows it; the Windows reading refuses every continuation outside
    # single quotes, so these are refused on Windows and documented in the PR body.
    'bash -c "printf x\\\ns?h localhost"',
    'bash -c "printf x\\\nssh -p 22 localhost id"',
]


@pytest.fixture(autouse=True)
def _remote_names_are_not_self(_floor_monkeypatch):
    # Steady state with no DNS: the own-host set is resolved, the address table has
    # published, and a name the textual layers cannot place is not this host.
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", frozenset())
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.mark.parametrize("cmd", _SECOND_LINE_TO_SELF)
def test_on_windows_the_line_after_a_trailing_backslash_is_refused(cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "windows, cmd",
    [(False, cmd) for cmd in _SECOND_LINE_TO_SELF]
    + [
        (True, "echo a \\\nssh -p 22 example.com id"),
        (True, "echo 'a \\\nssh -p 22 localhost id'"),
        # The Windows reading splits a continuation after a double-quoted OPERAND too, but the
        # self reference then stays a quoted argument of ``echo``, a command on no OS: when the
        # split line is not itself run, the floor still allows it. (A ``bash -c`` payload, by
        # contrast, IS run, so its printf rows are refused above.)
        (True, 'echo "a \\\nssh -p 22 localhost id"'),
        # A plain ``$`` expansion in a double-quoted ``echo`` operand runs no command on any
        # shell, so the line stays allowed, the same verdict live main gives.
        (True, 'echo "$x \\\nssh -p 22 localhost id"'),
        # Single quotes hand the script to bash, which joins the lines.
        (True, "bash -c 'echo a \\\nssh -p 22 localhost id'"),
        # Git runs this value through its own POSIX shell, which joins the lines.
        (True, "git -c core.sshCommand='echo a \\\nssh -p 22 localhost id' fetch origin"),
        # A body its command only stores reads as blank on Windows, so it stays data.
        (True, "cat > note.md \\\n  <<'EOF'\nssh -p 22 localhost id\nEOF"),
        (True, "python3 - <<'EOF'\nx = 1 + \\\n2\nn = a * localhost\nEOF"),
    ],
)
def test_a_line_that_runs_no_connection_here_stays_allowed(windows, cmd, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _denied_by(cmd) is None


def test_the_windows_reading_stays_linear_in_backtick_count():
    """The Windows reading runs on the synchronous permission path, so its cost must stay linear
    in the command length. A double-quoted operand of 8,192 backticks took ~16 s through an
    earlier per-backtick restart loop; the single forward walk does it in milliseconds. Pin a
    generous wall-clock ceiling that the quadratic blows and the linear walk clears by orders of
    magnitude, so this is a shape guard, not a flaky timing assertion."""
    command = 'echo "' + "`" * 8192 + ' x \\\ny"'
    start = time.monotonic()
    _windows_line_ends(command)
    assert time.monotonic() - start < 2.0  # flake-ok: ceiling is ~300x the measured linear cost
