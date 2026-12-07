"""A live extglob in argument position is judged by what it can expand to.

A command-word extglob, or the word a wrapper main's run reading (``_executed_program_indices``)
steps over runs, names its ssh verbs as before. Anywhere else the walk reads the word as each
ssh-family name it can expand to, at its own index of the frame's words:
``bash -O extglob -c 'printf "%s\\n" @(src*|test*) 0'`` reads as ``printf ... ssh 0`` and is
allowed, as on main, while ``find . -exec @(ss|x)h localhost id \\;`` reads as
``find . -exec ssh localhost id \\;`` and is refused, as the plain spelling is. The words are
never joined and split again, so a quoted separator in another word stays inside that word. A
verb glued to a separator inside one token keeps counting as written (fail closed).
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
# Each runner main unwraps keeps the word after it in run position.
_REFUSED = {
    "extglob_program_index0": "bash -O extglob -c '@(s?|x)%s %s id'" % (_V, _L),
    "extglob_after_semi": "bash -O extglob -c 'true;/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_after_amp": "bash -O extglob -c 'true&&/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_after_spaced_semi": "bash -O extglob -c 'true; /usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_glued_assign": "bash -O extglob -c 'x=1;/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_in_if": "bash -O extglob -c 'if true; then /usr/bin/@(ss|x)h %s id; fi'" % _L,
}
# An extglob after a runner main's run reading does not unwrap (``find -exec``, ``parallel``,
# ``watch``) is judged by substitution: spelled ``ssh``, main refuses it, so it stays refused.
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
for _runner in ("xargs", "env", "sudo", "command", "timeout 5"):
    _REFUSED["top_" + _runner.split()[0]] = "%s %s %s id" % (_runner, _G, _L)
    _REFUSED["payload_" + _runner.split()[0]] = "bash -O extglob -c '%s %s %s id'" % (
        _runner,
        _G,
        _L,
    )

# An extglob in ARGUMENT position is a file name: allowed, the same verdict main gives.
_ALLOWED = {
    "printf_extglob_arg": "bash -O extglob -c 'printf \"%%s\\n\" @(src*|test*) 0'",
    "printf_quoted_word": 'bash -O extglob -c \'printf "%%s\\n" @("README.md"|docs) %s\'' % _L,
    "ls_extglob_arg": "bash -O extglob -c 'ls @(ss|x)h 0'",
    "ls_extglob_arg_unwrapped": "ls @(ss|x)h 0",
    # The quoted ``;`` is inside ``ls``'s own argument, so the group is still a file name.
    "ls_quoted_semi_arg": "ls 'a ; find . -exec' @(ss|x)h 0",
    "payload_ls_quoted_semi_arg": "bash -O extglob -c \"ls 'a ; find . -exec' @(ss|x)h 0\"",
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_program_position_extglob_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_ALLOWED))
def test_an_argument_position_extglob_is_allowed(key):
    assert _denied_by(_ALLOWED[key]) is None, key


def test_many_argument_extglobs_cost_linear_work():
    # Each argument extglob is read in place, in the one walk over the frame's words, so up to
    # n=12 multi-name groups the gate's work grows linearly. The ``|`` in one group ends the
    # ``ls`` argv for main's readers, which puts the next group in a run position: still refused.
    _assert_scan_is_linear(
        lambda n: "ls " + " ".join(["@(ss|sc|sft|x)@(h|p)"] * n) + " 0", (4, 8, 12), denied=True
    )
