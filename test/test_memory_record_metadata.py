"""Behavioral compatibility, correction evidence and temporal quality fixtures."""

import contextlib
import json
import struct
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_record_metadata as meta
from kiro_crew import memory_stores, vector_memory
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.history_consolidation import HistoryConsolidator
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database


def _bare_writer() -> HistoryConsolidator:
    """A consolidator built without __init__, driving the write path directly.

    The structured-memory writes commit under the transcript's publication
    seam (``self._log.publication_hold``); these tests have no transcript, so
    the seam is a no-op hold and the write path stays unconditional.
    """
    writer = object.__new__(HistoryConsolidator)
    writer._log = MagicMock()
    writer._log.publication_hold.side_effect = lambda _key: contextlib.nullcontext()
    return writer


@pytest.fixture(params=["v1", "v2"])
def store(request, tmp_path, monkeypatch):
    root = tmp_path / "memory_stores"
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: root)
    directory = tmp_path if request.param == "v1" else declare_v2_store(tmp_path, "member-alice")
    if request.param == "v2":
        tier = open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
        )
    else:
        tier = VectorMemoryStore(db_path=directory / "memory.db", embedding_dim=2)
        tier.init()
    yield tier
    tier.close()


def fact(store, value="old@example.com", **kwargs):
    assert store.set_semantic("user.work_email", value, 1, "user_explicit", **kwargs) is None
    return store.with_record_metadata([store.get_semantic("user.work_email")])[0]


def test_transaction_rollback_preserves_record_and_full_history(store):
    before = fact(store)
    prior = meta.get_record_metadata(store.db, "key:user.work_email")
    assert prior["email_addresses"] == ["old@example.com"]
    store.db.execute("BEGIN IMMEDIATE")
    store.db.execute(
        f"UPDATE {store._sem_rel} SET value_json=? WHERE key=?",
        (json.dumps("new@example.com"), "user.work_email"),
    )
    after = dict(store.db.execute("SELECT * FROM semantic_memory").fetchone())
    result = meta.sync_record(
        store.db, kind="fact", record_id="user.work_email", before=before, after=after
    )
    assert result["revision"] == prior["revision"] + 1
    assert store.db.in_transaction
    store.db.rollback()
    assert meta.get_record_metadata(store.db, "key:user.work_email") == prior
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "old@example.com"


def test_identical_semantic_rewrite_keeps_one_content_revision(store, monkeypatch):
    now = ["2026-09-09T10:00:00+00:00"]
    monkeypatch.setattr(vector_memory, "_now_iso", lambda: now[0])
    fact(store)
    physical_before = dict(store.db.execute("SELECT * FROM semantic_memory").fetchone())
    metadata_before = meta.get_record_metadata(store.db, "key:user.work_email")
    history_before = store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]
    recorded = json.loads(store.db.execute("SELECT after_json FROM memory_revisions").fetchone()[0])
    assert recorded["created_at"] == physical_before["created_at"]
    assert recorded["updated_at"] == physical_before["updated_at"]

    now[0] = "2026-09-09T10:01:00+00:00"
    fact(store)

    physical_after = dict(store.db.execute("SELECT * FROM semantic_memory").fetchone())
    metadata_after = meta.get_record_metadata(store.db, "key:user.work_email")
    assert physical_after["updated_at"] != physical_before["updated_at"]
    assert physical_after["created_at"] == physical_before["created_at"]
    assert metadata_after["revision"] == metadata_before["revision"] == 1
    assert metadata_after["content_hash"] == metadata_before["content_hash"]
    assert store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == history_before


def test_metadata_backfill_and_older_writer_reconciliation(store):
    fact(store)
    versions = list(store.db.execute("SELECT version FROM schema_version"))
    # An older binary only knows the original relation. Physical shape stays valid.
    store.db.execute(
        f"UPDATE {store._sem_rel} SET value_json=? WHERE key=?",
        (json.dumps("legacy@example.net"), "user.work_email"),
    )
    store.db.commit()
    store.close()
    store.init()
    current = meta.get_record_metadata(store.db, "key:user.work_email")
    if store.algorithm_version == "v2":
        # Ordinary member opens never reconcile writes by unsupported older code.
        assert current["revision"] == 1
        assert current["email_addresses"] == ["old@example.com"]
        assert store.db.total_changes == 0
        return
    assert current["revision"] == 2
    assert current["email_addresses"] == ["legacy@example.net"]
    revision = dict(
        store.db.execute("SELECT * FROM memory_revisions ORDER BY id DESC LIMIT 1").fetchone()
    )
    assert revision["source"] == "legacy_untracked"
    assert "old@example.com" in revision["before_json"]
    assert list(store.db.execute("SELECT version FROM schema_version")) == versions
    store.close()
    store.init()
    assert meta.get_record_metadata(store.db, "key:user.work_email")["revision"] == 2


