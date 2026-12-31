"""Tests that a heredoc body nothing runs is data to the self-subcommand and kill floors.

``cat``, ``tee`` and a ``python -``, bare or with ``-u``/``-B``/``-s``, with no way to
shell out only store or print their body, so a cloud command written in it is a
mention. A body a shell or an interpreter runs, or one the outer shell expands, is
still read as commands.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _K, _NAME, _PK, _RULE_KILL, _denied_by

from kiro_crew import security
from kiro_crew.hook_runtime.tool_identity import ToolCall
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import is_denied

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CLOUD = f"{_NAME} cloud launch --no-login"
_RULE = "self-protection-cloud"


def _floor(cmd: str) -> "str | None":
    """The floor id that refused *cmd*, or None when it is allowed."""
    verdict = is_denied(cmd)
    if verdict is None:
        return None
    return verdict.splitlines()[0].removeprefix(security.DENY_REASON_PREFIX)


@pytest.mark.parametrize(
    "cmd",
    [
        # The issue's repro: Python writes the text into a Markdown file.
        "python3 - <<'EOF'\nfrom pathlib import Path\n"
        f'Path("note.md").write_text("Pass `{_CLOUD}` to skip the sign-in.\\n")\nEOF',
        f"python3 <<'EOF'\nprint('{_CLOUD}')\nEOF",
        # Options that change no program the body reaches.
        "python3 -u -B -s - <<'EOF'\nfrom pathlib import Path\n"
        f'Path("note.md").write_text("Pass `{_CLOUD}` to skip the sign-in.\\n")\nEOF',
        # One plain ``cd <path> &&`` before the command.
        "cd /w && python3 - <<'EOF'\nfrom pathlib import Path\n"
        f'Path("note.md").write_text("Pass `{_CLOUD}` to skip the sign-in.\\n")\nEOF',
        # A UTF-8 declaration, by any spelling, is what Python reads anyway.
        "python3 - <<'EOF'\n# -*- coding: utf-8 -*-\nfrom pathlib import Path\n"
        f'Path("note.md").write_text("Pass `{_CLOUD}` to skip the sign-in.\\n")\nEOF',
        f"python3 - <<'EOF'\n# encoding: UTF8\nprint('`{_CLOUD}`')\nEOF",
        # Non-ASCII text with no declaration is UTF-8 to Python as to the reader.
        f"python3 - <<'EOF'\nprint('Pass `{_CLOUD}` \u2014 then reopen the page.')\nEOF",
        # Past the first two lines a ``coding`` word declares nothing.
        f"python3 - <<'EOF'\nx = 1\ny = 2\nprint('#1: transcoding=off, `{_CLOUD}`')\nEOF",
        # A ``#`` inside a statement is no comment, so it declares nothing.
        f"python3 - <<'EOF'\nprint('#1: transcoding=off, `{_CLOUD}`')\nEOF",
        # ASCII reads an ASCII body as UTF-8 does, and Python refuses any other.
        f"python3 - <<'EOF'\n# coding: ascii\nprint('`{_CLOUD}`')\nEOF",
        # Python reads line 2 for a declaration only after a blank or comment line.
        f"python3 - <<'EOF'\nprint('`{_CLOUD}`')\n# coding: cp1252 files come later\nEOF",
        # CPython's own reading: the first named declaration counts, an empty one
        # declares nothing, and latin-1 reads an ASCII body as UTF-8 does.
        f"python3 - <<'EOF'\n# coding: utf-8 (was: coding: latin-1)\nprint('`{_CLOUD}` \u00e9')\nEOF",
        f"python3 - <<'EOF'\n# coding:\nprint('`{_CLOUD}`')\nEOF",
        f"python3 - <<'EOF'\n# coding: \u672a\u6307\u5b9a\nprint('`{_CLOUD}`')\nEOF",
        # The codec decodes the body as submitted, not the floor's lower-cased copy
        # (a capital letter whose lower case cp1252 cannot decode).
        f"python3 - <<'EOF'\n# coding: cp1252\n# \u010cesky\nprint('`{_CLOUD}`')\nEOF",
        f"python3 - <<'EOF'\n# -*- coding: latin-1 -*-\nprint('`{_CLOUD}`')\nEOF",
        # A codec that reads the body as other text that is inert too (Python runs
        # that text, and it only prints).
        f"python3 - <<'EOF'\n# -*- coding: latin-1 -*-\nprint('Pass `{_CLOUD}` \u2014 then reopen the page.')\nEOF",
        f"python3 - <<'EOF'\n# -*- coding: cp1252 -*-\nprint('R\u00e9sum\u00e9: run `{_CLOUD}` first.')\nEOF",
        f"python3 - <<'EOF'\n#!/usr/bin/env python3\n# -*- coding: l1 -*-\nprint('`{_CLOUD}` \u00e9')\nEOF",
        # An editor's ``utf-8-unix`` / ``utf-8-dos`` cookie, in either spelling, is
        # UTF-8 to CPython's tokenizer too.
        "python3 - <<'EOF'\n# -*- coding: utf-8-unix -*-\nfrom pathlib import Path\n"
        f"Path('note.md').write_text('Pass `{_CLOUD}` to skip the sign-in.\\n')\nEOF",
        f"python3 - <<'EOF'\n# -*- coding: utf-8-unix -*-\nprint('Pass `{_CLOUD}` \u2014 then reopen the page.')\nEOF",
        f"python3 - <<'EOF'\n# -*- coding: utf-8-dos -*-\nprint('Pass `{_CLOUD}` to skip the sign-in.')\nEOF",
        f"python3 - <<'EOF'\n# -*- coding: utf_8_unix -*-\nprint('Pass `{_CLOUD}` to skip the sign-in.')\nEOF",
        "cd /w && python3 - <<'EOF'\n# -*- coding: utf-8-unix -*-\nfrom pathlib import Path\n"
        f"Path('note.md').write_text('Pass `{_CLOUD}` to skip the sign-in.\\n')\nEOF",
        f"python3 -u - <<'EOF'\n# -*- coding: utf-8-unix -*-\nprint('Pass `{_CLOUD}` to skip the sign-in.')\nEOF",
        # A script stored by ``cat > F``, then run as ``python F``.
        "cat > /tmp/note.py <<'EOF'\nfrom pathlib import Path\n"
        f'Path("note.md").write_text("Pass `{_CLOUD}` to skip the sign-in.\\n")\nEOF\n'
        "python3 /tmp/note.py",
        f"cat > note.md <<'EOF'\nRun `{_CLOUD}` first.\n{_CLOUD}\nEOF",
        f"cat <<EOF > note.md\n{_CLOUD}\nEOF",
        f"tee -a note.md <<'EOF'\n{_CLOUD}\nEOF",
    ],
)
def test_data_heredoc_body_is_allowed(cmd):
    assert _floor(cmd) is None


# Lines end where Python's tokenizer ends them: a ``\r`` puts this cookie on line 3,
# where Python reads none.
_LONE_CR_COOKIE = (
    f"python3 - <<'EOF'\n# note\n# note\r# coding: ascii\nprint('`{_CLOUD}` \u2014')\nEOF"
)


def test_a_lone_cr_cookie_body_is_data_off_windows(monkeypatch):
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _floor(_LONE_CR_COOKIE) is None


def test_a_lone_cr_cookie_body_is_refused_on_windows(monkeypatch):
    # Accepted over-refusal: on Windows the floor also reads each PowerShell statement,
    # and PowerShell ends one at a lone carriage return, so the line after it is read
    # outside its heredoc. See "PowerShell statement ends (Windows)" in security.md.
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _floor(_LONE_CR_COOKIE) == _RULE


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell or interpreter runs the body.
        f"bash <<'EOF'\n{_CLOUD}\nEOF",
        f"sh -s <<'EOF'\necho hi\n{_CLOUD}\nEOF",
        f"perl <<'EOF'\n`{_CLOUD}`;\nEOF",
        f"python3 - <<'EOF'\nimport os\nos.system('`{_CLOUD}`')\nEOF",
        f"python3 - <<'EOF'\nimport subprocess\nsubprocess.run('`{_CLOUD}`', shell=True)\nEOF",
        f"python3 tool.py <<'EOF'\n{_CLOUD}\nEOF",
        f"cat > s.py <<'EOF'\nimport os\nos.system('`{_CLOUD}`')\nEOF\npython3 s.py",
        # The body reaches a shell around the data program.
        f"cat <<'EOF' | sh\n{_CLOUD}\nEOF",
        f"bash -c \"$(cat <<'EOF'\n{_CLOUD}\nEOF\n)\"",
        f"cat > >(bash) <<'EOF'\n{_CLOUD}\nEOF",
        f"{{ cat <<'EOF'\n{_CLOUD}\nEOF\n}} | bash",
        # A word that only reads as cat may run a shell, and another command can
        # rebind the name before cat runs.
        f"cat=bash; $cat <<'EOF'\n{_CLOUD}\nEOF",
        f"/tmp/x/cat <<'EOF'\n{_CLOUD}\nEOF",
        f"hash -p /bin/sh cat; cat <<'EOF'\n{_CLOUD}\nEOF",
        f"shopt -s expand_aliases\nalias cat=sh\ncat <<'EOF'\n{_CLOUD}\nEOF",
        f"cat > a.md <<'EOF'\n{_CLOUD}\nEOF\ngit add a.md && git status",
        # The outer shell expands an unquoted body before cat sees it.
        f"cat > note.md <<EOF\n$({_CLOUD})\nEOF",
        f"python3 - <<EOF\nprint('`{_CLOUD}`')\nEOF",
        # A command after the body is not part of it.
        f"cat > note.md <<'EOF'\nnotes\nEOF\n{_CLOUD}",
        f"cat > note.md <<'EOF'\nnotes\\\nEOF\n{_CLOUD}",
        # A tag bash decodes before matching (ANSI-C, quoted letters, escape) can
        # close the body at a line the literal reader misses, leaving the next
        # command to run: the whole text keeps its old read (GPT 6.1 F1).
        "cat <<$'E\\x4fF'\nnotes\nEOF\nkirocrew cloud launch",
        'cat <<"E"OF\nnotes\nEOF\nkirocrew cloud launch',
        "cat <<E\\OF\nnotes\nEOF\nkirocrew cloud launch",
        # A python body that unpickles or otherwise runs an opaque call is not
        # proven inert, so it is not blanked (GPT 6.1 F2).
        "python3 - <<'EOF'\nimport pickle\n"
        f"pickle.loads(b\"cos\\nsystem\\n(S'`{_CLOUD}`'\\ntR.\")\nEOF",
        f"python3 - <<'EOF'\ngetattr(__builtins__, 'ev'+'al')('__import__(\"os\")')\n{_CLOUD}\nEOF",
        # A python body with a floored subcommand token in shell-program position,
        # beside a non-inert statement, must stay unblanked so the floor sees it.
        f"python3 - <<'EOF'\nresult = os.popen('x')\n{_CLOUD}\nEOF",
        f"python3 - <<'EOF'\nprint(__import__('os'))\n{_CLOUD}\nEOF",
        f"python3 - <<'EOF'\ndef f():\n    pass\n{_CLOUD}\nEOF",
        # Python decodes a program on stdin by a declared source encoding, which the
        # data view's reading of the text does not, so a body whose declared codec
        # is unknown, cannot decode it, or decodes it to a statement the allowlist
        # refuses is kept.
        f"python3 - <<'EOF'\n# coding=no-such-codec\nprint('`{_CLOUD}`')\nEOF",
        f"python3 - <<'EOF'\n# coding: ascii\nprint('`{_CLOUD}` \u00e9')\nEOF",
        f"python3 - <<'EOF'\n# coding: unicode_escape\n# \\x0alen('x')\nprint('`{_CLOUD}`')\nEOF",
    ],
)
def test_executed_heredoc_body_is_still_refused(cmd):
    assert _floor(cmd) == _RULE


@pytest.mark.parametrize(
    "body",
    [
        "print('hello')",
        "import os\nx = 1\nprint(x)",
        'from pathlib import Path\nPath("n").write_text("data")\n',
        'open("n", "w").write("data")',
        "y = [1, 2, 3]\nz = {'a': 1}",
        "print('x' + 'y')",
        "# -*- coding: utf-8 -*-\nprint('x')",
        "# coding: UTF_8\nprint('x')",
        "# coding=utf-8-sig\nprint('x')",
        "print('\u00e9')",
        "x = 1\ny = 2\n# coding: latin-1",
        "print('# coding: latin-1')",
        "# coding: ascii\nprint('x')",
        "# coding: US-ASCII\nprint('x')",
        "print('x')\n# coding: latin-1",
        "x = 1\r# coding: latin-1\nprint('x')",
        # Only the first declaration counts, as in CPython.
        "# coding: utf-8 (was: coding: latin-1)\nprint('\u00e9')",
        "# coding: utf-8\n# coding: latin-1\nprint('\u00e9')",
        # A ``coding:`` with no name declares nothing.
        "# coding:\nprint('\u00e9')",
        "# Encoding: (plain text)\nprint('\u00e9')",
        "# coding: \u672a\u6307\u5b9a\nprint('\u00e9')",
        "# note\n# note\r# coding: ascii\nprint('\u2014')",
        # A codec that reads the body as the same text, as latin-1 does an ASCII one.
        "# -*- coding: latin-1 -*-\nprint('x')",
        "# coding: iso-8859-1\nprint('x')",
        "# -*- coding: UTF_8_DOS -*-\nprint('\u00e9')",
        "# -*- coding: latin-1-unix -*-\nprint('x')",
        "# -*- coding: iso_latin_1 -*-\nprint('x')",
        # A codec that reads the body as other text that is inert too: Python runs
        # that decoded text, so it is classified as well.
        "# coding: latin-1\nprint('\u00e9')",
        "# vim: set fileencoding=iso8859_15 :\nprint('\u00e9')",
        "# coding: cp1252\nprint('\u00e9')",
        "#!/usr/bin/env python3\n# -*- coding: l1 -*-\nprint('\u00e9')",
        "# -*- coding: latin-1-unix -*-\nprint('\u00e9')",
    ],
)
def test_python_body_is_data_accepts_inert(body):
    from kiro_crew.security import argv_floor_self as mod

    assert mod._python_body_is_data(body.lower())


@pytest.mark.parametrize(
    "body",
    [
        # A call on an assignment RHS, a nested call argument, a string holding '('
        # before a call (no line/bracket heuristic any more).
        "import os\nresult = os.system('x')",
        "print(__import__('os').system('x'))",
        "print('(')\nos.system('x')",
        'path("n").write_text(f"{os.popen(\'x\').read()}")',
        "import pickle\npickle.loads(b'...')",
        "getattr(__builtins__, 'system')('x')",
        "def f():\n    os.system('x')\nf()",
        "for i in range(1):\n    os.system('x')",
        "this is not python",
        "exec('os.system(\"x\")')",
        "eval('1')",
        # A name that shadows an accepted builtin makes a later call run it
        # (GPT 6.1 F1).
        "from os import system as print\nprint('x')",
        "import os as open\nopen('x')",
        "print = __import__('os').system\nprint('x')",
        # A tree too deep to classify cheaply keeps the old read (GPT 6.1 F2);
        # ast.parse raises on this, caught and read as not-data.
        "x = " + "1 + " * 1100 + "1",
        # A tuple / attribute / subscript assignment target can rebind an accepted
        # name or mutate an untracked object.
        "import os\nprint, unused = os.system, 0\nprint('x')",
        "import builtins, os\nbuiltins.print = os.system\nprint('x')",
        "import os\nd = {}\nd['f'] = os.system\nd['f']('x')",
        # A call hidden in an f-string format spec, and in an annotation, both run.
        "import os\nprint(f\"{1:{os.system('x')}}\")",
        "import os\nx: os.system('y') = 1",
        # A declared codec that is unknown (on line 1, on line 2 after a shebang or a
        # blank line, after a carriage return, after leading blanks, or after a
        # nameless ``coding:`` on the same line), or one that cannot decode the body.
        "# coding: no-such-codec\nx = 1",
        "#!/usr/bin/env python3\n# -*- coding: no-such-codec -*-\nx = 1",
        "\n# coding: no-such-codec\nx = 1",
        "# x\r# coding: no-such-codec\nx = 1",
        "  \t# coding: no-such-codec\nx = 1",
        "# coding: (now) coding: no-such-codec\nx = 1",
        "# coding: ascii\nprint('\u00e9')",
        # A declared codec that decodes the body to a statement the allowlist refuses.
        "# coding: unicode_escape\n# \\x0alen('x')\nx = 1",
        # CPython reads any ``coding:`` in a first comment line, so it refuses to run
        # this body too; it stays kept.
        "# transcoding: handled elsewhere\nx = 1",
    ],
)
def test_python_body_is_data_rejects_executable(body):
    from kiro_crew.security import argv_floor_self as mod

    assert not mod._python_body_is_data(body.lower())


@pytest.mark.parametrize(
    "cmd",
    [
        "cd /w && cat <<'eof'\r\nn = a * localhost\r\neof\r\n",
        "cd /w && tee -a f <<'eof' \\\n  >/dev/null\nn = a * localhost\neof",
        "cat > s.py <<'eof'\nn = a * localhost\r\neof\npython3 s.py",
        "cat > s.py <<'eof' && \\\npython3 s.py\nn = a * localhost\neof",
    ],
)
def test_no_command_is_read_past_beside_a_cr_or_backslash_opener(cmd):
    """Neither a leading ``cd`` nor a stored script's ``python F`` is read past on a
    text holding a ``\\r`` or a ``<<`` line that ends in a backslash: every body is
    kept."""
    from kiro_crew.security import argv_floor_self as mod

    assert mod._heredoc_data_view(cmd) == cmd


# A ``*`` comment leader (JSDoc, C, a markdown list) before the name in a body nothing
# runs is not a globbed by-name kill of the gateway.
_DOC_BODY = f"/**\n * see {_NAME} docs\n */\nconst x = 1\n"
_DOC_WRITE = f"cat > a.ts <<'EOF'\n{_DOC_BODY}EOF"
_KILL_BY_GLOB = f"* -f {_NAME}"


@pytest.mark.parametrize(
    "cmd",
    [
        _DOC_WRITE,
        f"tee a.ts <<'EOF'\n{_DOC_BODY}EOF",
        f"cat > notes.md <<'EOF'\n* see {_NAME} docs\nEOF",
        f"python3 - <<'EOF'\nx = 2 * {_NAME}_docs\nprint(x)\nEOF",
        # A kill word the body names in prose is data too.
        f"cat > docs/ops.md <<'EOF'\nTo stop it from a terminal: pkill -f {_NAME}\nEOF",
        f"cat > docs/ops.md <<'EOF'\nOr run: killall {_NAME}\nEOF",
    ],
)
def test_a_comment_leader_in_a_data_body_is_not_a_kill(cmd):
    assert is_denied(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        f"cat > docs/ops.md <<'EOF'\npkill -f {_NAME}\nEOF",
        f"cat > notes.md <<'EOF'\nRun `pkill -f {_NAME}` to stop it.\nEOF",
        f"cat > f <<'EOF'\n{_K} $(pgrep {_NAME})\nEOF",
    ],
)
def test_a_kill_in_command_position_in_a_data_body_is_still_refused(cmd):
    # The catalog row reads the text as written, so a kill where a command starts stays
    # refused even though the floor reads the body as data.
    assert _denied_by(cmd) == _RULE_KILL


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell runs the body.
        f"bash <<'EOF'\n{_DOC_BODY}EOF",
        # An unquoted body expands ``$(...)``.
        f"cat > a.ts <<EOF\n/**\n * see {_NAME} docs $(date)\n */\nconst x = 1\nEOF",
        # A second command after the body, with LF and with CRLF line ends.
        f"{_DOC_WRITE}\n{_KILL_BY_GLOB}",
        f"{_DOC_WRITE}\n{_KILL_BY_GLOB}".replace("\n", "\r\n"),
        # Bash joins the next line onto a ``<<`` line ending in a backslash.
        f"cat > a.ts <<'EOF' \\\n{_DOC_BODY}EOF\n{_KILL_BY_GLOB}",
        # A pipe carries the body to a shell.
        f"cat <<'EOF' | sh\n {_KILL_BY_GLOB}\nEOF",
        # Outside any body.
        _KILL_BY_GLOB,
        f"p*ll -f {_NAME}",
        f"cd /w && {_DOC_WRITE}\necho done",
    ],
)
def test_a_glob_kill_a_shell_reads_is_still_refused(cmd):
    assert _denied_by(cmd) == _RULE_KILL
    # The floor itself, not only the catalog row, still reads it as a kill.
    assert _argv_floor._is_self_kill(cmd.lower(), raw_text=cmd)


def test_the_kill_floor_without_the_command_as_written_reads_the_body():
    assert _argv_floor._is_self_kill(_DOC_WRITE.lower())
    assert _argv_floor._is_self_kill(_DOC_WRITE.lower(), raw_text=_DOC_WRITE) is False


# A note that names the product after a bare ``kill`` word, in a body nothing runs.
_NOTE = f"cat > ops.md <<'EOF'\nNever {_K} the {_NAME} gateway by hand.\nEOF"
_LATER_KILL = f"cat > f <<'EOF'\nNever {_K} the {_NAME} gateway.\nEOF\n{_K} $(pgrep {_NAME})"


@pytest.mark.parametrize(
    "cmd",
    [
        _NOTE,
        f"cat > ops.md <<'EOF'\nDo not {_K} {_NAME} by hand.\nEOF",
        f"cat > ops.md <<'EOF'\nThe watchdog may {_K} a stuck {_NAME} worker.\nEOF",
        _NOTE.replace("cat > ops.md", "tee ops.md"),
        f"cd docs && {_NOTE}",
        _NOTE.replace("<<'EOF'", "<<EOF"),
        # A bare kill line in such a body is data at any position.
        f"cat > ops.md <<'EOF'\n{_K} {_NAME}\nEOF",
        f"cat > ops.md <<'EOF'\n    {_K} {_NAME}\nEOF",
        f"cat > ops.md <<'EOF'\n| {_K} {_NAME} |\nEOF",
        f"cat > ops.md <<'EOF'\nP=$(pgrep {_NAME}); {_K} $P\nEOF",
        f"cat > ops.md <<'EOF'\n{_K} $(pgrep -f kiro''crew)\nEOF",
        f"cat > ops.md <<'EOF'\n{_K} $(pgrep -f kiro${{x:-crew}})\nEOF",
        f"cat > ops.md <<'EOF'\nTo stop it: {_K} $(pgrep {_NAME})\nEOF",
        f"cat > ops.md <<-EOF\n\tNever {_K} the {_NAME} gateway.\n\tEOF",
    ],
)
def test_a_bare_kill_word_in_a_data_body_is_not_a_kill(cmd):
    assert is_denied(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        f"{_K} $(pgrep {_NAME})",
        f"{_K} -9 `pidof {_NAME}` ",
        f"{_K} {_NAME}",
        f"bash <<'EOF'\n{_K} $(pgrep {_NAME})\nEOF",
        f"cat <<'EOF' | sh\nNever {_K} the {_NAME} gateway.\nEOF",
        f"cat > f <<EOF\n{_K} $(pgrep {_NAME})\nEOF",
        _LATER_KILL,
        _LATER_KILL.replace("\n", "\r\n"),
        f"cat > f <<'EOF'\n{_K} $(pgrep {_NAME})\nEOF",
        _NOTE.replace("<<'EOF'\n", "<<'EOF' \\\n"),
        f"cat > f <<'EOF'\nNever {_K} the {_NAME} gateway.\nEOF\nbash f",
        f"cat > f <<EOF\n{_K} `pgrep {_NAME}`\nEOF",
        f"cat > f <<-'EOF'\n\tNever {_K} the {_NAME} gateway.\n\tEOF\n{_K} $(pgrep {_NAME})",
        f"tee >(sh) <<'EOF'\n{_K} $(pgrep {_NAME})\nEOF",
        f"tee >(sh) <<'EOF'\nNever {_K} the {_NAME} gateway.\nEOF",
        f"cat > f <<'EOF'\nNever {_K} the {_NAME} gateway.\neof\n{_K} $(pgrep {_NAME})\nEOF",
        f"cat > a <<'EOF'\nNever {_K} the {_NAME} gateway.\nEOF\ncat > b <<'EOF'\n{_K} {_NAME}\nEOF",
        f"cat > f <<'EOF'\nNever {_K} the {_NAME} gateway.\nEOF\n{_K} $(cat ~/.kiro/crew/{_NAME}.pid)",
        # The kill catalog row reads these bodies on the text as written.
        f"cat > f <<'EOF'\n{_K} `pgrep {_NAME}`\nEOF",
        f"cat > f <<'EOF'\n/usr/bin/{_K} $(pgrep {_NAME})\nEOF",
        f"cat > f <<'EOF'\n{_K} $(cat ~/.kiro/crew/{_NAME}.pid)\nEOF",
    ],
)
def test_a_bare_kill_a_shell_runs_is_still_refused(cmd):
    assert _denied_by(cmd) == _RULE_KILL


@pytest.mark.parametrize(
    ("cmd", "rule"),
    [
        (f"echo 'Last resort: `{_PK} -f {_NAME}`.' > ops.md", _RULE_KILL),
        (
            "mkdir -p notes && cat > notes/ops.md <<'EOF'\n"
            f"After a config change, run {_NAME} restart to pick it up.\nEOF",
            "self-protection-restart",
        ),
        (
            "cat > ops.md <<'EOF'\n"
            f"To shut it down cleanly, run {_NAME} stop from a terminal.\nEOF\nls -l ops.md",
            "self-protection-stop",
        ),
        (f"echo 'Run `{_NAME} restart` after the change.' > ops.md", "self-protection-restart"),
        (
            "printf '%s\\n' 'Use `" + _NAME + " stop` before the upgrade.' > ops.md",
            "self-protection-stop",
        ),
    ],
)
def test_other_mention_shapes_keep_their_refusal(cmd, rule):
    """These other shapes, a body beside another command or a backtick span inside
    single quotes, are read as before."""
    assert rule in (_floor(cmd), _denied_by(cmd))


def test_the_gate_lets_a_shell_call_write_the_note():
    call = ToolCall(title=_NOTE, is_shell=True, command=_NOTE)
    assert HookManager().judge(call).action != TOOL_DENY
