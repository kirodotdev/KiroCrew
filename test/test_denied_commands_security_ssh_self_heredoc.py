"""Tests for how the ssh-to-self floor reads a here-document body.

A body that no program on the line can run as a shell command line is data, so
the floor does not read it as argv: a Python edit script's ``n = a * localhost``
is not a glob verb naming ``ssh`` and its target. The floor reads bodies through the
self floor's ``_heredoc_data_view``, the one heredoc reader. A body that a shell, a wrapper,
an unknown program or a piped command could run stays argv, and so does every
body on a line the shared reader may misread (arithmetic, compound syntax, a
continuation in a tag or an unquoted body, a quoted or ``$`` tag, a second heredoc).
The reader models neither a ``\\r`` nor bash's join of a ``<<`` line that ends in a
backslash. On a line with either, this floor reads the whole line as it did before
the shared view, and never trusts a body blanked there.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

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
    "cmd",
    [
        # A Python edit script on stdin: a bare ``*`` (multiplication) before a
        # self-host word read as a glob verb naming ``ssh`` and its target.
        "python3 - <<'EOF'\nn = a * localhost\nEOF",
        "tee f <<'EOF' >/dev/null\nn = a * localhost\nEOF",
        # bash keeps a backslash-newline in a quoted-tag body literally and matches
        # the delimiter on the raw line, so cat prints the ssh line; nothing runs it.
        "cat <<'EOF'\ninert\\\ntext\nssh -p 22 localhost id\nEOF",
        # The tag word in a file name or a body sentence, in another case inside a
        # line, or a tag that is not ASCII letters: bash closes only on the tag line.
        "cat > release.md <<'MD'\nssh -p 22 localhost id\nMD",
        "cat > note.md <<'EOF'\nThe file ends at EOF.\nssh -p 22 localhost id\nEOF",
        "cat <<'EOF'\nssh -p 22 localhost id Eof\nEOF",
        # A body line that is the tag in another case: bash keeps the body open to
        # the tag as written, and the bodies are found on the words as written.
        "cat <<'EOF'\nEof\nssh -p 22 localhost id\nEOF",
        "cat <<'é'\nssh -p 22 localhost id\né",
        "cat <<'E-F'\nssh -p 22 localhost id\nE-F",
        "tee -a CHANGELOG.md <<'END-OF-ENTRY' >/dev/null\nssh -p 22 localhost id\nEND-OF-ENTRY",
        "cat > note.md <<'EOF.'\nssh -p 22 localhost id\nEOF.",
        # A redirect glued to an unquoted tag ends the tag.
        "cat <<EOF>note.md\nssh -p 22 localhost id\nEOF",
        "tee note.md <<EOF>/dev/null\nssh -p 22 localhost id\nEOF",
        # A continuation before the ``<<`` only joins the command line.
        "cat > note.md \\\n  <<'EOF'\nssh -p 22 localhost id\nEOF",
        # Finding B: a stored script whose own tab-indented ``<<-EOF`` closes on a
        # tabbed ``EOF``; the reader strips tabs only for a ``<<-`` tag, so the outer
        # quoted body stays open to its bare ``EOF`` and the store reads as data.
        "cat > scripts/upgrade.sh <<'EOF'\n#!/bin/sh\n"
        "\tcat <<-EOF\n\tssh -p 22 localhost id\n\tEOF\nEOF",
        "tee scripts/upgrade.sh <<'EOF' >/dev/null\n#!/bin/sh\n"
        "\tcat <<-EOF\n\tssh -p 22 localhost id\n\tEOF\nEOF",
    ],
)
def test_body_no_program_can_run_is_data(cmd):
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        "python3 -u - <<'PY'\nn = a * localhost\nPY",
        "python3 -u -B -s - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -u <<'EOF'\nn = a * localhost\nEOF",
    ],
)
def test_python_options_that_run_nothing_keep_the_body_data(cmd):
    """``-u``, ``-B`` and ``-s`` change buffering, ``.pyc`` writes and ``sys.path``,
    not which program reads the body, so the body is data as for a bare ``python3 -``."""
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A body that calls a function: bash would read ``[1] * 100 + [0] ...`` as a
        # ``*`` glob verb and ``[0]`` as the address ``0``.
        "python3 - <<'PY'\nfrom m.stats import f\nci = f([1] * 100 + [0] * 100, n=2000)\nprint(ci)\nPY",
        "python3 - <<'PY'\nx = f(a) * 0\nPY",
        "cd /w && python3 - <<'EOF'\nx = f(a) * localhost\nEOF",
        # A line bash would run as ssh is a Python syntax error here.
        "python3 <<'EOF'\nssh -p 22 localhost id\nEOF",
        "python3 -u -B -s - <<'EOF'\nssh -p 22 localhost id\nEOF",
        # A stored script that python runs is the same program.
        "cat > s.py <<'EOF'\nn = a * localhost\nos.system(n)\nEOF\npython3 s.py",
        # ``timeout DURATION`` runs the same Python on the same stdin, and a plain
        # path such as a virtualenv's ``bin/python`` names a Python too.
        "timeout 30s python3 - <<'PY'\nx = f(a) * 0\nPY",
        "/w/env/.venv/bin/python - <<'PY'\nx = f(a) * 0\nPY",
        "timeout 30s /w/env/.venv/bin/python - <<'PY'\nfrom m.stats import f\n"
        "ci = f([1] * 100 + [0] * 100, n=2000)\nprint(ci)\nPY",
        ".venv/bin/python3.12 -u - <<'PY'\nx = f(a) * localhost\nPY",
    ],
)
def test_python_program_on_stdin_is_data_whatever_it_calls(cmd):
    """Python reads the body as its program, so no shell runs a line of it. This floor
    judges no ``python -c`` program either (the next test), so a call in a ``python -``
    body is no more an ssh than the same call under ``-c``."""
    assert _denied_by(cmd) is None


def test_only_the_ssh_floor_takes_a_calling_python_body_as_data():
    """The mint and kill floors read a Python body for the product's own code, so the
    shared view keeps a body that calls something unless the ssh floor asks."""
    text = "timeout 30s python3 - <<'PY'\nx = f(a) * 0\nPY"
    assert _argv_floor._heredoc_data_view(text) == text
    assert _argv_floor._heredoc_data_view(text, python_programs=True) != text


def test_python_c_program_is_not_read_as_shell():
    """The floor reads no Python, so ``os.system`` under ``-c`` is allowed today. A
    ``python -`` body holding the same call is read the same way."""
    assert _denied_by("python3 -c 'import os; os.system(\"ssh -p 22 localhost id\")'") is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell, a script, ``-c``, or a wrapper other than ``timeout DURATION``.
        "timeout 30s bash <<'EOF'\nssh -p 22 localhost id\nEOF",
        "timeout 30s python3 runner.py <<'EOF'\nssh -p 22 localhost id\nEOF",
        "timeout 30s python3 -c x <<'EOF'\nssh -p 22 localhost id\nEOF",
        "timeout -k 5 30s python3 - <<'EOF'\nssh -p 22 localhost id\nEOF",
        "nice python3 - <<'EOF'\nssh -p 22 localhost id\nEOF",
        # A path that names no Python, or one bash expands or dequotes first.
        "/tmp/x/sh - <<'EOF'\nssh -p 22 localhost id\nEOF",
        "$VENV/bin/python - <<'EOF'\nssh -p 22 localhost id\nEOF",
        "./py'thon' - <<'EOF'\nssh -p 22 localhost id\nEOF",
        # A line that puts a shell at that path first.
        "ln -sf /bin/sh /tmp/b/python && /tmp/b/python - <<'EOF'\nssh -p 22 localhost id\nEOF",
        "cat > /tmp/b/python <<'EOF'\n#!/bin/sh\nEOF\n/tmp/b/python - <<'EOF'\nssh -p 22 localhost id\nEOF",
        # An unquoted body runs its substitution, and a pipe can carry output to a shell.
        "timeout 30s python3 - <<EOF\n$(ssh localhost id)\nEOF",
        "timeout 30s python3 - <<'EOF' | sh\nssh -p 22 localhost id\nEOF",
    ],
)
def test_a_body_no_python_reads_as_its_program_stays_argv(cmd):
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        "cd /w && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd repo/sub-dir.x && python3 -u - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w &&\ncat > release.md <<'MD'\nssh -p 22 localhost id\nMD",
    ],
)
def test_one_plain_cd_before_the_heredoc_keeps_the_body_data(cmd):
    """A ``cd`` with one plain path word, ended by ``&&``, only moves the directory the
    next command runs in, so that command's body is data as it would be alone."""
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py",
        "cat <<'EOF' > /tmp/x.py\nn = a * localhost\nEOF\npython3 -u /tmp/x.py",
        "cat >s.py <<'EOF' && python3 s.py\nn = a * localhost\nEOF",
        # A code line that holds the word is not a declaration, so the body stays data.
        "cat > s.py <<'EOF'\nn = a * localhost  # encoding unchanged\nEOF\npython3 s.py",
    ],
)
def test_stored_python_script_keeps_the_body_data(cmd):
    """A body ``cat > F`` stores and the next command runs as ``python F`` is the
    program that ``python`` reads, so it is data as the same body is under ``python -``."""
    assert _denied_by(cmd) is None


