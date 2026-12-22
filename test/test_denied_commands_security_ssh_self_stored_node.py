"""Tests for a stored script the ssh-to-self floor reads as data: a ``node`` runner,
a ``cd`` before the pair, and ``head`` / ``tail`` count filters after it.

An agent writes a small program with ``cat > F <<'EOF'`` and runs it on the next
line, often after ``cd "$DIR" &&`` and with ``| head -2`` on its output. The floor
already read a ``cat > F`` body that ``python F`` runs as data. The same body run
by ``node F`` was argv, so JavaScript such as ``v * u('w')`` and ``(h += 1) | 0``
read as a glob verb naming ``ssh`` and its target. The floor reads no ``node -e``
program, so a body ``node`` runs is no more its business than one ``python`` runs.
Every body a shell could run stays argv, and so does every line whose pipes,
substitutions or extra commands could carry the body or the file to a shell.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
from kiro_crew.security import argv_floor as _argv_floor

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"
_SSH = "ssh -p 22 localhost id"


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


#: The command from the bug report: a JavaScript file written with a quoted heredoc
#: after a ``cd "$VAR" &&``, then run by ``node`` with ``| head -2`` on its output.
_REPORTED = (Path(__file__).parent / "fixtures" / "ssh_self_stored_node_report.txt").read_text(
    encoding="utf-8"
)


@pytest.mark.parametrize(
    "cmd",
    [
        pytest.param(_REPORTED, id="reported-valori-mjs"),
        # The smallest body that tripped the floor: a ``*`` word, then a word the
        # walk could not rule out as this machine.
        "cat > v.mjs <<'EOF'\n* N.w\nEOF\nnode v.mjs",
        "cat > v.mjs <<'EOF'\nx = (h += 1) | 0; y = v * 0\nEOF\nnode v.mjs",
        "cat > v.mjs <<'EOF'\nn = a * localhost\nEOF\nnode v.mjs | head -2",
        "cd \"$KIROCREW_SCRATCH\" && cat > v.mjs <<'EOF'\n* N.w\nEOF\nnode v.mjs | head -2",
        "cd /w && cat > v.mjs <<'EOF'\n* 0\nEOF\nnode v.mjs | tail -n 5",
        "cat > v.mjs <<'EOF'\n* 0\nEOF\nnode v.mjs | head -n 20 | tail -3",
        # The same shapes with the Python runner the floor already read.
        "cd /w && cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py | head -2",
    ],
)
def test_stored_script_body_is_data(cmd, _floor_monkeypatch):
    """A body ``cat > F`` stores and the next command runs as ``node F`` or
    ``python F``, after a plain or quoted-variable ``cd`` and before count filters,
    is the program that runner reads, so it is data.

    Every dotted name reads as this machine here, as an unresolved name (``N.w``)
    does on a real host, so no body word can pass by being judged remote."""
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: True)
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell reads the body.
        f"bash <<'EOF'\n{_SSH}\nEOF",
        f"sh -s <<'EOF'\n{_SSH}\nEOF",
        f"cat <<'EOF' | sh\n{_SSH}\nEOF",
        f"cat <<'EOF' | bash\n{_SSH}\nEOF",
        f"cd /w && bash <<'EOF'\n{_SSH}\nEOF",
        # An unquoted body bash expands.
        "cat > v.mjs <<EOF\n$(ssh localhost id)\nEOF\nnode v.mjs",
        "cat > v.mjs <<EOF\n`ssh localhost id`\nEOF\nnode v.mjs | head -2",
        # A command after the body or after the runner.
        f"cat > v.mjs <<'EOF'\nx\nEOF\n{_SSH}",
        f"cat > v.mjs <<'EOF'\nx\nEOF\nnode v.mjs\n{_SSH}",
        f"cat > v.mjs <<'EOF'\nx\nEOF\nnode v.mjs | head -2\n{_SSH}",
        # The file or the runner's output reaches a shell.
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nbash v.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nsh v.mjs | head -2",
        f"cat > v.sh <<'EOF'\n{_SSH}\nEOF\n. v.sh",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | sh",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | head -2 | sh",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs || bash v.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | xargs -I{{}} sh -c {{}}",
        # Not the plain runner, file or filter.
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode -e x v.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode w.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs x",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\n/tmp/x/node v.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs > out.txt",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | head v.mjs",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | head -2 > out",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | head -2 '|'",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs |& head -2",
        f"cat >> v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"tee v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        # Any ``cd`` but a plain path or one double-quoted variable.
        f"cd $X && cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"cd \"$(pwd)\" && cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"cd \"${{X}}\" && cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"cd \"$X/y\" && cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"cd /w; cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        f"cd /a && cd /b && cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs",
        # The quoted-variable ``cd`` is read only before a stored pair.
        f"cd \"$X\" && bash <<'EOF'\n{_SSH}\nEOF",
        # Plain ssh, scp and rsync to this machine.
        "ssh localhost id",
        "scp f localhost:/tmp/",
        "rsync -a f 127.0.0.1:/tmp/",
    ],
)
def test_body_or_line_a_shell_can_run_stays_refused(cmd):
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        # A substitution carries the body; the view must not blank it.
        f"eval \"$(cat <<'EOF'\n{_SSH}\nEOF\n)\"",
        f"bash -c \"$(cat <<'EOF'\n{_SSH}\nEOF\n)\"",
        f"cat > v.mjs <<'EOF'\n{_SSH}\nEOF\nnode v.mjs | head -$(id -u)",
    ],
)
def test_view_keeps_a_body_a_substitution_can_carry(cmd):
    """The data view leaves such a line as typed, so every check reads it as before."""
    assert _argv_floor._heredoc_data_view(cmd, python_programs=True) == cmd


def test_pipe_in_a_trailing_comment_keeps_the_body():
    """Every ``|`` outside the bodies is counted, a commented one too (GPT 6.1 F1).

    A trailing ``# node | preview`` adds a pipe no count filter reads from, so the
    view keeps the body and the floor reads it as before this change: a visible
    false denial that dropping the comment clears. The count stays raw on purpose:
    telling a comment's ``#`` from a word's is the shell reader's job, and a second
    reading of it here is the kind that once failed open (``_opens_comment``)."""
    cmd = "cat > v.mjs <<'EOF'\nn = a * localhost;\nEOF\nnode v.mjs | head -2 # node | preview"
    assert _argv_floor._heredoc_data_view(cmd, python_programs=True) == cmd
    bare = cmd.split(" #", 1)[0]
    assert _argv_floor._heredoc_data_view(bare, python_programs=True) != bare
