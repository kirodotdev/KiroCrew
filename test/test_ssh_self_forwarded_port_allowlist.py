"""The owner's loopback tunnel-port list for ``sandbox-escape-ssh-self``.

A loopback ssh/scp/sftp/rsync whose explicit port the owner listed in the keystone
``denied_commands.json`` is let through, audited; everything else keeps the floor's
refusal. Only the machine owner writes the list, with the CLI, which refuses agent
confinement; the Settings review of a hand edit is owner-only (``test_config_pending``).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from named_cases_helpers import named_cases

from kiro_crew import platform_compat, security
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import deny_gate, is_denied
from kiro_crew.security import ssh_forwarded_ports as fwd

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"


@pytest.fixture(autouse=True, scope="module")
def _is_windows_left_as_found():
    """``IS_WINDOWS`` is what it was before this file's tests once they are all undone.

    Set up before and torn down after every function fixture of the file, so it sees
    the value the last test's patchers put back. A pin held by two patchers that undo
    in the wrong order leaves the stand-in behind for every later test on the worker;
    on a Windows runner that sends them down POSIX paths.
    """
    found = platform_compat.IS_WINDOWS
    yield
    left = platform_compat.IS_WINDOWS
    platform_compat.IS_WINDOWS = found
    assert left is found, f"IS_WINDOWS left as {left!r}, was {found!r}"


@pytest.fixture(autouse=True)
def _pin_floor(request, _floor_monkeypatch):
    """Steady-state own-host caches, so no resolver thread or DNS runs."""
    own_mp = pytest.MonkeyPatch()
    request.addfinalizer(own_mp.undo)
    own = security.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)
    # A POSIX host unless a test says otherwise: on Windows the list never applies.
    # Through the floor's patcher, which is undone AFTER the test's ``monkeypatch``, so
    # a test that sets it again gets its value undone first and the original put back
    # last (a private patcher undone before ``monkeypatch`` would leave this stand-in).
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def _list_ports(home: Path, ports: object) -> None:
    (home / "denied_commands.json").write_text(json.dumps({fwd.PORTS_KEY: ports}), encoding="utf-8")


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Record every ``deny_exception`` the gate grants, and let it succeed."""
    seen: list[tuple] = []

    def _record(tool_name, pattern, mechanism="_DENY_EXCEPTIONS", *, extra=None, critical=False):
        if not deny_gate._AUDIT_MUTED.get():  # a question about another reading records nothing
            seen.append((tool_name, pattern, mechanism, extra))
        return True

    monkeypatch.setattr(deny_gate, "_emit_deny_exception_event", _record)
    monkeypatch.setattr(deny_gate, "_emit_deny_event", lambda *a, **k: None)
    return seen


def _rule_of(command: str) -> "str | None":
    verdict = is_denied(command)
    if verdict is None:
        return None
    head = verdict.splitlines()[0]
    pattern = head.partition(security.DENY_REASON_PREFIX)[2]
    return security._RULE_ID_BY_PATTERN.get(pattern, pattern)


_LISTED = [
    "ssh -F none -p 1053 user@localhost",
    "ssh -F none -p 1053 user@localhost 'nvidia-smi | head -5'",
    "ssh -F none -p1053 -o StrictHostKeyChecking=no -i /home/u/.ssh/k user@127.0.0.1 true",
    "ssh -F none -o Port=1053 localhost uptime",
    "ssh -F none -o 'Port 1053' ::1 uptime",
    "ssh -F none -p 1053 '[::1]'",
    "scp -F none -P 1053 ./model.pt user@localhost:/data/model.pt",
    "scp -F none -P 1053 user@127.0.0.1:/data/out.log ./out.log",
    "scp -F none -P 1053 localhost:/data/a user@127.0.0.1:/data/b",
    "sftp -F none -P 1053 user@localhost",
    "sftp -F none -P 1053 'user@[::1]'",
    "sftp -F none -P 1053 '[::1]'",
    "rsync -avz -e 'ssh -F none -p 1053' ./src/ user@localhost:/work/src/",
    "rsync -a --rsh='ssh -F none -p 1053 -o StrictHostKeyChecking=no' user@localhost:/out/ ./out/",
]


