"""The scanner leg judges a frame without its escaped-opener spans, and only that span.

An escaped ``\\$(`` or backtick is literal text where it stands; whether it runs one level down
is main's ``_substitution_reaches_self`` decision, taken first. The text outside every span is
still judged, so a self-ssh beside an escaped span, or after an unterminated one, is refused.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor_ssh_bodies as _bodies

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"

_REFUSED = {
    "self-ssh-outside-the-span": "bash -c 'echo \\$(x); %s -p 22 %s id'" % (_V, _L),
    "self-ssh-after-an-unterminated-span": "bash -c 'echo \\$(x\n%s -p 22 %s id'" % (_V, _L),
    "self-ssh-outside-a-backtick-span": "bash -c 'echo \\`x\\`; %s -p 22 %s id'" % (_V, _L),
    "top-level-line-mains-own-reading": "echo \\$(%s -p 22 %s id)" % (_V, _L),
}


@pytest.mark.parametrize("key", sorted(_REFUSED))
def test_a_self_ssh_outside_an_escaped_opener_span_is_refused(key):
    assert _denied_by(_REFUSED[key]) == _RULE, key


def test_the_span_blanks_only_the_escaped_opener():
    text = "echo \\$(a (b) c) d; e"
    out = _bodies._without_escaped_opener_spans(text)
    assert len(out) == len(text)
    assert out.endswith(" d; e") and "a" not in out[:-5], out


def test_an_unterminated_span_runs_to_the_end():
    text = "echo \\$(a\nb"
    assert _bodies._without_escaped_opener_spans(text) == "echo " + " " * 4 + "\n" + " "


# An escaped opener inside a double-quoted string is literal only to that string's closing
# quote. A span that ran past the quote hid a continuation-split self-ssh on the next line.
_SPLIT = "s\\\n%s -p 22 %s id" % (_V[1:], _L)
_SPAN_ENDS_AT_THE_QUOTE = {
    "bash-c-dq-paren": "bash -c 'echo \"\\$(\"\n%s'" % _SPLIT,
    "bash-c-dq-tick": "bash -c 'echo \"\\`\"\n%s'" % _SPLIT,
    "control-no-escape": "bash -c 'echo hi\n%s'" % _SPLIT,
    "unterminated-in-quotes": "bash -c 'echo \"\\$(x\n%s -p 22 %s id'" % (_V, _L),
}


@pytest.mark.parametrize("key", sorted(_SPAN_ENDS_AT_THE_QUOTE))
def test_a_span_opened_in_double_quotes_ends_at_the_closing_quote(key):
    assert _denied_by(_SPAN_ENDS_AT_THE_QUOTE[key]) == _RULE, key


# An escaped backtick OUTSIDE double quotes is one literal character and opens no span, so a
# continuation-split self-ssh between two such backticks (or after an unterminated one) is
# still judged and refused. Inside double quotes the backtick span still ends at the quote.
_UNQUOTED_BACKTICK_OPENS_NO_SPAN = {
    "tick-pair": "bash -c 'echo \\`; %s; echo \\`'" % _SPLIT,
    "tick-unterminated": "bash -c 'echo \\`; %s'" % _SPLIT,
}


@pytest.mark.parametrize("key", sorted(_UNQUOTED_BACKTICK_OPENS_NO_SPAN))
def test_an_unquoted_escaped_backtick_opens_no_span(key):
    assert _denied_by(_UNQUOTED_BACKTICK_OPENS_NO_SPAN[key]) == _RULE, key
