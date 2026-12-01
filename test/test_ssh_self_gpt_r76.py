"""A live extglob is read wherever it sits, including in argument position: a documented
fail-closed OVER-refusal.

``bash -O extglob -c 'printf "%s\\n" @(src*|test*) 0'`` prints two globbed words, yet the floor
reads the ``@(src*|test*)`` opener as a program that fails closed to the ssh family (the matcher
does not resolve ``src*`` / ``test*`` against a verb, so it refuses the spelling it cannot read).
Origin/main allows these commands; the floor refuses them. The refusal is FAIL-CLOSED -- it shows
nothing and runs nothing -- so it is a safe over-refusal, not a bypass.

Telling an extglob a shell RUNS from one it only passes as an argument needs the program's
position, which inside a ``-O extglob -c`` body the frame mask erases (a command separator is
folded into a token the same way a quoted ``;`` in ``echo 'a;b'`` is). Separating a real command
boundary from quoted data there needs payload-aware separator tracking in the frame reader -- the
same cased-token follow-up named for the ``bash -n`` noexec over-refusal. Until then the extglob
reader stays position-blind and fail-closed, matching the floor's base behaviour.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"

# An extglob in a program (run) position names the ssh verb and is refused: the floor's job.
_REFUSED = {
    "extglob_program_index0": "bash -O extglob -c '@(s?|x)%s %s id'" % (_V, _L),
    "extglob_after_semi": "bash -O extglob -c 'true;/usr/bin/@(ss|x)h %s id'" % _L,
    "extglob_after_amp": "bash -O extglob -c 'true&&/usr/bin/@(ss|x)h %s id'" % _L,
}

# An extglob in ARGUMENT position is refused too -- the documented fail-closed over-refusal.
# Origin/main allows each of these; the floor fails closed because it cannot tell the position
# through the body mask. Documented here so a later position-aware reader updates the pin
# deliberately rather than silently.
_OVER_REFUSED_RESIDUAL = {
    "printf_extglob_arg": "bash -O extglob -c 'printf \"%%s\\n\" @(src*|test*) 0'",
    "printf_quoted_word": 'bash -O extglob -c \'printf "%%s\\n" @("README.md"|docs) %s\'' % _L,
    "ls_extglob_arg": "bash -O extglob -c 'ls @(ss|x)h 0'",
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_program_position_extglob_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


@pytest.mark.parametrize("key", sorted(_OVER_REFUSED_RESIDUAL))
def test_an_argument_position_extglob_is_a_documented_over_refusal(key):
    # Current verdict: refused (fail closed). Origin/main allows it; the floor cannot tell an
    # argument-position opener from a program through the body mask, so it refuses rather than
    # read the position wrong. Closing this needs payload-aware separator tracking (the same
    # follow-up as the bash -n noexec over-refusal).
    assert _denied_by(_OVER_REFUSED_RESIDUAL[key]) == _RULE, key
