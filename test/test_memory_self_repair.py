"""Model-free row repairs: wrong-width vectors cleared, empty memories forgotten."""

import json
import struct
import threading
from types import SimpleNamespace

import pytest
from member_memory_helpers import env as _member_env

from kiro_crew import memory_self_repair
from kiro_crew.memory_self_repair import REPAIR_SOURCE
from kiro_crew.slack.gateway import GatewayOrchestrator

env = _member_env

TIERS = ["", "member-alice"]  # the V1 default store and a V2 member store


def _never() -> bool:
    return False


def _vector(dim: int) -> bytes:
    return struct.pack(f"{dim}f", *([1.0] + [0.0] * (dim - 1)))


def _set(tier, kind: str, identity: str, column: str, value) -> None:
    relation, name = (tier._epi_rel, "id") if kind == "episode" else (tier._sem_rel, "key")
    with tier._db_lock, tier.db:
        tier.db.execute(f"UPDATE {relation} SET {column} = ? WHERE {name} = ?", (value, identity))


def _fact_vector(tier, key: str):
    row = tier.db.execute("SELECT embedding FROM semantic_memory WHERE key = ?", (key,)).fetchone()
    return row[0]


def _episode(tier, text: str) -> str:
    tier.write_episodic(text, defer_embedding=True)
    row = tier.db.execute("SELECT id FROM episodic_memories WHERE text = ?", (text,)).fetchone()
    return row[0]