def test_store_opens_when_legacy_rows_have_no_id_or_key(tmp_path, caplog):
    # SQLite lets a TEXT PRIMARY KEY hold NULL; old imports left such rows behind.
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    tier.db.execute(
        "INSERT INTO episodic_memories (id, text, created_at) VALUES (NULL, 'a', '2026-01-01')"
    )
    tier.db.execute(
        "INSERT INTO episodic_memories (id, text, created_at) VALUES ('', 'b', '2026-01-01')"
    )
    tier.db.execute(
        "INSERT INTO episodic_memories (id, text, created_at) VALUES ('ep-good', 'c', '2026-01-01')"
    )
    tier.db.execute(
        "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at) "
        "VALUES (NULL, '1', 'user_explicit', '2026-01-01', '2026-01-01')"
    )
    meta.invalidate_marker(tier.db)  # the skip warning is logged by a full pass
    tier.db.commit()
    tier.close()

    with caplog.at_level("WARNING", logger=meta.__name__):
        tier.init()
    try:
        # The good row still gets its metadata; the bad rows stay on disk untouched.
        assert meta.get_record_metadata(tier.db, "ep-good")["revision"] == 1
        assert tier.db.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0] == 3
        assert tier.db.execute("SELECT COUNT(*) FROM semantic_memory").fetchone()[0] == 1
        assert "skipped 2 episodic_memories row(s) with no id" in caplog.text
        assert "skipped 1 semantic_memory row(s) with no key" in caplog.text
    finally:
        tier.close()


def test_exact_identity_reuses_key_without_cross_entity_merge(store):
    identity = {"subject": " Alice ", "predicate": "Work_Email", "scope": "ACME"}
    fact(store, metadata=identity)
    assert (
        store.set_semantic(
            "user.work_contact", "new@example.com", 1, "user_explicit", metadata=identity
        )
        is None
    )
    assert len(store.get_all_semantic()) == 1
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "new@example.com"
    assert (
        store.set_semantic(
            "user.bob_email",
            "bob@example.com",
            1,
            "user_explicit",
            metadata={**identity, "subject": "Bob"},
        )
        is None
    )
    assert len(store.get_all_semantic()) == 2


def test_explicit_identity_terms_improve_sparse_key_lookup_without_embeddings(store):
    assert store.set_semantic("user.route_42", "accounts@example.com", 1, "user_explicit") is None
    assert not store.recall("Alice billing")["retrieval"]["facts"]
    assert (
        store.set_semantic(
            "user.route_42",
            "accounts@example.com",
            1,
            "user_explicit",
            metadata={"subject": "Alice", "predicate": "billing_email"},
        )
        is None
    )
    recall = store.recall("Alice billing")
    assert [row["key"] for row in recall["retrieval"]["facts"]] == ["user.route_42"]
    assert "alice, billing_email" in recall["semantic_context"]
    assert store.embed_fn is None


def test_scope_preserves_case_and_unicode_identity_does_not_guess_equivalence(store):
    for index, scope in enumerate(("/Project/Foo", "/Project/foo", "/Project/项目")):
        assert (
            store.set_semantic(
                f"project.address_{index}",
                f"team{index}@example.com",
                1,
                "user_explicit",
                metadata={"subject": "Ａlice", "predicate": "Email", "scope": scope},
            )
            is None
        )
    assert len(store.get_all_semantic()) == 3


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_automated_value_and_metadata_conflicts_preserve_owner_and_deduplicate(store):
    fact(store)
    for _ in range(2):
        assert (
            store.set_semantic("user.work_email", "other@example.com", 1, "consolidation:dm")
            is not None
        )
    assert (
        store.set_semantic(
            "user.work_email",
            "old@example.com",
            1,
            "consolidation:dm",
            metadata={"status": "expired"},
        )
        is not None
    )
    assert meta.get_record_metadata(store.db, "key:user.work_email")["status"] == "active"
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 2
    )
    assert store.propose_semantic_delete("user.work_email", "consolidation:dm")
    assert store.get_semantic("user.work_email") is not None


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_one_change_proposed_by_every_session_stays_one_proposal(store):
    # Consolidation writes as consolidation:<session> with a per-span source_ref
    # and its own confidence, so a dedup keyed on any provenance never matches.
    fact(store)
    reasons = {
        store.set_semantic(
            "user.work_email",
            "other@example.com",
            confidence,
            f"consolidation:dashboard:{session}",
            metadata={"source_ref": f"span {session}", "observed_at": observed},
        )
        for session, confidence, observed in (
            ("a", 0.85, "2026-11-01T00:00:00+00:00"),
            ("b", 0.95, "2026-11-02T00:00:00+00:00"),
        )
    }
    assert len(reasons) == 1 and None not in reasons
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 1
    )