#: Common heredoc forms: (opener, prefix of each body line, closing line). ``<<-``
#: strips leading tabs from the body and the closing line.
_COMMON_FORMS = [
    ("<<'EOF'", "", "EOF"),
    ('<<"EOF"', "", "EOF"),
    ("<<-EOF", "\t", "\tEOF"),
    ("<<PY", "", "PY"),
    ("<<END_OF_SCRIPT", "", "END_OF_SCRIPT"),
]
_DATA_COMMANDS = ["cat {op}", "cat > s.txt {op}", "tee f {op} >/dev/null"]


def _common_form_rows() -> "list[str]":
    rows = []
    for op, prefix, close in _COMMON_FORMS:
        for program in _DATA_COMMANDS:
            for payload in ("ssh -p 22 localhost id", "n = a * localhost"):
                rows.append(f"{program.format(op=op)}\n{prefix}{payload}\n{close}")
        if not prefix:  # Python cannot parse a tab-indented body the reader hands it
            rows.append(f"python3 - {op}\nn = a * localhost\n{close}")
    # A body line that ends in a backslash, in a quoted-tag body.
    for program in _DATA_COMMANDS:
        op = "<<'EOF'"
        rows.append(f"{program.format(op=op)}\necho a \\\nb\nssh -p 22 localhost id\nEOF")
    rows.append("python3 - <<'EOF'\nx = 1 + \\\n2\nn = a * localhost\nEOF")
    return rows


