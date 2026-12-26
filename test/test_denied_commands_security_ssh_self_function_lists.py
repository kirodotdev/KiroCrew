"""Tests for how the ssh-to-self floor reads a substitution list in a bound function body.

A same-line function whose body dials ``"$1"`` is bound to its call's argument and judged
again. Bash runs every command of a ``$( )`` or backtick list in that body, so each body
nested in the bound body is read the way the line's own bodies are, not only through the
static splice, which keeps a list's first command.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import platform_compat, security
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security.call_views import _CALL_VIEWS, sharing_views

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
        # The call's argument reaches a later command of a list in the body.
        ('f(){ echo $(echo hi; ssh -p 22 "$1" id); }; f localhost', True),
        ('function f { echo $(echo hi; ssh -p 22 "$1" id); }; f localhost', True),
        ('f(){ echo `echo hi; ssh -p 22 "$1" id`; }; f localhost', True),
        ("f(){ eval 'echo $(echo hi; ssh -p 22 \"$1\" id)'; }; f localhost", True),
        ('f(){ bash -c \'echo $(echo hi; ssh -p 22 "$1" id)\' sh "$1"; }; f localhost', True),
        ('f(){ bash -c "echo \\$(echo hi; ssh -p 22 $1 id)"; }; f localhost', True),
        # No host, a remote host, a name never called, and printed text stay allowed.
        ('f(){ echo $(echo hi; ls "$1"); }; f localhost', False),
        ('f(){ echo $(echo hi; ssh -p 22 "$1" id); }; f example.org', False),
        ('f(){ echo $(echo hi; ssh -p 22 "$1" id); }; echo f localhost', False),
        ('f(){ echo $(echo hi; printf "ssh -p 22 %s" "$1"); }; f localhost', False),
        ("f(){ echo '$(echo hi; ssh -p 22 \"$1\" id)'; }; f localhost", False),
        ('f(){ echo "\\$(echo hi; ssh -p 22 $1 id)"; }; f localhost', False),
        # A function written into a file by a heredoc is data.
        (
            "cat > f.sh <<'EOF'\nf(){ echo $(echo hi; ssh -p 22 \"$1\" id); }; f localhost\nEOF",
            False,
        ),
    ],
)
def test_a_bound_function_body_reads_its_substitution_lists(cmd, refused):
    assert _denied_by(cmd) == (_RULE if refused else None), cmd


def test_a_judged_body_past_the_call_cap_fails_closed():
    """Past the binder's call cap a judged body is refused, as the line's own reading is."""
    calls = "; ".join(["f a"] * _argv_floor._FUNCTION_BIND_CAP + ["f localhost"])
    cmd = 'echo "`f(){ echo $(echo hi; ssh -p 22 $1 id); }; ' + calls + '`"'
    assert _denied_by(cmd) == _RULE


def test_a_body_past_the_call_cap_that_names_no_ssh_verb_stays_allowed():
    """The cap fails closed only on a text that may name an ssh verb, as on the line."""
    calls = "; ".join(f"row k{i} {i}" for i in range(_argv_floor._FUNCTION_BIND_CAP + 1))
    cmd = (
        'report="$(row(){ printf \'%s=%s\\n\' "$1" "$2"; }; ' + calls + ')"; '
        'echo "$report" >> docs/ssh-setup.md'
    )
    assert _denied_by(cmd) is None


def test_plain_arithmetic_past_the_call_cap_stays_allowed(monkeypatch):
    """In a POSIX shell ``$(( n * 2 ))`` multiplies: its ``*`` names no ssh verb, as on the line."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    calls = "; ".join(f"step s{i}" for i in range(_argv_floor._FUNCTION_BIND_CAP + 1))
    assert _denied_by('step(){ echo "== $1"; }; ' + calls + "; echo $(( n * 2 ))") is None


def test_bound_bodies_add_calls_linearly(monkeypatch):
    # Each nested level binds one call to a host that is not this one, and adds the
    # same number of calls.
    level = 'echo "$(g{i}(){{ echo $(echo hi; {cmd}); }}; g{i} example.org)" ssh'

    def nested(depth):
        cmd = 'ssh -p 22 "$1" id'
        for i in range(depth):
            cmd = level.format(i=i, cmd=cmd)
        return 'echo "$(' + cmd + ')"'

    real = _argv_floor._is_ssh_to_self
    calls = []

    def counting(*args, **kwargs):
        calls.append(None)
        return real(*args, **kwargs)

    monkeypatch.setattr(_argv_floor, "_is_ssh_to_self", counting)
    counts = []
    read = sharing_views(_argv_floor._reaches_self_over_ssh)
    for depth in (10, 14, 18):
        calls.clear()
        assert read(nested(depth)) is False
        counts.append(len(calls))
    assert counts[2] - counts[1] == counts[1] - counts[0]
    assert _CALL_VIEWS.get() is None