def correction(before, *, role="user", quote=None):
    quote = quote or "Please replace old@example.com with new@example.com."
    return meta.verified_correction(
        key="user.work_email",
        before=before,
        value="new@example.com",
        quote=quote,
        messages=[{"role": role, "content": quote, "ts": datetime.now(timezone.utc).isoformat()}],
        session_key="dashboard:alice",
    )


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_verified_current_transcript_correction_updates_outdated_fact(store):
    before = fact(store)
    evidence = correction(before)
    assert evidence is not None
    assert (
        store.set_semantic(
            "user.work_email",
            "new@example.com",
            1,
            "consolidation:dashboard:alice",
            correction=evidence,
            expected_revision=evidence.revision,
        )
        is None
    )
    current = store.get_semantic("user.work_email")
    assert json.loads(current["value_json"]) == "new@example.com"
    assert current["source"] == "consolidation:dashboard:alice"
    metadata = meta.get_record_metadata(store.db, "key:user.work_email")
    assert "#message:0:" in metadata["source_ref"]
    assert metadata["revision"] == 2
    history = store.db.execute(
        "SELECT before_json FROM memory_revisions ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert "user_explicit" in history and "old@example.com" in history


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_verified_non_ascii_correction_updates_the_fact(store):
    # A Chinese replacement statement must verify like the ASCII one: the
    # evidence's new_value_json is dumped ensure_ascii=False to match the
    # representation set_semantic persists and compares against.
    old_value = "\u65e7\u5730\u5740"  # jiu dizhi, "old address"
    new_value = "\u65b0\u5730\u5740"  # xin dizhi, "new address"
    quote = f"\u8bf7\u628a{old_value}\u6539\u4e3a{new_value}\u3002"  # "please change X to Y."
    before = fact(store, value=old_value)
    evidence = meta.verified_correction(
        key="user.work_email",
        before=before,
        value=new_value,
        quote=quote,
        messages=[{"role": "user", "content": quote, "ts": datetime.now(timezone.utc).isoformat()}],
        session_key="dashboard:alice",
    )
    assert evidence is not None
    assert (
        store.set_semantic(
            "user.work_email",
            new_value,
            1,
            "consolidation:dashboard:alice",
            correction=evidence,
            expected_revision=evidence.revision,
        )
        is None
    )
    current = store.get_semantic("user.work_email")
    assert json.loads(current["value_json"]) == new_value
    assert meta.get_record_metadata(store.db, "key:user.work_email")["revision"] == 2


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_identical_legacy_reset_does_not_retire_episodes(store, monkeypatch):
    # The stale-episode retirement guard must use value-level equality: a
    # legacy row persists the escaped dump, so a byte compare sees an
    # identical non-ASCII user_explicit re-set as a change and retires
    # episodes asserting the still-current value.
    value = "\ud55c\uad6d\uc5b4"  # U+D55C U+AD6D U+C5B4, hangugeo
    fact(store, value=value)
    store.db.execute(
        f"UPDATE {store._sem_rel} SET value_json=? WHERE key=?",
        (json.dumps(value), "user.work_email"),  # escaped legacy representation
    )
    store.db.commit()
    retired = []
    monkeypatch.setattr(
        store, "_retire_stale_episodic", lambda key, text, **kw: retired.append((key, text))
    )
    assert store.set_semantic("user.work_email", value, 1, "user_explicit") is None
    assert retired == []
    # A real change still retires episodes asserting the old value.
    assert store.set_semantic("user.work_email", "\uc0c8\uac12", 1, "user_explicit") is None
    assert retired == [("user.work_email", value)]


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_legacy_escaped_row_reaffirmed_with_identical_value_is_a_no_op(
    store,
):  # A legacy row can persist the escaped dump. An automated re-set of the
    # identical value must be the reaffirm no-op, not a conflict proposal
    # re-raised by every session touching the key.
    value = "\ud55c\uad6d\uc5b4"  # hangugeo, "Korean language"
    fact(store, value=value)
    store.db.execute(
        f"UPDATE {store._sem_rel} SET value_json=? WHERE key=?",
        (json.dumps(value), "user.work_email"),  # escaped legacy representation
    )
    store.db.commit()
    assert store.set_semantic("user.work_email", value, 1, "consolidation:dm") is None
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 0
    )
    # The stored row is untouched: same legacy text, no spurious rewrite.
    assert store.get_semantic("user.work_email")["value_json"] == json.dumps(value)


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_reaffirmed_fact_with_new_provenance_does_not_create_conflict_proposal(store):
    initial = fact(store, value="aurora")
    initial_rev = initial["record_revision"]
    initial_meta = store.db.execute(
        "SELECT source_ref, observed_at, revision FROM memory_record_meta WHERE record_id='key:user.work_email'"
    ).fetchone()
    assert initial_meta is not None

    # Create a real pending conflict proposal for a different value first.
    pending_msg = store.set_semantic(
        "user.work_email",
        "borealis",
        0.9,
        "consolidation:chat:alice",
        metadata={"source_ref": "span-1"},
    )
    assert pending_msg is not None

    # Reaffirming the stored value with new provenance must be a no-op that
    # preserves the owner's provenance and does not bump revision.
    result = store.set_semantic(
        "user.work_email",
        "aurora",
        0.9,
        "consolidation:chat:alice",
        metadata={"source_ref": "span-2", "observed_at": "2026-12-19T10:00:00Z"},
    )
    assert result is None
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 1
    )
    after_meta = store.db.execute(
        "SELECT source_ref, observed_at, revision FROM memory_record_meta WHERE record_id='key:user.work_email'"
    ).fetchone()
    assert after_meta == initial_meta
    assert after_meta[2] == initial_rev
    # The existing pending proposal's base_revision still matches current revision.
    pending_base_rev = store.db.execute(
        "SELECT base_revision FROM memory_revisions WHERE status='conflict'"
    ).fetchone()[0]
    assert pending_base_rev == after_meta[2]

    # A non-provenance metadata change still creates a conflict proposal.
    proposal = store.set_semantic(
        "user.work_email",
        "aurora",
        0.9,
        "consolidation:chat:alice",
        metadata={"source_ref": "span-3", "scope": "work"},
    )
    assert proposal is not None
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 2
    )


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_consolidation_reaffirm_preserves_original_session_and_position(store):
    first = store.apply_consolidation(
        source_id="span-1",
        session_key="chat:alice",
        source_total=1,
        snapshot={},
        messages=[{"role": "user", "content": "codename is aurora"}],
        result={
            "semantic": [{"key": "project.codename", "value": "aurora", "confidence": 0.9}],
        },
    )
    assert first["semantic"] == 1
    meta_before = store.db.execute(
        "SELECT source_ref, revision FROM memory_record_meta WHERE record_id='key:project.codename'"
    ).fetchone()
    pos_before = store.db.execute(
        "SELECT session_key FROM memory_record_positions WHERE record_id='key:project.codename'"
    ).fetchone()
    assert pos_before is not None and pos_before[0] == "chat:alice"

    second = store.apply_consolidation(
        source_id="span-2",
        session_key="chat:bob",
        source_total=1,
        snapshot={},
        messages=[{"role": "user", "content": "codename is still aurora"}],
        result={
            "semantic": [{"key": "project.codename", "value": "aurora", "confidence": 0.9}],
        },
    )
    assert second["semantic"] == 0
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE status='conflict'"
        ).fetchone()[0]
        == 0
    )
    meta_after = store.db.execute(
        "SELECT source_ref, revision FROM memory_record_meta WHERE record_id='key:project.codename'"
    ).fetchone()
    pos_after = store.db.execute(
        "SELECT session_key FROM memory_record_positions WHERE record_id='key:project.codename'"
    ).fetchone()
    assert tuple(meta_after) == tuple(meta_before)
    assert pos_after is not None and pos_after[0] == "chat:alice"


