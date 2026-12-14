"""The knowledge graph's source filter reads that source's items, not every active item.

``GET /api/knowledge/graph?source_id=`` finds the entities its sources mention.
Spelling the source test as ``i.source_id IN (...) OR i.id IN (...)`` left SQLite
driving the join from ``idx_items_status``, which reads every active item of the
library. These tests run the route, take the statement it ran, and pin its plan
and its answer.
"""

from __future__ import annotations

import asyncio

import pytest
from knowledge_handlers_coverage_helpers import (  # noqa: F401 -- the fixture is requested by name
    _client,
    _make_app,
    store_fixture,
)

#: The filter as a per-row test: the oracle for the entity set.
_PER_ROW_FILTER = (
    "SELECT DISTINCT m.entity_id FROM mentions m JOIN items i ON m.item_id = i.id "
    "WHERE i.status = 'active' AND (i.source_id IN ({p}) OR i.id IN ("
    "SELECT sl.item_id FROM source_locations sl WHERE sl.source_id IN ({p})))"
)


def _record_statements(store) -> list[str]:
    """Trace every statement the store's later connections run (the route's worker thread)."""
    seen: list[str] = []
    connect = store._connect

    def traced():
        conn = connect()
        conn.set_trace_callback(seen.append)
        return conn

    store._connect = traced
    return seen


def _seed(store):
    """A source that owns, locates and archives items, beside 400 items of another source."""
    mine = store.add_source("mine", "local_folder", "/x/mine")
    other = store.add_source("other", "local_folder", "/x/other")
    names = {}
    for key, source in (
        ("owned", mine),
        ("held", other),
        ("archived", mine),
        ("foreign", other),
    ):
        item = store.add_item(key, key, "note", source_id=source)
        names[key] = store.add_entity(f"ent-{key}", "concept")
        store.add_mention(item, names[key])
        if key == "held":
            store.add_source_location(item, mine)
        if key == "archived":
            store.update_item(item, status="archived")
    for n in range(400):
        store.add_item(f"filler {n}", "x", "note", source_id=other)
    return mine, names


def _graph_statement(statements: list[str]) -> str:
    found = [s for s in statements if "FROM mentions m" in s]
    assert len(found) == 1, statements
    return found[0]


@pytest.mark.asyncio
async def test_a_source_graph_reads_the_sources_own_items_and_keeps_its_entities(store):
    mine, names = _seed(store)
    statements = _record_statements(store)
    async with _client(_make_app(store)) as client:
        data = await (await client.get("/api/knowledge/graph", params={"source_id": mine})).json()
    sql = _graph_statement(statements)

    def read():
        plan = " | ".join(r[3] for r in store.db.execute(f"EXPLAIN QUERY PLAN {sql}"))
        got = {r[0] for r in store.db.execute(sql)}
        want = {r[0] for r in store.db.execute(_PER_ROW_FILTER.format(p="?"), (mine, mine))}
        return plan, got, want

    plan, got, want = await asyncio.to_thread(read)
    assert "idx_items_source_id" in plan, plan
    # A probe of the status index by rowid is fine; a search by status alone reads every active item.
    assert "idx_items_status (status=?)" not in plan, plan
    assert got == want == {names["owned"], names["held"]}
    assert {n["name"] for n in data["nodes"]} == {"ent-owned", "ent-held"}
