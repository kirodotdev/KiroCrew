"""A V2 recall reads the rows it scores, not every identity or lesson twice.

Each row SQLite hands back gives up and retakes the interpreter lock, so parallel
recalls queue on rows read. Recall reads identities only for the fact rows it
scores, and the lessons once for both the block and its count. The answers are
the ones the full reads gave.
"""

from __future__ import annotations

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_stores
from kiro_crew.memory_index.store_index import IndexSettings, index_for
from kiro_crew.memory_recall_filters import parse_filters
from kiro_crew.vector_memory import open_member_database
from kiro_crew.vector_memory_runtime import lessons as lessons_mod
from kiro_crew.vector_memory_runtime import semantic as semantic_mod

#: Identity-bearing facts that no query below matches.
UNRELATED_FACTS = 300
#: Rows one indexed recall below may read: the fact rows the index names, the
#: preference, the lessons once, the episodes and their metadata. It reads 3 to
#: 6; with every identity read, as before, it read about 306.
ROWS_PER_RECALL_CEILING = 20

RULES = ("Review the release tag before pushing.", "Keep deploy rollbacks small.")
QUERIES = ["kyoto trip plans", "deploy pipeline rollback", "review the release tag"]
SHAPES = [{}, {"kind": "fact"}, {"kind": "lesson"}, {"kind": "episode"}]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    opened = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
    )
    try:
        _seed(opened)
        yield opened
    finally:
        opened.close()


def _seed(opened) -> None:
    for i in range(UNRELATED_FACTS):
        assert (
            opened.set_semantic(
                f"user.visit_{i:03}",
                f"spent a week in town {i}",
                0.8,
                "user_explicit",
                metadata={"subject": f"Town{i:03}", "predicate": "visited"},
            )
            is None
        )
    assert (
        opened.set_semantic(
            "user.kyoto",
            "plans a spring trip",
            1.0,
            "user_explicit",
            metadata={"subject": "Kyoto", "predicate": "trip"},
        )
        is None
    )
    assert opened.set_semantic("project.deploy", "rollback the pipeline", 0.8, "taskrunner") is None
    assert opened.set_semantic("pref.reply", "short replies", 1.0, "user_explicit") is None
    for rule in RULES:
        assert opened.write_lesson(rule, source="user_explicit")
    assert opened.write_episodic("Rolled the deploy pipeline back after review.")
    assert opened.write_episodic("Booked the Kyoto trip.")


def _answers(store) -> list[dict]:
    out = []
    for query in QUERIES:
        for shape in SHAPES:
            filters, _warning = parse_filters(shape)
            kwargs = {} if filters is None else {"filters": filters}
            out.append(store.recall(query, cap=3000, **kwargs))
    return out


def _full_reads(monkeypatch) -> None:
    """Put back the reads recall made before: every identity, lessons twice."""
    full = semantic_mod.fact_identities
    monkeypatch.setattr(semantic_mod, "fact_identities", lambda store, keys=None: full(store))
    monkeypatch.setattr(lessons_mod, "eligible_lessons", lambda store: None)


def _assert_carries_what_the_reads_feed(answers: list[dict]) -> None:
    """The answers hold an identity-labelled fact, both lessons and their count,
    so an equality check over them can see either read go wrong."""
    first = answers[0]  # "kyoto trip plans", unfiltered
    assert "user.kyoto (kyoto, trip)" in first["semantic_context"]
    assert first["lessons_count"] == len(RULES)
    lesson_blocks = " ".join(a["lessons_context"] for a in answers)
    assert all(rule in lesson_blocks for rule in RULES)


def test_recall_answers_as_the_full_reads_did(store, monkeypatch):
    answers = _answers(store)
    _assert_carries_what_the_reads_feed(answers)
    _full_reads(monkeypatch)
    assert _answers(store) == answers


def test_a_recall_reads_the_lessons_once(store, monkeypatch):
    reads = []
    real = store.get_lessons
    monkeypatch.setattr(store, "get_lessons", lambda *a, **k: reads.append(1) or real(*a, **k))

    def no_second_read(*_args, **_kwargs):
        raise AssertionError("the lessons were read again for the count")

    monkeypatch.setattr(lessons_mod, "count_session_lessons", no_second_read)
    answer = store.recall(QUERIES[2], cap=3000)
    assert reads == [1]
    assert answer["lessons_count"] == len(RULES)


def test_many_keys_are_read_in_chunks_and_keep_the_keys_asked_for(store):
    keys = [f"user.visit_{i:03}" for i in range(UNRELATED_FACTS)] + ["user.kyoto"]
    keys *= 2  # repeats, and more keys than one read binds
    assert len(keys) > semantic_mod.IDENTITY_KEYS_PER_READ
    full = semantic_mod.fact_identities(store)
    wanted = set(keys[: UNRELATED_FACTS // 2]) | {"user.kyoto"}
    assert semantic_mod.fact_identities(store, keys) == {k: full[k] for k in set(keys)}
    assert semantic_mod.fact_identities(store, sorted(wanted)) == {k: full[k] for k in wanted}
    assert semantic_mod.fact_identities(store, []) == {}


def _rows_read(store, query: str) -> int:
    before = store.read_counters()["rows_read"]
    store.recall(query, cap=3000)
    return store.read_counters()["rows_read"] - before


def _indexed(store) -> None:
    """Build the store's index on this thread, so recall reads only candidates."""
    pytest.importorskip("usearch")
    store._index_settings = IndexSettings(mode="on")
    index = index_for(store)
    assert index._ensure_log()
    index.in_child = False
    index._building = True
    index._build()
    assert index._ready, index._failed


def test_an_indexed_recall_answers_as_the_full_reads_did(store, monkeypatch):
    _indexed(store)
    answers = _answers(store)
    _assert_carries_what_the_reads_feed(answers)
    _full_reads(monkeypatch)
    assert _answers(store) == answers


def test_a_recall_reads_only_the_rows_it_scores(store, monkeypatch):
    _indexed(store)
    for query in QUERIES:
        assert _rows_read(store, query) <= ROWS_PER_RECALL_CEILING, query
    # The ceiling is one the full identity read cannot meet.
    full = semantic_mod.fact_identities
    monkeypatch.setattr(semantic_mod, "fact_identities", lambda store, keys=None: full(store))
    assert _rows_read(store, QUERIES[0]) > ROWS_PER_RECALL_CEILING


def test_preferences_are_read_again_only_after_a_write(store):
    _indexed(store)
    for i in range(20):  # more preferences, so their read shows in the count
        assert store.set_semantic(f"pref.p{i:02}", f"note {i}", 1.0, "user_explicit") is None
    before = store.read_counters()["rows_read"]
    store.recall(QUERIES[0], cap=3000)  # fills the preference cache
    first = store.read_counters()["rows_read"] - before
    before = store.read_counters()["rows_read"]
    store.recall(QUERIES[0], cap=3000)
    cached = store.read_counters()["rows_read"] - before
    assert cached <= first - 20, (first, cached)

    assert store.set_semantic("pref.tone", "plain words", 1.0, "user_explicit") is None
    answer = store.recall(QUERIES[0], cap=3000)

    assert "pref.tone" in answer["semantic_context"], "a new preference shows at once"
    before = store.read_counters()["rows_read"]
    store.recall(QUERIES[0], cap=3000)
    assert store.read_counters()["rows_read"] - before == cached