@pytest.mark.parametrize("command", _LISTED)
def test_a_listed_port_on_loopback_is_allowed_and_audited(home, audits, command):
    _list_ports(home, [1053])
    assert _rule_of(command) is None
    assert len(audits) == 1
    tool_name, _pattern, mechanism, extra = audits[0]
    assert tool_name == command
    assert mechanism == fwd.MECHANISM
    assert extra == {"rule": _RULE, "port": "1053"}


@pytest.mark.parametrize("command", _LISTED)
def test_the_shell_title_of_a_listed_command_gets_the_same_verdict(home, audits, command):
    """kiro-cli titles a shell call ``Running: <cmd>`` and the deny tiers judge it too."""
    _list_ports(home, [1053])
    assert _rule_of(f"Running: {command}") is None
    assert len(audits) == 1


_TITLE_PREFIX_SHAPES = [
    "Running: ssh -F none localhost",
    "Running: ssh -F none -p 2222 localhost",
    "Running: Running: ssh -F none -p 1053 localhost",
    "running: ssh -F none -p 1053 localhost",
]


def test_the_refusal_note_offers_no_url_form():
    text = security._SELF_PROTECTION_FLOOR_NOTES[_RULE]
    assert "URL port" not in text
    assert "stays refused whatever its port" in text


@pytest.mark.parametrize("command", _LISTED)
def test_the_same_commands_are_refused_with_an_empty_list(home, audits, command):
    assert _rule_of(command) == _RULE
    assert audits == []


# A refusal test's command passes ``-F none`` (inside ``-e`` for rsync) unless its point is
# the config file ssh would read, or an rsync with no remote shell to carry it. Without
# it the reader refuses at the config-file check, before the property the test names, so
# a regression in that property would leave the test green.
_STILL_REFUSED = [
    # No port, or a port that is not listed.
    "ssh -F none localhost",
    "ssh -F none user@127.0.0.1 id",
    "ssh -F none -p 2222 localhost",
    "scp -F none -P 2222 f user@localhost:/x",
    "rsync -a ./a user@localhost:/b",
    "rsync -a -e 'ssh -F none' ./a user@localhost:/b",
    # A listed port beside an unlisted one.
    "ssh -F none -p 1053 -o Port=22 localhost",
    "ssh -F none -p 1053 localhost -p 22",
    # A listed port with a config file ssh would read: ``~/.ssh/config`` or
    # ``/etc/ssh/ssh_config`` can send ``localhost`` to this machine's sshd.
    "ssh -p 1053 localhost",
    "ssh -p 1053 -F ./cfg localhost",
    "ssh -p 1053 -F ~/.ssh/config localhost",
    "ssh -F none -F ./cfg -p 1053 localhost",
    "ssh -F none -F none -p 1053 localhost",
    "scp -P 1053 f user@localhost:/x",
    "sftp -P 1053 user@localhost",
    "rsync -a -e 'ssh -p 1053' ./a user@localhost:/b",
    "rsync -a -e 'ssh -F ./cfg -p 1053' ./a user@localhost:/b",
    # Options that move the destination, or files this reader does not model.
    "ssh -F none -p 1053 -o ProxyCommand='nc 127.0.0.1 22' localhost",
    "ssh -F none -p 1053 -J localhost localhost",
    "ssh -F none -p 1053 -S /tmp/ctl localhost",
    "ssh -F none -p 1053 -o Hostname=127.0.0.1 localhost",
    # A second command, a substitution, a wrapper.
    "ssh -F none -p 1053 localhost true; ssh localhost id",
    "ssh -F none -p 1053 localhost true && ssh localhost id",
    'ssh -F none -p 1053 localhost "$(ssh localhost id)"',
    "ssh -F none -p 1053 localhost `ssh localhost id`",
    "env ssh -F none -p 1053 localhost",
    "ssh -F none -p 1053 $(hostname)",
    # rsync daemon forms.
    "rsync -a -e 'ssh -F none -p 1053' localhost::mod ./b",
]


