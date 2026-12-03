"""Citation enrichment reads only the state rows that name a search's results.

``HybridRetriever._attach_citation_sources`` maps each result to its file,
artifact or agent document through the per-source state tables. These tests pin
that the lookup follows the results, not the size of the matched source, and
that the JSON1 path and the no-JSON1 fallback attach the same citations.
"""

from __future__ import annotations

import json
from unittest import mock

from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew.knowledge import retrieval
from kiro_crew.knowledge.retrieval import HybridRetriever


def _add_folder_file(store, sid, path, item_ids):
    store.db.execute(
        "INSERT INTO folder_file_state (source_id, file_path, item_ids, last_seen, status) "
        "VALUES (?, ?, ?, ?, ?)",
        (sid, path, item_ids, "now", "done"),
    )


def test_search_decodes_no_state_row_of_a_large_folder(store):
    sid = store.add_source("docs", "local_folder", "/workspace/docs")
    target = None
    for i in range(300):
        word = "needle" if i == 7 else "filler"
        item_id = store.add_item(f"f{i}", f"{word} text {i}", "doc", source_id=sid)
        if i == 7:
            target = item_id
        _add_folder_file(store, sid, f"/workspace/docs/f{i}.md", json.dumps([item_id]))
    store.db.commit()

    with mock.patch.object(
        retrieval, "_stored_item_ids", wraps=retrieval._stored_item_ids
    ) as decoded:
        results = HybridRetriever(store).search("needle", limit=10)

    assert [r["id"] for r in results] == [target]
    assert results[0]["file_path"] == "/workspace/docs/f7.md"
    assert decoded.call_count == 0


def _mixed_store(store):
    folder = store.add_source("docs", "local_folder", "/workspace/docs")
    shared = store.add_item("shared", "alpha shared", "doc", source_id=folder)
    solo = store.add_item("solo", "alpha solo", "doc", source_id=folder)
    orphan = store.add_item("orphan", "alpha orphan", "doc", source_id=folder)
    _add_folder_file(store, folder, "/workspace/docs/a.md", json.dumps([shared]))
    _add_folder_file(store, folder, "/workspace/docs/b.md", json.dumps([shared, solo]))
    _add_folder_file(store, folder, "/workspace/docs/bad.md", "{not json")
    _add_folder_file(store, folder, "/workspace/docs/empty.md", "")

    art = store.add_source("Artifacts", "artifact", "artifact://aggregate")
    art_item = store.add_item("art", "alpha artifact", "document", source_id=art)
    store.db.execute(
        "INSERT INTO artifact_item_state (source_id, slug, item_ids, updated_at, name) "
        "VALUES (?, ?, ?, ?, ?)",
        (art, "op-vision", json.dumps([art_item]), "now", "OP Vision"),
    )

    agent = store.add_source("Agent", "agent", "agent://aggregate")
    doc = store.add_item("doc", "alpha agent doc", "document", source_id=agent)
    legacy = store.add_item("legacy", "alpha agent legacy", "document", source_id=agent)
    for slug, uri, ids in (
        ("doc", "https://example.invalid/doc", [doc]),
        ("legacy", None, [legacy]),
    ):
        store.db.execute(
            "INSERT INTO agent_item_state "
            "(source_id, slug, item_ids, updated_at, name, source_uri) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (agent, slug, json.dumps(ids), "now", slug, uri),
        )
    store.db.commit()
    return {
        "shared": shared,
        "solo": solo,
        "orphan": orphan,
        "art": art_item,
        "doc": doc,
        "legacy": legacy,
    }


def test_json1_and_fallback_attach_the_same_citations(store):
    ids = _mixed_store(store)
    retriever = HybridRetriever(store)

    with_json1 = retriever.search("alpha", limit=20)
    with mock.patch.object(retrieval, "_has_json1", return_value=False):
        fallback = retriever.search("alpha", limit=20)

    assert with_json1 == fallback
    by_id = {r["id"]: r for r in with_json1}
    assert by_id[ids["shared"]]["file_path"] == "/workspace/docs/b.md"
    assert by_id[ids["solo"]]["file_path"] == "/workspace/docs/b.md"
    assert "file_path" not in by_id[ids["orphan"]]
    assert by_id[ids["art"]]["artifact_slug"] == "op-vision"
    assert by_id[ids["art"]]["artifact_name"] == "OP Vision"
    assert by_id[ids["doc"]]["source_uri"] == "https://example.invalid/doc"
    assert by_id[ids["legacy"]]["source_uri"] == "agent://aggregate"


def test_json1_path_skips_rows_that_name_no_result(store):
    ids = _mixed_store(store)
    retriever = HybridRetriever(store)
    db = store.db
    rows = retriever._citation_state_rows(
        "folder_file_state",
        "file_path",
        db.execute("SELECT id FROM sources WHERE source_type = 'local_folder'").fetchone()["id"],
        json.dumps([ids["solo"]]),
        True,
    )
    assert [(row["file_path"], item_id) for row, item_id in rows] == [
        ("/workspace/docs/b.md", ids["solo"]),
    ]
