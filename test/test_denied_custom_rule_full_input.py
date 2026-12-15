"""A custom deny rule with fixed text before each top-level ``.*`` gap scans the whole command.

The forward fragment walk is exact when every fragment before the last has a fixed
width and holds no line break, and each gap is kept inside one line as the whole
regex's ``.`` is. Such a rule takes that uncapped walk instead of the 2,000-character
window; shapes the walk could miss keep the exact, capped engine they had.
"""

from __future__ import annotations

import random
import re

import pytest

from kiro_crew.security import (
    _DENY_FALLBACK_SCAN_MAX_CHARS,
    _DenyMatcher,
    _matches_full_input,
    is_denied,
)

_RULE = "wipe-tool .*--everything"
_PAD = "a" * (_DENY_FALLBACK_SCAN_MAX_CHARS + 100)


def test_a_second_part_past_the_cap_is_denied():
    command = f"wipe-tool {_PAD} --everything"
    assert len(command) > _DENY_FALLBACK_SCAN_MAX_CHARS + 100
    assert _DenyMatcher(_RULE)._bounded is False
    assert _matches_full_input(_RULE) is True
    assert is_denied(command, denied_regexes=[_RULE]) is not None


@pytest.mark.parametrize(
    "command",
    [
        "wipe-tool --everything",
        "wipe-tool " + "a" * (_DENY_FALLBACK_SCAN_MAX_CHARS - 40) + " --everything",
    ],
)
def test_a_command_under_the_cap_is_denied(command):
    assert is_denied(command, denied_regexes=[_RULE]) is not None


@pytest.mark.parametrize(
    "command",
    [
        "wipe-tool --dry-run",
        "ls --everything",
        "--everything wipe-tool",
        "wipe-tool --dry-run\nls --everything",
        f"wipe-tool {_PAD}\nls --everything",
    ],
)
def test_a_command_without_both_parts_in_order_on_one_line_is_allowed(command):
    assert is_denied(command, denied_regexes=[_RULE]) is None


def test_every_gap_of_a_three_part_rule_may_pass_the_cap_on_one_line():
    rule = "fetch-tool .*--out .*secret"
    assert is_denied(f"fetch-tool {_PAD} --out {_PAD} secret", denied_regexes=[rule]) is not None
    assert is_denied(f"fetch-tool {_PAD} --out {_PAD}\nsecret", denied_regexes=[rule]) is None


def test_the_bounded_class_spelling_still_denies_past_the_cap():
    rule = r"wipe-tool [^;&|\n]*--everything"
    assert is_denied(f"wipe-tool {_PAD} --everything", denied_regexes=[rule]) is not None


@pytest.mark.parametrize(
    ("pattern", "text"),
    [
        (r"(ab|a).*b", "ab"),
        (r"xa?.*ab", "xab"),
        (r"a.+b.*c", "axbcb"),
        (r"needle \S+ .* tail", "needle zzz qqq tail"),
        (r"a\s.*b", "a\nb"),
        (r"a$.*b", "a"),
        (r"curl.*ba+a+$", "curl baa"),
        (r"curl.*b(a+)(a+)$", "curl baa"),
        (r"foo.*+bar", "foo x bar"),
    ],
)
def test_a_shape_the_walk_could_miss_keeps_the_exact_engine(pattern, text):
    matcher = _DenyMatcher(pattern)
    assert matcher._bounded is True
    assert _matches_full_input(pattern) is False
    assert matcher.match(text) is (re.search(pattern, text, re.IGNORECASE) is not None)


def test_the_walk_agrees_with_re_search():
    rng = random.Random(52913)
    atoms = ["a", "b", "x", " ", "-", ".", "[ab]", "[]a]", "[^]a]", r"\w", r"\S"]
    atoms += [r"\b", r"\B", "^", r"\A", "$", r"\Z", r"\s", r"\x61", r"\0", "[^a]"]
    tails = ["a", "ab+", "(ab|a)", "a?b", r"x\S+", "x$", "ab{2}", r"a\sb"]
    walked = checked = 0
    for _ in range(600):
        heads = ["".join(rng.choice(atoms) for _ in range(rng.randint(1, 3))) for _ in range(2)]
        gap = rng.choice([".*", ".*", ".*?", ".*+"])
        pattern = gap.join(heads[: rng.randint(1, 2)] + [rng.choice(tails)])
        matcher = _DenyMatcher(pattern)
        if matcher._disabled:
            continue
        walked += not matcher._bounded
        assert _matches_full_input(pattern) is (not matcher._bounded), pattern
        for _ in range(20):
            text = "".join(rng.choice("ab -x\n") for _ in range(rng.randint(0, 14)))
            expected = re.search(pattern, text, re.IGNORECASE) is not None
            assert matcher.match(text) is expected, (pattern, text)
            checked += 1
    assert walked > 100
    assert checked > 8000
