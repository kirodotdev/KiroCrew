"""The store's row counts are reused until a write that could change them.

``memory_stats``, ``count_lessons`` and ``embedding_repair_state`` keep their answer
under a change token (``vector_memory_runtime.count_cache``). These tests pin both
halves: every class of writer moves the token, so the next read recounts and agrees
with a direct ``COUNT(*)``; and the recall's own access stamp does not, so the count
every recall reports stays a cache hit.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

_VEC = [1.0, 0.0, 0.0, 0.0]


def _v1(tmp_path, opened) -> VectorMemoryStore:
    store = opened(VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4))
    store.init()
    return store


def _v2(tmp_path, monkeypatch, opened) -> VectorMemoryStore:
    from kiro_crew import memory_stores

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    store = opened(
        open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
        )
    )
    assert store.algorithm_version == "v2"
    return store


def _truth(store: VectorMemoryStore) -> tuple[int, int, int]:
    """Lessons, live episodes and live NULL vectors, counted directly."""
    with store._db_lock:
        lessons = store.db.execute(
            "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
        ).fetchone()[0]
        episodes = store.db.execute(
            "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 0"
        ).fetchone()[0]
        missing = sum(
            store.db.execute(
                f"SELECT COUNT(*) FROM {rel} WHERE is_deleted = 0 AND embedding IS NULL"
            ).fetchone()[0]
            for rel in ("semantic_memory", "episodic_memories")
        )
    return lessons, episodes, missing


def _reported(store: VectorMemoryStore) -> tuple[int, int, int]:
    return (
        store.count_lessons(),
        store.memory_stats()["episodic_active"],
        store.embedding_repair_state("")[1],
    )


def _warm(store: VectorMemoryStore) -> None:
    """Fill the cache, then prove it is a hit before the write under test."""
    first = _reported(store)
    token_before = dict(store._count_cache)
    assert _reported(store) == first
    assert dict(store._count_cache) == token_before


def _seed(store: VectorMemoryStore) -> str:
    store.write_lesson("Always rotate the deploy key before a release", rule_emb=_VEC)
    assert store.write_episodic("the deploy key rotates on the release host", defer_embedding=True)
    with store._db_lock:
        return store.db.execute("SELECT id FROM episodic_memories WHERE is_deleted = 0").fetchone()[
            0
        ]


@pytest.fixture(params=["v1", "v2"])
def store(request, tmp_path, monkeypatch, opened) -> VectorMemoryStore:
    if request.param == "v1":
        return _v1(tmp_path, opened)
    return _v2(tmp_path, monkeypatch, opened)


def test_insert_moves_the_token(store) -> None:
    _seed(store)
    _warm(store)
    store.write_lesson("Never push to a protected branch", rule_emb=_VEC)
    store.write_episodic("a second episode about the build cache", defer_embedding=True)
    assert _reported(store) == _truth(store)


def test_keyed_semantic_write_moves_the_token(store) -> None:
    _seed(store)
    _warm(store)
    assert store.set_semantic("project.db", "postgres 13", 0.8, "user_explicit") is None
    assert store.memory_stats()["semantic_active"] == len(store.get_all_semantic())
    assert _reported(store) == _truth(store)


def test_tombstone_moves_the_token(store) -> None:
    episode = _seed(store)
    _warm(store)
    assert store.delete_episodic(episode)
    assert store.delete_lesson("rotate the deploy key")
    assert _reported(store) == _truth(store) == (0, 0, 0)


def test_embedding_commit_moves_the_token(store) -> None:
    _seed(store)
    _warm(store)
    assert store.embedding_repair_state("")[1] >= 1
    store.embed_fn = lambda text: list(_VEC)
    store.backfill_missing_embeddings(pace=False)
    assert _reported(store) == _truth(store)
    assert store.embedding_repair_state("")[1] == 0


def test_another_process_write_moves_the_token(store) -> None:
    episode = _seed(store)
    _warm(store)
    relation = "memory_items" if store.algorithm_version == "v2" else "episodic_memories"
    script = (
        "import sqlite3, sys\n"
        "db = sqlite3.connect(sys.argv[1], timeout=30)\n"
        f"db.execute('UPDATE {relation} SET is_deleted = 1 WHERE id = ?', (sys.argv[2],))\n"
        "db.commit()\n"
    )
    subprocess.run(
        [sys.executable, "-c", script, str(store._db_path), episode],
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert _reported(store)[1] == _truth(store)[1] == 0


def test_a_restored_file_is_counted_afresh(tmp_path, opened) -> None:
    store = _v1(tmp_path, opened)
    _seed(store)
    assert store.count_lessons() == 1
    store.close()
    # A new connection starts its counters again, so no token may outlive the old one.
    assert store._count_cache == {}
    # A restore installs another file at the same path before the store opens it again.
    replacement = tmp_path / "restored.db"
    with (
        closing(sqlite3.connect(tmp_path / "m.db")) as src,
        closing(sqlite3.connect(replacement)) as dst,
    ):
        src.backup(dst)
        dst.execute("DELETE FROM semantic_memory WHERE key LIKE 'lesson.%'")
        dst.commit()
        # One self-contained file, as the real restore stages it.
        dst.execute("PRAGMA journal_mode=DELETE").fetchone()
    replacement.replace(tmp_path / "m.db")
    store.init()
    assert store.count_lessons() == 0


def test_the_access_stamp_keeps_the_cache(tmp_path, opened, monkeypatch) -> None:
    store = _v1(tmp_path, opened)
    episode = _seed(store)
    assert store.count_lessons() == 1
    changes = store.db.total_changes
    store._touch_last_accessed([episode])
    assert store.db.total_changes > changes  # the stamp did write
    calls = []
    real = store._fetch_all_locked

    def counting(sql, params=(), **kwargs):
        calls.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", counting)
    assert store.count_lessons() == 1
    assert not [sql for sql in calls if "COUNT(*)" in sql]


def test_a_recall_reuses_the_lesson_count(tmp_path, opened, monkeypatch) -> None:
    store = _v1(tmp_path, opened)
    _seed(store)
    store.recall("deploy key")
    calls = []
    real = store._fetch_all_locked

    def counting(sql, params=(), **kwargs):
        calls.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", counting)
    result = store.recall("release host")
    assert result["lessons_count"] == 1
    assert not [sql for sql in calls if "COUNT(*) AS n FROM semantic_memory" in sql]


def test_no_data_version_counts_every_call(tmp_path, opened, monkeypatch) -> None:
    store = _v1(tmp_path, opened)
    _seed(store)
    monkeypatch.setattr(store, "_sqlite_data_version", lambda: None)
    assert store.count_lessons() == 1
    assert store._count_cache == {}


def test_a_rolled_back_write_is_not_kept(tmp_path, opened) -> None:
    store = _v1(tmp_path, opened)
    _seed(store)
    assert store.count_lessons() == 1
    with store._db_lock:
        store.db.execute("BEGIN IMMEDIATE")
        store.db.execute(
            "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at)"
            " VALUES ('lesson.pending', '{}', 'test', 'now', 'now')"
        )
        # Inside the open transaction the count sees the pending row...
        assert store.count_lessons() == 2
        store.db.rollback()
    # ...and once it rolls back, that answer must not be served.
    assert store.count_lessons() == 1


def test_a_repeated_init_counts_afresh(tmp_path, opened) -> None:
    """A second init() swaps the connection, whose counters start again.

    The new connection is driven back to the old token's counter values with
    writes that change no lesson count, so only the connection swap itself can
    tell the two apart.
    """
    store = _v1(tmp_path, opened)
    _seed(store)
    assert store.count_lessons() == 1
    *_, old_changes, old_version = store._count_cache["lessons"][0]
    with closing(sqlite3.connect(tmp_path / "m.db")) as other:
        other.execute("DELETE FROM semantic_memory WHERE key LIKE 'lesson.%'")
        other.commit()
        store.init()
        while store._sqlite_data_version() < old_version:
            other.execute("UPDATE semantic_memory SET confidence = confidence")
            other.commit()
    with store._db_lock:
        while store.db.total_changes < old_changes:
            store.db.execute("UPDATE episodic_memories SET importance = importance")
        store.db.commit()
    assert store._sqlite_data_version() == old_version
    assert store.db.total_changes - store._count_cache_ignored == old_changes
    assert store.count_lessons() == 0


def test_a_count_across_a_connection_swap_is_not_stored(tmp_path, opened) -> None:
    from kiro_crew.vector_memory_runtime import count_cache

    store = _v1(tmp_path, opened)
    _seed(store)

    def count_while_reopening() -> int:
        store.close()
        store.init()
        return 99

    assert count_cache.cached_count(store, "probe", count_while_reopening) == 99
    assert "probe" not in store._count_cache


def test_the_decode_check_is_kept_until_a_write(tmp_path, opened, monkeypatch) -> None:
    store = _v1(tmp_path, opened)
    _seed(store)
    assert store.has_any_decodable_lesson() is True
    calls = []
    real = store._fetch_all_locked

    def counting(sql, params=(), **kwargs):
        calls.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", counting)
    assert store.has_any_decodable_lesson() is True
    assert not [sql for sql in calls if "SELECT value_json" in sql]
    with store._db_lock:
        store.db.execute(
            "UPDATE semantic_memory SET value_json = 'not json' WHERE key LIKE 'lesson.%'"
        )
        store.db.commit()
    assert store.has_any_decodable_lesson() is False


def _raw_semantic_row(store: VectorMemoryStore, key: str, value_json: str) -> None:
    """A semantic row written straight to the file, as an import or old build might."""
    with store._db_lock:
        if store.algorithm_version == "v2":
            store.db.execute(
                "INSERT INTO memory_items (id, kind, key, text, value_json, source,"
                " created_at, updated_at) VALUES (?, 'fact', ?, '', ?, 'test', 'now', 'now')",
                (f"raw-{key}", key, value_json),
            )
        else:
            store.db.execute(
                "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at)"
                " VALUES (?, ?, 'test', 'now', 'now')",
                (key, value_json),
            )
        store.db.commit()


def test_the_lesson_reads_match_like_for_every_key_case(store) -> None:
    from kiro_crew.vector_memory_runtime import lessons

    _seed(store)
    value_json = store.get_lessons()[0]["value_json"]
    # LIKE folds ASCII case, so the mixed-case keys are lessons to it; the rest are not.
    for key in ("Lesson.mixed", "LESSON.upper", "lessons.plural", "learn.other", "m.lesson.x"):
        _raw_semantic_row(store, key, value_json)
    with store._db_lock:
        like_rows = store.db.execute(
            "SELECT key, value_json FROM semantic_memory "
            "WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
        ).fetchall()
        expected_count = len(
            lessons._renderable_entries(store._eligible_rows(like_rows, "directive"), None)
        )
    like_keys = sorted(row["key"] for row in like_rows)
    assert len(like_keys) == 3 and like_keys[:2] == ["LESSON.upper", "Lesson.mixed"]
    assert sorted(row["key"] for row in store.get_lessons()) == like_keys
    assert lessons.count_session_lessons(store, None) == expected_count == 3


def test_the_fact_identities_are_kept_until_a_write(store, monkeypatch) -> None:
    assert store._fact_identities() == {}
    calls = []
    real = store._fetch_all_locked

    def counting(sql, params=(), **kwargs):
        calls.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", counting)
    assert store._fact_identities() == {}
    assert not [sql for sql in calls if "FROM memory_record_meta" in sql]
    metadata = {"subject": "database", "predicate": "engine"}
    assert (
        store.set_semantic("project.db", "postgres 13", 0.8, "user_explicit", metadata=metadata)
        is None
    )
    identities = store._fact_identities()
    assert identities == {"project.db": {"subject": "database", "predicate": "engine", "scope": ""}}
    # A caller that changes its copy changes no later answer.
    identities["project.db"]["subject"] = "changed"
    identities.clear()
    assert store._fact_identities()["project.db"]["subject"] == "database"


def test_the_lesson_reads_use_the_key_index(store) -> None:
    from kiro_crew.vector_memory_runtime import lessons

    with store._db_lock:
        plan = store.db.execute(
            "EXPLAIN QUERY PLAN " + lessons._lesson_rows_sql(store, "key")
        ).fetchall()
    details = [row[3] for row in plan]
    assert len([d for d in details if "(key>? AND key<?)" in d]) == 2, details


def _plan_of_the_read(store, monkeypatch, call) -> list[str]:
    """The query plan of the one statement *call* runs through the read helper."""
    reads = []
    real = store._fetch_all_locked

    def recording(sql, params=(), **kwargs):
        reads.append((sql, params))
        return real(sql, params, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_fetch_all_locked", recording)
        call()
    ((sql, params),) = reads
    with store._db_lock:
        return [row[3] for row in store.db.execute("EXPLAIN QUERY PLAN " + sql, params)]


def test_rows_read_by_their_ids_use_the_id_index(store, monkeypatch) -> None:
    """Without statistics SQLite takes an equality on ``is_deleted`` for ten rows, so for
    a longer list of ids it would walk every live row instead of looking the ids up."""
    from kiro_crew.vector_memory_runtime import lesson_candidates

    _seed(store)
    ids = [f"ghost-{i}" for i in range(64)]
    episodes = _plan_of_the_read(store, monkeypatch, lambda: store._get_episodic_batch(ids))
    assert len(episodes) == 1 and "(id=?)" in episodes[0], episodes
    keys = [f"lesson.ghost-{i}" for i in range(64)]
    for read in (
        lambda: lesson_candidates._fresh_rows(store, keys, None),
        lambda: lesson_candidates._cosine_matches(store, keys, _VEC),
    ):
        lessons = _plan_of_the_read(store, monkeypatch, read)
        assert len(lessons) == 1 and "(key=?)" in lessons[0], lessons


#: Keys ``LIKE 'lesson.%'`` matches (ASCII case folds) and look-alikes it does not.
_LESSON_KEY_FORMS = (
    "lesson.plain",
    "Lesson.mixed",
    "LESSON.upper",
    "lEsSoN.zigzag",
    "lesson.",
    "lesson.日本語",
    "lesson.%_literal",
    "lessons.plural",
    "lesson",
    "lesson_x",
    "learn.other",
    "m.lesson.x",
    "ŀesson.unicode",
    "İesson.dotted",
    "ｌesson.fullwidth",
    "LESSON\u0130.tail",
)


def test_has_any_lesson_matches_like_for_every_key_form(store) -> None:
    from kiro_crew.vector_memory_runtime import lessons

    _seed(store)
    value_json = store.get_lessons()[0]["value_json"]
    with store._db_lock:
        store.db.execute(f"UPDATE {store._sem_rel} SET is_deleted = 1 WHERE key LIKE 'lesson.%'")
        store.db.commit()
    assert store.has_any_lesson() is False
    hits = []
    for key in _LESSON_KEY_FORMS:
        _raw_semantic_row(store, key, value_json)
        with store._db_lock:
            like_rows = store.db.execute(
                "SELECT key, value_json FROM semantic_memory "
                "WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
            ).fetchall()
        expected = any(
            lessons._renderable_lesson_text(json.loads(row["value_json"]), row["key"])
            for row in like_rows
        )
        assert store.has_any_lesson() is expected, key
        if expected:
            hits.append(key)
        with store._db_lock:
            store.db.execute(f"UPDATE {store._sem_rel} SET is_deleted = 1 WHERE key = ?", (key,))
            store.db.commit()
    assert hits == [k for k in _LESSON_KEY_FORMS if k.lower().startswith("lesson.")]
    assert len(hits) == 7, hits


def test_has_any_lesson_reads_through_the_key_index(store, monkeypatch) -> None:
    sqls = []
    real = store._fetch_all_locked

    def recording(sql, params=(), **kwargs):
        sqls.append(sql)
        return real(sql, params, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", recording)
    store.has_any_lesson()
    assert len(sqls) == 1
    with store._db_lock:
        plan = store.db.execute("EXPLAIN QUERY PLAN " + sqls[0]).fetchall()
    details = [row[3] for row in plan]
    assert len([d for d in details if "(key>? AND key<?)" in d]) == 2, details
