"""Tests for how the ssh-to-self floor reads two single-quoted spans that touch.

Bash reads ``'a''b'`` as the one word ``ab``, so a payload whose ``$(`` opener is split
at such a seam (``'echo $''(...)'``) runs a live substitution in its nested shell. The
floor reads the line with each seam after a ``$`` removed too. A real ANSI-C string, a
double-quoted word and here-document text keep their reading.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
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


@pytest.mark.parametrize(
    ("cmd", "refused"),
    [
        # The nested shell gets ``$(`` back from the seam and runs the substitution.
        ("bash -c 'echo $''(echo hi; ssh -p 22 localhost id)'", True),
        ("eval 'echo $''(echo hi; ssh -p 22 localhost id)'", True),
        ("sh -c 'echo $''(ssh -p 22 localhost id)'", True),
        ("bash -c 'ssh -p 22 $''(printf localhost) id'", True),
        ("cat <<EOF\nit's\nEOF\nbash -c 'echo $''(echo hi; ssh -p 22 localhost id)'", True),
        # Text no shell runs, and ordinary lines with a seam, stay allowed.
        ("echo 'see $''(ssh -p 22 localhost id)'", False),
        ("printf '%s\\n' 'echo $''(ssh -p 22 localhost id)' > notes.txt", False),
        ("bash -c 'echo $''(echo hi; ls /)'", False),
        ("bash -c 'echo $''(echo hi; ssh -p 22 far.example.org id)'", False),
        ("echo 'it''s fine'", False),
        ("psql -c 'select 1 where name = ''it''''s'''", False),
        ("sed -i '' 's/a/b/' notes.txt", False),
        # A real ANSI-C string next to a seam, and quotes in here-document text, keep
        # their reading.
        ("echo $'a''b' && echo 'x''y'", False),
        ("cat <<EOF\n'$''(ssh -p 22 localhost id)'\nEOF", False),
        (
            "cat > notes.txt <<'EOF'\nbash -c 'echo $''(echo hi; ssh -p 22 localhost id)'\nEOF",
            False,
        ),
    ],
)
def test_a_seam_between_single_quoted_spans_is_read_as_one_word(cmd, refused):
    assert _denied_by(cmd) == (_RULE if refused else None), cmd


def test_an_ordinary_seam_is_not_read_twice():
    """A seam with no ``$`` before it gives no second reading of the line, so a line
    that resolves a long same-line assignment keeps the substitution budget it has
    without the seam."""
    for words in ("'its'", "'it''s'"):
        cmd = "v=" + "x" * 7000 + '; echo "$v" ' + words
        assert _denied_by(cmd) is None, words


def test_a_chain_of_seams_is_joined_in_one_reading(_floor_monkeypatch):
    """Empty spans after a ``$`` bring the ``$`` to each next seam; the floor joins the
    whole chain in one walk and reads the joined line once, so the line is read the same
    number of times whatever the chain's length, or how many here-document tags
    (``'$'''``) hide a seam until the one before them is joined."""
    real = _argv_floor._reaches_self_over_ssh
    reads = []

    def counting(*args, **kwargs):
        reads.append(None)
        return real(*args, **kwargs)

    _floor_monkeypatch.setattr(_argv_floor, "_reaches_self_over_ssh", counting)
    for shape, unit, rule in (
        ("bash -c 'echo $''{}(echo hi; ssh -p 22 localhost id)'", "''", _RULE),
        ("echo 'a$''{}b'", "''", None),
        ("{}echo ok", "<<'$'''\n$\n", None),
    ):
        counts = []
        for repeats in (1, 40):
            reads.clear()
            assert _denied_by(shape.format(unit * repeats)) == rule
            counts.append(len(reads))
        assert counts[0] == counts[1] > 1, (shape, counts)
