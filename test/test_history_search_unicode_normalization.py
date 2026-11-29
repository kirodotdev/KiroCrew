"""History search matches text and query stored in different Unicode forms.

``café`` is one character (U+00E9) or ``e`` plus a combining acute (U+0301), and the
voiced kana ``デ`` is one character or ``テ`` plus U+3099. They render alike, so the
fold every search surface applies (``fold_text``) normalizes with NFKC before it
case-folds, the way ``memory_v2`` does. The stored fold and the query fold must change
together, and the places that map a folded position back to the text (the snippet
windows) must still land on the match when normalization changes the length.
"""

from __future__ import annotations

import itertools
import json
import sqlite3

import pytest

from kiro_crew import chat_search_cache as csc
from kiro_crew import history_search, mcp_core
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.dashboard import chat_history_cached as chc
from kiro_crew.dashboard.handlers.sessions import message_query
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import _INDEX_VERSION, INDEX_FILENAME, fold_texts
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

COMPOSED = "caf\u00e9"
DECOMPOSED = "cafe\u0301"
VOICED = "\u30c7\u30fc\u30bf"  # データ
VOICED_DECOMPOSED = "\u30c6\u3099\u30fc\u30bf"  # テ + U+3099 + ー + タ


def _log_with(tmp_path, content: str) -> ConversationLog:
    lines = [
        json.dumps({"_type": "metadata", "title": "session hit"}),
        json.dumps({"role": "user", "content": content}, ensure_ascii=False),
    ]
    (tmp_path / "hit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ConversationLog(base_dir=tmp_path)


def _keys(log: ConversationLog, query: str) -> list[str]:
    return [row["key"] for row in log.search_sessions(query)]


@pytest.mark.parametrize(
    ("stored", "query"),
    [
        (f"Saved the notes in the {DECOMPOSED.title()} Menu folder", COMPOSED),
        (f"Saved the notes in the {COMPOSED.title()} Menu folder", DECOMPOSED),
        (f"{VOICED_DECOMPOSED} analysis", VOICED),
        (f"{VOICED} analysis", VOICED_DECOMPOSED),
        ("full width \uff21\uff22\uff23 letters", "abc"),
    ],
)
def test_a_session_matches_whichever_form_the_text_or_the_query_is_in(tmp_path, stored, query):
    assert _keys(_log_with(tmp_path, stored), query) == ["hit"]


def test_the_fold_is_the_same_for_both_forms():
    assert fold_texts([DECOMPOSED]) == fold_texts([COMPOSED])
    assert fold_texts([VOICED_DECOMPOSED]) == fold_texts([VOICED])


def test_the_position_indexes_the_original_text_after_decomposed_characters():
    text = DECOMPOSED * 40 + " needle"
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    got, pos, needle = found
    assert got[pos : pos + len(needle)] == needle


_FOLD_CHARS = ["H", "I", "\u0130", "\u0345", "\u0399", "\u0125", "\u0308", "\u0301", "\u0331", "e"]


def test_the_fold_is_closed_and_ignores_case_over_mark_combinations():
    from kiro_crew.search_fold import fold_text

    for length in range(1, 5):
        for combo in itertools.product(_FOLD_CHARS, repeat=length):
            text = "".join(combo)
            assert fold_text(fold_text(text)) == fold_text(text), text
            assert fold_text(text.lower()) == fold_text(text), text


@pytest.mark.parametrize("term", ["\u0124\u0331", "\u0399\u0308\u0301"])
def test_a_title_term_that_a_case_fold_recomposes_still_matches_its_title(term):
    scope = history_search.split_title_scope(f"title:{term}")
    assert scope is not None
    assert scope.title_filter()(f"Notes {term}")


def test_a_hit_in_text_with_fullwidth_punctuation_points_at_its_own_character():
    text = "\u4e2d\u6587\uff0c" * 200 + "needle" + "\u4e2d\u6587\uff0c" * 200
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    assert found[1] == text.index("needle")


def test_a_fold_that_expands_and_recomposes_to_the_same_length_keeps_its_offsets():
    text = "\u00df\u0307"
    found = history_search.tiered_first_hit([text], [["\u1e61"]])
    assert found is not None
    assert found[1] == 0
    prefixed = "x" * 150 + text
    found = history_search.tiered_first_hit([prefixed], [["s\u1e61"]])
    assert found is not None
    assert found[1] == 150


def test_a_hit_after_a_decomposed_character_points_at_its_own_first_character():
    text = DECOMPOSED + "-" + DECOMPOSED
    found = history_search.tiered_first_hit([text], [["-" + COMPOSED]])
    assert found is not None
    assert found[1] == len(DECOMPOSED)  # the hyphen; the fold is one place shorter


@pytest.mark.parametrize(
    "mark_run",
    ["e\u0329\u0301", "a\u0330\u0301", "o\u0323\u0302\u0301"],
    ids=["yoruba", "ipa", "three-marks"],
)
def test_marks_that_compose_across_a_non_composing_mark_keep_exact_offsets(mark_run):
    text = ("filler " * 30) + mark_run + " tail needle"
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    got, pos, needle = found
    assert got[pos : pos + len(needle)] == needle
    snippet = mcp_core._extract_history_snippet([{"role": "user", "content": text}], "needle")
    assert "<<<needle>>>" in snippet


@pytest.mark.parametrize(
    "text",
    ["\u0301" + "\u0327" * 20000 + " needle", "a\u0327\u0301 " + "filler " * 80 + "needle"],
    ids=["long-mark-run", "marks-then-composing-mark"],
)
def test_a_long_run_of_combining_marks_keeps_the_match_position(text):
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    assert found[1] == text.index("needle")


def test_a_fold_that_yields_a_combining_mark_still_anchors_near_the_match():
    text = "\u0130\u0323" * 20 + ("filler " * 30) + "needle"
    found = history_search.tiered_first_hit([text], [["needle"]])
    assert found is not None
    got, pos, needle = found
    assert abs(pos - text.index("needle")) <= 4


_RUN_CHARS = [
    "a",
    "e",
    "\u0301",
    "\u0329",
    "\u1100",
    "\u1161",
    "\u30c6",
    "\u3099",
    "\u00df",
    "\uff9e",
]


def test_every_run_start_maps_to_the_length_of_the_fold_before_it():
    from kiro_crew.search_fold import fold_clusters, fold_text

    for length in range(1, 5):
        for combo in itertools.product(_RUN_CHARS, repeat=length):
            text = "".join(combo)
            folded, source_starts, folded_starts = fold_clusters(text)
            assert folded == fold_text(text)
            for src, dst in zip(source_starts, folded_starts):
                assert len(fold_text(text[:src])) == dst, text


def test_the_agent_snippet_wraps_a_decomposed_match():
    text = "Straße " * 100 + DECOMPOSED * 30 + " end"
    snippet = mcp_core._extract_history_snippet([{"role": "user", "content": text}], COMPOSED * 30)
    assert f"<<<{DECOMPOSED * 30}>>>" in snippet


def test_the_dashboard_snippet_shows_a_decomposed_match(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("k", "user", ("filler " * 60) + f"menu {DECOMPOSED} here")
    assert COMPOSED not in log._content_snippet("k", COMPOSED)
    assert DECOMPOSED in log._content_snippet("k", COMPOSED)


def test_a_title_matches_whichever_form_it_is_in():
    scope = history_search.split_title_scope(f"title:{COMPOSED}")
    assert scope is not None
    assert scope.title_filter()(f"Notes on {DECOMPOSED}")
    quoted = history_search.split_title_scope(f'title:"{DECOMPOSED}"')
    assert quoted is not None
    assert quoted.title_filter()(f"Notes on {COMPOSED}")


@pytest.mark.skipif(not fts5_available(), reason="SQLite has no FTS5")
def test_rows_folded_before_normalization_are_rebuilt(tmp_path):
    log = _log_with(tmp_path, f"menu {DECOMPOSED}")
    report = log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    assert report["remaining"] == 0

    db = tmp_path / ".index" / INDEX_FILENAME
    log._catalog_projection.search_index.close()
    conn = sqlite3.connect(db)
    conn.execute(f"PRAGMA user_version={_INDEX_VERSION - 1}")
    conn.close()

    reopened = ConversationLog(base_dir=tmp_path)
    assert reopened._catalog_projection.search_index.indexed_keys() == set()
    assert _keys(reopened, COMPOSED) == ["hit"]


@pytest.mark.skipif(not fts5_available(), reason="SQLite has no FTS5")
def test_a_chat_cache_matches_either_form_and_rebuilds_an_older_format(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    key = "dashboard:chat-1"
    log.append(key, "user", f"Saved the notes in the {DECOMPOSED} Menu folder")
    store = csc.store_for(log._dir)
    snap = store.update(log, key, chc.cache_entry)

    def count(q: str) -> int:
        result = chc.search_cached(
            store,
            snap,
            query=message_query(q),
            kind="",
            since=None,
            until=None,
            before=None,
            limit=30,
        )
        return result["counts"][""]

    assert count(COMPOSED) == 1
    assert count(DECOMPOSED) == 1

    store.close_all()
    conn = sqlite3.connect(store.path(key))
    conn.execute(f"PRAGMA user_version={csc.FORMAT_VERSION - 1}")
    conn.close()
    with store._use(key, 0) as reopened:
        assert reopened.execute("SELECT count(*) FROM rows").fetchone()[0] == 0
