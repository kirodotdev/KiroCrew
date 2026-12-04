"""Citation enrichment reads only the state rows that name a search result.

``HybridRetriever._attach_citation_sources`` maps each result to its file,
artifact or agent document through ``folder_file_state``,
``artifact_item_state`` and ``agent_item_state``. These tests pin that the
state queries hand Python the rows naming a result, not every row of the
matched source, and that the no-JSON1 fallback yields the same results.

The ``store`` fixture comes from ``knowledge_helpers.py``.
"""

from __future__ import annotations

import json
import re

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew.knowledge import retrieval as retrieval_mod
from kiro_crew.knowledge.retrieval import HybridRetriever

_STATE_QUERY = re.compile(r"\bFROM (folder_file_state|artifact_item_state|agent_item_state)\b")

# source_type, the state table, and the row columns beside item_ids.
_SOURCES = {
    "local_folder": (
        "INSERT INTO folder_file_state (source_id, file_path, item_ids, last_seen) "
        "VALUES (?, ?, ?, 'now')"
    ),
    "artifact": (
        "INSERT INTO artifact_item_state (source_id, slug, item_ids, updated_at, name) "
        "VALUES (?, ?, ?, 'now', 'Art')"
    ),
    "agent": (
        "INSERT INTO agent_item_state (source_id, slug, item_ids, updated_at, source_uri) "
        "VALUES (?, ?, ?, 'now', 'https://example.com/doc')"
    ),
}


class _RowCountingConnection:
    """Delegates to the store's connection, counting rows the state queries return."""

    def __init__(self, inner):
        self._inner = inner
        self.state_rows = 0

    def execute(self, sql, params=()):
        cursor = self._inner.execute(sql, params)
        if not _STATE_QUERY.search(sql):
            return cursor
        rows = cursor.fetchall()
        self.state_rows += len(rows)
        return _Fetched(rows)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _Fetched:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


def _search_counting_state_rows(store, query: str, limit: int) -> tuple[int, list[dict]]:
    inner = store.db
    counting = _RowCountingConnection(inner)
    store._thread_local.conn = counting
    try:
        results = HybridRetriever(store).search(query, limit=limit)
    finally:
        store._thread_local.conn = inner
    return counting.state_rows, results


@pytest.mark.parametrize("source_type", sorted(_SOURCES))
def test_state_rows_read_follow_the_results_not_the_source_size(store, source_type, monkeypatch):
    monkeypatch.setattr(retrieval_mod, "_has_json1", lambda db: True)
    sid = store.add_source("src", source_type, f"{source_type}://root")
    for i in range(300):
        item = store.add_item(
            f"doc {i}", "alpha topic" if i == 0 else f"other {i}", "doc", source_id=sid
        )
        store.db.execute(_SOURCES[source_type], (sid, f"key-{i:03d}", json.dumps([item])))
    store.db.commit()

    state_rows, results = _search_counting_state_rows(store, "alpha", limit=5)

    assert len(results) == 1
    assert 1 <= state_rows <= len(results)


def _edge_case_store(store) -> tuple[str, str]:
    """One store holding each case the citation maps must keep as they are.

    Returns the ids of the item two folder rows name and of the legacy agent item.
    """
    folder = store.add_source("docs", "local_folder", "/x/docs")
    art = store.add_source("artifacts", "artifact", "artifact://all")
    agent = store.add_source("agent", "agent", "agent://all")
    shared = None
    for i in range(40):
        ids = [
            store.add_item(
                f"f{i} p{j}",
                f"alpha {i}" if i % 3 == 0 else f"zz {i}",
                "doc",
                source_id=folder,
                chunk_index=j,
            )
            for j in range(2)
        ]
        if i == 3:
            shared = store.add_item("shared", "omega shared", "doc", source_id=folder)
            ids.append(shared)
        store.db.execute(_SOURCES["local_folder"], (folder, f"/x/f{i}.md", json.dumps(ids)))
    # A malformed row maps nothing; a second row naming one item keeps last-row-wins.
    store.db.execute(_SOURCES["local_folder"], (folder, "/x/bad.md", "not json"))
    store.db.execute(_SOURCES["local_folder"], (folder, "/x/dup.md", json.dumps([shared])))
    for i in range(12):
        item = store.add_item(f"a{i}", f"alpha art {i}", "doc", source_id=art)
        store.db.execute(_SOURCES["artifact"], (art, f"slug-{i}", json.dumps([item])))
    for i in range(12):
        item = store.add_item(f"g{i}", f"alpha agent {i}", "doc", source_id=agent)
        store.db.execute(_SOURCES["agent"], (agent, f"g-{i}", json.dumps([item])))
    legacy = store.add_item("legacy", "alpha agent legacy", "doc", source_id=agent)
    store.db.execute(_SOURCES["agent"], (agent, "legacy", json.dumps([legacy])))
    # A legacy agent row with no stored locator keeps the aggregate uri.
    store.db.execute(
        "UPDATE agent_item_state SET source_uri = NULL WHERE source_id = ? AND slug = 'legacy'",
        (agent,),
    )
    store.db.commit()
    return shared, legacy


def test_json1_and_fallback_paths_attach_the_same_citations(store, monkeypatch):
    shared, legacy = _edge_case_store(store)
    retriever = HybridRetriever(store)
    queries = [
        ("alpha", 10),
        ("alpha", 40),
        ("alpha agent", 40),
        ("alpha art", 10),
        ("omega", 5),
        ("legacy", 5),
    ]

    monkeypatch.setattr(retrieval_mod, "_has_json1", lambda db: True)
    with_json1 = [retriever.search(q, limit=n) for q, n in queries]
    monkeypatch.setattr(retrieval_mod, "_has_json1", lambda db: False)
    without_json1 = [retriever.search(q, limit=n) for q, n in queries]

    assert with_json1 == without_json1
    by_id = {r["id"]: r for rows in with_json1 for r in rows}
    assert any("file_path" in r for r in by_id.values())
    assert any("artifact_slug" in r for r in by_id.values())
    assert "https://example.com/doc" in {r["source_uri"] for r in by_id.values()}
    assert by_id[legacy]["source_uri"] == "agent://all"
    # The last of the two rows in key order wins, as the full read always did.
    assert by_id[shared]["file_path"] == "/x/f3.md"
