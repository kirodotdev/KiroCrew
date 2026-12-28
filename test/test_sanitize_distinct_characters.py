"""The text cleaning judges each distinct character once, with the cleaned string unchanged.

``sanitize_string`` and ``strip_hidden_unicode`` run in front of credential
redaction on validated string fields and tool replies. Both are checked
here against a per-character reference copy of their three passes (drop the hidden
characters except the shaping marks, NFC, judge each shaping mark by its surviving
neighbours), and for the number of ``unicodedata.category`` calls a long ASCII text
costs, which is bounded by its distinct characters, not its length.
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from kiro_crew.validation_parts import text_sanitizer as ts

_HIDDEN = frozenset({"Cc", "Cf", "Cs"})
_MARKS = frozenset({"\u200c", "\u200d", "\u200e", "\u200f"})
_CONTROL = frozenset({"\n", "\r", "\t"})


def _ref_drop(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if ch in _CONTROL or ch in _MARKS or unicodedata.category(ch) not in _HIDDEN
    )


def _ref_strip(text: str) -> str:
    kept = _ref_drop(text)
    total = len(kept)
    out = []
    for i, ch in enumerate(kept):
        if ch not in _MARKS:
            out.append(ch)
            continue
        left = i - 1
        while left >= 0 and kept[left] in _MARKS:
            left -= 1
        right = i + 1
        while right < total and kept[right] in _MARKS:
            right += 1
        prev_ch = kept[left] if left >= 0 else ""
        next_ch = kept[right] if right < total else ""
        if (prev_ch and not prev_ch.isascii()) or (next_ch and not next_ch.isascii()):
            out.append(ch)
    return "".join(out)


def _ref_sanitize(text: str) -> str:
    return ts._trim_edges(_ref_strip(unicodedata.normalize("NFC", _ref_drop(text))))


def _assert_matches_reference(text: str) -> None:
    assert ts.strip_hidden_unicode(text) == _ref_strip(text), repr(text)
    assert ts.sanitize_string(text) == _ref_sanitize(text), repr(text)


def _counting_category(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    real_category = unicodedata.category

    def counting(ch: str) -> str:
        asked.append(ch)
        return real_category(ch)

    monkeypatch.setattr(unicodedata, "category", counting)
    return asked


def test_the_rule_constants_are_the_ones_the_reference_copies() -> None:
    assert ts._HIDDEN_CATEGORIES == _HIDDEN
    assert ts._ALLOWED_FORMAT == _MARKS
    assert ts._ALLOWED_CONTROL == _CONTROL


def test_a_long_ascii_text_asks_the_category_of_each_distinct_character_twice_at_most(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alphabet = "abcdefghij 0123456789,./:\n"
    text = (alphabet * (10_000 // len(alphabet) + 1))[:10_000]
    assert len(text) == 10_000 and len(set(text)) == 26
    asked = _counting_category(monkeypatch)

    cleaned = ts.sanitize_string(text)

    assert cleaned == text.strip()
    assert len(asked) <= 2 * 26, f"{len(asked)} category calls for a {len(text)}-character text"


def test_the_drop_asks_the_category_of_each_distinct_character_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "caf\u00e9 \u4e2d\u6587\tline\n\u200b\u200d\x07 caf\u00e9 \u4e2d\u6587\tline\n" * 50
    asked = _counting_category(monkeypatch)

    kept = ts._drop_hidden_except_marks(text)

    assert len(asked) == len(set(asked))
    assert kept == _ref_drop(text)


@pytest.mark.parametrize(("edge", "kept"), [("a", False), ("\u00e9", True)])
def test_a_run_of_shaping_marks_is_judged_once_however_long(
    monkeypatch: pytest.MonkeyPatch, edge: str, kept: bool
) -> None:
    looked_up: list[str] = []

    class Counting(frozenset[str]):
        def __contains__(self, ch: object) -> bool:
            looked_up.append(str(ch))
            return super().__contains__(ch)

    run = "\u200d\u200e" * 1_000
    text = edge + run + "b"
    monkeypatch.setattr(ts, "_ALLOWED_FORMAT", Counting(ts._ALLOWED_FORMAT))

    assert ts.strip_hidden_unicode(text) == edge + (run if kept else "") + "b"
    assert len(looked_up) <= 2 * len(text)


def _code_points() -> list[int]:
    hidden = [cp for cp in range(0x110000) if unicodedata.category(chr(cp)) in _HIDDEN]
    rest = range(0x3000, 0x110000, 97)
    return sorted(set(hidden) | set(range(0x3000)) | set(rest))


def test_every_hidden_code_point_and_a_sample_of_the_rest_match_the_reference() -> None:
    for cp in _code_points():
        ch = chr(cp)
        _assert_matches_reference(ch)
        _assert_matches_reference("a" + ch + "b")
        _assert_matches_reference("\u00e9" + ch + "\u00e9")
        _assert_matches_reference("a\u200d" + ch + "\u200db")


_ALPHABET = (
    list("abcXYZ019 .-_/\\\t\n\r")
    + ["\x00", "\x07", "\x1b", "\x7f", "\x85", "\u00ad"]
    + sorted(_MARKS)
    + ["\u200b", "\u2060", "\ufeff", "\u202e", "\u2066", "\u2069", "\u061c"]
    + ["\u0301", "\u0308", "\u093f", "\ufe0f", "e", "\u00e9", "\u212a", "\u4e2d", "\U0001f600"]
    + ["e\u0301", "e\u200b\u0301", "\u200b\u0308"]
    + ["\ud800", "\udfff", "\U000e0041", "\ue000"]
)


def test_a_seeded_random_corpus_matches_the_reference() -> None:
    rng = random.Random(58431)
    for _ in range(5000):
        text = "".join(rng.choice(_ALPHABET) for _ in range(rng.randrange(0, 41)))
        _assert_matches_reference(text)


def test_a_text_with_nothing_to_drop_and_no_shaping_mark_comes_back_as_the_same_object() -> None:
    ascii_text = "row 0123: status ok, path /srv/app/data/file.json\n" * 40
    other_text = "row 0123: \u72b6\u6001 ok, caf\u00e9 \u4e2d\u6587\n" * 40
    assert ts.strip_hidden_unicode(ascii_text) is ascii_text
    assert ts.strip_hidden_unicode(other_text) is other_text

    one_dropped = ascii_text + "\u200b" + ascii_text
    cleaned = ts.strip_hidden_unicode(one_dropped)
    assert cleaned is not one_dropped
    assert cleaned == _ref_strip(one_dropped) == ascii_text + ascii_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("AKIA\u200dIOSFODNN7", "AKIAIOSFODNN7", id="a mark between two ASCII"),
        pytest.param("AKIA\u200d\u200dIOSF", "AKIAIOSF", id="a run of marks"),
        pytest.param("AKIA\u200b\u200dIOSF", "AKIAIOSF", id="a stripped character"),
        pytest.param(
            "\U0001f468\u200d\U0001f4bb", "\U0001f468\u200d\U0001f4bb", id="a mark beside emoji"
        ),
        pytest.param("\u0915\u094d\u200c\u0937", "\u0915\u094d\u200c\u0937", id="a mark in Indic"),
        pytest.param("e\u200b\u0301", "\u00e9", id="NFC composes across a dropped character"),
    ],
)
def test_the_named_cases_match_the_reference_and_the_literal(text: str, expected: str) -> None:
    assert ts.sanitize_string(text) == _ref_sanitize(text) == expected
    if "\u0301" not in text:
        assert ts.strip_hidden_unicode(text) == _ref_strip(text) == expected
