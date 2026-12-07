"""A live extglob in argument position is judged by what it can expand to.

A command-word extglob, or the word a wrapper main's run reading (``_executed_program_indices``)
steps over runs, names its ssh verbs as before. Anywhere else the group is replaced by each
ssh-family name it can expand to and the floor's plain-name reading decides:
``bash -O extglob -c 'printf "%s\\n" @(src*|test*) 0'`` reads as ``printf ... ssh 0`` and is
allowed, as on main, while ``find . -exec @(ss|x)h localhost id \\;`` reads as
``find . -exec ssh localhost id \\;`` and is refused, as the plain spelling is. A verb glued to a
separator inside one token, and a substitution the floor cannot read, keep counting (fail closed).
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
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_program_position_extglob_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_ALLOWED))
def test_an_argument_position_extglob_is_allowed(key):
    assert _denied_by(_ALLOWED[key]) is None, key


def test_many_argument_extglobs_cost_linear_work():
    # Each argument extglob is judged by one substitution read; a read nested in it keeps the
    # other extglobs' verbs rather than substituting again, so up to n=12 multi-name groups the
    # gate's work grows linearly (it grew about 5x per two more groups before). Still refused.
    _assert_scan_is_linear(
        lambda n: "ls " + " ".join(["@(ss|sc|sft|x)@(h|p)"] * n) + " 0", (4, 8, 12), denied=True
    )