@pytest.mark.parametrize("cmd", _common_form_rows())
def test_common_heredoc_forms_are_data(cmd):
    """Each common tag spelling and a quoted body with a backslash-newline, fed to
    ``cat``, ``cat > f``, ``tee f`` and ``python3 -``, is read as data."""
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A body with an unbalanced apostrophe BEFORE a self/ssh line, written to a
        # file or fed as a commit message. The reset ends the body's quote at the
        # closing line only; the in-body line stays data, so these are allowed --
        # bash writes the text, it runs nothing.
        "cat > docs/ssh.md <<'EOF'\nIt's how the self check is tested:\n"
        "ssh -p 22 localhost id\nEOF\ngit add docs/ssh.md",
        "git commit -F - <<'EOF'\nIt's a self-check note:\nssh -p 22 localhost id\nEOF",
    ],
)
def test_in_body_quote_then_ssh_line_stays_data(cmd):
    """An unbalanced quote in a here-document body, followed by an ssh-to-self line
    INSIDE that body, is data (a note written to a file, a commit message): bash
    runs none of it, and these are allowed on origin/main. The quote reset closes
    the body's quote at the closing line only, so the in-body line stays quoted and
    is never read as a command. This was refused before the reset was scoped to
    post-closing-line text (an earlier head), so it is red without that scoping.

    (An in-body ``kirocrew restart`` after a body apostrophe is NOT in this list: a
    separate self-restart path on origin/main already refuses it there, so head must
    keep refusing it to hold the 0-newly-allowed bar; it is not this change's to move.)"""
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell reads the body as its script.
        "bash <<'EOF'\nssh localhost id\nEOF",
        "sudo sh <<'EOF'\nssh localhost id\nEOF",
        "cat <<'EOF' | bash\nssh localhost id\nEOF",
        "source /dev/stdin <<'EOF'\nssh localhost id\nEOF",
        # The body is stdin to code that can run it.
        "python3 -c 'import os,sys; os.system(sys.stdin.read())' <<'EOF'\nssh localhost\nEOF",
        "perl -e 'system(<STDIN>)' <<'EOF'\nssh localhost\nEOF",
        "python3 runner.py <<'EOF'\nssh localhost\nEOF",
        # The body is written to a file that a shell then runs.
        "cat > x.sh <<'EOF'\nssh localhost id\nEOF\nbash x.sh",
        "cat > x.sh <<'EOF'\nssh localhost id\nEOF\n./x.sh",
        # An unquoted body runs its substitutions, even for ``cat``.
        "cat <<EOF\n$(ssh localhost id)\nEOF",
        "cat <<EOF\n`ssh localhost id`\nEOF",
        # A real ssh command outside the body.
        "python3 - <<'EOF'\nprint(1)\nEOF\nssh localhost id",
    ],
)
def test_body_a_program_can_run_stays_argv(cmd):
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        # The heredoc command is piped.
        "cat <<'EOF' | cat\nssh -p 22 localhost id\nEOF",
        # Two heredocs on one line.
        "cat <<'A'\nx\nA\ncat <<'B'\nssh -p 22 localhost id\nB",
        # An ANSI-C quoted tag.
        "cat <<$'EOF'\ninert\nEOF\nssh -p 22 localhost id",
        # Arithmetic: bash reads ``<<`` as a left shift and runs the ssh line.
        "((cat<<z))\nssh -p 22 localhost id\nz",
        # A continuation in a tag or in an unquoted-tag body can change the tag or the
        # delimiter, so it keeps the bodies.
        "cat <<EO\\\nF\ninert\nEOF\nssh -p 22 localhost id",
        "cat <<EOF\nEO\\\nF\nssh -p 22 localhost id\nEOF",
        # A ``\r`` anywhere: the reader drops it from a tag but not from the closing
        # line, where bash keeps it, so it can blank a line bash runs.
        "cat <<'EOF'\r\nignored\r\nEOF\r\nssh -p 22 localhost id\n",
        "cat <<EOF\r\nignored\r\nEOF\r\nssh -p 22 localhost id\n",
        "cat <<-EOF\r\nignored\r\nEOF\r\nssh -p 22 localhost id\n",
        "tee f <<'EOF'\r\nignored\r\nEOF\r\nssh -p 22 localhost id\n",
        "cd . && cat <<'EOF'\r\nignored\r\nEOF\r\nssh -p 22 localhost id\n",
        "cat > release.md <<'MD'\r\nssh -p 22 localhost id\r\nMD\r\n",
        "cat <<EOF>note.md\r\nssh -p 22 localhost id\r\nEOF\r\n",
        # A body line that is the tag in another case: bash closes only on the tag as
        # written, so the bodies are found on the words as written, not lowered.
        "cat <<'EOF'\nn = a * localhost\neof\n> '\nEOF\nssh -p 22 localhost id\n# '",
        "cat <<\"EOF\"\nn = a * localhost\neof\n> '\nEOF\nssh -p 22 localhost id\n# '",
        "cat <<EOF\nn = a * localhost\neof\n> '\nEOF\nssh -p 22 localhost id\n# '",
        "cat <<-EOF\nn = a * localhost\neof\n> '\nEOF\nssh -p 22 localhost id\n# '",
        "tee f <<'EOF'\nn = a * localhost\neof\n> '\nEOF\nssh -p 22 localhost id\n# '",
        "cat <<'EOF'\nn = a * localhost\neof\n< '\nEOF\nssh -p 22 localhost id\n# '",
        "cat <<'EOF'\nn = a * localhost\neof\n2> '\nEOF\nssh -p 22 localhost id\n# '",
        # An opener line that ends in a backslash: the reader does not model bash's
        # join, so this floor keeps its own reading of the whole line (what it did on
        # origin/main) and does not trust a blanked body. A single-backslash
        # continuation, an escaped ``\\``, or a ``\`` in a comment all stay refused.
        "tee -a notes.md <<'EOF' \\\n  >/dev/null\nssh -p 22 localhost id\nEOF",
        "cat > f <<'EOF' \\\n  2>/dev/null\nssh -p 22 localhost id\nEOF",
        "tee -a notes.md <<'EOF' \\\r\n  >/dev/null\r\nssh -p 22 localhost id\r\nEOF\r\n",
        "cat <<'EOF' x\\\\\nEOF\nssh -p 22 localhost id\nEOF",
        "cat <<'EOF' # \\\nEOF\nssh -p 22 localhost id\nEOF",
        "cat <<'EOF' \\\n| bash\nssh -p 22 localhost id\nEOF",
        "tee f <<'EOF' \\\n| sh\nssh -p 22 localhost id\nEOF",
        "cat <<'EOF' \\\n; bash x\nssh -p 22 localhost id\nEOF",
        # A wrapper, an assignment prefix, or Python running code it was given.
        "env python3 - <<EOF\nssh -p 22 localhost id\nEOF",
        "A=1 python3 - <<EOF\nssh -p 22 localhost id\nEOF",
        "python3 -c x <<EOF\nssh -p 22 localhost id\nEOF",
        "python3 -m x <<EOF\nssh -p 22 localhost id\nEOF",
        "python3 -c x - <<'EOF'\nssh -p 22 localhost id\nEOF",
        # The reader blanks a ``python`` body only for a ``python [-]`` with no
        # option but ``-u``, ``-B`` or ``-s`` that is the only command on the line
        # or follows one plain ``cd <path> &&``, or a ``cat > F`` body the next and
        # last command runs as such a ``python F`` (after at most one plain ``cd``,
        # see test_denied_commands_security_ssh_self_stored_node.py), so another
        # option, any other ``cd``, another store or file, a second command and a
        # stored body whose first two lines may declare an encoding all keep the body.
        "cat >> s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py",
        "tee s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 t.py",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py x",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\nbash s.py",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 -I s.py",
        "cat > s.py <<'EOF' ; python3 s.py\nn = a * localhost\nEOF",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py > out.txt",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 s.py; # done",
        "python3 -c x - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -m foo - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -i - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -I - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -uc x - <<'EOF'\nn = a * localhost\nEOF",
        "python3 -u s.py <<'EOF'\nn = a * localhost\nEOF",
        "cd $X && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w; rm x && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w; python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w* && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd '/w' && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w || python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w 2>x && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /a && cd /b && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "\\cd /w && python3 - <<'EOF'\nn = a * localhost\nEOF",
        "cd /w && bash <<'EOF'\nssh -p 22 localhost id\nEOF",
        "cat > s.py <<'EOF'\nn = a * localhost\nEOF\npython3 -c x s.py",
        "cat > s.py <<'EOF'\n# coding: latin-1\nn = a * localhost\nEOF\npython3 s.py",
        # Lowered, ``EOF`` closes the ``Eof`` store early; bash closes at ``Eof`` and
        # runs the ssh line.
        "cat > s.py <<'Eof'\nEOF\npython3 s.py\nEof\nssh -p 22 localhost id",
        "cat > s.py <<'Eof'\nEOF\ncat <<'x'\nEof\nssh -p 22 localhost id\nx",
        # A brace outside the bodies.
        "cat ${f} <<'EOF'\nssh -p 22 localhost id\nEOF",
        # A ``<<`` inside quotes still counts: the line holds two.
        "cat '<<' <<'EOF'\nssh -p 22 localhost id\nEOF",
        # Lowered, ``EOF`` closes the ``Eof`` body early and a second heredoc seems to
        # swallow the ssh line; bash closes at ``Eof`` and runs it.
        "cat <<'Eof'\nEOF\ncat <<'x'\nEof\nssh -p 22 localhost id\nx",
        # An unquoted body holds a ``$``.
        "cat <<EOF\n$x\nssh -p 22 localhost id\nEOF",
    ],
)
def test_line_the_reader_may_misread_keeps_bodies_as_argv(cmd):
    assert _denied_by(cmd) == _RULE


