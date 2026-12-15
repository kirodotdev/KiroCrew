"""Tests for how the ssh-to-self floor reads a ``$(( ))`` arithmetic expansion.

bash reads ``$((CNT * 10))`` as one word and runs none of it. Split at its blanks, the
body reads as a subshell whose ``*`` is a glob verb that can name ``ssh`` and whose
``0`` is the unspecified address, so ordinary arithmetic was refused as an ssh to
this machine. A command substitution that only looks like arithmetic, a body with a
word that can name an ssh verb, and the same text on Windows, where PowerShell runs a
``$( )`` body, are still read as before.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import platform_compat, security
from kiro_crew.security import argv_floor as _argv_floor

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"


@pytest.fixture(autouse=True)
def _pin_own_host_cache(request, _floor_monkeypatch):
    """The own-host pin of ``TestSandboxEscapeSshSelf``: a fixed name cache with the
    resolve-once latch set, so no resolver thread starts, and a DNS alias verdict
    of "not self", so no test resolves a real name."""
    own_mp = pytest.MonkeyPatch()
    request.addfinalizer(own_mp.undo)
    own = security.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.fixture
def posix_host(monkeypatch):
    """A POSIX shell runs the command, as on Linux and macOS."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


_ARITHMETIC = [
    "n=$((n * 0))",
    "echo $((C * 0))",
    "echo $(( C * 0 ))",
    "x=$((a * localhost))",
    "printf '%d\\n' $((2 * 0)) $(( (w + 1) * 0 ))",
    "echo $((i % 3 * 0)) $((1000 + CNT * 10))",
    # An apostrophe in a comment leaves the first ``$((`` body unclosed in the floor's
    # reading, so that body runs on past its ``))`` to the ``0`` of a later line.
    "# it's x\necho $((1 + C * 10))\nfor i in $(seq 0 2); do [ $((i % 3)) = 1 ]; done",
    "cat > /w/watch.sh <<'EOF'\n#!/bin/bash\n# the runner's watch() rule\n"
    "date() { echo $((1000 + CNT * 10)); }\n"
    "for i in $(seq 0 25); do [ $((i % 3)) = 1 ] && echo x; done\nEOF\n"
    "A=/w; timeout 120 bash /w/watch.sh 2>&1 | tee $A/watch.log | tail -8",
]


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize("cmd", _ARITHMETIC)
def test_arithmetic_expansion_is_not_a_command(cmd):
    assert _denied_by(cmd) is None


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "cmd",
    [
        # Two words side by side are a command and its argument, not arithmetic.
        "echo $((ssh 0))",
        "echo $((s?h localhost))",
        # An operand that can name an ssh verb.
        "echo $((s[s]h * 0))",
        "echo $((ssh * 0))",
        # The ``(`` after ``$(`` closes before the last ``)``: bash runs a command
        # substitution, a subshell first.
        "echo $((a) * (ssh localhost))",
        "echo $((x * 0) ; ssh localhost id)",
        # A substitution or a quote inside arithmetic.
        "echo $(( $(ssh localhost id) * 0 ))",
        "echo $((x * `ssh localhost id`))",
        'echo $((x * "0"))',
        # Arithmetic in host position still names a host bash computes.
        "ssh $((0 ))",
        "ssh $(( 2 * 0 ))",
        "ssh 127.0.0.$(( 0 + 1 ))",
        "ssh $((0x7f )).0.0.1 id",
    ],
)
def test_text_that_is_not_plain_arithmetic_is_read_as_before(cmd):
    assert _denied_by(cmd) == _RULE


# The copied ssh is run by the same file name spelled with backslashes, which bash
# reads as the same literal text. Squeezed in one spelling only, the two names differ.
_RUN_COPY = "; /tmp/\\$\\(\\(a\\ \\*\\ b\\)\\) localhost"


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "cmd",
    [
        "cp /usr/bin/ssh '/tmp/$((a * b))'" + _RUN_COPY,
        "cp /usr/bin/ssh $'/tmp/$((a * b))'" + _RUN_COPY,
        "cp /usr/bin/ssh \"$(echo '/tmp/$((a * b))')\"" + _RUN_COPY,
        "echo $'\\''; cp /usr/bin/ssh '/tmp/$((a * b))'" + _RUN_COPY,
        "# it's\ncp /usr/bin/ssh '/tmp/$((a * b))'" + _RUN_COPY,
        "cat <<'EOF'\nit's\nEOF\ncp /usr/bin/ssh '/tmp/$((a * b))'" + _RUN_COPY,
        "cat <<EOF\n$((a * b)) it's\nEOF\ncp /usr/bin/ssh '/tmp/$((a * b))'" + _RUN_COPY,
        # A body a shell runs is read as a script, its own quotes counted.
        "cat > /tmp/s <<'EOF'\ncp /usr/bin/ssh '/tmp/$((a * b))'"
        + _RUN_COPY
        + "\nEOF\nbash /tmp/s",
    ],
)
def test_arithmetic_text_that_bash_does_not_expand_keeps_its_blanks(cmd):
    """A ``$((`` in single quotes, in ``$'...'`` or in a quoted substitution body is
    text bash keeps as written, so it is squeezed nowhere."""
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    ("cmd", "stored"),
    [
        ("cat > /w/s.sh <<'EOF'\nx\nEOF", True),
        ("cat >>/w/s.sh <<'EOF'\nx\nEOF", True),
        ("cat <<'EOF'\nx\nEOF", False),
        ("cat <<'EOF' > /w/s.sh | sh\nx\nEOF", False),
        ("cat > /dev/stdout <<'EOF'\nx\nEOF", False),
        ("cat > /tmp/../proc/self/fd/1 <<'EOF'\nx\nEOF", False),
        ("cat -v > /w/s.sh <<'EOF'\nx\nEOF", False),
        ("tee /w/s.sh <<'EOF'\nx\nEOF", False),
    ],
)
def test_only_a_body_cat_stores_in_a_plain_file_is_read_as_a_script(cmd, stored):
    from kiro_crew.security.argv_floor_ssh import _body_stored_in_file
    from kiro_crew.security.shell_commands import read_commands

    first = read_commands(cmd, heredocs=True)[0]
    assert _body_stored_in_file(first) is stored


@pytest.mark.usefixtures("posix_host")
@pytest.mark.parametrize(
    "cmd", ['echo "$((C * 0))"', "echo 'n' $((C * 0)) 'it''s'", 'echo "$(echo "$((C * 0))")"']
)
def test_arithmetic_bash_expands_next_to_quotes_is_squeezed(cmd):
    assert _denied_by(cmd) is None


@pytest.mark.parametrize("cmd", _ARITHMETIC[:2])
def test_windows_keeps_reading_a_dollar_paren_body_as_a_command(cmd, monkeypatch):
    """PowerShell runs ``$( )`` as a subexpression, a command line."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _denied_by(cmd) == _RULE