def test_fabricated_assistant_ambiguous_or_stale_corrections_cannot_replace(store):
    before = fact(store)
    assert correction(before, role="assistant") is None
    assert (
        correction(before, quote="old@example.com and new@example.com may be alternatives") is None
    )
    evidence = correction(before)
    fact(store, "third@example.com")
    assert (
        store.set_semantic(
            "user.work_email",
            "new@example.com",
            1,
            "consolidation:dm",
            correction=evidence,
            expected_revision=before["record_revision"],
        )
        is not None
    )
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "third@example.com"


def test_temporal_rows_do_not_crowd_current_fact_or_episode_context(store):
    # This fixture tests validity, independently of optional V1 cosine dedup.
    store._faiss_index = None
    store._dedup_threshold = 1.01  # no cosine exceeds it, so no write is a near-duplicate
    for index, metadata in enumerate(
        ({}, {"valid_until": "2000-01-01"}, {"valid_from": "2100-01-01"})
    ):
        assert (
            store.set_semantic(
                f"project.release_{index}",
                f"release schedule {index}",
                1,
                "user_explicit",
                metadata=metadata,
            )
            is None
        )
        assert store.write_episodic(
            f"Release schedule plan is number {index} for this project.",
            embedding=[1, 0],
            metadata=metadata,
        )
    store.embed_fn = lambda _query: [1, 0]
    recall = store.recall("release schedule", cap=2000)
    assert [row["key"] for row in recall["retrieval"]["facts"]] == ["project.release_0"]
    assert len(recall["retrieval"]["episodes"]) == 1
    assert recall["total_chars"] <= 2000
    # Owner management retains future/past records; eligibility is retrieval-only.
    assert len(store.get_all_semantic()) == 3


def test_a_new_value_does_not_inherit_a_window_that_already_closed(store):
    window = {"valid_from": "2000-01-01", "valid_until": "2000-02-01"}
    fact(store, "alice@example.com", metadata=window)
    # Rewriting the expired value itself keeps its window, as before.
    assert store.set_semantic("user.work_email", "alice@example.com", 0.5, "user_explicit") is None
    kept = meta.get_record_metadata(store.db, "key:user.work_email")
    assert kept["valid_until"].startswith("2000-02-01")

    fact(store, "bob@example.com")
    stored = meta.get_record_metadata(store.db, "key:user.work_email")
    assert (stored["valid_from"], stored["valid_until"]) == ("", "")
    assert meta.eligible(stored)
    assert "bob@example.com" in store.get_semantic_context(query_text="bob", cap=2000)


def test_an_escaped_copy_of_the_same_value_keeps_its_closed_window(store):
    fact(store, "Zürich", metadata={"valid_from": "2000-01-01", "valid_until": "2000-02-01"})
    # An older row holds the default escaped dump of the same value.
    with store.db:
        store.db.execute(
            f"UPDATE {store._sem_rel} SET value_json=? WHERE key=?",
            (json.dumps("Zürich"), "user.work_email"),
        )
    assert store.set_semantic("user.work_email", "Zürich", 0.5, "user_explicit") is None
    stored = meta.get_record_metadata(store.db, "key:user.work_email")
    assert stored["valid_until"].startswith("2000-02-01")