_LONGER_THAN_FIVE_DIGITS = [
    "ssh -F none -p " + "9" * 5000 + " localhost",
    "ssh -F none -p 001053 localhost",
]


# The list stores ports only, and a local tunnel listens on localhost, 127.0.0.1 or ::1.
# The same port on any other loopback address is a socket any local program could hold,
# so only those three destinations, bracketed or not, are read as the tunnel.
_TUNNEL_DESTINATION_FORMS = [
    "ssh -F none -p 1053 -i /keys/k user@localhost hostname",
    "ssh -F none -p 1053 -i /keys/k user@127.0.0.1 hostname",
    "ssh -F none -p 1053 -i /keys/k user@::1 hostname",
    "ssh -F none -p 1053 -i /keys/k 'user@[::1]' hostname",
    "ssh -F none -p 1053 -i /keys/k '[127.0.0.1]' hostname",
    "scp -F none -P 1053 -i /keys/k user@localhost:/etc/hostname ./h",
    "scp -F none -P 1053 user@127.0.0.1:/etc/hostname 'user@[::1]:/data/h'",
    "sftp -F none -P 1053 user@127.0.0.1",
    "sftp -F none -P 1053 'user@[::1]'",
    "rsync -a -e 'ssh -F none -p 1053 -i /keys/k' user@localhost:/etc/hostname ./h",
]


@pytest.mark.parametrize("command", _TUNNEL_DESTINATION_FORMS)
def test_localhost_127_0_0_1_and_ipv6_loopback_are_tunnel_destinations(command):
    assert fwd.exempt_ports(command, frozenset({1053})) == frozenset({1053})


@pytest.mark.parametrize(
    "command",
    [
        "ssh -F none -p 1053 -i /keys/k user@localhost hostname",
        "ssh -F none -p 1053 -i /keys/k user@127.0.0.1 hostname",
        "ssh -F none -p 1053 -i /keys/k user@::1 hostname",
        "scp -F none -P 1053 -i /keys/k user@localhost:/etc/hostname ./h",
        "rsync -a -e 'ssh -F none -p 1053 -i /keys/k' user@localhost:/etc/hostname ./h",
    ],
)
def test_a_tunnel_destination_with_a_listed_port_is_allowed(home, audits, command):
    _list_ports(home, [1053])
    assert _rule_of(command) is None
    assert len(audits) == 1


_OTHER_LOOPBACK_SPELLINGS = [
    "ssh -F none -p 1053 user@127.0.0.2 hostname",
    "ssh -F none -p 1053 user@127.255.255.254 hostname",
    "ssh -F none -p 1053 user@127.1 hostname",
    "ssh -F none -p 1053 user@0x7f000001 hostname",
    "ssh -F none -p 1053 user@2130706433 hostname",
    "ssh -F none -p 1053 user@::ffff:127.0.0.1 hostname",
    "ssh -F none -p 1053 user@0:0:0:0:0:0:0:1 hostname",
    "scp -F none -P 1053 user@127.0.0.2:/etc/hostname ./h",
    "scp -F none -P 1053 user@localhost:/etc/hostname user@127.0.0.2:/data/h",
    "sftp -F none -P 1053 user@127.0.0.2",
    "rsync -a -e 'ssh -F none -p 1053' user@127.0.0.2:/etc/hostname ./h",
]


# Any forwarding option: the floor's own reverse-forward-to-self check is not run when
# the destination refusal is lifted, so the allowance never covers a forward.
_FORWARDS = [
    "ssh -F none -p 1053 -R 2222:localhost:22 localhost",
    "ssh -F none -p 1053 -R2222:localhost:22 localhost",
    "ssh -F none -p 1053 -o 'RemoteForward 2222 localhost:22' localhost",
    "ssh -F none -p 1053 -oRemoteForward=2222:localhost:22 localhost",
    "ssh -F none -p 1053 -L 8080:localhost:80 localhost",
    "ssh -F none -p 1053 -o LocalForward=8080:localhost:80 localhost",
    "ssh -F none -p 1053 -D 1080 localhost",
    "ssh -F none -p 1053 -o 'DynamicForward 1080' localhost",
    "scp -F none -P 1053 -o RemoteForward=2222:localhost:22 f localhost:/x",
    "sftp -F none -P 1053 -o RemoteForward=2222:localhost:22 localhost",
    "rsync -a -e 'ssh -F none -p 1053 -R 2222:localhost:22' ./a localhost:/b",
]


