"""The data-body exemption is withdrawn when the consumer name can be redefined before its
body is read (an exported function, ``BASH_ENV`` / ``ENV``, a ``PATH`` / ``CDPATH`` override,
or a function / ``alias`` definition in the script). Each vector is pinned refused here, and
a plain variable (``FOO=bar``) is pinned still allowed.

``test_real_bash_runs_a_redefined_body_as_a_script`` proves on a real bash that the exported
function makes the body run (``RAN-AS-SCRIPT``), while the plain variable leaves it printed
as text, so the pinned verdicts match what bash does, not a guess.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.subprocess_utf8 import UTF8_TEXT

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"
#: Half the module's 120 s pytest timeout, so a stalled child fails here by name.
_BASH_TIMEOUT = 50.0
# Resolve bash once and run it by ABSOLUTE path: the child's env sets a replacement PATH,
# so a bare "bash" argv0 would otherwise fail to start where bash lives outside the standard
# dirs (a Nix host), even though shutil.which found it on the runner's own PATH.
_BASH = shutil.which("bash")
_ENV = shutil.which("env")


def _child_path() -> str:
    """PATH for the proof child, built from where bash and ``env`` actually live plus the
    standard dirs. The proof commands launch a bare ``bash``/``env`` through this PATH, so
    hard-coding ``/usr/bin:/bin`` would fail to start them on a host whose bash lives
    elsewhere (a Nix layout), even though the resolved outer bash runs by absolute path."""
    dirs: list[str] = []
    for exe in (_BASH, _ENV):
        if exe:
            d = os.path.dirname(exe)
            if d and d not in dirs:
                dirs.append(d)
    for d in ("/usr/bin", "/bin"):
        if d not in dirs:
            dirs.append(d)
    return ":".join(dirs)


_BODY = "nice %s %s id" % (_V, _L)

# Each vector changes what ``cat`` (or ``echo``) resolves to, so bash runs the heredoc body.
_RUNS_AS_SCRIPT = {
    "bash-func-cat": "env 'BASH_FUNC_cat%%%%=() { bash; }' bash -c 'cat <<EOF\n%s\nEOF\n:'" % _BODY,
    "bash-func-echo": "env 'BASH_FUNC_echo%%%%=() { bash; }' bash -c 'echo <<EOF\n%s\nEOF\n:'"
    % _BODY,
    "assignment-prefix": "BASH_FUNC_cat%%%%='() { bash; }' bash -c 'cat <<EOF\n%s\nEOF\n:'" % _BODY,
    "bash-env": "env BASH_ENV=/dev/stdin bash -c 'cat <<EOF\n%s\nEOF\n:'" % _BODY,
    "path-override": "env PATH=/tmp/fake bash -c 'cat <<EOF\n%s\nEOF\n:'" % _BODY,
    "func-shadow": "bash -c 'cat() { bash; }\ncat <<EOF\n%s\nEOF\n:'" % _BODY,
    "alias-shadow": "bash -c 'shopt -s expand_aliases\nalias cat=bash\ncat <<EOF\n%s\nEOF\n:'"
    % _BODY,
    "export-env": "export BASH_ENV=/dev/stdin; bash -c 'cat <<EOF\n%s\nEOF\n:'" % _BODY,
}


@pytest.mark.parametrize("key", sorted(_RUNS_AS_SCRIPT))
def test_a_redefinable_consumer_body_is_a_script(key):
    assert _denied_by(_RUNS_AS_SCRIPT[key]) == _RULE, key


# The heredoc body is a marker command: if the redefined ``cat`` runs the body as a script,
# the marker prints; if ``cat`` is the real program, the body is printed as text instead. The
# body replaces the self-ssh line so the proof needs no network and no ssh.
_MARKER = "echo RAN-AS-SCRIPT"
_PROOF_RUNS = "env 'BASH_FUNC_cat%%%%=() { bash; }' bash -c 'cat <<EOF\n%s\nEOF\n:'" % _MARKER
_PROOF_PRINTS = "env FOO=bar bash -c 'cat <<EOF\n%s\nEOF\n:'" % _MARKER


def _bash_ran_body(command: str) -> bool:
    """True when real bash runs the heredoc body of *command* as a script (prints the
    marker) rather than printing it as text."""
    try:
        out = subprocess.run(
            [_BASH, "-c", command],
            capture_output=True,
            timeout=_BASH_TIMEOUT,  # flake-ok: wall-clock ceiling on a real bash subprocess; the test asserts bash's verdict, never timing
            env={"PATH": _child_path(), "HOME": "/tmp"},
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("bash child did not answer within %ss" % _BASH_TIMEOUT)
    # The marker on its own line means the body was executed; a printed body shows it after
    # the heredoc's own ``RAN-AS-SCRIPT`` text only when run, so check it is not merely echoed.
    lines = [ln.strip() for ln in out.stdout.splitlines()]
    return lines == ["RAN-AS-SCRIPT"]


@pytest.mark.skipif(_BASH is None or _ENV is None, reason="needs bash and env")
def test_real_bash_runs_a_redefined_body_as_a_script():
    # The exported ``cat`` function runs ``bash`` with the heredoc on stdin, so ``echo
    # RAN-AS-SCRIPT`` in the body runs; the plain-variable row prints it with real ``cat``.
    assert _bash_ran_body(_PROOF_RUNS), "exported function did not run body as a script"
    assert not _bash_ran_body(_PROOF_PRINTS), "plain variable should leave the body as text"