@pytest.mark.parametrize(
    "cmd,rule",
    [
        # A quoted-tag shell-run body holds the self command, then a comment line that
        # opens a single quote. The floor refuses: the reset reading closes the body's
        # open quote, so the comment's quote pairs with nothing and the restart on the
        # line after the body stays visible rather than being buried in a quoted blob.
        (
            "bash <<'EOF'\n# '\nkirocrew restart\necho \"it's\"\nEOF",
            "self-protection-restart",
        ),
        # The two readings are evaluated INDEPENDENTLY, so the protected-branch push
        # the eval join carries is seen: a body whose own line is a single quote used
        # to pair across the closing EOF and hide ``git push origin main``. No token
        # stream is concatenated, so the push payload is walked at its own length.
        (
            "eval 'git' 'push origin main'\ncat <<EOF\n'\nEOF\n# '",
            "git-publish-push-protected-branch-name",
        ),
        # A genuine here-document whose body leaves a quote open, then a self-ssh on the
        # line after the closing tag. The reset reading reads that line unquoted, as bash
        # runs it, so the ssh-to-self is denied.
        (
            "cat <<EOF\nit's\nEOF\nssh -p 22 localhost id\n# '",
            _RULE,
        ),
        # A self-restart BETWEEN two here-documents. The apostrophe in body A and the
        # one in body B pair across the closing line of A in the as-written reading, so
        # the restart on the line between the two bodies is buried. The reset removes
        # BOTH bodies, so the restart is read as the command bash runs.
        (
            "cat <<A\nit's\nA\nkirocrew restart\ncat <<B\nok'\nB",
            "self-protection-restart",
        ),
        # The same two-body shape with a self-ssh between the bodies.
        (
            "cat <<A\nit's\nA\nssh -p 22 localhost id\ncat <<B\nok'\nB",
            _RULE,
        ),
        # Three bodies: a self-restart sits between the first and second, and the third
        # body's double quote would pair across its own closing line. Removing every
        # body leaves the restart visible.
        (
            "cat <<A\nit's\nA\nkirocrew restart\ncat <<B\nok'\nB\necho hi\ncat <<C\nx\"\nC",
            "self-protection-restart",
        ),
    ],
)
def test_heredoc_reset_is_additive_and_denies_buried_commands(cmd, rule):
    """The quote-reset reading is a SECOND, independent pass of the floor: a command is
    refused when the as-written reading OR the reset reading refuses. The as-written
    reading is byte-identical to origin/main, so the reset can only ADD a denial -- here
    it adds the restart, push or ssh-to-self a pairing quote would otherwise bury.

    The self-restart and git-publish floors read their id from the verdict's diagnostic
    line, not through the catalog pattern map, so the id substring is asserted directly."""
    verdict = security.is_denied(cmd)
    assert verdict is not None, cmd
    assert f"rule={rule}" in verdict, verdict


