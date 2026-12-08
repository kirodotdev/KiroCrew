"""A live extglob is read wherever it sits, including in argument position: a declared
fail-closed over-refusal.

``bash -O extglob -c 'printf "%s\\n" @(src*|test*) 0'`` and ``ls @(ss|x)h 0`` only print or
list, yet the floor reads a group that can name an ssh-family verb as that verb and refuses the
line. Origin/main allows these lines. The refusal fails closed: it shows nothing and runs
nothing.

Reading the group as a file name where it is "only an argument" was tried and taken out.
Whether bash runs an argument depends on the rest of the line: ``find -exec``, ``watch`` and
``parallel`` run it, a quoted separator in another word must not split the line, and a function
named ``echo`` or ``ls`` runs what it is given. Each of those lines reached this machine in one
revision of that reading, so the floor does not try to prove an argument inert. The same list
passes with the names written out (``ls ssh xh 0``, ``printf "%s\\n" src* test* 0``).
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _assert_scan_is_linear, _denied_by

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"
_G = "@(ss|x)h"

# An extglob in a program (run) position names the ssh verb and is refused: the floor's job.
_REFUSED = {
    "extglob_program_index0": "bash -O extglob -c '@(s?|x)%s %s id'" % (_V, _L),
    "extglob_after_semi": "bash -O extglob -c 'true;/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_after_amp": "bash -O extglob -c 'true&&/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_after_spaced_semi": "bash -O extglob -c 'true; /usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_glued_assign": "bash -O extglob -c 'x=1;/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_in_if": "bash -O extglob -c 'if true; then /usr/bin/@(ss|x)h %s id; fi'" % _L,
}
# A runner runs its argument: the group after ``find -exec``, ``parallel`` or ``watch``.
_REFUSED.update(
    {
        "find_exec": "find . -exec %s %s id \\;" % (_G, _L),
        "find_execdir": "find . -execdir %s %s id \\;" % (_G, _L),
        "find_ok": "find . -ok %s %s id \\;" % (_G, _L),
        "payload_find_exec": "bash -O extglob -c 'find . -exec %s %s id \\;'" % (_G, _L),
        "parallel": "parallel %s %s ::: id" % (_G, _L),
        "payload_parallel": "bash -O extglob -c 'parallel %s %s ::: id'" % (_G, _L),
        "watch": "watch %s %s id" % (_G, _L),
        "payload_watch": "bash -O extglob -c 'watch %s %s id'" % (_G, _L),
    }
)
# A quoted separator in an earlier word is part of that word: the runner still runs the group.
for _sep_key, _sep_word in (
    ("semi", "'x ; echo'"),
    ("pipe", "'x | cat'"),
    ("and", "'x && echo'"),
    ("dquote_semi", '"x ; echo"'),
    ("newline", "'x\necho'"),
):
    _REFUSED["find_exec_quoted_" + _sep_key] = "find . ! -name %s -exec %s %s id \\;" % (
        _sep_word,
        _G,
        _L,
    )
_REFUSED.update(
    {
        "find_exec_quoted_semi_path": (
            "find . -maxdepth 0 ! -name 'x ; echo' -exec /usr/bin/%s %s id \\;" % (_G, _L)
        ),
        "payload_find_exec_quoted_semi": (
            "bash -O extglob -c \"find . -maxdepth 0 ! -name 'x ; echo' "
            '-exec /usr/bin/%s %s id \\;"' % (_G, _L)
        ),
        "find_execdir_quoted_semi": "find . ! -name 'x ; echo' -execdir %s %s id \\;" % (_G, _L),
        "find_exec_two_quoted": (
            "find . ! -name 'x ; echo' ! -name 'y ; printf' -exec %s %s id \\;" % (_G, _L)
        ),
        "find_exec_quoted_semi_option": (
            "find . ! -name 'x ; echo' -exec %s -p 22 %s id \\;" % (_G, _L)
        ),
        "find_exec_quoted_semi_copy": (
            "find . ! -name 'x ; echo' -exec @(sc|x)p f %s:/tmp/f \\;" % _L
        ),
        "watch_quoted_semi": "watch -t 'x ; echo' %s %s id" % (_G, _L),
        "parallel_quoted_semi": "parallel --tag 'x ; echo' %s %s ::: id" % (_G, _L),
    }
)
# A function named like a data reader runs what it is given.
_REFUSED.update(
    {
        "echo_function_shift": 'shopt -s extglob\necho(){ shift; "$@"; }\necho dummy %s %s id'
        % (_G, _L),
        "echo_function": 'shopt -s extglob\necho(){ "$@"; }\necho %s %s id' % (_G, _L),
        "echo_function_keyword": (
            'shopt -s extglob\nfunction echo { shift; "$@"; }\necho dummy %s %s id' % (_G, _L)
        ),
        "ls_function": 'shopt -s extglob\nls(){ "$@"; }\nls %s %s id' % (_G, _L),
    }
)
for _runner in ("xargs", "env", "sudo", "command", "timeout 5"):
    _REFUSED["top_" + _runner.split()[0]] = "%s %s %s id" % (_runner, _G, _L)
    _REFUSED["payload_" + _runner.split()[0]] = "bash -O extglob -c '%s %s %s id'" % (
        _runner,
        _G,
        _L,
    )

# An ssh-shaped extglob word is refused in any position, an argument too: the declared
# fail-closed over-refusal. Origin/main allows each of these lines.
_OVER_REFUSED = {
    "ls_extglob_arg": "bash -O extglob -c 'ls @(ss|x)h 0'",
    # A quote inside a group leaves its ``)`` unproven, so the rest of the word is anything.
    "printf_quoted_word": 'bash -O extglob -c \'printf "%%s\\n" @("README.md"|docs) %s\'' % _L,
    "ls_extglob_arg_unwrapped": "ls @(ss|x)h 0",
    "ls_quoted_semi_arg": "ls 'a ; find . -exec' @(ss|x)h 0",
    "payload_ls_quoted_semi_arg": "bash -O extglob -c \"ls 'a ; find . -exec' @(ss|x)h 0\"",
}

# The same lists with the names written out pass, as on origin/main.
_ALLOWED = {
    "ls_plain_names": "ls %s xh 0" % _V,
    "payload_ls_plain_names": "bash -O extglob -c 'ls %s xh 0'" % _V,
    "printf_plain_globs": 'printf "%s\\n" src* test* 0',
    "payload_printf_plain_globs": "bash -c 'printf \"%s\\n\" src* test* 0'",
    "payload_printf_plain_names": "bash -c 'printf \"%%s\\n\" README.md docs %s'" % _L,
    # A group that cannot name an ssh program is left alone in any position.
    "printf_extglob_arg": "bash -O extglob -c 'printf \"%%s\\n\" @(src*|test*) 0'",
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_an_extglob_bash_runs_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_OVER_REFUSED))
def test_an_argument_position_extglob_is_a_declared_over_refusal(key):
    # Current verdict: refused (fail closed). Origin/main allows it. The floor does not try to
    # prove that bash leaves an argument alone, so it refuses rather than read the line wrong.
    assert _denied_by(_OVER_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_ALLOWED))
def test_the_same_list_with_plain_names_is_allowed(key):
    assert _denied_by(_ALLOWED[key]) is None, key


def test_many_argument_extglobs_cost_linear_work():
    # Every group is read in the one walk over the frame's words, so up to n=12 multi-name
    # groups the gate's work grows linearly. Refused, as each single group is.
    _assert_scan_is_linear(
        lambda n: "ls " + " ".join(["@(ss|sc|sft|x)@(h|p)"] * n) + " 0", (4, 8, 12), denied=True
    )
