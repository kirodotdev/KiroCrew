"""V2 recall reads its candidate rows by primary key or key index, in the old order.

``recall_rows.fact_rows`` / ``episode_rows`` fetch the rows the memory index named.
With a plain ``is_deleted = 0`` (and the crew lineage's ``kind`` guard) SQLite
answered a long ``IN`` list, and the ``pref.`` key range, by walking the
``kind`` / ``is_deleted`` index: every live row of the kind. Each test builds a few
hundred rows on one lineage, fetches 250 of them, and checks the query plan and that
the rows equal the earlier SQL's rows in the same order.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from kiro_crew.memory_index import recall_rows
from kiro_crew.memory_index.recall_rows import Candidates
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database

_NOW = "2026-12-16T00:00:00+00:00"
#: A search by the primary key (``id``/``key`` autoindex) or crew's ``idx_mi_key_live``.
_BY_KEY = re.compile(r"^SEARCH \S+ USING (?:INDEX \S+|PRIMARY KEY) \((?:id|key)[=>]")


def _v1(tmp_path: Path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=8)
    store.init()
    return store


def _crew(tmp_path: Path) -> VectorMemoryStore:
    path = tmp_path / "memory_stores" / "member-t" / "memory.db"
    path.parent.mkdir(parents=True)
    create_member_database(path, member_id="t", store_id="member-t")
    return open_member_database(path, member_id="t", store_id="member-t", embedding_dim=8)


def _fill(store: VectorMemoryStore) -> tuple[list[str], list[str]]:
    """600 episodes and 600 facts, every seventh deleted, 20 preferences, 10 lessons.

    Rows go in out of key order, so insertion order (rowid) differs from key order.
    """
    episodes = [f"ep-{(i * 37) % 600:04d}" for i in range(600)]
    facts = [f"project.k{(i * 53) % 600:04d}" for i in range(600)]
    facts += [f"pref.p{(i * 7) % 20:02d}" for i in range(20)] + [f"lesson.l{i}" for i in range(10)]
    crew = store._sem_rel == "memory_items"
    with store._db_lock:
        for i, ident in enumerate(episodes):
            deleted = int(i % 7 == 0)
            if crew:
                store.db.execute(
                    "INSERT INTO memory_items (id, kind, text, source, created_at, updated_at,"
                    " is_deleted) VALUES (?, 'episode', ?, 'test', ?, ?, ?)",
                    (ident, f"text {ident}", _NOW, _NOW, deleted),
                )
            else:
                store.db.execute(
                    "INSERT INTO episodic_memories (id, text, created_at, is_deleted)"
                    " VALUES (?, ?, ?, ?)",
                    (ident, f"text {ident}", _NOW, deleted),
                )
        for i, key in enumerate(facts):
            deleted = int(i % 7 == 0)
            value = json.dumps(f"value {key}")
            if crew:
                # Some preferences are directives: the old walk returned those first.
                kind = "directive" if key.startswith("pref.") and i % 2 else "fact"
                store.db.execute(
                    "INSERT INTO memory_items (id, kind, key, text, value_json, source,"
                    " created_at, updated_at, is_deleted) VALUES (?, ?, ?, ?, ?, 'test', ?, ?, ?)",
                    (f"id-{key}", kind, key, key, value, _NOW, _NOW, deleted),
                )
            else:
                store.db.execute(
                    "INSERT INTO semantic_memory (key, value_json, source, created_at,"
                    " updated_at, is_deleted) VALUES (?, ?, 'test', ?, ?, ?)",
                    (key, value, _NOW, _NOW, deleted),
                )
        store.db.commit()
    return episodes, facts


def _old_fact_rows(store: VectorMemoryStore, keys: list[str]) -> list:
    """``fact_rows`` before this change, verbatim SQL."""
    guard = f" AND is_deleted = 0{store._sem_guard}"
    rows = store.db.execute(
        f"SELECT * FROM {store._sem_rel} WHERE key >= 'pref.' AND key < 'pref/'{guard}"
    ).fetchall()
    seen = {row["key"] for row in rows}
    chunk = [key for key in sorted(keys) if key not in seen and not key.startswith("lesson.")]
    marks = ", ".join("?" for _ in chunk)
    sql = f"SELECT * FROM {store._sem_rel} WHERE key IN ({marks}){guard}"
    return rows + store.db.execute(sql, chunk).fetchall()


def _old_episode_rows(store: VectorMemoryStore, ids: list[str]) -> list:
    """``episode_rows`` before this change, verbatim SQL."""
    chunk = sorted(ids)
    marks = ", ".join("?" for _ in chunk)
    sql = (
        f"SELECT * FROM {store._epi_rel} WHERE id IN ({marks}) AND is_deleted = 0{store._epi_guard}"
    )
    return store.db.execute(sql, chunk).fetchall()


def _recorded(store: VectorMemoryStore, monkeypatch) -> list[tuple[str, tuple]]:
    """Every SELECT the store runs, with its parameters."""
    seen: list[tuple[str, tuple]] = []
    real = store._fetch_all_locked

    def fetch(sql, params=(), **kwargs):
        seen.append((sql, tuple(params)))
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", fetch)
    return seen


def _plans(store: VectorMemoryStore, queries: list[tuple[str, tuple]]) -> list[str]:
    return [
        str(row[3])
        for sql, params in queries
        for row in store.db.execute(f"EXPLAIN QUERY PLAN {sql}", params)
    ]


@pytest.mark.parametrize("lineage", ["v1", "crew"])
def test_episode_rows_search_by_id_and_keep_the_old_order(tmp_path, opened, monkeypatch, lineage):
    store = opened(_v1(tmp_path) if lineage == "v1" else _crew(tmp_path))
    episodes, _facts = _fill(store)
    wanted = episodes[::2][:249] + ["ep-missing"]
    old = [tuple(row) for row in _old_episode_rows(store, wanted)]
    queries = _recorded(store, monkeypatch)

    rows = recall_rows.episode_rows(store, Candidates(store, set(wanted), True))

    searches = [line for line in _plans(store, queries) if line.startswith("SEARCH")]
    assert searches and all(_BY_KEY.match(line) for line in searches), searches
    assert [tuple(row) for row in rows] == old
    assert len(old) > 200


def test_crew_fetches_keep_to_their_own_kind(tmp_path, opened):
    """On the one crew table, a fetch never returns a row of another kind."""
    store = opened(_crew(tmp_path))
    episodes, facts = _fill(store)
    with store._db_lock:
        # Episode rows that carry a fact-shaped key, inside the pref range and the asked keys.
        for key in ("pref.episode", "project.episode"):
            store.db.execute(
                "INSERT INTO memory_items (id, kind, key, text, source, created_at, updated_at)"
                " VALUES (?, 'episode', ?, ?, 'test', ?, ?)",
                (f"id-{key}", key, key, _NOW, _NOW),
            )
        store.db.commit()
    fact_ids = [f"id-{key}" for key in facts[1:40]]

    episode_rows = recall_rows.episode_rows(
        store, Candidates(store, set(episodes[1:40] + fact_ids), True)
    )
    fact_rows = recall_rows.fact_rows(
        store, Candidates(store, set(facts[1:40] + ["project.episode"]), True)
    )

    assert episode_rows and {row["kind"] for row in episode_rows} == {"episode"}
    assert fact_rows and {row["kind"] for row in fact_rows} <= {"directive", "fact"}


@pytest.mark.parametrize("lineage", ["v1", "crew"])
def test_fact_rows_search_by_key_and_keep_the_old_order(tmp_path, opened, monkeypatch, lineage):
    store = opened(_v1(tmp_path) if lineage == "v1" else _crew(tmp_path))
    _episodes, facts = _fill(store)
    wanted = facts[:600:2][:219] + facts[-30:] + ["project.missing"]
    old = [tuple(row) for row in _old_fact_rows(store, wanted)]
    queries = _recorded(store, monkeypatch)

    rows = recall_rows.fact_rows(store, Candidates(store, set(wanted), True))

    searches = [line for line in _plans(store, queries) if line.startswith("SEARCH")]
    assert len(searches) == 2 and all(_BY_KEY.match(line) for line in searches), searches
    assert [tuple(row) for row in rows] == old
    assert len(old) > 200
    assert any(row["key"].startswith("pref.") for row in rows)