@pytest.mark.parametrize(
    "cmd,rule",
    [
        # A shell-run here-document inside a ``bash -c`` payload. The reset reading
        # removes the body, so only the as-written reading sees the restart in it. Both
        # readings must descend into the nested payload: a dedup shared between them let
        # the reset reading claim the payload first and the as-written reading skip it.
        ("bash -c 'bash <<EOF\nkirocrew restart\nEOF'", "self-protection-restart"),
        ('bash -c "bash <<EOF\nkirocrew restart\nEOF"', "self-protection-restart"),
        # The same body in a command substitution and a process substitution.
        ("$(bash <<EOF\nkirocrew restart\nEOF\n)", "self-protection-restart"),
        ("cat <(bash <<EOF\nkirocrew restart\nEOF\n)", "self-protection-restart"),
    ],
)
def test_both_readings_walk_every_nested_payload(cmd, rule):
    """Each reading descends into every nested payload on its own, so a self command
    in a nested shell-run body is still refused by the as-written reading."""
    verdict = security.is_denied(cmd)
    assert verdict is not None, cmd
    assert f"rule={rule}" in verdict, verdict


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell-run here-document inside a ``bash -c`` / ``sh -c`` payload: the inner
        # shell runs the body, so the ssh line in it is a command.
        "bash -c 'bash <<EOF\nssh -p 22 localhost id\nEOF'",
        'bash -c "bash <<EOF\nssh -p 22 localhost id\nEOF"',
        "sh -c 'sh <<EOF\nssh -p 22 localhost id\nEOF'",
        # The same in a command substitution and a process substitution.
        "echo $(bash <<EOF\nssh -p 22 localhost id\nEOF\n)",
        "cat <(bash <<EOF\nssh -p 22 localhost id\nEOF\n)",
        # A payload whose later line, after a data body or a plain command, dials here.
        "bash -c 'cat <<EOF\nx\nEOF\nssh -p 22 localhost id'",
        "bash -c 'true\nssh -p 22 localhost id'",
        # A double-quoted ``$( )``, then an ssh bash runs: on a later line of a body (after
        # a CR here-document tag, a ``)`` in backticks or ``$[ ]``, a nested quote, a ``case``
        # or an alias that makes one), after a ``#``, in a quoted script, after ``&&`` or in
        # a ``trap`` word.
        'echo "$(date)" "$(true\nssh -p 22 localhost id)"',
        "echo \"$(cat <<'EOF'\r\nEOF\n)\nEOF\r\nssh -p 22 localhost id\n)\"",
        "echo \"$(echo `)` '`'\nssh -p 22 localhost id)\"",
        'echo "$(case x in x) echo hi >& esac;; y) true;; esac\nssh -p 22 localhost id\n)"',
        'echo "$(false && echo $[ 1 ) ]\nssh -p 22 localhost id)"',
        'echo "$(echo "$(: ")")"\nssh -p 22 localhost id)"',
        'echo "$(date)" # x"y\nssh -p 22 localhost id',
        'su -c "$(date)\nssh -p 22 localhost id"',
        'su -c "$(date)""\nssh -p 22 localhost id"',
        'shopt -s expand_aliases\nalias k=case\necho "$(k x in x)\nssh -p 22 localhost id;; esac)"',
        'shopt -s expand_ali\'\'ases\na\\lias k=case\necho "$(k x in x) a" ; b" ; ssh -p 22 localhost id ;; esac)"\ntrue',
        'echo "$(date)"; script -qc "true\nssh -p 22 localhost id"',
        'echo "$(date)"; su -c "ssh -p 22 localhost id"\ntrue',
        'echo "$(date)"&&sudo ssh -p 22 localhost id\ntrue',
        'trap "$(true) ssh -p 22 localhost id" EXIT\ntrue',
        # A body that prints the ssh program's path, and a script staged to a file and run.
        '"$(which ssh)" -p 22 localhost id\ntrue',
        'echo "$(date)"\necho ssh -p 22 localhost id > f\nsh f',
        # A glob bash runs, after a plain case whose pattern reads as a letter.
        'echo "$(date)"; case "$s" in *) break;; esac\n/usr/bin/s?h -p 22 localhost id',
    ],
    ids=[
        "bash-c-sq-heredoc",
        "bash-c-dq-heredoc",
        "sh-c-heredoc",
        "cmd-subst-heredoc",
        "proc-subst-heredoc",
        "later-line-after-data-body",
        "later-line-after-command",
        "dq-cmd-subst-later-line",
        "dq-cmd-subst-cr-heredoc-tag",
        "dq-cmd-subst-backtick-paren",
        "dq-cmd-subst-redirect-esac",
        "dq-cmd-subst-arith-bracket",
        "dq-cmd-subst-nested-quoted",
        "dq-cmd-subst-comment-quote",
        "dq-cmd-subst-wrapper-payload",
        "dq-cmd-subst-wrapper-quote-reopened",
        "dq-cmd-subst-alias-case",
        "dq-cmd-subst-alias-spelled",
        "dq-cmd-subst-then-wrapper-later-line",
        "dq-cmd-subst-then-wrapper-blank",
        "dq-cmd-subst-then-and-list",
        "dq-cmd-subst-word-goes-on",
        "dq-cmd-subst-prints-ssh-path",
        "dq-cmd-subst-staged-script",
        "glob-run-after-plain-case",
    ],
)
def test_ssh_on_a_later_line_of_a_nested_payload_is_refused(cmd):
    """A nested payload that spans lines is read as a command line of its own."""
    assert _denied_by(cmd) == _RULE, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # The ssh line sits in a body ``cat`` only prints: data, not a command.
        "bash -c 'cat <<EOF\nssh -p 22 localhost id\nEOF'",
        # A payload that dials a remote host.
        "bash -c 'bash <<EOF\nssh -p 22 far.example.com id\nEOF'",
        "bash -c 'true\nssh -p 22 far.example.com id'",
    ],
    ids=[
        "data-body-allowed",
        "remote-host-heredoc",
        "remote-host-later-line",
    ],
)
def test_nested_payload_data_body_and_remote_host_stay_allowed(cmd):
    assert security.is_denied(cmd) is None, cmd


