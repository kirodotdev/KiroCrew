"""A semantic write that brings a forgotten crew row back does not keep its attribution.

``memory_schema._SEMANTIC_UPSERT_CREW`` revives a forgotten ``memory_items`` row in
place (``is_deleted=0``), and the facet stamp that follows a write is additive: an
empty axis keeps the stored value. The person-facing writers (the dashboard, the CLI,
the memory provider's ``put``) stamp nothing, so without a reset the person's new fact
still names the crew, conversation and copy source of the value they forgot. The
carve (``kirocrew memory carve``, ``GET /api/memory/carve``) files it under that
conversation, and a V2 store's ``get_semantic`` row, which the built-in memory provider
turns into ``crew.*`` meta and the record list into "Copied from", says it was copied.

Updating a LIVE row keeps its attribution on purpose (the stamp is additive); the last
test pins that so the reset stays limited to a revived row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_schema, memory_stores
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.loader import config_dir
from kiro_crew.memory_provider import builtin
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

# Writes config.json into the data home and drops the process-wide config cache.
pytestmark = pytest.mark.xdist_group("memory_schema_revived_row_attribution")

_SILO = "finance"

#: Every carve axis set, so a sixth facet added to the dataclass is covered too.
_STAMPED = memory_schema.MemoryFacets(**{name: f"old-{name}" for name in memory_schema.FACET_NAMES})
_UNATTRIBUTED = dict.fromkeys(memory_schema.FACET_NAMES, "")


@pytest.fixture
def silo(opened):
    """A named V1 store, which is on the crew lineage and stamps facets."""
    payload = {
        "memory_stores": {DEFAULT_MEMORY_STORE: {}, _SILO: {}},
        "default_memory_store": DEFAULT_MEMORY_STORE,
    }
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    loader_mod._invalidate_config_cache()
    path = resolve_store_path(_SILO)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = opened(VectorMemoryStore(db_path=path))
    store.init()
    assert store._lineage == memory_schema.LINEAGE_CREW
    return store


def _facets(store: VectorMemoryStore, key: str) -> dict[str, str]:
    row = store.db.execute("SELECT * FROM memory_items WHERE key = ?", (key,)).fetchone()
    assert row["is_deleted"] == 0
    return {name: row[name] for name in memory_schema.FACET_NAMES}


def test_a_person_resaving_a_forgotten_fact_gets_an_unattributed_row(silo) -> None:
    assert silo.set_semantic("pref.editor", "vim", 0.9, "consolidation", facets=_STAMPED) is None
    assert silo.delete_semantic("pref.editor", "user_explicit")
    # Saved again from the dashboard, which stamps nothing.
    assert silo.set_semantic("pref.editor", "emacs", 1.0, "user_explicit") is None

    assert _facets(silo, "pref.editor") == _UNATTRIBUTED
    assert silo.list_by_facets({"session_key": _STAMPED.session_key}) == []
    assert silo.count_by_facet("crew") == {"": 1}


def test_the_reviving_writes_own_stamp_attributes_the_row(silo) -> None:
    assert silo.set_semantic("pref.editor", "vim", 0.9, "consolidation", facets=_STAMPED) is None
    assert silo.delete_semantic("pref.editor", "user_explicit")
    revived = memory_schema.MemoryFacets(surface="dashboard")
    assert silo.set_semantic("pref.editor", "emacs", 1.0, "user_explicit", facets=revived) is None

    assert _facets(silo, "pref.editor") == {**_UNATTRIBUTED, "surface": "dashboard"}


def test_updating_a_live_row_keeps_its_attribution(silo) -> None:
    """The additive stamp is deliberate for a LIVE row."""
    assert silo.set_semantic("pref.theme", "dark", 0.9, "consolidation", facets=_STAMPED) is None
    assert silo.set_semantic("pref.theme", "light", 1.0, "user_explicit") is None

    assert _facets(silo, "pref.theme") == {
        name: getattr(_STAMPED, name) for name in memory_schema.FACET_NAMES
    }


@pytest.fixture
def v2_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened):
    """Global V1 as the copy source and one Bot's V2 store as the destination."""
    root = tmp_path / "memory_stores"
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: root)
    directory = declare_v2_store(tmp_path, "member-alice")
    v2 = opened(
        open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
        )
    )
    v1 = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2))
    v1.init()
    return v1, v2


def test_an_owner_retyping_a_forgotten_copy_is_not_shown_as_copied(v2_pair) -> None:
    v1, v2 = v2_pair
    assert v1.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit") is None
    source = dict(v1.get_semantic("project.database"))
    seeded = v2.seed_item_if_absent(
        source, source_store="default", source_id="project.database", kind="fact"
    )
    assert seeded["outcome"] == "imported"
    assert json.loads(_facets(v2, "project.database")["derived_from"])["store"] == "default"

    assert v2.delete_semantic("project.database", "user_explicit")
    assert v2.set_semantic("project.database", "SQLite", 1.0, "user_explicit") is None

    assert _facets(v2, "project.database") == _UNATTRIBUTED
    # What a Bot or app reading the fact through the built-in memory provider is told.
    meta = builtin._fact_item(v2.get_semantic("project.database")).meta
    assert "crew.derived_from" not in meta, meta