# A ssh://, scp://, sftp:// or rsync:// destination never gets the allowance, whatever
# its port: OpenSSH ends a URL's user at its first ``@`` anywhere in the URL, path
# included, so the host it connects to is not the one a URL reader sees, and rsync's
# daemon URL never uses ssh. Owners use -p or -P.
_URL_FORMS = [
    "ssh -F none ssh://user@localhost:1053",
    "scp -F none scp://user@localhost:1053/data/out.log ./out.log",
    "sftp -F none sftp://user@localhost:1053/data",
    "rsync rsync://localhost:1053/module/x .",
    "ssh -F none -p 1053 ssh://user@localhost",
    "scp -F none -P 1053 scp://localhost/x ./y",
    "ssh -F none -l owner ssh://127.0.0.1:2222/x@localhost",
    "ssh -F none -o User=owner ssh://localhost:2222/@127.0.0.1",
    "scp -F none -o User=owner scp://127.0.0.1:2222/x@localhost/f ./f",
    "sftp -F none -o User=owner sftp://127.0.0.1:2222/x@localhost",
]


@pytest.mark.parametrize("command", _URL_FORMS)
def test_a_url_destination_keeps_the_refusal(home, audits, command):
    _list_ports(home, [1053, 2222])
    assert fwd.exempt_ports(command, frozenset({1053, 2222})) is None
    assert _rule_of(command) == _RULE
    assert audits == []


# Every connection a command opens must be a loopback one with a listed port; one
# operand that is not keeps the refusal for the whole command.
_UNPORTED_OPERAND = [
    "scp -F none -P 1053 localhost:/a otherhost:/b",
    "scp -F none -P 1053 otherhost:/a localhost:/b",
    "scp -F none scp://localhost:1053/x localhost:/y",
    "scp -F none localhost:/y scp://localhost:1053/x",
    "scp -F none localhost:/x -P 1053 ./y",
    "sftp -F none localhost -P 1053",
]


@pytest.mark.parametrize(
    "command",
    [
        *named_cases(
            "test_the_shell_title_reads_through_one_exact_prefix_only",
            "command",
            _TITLE_PREFIX_SHAPES,
        ),
        *named_cases(
            "test_other_shapes_stay_refused_with_a_port_listed", "command", _STILL_REFUSED
        ),
        *named_cases("test_a_forwarding_option_keeps_the_refusal", "command", _FORWARDS),
        *named_cases(
            "test_a_connection_without_its_own_listed_port_is_refused",
            "command",
            _UNPORTED_OPERAND,
        ),
    ],
)
def test_a_shape_the_allowance_does_not_cover_stays_refused(home, audits, command):
    _list_ports(home, [1053])
    assert _rule_of(command) == _RULE
    assert audits == []


# Words bash still rewrites ($ forms, globs, ~, backslashes, comments), and options
# the program reads after its operands, keep the refusal: the reader cannot know them.
_EXPANDED_OR_LATE = [
    "ssh -F none -p 2222 localhost $'-oProxyCommand=nc 127.0.0.1 22'",
    "scp -F none -P 2222 $'-oProxyCommand=nc 127.0.0.1 22' localhost:/x .",
    "rsync -e 'ssh -F none -p 2222' $'--rsh=ssh -p22' localhost:/x /tmp/y",
    "rsync -e 'ssh -F none -p 2222' $'--rsync-path=ssh -p22' localhost:/x /tmp/y",
    "ssh -F none -p 2222 localhost *",
    "ssh -F none -p 2222 localhost ?",
    "ssh -F none -p 2222 [::1]",
    "ssh -F none -p 2222 localhost $HOME",
    'ssh -F none -p 2222 localhost "${X}"',
    'ssh -F none -p 2222 $"localhost"',
    "ssh -F none -p 2222 localhost ~",
    "ssh -F none -p 2222 -i ~/.ssh/k localhost",
    "ssh -F none -p 2222 localhost \\-oProxyCommand=x",
    "scp -F none localhost:/x . # -P 2222",
    "ssh -F none localhost -p 2222",
    "ssh -F none -p 2222 localhost -p 2222",
    "ssh -F none -p 2222 localhost ls -la",
    "rsync -e 'ssh -F none -p 2222' --rsh='ssh -F none -p 2222' localhost:/x /y",
    "rsync -e 'ssh -F none -p 2222' -e 'ssh -F none -p 2222' localhost:/x /y",
    "rsync --rsync-path=a --rsync-path=b -e 'ssh -F none -p 2222' localhost:/x /y",
    "rsync -e 'ssh -F none -p 2222' localhost:/x /y -v",
]


