"""Tests that a ``python -`` here-document body is read as Python by the credential-mint floor.

In Python ``'a\\'b'`` is one string. A shell reader leaves that quote open and splits
the whole text on whitespace, so a lone ``*`` in a string turns into a word that may
glob to the CLI. When every body is Python that can start no process, such a word is
no program. A word that names the CLI, a body that imports or reaches a module, and a
body a shell runs are read as before.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _NAME, _RULE_MINT, _TOK, _denied_by

from kiro_crew.security import argv_floor as _argv_floor

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_BS = "\\"


def _py(body: str, program: str = "python3 -") -> str:
    return f"{program} <<'EOF'\n{body}\nEOF"


# A doc comment looked up in a design-system file, where the verb names a style token.
_LOOKUP = f"start=s.index('/**{_BS}n * The cards{_BS}' and panels{_BS}' {_TOK} reads')"
_STAR = f"f('x * a{_BS}' {_TOK} r')"


@pytest.mark.parametrize(
    "cmd",
    [
        _py(_LOOKUP),
        _py(_STAR),
        _py(_STAR, "timeout 5 python3 -"),
        f"cd /w && {_py(_STAR)}",
        f"cat > s.py <<'EOF'\n{_STAR}\nEOF\npython3 s.py",
        # The same text where the quotes pair up, or the string is double-quoted.
        _py(f"f('/**{_BS}n * a {_TOK} r')"),
        _py(f"start=s.index(\"/**{_BS}n * The cards' and panels' {_TOK} reads\")"),
    ],
)
def test_python_body_with_an_escaped_quote_is_allowed(cmd):
    assert _denied_by(cmd) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # A shell runs the body.
        f"bash <<'EOF'\n{_NAME} {_TOK}\nEOF",
        f"bash <<'EOF'\necho 'a{_BS}'b'\n{_NAME} {_TOK}\nEOF",
        # The body names the CLI, its module or a process call, with the escaped quote.
        _py(f"f('a{_BS}' {_NAME} {_TOK}')"),
        _py(f"f('a{_BS}' ./bin/{_NAME} {_TOK}')"),
        _py(f"f('a{_BS}' kiro?rew {_TOK}')"),
        _py(f"f('a{_BS}' * {_NAME} {_TOK}')"),
        _py(f"f('a{_BS}' python -m kiro_crew {_TOK}')"),
        _py(f"import os\nos.system('{_NAME} {_TOK} # it{_BS}'s')"),
        _py(f"import subprocess\nx = 'a{_BS}'b'\nsubprocess.run(['{_NAME}', '{_TOK}'])"),
        _py(f"x = 'a{_BS}'b'\nimport kiro_crew.cli"),
        _py(f"x = 'a{_BS}'b'\nfrom kiro_crew.cli import main\nmain(['{_TOK}'])"),
        # The body can reach a module that runs a command, so its strings may reach a shell.
        _py(f"import os\nos.system('a{_BS}' * {_TOK}')"),
        _py(f"().__class__\n{_STAR}"),
        _py(f"exec('a')\n{_STAR}"),
        _py(f"getattr(f, 'x')\n{_STAR}"),
        _py(f"{_STAR}\nimport os"),
        # The program is a path, the body is no Python, or the text is not one program.
        _py(_STAR, "./venv/bin/python3 -"),
        _py(f"f('a{_BS}' * {_TOK}'"),
        f"python3 - <<EOF\n{_STAR}\nEOF",
        _py(_STAR) + " | cat",
        _py(f"f('a{_BS}' x')") + f"\n* {_TOK}",
        _py(f"f('a{_BS}' x')") + f"\n{_NAME} {_TOK}",
        f"python3 - <<'EOF'\r\n{_STAR}\r\nEOF",
        # A second here-document that both readings keep, beside one Python blanks.
        f"python3 - <<'B' <<A\nf('a{_BS}' x')\nB\nimport os\nos.system(\" * {_TOK} $x\")\nA",
    ],
)
def test_mint_forms_stay_refused(cmd):
    assert (_denied_by(cmd) or "").startswith(_RULE_MINT)


_TRACEBACK_RUN = (
    "try:\n    1/0\nexcept BaseException as error:\n    match error:\n"
    "        case BaseException(__traceback__=trace):\n"
    "            runner = trace.tb_frame.f_builtins[{key}]('os').system\n"
    "            runner({arg})\n"
)


@pytest.mark.parametrize(
    "body",
    [
        # A frame's builtins reached through a match-pattern capture, with no import.
        f"x = 'a{_BS}'b'\n" + _TRACEBACK_RUN.format(key="'__imp' 'ort__'", arg=f"' * {_TOK} '"),
        f"x = 'a{_BS}'b'\n" + _TRACEBACK_RUN.format(key="'__import__'", arg=f"' * {_TOK} '"),
        _TRACEBACK_RUN.format(key="'__import__'", arg=f"'x; * {_TOK} #{_BS}''"),
        f"x = 'a{_BS}'b'\nmatch 0:\n    case int(__class__=c):\n        c\nf(' * {_TOK} ')\n",
        # A generator's frame, with the import name only in a string.
        "g = (x for x in [0])\n"
        f"g.gi_frame.f_builtins['__import__']('os').system('a{_BS}' * {_TOK}')\n",
    ],
)
def test_a_body_with_an_escape_route_may_reach_a_process(body):
    assert not _argv_floor._python_body_reaches_no_process(body)
    assert (_denied_by(f"python3 - <<'EOF'\n{body}EOF") or "").startswith(_RULE_MINT)


@pytest.mark.parametrize(
    "body",
    [
        # Python decodes the program by a declared source encoding; ``ast.parse`` does not.
        f"# coding: utf-7\n{_STAR}\n",
        f"#!/usr/bin/env python3\n# -*- coding: latin-1 -*-\n{_STAR}\n",
        f"# vim: set fileencoding=utf-8 :\n{_STAR}\n",
        # A byte outside ASCII, which a declared or default decoding may read otherwise.
        f"f('x * a{_BS}' {_TOK} r\u00e9')\n",
    ],
)
def test_a_body_whose_decoding_is_unproven_may_reach_a_process(body):
    assert not _argv_floor._python_body_reaches_no_process(body)
    assert (_denied_by(f"python3 - <<'EOF'\n{body}EOF") or "").startswith(_RULE_MINT)


@pytest.mark.parametrize(
    "body",
    [
        # A call whose target the body cannot show to be data handling.
        f"g = f\ng('x * a{_BS}' {_TOK} r')\n",
        f"d['k']('x * a{_BS}' {_TOK} r')\n",
        f"f()('x * a{_BS}' {_TOK} r')\n",
        f"def g(h):\n    h('x')\n{_STAR}\n",
        f"'{{0}}'.format(f)\n{_STAR}\n",
        f"open('x')\n{_STAR}\n",
        f"p = open\n{_STAR}\n",
        f"@f\ndef g():\n    pass\n{_STAR}\n",
        f"class C(metaclass=f):\n    pass\n{_STAR}\n",
    ],
)
def test_a_body_whose_call_target_is_unresolved_may_reach_a_process(body):
    assert not _argv_floor._python_body_reaches_no_process(body)
    assert (_denied_by(f"python3 - <<'EOF'\n{body}EOF") or "").startswith(_RULE_MINT)


@pytest.mark.parametrize(
    "body",
    [
        _LOOKUP,
        _STAR,
        f"def f(x):\n    return x.strip()\nprint(len(f('a')), sorted(['b']))\n{_STAR}",
    ],
)
def test_a_body_whose_calls_handle_data_reaches_no_process(body):
    assert _argv_floor._python_body_reaches_no_process(body, unbound_names_raise=True)


def test_a_call_to_an_unbound_name_resolves_only_for_python3():
    assert not _argv_floor._python_body_reaches_no_process(_STAR)
    assert _argv_floor._python_body_reaches_no_process(_STAR, unbound_names_raise=True)


@pytest.mark.parametrize(
    "cmd",
    [
        # Python 2 has builtins Python 3 lacks, and a bare ``python`` may be Python 2.
        _py(f"execfile('x * a{_BS}' {_TOK} r')", "python2 -"),
        # A Python 2 builtin passed to a data call as an argument, not called by name.
        _py(f"sorted('x * a{_BS}' {_TOK} r', key=execfile)", "python2 -"),
        _py(f"print(sorted('ab', key=execfile))\nprint('x * a{_BS}' {_TOK} r')", "python -"),
        _py(_STAR, "python2 -"),
        _py(_STAR, "python2.7 -"),
        _py(_STAR, "python -"),
        _py(_STAR, "py -"),
        _py(_STAR, "timeout 5 python -"),
        f"cat > s.py <<'EOF'\n{_STAR}\nEOF\npython s.py",
        f"cat > s.py <<'EOF'\n{_STAR}\nEOF\npython2 s.py",
        # A Python that is not python3 in command position, after another command.
        f"cd /w && {_py(_STAR, 'python2 -')}",
        f"cd src/python && {_py(_STAR, 'python -')}",
    ],
)
def test_an_unbound_call_stays_refused_unless_the_program_is_python3(cmd):
    assert (_denied_by(cmd) or "").startswith(_RULE_MINT)


@pytest.mark.parametrize("program", ["python3 -", "python3.12 -", "timeout 5 python3.12 -"])
def test_an_unbound_call_under_python3_is_allowed(program):
    assert _denied_by(_py(_STAR, program)) is None


@pytest.mark.parametrize(
    "cmd",
    [
        # An operand named like a Python is no interpreter: only program words count.
        f"cd src/python && {_py(_LOOKUP)}",
        f"cd /w/python2 && {_py(_STAR)}",
        f"cat > python <<'EOF'\n{_STAR}\nEOF\npython3 python",
    ],
)
def test_a_python_named_operand_is_not_read_as_the_interpreter(cmd):
    assert _denied_by(cmd) is None


@pytest.mark.parametrize("name", ["id", "type", "list"])
def test_a_builtin_name_only_assigned_is_allowed(name):
    body = f"s = 'x'\n{name} = s.index('x * a{_BS}' {_TOK} r')"
    assert _argv_floor._python_body_reaches_no_process(body, unbound_names_raise=True)
    assert _denied_by(_py(body)) is None


@pytest.mark.parametrize(
    "body",
    [
        # A name assigned and then read keeps the refusal, data builtin or not.
        f"id = f\nid('x * a{_BS}' {_TOK} r')",
        f"list = f\nprint(list('x * a{_BS}' {_TOK} r'))",
        f"open = 1\nprint(open, 'x * a{_BS}' {_TOK} r')",
        f"exec = print\nexec('x * a{_BS}' {_TOK} r')",
    ],
)
def test_a_builtin_name_assigned_then_read_stays_refused(body):
    assert not _argv_floor._python_body_reaches_no_process(body, unbound_names_raise=True)
    assert (_denied_by(_py(body)) or "").startswith(_RULE_MINT)
