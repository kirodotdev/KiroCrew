"""``_index_shortlist`` folds each session title once per query, not once per needle.

The folded title does not depend on the needle, so a query of N needles over M
titles needs M folds. These tests count calls to ``shown_title_folded`` and never
time anything, so the result does not depend on host load.
"""

from __future__ import annotations

from unittest import mock

import pytest

from kiro_crew import history_search
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.history_search import SessionCatalogProjection
from kiro_crew.history_search_query import count_needle, parse_search_query

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

# key -> (title, content). Under the query "deployment pipelines": s0 holds both
# words in its content, s1 holds one in its title and one in its content, and s2
# holds neither.
_SESSIONS = {
    "s0": ("notes", "deployment pipelines are slow"),
    "s1": ("deployment review", "the pipelines were rebuilt"),
    "s2": ("lunch", "nothing relevant here"),
}


def _projection_and_window(tmp_path, opened) -> tuple[SessionCatalogProjection, list[dict]]:
    log = ConversationLog(base_dir=tmp_path)
    opened(log._catalog_projection.search_index)
    for key, (title, content) in _SESSIONS.items():
        log.update_metadata(key, {"title": title})
        log.append(key, "user", content)
    projection = log._catalog_projection
    for key in _SESSIONS:
        assert projection.index_session(key)
    window = [{"key": key, "title": title} for key, (title, _) in _SESSIONS.items()]
    return projection, window


def _reference_allowed(projection, window, needles) -> set[str] | None:
    """The per-needle title scan this method used before the fold was hoisted."""
    stats = {meta["key"]: projection._stat_key(meta["key"]) for meta in window}
    rowids, per_needle = projection.search_index.shortlist(stats, needles)
    assert per_needle is not None
    unvouched = {meta["key"] for meta in window} - set(rowids)
    allowed: set[str] | None = None
    for pos, content_keys in per_needle.items():
        in_title = {
            meta["key"]
            for meta in window
            if count_needle(needles[pos], history_search.shown_title_folded(meta.get("title")))
        }
        satisfied = content_keys | in_title | unvouched
        allowed = satisfied if allowed is None else (allowed & satisfied)
    return allowed


def test_each_title_is_folded_once_per_query(tmp_path, opened):
    projection, window = _projection_and_window(tmp_path, opened)
    needles, _phrase, _floor = parse_search_query("deployment pipelines")
    assert len(needles) >= 2
    with mock.patch.object(
        history_search, "shown_title_folded", wraps=history_search.shown_title_folded
    ) as folded:
        allowed, _rowids, per_needle = projection._index_shortlist(window, needles)
    assert per_needle is not None and len(per_needle) >= 2
    assert folded.call_count == len(window) == 3
    assert [call.args[0] for call in folded.call_args_list] == [
        "notes",
        "deployment review",
        "lunch",
    ]
    assert allowed == {"s0", "s1"}


def test_fold_count_does_not_grow_with_the_needle_count(tmp_path, opened):
    projection, window = _projection_and_window(tmp_path, opened)
    counts = []
    for query in ("deployment pipelines", "deployment pipelines rebuilt slow"):
        needles, _phrase, _floor = parse_search_query(query)
        with mock.patch.object(
            history_search, "shown_title_folded", wraps=history_search.shown_title_folded
        ) as folded:
            _allowed, _rowids, per_needle = projection._index_shortlist(window, needles)
        assert per_needle is not None
        counts.append((len(per_needle), folded.call_count))
    assert counts[0][0] == 2 and counts[1][0] == 4
    assert [calls for _needles, calls in counts] == [3, 3]


def test_allowed_set_matches_the_per_needle_scan(tmp_path, opened):
    projection, window = _projection_and_window(tmp_path, opened)
    for query in ("deployment pipelines", "deployment pipelines rebuilt", "lunch nothing"):
        needles, _phrase, _floor = parse_search_query(query)
        allowed, _rowids, _per_needle = projection._index_shortlist(window, needles)
        assert allowed == _reference_allowed(projection, window, needles), query


def test_a_whole_search_folds_each_title_once(tmp_path, opened):
    """The shortlist and the scoring loop share one fold per title."""
    log = ConversationLog(base_dir=tmp_path)
    opened(log._catalog_projection.search_index)
    for key, (title, content) in _SESSIONS.items():
        log.update_metadata(key, {"title": title})
        log.append(key, "user", content)
    for key in _SESSIONS:
        assert log._catalog_projection.index_session(key)
    with mock.patch.object(
        history_search, "shown_title_folded", wraps=history_search.shown_title_folded
    ) as folded:
        hits = [row["key"] for row in log.search_sessions("deployment pipelines")]
    assert sorted(call.args[0] for call in folded.call_args_list) == sorted(
        title for title, _content in _SESSIONS.values()
    )
    assert hits == ["s1", "s0"] or hits == ["s0", "s1"]


def test_a_renamed_chat_is_matched_by_its_new_title_at_once(tmp_path, opened):
    log = ConversationLog(base_dir=tmp_path)
    opened(log._catalog_projection.search_index)
    for key, (title, content) in _SESSIONS.items():
        log.update_metadata(key, {"title": title})
        log.append(key, "user", content)
    assert "s2" not in {row["key"] for row in log.search_sessions("title:deployment")}
    log.update_metadata("s2", {"title": "deployment lunch"})
    assert "s2" in {row["key"] for row in log.search_sessions("title:deployment")}