@pytest.mark.parametrize("command", _EXPANDED_OR_LATE)
def test_shell_expansions_and_late_options_stay_refused(home, audits, command):
    _list_ports(home, [2222])
    assert _rule_of(command) == _RULE
    assert audits == []


# On Windows a command runs under cmd.exe, which reads ``^``, ``%VAR%`` and quotes
# differently from bash, so the bash reader cannot know its words: no allowance there.
_WINDOWS_SHAPES = [
    "ssh -F none -p 2222 localhost",
    "ssh -F none -p 2222 localhost ^-p22",
    "ssh -F none -p1053 localhost 'echo & ssh localhost & rem '",
]


@pytest.mark.parametrize("command", _WINDOWS_SHAPES)
def test_a_windows_host_never_gets_the_allowance(home, audits, monkeypatch, command):
    _list_ports(home, [1053, 2222])
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert fwd.exempt_ports(command, frozenset({1053, 2222})) is None
    assert _rule_of(command) == _RULE
    assert audits == []


# cmd.exe escapes and expansions, and a PowerShell splat, refuse on every OS: text a
# Windows shell rewrites is never read as a plain word.
_CMD_METACHARACTERS = [
    "ssh -F none -p 2222 localhost ^-p22",
    "ssh -F none -p 2222 localhost ^-R9000:localhost:22",
    'ssh -F none -p 2222 localhost "%COMPUTERNAME:~7,1%p22"',
    "ssh -F none -p 2222 localhost %X%",
    "ssh -F none -p 2222 localhost @args",
]


@pytest.mark.parametrize("command", _CMD_METACHARACTERS)
def test_cmd_metacharacters_keep_the_refusal_on_posix(home, audits, command):
    _list_ports(home, [2222])
    assert fwd.loopback_ports(command) is None
    assert _rule_of(command) == _RULE
    assert audits == []


def test_a_percent_inside_single_quotes_is_still_read(home, audits):
    _list_ports(home, [2222])
    assert _rule_of("ssh -F none -p 2222 localhost 'date +%s'") is None
    assert len(audits) == 1


def test_an_operator_copy_of_the_rule_stays_enforced(home, audits):
    """A custom rule with the ssh-self regex verbatim is the operator's, not shipped-only."""
    from kiro_crew.security import denied_rules

    _list_ports(home, [1053])
    pattern = denied_rules._SELF_PROTECTION_FLOOR_BY_ID[_RULE]
    command = "ssh -F none -p1053 localhost 'true; ssh localhost id'"
    shipped_only = denied_rules.compute_effective_denied(
        denied_rules.BUILTIN_DENIED_RULES, (), False, (), ()
    )
    assert pattern in shipped_only.shipped
    assert is_denied(command, denied_regexes=shipped_only) is None
    audits.clear()
    with_copy = denied_rules.compute_effective_denied(
        denied_rules.BUILTIN_DENIED_RULES, (), False, [pattern], ()
    )
    assert pattern not in with_copy.shipped
    assert is_denied(command, denied_regexes=with_copy) is not None
    assert audits == []


# An rsync option the reader does not model may take the next word as its value, so
# the reader cannot know which word is the remote shell: any such option refuses.
_RSYNC_UNMODELED = [
    "rsync --log-file-format -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync --skip-compress -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync --usermap -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync --groupmap -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync --some-future-option -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync -a --log-file-format='%n' -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync -aY -e 'ssh -F none -p 1053' . localhost:/b",
    "rsync --verbose=1 -e 'ssh -F none -p 1053' . localhost:/b",
]


