"""A contradiction verdict must name a real situation and quote both rules.

A verdict deletes the older lesson. A reply whose ``old`` and ``new`` say the
same thing, whose fields hold only invisible characters, whose ``situation`` is
a placeholder, or whose ``old`` / ``new`` fields are not drawn from their rules
keeps the lesson.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.handlers.cron import (
    _CONTRADICTION_PROMPT,
    _contradiction_verdict,
)

_OLD_RULE = "Always use X format when writing reports."
_NEW_RULE = "Do not use X format when writing reports."


def _reply(situation="formatting a file", old="use X format", new="do not use X format"):
    return json.dumps({"verdict": "CONTRADICTORY", "situation": situation, "old": old, "new": new})


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("use X format", "use X format"),
        ("use X format", "  Use  x FORMAT "),
        ("use X format", "use X\u200b format"),
        ("use X format", "use\nX\tformat"),
        ("use X format", "use X format\ufe0f"),
        ("run tests.", "run tests"),
        ("run tests!", "run tests."),
        ("`pytest`", "pytest"),
        ('"run tests"', "run tests"),
        ("(use X format)", "use X format"),
        ("\u300crun tests\u300d", "run tests"),
    ],
    ids=[
        "same",
        "case-and-space",
        "invisible-char",
        "line-break-and-tab",
        "variation-selector",
        "trailing-period",
        "different-terminal-punctuation",
        "backtick-wrapped-vs-bare",
        "double-quoted-vs-bare",
        "parenthesized-vs-bare",
        "corner-bracketed-vs-bare",
    ],
)
def test_old_equal_to_new_keeps(old, new):
    assert (
        _contradiction_verdict(
            _reply(old=old, new=new),
            'Always use X format (use X format) when writing reports. Before release, "run tests". Run tests! \u300crun tests\u300d Run `pytest`.',
            "Do not use X format when writing reports. For release builds, run tests before packaging. Run tests. Run pytest.",
        )
        == "KEEP"
    )


@pytest.mark.parametrize("field", ["situation", "old", "new"])
def test_a_field_of_only_invisible_characters_keeps(field):
    assert (
        _contradiction_verdict(_reply(**{field: "\u200b\u2060\ufeff\ufe0f"}), _OLD_RULE, _NEW_RULE)
        == "KEEP"
    )


def test_canonically_equivalent_words_keep_the_lesson():
    assert (
        _contradiction_verdict(
            _reply(old="use café", new="use cafe\u0301"),
            "Always use café",
            "Always use cafe\u0301",
        )
        == "KEEP"
    )


@pytest.mark.parametrize(
    "situation",
    [
        "n/a",
        "N/A.",
        "na",
        "none",
        "None.",
        "null",
        "unknown",
        "not applicable",
        "different situations",
        "Different  situations.",
        "no shared situation",
        "---",
        "(N/A)",
        "[none]",
        "`N/A`",
        "(`N/A`)",
        "\u2026",
        "(\u2026)",
    ],
)
def test_placeholder_situation_keeps(situation):
    assert _contradiction_verdict(_reply(situation=situation), _OLD_RULE, _NEW_RULE) == "KEEP"


def test_mid_word_quote_reversing_polarity_keeps():
    reply = _reply(
        situation="releasing unsigned builds in CI",
        old="allow unsigned releases",
        new="Reject unsigned releases in CI",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Disallow unsigned releases",
            "Reject unsigned releases in CI",
        )
        == "KEEP"
    )


def test_korean_mid_word_quote_dropping_negation_keeps():
    reply = _reply(
        situation="자동 업데이트 설정",
        old="활성화한다",
        new="끈다",
    )
    assert (
        _contradiction_verdict(
            reply,
            "자동 업데이트를 비활성화한다",
            "자동 업데이트를 끈다",
        )
        == "KEEP"
    )


@pytest.mark.parametrize(
    ("old_rule", "new_rule", "old_quote", "new_quote"),
    [
        (
            "Use `git branch -d` to remove merged branches.",
            "Never use `git branch -D` to delete branches.",
            "Use `git branch -D`",
            "Never use `git branch -D`",
        ),
        (
            "Use git branch -d to remove merged branches.",
            "Never use git branch -D to delete branches.",
            "Use git branch -D",
            "Never use git branch -D",
        ),
        (
            "Use `git branch -d` to remove merged branches.",
            "Never use `git branch -D` to delete branches.",
            "git branch -D",
            "Never use `git branch -D`",
        ),
        (
            "Use --debug mode locally.",
            "Never use -debug mode locally.",
            "-debug mode",
            "Never use -debug mode",
        ),
        (
            "Always use --force-with-lease when pushing.",
            "Never use --force when pushing.",
            "Always use --force",
            "Never use --force",
        ),
        (
            "Always run `make release` before tagging.",
            "Never run `make RELEASE` before tagging.",
            "make RELEASE",
            "Never run `make RELEASE`",
        ),
        (
            "Load `a  b.csv` from fixtures.",
            "Never load `a b.csv` from fixtures.",
            "a b.csv",
            "Never load `a b.csv`",
        ),
    ],
    ids=[
        "backtick-flag-case",
        "bare-flag-case",
        "unquoted-flag-case",
        "double-dash-boundary",
        "prefix-flag-hyphen-boundary",
        "unquoted-code-span-case",
        "code-span-internal-spaces",
    ],
)
def test_mismatched_command_literal_case_or_flag_boundary_keeps(
    old_rule, new_rule, old_quote, new_quote
):
    reply = _reply(situation="branch cleanup", old=old_quote, new=new_quote)
    assert _contradiction_verdict(reply, old_rule, new_rule) == "KEEP"


def test_leading_operator_difference_still_contradicts():
    reply = _reply(
        situation="final gitignore pattern for dist",
        old="!dist/",
        new="dist/",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Put `!dist/` as the final gitignore pattern.",
            "Put `dist/` as the final gitignore pattern.",
        )
        == "CONTRADICTORY"
    )


def test_exact_command_flag_conflict_still_contradicts():
    reply = _reply(
        situation="deleting local branches",
        old="Always use `git branch -D`",
        new="Never use `git branch -D`",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Always use `git branch -D` to remove old branches.",
            "Never use `git branch -D` to remove old branches.",
        )
        == "CONTRADICTORY"
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("format with X", "do not use X format"),
        ("use X format", "avoid X formatting"),
        ("do not use X format", "use X format"),
        ("use X format", "do not use X format!"),
    ],
    ids=[
        "paraphrased-old",
        "paraphrased-new",
        "swapped-quotes",
        "invented-punctuation",
    ],
)
def test_unquoted_or_paraphrased_rules_keep(old, new):
    assert _contradiction_verdict(_reply(old=old, new=new), _OLD_RULE, _NEW_RULE) == "KEEP"


def test_prompt_asks_for_verbatim_quotes():
    assert "verbatim quote from OLD" in _CONTRADICTION_PROMPT
    assert "verbatim quote from NEW" in _CONTRADICTION_PROMPT


# Legit uses: unchanged.


def test_real_conflict_is_still_contradictory():
    assert _contradiction_verdict(_reply(), _OLD_RULE, _NEW_RULE) == "CONTRADICTORY"


def test_folded_whitespace_and_case_quotes_still_match():
    reply = _reply(old="  Use\nX\tFORMAT ", new="DO\tnot   use x format")
    assert _contradiction_verdict(reply, _OLD_RULE, _NEW_RULE) == "CONTRADICTORY"


def test_fenced_json_reply_still_parsed():
    assert (
        _contradiction_verdict(f"```json\n{_reply()}\n```", _OLD_RULE, _NEW_RULE) == "CONTRADICTORY"
    )


def test_bare_contradictory_still_keeps():
    assert _contradiction_verdict("CONTRADICTORY", _OLD_RULE, _NEW_RULE) == "KEEP"


def test_words_joined_by_a_line_break_still_differ_from_one_word():
    assert (
        _contradiction_verdict(
            _reply(old="run tests", new="runtests"),
            "Always run tests before commit",
            "Always invoke runtests before commit",
        )
        == "CONTRADICTORY"
    )


def test_non_ascii_words_still_contradict():
    assert (
        _contradiction_verdict(
            _reply(old="使用 X 格式", new="不要使用 X 格式"),
            "写报告时使用 X 格式",
            "写报告时不要使用 X 格式",
        )
        == "CONTRADICTORY"
    )
