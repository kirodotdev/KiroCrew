"""Reading one document's detail names its relations' entities in the same read.

``GET /api/knowledge/items/{id}`` (``knowledge_library._item_detail``) returns the
item with the entities it mentions and every relation those entities have, each
relation carrying ``source_name`` and ``target_name``. These tests pin that the
statements one detail read runs do not grow with the number of relations, and
that each relation keeps its fields, its order and its names, with the entity id
standing in for an entity that has no row.

The ``store`` fixture comes from ``knowledge_helpers.py``.
"""

from __future__ import annotations

from knowledge_helpers import store_factory_fixture, store_fixture  # noqa: F401

from kiro_crew.dashboard.handlers import knowledge_library as library


def _document_with_hub(store, relations: int) -> str:
    """One item mentioning a hub entity that has ``relations`` relations in the library."""
    sid = store.add_source("docs", "local_folder", "/x/docs")
    item = store.add_item("doc", "hub text", "doc", source_id=sid)
    hub = store.add_entity("Hub", "concept")
    store.add_mention(item, hub)
    for i in range(relations):
        other = store.add_entity(f"Thing {i}", "concept")
        if i % 2:
            store.add_entity_relation(hub, other, "uses")
        else:
            store.add_entity_relation(other, hub, "part_of")
    return item


def _relations_by_lookup(store, item_id: str) -> list[dict]:
    """The relations list as reading each relation, then each end's name, builds it."""
    entity_ids = [
        m["entity_id"]
        for m in store.db.execute("SELECT entity_id FROM mentions WHERE item_id = ?", (item_id,))
    ]
    out: list[dict] = []
    seen: set[str] = set()
    for eid in entity_ids:
        for row in store.db.execute(
            "SELECT * FROM entity_relations WHERE source_id = ? OR target_id = ?", (eid, eid)
        ).fetchall():
            r = dict(row)
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            for end in ("source", "target"):
                name = store.db.execute(
                    "SELECT name FROM entities WHERE id = ?", (r[f"{end}_id"],)
                ).fetchone()
                r[f"{end}_name"] = name["name"] if name else r[f"{end}_id"]
            out.append(r)
    return out


def _statements_for_one_read(store, item_id: str) -> tuple[int, dict]:
    statements: list[str] = []
    store.db.set_trace_callback(statements.append)
    try:
        detail = library._item_detail(store, item_id)
    finally:
        store.db.set_trace_callback(None)
    return len(statements), detail


def test_one_detail_read_runs_the_same_statements_for_20_or_200_relations(store_factory):
    small = store_factory("small.db")
    large = store_factory("large.db")
    few, few_detail = _statements_for_one_read(small, _document_with_hub(small, 20))
    many, many_detail = _statements_for_one_read(large, _document_with_hub(large, 200))

    assert len(few_detail["relations"]) == 20
    assert len(many_detail["relations"]) == 200
    assert many == few, (
        f"one document's detail read ran {few} statements with 20 relations and {many} "
        "with 200; naming both ends of each relation in the relations query answers it"
    )


def test_relations_keep_their_fields_order_and_names(store):
    sid = store.add_source("docs", "local_folder", "/x/docs")
    item = store.add_item("doc", "text", "doc", source_id=sid)
    a = store.add_entity("Alpha", "concept")
    b = store.add_entity("Beta", "concept")
    c = store.add_entity("Gamma", "concept")
    store.add_mention(item, a)
    store.add_mention(item, b)
    first = store.add_entity_relation(a, b, "uses", description="d1", weight=0.5)
    second = store.add_entity_relation(c, a, "part_of")
    third = store.add_entity_relation(b, c, "near")
    # A relation whose far end has no entity row shows that end's id.
    store.db.execute("PRAGMA foreign_keys=OFF")
    store.db.execute(
        "INSERT INTO entity_relations (id, source_id, target_id, relation_type, created_at) "
        "VALUES ('orphan', ?, 'gone-entity', 'links', 'now')",
        (b,),
    )
    store.db.commit()
    store.db.execute("PRAGMA foreign_keys=ON")

    detail = library._item_detail(store, item)

    assert sorted(e["name"] for e in detail["entities"]) == ["Alpha", "Beta"]
    by_id = {r["id"]: r for r in detail["relations"]}
    assert sorted(by_id) == sorted([first, second, third, "orphan"])
    # Each relation once, in the order and with the names one lookup per end gives.
    assert detail["relations"] == _relations_by_lookup(store, item)
    assert [list(r) for r in detail["relations"]] == [
        list(r) for r in _relations_by_lookup(store, item)
    ]
    assert (by_id[first]["source_name"], by_id[first]["target_name"]) == ("Alpha", "Beta")
    assert (by_id[second]["source_name"], by_id[second]["target_name"]) == ("Gamma", "Alpha")
    assert (by_id[third]["source_name"], by_id[third]["target_name"]) == ("Beta", "Gamma")
    assert (by_id["orphan"]["source_name"], by_id["orphan"]["target_name"]) == (
        "Beta",
        "gone-entity",
    )
    columns = [c["name"] for c in store.db.execute("PRAGMA table_info(entity_relations)")]
    assert list(by_id[first]) == [*columns, "source_name", "target_name"]
    assert (by_id[first]["description"], by_id[first]["weight"]) == ("d1", 0.5)