@pytest.mark.parametrize(
    "command",
    [
        *named_cases(
            "test_a_listed_port_on_another_loopback_address_stays_refused",
            "command",
            _OTHER_LOOPBACK_SPELLINGS,
        ),
        *named_cases(
            "test_an_unmodeled_rsync_option_keeps_the_refusal", "command", _RSYNC_UNMODELED
        ),
    ],
)
def test_a_connection_the_reader_cannot_place_on_loopback_stays_refused(home, audits, command):
    _list_ports(home, [1053])
    assert fwd.loopback_ports(command) is None
    assert _rule_of(command) == _RULE
    assert audits == []


def test_modeled_rsync_options_are_still_read(home, audits):
    _list_ports(home, [1053])
    command = "rsync -a --delete --progress --partial -e 'ssh -F none -p 1053' ./a/ localhost:/b/"
    assert _rule_of(command) is None
    assert len(audits) == 1


# rsync splits its remote-shell string on plain spaces only, with quote rules of its
# own, so a tab, newline or other whitespace, a quote or a backslash in it could make
# rsync hand ssh other words than the reader sees: ``-iX<TAB>-p<TAB>1053`` is one ssh
# word to rsync and ssh connects to port 22. Only plain space-separated words are read.
_RSYNC_SHELL_SPLIT = [
    "rsync -e 'ssh -F none -iX\t-p\t1053' payload localhost:/tmp/x",
    "rsync -e 'ssh\t-F\tnone\t-p\t1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -p 1053\t' payload localhost:/tmp/x",
    "rsync '-essh -F none -iX\t-p\t1053' payload localhost:/tmp/x",
    "rsync --rsh='ssh -F none -iX\t-p\t1053' payload localhost:/tmp/x",
    "rsync --rsh 'ssh -F none -iX\t-p\t1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\n-p\n1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\r-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\v-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\f-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\x1f-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\x85-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\u00a0-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\u2003-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -iX\u3000-p 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -p 1053\u2028' payload localhost:/tmp/x",
    "rsync -e \"ssh -F none -p '1053'\" payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -p \"1053\"' payload localhost:/tmp/x",
    "rsync -e \"ssh -F none -o 'Port 1053'\" payload localhost:/tmp/x",
    "rsync -e \"'ssh' -F none -p 1053\" payload localhost:/tmp/x",
    "rsync --rsh=\"ssh -F none -p '1053'\" payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -p\\ 1053' payload localhost:/tmp/x",
    "rsync -e 'ssh -F none -p 1053 \\' payload localhost:/tmp/x",
]


@pytest.mark.parametrize(
    "command",
    [
        *named_cases(
            "test_a_port_longer_than_five_digits_keeps_the_refusal",
            "command",
            _LONGER_THAN_FIVE_DIGITS,
        ),
        *named_cases(
            "test_an_rsync_remote_shell_rsync_splits_differently_is_refused",
            "command",
            _RSYNC_SHELL_SPLIT,
        ),
    ],
)
def test_a_port_the_reader_cannot_read_exactly_stays_refused(home, audits, command):
    _list_ports(home, [1053])
    assert fwd.exempt_ports(command, frozenset({1053})) is None
    assert _rule_of(command) == _RULE
    assert audits == []


def test_plain_spaces_in_the_rsync_remote_shell_are_still_read(home, audits):
    _list_ports(home, [1053])
    command = (
        "rsync -a -e '  ssh   -F none   -p 1053  -o StrictHostKeyChecking=no ' ./a/ localhost:/b/"
    )
    assert _rule_of(command) is None
    assert len(audits) == 1


