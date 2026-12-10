"""A quote in a script whose words carry combining marks can still back a rule.

``memory_tier_policy.quote_check`` asks for ``MIN_QUOTE_TOKENS`` significant words. The
shared relevance tokenizer splits a word at every character that is not a letter or a
digit, and the vowel signs of Devanagari, Bengali, Tamil and Telugu words are neither,
so a whole sentence in those scripts held no word of three characters and every
verbatim quote failed.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import memory_tier_policy as mtp

HINDI = "हमेशा परीक्षण चलाओ"
BENGALI = "সবসময় পরীক্ষা চালাও আগে"
TAMIL = "எப்போதும் சோதனைகளை இயக்கு"
TELUGU = "ఎల్లప్పుడూ పరీక్షలను అమలు చేయండి"


def _person(content: str) -> dict:
    return {"role": "user", "content": content, "meta": {"human": True}}


def _embed(text: str) -> list[float]:
    """One shared direction, so a quote that passes the check is always backed."""
    return [1.0, 0.0, 0.0, 0.01]


@pytest.mark.parametrize(
    "quote",
    [
        pytest.param(HINDI, id="hindi"),
        pytest.param(BENGALI, id="bengali"),
        pytest.param(TAMIL, id="tamil"),
        pytest.param(TELUGU, id="telugu"),
    ],
)
def test_a_verbatim_quote_in_a_combining_mark_script_passes(quote: str) -> None:
    rows = [_person(f"Ok. {quote}, thanks.")]
    assert mtp.quote_check(quote, rows) == mtp.QUOTE_PASS


def test_a_single_word_in_such_a_script_is_still_too_short() -> None:
    assert mtp.quote_check("हमेशा", [_person("हमेशा")]) == mtp.QUOTE_FAIL


def test_words_without_combining_marks_count_as_before() -> None:
    rows = [_person("Please always run the linter, no force push")]
    assert mtp.quote_check("no force push", rows) == mtp.QUOTE_FAIL
    assert mtp.quote_check("always run the linter", rows) == mtp.QUOTE_PASS


def test_a_quote_the_person_never_wrote_still_fails() -> None:
    assert mtp.quote_check(HINDI, [_person("always run the linter")]) == mtp.QUOTE_FAIL


def test_enforce_keeps_a_backed_standing_rule_written_in_such_a_script() -> None:
    lesson = {"rule": "Run the tests before every commit", "applies": "always", "user_quote": HINDI}
    answer = {"lessons": [lesson]}
    rows = [_person(HINDI)]
    quotes = asyncio.run(mtp.gather_quotes(answer, rows, ask=None, embed=_embed))
    policy = mtp.apply_tier_policy(answer, rows, mtp.MODE_ENFORCE, quotes=quotes)
    assert policy.demoted == 0
    assert policy.backed == 1
    assert policy.result["lessons"][0]["applies"] == "always"