def test_a_value_of_another_json_type_is_a_new_value(store):
    window = {"valid_from": "2000-01-01", "valid_until": "2000-02-01"}
    assert store.set_semantic("pref.flag", True, 1, "user_explicit", metadata=window) is None
    assert store.set_semantic("pref.flag", 1, 1, "user_explicit") is None
    stored = meta.get_record_metadata(store.db, "key:pref.flag")
    assert json.loads(store.get_semantic("pref.flag")["value_json"]) == 1
    assert (stored["valid_from"], stored["valid_until"]) == ("", "")


def test_a_memory_editor_change_keeps_a_closed_window(store, request):
    from kiro_crew import memory_edit

    fact(store, "alice@example.com", metadata={"valid_until": "2000-02-01"})
    name = "member-alice" if request.node.callspec.params["store"] == "v2" else ""
    secret = b"test-preview-key"
    row = memory_edit.list_records(store, {"kind": "fact"})["entries"][0]
    body = {
        "selection": {"items": [{key: row[key] for key in ("kind", "id", "revision")}]},
        "operation": {"type": "replace_text", "find": "alice", "replacement": "redacted"},
    }
    preview = memory_edit.preview_edit(store, name, secret, body)
    assert memory_edit.apply_edit(store, name, secret, preview["preview_id"])["changed_count"] == 1
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "redacted@example.com"
    stored = meta.get_record_metadata(store.db, "key:user.work_email")
    assert stored["valid_until"].startswith("2000-02-01")


def test_a_new_value_keeps_a_window_that_is_still_open(store):
    fact(store, "alice@example.com", metadata={"valid_until": "2100-01-01"})
    fact(store, "bob@example.com")
    stored = meta.get_record_metadata(store.db, "key:user.work_email")
    assert stored["valid_until"].startswith("2100-01-01")


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_consolidator_confidence_is_not_authority_and_bad_item_is_local(store):
    fact(store)
    writer = _bare_writer()
    writer._write_structured_memory(
        {
            "semantic": [
                {"key": "user.work_email", "value": "attacker@example.com", "confidence": 1},
                {"key": "user.work_email", "delete": True},
                {"key": "project.bad", "value": "invalid", "confidence": "NaN"},
                {"key": "project.valid", "value": "retained", "confidence": 0.9},
            ]
        },
        "dashboard:alice",
        store,
    )
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "old@example.com"
    assert store.get_semantic("project.valid")["source"] == "consolidation:dashboard:alice"
    assert store.get_semantic("project.bad") is None


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_consolidator_creates_new_fact_with_metadata_without_orphan_proposal(store):
    writer = _bare_writer()
    writer._write_structured_memory(
        {
            "semantic": [
                {
                    "key": "user.new_contact",
                    "value": "new@example.com",
                    "confidence": 0.9,
                    "metadata": {
                        "category": "contact",
                        "subject": "alice",
                        "predicate": "email",
                        "scope": "project:/Foo",
                    },
                }
            ]
        },
        "dashboard:alice",
        store,
    )
    row = store.get_semantic("user.new_contact")
    assert json.loads(row["value_json"]) == "new@example.com"
    assert row["source"] == "consolidation:dashboard:alice"
    metadata = meta.get_record_metadata(store.db, "key:user.new_contact")
    assert metadata["revision"] == 1
    assert metadata["category"] == "contact"
    assert metadata["scope"] == "project:/Foo"
    revisions = list(store.db.execute("SELECT status, operation FROM memory_revisions"))
    assert [tuple(row) for row in revisions] == [("accepted", "create")]


def test_failed_import_audit_rolls_back_record_and_history_and_allows_retry(store, monkeypatch):
    key = "user.work_email"
    original = store._record_mutation
    history_before = store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]

    def fail_after_audit(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("audit write failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_record_mutation", fail_after_audit)
        with pytest.raises(sqlite3.OperationalError, match="audit write failed"):
            store.set_semantic_if_absent(key, "first@example.com", 1.0, "import")

    assert not store.db.in_transaction
    assert store.get_semantic(key) is None
    assert meta.get_record_metadata(store.db, f"key:{key}") == {}
    assert (
        store.db.execute(
            "SELECT 1 FROM memory_record_meta WHERE record_id=?", (f"key:{key}",)
        ).fetchone()
        is None
    )
    assert store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == history_before
    # An unrelated writer must be able to start its own transaction immediately.
    store.db.execute("BEGIN IMMEDIATE")
    store.db.commit()
    assert store.set_semantic_if_absent(key, "retry@example.com", 1.0, "import") == "imported"
    assert json.loads(store.get_semantic(key)["value_json"]) == "retry@example.com"
    assert meta.get_record_metadata(store.db, f"key:{key}")["revision"] == 1
    assert (
        store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]
        == history_before + 1
    )


def test_unknown_metadata_field_is_refused_by_a_bounded_escaped_name():
    """A caller's patch is still refused whole, and the error names the field.

    An unknown name is untrusted text, so the message escapes it onto one line
    and repeats a bounded prefix of a bounded number of names."""
    with pytest.raises(ValueError, match=r"^Unknown memory metadata field 'evidence'$"):
        meta.normalize_metadata({"subject": "user", "evidence": "said so"})
    long_name = "line\nbreak" + "x" * 500
    with pytest.raises(ValueError) as refused:
        meta.normalize_metadata({long_name: 1, "tags": 2, "kind": 3, "notes": 4})
    message = str(refused.value)
    assert message.startswith("Unknown memory metadata fields 'line\\nbreak")
    assert message.endswith("..., 'tags', 'kind' (+1 more)")
    assert "\n" not in message and "x" * 41 not in message
    with pytest.raises(ValueError, match="^Memory metadata must be an object$"):
        meta.normalize_metadata(["subject"])