@pytest.mark.parametrize(
    "cmd, refused",
    [
        # A payload written inside a body ``cat`` / ``tee`` only stores is data.
        ("cat > notes.md <<'EOF'\nbash -c 'true\nssh -p 22 localhost id'\nEOF", False),
        ("cat > notes.md <<EOF\nbash -c 'true\nssh -p 22 localhost id'\nEOF", False),
        ("tee notes.md <<'EOF'\nbash -c 'true\nssh -p 22 localhost id'\nEOF", False),
        # A body a shell runs, or one piped to a shell, is still read.
        ("bash <<'EOF'\nbash -c 'true\nssh -p 22 localhost id'\nEOF", True),
        ("cat <<'EOF' | bash\nbash -c 'true\nssh -p 22 localhost id'\nEOF", True),
        ("bash -c 'bash <<EOF\nssh -p 22 localhost id\nEOF'", True),
    ],
    ids=[
        "cat-quoted-tag",
        "cat-plain-tag",
        "tee-quoted-tag",
        "bash-runs-body",
        "body-piped-to-shell",
        "nested-shell-runs-body",
    ],
)
def test_nested_payload_inside_a_data_body_is_not_read(cmd, refused):
    """Nested payloads are found only outside the bodies no program on the line runs."""
    assert (_denied_by(cmd) == _RULE) is refused, cmd
    assert (security.is_denied(cmd) is None) is not refused, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # ``: $((1 << 2`` NL ``))`` is a left SHIFT whose span closes on the next line,
        # not a here-document. The text after it is a single-quoted echo argument bash
        # merely prints, so the self command inside the quotes never runs: ALLOWED.
        ": $((1 << 2\n))\necho 'Example:\n2\nkirocrew restart\n'",
        ": $((1 << 2\n))\necho 'Example:\n2\nssh -p 22 localhost id\n'",
        # The same shift with a ``;`` inside the quoted echo argument: still literal text
        # bash prints, since the quote opened by ``echo '`` closes at the ``'`` on the
        # final line. The arithmetic ``<<`` must not be read as a body whose quote reset
        # would wrongly expose the quoted line as a command.
        ": $(( 1 << 2\n))\necho '\n2\n; kirocrew restart\n# '",
        ": $(( 1 << 2\n))\necho '\n2\n; ssh -p 22 localhost id\n# '",
    ],
)
def test_arithmetic_shift_is_not_a_heredoc_and_is_allowed(cmd):
    """A ``<<`` the reader holds inside an open ``$(( ))`` is a left shift, not a body.
    The quote-reset skips such a fiction, so it does not reset the quote of a real
    command after the arithmetic and does not over-refuse an echo that only prints."""
    assert security.is_denied(cmd) is None, cmd


