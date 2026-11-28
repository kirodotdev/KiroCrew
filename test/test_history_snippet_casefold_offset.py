"""A history snippet is cut around the match even when folding lengthens the text.

``tiered_first_hit`` finds a needle in ``fold_search_text(text)``, and both snippet
builders cut their window from the original text at the position it returns.
``ß`` folds to ``ss`` (``İ`` and ``ﬃ`` lengthen too) and ``e`` plus U+0301 composes
to one character, so the position it returns must index the original text, or
every such character before the match moves the window until it misses the match.
"""

from __future__ import annotations

from kiro_crew import history_search, mcp_core
from kiro_crew.history import ConversationLog


def test_the_position_indexes_the_original_text():
    text = "ß" * 200 + " needle"
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    got, pos, needle = found
    assert got[pos : pos + len(needle)] == needle


def test_a_match_that_starts_inside_a_fold_points_at_that_character():
    text = "a" + "ß" * 50 + "x"
    found = history_search.tiered_first_hit([text], [["ssx"]])
    assert found is not None
    _, pos, _ = found
    assert text[pos:] == "ßx"


def test_text_that_folds_to_its_own_length_keeps_its_positions():
    text = "Needle and HAYSTACK"
    assert history_search.tiered_first_hit([text], [["haystack"]]) == (text, 11, "haystack")


def test_a_composed_pair_before_the_match_keeps_the_position():
    text = "Cafe\u0301 " * 50 + "\u00df Menu"
    found = history_search.tiered_first_hit([text], [["menu"]])
    assert found is not None
    _, pos, _ = found
    assert text[pos:] == "Menu"


def test_the_agent_snippet_marks_a_decomposed_match_whole():
    text = "Saved the notes in the Cafe\u0301 Menu folder"
    snippet = mcp_core._extract_history_snippet([{"role": "user", "content": text}], "caf\u00e9")
    assert "<<<Cafe\u0301>>> Menu" in snippet


def test_a_match_right_after_a_decomposed_accent_starts_past_the_accent():
    text = "Cafe\u0301notes.txt"
    assert mcp_core._casefold_match_span(text, "notes") == (5, 10)
    snippet = mcp_core._extract_history_snippet([{"role": "user", "content": text}], "notes")
    assert "Cafe\u0301<<<notes>>>.txt" in snippet


def test_a_contraction_and_an_expansion_that_cancel_still_move_the_position():
    text = "Cafe\u0301 " * 150 + "needle " + "Straße " * 150
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    got, pos, needle = found
    assert got[pos : pos + len(needle)] == needle


def test_the_span_of_a_long_message_folds_a_few_prefixes_not_one_per_character(monkeypatch):
    text = "x" * 20_000 + "Cafe\u0301" + "y" * 20_000
    folded_lengths: list[int] = []
    real_fold = mcp_core.fold_search_text

    def counting_fold(value: str) -> str:
        folded_lengths.append(len(value))
        return real_fold(value)

    monkeypatch.setattr(mcp_core, "fold_search_text", counting_fold)
    assert mcp_core._casefold_match_span(text, "caf\u00e9") == (20_000, 20_005)
    assert 0 < len(folded_lengths) < 100


def test_the_agent_snippet_still_shows_the_match():
    text = "Straße " * 150 + "needle here"
    snippet = mcp_core._extract_history_snippet([{"role": "user", "content": text}], "needle")
    assert "<<<needle>>>" in snippet


def test_the_dashboard_snippet_still_shows_the_match(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("k", "user", "Straße " * 150 + "needle here")
    assert "needle" in log._content_snippet("k", "needle")