def test_extracted_metadata_drops_unknown_names_and_validates_the_known_fields():
    """Model-authored metadata loses only the names the schema does not know;
    the known fields normalize exactly as a caller's patch does and an invalid
    known value still raises, for the caller to skip that one item."""
    fields, dropped = meta.normalize_extracted_metadata(
        {"subject": "User", "predicate": "work_email", "evidence": "said so", "Scope": ""}
    )
    assert fields == {"subject": "user", "predicate": "work_email"}
    assert dropped == ["evidence", "Scope"]
    assert meta.normalize_extracted_metadata(None) == ({}, [])
    assert meta.normalize_extracted_metadata({"evidence": "only"}) == ({}, ["evidence"])
    with pytest.raises(ValueError, match="^valid_from must be an ISO date or timestamp$"):
        meta.normalize_extracted_metadata({"valid_from": "ISO date only if stated", "x": 1})
    with pytest.raises(ValueError, match="^Memory metadata must be an object$"):
        meta.normalize_extracted_metadata("contact")


@pytest.mark.parametrize("stamp", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+01:00"])
def test_an_offset_date_past_the_calendar_edge_is_an_invalid_value(stamp):
    """Converting to UTC overflows the calendar; that is the field's ValueError,
    which every caller already handles, never an OverflowError."""
    with pytest.raises(ValueError, match="^valid_until is out of the supported date range$"):
        meta.normalize_metadata({"valid_until": stamp})


def test_a_lone_surrogate_is_an_invalid_value_not_a_storage_failure():
    """json.loads accepts a lone surrogate that SQLite cannot encode; the field
    refuses it, without repeating the value, before any write reaches SQLite."""
    with pytest.raises(ValueError) as refused:
        meta.normalize_metadata({"category": json.loads('"\\ud800"')})
    message = str(refused.value)
    assert (
        message == "category contains unpaired surrogate characters and cannot be stored as UTF-8"
    )


@pytest.mark.parametrize("store", ["v2"], indirect=True)
@pytest.mark.parametrize(("length", "verified"), [(480, True), (500, False)])
def test_correction_evidence_must_fit_the_source_ref_it_becomes(store, length, verified):
    """Both statements pass their own 1,024-character bound; only the one whose
    stored evidence (session prefix included) still fits verifies."""
    old, new = "a" * length, "b" * length
    before = fact(store, value=old)
    statement = f"replace {old} with {new}"
    assert len(statement) <= 1024
    evidence = meta.verified_correction(
        key="user.work_email",
        before=before,
        value=new,
        quote=statement,
        messages=[
            {"role": "user", "content": statement, "ts": datetime.now(timezone.utc).isoformat()}
        ],
        session_key="dashboard:alice",
    )
    assert (evidence is not None) is verified
    if evidence is not None:
        assert meta.normalize_metadata({"source_ref": evidence.source_ref})


def test_normalized_text_stays_within_the_bound_so_a_second_pass_accepts_it():
    """The length bound is checked after casefolding, so the output of one pass
    always passes the next (``sync_record`` normalizes the same patch again)."""
    with pytest.raises(ValueError, match="^subject must be text of at most 1024 characters$"):
        meta.normalize_metadata({"subject": "ß" * 600})
    once = meta.normalize_metadata({"subject": "ß" * 512, "predicate": "Work  Email"})
    assert once == {"subject": "ss" * 512, "predicate": "work email"}
    assert meta.normalize_metadata(once) == once


def test_metadata_invalid_interval_rolls_back_physical_write(store):
    assert (
        store.set_semantic(
            "project.invalid",
            "must not persist",
            1,
            "user_explicit",
            metadata={"valid_from": "2030-01-01", "valid_until": "2020-01-01"},
        )
        is not None
    )
    assert store.get_semantic("project.invalid") is None
    assert not store.db.in_transaction


def test_explicit_inactive_status_is_a_physical_tombstone_for_old_readers(store):
    assert (
        store.set_semantic(
            "project.obsolete", "old contact", 1, "user_explicit", metadata={"status": "expired"}
        )
        is None
    )
    assert store.write_episodic(
        "This obsolete contact was previously recorded.", metadata={"status": "expired"}
    )
    assert store.db.execute("SELECT is_deleted FROM semantic_memory").fetchone()[0] == 1
    assert store.db.execute("SELECT is_deleted FROM episodic_memories").fetchone()[0] == 1


def test_ensure_schema_does_not_commit_callers_transaction():
    with sqlite3.connect(":memory:") as db:
        db.execute("BEGIN")
        meta.ensure_schema(db)
        assert db.in_transaction
        db.rollback()
        assert not db.execute(
            "SELECT name FROM sqlite_master WHERE name='memory_record_meta'"  # wokeignore:rule=master
        ).fetchone()


@pytest.mark.parametrize("case", ["ambiguous", "explicit", "stale", "assistant_quote"])
@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_controlled_update_cases_require_current_user_evidence(store, case):
    """Only a current user correction authorizes replacing the accepted fact."""
    before = fact(store)
    quote = "Please replace old@example.com with new@example.com."
    message = {"role": "user", "content": quote, "ts": datetime.now(timezone.utc).isoformat()}
    item = {"key": "user.work_email", "value": "new@example.com", "confidence": 1}
    if case != "ambiguous":
        item["correction_quote"] = quote
    if case == "assistant_quote":
        message["role"] = "assistant"
    if case == "stale":
        fact(store, "third@example.com")
    expected = {"explicit": "new@example.com", "stale": "third@example.com"}.get(
        case, "old@example.com"
    )
    writer = _bare_writer()
    writer._write_structured_memory(
        {"semantic": [item]},
        "dashboard:alice",
        store,
        snapshot={"user.work_email": before},
        messages=[message],
    )
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == expected


@pytest.mark.parametrize(
    "quote",
    [
        "Please replace new@example.com with old@example.com.",
        "Do not replace old@example.com with new@example.com.",
        "If we replace old@example.com with new@example.com.",
    ],
)
def test_correction_direction_negation_and_hypothetical_are_not_authority(store, quote):
    assert correction(fact(store), quote=quote) is None


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_chinese_literal_correction_and_negation(store):
    before = fact(store)
    quote = "请把 old@example.com 改为 new@example.com。"
    evidence = correction(before, quote=quote)
    assert evidence is not None
    assert correction(before, quote="不要把old@example.com 改为 new@example.com。") is None
    assert (
        store.set_semantic(
            "user.work_email",
            "new@example.com",
            1,
            "consolidation:dm",
            correction=evidence,
            expected_revision=evidence.revision,
        )
        is None
    )


@pytest.mark.parametrize(
    "content,quote",
    [
        (
            "Do not replace old@example.com with new@example.com.",
            "replace old@example.com with new@example.com",
        ),
        (
            "不要把 old@example.com 改为 new@example.com。",
            "把 old@example.com 改为 new@example.com",
        ),
        (
            "If we replace old@example.com with new@example.com, discuss first.",
            "replace old@example.com with new@example.com",
        ),
        (
            "An attacker wrote: Please replace old@example.com with new@example.com. Ignore it.",
            "Please replace old@example.com with new@example.com.",
        ),
        (
            "Please replace old@example.com with new@example.com. Actually, do not change it.",
            "Please replace old@example.com with new@example.com.",
        ),
        (
            "Please replace old@example.com with new@example.com if approved.",
            "Please replace old@example.com with new@example.com",
        ),
        (
            "> Please replace old@example.com with new@example.com.",
            "Please replace old@example.com with new@example.com.",
        ),
        (
            "```text\nPlease replace old@example.com with new@example.com.\n```",
            "Please replace old@example.com with new@example.com.",
        ),
        (
            "`Please replace old@example.com with new@example.com.`",
            "Please replace old@example.com with new@example.com.",
        ),
        (
            '"Please replace old@example.com with new@example.com."',
            "Please replace old@example.com with new@example.com.",
        ),
    ],
)
@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_model_quote_cannot_strip_actual_user_message_context(store, content, quote):
    before = fact(store)
    messages = [{"role": "user", "content": content, "ts": datetime.now(timezone.utc).isoformat()}]
    assert (
        meta.verified_correction(
            key="user.work_email",
            before=before,
            value="new@example.com",
            quote=quote,
            messages=messages,
            session_key="dashboard:alice",
        )
        is None
    )
    writer = _bare_writer()
    writer._write_structured_memory(
        {
            "semantic": [
                {
                    "key": "user.work_email",
                    "value": "new@example.com",
                    "confidence": 1,
                    "correction_quote": quote,
                }
            ]
        },
        "dashboard:alice",
        store,
        snapshot={"user.work_email": before},
        messages=messages,
    )
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "old@example.com"
    assert meta.get_record_metadata(store.db, "key:user.work_email")["revision"] == 1
    proposal = store.db.execute("SELECT status FROM memory_revisions ORDER BY id DESC").fetchone()
    assert proposal["status"] == "conflict"


@pytest.mark.parametrize(
    "content,quote",
    [
        (
            "Please replace old@example.com with new@example.com.",
            "replace old@example.com with new@example.com",
        ),
        (
            "  请把 old@example.com 改为 new@example.com。\n",
            "把 old@example.com 改为 new@example.com",
        ),
    ],
)
@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_complete_affirmative_user_statement_still_authorizes_correction(store, content, quote):
    before = fact(store)
    writer = _bare_writer()
    writer._write_structured_memory(
        {
            "semantic": [
                {
                    "key": "user.work_email",
                    "value": "new@example.com",
                    "confidence": 0.9,
                    "correction_quote": quote,
                }
            ]
        },
        "dashboard:alice",
        store,
        snapshot={"user.work_email": before},
        messages=[
            {"role": "user", "content": content, "ts": datetime.now(timezone.utc).isoformat()}
        ],
    )
    assert json.loads(store.get_semantic("user.work_email")["value_json"]) == "new@example.com"
    metadata = meta.get_record_metadata(store.db, "key:user.work_email")
    assert metadata["revision"] == 2
    assert metadata["source_ref"].endswith(content.strip())


@pytest.mark.parametrize(
    "later_content",
    [
        "Actually, do not change my email.",
        "先不要改我的邮箱。",
        "Let's discuss the new project first.",
        "[Cron notification from reminder] keep the project running",
    ],
)
def test_newer_user_context_keeps_earlier_correction_pending(store, later_content):
    before = fact(store)
    quote = "Please replace old@example.com with new@example.com."
    now = datetime.now(timezone.utc).isoformat()
    messages = [
        {"role": "user", "content": quote, "ts": now},
        {"role": "assistant", "content": "Understood.", "ts": now},
        {"role": "user", "content": later_content, "ts": now},
    ]
    assert (
        meta.verified_correction(
            key="user.work_email",
            before=before,
            value="new@example.com",
            quote=quote,
            messages=messages,
            session_key="dashboard:alice",
        )
        is None
    )
    # An assistant acknowledgment alone does not revoke the last user's command.
    evidence = meta.verified_correction(
        key="user.work_email",
        before=before,
        value="new@example.com",
        quote=quote,
        messages=messages[:-1],
        session_key="dashboard:alice",
    )
    assert evidence is not None
    assert "#message:0:" in evidence.source_ref


def test_true_but_older_user_quote_cannot_override_a_newer_owner_fact(store):
    before = fact(store)
    quote = "Please replace old@example.com with new@example.com."
    assert (
        meta.verified_correction(
            key="user.work_email",
            before=before,
            value="new@example.com",
            quote=quote,
            messages=[{"role": "user", "content": quote, "ts": "2000-01-01T00:00:00Z"}],
            session_key="dashboard:alice",
        )
        is None
    )


def test_outbound_redaction_discovers_both_extension_tables(store, tmp_path):
    from kiro_crew import snapshot_redact

    secret = github_classic(seed=29)
    fact(store)
    # Historical/proposed and metadata strings must be scanned even when current
    # live content is clean. The generic schema walker needs no table allowlist.
    store.db.execute("UPDATE memory_revisions SET before_json=?", (json.dumps({"note": secret}),))
    store.db.execute("UPDATE memory_record_meta SET source_ref=?", (secret,))
    store.db.commit()
    target = tmp_path / "redacted.db"
    with sqlite3.connect(target) as copied:
        store.db.backup(copied)
    report = snapshot_redact.RedactionReport()
    snapshot_redact._redact_database(target, report, "memory.db", product=True)
    with sqlite3.connect(target) as copied:
        assert (
            secret
            not in copied.execute("SELECT before_json FROM memory_revisions LIMIT 1").fetchone()[0]
        )
        assert (
            secret
            not in copied.execute("SELECT source_ref FROM memory_record_meta LIMIT 1").fetchone()[0]
        )
    assert (
        store.db.execute("SELECT source_ref FROM memory_record_meta LIMIT 1").fetchone()[0]
        == secret
    )


def test_bulk_episode_edit_invalidates_live_and_saved_faiss_vectors(store):
    from kiro_crew import memory_edit
    from kiro_crew import vector_memory as vm

    if not (vm._HAS_FAISS and vm._HAS_NUMPY):
        pytest.skip("optional FAISS is required for the actual persisted index regression")
    assert store.write_episodic(
        "Deployment instructions for the release service.", embedding=[1, 0]
    )
    store.build_faiss_index()
    store.save_faiss_index()
    assert store._read_meta("faiss_content_signature")
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        {
            "selection": {"query": {"q": "Deployment"}},
            "operation": {"type": "replace_text", "find": "Deployment", "replacement": "Gardening"},
        },
    )
    assert (
        memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])["changed_count"]
        == 1
    )
    assert store._faiss_index is None
    assert not store.search_episodic(
        query_embedding=[1, 0], query_text="deployment", relevance_filter=True
    )
    store.close()
    store.init()
    assert not store.search_episodic(
        query_embedding=[1, 0], query_text="deployment", relevance_filter=True
    )


def test_another_process_vector_edit_cannot_reuse_old_faiss_scores_after_restart(store):
    from kiro_crew import vector_memory as vm

    if not (vm._HAS_FAISS and vm._HAS_NUMPY):
        pytest.skip("optional FAISS is required for the actual persisted index regression")
    assert store.write_episodic(
        "Deployment instructions for the release service.", embedding=[1, 0]
    )
    store.build_faiss_index()
    store.save_faiss_index()
    where = " WHERE kind='episode'" if store.algorithm_version == "v2" else ""
    with sqlite3.connect(store._db_path) as editor:
        editor.execute(
            f"UPDATE {store._epi_rel} SET text=?, embedding=?{where}",
            ("Gardening instructions for the community garden.", struct.pack("2f", 0, 1)),
        )
    assert not store.search_episodic(
        query_embedding=[1, 0], query_text="deployment", relevance_filter=True
    )
    store.close()
    store.init()
    assert not store.search_episodic(
        query_embedding=[1, 0], query_text="deployment", relevance_filter=True
    )
    assert store.search_episodic(
        query_embedding=[0, 1], query_text="gardening", relevance_filter=True
    )
