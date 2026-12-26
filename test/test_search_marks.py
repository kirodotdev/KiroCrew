"""``search_marks``: where a search excerpt holds the words a query matched."""

from __future__ import annotations

import pytest

from kiro_crew.history_search import parse_search_query
from kiro_crew.search_marks import excerpt, match_spans


def _needles(query: str):
    return parse_search_query(query)[0]


def _cut(text: str, spans: list[tuple[int, int]]) -> list[str]:
    units = text.encode("utf-16-le")
    return [units[2 * a : 2 * b].decode("utf-16-le") for a, b in spans]


@pytest.mark.parametrize(
    "text, query, expected",
    [
        ("Straße and STRASSE", "strasse", ["Straße", "STRASSE"]),
        # Decomposed e + U+0301 and the composed é fold alike.
        ("cafe\u0301 au lait", "caf\u00e9", ["cafe\u0301"]),
        # Full-width letters fold onto plain ones.
        ("run \uff21\uff22\uff23 now", "abc", ["\uff21\uff22\uff23"]),
        ("a--force b", "--force", ["--force"]),
        ("修复了内存问题，另外还有泄漏", "内存泄漏", ["内存", "泄漏"]),
    ],
)
def test_a_match_in_the_fold_is_marked_whole_in_the_source(text, query, expected):
    assert _cut(text, match_spans(text, _needles(query))) == expected


def test_a_one_character_ascii_term_is_not_marked_but_a_one_character_word_is():
    assert match_spans("a b a", _needles("a b")) == []
    assert match_spans("我 and 你", _needles("我")) == [(0, 1)]


def test_an_excluded_term_and_an_empty_query_mark_nothing():
    assert match_spans("keep out the cache", _needles("keep -cache")) == [(0, 4)]
    assert match_spans("anything", []) == []
    assert match_spans("", _needles("word")) == []


def test_a_repeated_word_is_marked_each_time_and_overlaps_are_not_missed():
    assert match_spans("aaa", _needles("aa")) == [(0, 3)]
    assert match_spans("go go", _needles("go")) == [(0, 2), (3, 5)]


def test_a_forge_reference_is_not_marked_inside_a_longer_number():
    text = "see #4411, pull/4411 and pull/44110"
    assert _cut(text, match_spans(text, _needles("#4411"))) == ["#4411", "pull/4411"]


def test_a_forge_reference_cut_by_the_window_is_judged_on_the_whole_message():
    text = "fixed #4411 " + "z" * 129 + " pull/44110 tail"
    start = text.index("pull/")
    shown, spans = excerpt(
        text, start, start + len("pull/4411"), cap=240, needles=_needles("#4411")
    )
    assert shown.endswith("…")
    assert spans == []


def test_the_excerpt_collapses_whitespace_and_never_marks_its_own_ellipsis():
    text = "x" * 80 + " wait...\n\n  retry   budget  " + "y" * 200
    start = 70
    shown, spans = excerpt(text, start, start + 90, cap=240, needles=_needles("... budget"))
    assert shown.startswith("…") and shown.endswith("…")
    assert _cut(shown, spans) == ["...", "budget"]
    assert "retry budget" in shown


def test_marks_stop_at_the_cap_and_count_utf16_units():
    text = "\U0001f600\U0001f600 " + "retry " * 60
    shown, spans = excerpt(text, 0, len(text), cap=40, needles=_needles("retry"))
    assert len(shown) == 40 and shown.endswith("…")
    assert _cut(shown, spans) == ["retry"] * 6
    assert spans[0] == (5, 10)


def test_a_bounded_match_straddling_the_windows_edge_sees_the_digit_after_it():
    text = "see pull/44110 x"
    shown, spans = excerpt(text, 0, 12, cap=240, needles=_needles("#4411"))
    assert shown.startswith("see pull/441")
    assert spans == []


@pytest.mark.parametrize(
    "query", ["plum -skip-me", "title:deploy plum", "title:deploy -vinod", "-vinod", "title:deploy"]
)
def test_the_message_gate_and_the_marks_read_a_query_through_one_rule(query):
    from kiro_crew.dashboard.handlers.sessions import message_query
    from kiro_crew.search_marks import query_needles

    assert message_query(query).needles == query_needles(query)
