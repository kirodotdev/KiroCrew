"""The episodic keyword fallback matches each query word as literal text.

With no query vector (no embedder, or the embed missed its deadline) V1 episodic
search falls back to ``_fts5_episodic_search``, which builds ``text LIKE '%word%'``
from the query's words. ``_`` and ``%`` are LIKE wildcards, so a word such as
``user_id`` or ``80%`` must be escaped, as ``tag_filter_sql`` already does for tags
and as the dashboard's literal list search does. Otherwise ``80%`` matches every
episode containing ``80`` (``port 8080``) and ``user_id`` matches ``user id``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from vector_memory_coverage_helpers import _store

_EPISODES = (
    "Raised parser coverage to 80% before the release",
    "Moved the dashboard to port 8080 for the demo",
    "Renamed user_id in the accounts schema",
    "The user id lookup failed on the login page",
    "Filled the form and left the ___ blank",
    "Talked about lunch plans for Friday",
)

_CASES = [
    ("80%", ["Raised parser coverage to 80% before the release"]),
    ("user_id", ["Renamed user_id in the accounts schema"]),
    ("___", ["Filled the form and left the ___ blank"]),
    ("%%%", []),
]
_IDS = ["percent", "underscore", "only-underscores", "only-percents"]


def _seed(tmp_path: Path, opened):
    store = opened(_store(tmp_path))
    assert store.embed_fn is None
    for text in _EPISODES:
        assert store.write_episodic(text, defer_embedding=True)
    return store


@pytest.mark.parametrize("query,expected", _CASES, ids=_IDS)
def test_keyword_search_matches_query_words_literally(tmp_path: Path, opened, query, expected):
    store = _seed(tmp_path, opened)
    rows = store.search_episodic(query_text=query, limit=8)
    assert sorted(r["text"] for r in rows) == sorted(expected)


_PLAIN_EPISODES = (
    "Lunch at the Café Rouge with ops",
    "Fixed the path C:\\work\\project build",
    "Renamed max_tokens in the settings",
)

_PLAIN_CASES = [
    ("max_tokens", ["Renamed max_tokens in the settings"]),
    ("MAX_TOKENS", ["Renamed max_tokens in the settings"]),
    ("C:\\work\\project", ["Fixed the path C:\\work\\project build"]),
    ("café", ["Lunch at the Café Rouge with ops"]),
    ("ROUGE", ["Lunch at the Café Rouge with ops"]),
]
_PLAIN_IDS = ["identifier", "ascii-case", "backslash-path", "non-ascii-lowercase", "ascii-upper"]


@pytest.mark.parametrize("query,expected", _PLAIN_CASES, ids=_PLAIN_IDS)
def test_a_plain_word_matches_as_before(tmp_path: Path, opened, query, expected):
    store = opened(_store(tmp_path))
    for text in _PLAIN_EPISODES:
        assert store.write_episodic(text, defer_embedding=True)
    rows = store.search_episodic(query_text=query, limit=8)
    assert sorted(r["text"] for r in rows) == sorted(expected)


def test_a_query_word_matches_a_stored_tag_literally(tmp_path: Path, opened):
    store = opened(_store(tmp_path))
    assert store.embed_fn is None
    assert store.write_episodic("Coverage notes", tags=["80%"], defer_embedding=True)
    assert store.write_episodic("Port notes", tags=["8080"], defer_embedding=True)
    assert store.write_episodic("Schema notes", tags=["user_id"], defer_embedding=True)
    assert store.write_episodic("Lookup notes", tags=["userxid"], defer_embedding=True)
    for query, expected in (("80%", "Coverage notes"), ("user_id", "Schema notes")):
        rows = store.search_episodic(query_text=query, limit=8)
        assert [r["text"] for r in rows] == [expected]
    assert [r["text"] for r in store.search_episodic(query_text="8080", limit=8)] == ["Port notes"]


def test_context_block_holds_only_the_episode_naming_the_word(tmp_path: Path, opened):
    store = _seed(tmp_path, opened)
    block = store.get_episodic_context(query_text="80%")
    assert "Raised parser coverage to 80%" in block
    assert "port 8080" not in block