def test_argv_floor_imports_in_a_fresh_interpreter():
    """The ssh floor imports the self floor's heredoc view, and the facade's mirror refuses
    a name two owners bind to different objects, so the facade must still import whole."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": src}
    proc = subprocess.run(
        [sys.executable, "-c", "import kiro_crew.security.argv_floor"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "cmd",
    [
        # A ``#`` at the start of a line INSIDE a single-quoted argument is data, not a
        # comment: the quote opened by ``echo 'Heading`` closes at ``# end'``. The reset
        # reading must keep that quote, so the printed ``kirocrew restart`` example
        # stays inside the second quoted argument, as bash reads it.
        "cat <<EOF\nok\nEOF\necho 'Heading\n# end'\necho 'Example:\nkirocrew restart\n'",
        "cat <<EOF\nok\nEOF\necho 'Heading\n# end'\necho 'Example:\nssh -p 22 localhost id\n'",
        # A ``#`` inside a quoted argument next to a real here-document.
        "cat <<'EOF'\nok\nEOF\necho '# not a comment'\necho 'Example:\nkirocrew restart\n'",
        # bash closes a body only on the tag AS WRITTEN. An ``eof`` or ``Eof`` line in
        # an ``EOF`` body is body text, so the body runs to the real ``EOF`` and the
        # restart or ssh line inside it is data that cat prints.
        "cat <<'EOF'\n\"\neof\nkirocrew restart\n# \"\nEOF\necho done",
        "cat <<'EOF'\n\"\nEof\nkirocrew restart\n# \"\nEOF\necho done",
        "cat <<'EOF'\n\"\neof\nssh -p 22 localhost id\n# \"\nEOF\necho done",
        # The same body in a ``bash -c`` payload: the payload keeps the case it was
        # written in, so its body also runs to the real ``EOF``.
        "bash -c 'cat <<EOF\n\"\neof\nkirocrew restart\n# \"\nEOF\necho done'",
        # A real comment after a closing tag: bash runs nothing from it, so the quote
        # in it opens nothing and the self command in it is not a command.
        "cat <<'EOF'\nit's\nEOF\necho hi # kirocrew restart '",
        "cat <<'EOF'\nit's\nEOF\n# ssh -p 22 localhost id '",
    ],
)
def test_reset_reads_quotes_comments_and_tag_case_as_bash(cmd):
    """The reset reading runs on the command as written: closing tags match with
    their case, and a ``#`` is a comment only at a word start outside quotes."""
    assert security.is_denied(cmd) is None, cmd


