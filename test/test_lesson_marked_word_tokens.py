"""The shared lesson tokenizer keeps a word that holds a combining mark whole.

The vowel signs and the virama of Devanagari, Bengali, Tamil and Telugu are combining
marks, which ``str.isalnum`` rejects, so a split at every non-alphanumeric character cuts
such a word at each sign and keeps only stray runs of bare consonants (nothing at all for
a short Hindi sentence). Each run of letters, digits and marks is also kept whole. No
token is ever removed, and text whose lowercased form holds no combining mark tokenizes
as before.
"""

from __future__ import annotations

import unicodedata

import pytest

from kiro_crew import lesson_validation as lv
from kiro_crew.lesson_validation import _relevance_tokens, _row_tokens

HINDI = "हमेशा परीक्षण चलाओ"
HINDI_OTHER = "कभी सीधे मुख्य शाखा पर मत भेजो"
BENGALI = "সবসময় পরীক্ষা চালাও আগে"
TAMIL = "எப்போதும் சோதனைகளை இயக்கு"
TELUGU = "ఎల్లప్పుడూ పరీక్షలను అమలు చేయండి"

#: Every word of three characters or more, spelled out.
WHOLE_WORDS = [
    pytest.param(HINDI, {"हमेशा", "परीक्षण", "चलाओ"}, id="hindi"),
    pytest.param(HINDI_OTHER, {"कभी", "सीधे", "मुख्य", "शाखा", "भेजो"}, id="hindi-other"),
    pytest.param(BENGALI, {"সবসময়", "পরীক্ষা", "চালাও", "আগে"}, id="bengali"),
    pytest.param(TAMIL, {"எப்போதும்", "சோதனைகளை", "இயக்கு"}, id="tamil"),
    pytest.param(TELUGU, {"ఎల్లప్పుడూ", "పరీక్షలను", "అమలు", "చేయండి"}, id="telugu"),
]

#: The stray pieces the alphanumeric split alone leaves of those sentences.
STRAY_PIECES = [
    pytest.param(BENGALI, {"সবসময"}, id="bengali"),
    pytest.param(TAMIL, {"இயக"}, id="tamil"),
    pytest.param(TELUGU, {"అమల", "షలన"}, id="telugu"),
]

#: Text with no combining mark, with the tokens the alphanumeric split yields for it.
UNMARKED = [
    pytest.param(
        "always run the tests before a commit",
        {"always", "before", "commit", "run", "tests", "the"},
        id="ascii",
    ),
    pytest.param(
        "toujours exécuter les tests avant de pousser la branche protégée",
        {"avant", "branche", "exécuter", "les", "pousser", "protégée", "tests", "toujours"},
        id="accented-latin",
    ),
    pytest.param(
        "всегда запускай линтер перед коммитом",
        {"всегда", "запускай", "коммитом", "линтер", "перед"},
        id="cyrillic",
    ),
    pytest.param(
        "提交之前总是运行测试",
        {
            "之前",
            "交之",
            "前总",
            "总是",
            "提交",
            "提交之前总是运行测试",
            "是运",
            "测试",
            "行测",
            "运行",
        },
        id="cjk",
    ),
    pytest.param("检查redis缓存", {"redis", "检查", "检查redis缓存", "缓存"}, id="cjk-mixed"),
]


@pytest.mark.parametrize("sentence, words", WHOLE_WORDS)
def test_each_whole_word_of_a_marked_script_is_a_token(sentence: str, words: set[str]) -> None:
    assert words <= _relevance_tokens(sentence)


@pytest.mark.parametrize("sentence, pieces", STRAY_PIECES)
def test_no_token_the_alphanumeric_split_made_is_removed(sentence: str, pieces: set[str]) -> None:
    assert pieces <= _relevance_tokens(sentence)


def test_a_marked_word_under_three_characters_is_not_a_token() -> None:
    # ``से`` is a letter and a vowel sign, two characters; ``पहल`` is the bare piece of ``पहले``.
    assert _relevance_tokens("कमिट से पहले") == {"कमिट", "पहल", "पहले"}


@pytest.mark.parametrize("text, tokens", UNMARKED)
def test_text_without_a_combining_mark_tokenizes_as_before(text: str, tokens: set[str]) -> None:
    assert not any(unicodedata.category(ch).startswith("M") for ch in text.lower())
    assert _relevance_tokens(text) == frozenset(tokens)


def test_the_cached_row_path_keeps_the_same_words() -> None:
    assert {"हमेशा", "परीक्षण", "चलाओ"} <= _row_tokens(HINDI)
    assert _row_tokens(HINDI) == _relevance_tokens(HINDI)
    long_row = (HINDI + " ") * 200
    assert len(long_row) > lv._MAX_CACHED_ROW_CHARS
    assert _row_tokens(long_row) == _relevance_tokens(long_row)


def test_a_capital_dotted_i_is_lowercased_to_a_letter_and_a_mark_and_kept_whole() -> None:
    lowered = "İstanbul office".lower()
    assert unicodedata.category(lowered[1]) == "Mn"
    assert _relevance_tokens("İstanbul office") == {"office", "stanbul", "i\u0307stanbul"}


def test_ascii_text_never_reaches_the_mark_aware_table(monkeypatch) -> None:
    class Unreachable(dict):
        def __missing__(self, cp: int) -> int:
            raise AssertionError("the table is read for ASCII text")

    monkeypatch.setattr(lv, "_NON_WORD_TO_SPACE", Unreachable(), raising=False)
    assert _relevance_tokens("always run the tests") == {"always", "run", "the", "tests"}