# The host of a scp/sftp/rsync operand ends at its first host/path colon; a later
# ``@localhost`` is part of the path, so the connection goes to the first host.
_HOST_IN_PATH = [
    "scp -F none -P 2222 u@{host}:p@localhost:f .",
    "scp -F none -P 2222 . u@{host}:dir/u@localhost:f",
    "rsync -e 'ssh -F none -p 2222' u@{host}:p@localhost:f .",
    "sftp -F none -P 2222 u@0:p@localhost",
    "sftp -F none -P 2222 u@{host}:p@localhost",
    "sftp -F none -P 2222 'u@{host}:/x@[::1]'",
    "sftp -F none -P 2222 '{host}:/x@[::1]'",
    "sftp -F none -P 2222 'u@{host}/x@[::1]'",
    "scp -F none scp://u@{host}@localhost:2222/f .",
]


@pytest.mark.parametrize("host", ["somehost", "own"])
@pytest.mark.parametrize("template", _HOST_IN_PATH)
def test_a_loopback_name_in_the_path_is_not_the_host(home, audits, template, host):
    name = security.socket.gethostname().strip().lower() if host == "own" else host
    command = template.format(host=name)
    unlisted = _rule_of(command)
    _list_ports(home, [2222])
    assert fwd.loopback_ports(command) is None
    assert _rule_of(command) == unlisted
    if host == "own":
        assert unlisted == _RULE
    assert audits == []


def test_a_failing_sel_append_keeps_the_refusal(home, monkeypatch):
    """The real SEL with its append failing: the audit is critical, so it refuses."""
    from kiro_crew import sel as sel_mod

    _list_ports(home, [1053])
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False, raising=False)
    sel_mod.SecurityEventLog(base_dir=home / "sel", sync=True)

    def _disk_full(self, lines, *, expect=None):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sel_mod.SecurityEventLog, "_append_lines_locked", _disk_full)
    monkeypatch.setattr(deny_gate, "_emit_deny_event", lambda *a, **k: None)
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE


def test_a_failed_audit_keeps_the_refusal(home, monkeypatch):
    _list_ports(home, [1053])
    monkeypatch.setattr(deny_gate, "_emit_deny_exception_event", lambda *a, **k: False)
    monkeypatch.setattr(deny_gate, "_emit_deny_event", lambda *a, **k: None)
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE


def test_the_real_audit_names_the_port_and_rule(home, monkeypatch):
    _list_ports(home, [1053])
    log = MagicMock()
    monkeypatch.setattr(deny_gate, "sel", lambda: log)
    assert is_denied("ssh -F none -p 1053 localhost") is None
    event = log.log.call_args.args[0]
    assert log.log.call_args.kwargs == {"critical": True}
    assert event.event_type == "deny_exception"
    assert event.metadata["mechanism"] == fwd.MECHANISM
    assert event.metadata["port"] == "1053"
    assert event.metadata["rule"] == _RULE
    assert "port=1053" in event.resources


def test_a_raising_audit_keeps_the_refusal(home, monkeypatch):
    _list_ports(home, [1053])

    def _broken():
        raise OSError("log unavailable")

    monkeypatch.setattr(deny_gate, "sel", _broken)
    monkeypatch.setattr(deny_gate, "_emit_deny_event", lambda *a, **k: None)
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE


def test_a_governance_pin_keeps_the_rule_on(home, audits, monkeypatch):
    _list_ports(home, [1053])
    monkeypatch.setattr(
        security.denied_rules, "pinned_builtin_command_ids_for_snapshot", lambda: {_RULE}
    )
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE
    assert audits == []


# ── The list itself ──


@pytest.mark.parametrize("value", [22, 0, 65536, -1, True, 1053.0, "1053", "abc", None])
def test_a_bad_entry_empties_the_whole_list(value):
    assert fwd.ports_from_state({fwd.PORTS_KEY: [1053, value]}) == frozenset()


@pytest.mark.parametrize("value", ["1053", {"1053": True}, 1053])
def test_a_list_that_is_not_a_list_is_empty(value):
    assert fwd.ports_from_state({fwd.PORTS_KEY: value}) == frozenset()


@pytest.mark.parametrize("value", [22, "22", 0, 70000, "x", True, "1e3"])
def test_parse_port_refuses(value):
    with pytest.raises(ValueError):
        fwd.parse_port(value)


def test_parse_port_accepts():
    assert fwd.parse_port(1053) == 1053
    assert fwd.parse_port("2223") == 2223


