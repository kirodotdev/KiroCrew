"""A custom deny rule whose ``{m,n}`` body holds a non-ASCII digit.

``str.isdigit()`` is True for ``²``, but ``int("²")`` raises ``ValueError``.
``re`` reads such a brace as literal text, so the rule compiles; the gate's
regex screens must read it the same way instead of raising, or one saved rule
refuses every tool call as a crash.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.security.denied_rules import _DenyMatcher, is_safe_user_regex

_PATTERNS = ["tmp{1,²}x", "tmp{²}x", "a{1,²}a+$", "tmp{①,2}x", "(?:tmp+){1,١}"]


def _error(call, *args) -> str | None:
    """The exception ``call(*args)`` raises, as text; None when it returns."""
    try:
        call(*args)
    except Exception as exc:  # the defect is the raise itself
        return repr(exc)
    return None


@pytest.mark.parametrize("pattern", _PATTERNS)
def test_the_screens_do_not_raise(pattern: str) -> None:
    assert _error(is_safe_user_regex, pattern) is None


@pytest.mark.parametrize("pattern", _PATTERNS)
def test_the_matcher_builds_and_agrees_with_re(pattern: str) -> None:
    assert _error(_DenyMatcher, pattern) is None
    matcher = _DenyMatcher(pattern)
    for text in ["ls", "git status", pattern.rstrip("$"), "tmp{1,2}x"]:
        assert matcher.match(text) == bool(re.search(pattern, text)), text


@pytest.mark.parametrize("pattern", ["(?:tmp+){1,١}", "(?:tmp+){1,²}", "(a+){١}"])
def test_a_non_ascii_brace_after_a_quantified_group_stays_enabled(pattern: str) -> None:
    """``re`` reads the brace as literal text, so it repeats nothing."""
    assert _error(is_safe_user_regex, pattern) is None
    assert is_safe_user_regex(pattern) is True


def test_an_ascii_quantifier_is_still_read_as_one() -> None:
    matcher = _DenyMatcher("tmp{1,2}x")
    assert matcher.match("tmx") is False
    assert matcher.match("tmppx") is True
    assert matcher.match("tmpppx") is False
