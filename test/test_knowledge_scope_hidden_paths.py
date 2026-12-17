"""Paths where a bot-only document could still reach another reader by a side door.

Each test names one: an Auto-added row a restored bundle left for other readers, a
bot removing its own source, a relation only a hidden document wrote, newer hidden
matches crowding out a readable one, and an item a hidden source owns but a Global
source also holds. Each fails when its fix in ``knowledge/`` is reverted.
"""

from __future__ import annotations

import pytest
from test_knowledge_audience import _library, _page_app, _remove, _tool

from kiro_crew.knowledge import audience
from kiro_crew.knowledge.agent_source import (
    AgentSourceAudienceMismatch,
    agent_source_uri,
    ensure_agent_source,
)
from kiro_crew.knowledge.retrieval import ANY_EMBEDDING_SPACE, HybridRetriever
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture
def library(tmp_path):
    db = tmp_path / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    store, ids = _library(db)
    yield store, ids, tmp_path
    store._close_all_for_tests()


def _item_of(store, source_id: str) -> str:
    return store.db.execute("SELECT id FROM items WHERE source_id = ?", (source_id,)).fetchone()[0]


async def _app_get(store, path: str):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import knowledge as kh

    app = _page_app(store, {"app": "notes", "user": "notes"})
    app.router.add_get("/api/knowledge/entities/{id}/graph", kh.get_entity_graph)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        return resp.status, await resp.json()


@pytest.mark.parametrize(
    ("row_audience", "member"),
    [(None, "member-a"), ("member-b", None)],
    ids=["Global row at a bot's uri", "bot row at the Global uri"],
)
def test_an_auto_added_row_for_other_readers_is_not_reused(tmp_path, row_audience, member):
    store = KnowledgeStore(str(tmp_path / "k.db"))
    try:
        store.add_source(
            "Auto-added",
            "agent",
            agent_source_uri(member),
            **({"audience": row_audience} if row_audience else {}),
        )
        with pytest.raises(AgentSourceAudienceMismatch):
            ensure_agent_source(store, member)
    finally:
        store._close_all_for_tests()


def test_a_bot_removing_its_source_keeps_an_entity_that_source_never_named(library):
    store, ids, _ = library
    loner = store.add_entity("Lonerentity", "thing")
    store.db.commit()
    assert _remove(store, ids["a"], "member-a").status == 200
    assert store.db.execute("SELECT 1 FROM entities WHERE id = ?", (loner,)).fetchone()


def _hidden_link(store, ids) -> tuple[str, str, str]:
    """Leftnode in the Global note, Rightnode in a second Global note, linked only by A."""
    g_item, a_item = _item_of(store, ids["global"]), _item_of(store, ids["a"])
    g2_item = store.add_item("second note", "the second global note", "chunk", ids["global"])
    left = store.add_entity("Leftnode", "thing")
    right = store.add_entity("Rightnode", "thing")
    store.add_mention(g_item, left)
    store.add_mention(g2_item, right)
    store.add_entity_relation(left, right, "private_rel", weight=1.0, source_item_id=a_item)
    store.db.commit()
    return left, right, g2_item


@pytest.mark.asyncio
async def test_an_entity_graph_does_not_walk_a_hidden_relation(library):
    store, ids, _ = library
    left, right, _ = _hidden_link(store, ids)
    status, body = await _app_get(store, f"/api/knowledge/entities/{left}/graph")
    assert status == 200
    assert {n["id"] for n in body["nodes"]} == {left}
    # The owner still sees the link.
    assert right in {n["id"] for n in store.get_entity_subgraph(left, 2)["nodes"]}


def test_search_does_not_follow_a_hidden_relation_to_a_global_document(library):
    store, ids, _ = library
    _left, _right, g2_item = _hidden_link(store, ids)
    retriever = HybridRetriever(
        store, embedder=lambda q: [1.0, 0.0, 0.0], embed_sig=ANY_EMBEDDING_SPACE
    )
    found = {
        i
        for i, _ in retriever._graph_search(
            "Leftnode", scope=audience.scope_for(audience.GLOBAL_ONLY)
        )
    }
    assert g2_item not in found
    assert g2_item in {i for i, _ in retriever._graph_search("Leftnode")}


@pytest.mark.asyncio
async def test_newer_hidden_matches_do_not_crowd_out_a_readable_one(library):
    store, ids, _ = library
    store.add_item("old global", "zorblaxite in the open", "chunk", ids["global"])
    for n in range(50):
        store.add_item(f"a {n}", "zorblaxite for bot a", "chunk", ids["a"])
    store.db.execute(
        "UPDATE items SET updated_at = CASE WHEN source_id = ? THEN '2030-01-01' "
        "ELSE '2020-01-01' END",
        (ids["a"],),
    )
    store.db.commit()
    status, rows = await _app_get(store, "/api/knowledge/entities/by-name/zorblaxite/items")
    assert status == 200
    assert [r["title"] for r in rows] == ["old global"]


def test_list_totals_count_an_item_a_global_source_also_holds(library):
    store, ids, _ = library
    store.add_source_location(_item_of(store, ids["a"]), ids["global"])
    store.db.commit()
    text, _ = _tool(library, "knowledge_list_sources", {}, "member-b")
    # Global's own note, B's note, and A's note that Global also holds.
    assert "3 item(s)." in text.splitlines()[0]
