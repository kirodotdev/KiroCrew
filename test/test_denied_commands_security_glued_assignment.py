"""Tests for a control operator glued to an assignment before a credential mint.

``true;T=token`` is one word to the tokenizer, so ``T`` was never bound and the mint
``true;T=token; <name> $T`` was allowed while its spaced twin was refused.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _NAME, _RULE_MINT, _TOK, Q, _denied_by

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.mark.parametrize("op", [";", "&&", "||", "&"])
@pytest.mark.parametrize(
    "shape",
    [
        "true{op}T=" + _TOK + "; " + _NAME + " $T",
        "true{op}T+=" + _TOK + "; " + _NAME + " $T",
        "true{op}T=$(echo " + _TOK + "); " + _NAME + " $T",
        "true{op}P=" + _NAME + "; $P " + _TOK,
    ],
)
def test_a_glued_assignment_mint_is_refused_as_its_spaced_twin(shape, op):
    glued = shape.format(op=op)
    spaced = shape.format(op=f" {op} ")
    assert _denied_by(spaced) == _RULE_MINT
    assert _denied_by(glued) == _RULE_MINT


@pytest.mark.parametrize("op", [";", "&&", "||", "&"])
@pytest.mark.parametrize("gap", [" ", "\t"])
def test_a_blank_before_the_glued_operator_does_not_hide_the_mint(op, gap):
    assert _denied_by("true" + gap + op + "T=" + _TOK + "; " + _NAME + " $T") == _RULE_MINT
    assert _denied_by("true" + gap + op + "P=" + _NAME + "; $P " + _TOK) == _RULE_MINT


@pytest.mark.parametrize(
    "cmd",
    [
        "echo a;b=1",
        "make;CC=gcc make",
        "ls&&X=1 env",
        "git status;GIT_PAGER=cat git log",
        "cd src&&PYTHONPATH=. python -m pytest",
        "echo done>&2;X=1",
        _NAME + " chat -m 'hi';T=1",
        "echo 'a;T=" + _TOK + "'; " + _NAME + " $T",
        "echo " + Q + "x;T=" + _TOK + Q + "; " + _NAME + " chat",
        "echo ${A:-x;T=" + _TOK + "}; " + _NAME + " $T",
        "echo a\\;T=" + _TOK + "; " + _NAME + " $T",
    ],
)
def test_ordinary_and_quoted_glued_text_stays_allowed(cmd):
    assert _denied_by(cmd) is None