@pytest.mark.parametrize("name", TIERS)
def test_wrong_width_vectors_are_cleared_then_refilled_at_the_right_width(env, name):
    tier = env.tiers[name]
    dim = tier._embedding_dim
    for key in ("project.wrong", "project.right", "project.gone"):
        tier.set_semantic_if_absent(key, "a value", 1.0, "user_explicit")
    episode = _episode(tier, "An episode whose vector has the wrong width.")
    _set(tier, "fact", "project.wrong", "embedding", _vector(dim // 2))
    _set(tier, "fact", "project.right", "embedding", _vector(dim))
    _set(tier, "episode", episode, "embedding", _vector(dim + 1))
    tier.delete_semantic("project.gone", "user_explicit")
    _set(tier, "fact", "project.gone", "embedding", _vector(3))

    assert memory_self_repair.clear_wrong_width_vectors(tier, "space", dim, _never) == 2
    assert _fact_vector(tier, "project.wrong") is None
    assert _fact_vector(tier, "project.right") == _vector(dim)
    assert _fact_vector(tier, "project.gone") == _vector(3)  # a deleted row is left alone
    assert (
        tier.db.execute(
            "SELECT embedding FROM episodic_memories WHERE id = ?", (episode,)
        ).fetchone()[0]
        is None
    )

    # The NULL-vector backfill picks the cleared rows up at the store's width.
    tier.embed_fn = lambda text: [1.0] + [0.0] * (dim - 1)
    tier.backfill_missing_embeddings(pace=False, max_rows_per_kind=16)
    assert len(_fact_vector(tier, "project.wrong")) == dim * 4
    episode_vector = tier.db.execute(
        "SELECT embedding FROM episodic_memories WHERE id = ?", (episode,)
    ).fetchone()[0]
    assert len(episode_vector) == dim * 4


def test_the_width_pass_resumes_by_cursor_and_runs_once_per_space(env, monkeypatch):
    tier = env.tiers["member-alice"]
    dim = tier._embedding_dim
    for index in range(5):
        key = f"project.row{index}"
        tier.set_semantic_if_absent(key, "a value", 1.0, "user_explicit")
        _set(tier, "fact", key, "embedding", _vector(2))
    monkeypatch.setattr(memory_self_repair, "BATCH_ROWS", 2)
    monkeypatch.setattr(memory_self_repair, "BATCHES_PER_VISIT", 1)

    cleared = [memory_self_repair.clear_wrong_width_vectors(tier, "s1", dim, _never)]
    # A stop between batches leaves the cursor where it was.
    assert memory_self_repair.clear_wrong_width_vectors(tier, "s1", dim, lambda: True) == 0
    for _ in range(4):
        cleared.append(memory_self_repair.clear_wrong_width_vectors(tier, "s1", dim, _never))
    # Episodes (none) then facts in pages of two: 0 | 2, 2, 1 | done.
    assert cleared == [0, 2, 2, 1, 0]
    _set(tier, "fact", "project.row0", "embedding", _vector(2))
    assert memory_self_repair.clear_wrong_width_vectors(tier, "s1", dim, _never) == 0
    # A new vector space reads the store once more.
    assert memory_self_repair.clear_wrong_width_vectors(tier, "s2", dim, _never) == 0
    assert memory_self_repair.clear_wrong_width_vectors(tier, "s2", dim, _never) == 1


def _semantic_rows(tier) -> list:
    return [
        tuple(row)
        for row in tier.db.execute(
            "SELECT key, value_json, embedding, is_deleted, updated_at FROM semantic_memory "
            "ORDER BY key"
        )
    ]


@pytest.mark.parametrize("name", TIERS)
def test_an_empty_episode_is_forgotten_with_an_audit_event_and_restorable(env, name):
    tier = env.tiers[name]
    blank_episode = _episode(tier, "An episode that will lose its text.")
    kept_episode = _episode(tier, "An episode that keeps its text.")
    _set(tier, "episode", blank_episode, "text", "  \n ")

    assert memory_self_repair.forget_empty_memories(tier, _never) == 1
    deleted = dict(tier.db.execute("SELECT id, is_deleted FROM episodic_memories").fetchall())
    assert deleted == {blank_episode: 1, kept_episode: 0}  # a tombstone, never a hard delete
    events = tier.db.execute(
        "SELECT memory_key FROM memory_events WHERE event_type = 'delete' AND source = ?",
        (REPAIR_SOURCE,),
    ).fetchall()
    assert [row[0] for row in events] == [blank_episode]
    revisions = tier.db.execute(
        "SELECT COUNT(*) FROM memory_revisions WHERE operation = 'forget' AND source = ?",
        (REPAIR_SOURCE,),
    ).fetchone()[0]
    assert revisions == 1
    assert memory_self_repair.stats(tier)["empty_forgotten"] == 1
    # The pass ran once for this store; a second visit forgets nothing more.
    assert memory_self_repair.forget_empty_memories(tier, _never) == 0
    # The forgotten episode comes back through the retired-episode restore.
    assert tier.restore_episodic(blank_episode)
    assert (
        tier.db.execute(
            "SELECT is_deleted FROM episodic_memories WHERE id = ?", (blank_episode,)
        ).fetchone()[0]
        == 0
    )


@pytest.mark.parametrize("name", TIERS)
def test_empty_facts_and_lessons_are_recorded_and_left_as_they_are(env, name):
    tier = env.tiers[name]
    tier.set_semantic_if_absent("project.blank", "placeholder", 1.0, "user_explicit")
    tier.set_semantic_if_absent("project.kept", "a real value", 1.0, "user_explicit")
    tier.write_lesson("Always pin the database version in staging.")
    tier.write_lesson("Prefer short commit subjects.")
    blank_lesson = tier.db.execute(
        "SELECT key FROM semantic_memory WHERE value_json LIKE '%database version%'"
    ).fetchone()[0]
    _set(tier, "fact", "project.blank", "value_json", '"   "')
    _set(tier, "fact", "project.blank", "embedding", _vector(tier._embedding_dim))
    _set(tier, "fact", blank_lesson, "value_json", '{"rule": " ", "negative": ""}')
    before = _semantic_rows(tier)
    events = tier.db.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0]
    revisions = tier.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]

    assert memory_self_repair.forget_empty_memories(tier, _never) == 0
    assert _semantic_rows(tier) == before  # rows, values and vectors untouched
    assert tier.db.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0] == events
    assert tier.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == revisions
    recorded = tier.memory_stats()["self_repair"]
    assert (recorded["empty_facts"], recorded["empty_fact_ids"]) == (1, ["project.blank"])
    assert (recorded["empty_lessons"], recorded["empty_lesson_ids"]) == (1, [blank_lesson])
    assert recorded["empty_forgotten"] == 0


