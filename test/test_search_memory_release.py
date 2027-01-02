"""Search memory that stops paying for itself is released.

A session folds into the fold and snippet caches only while no index row
matches its file; once one does, its entries are dropped. The redaction memo's
clean digests are held in a byte budget.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_search, search_shown_text
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.history_cache import _SearchTextCache
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.mark.skipif(not fts5_available(), reason="SQLite without FTS5")
def test_a_session_the_index_vouches_for_leaves_the_fold_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
    log = ConversationLog(base_dir=tmp_path)
    log.append("a", "user", "the needle is here")
    log.append("b", "user", "nothing related")
    projection = log._catalog_projection
    try:
        # Nothing indexed yet: the search folds both sessions into the caches.
        assert [r["key"] for r in log.search_sessions("needle")] == ["a"]
        assert "a" in log._folded_cache and "a" in log._snippet_cache

        assert projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)["remaining"] == 0
        rows = log.search_sessions("needle")
        assert [r["key"] for r in rows] == ["a"]
        assert "needle" in rows[0]["snippet"]
        assert len(log._folded_cache) == 0
        assert len(log._snippet_cache) == 0
        assert log._folded_cache.stats()["bytes"] == 0

        # A write makes the row stale again: the session folds back in.
        log.append("a", "user", "another needle")
        assert [r["key"] for r in log.search_sessions("needle")] == ["a"]
        assert "a" in log._folded_cache
    finally:
        projection.search_index.close()


def test_drop_releases_only_the_named_entries():
    cache = _SearchTextCache(1000, len)
    cache["a"] = "x" * 10
    cache["b"] = "y" * 20
    assert cache.drop({"a", "z"}) == 1
    assert "a" not in cache and "b" in cache
    assert cache.stats()["bytes"] == 20


def test_clean_digests_stay_inside_their_byte_budget(monkeypatch):
    monkeypatch.setattr(search_shown_text, "CLEAN_MEMO_BYTES", 64 * 100)
    monkeypatch.setattr(search_shown_text, "CLEAN_ENTRY_BYTES", 64)
    clean = search_shown_text._CleanDigests()
    for key in range(1000):
        clean.add(key)
    assert len(clean) * 64 <= 64 * 100


def test_a_clean_digest_read_in_each_generation_survives(monkeypatch):
    monkeypatch.setattr(search_shown_text, "CLEAN_MEMO_BYTES", 64 * 20)
    monkeypatch.setattr(search_shown_text, "CLEAN_ENTRY_BYTES", 64)
    clean = search_shown_text._CleanDigests()
    clean.add(-1)
    for key in range(200):
        clean.add(key)
        if key % 5 == 0:
            assert -1 in clean
    assert -1 in clean
    assert 0 not in clean  # added once, never read again


def test_shown_text_still_answers_from_the_memo(monkeypatch):
    text = "plain words with nothing to redact"
    assert search_shown_text.shown_text(text) == text
    assert search_shown_text._digest(text) in search_shown_text._clean
    monkeypatch.setattr(search_shown_text, "_lock", None)  # no hold per title on a hit
    assert search_shown_text.shown_text(text) == text