def test_a_malformed_file_fails_closed(home, audits):
    (home / "denied_commands.json").write_text("{not json", encoding="utf-8")
    assert fwd.configured_ports() == frozenset()
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE


def test_a_file_listing_port_22_fails_closed(home, audits):
    _list_ports(home, [1053, 22])
    assert _rule_of("ssh -F none -p 1053 localhost") == _RULE
    assert _rule_of("ssh -F none -p 22 localhost") == _RULE


def test_the_refusal_names_the_owner_command_not_a_settings_toggle(home):
    note = security._SELF_PROTECTION_FLOOR_NOTES[_RULE]
    assert "kirocrew security ssh-ports add <port>" in note
    assert "Settings" not in note
    verdict = is_denied("ssh -p 2222 localhost")
    assert verdict is not None and "kirocrew security ssh-ports add" in verdict


# ── Who may write the list ──


def _cli(action: str, port: str = "") -> argparse.Namespace:
    return argparse.Namespace(sec_action="ssh-ports", ssh_ports_action=action, port=port)


def test_the_cli_refuses_inside_agent_confinement(home, monkeypatch):
    from kiro_crew import cli_security_ssh_ports, sandbox_launch_mark

    monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: True)
    monkeypatch.setattr(cli_security_ssh_ports, "sel", MagicMock())
    with pytest.raises(SystemExit):
        cli_security_ssh_ports.ssh_ports_cmd(_cli("add", "1053"))
    assert not (home / "denied_commands.json").exists()


def test_the_cli_refuses_under_cgroup_confinement(home, monkeypatch):
    from kiro_crew import cli_security_ssh_ports, sandbox_launch_mark, sandbox_unavailable

    monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: False)
    monkeypatch.setattr(sandbox_unavailable, "agent_confinement_evidence", lambda: "agent slice")
    monkeypatch.setattr(cli_security_ssh_ports, "sel", MagicMock())
    with pytest.raises(SystemExit):
        cli_security_ssh_ports.ssh_ports_cmd(_cli("add", "1053"))
    assert not (home / "denied_commands.json").exists()


def test_the_owner_cli_adds_lists_and_removes(home, monkeypatch, capsys):
    from kiro_crew import cli_security_ssh_ports

    monkeypatch.setattr(cli_security_ssh_ports, "_confined", lambda: False)
    monkeypatch.setattr(cli_security_ssh_ports, "sel", MagicMock())
    cli_security_ssh_ports.ssh_ports_cmd(_cli("add", "1053"))
    assert fwd.configured_ports() == frozenset({1053})
    cli_security_ssh_ports.ssh_ports_cmd(_cli("list"))
    assert "1053" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli_security_ssh_ports.ssh_ports_cmd(_cli("add", "22"))
    cli_security_ssh_ports.ssh_ports_cmd(_cli("remove", "1053"))
    assert fwd.configured_ports() == frozenset()


def test_the_cli_holds_the_cross_process_lock_while_it_reads_and_writes(home, monkeypatch):
    """Two writers in two processes must not both read the old list and lose one update."""
    import threading

    from kiro_crew import cli_security_ssh_ports
    from kiro_crew.config.loader_document import try_config_write_lock

    monkeypatch.setattr(cli_security_ssh_ports, "_confined", lambda: False)
    monkeypatch.setattr(cli_security_ssh_ports, "sel", MagicMock())
    real = fwd.ports_from_state
    seen: list[bool] = []

    def probe(state):
        if not seen:
            result: list[bool] = []

            def other_writer() -> None:
                with try_config_write_lock(home / "denied_commands.json") as locked:
                    result.append(locked)

            worker = threading.Thread(target=other_writer)
            worker.start()
            worker.join(timeout=10)
            assert not worker.is_alive()
            seen.extend(result)
        return real(state)

    monkeypatch.setattr(fwd, "ports_from_state", probe)
    cli_security_ssh_ports.ssh_ports_cmd(_cli("add", "1053"))
    assert seen == [False]
    assert real(json.loads((home / "denied_commands.json").read_text())) == frozenset({1053})