def _gateway_visit(monkeypatch, *, turn=False, tight=False):
    monkeypatch.setattr("kiro_crew.memory_stores.require_memory_store", lambda name: name)
    monkeypatch.setattr(
        "kiro_crew.memory_provider.resolver.builtin_background_allowed", lambda name: True
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", lambda s: 0)
    monkeypatch.setattr("kiro_crew.slack.gateway.store_embedding_space_is_stale", lambda s: False)
    monkeypatch.setattr("os.getloadavg", lambda: (1.0,) * 3, raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 4)
    monkeypatch.setattr("kiro_crew.memory_dream.person_turn_running", lambda gateway: turn)
    monkeypatch.setattr(
        "kiro_crew.resource_status.probe",
        lambda cfg=None: SimpleNamespace(
            decision_posture="tight" if tight else "ample",
            under_pressure=tight,
            memory_pressure_held=False,
            gateway_cap_low=False,
        ),
    )
    visits = []
    monkeypatch.setattr(
        memory_self_repair, "repair_visit", lambda store, stop: visits.append(stop())
    )
    store = SimpleNamespace(embed_fn=None, has_pending_embeddings=lambda: False)
    gateway = object.__new__(GatewayOrchestrator)
    gateway._auto_migrate_task = None
    gateway._memory_repair_stop = threading.Event()
    gateway._repair_store_once("member-alice", store, fresh=False)
    return visits


@pytest.mark.parametrize(
    ("turn", "tight", "runs"), [(False, False, 1), (True, False, 0), (False, True, 0)]
)
def test_the_repair_visit_runs_the_passes_only_on_an_idle_ample_host(
    monkeypatch, turn, tight, runs
):
    assert _gateway_visit(monkeypatch, turn=turn, tight=tight) == [False] * runs


def test_the_width_pass_waits_while_the_recorded_space_is_not_the_active_one(env, monkeypatch):
    from kiro_crew.embeddings import embedding_space_signature

    tier = env.tiers["member-alice"]
    dim = tier._embedding_dim
    tier.set_semantic_if_absent("project.wrong", "a value", 1.0, "user_explicit")
    _set(tier, "fact", "project.wrong", "embedding", _vector(2))
    monkeypatch.setattr("kiro_crew.memory_lesson_dedup.automatic_writes_off", lambda: True)
    monkeypatch.setattr("kiro_crew.embeddings.embedding_rebuild_generation", lambda: "")
    monkeypatch.setattr(
        "kiro_crew.embeddings.peek_ready_shared_embedder",
        lambda: SimpleNamespace(dim=dim, model_id="ready-model"),
    )
    tier._write_meta("embedding_space_sig", "old")
    memory_self_repair.repair_visit(tier, _never)
    assert _fact_vector(tier, "project.wrong") == _vector(2)
    tier._write_meta("embedding_space_sig", embedding_space_signature("ready-model", dim))
    memory_self_repair.repair_visit(tier, _never)
    assert _fact_vector(tier, "project.wrong") is None


def test_a_visit_with_no_ready_model_builds_none_and_skips_the_width_pass(env, monkeypatch):
    from kiro_crew import embeddings_shared

    tier = env.tiers["member-alice"]
    tier.set_semantic_if_absent("project.wrong", "a value", 1.0, "user_explicit")
    _set(tier, "fact", "project.wrong", "embedding", _vector(2))
    monkeypatch.setattr("kiro_crew.memory_lesson_dedup.automatic_writes_off", lambda: True)
    assert embeddings_shared._shared_embedder is None
    memory_self_repair.repair_visit(tier, _never)
    assert embeddings_shared._shared_embedder is None
    assert _fact_vector(tier, "project.wrong") == _vector(2)


def _lesson(tier, rule: str, **kwargs) -> str:
    tier.write_lesson(rule, **kwargs)
    return tier.db.execute(
        "SELECT key FROM semantic_memory WHERE is_deleted = 0 AND value_json LIKE ?",
        (f"%{rule}%",),
    ).fetchone()[0]


def _snapshot(tier) -> list:
    return [
        tuple(row)
        for row in tier.db.execute(
            "SELECT key, value_json, embedding, is_deleted, updated_at FROM semantic_memory "
            "UNION ALL SELECT id, text, embedding, is_deleted, created_at FROM episodic_memories "
            "UNION ALL SELECT 'events', COUNT(*), NULL, NULL, NULL FROM memory_events "
            "UNION ALL SELECT 'revisions', COUNT(*), NULL, NULL, NULL FROM memory_revisions "
            "ORDER BY 1"
        )
    ]


@pytest.mark.parametrize("name", TIERS)
def test_duplicate_lessons_are_recorded_and_nothing_changes(env, name):
    tier = env.tiers[name]
    inferred = {"source": "consolidation"}
    first = _lesson(tier, "Use tabs in Makefiles.", **inferred)
    copy = _lesson(tier, "Run the linter before pushing.", **inferred)
    other_scope = _lesson(tier, "Check the changelog first.", **inferred)
    taught = _lesson(tier, "Squash commits before merging.")
    copy_of_taught = _lesson(tier, "Name branches after the issue.", **inferred)
    _set(tier, "fact", copy, "value_json", '{"rule": "  use TABS in makefiles. "}')
    scoped = '{"rule": "Use tabs in Makefiles.", "repo_scope": "repo/x"}'
    _set(tier, "fact", other_scope, "value_json", scoped)
    _set(tier, "fact", copy_of_taught, "value_json", '{"rule": "squash commits before merging."}')
    _set(tier, "fact", first, "updated_at", "2026-01-02T00:00:00+00:00")
    _set(tier, "fact", copy, "updated_at", "2026-01-01T00:00:00+00:00")
    before = _snapshot(tier)

    assert memory_self_repair.record_duplicate_lessons(tier, _never)
    recorded = memory_self_repair.stats(tier)
    # The older inferred copy folds into the newer one, the inferred copy of a taught
    # rule into the taught one; another scope and the taught row are never listed.
    assert sorted(recorded["duplicate_lesson_ids"]) == sorted([copy, copy_of_taught])
    assert recorded["duplicate_lessons"] == 2
    assert first not in recorded["duplicate_lesson_ids"]
    assert taught not in recorded["duplicate_lesson_ids"]
    assert _snapshot(tier) == before
    assert tier.memory_stats()["self_repair"]["duplicate_lessons"] == 2
    # Fresh for a day: the next visit reads nothing.
    assert not memory_self_repair.record_duplicate_lessons(tier, _never)


def test_the_duplicate_count_pages_over_visits_and_resumes_after_a_stop(env, monkeypatch):
    tier = env.tiers["member-alice"]
    inferred = {"source": "consolidation"}
    keys = [
        _lesson(tier, rule, **inferred)
        for rule in (
            "Use tabs in Makefiles.",
            "Run the linter before pushing.",
            "Check the changelog first.",
            "Pin the base image.",
            "Name branches after the issue.",
        )
    ]
    for key in keys[1:3]:
        _set(tier, "fact", key, "value_json", '{"rule": "use tabs in makefiles."}')
    monkeypatch.setattr(memory_self_repair, "BATCH_ROWS", 2)
    monkeypatch.setattr(memory_self_repair, "BATCHES_PER_VISIT", 1)

    def cursor():
        return json.loads(tier._read_meta(memory_self_repair._DUPLICATE_SCAN_KEY) or "{}")

    assert not memory_self_repair.record_duplicate_lessons(tier, _never)
    after = cursor()["after"]
    assert after and memory_self_repair.stats(tier)["duplicate_lessons"] == 0
    # A stop keeps the scan where it was rather than starting again.
    assert not memory_self_repair.record_duplicate_lessons(tier, lambda: True)
    assert cursor()["after"] == after
    assert not memory_self_repair.record_duplicate_lessons(tier, _never)
    assert cursor()["after"] > after
    # Five lessons in pages of two: the third visit reads the last page and publishes.
    assert memory_self_repair.record_duplicate_lessons(tier, _never)
    assert memory_self_repair.stats(tier)["duplicate_lessons"] == 2
    assert cursor() == {}


@pytest.mark.parametrize(("keyed_to_rule", "counted"), [(True, 1), (False, 0)])
def test_a_legacy_string_lesson_is_split_from_its_clause_as_the_codec_splits_it(
    env, keyed_to_rule, counted
):
    tier = env.tiers["member-alice"]
    inferred = {"source": "consolidation"}
    # write_lesson keys a row on its rule, which is what lets the codec split a
    # legacy string at the separator; a row keyed on other text stays one rule.
    legacy = _lesson(tier, "Keep the cache warm." if keyed_to_rule else "Other words.", **inferred)
    mapping = _lesson(tier, "Run the linter before pushing.", **inferred)
    _set(tier, "fact", legacy, "value_json", '"Keep the cache warm. \u2014 NOT: cold starts"')
    _set(
        tier,
        "fact",
        mapping,
        "value_json",
        '{"rule": "keep the cache warm.", "negative": "cold starts"}',
    )
    assert memory_self_repair.record_duplicate_lessons(tier, _never)
    assert memory_self_repair.stats(tier)["duplicate_lessons"] == counted