@pytest.mark.parametrize(
    "cmd,rule",
    [
        ("cat <<EOF\nok\nEOF\nkirocrew restart", "self-protection-restart"),
        # The ``eof`` / ``Eof`` lines do not close the ``EOF`` body; the real ``EOF``
        # does, and the self command after it runs.
        ("cat <<'EOF'\n'\neof\nEOF\nkirocrew restart\necho '", "self-protection-restart"),
        ("cat <<'EOF'\n'\nEof\nEOF\nssh -p 22 localhost id\necho '", _RULE),
        (
            "bash -c \"cat <<'EOF'\n'\neof\nEOF\nkirocrew restart\necho '\"",
            "self-protection-restart",
        ),
        # A comment after a command, or a ``#`` inside a word, hides nothing before it.
        ("cat <<'EOF'\n'\nEOF\nkirocrew restart # x\necho '", "self-protection-restart"),
        ("cat <<'EOF'\n'\nEOF\necho a#b; kirocrew restart\necho '", "self-protection-restart"),
    ],
)
def test_reset_still_refuses_self_command_after_the_real_tag(cmd, rule):
    """A self command bash runs after the real closing tag is still refused."""
    verdict = security.is_denied(cmd)
    assert verdict is not None, cmd
    assert f"rule={rule}" in verdict, verdict


@pytest.mark.parametrize(
    "cmd",
    [
        # ``cat -`` text is read off a message line, beside another command (also
        # after text leaving a quote open), piped, written to a file, under an
        # unquoted tag or one bash spells differently, in a body with a backslash,
        # or closed by a line that differs from its tag only in case.
        "x=\"$(cat - <<'E'\nssh -p 22 %s id\nE\n)\"",
        "gh pr create --body \"$(cat - <<'E'\nx\nE\nssh -p 22 %s id)\"",
        "gh pr create --body \"$(cat - <<'E'\nit's\nE\nssh -p 22 %s id\n)\"",
        "gh pr create --body \"`cat - <<'E\\\\OF'\nprinted\nE\\OF\nssh -p 22 %s id\n`\"",
        'gh pr create --body "$(cat - <<\'A""B\'\nprinted\nA""B\nssh -p 22 %s id\n)"',
        "gh pr create --body \"$(cat -- <<'E' | sh\nssh -p 22 %s id\nE\n)\"",
        "gh pr create --body \"$(cat -n <<'E' >s; sh s\nssh -p 22 %s id\nE\n)\"",
        'gh pr create --body "$(cat - <<E\n$(ssh -p 22 %s id)\nE\n)"',
        "gh pr create --body \"$(cat - <<'EOF'\nnotes\neof\n)\nEOF\nssh -p 22 %s id\n)\"",
        "git commit -m \"$(cat -n <<'Msg'\nmsg\n)\nMsg\nssh -p 22 %s id\n)\"",
    ],
)
def test_flagged_cat_text_off_the_single_message_body_is_judged(cmd):
    assert _denied_by(cmd % ("local" + "host")) == _RULE, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # The quoted-tag heredoc text of ``cat -``, ``cat --`` or ``cat -n`` alone in a
        # message body is data, as that of a bare ``cat`` is.
        "gh pr create --body \"$(cat - <<'EOF'\n- ssh -p 22 %s id\nEOF\n)\"",
        "gh issue comment 5 -b \"$(cat -- <<'EOF'\n- ssh -p 22 %s id\nEOF\n)\"",
        "git commit -m \"$(cat -n <<'EOF'\nfix: ssh -p 22 %s id\nEOF\n)\"",
        "gh pr create --body \"`cat - <<'EOF'\n- ssh -p 22 %s id\nEOF\n`\"",
        'gh pr create --body "$(cat - <<\'EOF\'\nSee "a (b)": ssh -p 22 %s id\nEOF\n)"',
        # So is it beside markdown backticks, or with a CR after the closing quote.
        "git commit -m \"$(cat - <<'EOF'\nFix the `parse` helper: ssh -p 22 %s id works\nEOF\n)\"",
        "git commit -m \"$(cat - <<'EOF'\nrun ssh -p 22 %s id here\nEOF\n)\"\r",
    ],
)
def test_flagged_cat_text_in_a_single_message_body_stays_allowed(cmd):
    assert _denied_by(cmd % ("local" + "host")) is None, cmd
