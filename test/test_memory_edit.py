"""Real SQLite previews reject concurrent updates and never widen a store."""

from __future__ import annotations

import json
import threading
from unittest import mock

import pytest

from kiro_crew import (
    memory_edit,
    memory_record_meaning,
    memory_record_metadata,
    memory_schema,
    memory_stores,
)
from kiro_crew.config import loader
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database


@pytest.fixture(params=["v1", "v2"])
def store(tmp_path, monkeypatch, request):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    if request.param == "v2":
        name = "member-alice"
        record = {"memory_version": 2, "owner_member": "alice", "owner_member_id": "alice"}
        directory = tmp_path / "memory_stores" / name
        directory.mkdir(parents=True)
        create_member_database(directory / "memory.db", member_id="alice", store_id=name)
        (tmp_path / "config.json").write_text(
            json.dumps(
                {
                    "memory_stores": {"default": {}, name: record},
                    "agents": {"alice": {"memory_store": name, "member_id": "alice"}},
                }
            ),
            encoding="utf-8",
        )
    else:
        directory = tmp_path
    loader._invalidate_config_cache()
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None)
    if request.param == "v2":
        instance = open_member_database(directory / "memory.db", member_id="alice", store_id=name)
    else:
        instance = VectorMemoryStore(db_path=directory / "memory.db")
        instance.init()
    try:
        yield instance
    finally:
        instance.close()
        loader._invalidate_config_cache()


def seed(store, count=65):
    for index in range(count):
        assert (
            store.set_semantic(
                f"user.email{index:03}",
                {"address": f"person{index}@old.example", "note": "contact preference"},
                1.0,
                "user_explicit",
            )
            is None
        )
    assert store.set_semantic("user.language", "Chinese", 1.0, "user_explicit") is None


def body(**kwargs):
    return {
        "selection": {"query": {"q": "email"}},
        "operation": {
            "type": "replace_text",
            "find": "@old.example",
            "replacement": "@new.example",
        },
        **kwargs,
    }


def test_paged_literal_search_and_atomic_batch(store):
    seed(store)
    assert (
        store.set_semantic(
            "user.mailpolicy", "Email policy: archive 邮件 after thirty days.", 1.0, "user_explicit"
        )
        is None
    )
    first = memory_edit.list_records(store, {"q": "email"}, limit=50)
    second = memory_edit.list_records(store, {"q": "email"}, offset=50)
    assert first["total"] == 66 and first["has_more"]
    assert len(second["entries"]) == 16 and not second["has_more"]
    assert {r["id"] for r in first["entries"]}.isdisjoint(r["id"] for r in second["entries"])
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    assert preview["matched_count"] == 66 and preview["changed_count"] == 65
    assert len(preview["entries"]) == 25 and preview["preview_has_more"]
    assert preview["preview_offset"] == 0 and preview["preview_limit"] == 25
    with mock.patch.object(
        store, "embed_fn", side_effect=AssertionError("owner editing must not embed")
    ):
        result = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert result["changed_count"] == 65
    assert memory_edit.list_records(store, {"q": "@new.example"})["total"] == 65
    assert json.loads(store.get_semantic("user.language")["value_json"]) == "Chinese"


@pytest.mark.parametrize(
    "value, query",
    [
        (r"Projects live in C:\Users\rohan\src", r"C:\Users\rohan\src"),
        ('Greets people with "good morning"', '"good morning"'),
        ({"rule": r"Build under D:\work", "category": "knowledge"}, r"D:\work"),
    ],
)
def test_literal_search_matches_stored_text_with_backslashes_and_quotes(store, value, query):
    assert store.set_semantic("user.note", value, 1.0, "user_explicit") is None
    listed = memory_edit.list_records(store, {"q": query})
    assert listed["total"] == 1, (value, query, listed["total"])


def test_literal_search_lists_a_deeply_nested_value(store):
    value: object = "deep note"
    for _ in range(600):
        value = [value]
    assert store.set_semantic("user.deep", value, 1.0, "user_explicit") is None
    listed = memory_edit.list_records(store, {"q": "deep note"})
    assert listed["total"] == 1


def test_every_preview_page_reuses_the_signed_operation_and_original_expiry(store, monkeypatch):
    seed(store)
    monkeypatch.setattr(memory_edit.time, "time", lambda: 1000)
    first = memory_edit.preview_edit(store, "chosen", b"secret", body())
    monkeypatch.setattr(memory_edit.time, "time", lambda: 1200)
    second = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        {"preview_id": first["preview_id"], "offset": 25},
    )
    third = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        {"preview_id": first["preview_id"], "offset": 50},
    )
    assert second["preview_id"] == third["preview_id"] == first["preview_id"]
    assert second["expires_at"] == third["expires_at"] == first["expires_at"]
    assert (second["preview_offset"], third["preview_offset"]) == (25, 50)
    assert (len(second["entries"]), len(third["entries"])) == (25, 15)
    assert second["preview_has_more"] and not third["preview_has_more"]
    pages = [first["entries"], second["entries"], third["entries"]]
    identities = [{entry["before"]["id"] for entry in page} for page in pages]
    assert len(set().union(*identities)) == 65
    assert all(
        identities[left].isdisjoint(identities[right]) for left, right in ((0, 1), (0, 2), (1, 2))
    )
    result = memory_edit.apply_edit(store, "chosen", b"secret", first["preview_id"])
    assert result["changed_count"] == 65


@pytest.mark.parametrize("offset", [True, False, -25, 1, 25, 10000, 10**100, "25", None])
def test_preview_page_rejects_noncanonical_or_unbounded_offsets(store, offset):
    seed(store, 1)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            {"preview_id": preview["preview_id"], "offset": offset},
        )
    assert error.value.status == 400
    assert error.value.code == "invalid_memory_preview_offset"


def test_preview_page_refuses_stale_records_and_never_extends_expiry(store, monkeypatch):
    seed(store, 30)
    monkeypatch.setattr(memory_edit.time, "time", lambda: 1000)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    store.set_semantic("user.email000", "changed elsewhere", 1.0, "user_explicit")
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            {"preview_id": preview["preview_id"], "offset": 25},
        )
    assert error.value.status == 409
    assert error.value.code == "stale_memory_preview"
    monkeypatch.setattr(memory_edit.time, "time", lambda: 1000 + memory_edit.PREVIEW_TTL + 1)
    with pytest.raises(memory_edit.MemoryEditError) as expired:
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            {"preview_id": preview["preview_id"], "offset": 25},
        )
    assert expired.value.code == "expired_memory_preview"


def test_preview_page_rejects_unsigned_selection_or_operation_overrides(store):
    seed(store, 30)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            {
                "preview_id": preview["preview_id"],
                "offset": 25,
                "operation": {"type": "forget"},
            },
        )
    assert error.value.status == 400
    assert memory_edit.list_records(store, {"q": "@old.example"})["total"] == 30


@pytest.mark.parametrize("change", ["update", "new_match", "delete", "aba"])
def test_stale_preview_rejects_entire_batch(store, change):
    seed(store, 3)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    if change == "update":
        store.set_semantic("user.email000", "changed@elsewhere.example", 1.0, "user_explicit")
    elif change == "new_match":
        store.set_semantic("user.emailnew", "new@old.example", 1.0, "user_explicit")
    elif change == "delete":
        store.delete_semantic("user.email000", source="user_explicit")
    else:
        original = json.loads(store.get_semantic("user.email000")["value_json"])
        store.set_semantic("user.email000", "other", 1.0, "user_explicit")
        store.set_semantic("user.email000", original, 1.0, "user_explicit")
    with pytest.raises(memory_edit.MemoryEditError, match="changed") as error:
        memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert error.value.status == 409
    assert "@old.example" in store.get_semantic("user.email001")["value_json"]
    assert memory_edit.list_records(store, {"q": "@new.example"})["total"] == 0


def test_explicit_cross_page_exclusions_and_single_correct(store):
    seed(store)
    entries = memory_edit.list_records(store, {"q": "email"}, limit=100)["entries"]
    excluded = [{"kind": entries[0]["kind"], "id": entries[0]["id"]}]
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(selection={"query": {"q": "email"}, "exclude": excluded}),
    )
    assert preview["changed_count"] == 64
    memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert "old.example" in store.get_semantic(entries[0]["id"])["value_json"]
    selected = memory_edit.list_records(store, {"q": "email064"})["entries"][0]
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: selected[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": "individual@example.org"},
        ),
    )
    memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert json.loads(store.get_semantic(selected["id"])["value_json"]) == "individual@example.org"


@pytest.mark.parametrize(
    "before,after",
    [
        ({"enabled": 1, "disabled": 0}, {"enabled": True, "disabled": False}),
        ({"enabled": True}, {"enabled": 1}),
        ({"flags": [{"enabled": 1}, 0]}, {"flags": [{"enabled": True}, False]}),
    ],
)
def test_owner_correction_preserves_json_boolean_and_number_types(store, before, after):
    assert store.set_semantic("project.flags", before, 1.0, "user_explicit") is None
    row = memory_edit.list_records(store, {})["entries"][0]
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: row[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": after},
        ),
    )
    assert preview["changed_count"] == 1
    result = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert result["changed_count"] == 1
    # Serialized equality detects types that Python's value equality erases.
    stored = json.loads(store.get_semantic("project.flags")["value_json"])
    assert json.dumps(stored, sort_keys=True) == json.dumps(after, sort_keys=True)
    assert memory_edit.list_records(store, {})["entries"][0]["revision"] != row["revision"]


def test_reordered_json_object_is_still_an_unchanged_correction(store):
    assert (
        store.set_semantic("project.flags", {"enabled": True, "count": 1}, 1.0, "user_explicit")
        is None
    )
    row = memory_edit.list_records(store, {})["entries"][0]
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: row[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": {"count": 1, "enabled": True}},
        ),
    )
    assert preview["changed_count"] == 0


@pytest.mark.parametrize("failure", ["scope", "tampered", "expired"])
def test_preview_cannot_cross_scope_or_be_rewritten(store, monkeypatch, failure):
    seed(store, 1)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    token = preview["preview_id"]
    scope = "other" if failure == "scope" else "chosen"
    if failure == "tampered":
        token = "X" + token[1:]
    if failure == "expired":
        monkeypatch.setattr(memory_edit.time, "time", lambda: 99999999999)
    with pytest.raises(memory_edit.MemoryEditError):
        memory_edit.apply_edit(store, scope, b"secret", token)
    assert "@old.example" in store.get_semantic("user.email000")["value_json"]


def test_transaction_rolls_back_prior_rows_on_failure(store, monkeypatch):
    seed(store, 3)
    preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
    original = memory_edit._write
    calls = 0

    def failing_write(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("disk failed")
        original(*args)

    monkeypatch.setattr(memory_edit, "_write", failing_write)
    with pytest.raises(RuntimeError, match="disk failed"):
        memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert memory_edit.list_records(store, {"q": "@old.example"})["total"] == 3
    assert not store.db.in_transaction


def test_replace_edits_values_not_scope_or_object_keys(store):
    value = {
        "rule": "Send email to old@example.org",
        "category": "knowledge",
        "repo_scope": "old@example.org",
    }
    assert store.set_semantic("lesson.email", value, 1.0, "user_explicit") is None
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(operation={"type": "replace_text", "find": "old", "replacement": "new"}),
    )
    memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    updated = json.loads(store.get_semantic("lesson.email")["value_json"])
    assert updated["rule"] == "Send email to new@example.org"
    assert updated["repo_scope"] == "old@example.org"


def test_forget_episode_and_semantic_is_reversible_history(store):
    seed(store, 1)
    episode = store.write_episodic(
        "Discussed the email old@example.org and agreed on future replies.",
        conversation_id="test-conversation",
        tags=["email"],
    )
    assert episode
    preview = memory_edit.preview_edit(
        store, "chosen", b"secret", body(operation={"type": "forget"})
    )
    assert preview["changed_count"] == 2
    memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert memory_edit.list_records(store, {"q": "email"})["total"] == 0
    assert (
        store.db.execute(
            "SELECT count(*) FROM memory_events WHERE event_type = 'delete'"
        ).fetchone()[0]
        >= 2
    )
    assert store.db.execute("SELECT count(*) FROM memory_revisions").fetchone()[0] >= 2
    # The events log spells the same drop "delete"; the revision history says "forget".
    assert (
        store.db.execute(
            "SELECT count(*) FROM memory_revisions WHERE operation = 'forget'"
        ).fetchone()[0]
        >= 2
    )


def test_retry_of_acknowledgement_lost_apply_is_idempotent(store):
    seed(store, 1)
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(operation={"type": "replace_text", "find": "old", "replacement": "oldold"}),
    )
    first = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    second = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert first == second == {"ok": True, "changed_count": 1}
    assert "oldoldold" not in store.get_semantic("user.email000")["value_json"]


def test_refresh_exact_identity_retains_changed_record_and_reports_missing(store):
    seed(store, 2)
    old = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    store.set_semantic(old["id"], "new@elsewhere.example", 1.0, "user_explicit")
    store.delete_semantic("user.email001", "user_explicit")
    result = memory_edit.refresh_records(
        store, [{"kind": "fact", "id": "user.email000"}, {"kind": "fact", "id": "user.email001"}]
    )
    assert result["entries"][0]["revision"] != old["revision"]
    assert result["missing"] == [{"kind": "fact", "id": "user.email001"}]
    wrong_kind = memory_edit.refresh_records(store, [{"kind": "directive", "id": "user.email000"}])
    assert wrong_kind["entries"] == []


@pytest.mark.parametrize("cap", ["MAX_BATCH_ROWS", "MAX_BATCH_BYTES"])
def test_query_refresh_enforces_the_same_selection_caps_without_writes(store, monkeypatch, cap):
    seed(store, 3)
    before = store.db.total_changes
    monkeypatch.setattr(memory_edit, cap, 1)
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.refresh_records(store, selection={"query": {"q": "email"}})
    assert error.value.status == 413
    assert error.value.code == "memory_selection_too_large"
    assert store.db.total_changes == before


@pytest.mark.parametrize(
    "selection",
    [
        {"query": {}, "exclude": [{"kind": "fact", "id": "user.contact"}] * 501},
        {"query": {"kind": "invalid"}},
        {"query": {"topic": "email"}},
        {"query": {}, "items": []},
    ],
)
def test_query_refresh_rejects_invalid_or_unbounded_selection(store, selection):
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.refresh_records(store, selection=selection)
    assert error.value.status == 400


def test_owner_correction_preserves_each_lineages_conflict_evidence(store):
    seed(store, 1)
    private_policy = store.algorithm_version == "v2"
    before = dict(store.get_semantic("user.email000"))
    other_record = dict(store.get_semantic("user.language"))
    assert (
        store.set_semantic("user.email000", "proposed@elsewhere.example", 0.9, "consolidation")
        is not None
    )
    assert dict(store.get_semantic("user.email000")) == before
    record = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    assert record["metadata"]["pending_conflicts"] == int(private_policy)
    history = memory_edit.record_history(store, {"kind": "fact", "id": record["id"]})
    proposals = [row for row in history["entries"] if row["status"] == "conflict"]
    assert len(proposals) == int(private_policy)
    if private_policy:
        assert "proposed@elsewhere.example" in proposals[0]["after_json"]
        assert proposals[0]["base_revision"] == history["current_revision"]
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: record[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": "proposed@elsewhere.example"},
        ),
    )
    assert preview["changed_count"] == 1
    assert preview["entries"][0]["operation"] == "correct"
    applied = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert applied["changed_count"] == 1
    current = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    assert current["metadata"]["pending_conflicts"] == 0
    assert current["metadata"]["revision"] == record["metadata"]["revision"] + 1
    assert json.loads(current["value_json"]) == "proposed@elsewhere.example"
    assert current["source"] == "user_explicit"
    assert dict(store.get_semantic("user.language")) == other_record
    history = memory_edit.record_history(store, {"kind": "fact", "id": record["id"]})
    assert history["entries"][0]["operation"] == "correct"
    assert {row["id"] for row in proposals} <= {row["id"] for row in history["entries"]}
    assert sum(row["status"] == "conflict" for row in history["entries"]) == int(private_policy)


def test_keep_current_value_resolves_only_pending_proposals_without_mutating_content(store):
    seed(store, 1)
    private_policy = store.algorithm_version == "v2"
    assert (
        store.set_semantic("user.email000", "wrong@elsewhere.example", 0.9, "consolidation")
        is not None
    )
    before = dict(store.get_semantic("user.email000"))
    record = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    history_before = memory_edit.record_history(store, {"kind": "fact", "id": record["id"]})
    assert record["metadata"]["pending_conflicts"] == int(private_policy)
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: record[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": json.loads(record["value_json"])},
        ),
    )
    assert preview["changed_count"] == int(private_policy)
    if private_policy:
        assert preview["entries"][0]["operation"] == "resolve"
        assert preview["entries"][0]["before"] == preview["entries"][0]["after"]
    else:
        # V1 rejected the automated write without creating a proposal to review.
        assert preview["entries"] == []
    applied = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert applied["changed_count"] == int(private_policy)
    assert applied == memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert dict(store.get_semantic("user.email000")) == before
    current = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    assert current["metadata"]["pending_conflicts"] == 0
    assert current["metadata"]["revision"] == record["metadata"]["revision"] + int(private_policy)
    events = store.db.execute(
        "SELECT count(*) FROM memory_events WHERE event_type = 'resolve'"
    ).fetchone()[0]
    assert events == int(private_policy)
    history = memory_edit.record_history(store, {"kind": "fact", "id": record["id"]})
    if private_policy:
        assert history["entries"][0]["operation"] == "resolve"
        assert any(row["status"] == "conflict" for row in history["entries"])
    else:
        assert history == history_before


def test_only_a_new_proposal_invalidates_keep_current_preview(store):
    seed(store, 1)
    private_policy = store.algorithm_version == "v2"
    before = dict(store.get_semantic("user.email000"))
    assert (
        store.set_semantic("user.email000", "wrong@elsewhere.example", 0.9, "consolidation")
        is not None
    )
    record = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    assert record["metadata"]["pending_conflicts"] == int(private_policy)
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: record[key] for key in ("kind", "id", "revision")}]},
            operation={"type": "set", "value": json.loads(record["value_json"])},
        ),
    )
    assert (
        store.set_semantic("user.email000", "another@elsewhere.example", 0.9, "consolidation")
        is not None
    )
    if private_policy:
        with pytest.raises(memory_edit.MemoryEditError) as error:
            memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
        assert error.value.status == 409
    else:
        # Another rejected V1 write changes neither the row nor the preview.
        applied = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
        assert applied == {"ok": True, "changed_count": 0}
        assert applied == memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    current = memory_edit.list_records(store, {"q": "email000"})["entries"][0]
    assert current["metadata"]["pending_conflicts"] == 2 * int(private_policy)
    assert current["metadata"]["revision"] == record["metadata"]["revision"]
    assert dict(store.get_semantic("user.email000")) == before


@pytest.mark.parametrize(
    "selection",
    [
        {"query": {"kind": []}},
        {"items": [{"kind": {}, "id": "x", "revision": "a" * 64}]},
        {"query": {}, "exclude": "bad"},
    ],
)
def test_malformed_selection_is_an_explicit_client_error(store, selection):
    with pytest.raises(memory_edit.MemoryEditError) as error:
        memory_edit.preview_edit(store, "chosen", b"secret", body(selection=selection))
    assert error.value.status == 400


def test_owner_records_keep_episode_source_and_copy_provenance(store, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from kiro_crew import memory_schema, vector_memory

    created_at = datetime(2026, 3, 4, 5, 6, tzinfo=timezone.utc)
    edited_at = created_at + timedelta(seconds=1)

    # An edit samples a fresh clock value; wall-clock ticks need not be unique.
    class EditDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return edited_at if tz is None else edited_at.astimezone(tz)

    monkeypatch.setattr(vector_memory, "_now_iso", lambda: created_at.isoformat())
    monkeypatch.setattr(memory_edit, "datetime", EditDatetime)

    assert store.write_episodic(
        "We discussed emails and remembered the copied source correctly.",
        source="user_seed",
        facets=memory_schema.MemoryFacets(derived_from="default:episode:original"),
    )
    row = memory_edit.list_records(store, {"kind": "episode"})["entries"][0]
    if store.algorithm_version == "v2":
        assert row["source"] == "user_seed"
        assert row["derived_from"] == "default:episode:original"
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(
            selection={"items": [{key: row[key] for key in ("kind", "id", "revision")}]},
            operation={
                "type": "set",
                "text": "We corrected the email discussion and kept its original source.",
            },
        ),
    )
    memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    updated = memory_edit.list_records(store, {"kind": "episode"})["entries"][0]
    assert datetime.fromisoformat(row["updated_at"]) == created_at
    assert datetime.fromisoformat(updated["updated_at"]) == edited_at
    assert updated["updated_at"] != row["updated_at"]
    assert updated["id"] == row["id"]
    assert updated["text"] == "We corrected the email discussion and kept its original source."
    assert updated["derived_from"] == row["derived_from"]


def test_legacy_string_lesson_cannot_gain_scope_through_content_conversion(store):
    original = "Run the project checks before submitting changes."
    assert store.set_semantic("lesson.project_checks", original, 1.0, "user_explicit") is None
    row = memory_edit.list_records(store, {"kind": "directive"})["entries"][0]
    selection = {"items": [{key: row[key] for key in ("kind", "id", "revision")}]}
    with pytest.raises(memory_edit.MemoryEditError, match="scope"):
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            body(
                selection=selection,
                operation={"type": "set", "value": {"rule": original, "repo_scope": "/other"}},
            ),
        )
    assert json.loads(store.get_semantic(row["id"])["value_json"]) == original
    # A format conversion that does not add authority remains a valid correction.
    corrected = {"rule": "Run the complete project checks before submitting changes."}
    preview = memory_edit.preview_edit(
        store,
        "chosen",
        b"secret",
        body(selection=selection, operation={"type": "set", "value": corrected}),
    )
    result = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
    assert result["changed_count"] == 1
    assert json.loads(store.get_semantic(row["id"])["value_json"]) == corrected


def test_a_fact_edit_invalidates_the_resident_semantic_scoring_set(tmp_path):
    """A dashboard fact edit runs UPDATE semantic_memory on the store's own
    connection, which moves neither data_version nor the write-time generation,
    so apply_edit must drop the resident scoring snapshot or context keeps
    ranking the stale row. The twin of the episode-content path. V1 only: the
    resident scoring set is a V1 hybrid-scoring accelerator."""
    store = VectorMemoryStore(db_path=tmp_path / "memory.db")
    store.init()
    try:
        for index in range(3):
            assert (
                store.set_semantic(
                    f"user.email{index:03}",
                    {"address": f"person{index}@old.example", "note": "contact preference"},
                    1.0,
                    "user_explicit",
                )
                is None
            )
        # Warm the cache: a query-aware build makes the scoring set resident.
        assert store.get_semantic_context(query_text="old.example contact")
        assert store._semantic_scoring is not None

        preview = memory_edit.preview_edit(store, "chosen", b"secret", body())
        result = memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])
        assert result["changed_count"] == 3

        # The snapshot is dropped, and the next build reflects the edit.
        assert store._semantic_scoring is None
        refreshed = store.get_semantic_context(query_text="new.example contact")
        assert "@new.example" in refreshed
        assert "@old.example" not in refreshed
    finally:
        store.close()


def _edit(store, key, operation):
    row = memory_edit.list_records(store, {"q": key})["entries"][0]
    selection = {"items": [{name: row[name] for name in ("kind", "id", "revision")}]}
    preview = memory_edit.preview_edit(
        store, "chosen", b"secret", body(selection=selection, operation=operation)
    )
    return preview, memory_edit.apply_edit(store, "chosen", b"secret", preview["preview_id"])


def _accepted_with(store, record_id, value):
    history = memory_edit.record_history(store, {"kind": "fact", "id": record_id})
    for entry in history["entries"]:
        if entry["status"] == "accepted" and entry["after_json"]:
            if json.loads(json.loads(entry["after_json"])["value_json"]) == value:
                return entry
    raise AssertionError(f"no accepted version holds {value!r}")


def test_restore_writes_an_older_version_as_a_new_accepted_revision(store):
    assert store.set_semantic("user.city", "Seattle", 1.0, "user_explicit") is None
    _edit(store, "user.city", {"type": "set", "value": "Portland"})
    _edit(store, "user.city", {"type": "set", "value": "Boston"})
    first = _accepted_with(store, "user.city", "Seattle")
    count_before = len(
        memory_edit.record_history(store, {"kind": "fact", "id": "user.city"})["entries"]
    )

    preview, applied = _edit(store, "user.city", {"type": "restore", "revision_id": first["id"]})

    entry = preview["entries"][0]
    assert entry["operation"] == "restore"
    assert json.loads(entry["before"]["value_json"]) == "Boston"
    assert json.loads(entry["after"]["value_json"]) == "Seattle"
    assert "_restore" not in entry["after"]
    assert applied["changed_count"] == 1
    assert json.loads(store.get_semantic("user.city")["value_json"]) == "Seattle"
    history = memory_edit.record_history(store, {"kind": "fact", "id": "user.city"})
    # Restoring adds a version; it never removes the ones it went back past.
    assert len(history["entries"]) == count_before + 1
    assert history["entries"][0]["operation"] == "restore"
    assert history["entries"][0]["status"] == "accepted"
    assert _accepted_with(store, "user.city", "Boston")["id"] < history["entries"][0]["id"]


def test_restore_refuses_a_version_that_is_not_kept_for_that_record(store):
    assert store.set_semantic("user.city", "Seattle", 1.0, "user_explicit") is None
    assert store.set_semantic("user.team", "Platform", 1.0, "user_explicit") is None
    _edit(store, "user.team", {"type": "set", "value": "Runtime"})
    other = _accepted_with(store, "user.team", "Platform")
    for revision_id in (other["id"], 999999):
        with pytest.raises(memory_edit.MemoryEditError) as error:
            _edit(store, "user.city", {"type": "restore", "revision_id": revision_id})
        assert error.value.code == "memory_revision_missing"
        assert error.value.status == 404
    assert json.loads(store.get_semantic("user.city")["value_json"]) == "Seattle"


@pytest.mark.parametrize(
    "stored",
    ["Infinity", "-Infinity", "NaN", "[1e400]", "[" * 100_000 + "]" * 100_000],
    ids=["Infinity", "-Infinity", "NaN", "[1e400]", "nested-past-the-limit"],
)
def test_restore_refuses_a_version_whose_value_is_not_finite_json(store, stored):
    assert store.set_semantic("user.city", "Seattle", 1.0, "user_explicit") is None
    _edit(store, "user.city", {"type": "set", "value": "Boston"})
    first = _accepted_with(store, "user.city", "Seattle")
    saved = json.loads(first["after_json"])
    saved["value_json"] = stored
    store.db.execute(
        "UPDATE memory_revisions SET after_json = ? WHERE id = ?",
        (json.dumps(saved), first["id"]),
    )
    with pytest.raises(memory_edit.MemoryEditError) as error:
        _edit(store, "user.city", {"type": "restore", "revision_id": first["id"]})
    assert error.value.code == "memory_revision_unreadable"
    assert error.value.status == 409
    assert json.loads(store.get_semantic("user.city")["value_json"]) == "Boston"


@pytest.mark.parametrize("revision_id", [0, -1, True, "3", None, 2**63])
def test_restore_requires_a_positive_integer_version(store, revision_id):
    assert store.set_semantic("user.city", "Seattle", 1.0, "user_explicit") is None
    with pytest.raises(memory_edit.MemoryEditError) as error:
        _edit(store, "user.city", {"type": "restore", "revision_id": revision_id})
    assert error.value.status == 400


def test_restore_applies_to_exactly_one_record(store):
    seed(store, 2)
    with pytest.raises(memory_edit.MemoryEditError, match="exactly one"):
        memory_edit.preview_edit(
            store,
            "chosen",
            b"secret",
            body(operation={"type": "restore", "revision_id": 1}),
        )


# ── legacy rows with a NULL or empty identity ─────────────────────────────
#
# The store opens over episode rows with a NULL/empty ``id`` and semantic rows
# with a NULL/empty ``key``. The memory list and recall tolerate them through
# ``record_identity_or_none`` and leave them on disk (the ``reconcile`` skip
# contract); bulk edits exclude them, because ``_write`` looks a record up by that
# identity and ``WHERE id = NULL`` matches nothing.

_NULL_ID_SECRET = b"test-secret-key-for-memory-edit-preview-signing"
_NULL_ID_STORE_NAME = "test-store"


def _store_with_null_id_rows(tmp_path):
    """A store that opens over a good row, an ineligible row and three bad rows."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    tier.write_episodic("a good memory", source="user_explicit")
    assert tier.set_semantic("user.city", "Seattle", 1.0, "user_explicit") is None
    # One ineligible record makes _ineligible_ids() non-empty, the branch in
    # _eligible_rows that calls record_id_for for every row.
    tier.db.execute(
        "UPDATE memory_record_meta SET status = 'superseded' WHERE record_id = 'key:user.city'"
    )
    tier.db.execute(
        "INSERT INTO episodic_memories (id, text, created_at) VALUES (NULL, 'x', '2026-01-01')"
    )
    tier.db.execute(
        "INSERT INTO episodic_memories (id, text, created_at) VALUES ('', 'y', '2026-01-01')"
    )
    tier.db.execute(
        "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at) "
        "VALUES (NULL, '1', 'user_explicit', '2026-01-01', '2026-01-01')"
    )
    tier.db.commit()
    return tier


def test_memory_list_and_recall_tolerate_null_id_legacy_rows(tmp_path):
    tier = _store_with_null_id_rows(tmp_path)
    try:
        listed = memory_edit.list_records(tier, {"q": "", "kind": "all"})
        # Every row stays visible in the list, the identityless ones included.
        assert listed["total"] == 5
        recalled = tier.recall("good", cap=3000)
        assert [e["text"] for e in recalled["retrieval"]["episodes"]] == ["a good memory"]
        # The bad rows are left on disk, untouched.
        assert tier.db.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0] == 3
        assert tier.db.execute("SELECT COUNT(*) FROM semantic_memory").fetchone()[0] == 2
    finally:
        tier.close()


def test_recall_tolerates_null_id_episode_with_empty_blocked_set(tmp_path):
    """With no ineligible rows the eligibility filter takes its empty-``blocked``
    fast path; a NULL-id episode the query matches must be dropped there too, or
    the payload builder raises ``KeyError`` on ``row["id"]``."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    try:
        tier.write_episodic("a good memory about cats", source="user_explicit")
        tier.db.execute(
            "INSERT INTO episodic_memories (id, text, created_at) "
            "VALUES (NULL, 'a legacy memory', '2026-01-01')"
        )
        tier.db.commit()
        recalled = tier.recall("legacy", cap=3000)
        assert recalled["retrieval"]["episodes"] == []
        assert recalled["episodic_context"] == ""
        assert tier.db.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0] == 2
    finally:
        tier.close()


def test_query_forget_excludes_null_id_rows_and_applies_cleanly(tmp_path):
    """A query-selected forget over every memory excludes the NULL-id rows instead
    of failing the whole batch on ``dict(None)``."""
    tier = _store_with_null_id_rows(tmp_path)
    try:
        selection = {
            "selection": {"query": {"q": "", "kind": "all"}},
            "operation": {"type": "forget"},
        }
        preview = memory_edit.preview_edit(tier, _NULL_ID_STORE_NAME, _NULL_ID_SECRET, selection)
        # Only the two real records (the good episode and the fact) are in the batch.
        assert preview["changed_count"] == 2
        result = memory_edit.apply_edit(
            tier, _NULL_ID_STORE_NAME, _NULL_ID_SECRET, preview["preview_id"]
        )
        assert result["ok"] is True
        bad_epi = tier.db.execute(
            "SELECT COUNT(*) FROM episodic_memories WHERE id IS NULL OR id = ''"
        ).fetchone()[0]
        assert bad_epi == 2
        bad_sem = tier.db.execute(
            "SELECT COUNT(*) FROM semantic_memory WHERE key IS NULL OR key = ''"
        ).fetchone()[0]
        assert bad_sem == 1
    finally:
        tier.close()


@pytest.mark.parametrize("stored", ["NaN", "Infinity", "-Infinity"])
def test_editing_a_fact_with_a_non_finite_stored_value_is_refused_not_a_500(stored):
    # An imported fact can hold NaN/Infinity in value_json: json.loads reads it
    # back as a float, but _json (allow_nan=False) cannot write it, so every edit
    # path re-serializing the old value raised ValueError -> 500. It is now a
    # clean MemoryEditError the route maps to 409.
    before = {
        "kind": "fact",
        "key": "env.python",
        "value_json": stored,
        "text": stored,
    }
    operation = {"type": "set", "value": "3.12"}
    # Catch the base ValueError: on the unfixed path the re-serialize raises a
    # bare ValueError (not the MemoryEditError subclass), so asserting the type
    # and code below FAILS there rather than erroring past pytest.raises.
    with pytest.raises(ValueError) as excinfo:
        # store is unused: the guard raises before any store method is reached.
        memory_edit._after(None, before, operation)
    assert isinstance(excinfo.value, memory_edit.MemoryEditError)
    assert excinfo.value.code == "memory_record_unreadable"
    assert excinfo.value.status == 409


def test_editing_a_fact_with_a_finite_stored_value_still_proceeds(store):
    # The guard must not refuse an ordinary value: a normal edit still applies.
    assert store.set_semantic("user.language", "Chinese", 1.0, "user_explicit") is None
    before = memory_edit.list_records(store, {"q": "language"}, limit=10)["entries"][0]
    after = memory_edit._after(store, before, {"type": "set", "value": "English"})
    assert json.loads(after["value_json"]) == "English"


# -- a page of the list reads its own records, not the whole store -------------- #
#
# ``list_records`` returns one page and the total. The total needs every match
# counted; it does not need every match's metadata, decoded value and fingerprint.

RECORDS = 66  # what ``seed`` writes: 65 addresses and one language


@pytest.fixture
def record_reads(monkeypatch):
    """How many records had their metadata read and their fingerprint computed."""
    counts = {"metadata": 0, "fingerprint": 0}
    real_metadata = memory_record_metadata.get_record_metadata
    real_record = memory_edit._record

    def metadata(db, record_id):
        counts["metadata"] += 1
        return real_metadata(db, record_id)

    def record(row, facets=None):
        counts["fingerprint"] += 1
        return real_record(row, facets)

    monkeypatch.setattr(memory_record_metadata, "get_record_metadata", metadata)
    monkeypatch.setattr(memory_edit, "_record", record)
    return counts


def _seeded(store, record_reads: dict) -> dict:
    """Seed the store, then start the counts at zero: the seeding reads records too."""
    seed(store)
    record_reads.update(metadata=0, fingerprint=0)
    return record_reads


def _whole(store, query: dict) -> list[dict]:
    """Every match, assembled the way the unpaged callers read them."""
    rows = list(memory_edit._rows(store, memory_edit._query(query)))
    for row in rows:
        memory_edit._conflict_count(store, row)
    return rows


def test_a_page_with_no_search_term_reads_only_its_own_records(store, record_reads):
    reads = _seeded(store, record_reads)
    page = memory_edit.list_records(store, {}, limit=10, offset=20)

    assert page["total"] == RECORDS and page["has_more"]
    assert len(page["entries"]) == 10
    assert reads == {"metadata": 10, "fingerprint": 10}


def test_a_searched_page_reads_only_its_own_records(store, record_reads):
    reads = _seeded(store, record_reads)
    page = memory_edit.list_records(store, {"q": "email"}, limit=10, offset=20)

    assert page["total"] == 65 and page["has_more"]
    assert len(page["entries"]) == 10
    # The search matches on metadata fields that the listing query joins in, so
    # the full metadata row is read only for the records returned.
    assert reads == {"metadata": 10, "fingerprint": 10}


@pytest.mark.parametrize("field", ["category", "subject", "predicate"])
def test_a_search_matches_a_record_by_each_metadata_field_it_reads(store, field):
    seed(store, count=2)
    assert (
        store.set_semantic(
            "user.route", "accounts", 1.0, "user_explicit", metadata={field: "Zebrafinch"}
        )
        is None
    )
    assert store.write_episodic(
        "We planned the spring trip and agreed on the route.",
        source="user_explicit",
        metadata={field: "Zebrafinch"},
    )

    page = memory_edit.list_records(store, {"q": "zebrafinch"})

    assert page["total"] == 2
    assert sorted(entry["kind"] for entry in page["entries"]) == ["episode", "fact"]
    assert {entry["metadata"][field] for entry in page["entries"]} == {"zebrafinch"}


def _meta_row(tier, record_id: str, category: str) -> None:
    tier.db.execute(
        "INSERT OR REPLACE INTO memory_record_meta"
        " (record_id, kind, revision, category, content_hash, updated_at)"
        " VALUES (?, 'fact', 1, ?, '', '2026-01-01')",
        (record_id, category),
    )


def _semantic_row(tier, key) -> None:
    tier.db.execute(
        "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at)"
        " VALUES (?, '\"x\"', 'user_explicit', '2026-01-01', '2026-01-01')",
        (key,),
    )


def test_a_search_finds_the_metadata_of_a_key_already_named_as_a_record_id(tmp_path):
    """A fact whose key starts with ``key:`` is its own record id, not ``key:key:...``."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    try:
        _semantic_row(tier, "key:user.note")
        _meta_row(tier, "key:user.note", "zebrafinch")
        _meta_row(tier, "key:key:user.note", "wrongbird")
        tier.db.commit()

        assert memory_edit.list_records(tier, {"q": "zebrafinch"})["total"] == 1
        assert memory_edit.list_records(tier, {"q": "wrongbird"})["total"] == 0
    finally:
        tier.close()


def test_a_record_with_no_metadata_row_is_still_found_by_a_search(tmp_path):
    """A legacy record may have no metadata row; it still matches on its own text."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    try:
        _semantic_row(tier, "user.plainnote")
        tier.db.commit()
        assert (
            tier.db.execute(
                "SELECT COUNT(*) FROM memory_record_meta WHERE record_id = 'key:user.plainnote'"
            ).fetchone()[0]
            == 0
        )

        page = memory_edit.list_records(tier, {"q": "plainnote"})

        assert [entry["id"] for entry in page["entries"]] == ["user.plainnote"]
        assert page["entries"][0]["metadata"] == {"pending_conflicts": 0}
    finally:
        tier.close()


@pytest.mark.parametrize(
    "key, record_id",
    [("", "key:"), (b"ab", "key:ab")],
    ids=["empty key", "blob key"],
)
def test_a_record_with_no_identity_gets_no_metadata_in_a_search(tmp_path, key, record_id):
    """``record_identity_or_none`` gives an empty or non-text id no metadata; the
    listing query must not join one either, even when a row would match."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    try:
        _semantic_row(tier, key)
        _meta_row(tier, record_id, "zebrafinch")
        tier.db.commit()

        assert memory_edit.list_records(tier, {"q": "zebrafinch"})["total"] == 0
    finally:
        tier.close()


@pytest.mark.parametrize("query", [{}, {"q": "email"}, {"kind": "fact"}, {"q": "chinese"}])
def test_the_pages_together_are_the_unpaged_listing(store, query):
    seed(store)
    whole = _whole(store, query)
    paged: list[dict] = []
    offset = 0
    while True:
        page = memory_edit.list_records(store, query, limit=25, offset=offset)
        assert page["total"] == len(whole)
        paged += page["entries"]
        offset += 25
        assert page["has_more"] == (offset < len(whole))
        if not page["has_more"]:
            break
    assert paged == whole


def test_a_page_past_the_end_is_empty_and_still_counts_every_record(store, record_reads):
    reads = _seeded(store, record_reads)
    page = memory_edit.list_records(store, {}, limit=50, offset=500)

    assert page == {"entries": [], "total": RECORDS, "has_more": False}
    assert reads == {"metadata": 0, "fingerprint": 0}


def test_an_unpaged_read_still_assembles_every_record(store, record_reads):
    """The callers that act on a whole selection pass no page and get every record."""
    reads = _seeded(store, record_reads)
    rows = list(memory_edit._rows(store, memory_edit._query({})))

    assert len(rows) == RECORDS and all(row is not None for row in rows)
    assert reads == {"metadata": RECORDS, "fingerprint": RECORDS}


@pytest.mark.parametrize("axis", ["scope", "surface", "crew", "session_key"])
def test_a_facet_only_write_moves_the_record_revision(store, axis):
    """A stamp that changes only a facet axis makes a revision held before it stale."""
    if store._lineage != memory_schema.LINEAGE_CREW:
        pytest.skip("facet axes are stamped on the crew lineage only")
    store.set_semantic(
        "user.language",
        "Chinese",
        1.0,
        "user_explicit",
        facets=memory_schema.MemoryFacets(**{axis: "a"}),
    )
    before = memory_edit.list_records(store, {})["entries"][0]
    assert memory_edit.list_records(store, {})["entries"][0]["revision"] == before["revision"]

    # A model reaffirming the owner's value: the value write is skipped, the stamp is not.
    store.set_semantic(
        "user.language",
        "Chinese",
        1.0,
        "consolidation",
        facets=memory_schema.MemoryFacets(**{axis: "b"}),
    )
    after = memory_edit.list_records(store, {})["entries"][0]

    assert (
        store.db.execute(
            f"SELECT {axis} FROM memory_items WHERE id = 'key:user.language'"
        ).fetchone()[0]
        == "b"
    )
    assert after["revision"] != before["revision"]
    assert set(after) == set(before)


def test_the_memory_page_searches_build_and_score_rows_without_the_store_lock(store, monkeypatch):
    """The list, the graph's word search and both meaning searches read on a snapshot of
    their own, so a write or a recall on the same store does not wait for them."""
    seed(store, count=3)
    assert store._readers.enabled
    held: list[tuple[str, bool]] = []
    real_summary, real_scores = memory_edit._summary, memory_record_meaning.score_rows

    def summary(*args, **kwargs):
        held.append(("summary", store._db_lock.held_by_current_thread()))
        return real_summary(*args, **kwargs)

    def scores(*args, **kwargs):
        held.append(("scores", store._db_lock.held_by_current_thread()))
        return real_scores(*args, **kwargs)

    monkeypatch.setattr(memory_edit, "_summary", summary)
    monkeypatch.setattr(memory_record_meaning, "score_rows", scores)
    monkeypatch.setattr(memory_record_meaning, "embed_query", lambda store, words: [1.0, 0.0])
    assert memory_edit.list_records(store, {"q": "email"}, sort="key", facets=True)["total"] == 3
    assert memory_edit.list_records(store, {"q": "email"}, meaning=True, weak=True)["total"] == 4
    assert memory_edit.matching_scores(store, {"q": "email"}, meaning=True)[1]
    assert memory_edit._word_matches(store, "language") == {"user.language": 1.0}
    assert {name for name, _ in held} == {"summary", "scores"}
    assert not any(locked for _, locked in held)


def test_a_write_as_the_page_snapshot_opens_is_listed_and_not_kept(store, monkeypatch):
    """A commit between the two change counts can be in the snapshot or not, so the
    summaries read on it are not kept under either count."""
    seed(store, count=3)
    real = memory_edit._changes
    wrote: list[bool] = []

    def changes(st):
        found = real(st)
        if not wrote:
            wrote.append(True)
            assert store.set_semantic("user.zeta", "late", 1.0, "user_explicit") is None
        return found

    monkeypatch.setattr(memory_edit, "_changes", changes)
    body = memory_edit.list_records(store, {}, sort="key", limit=100)
    assert "user.zeta" in [entry["id"] for entry in body["entries"]]
    assert not memory_edit._SUMMARY_CACHE


def _hold_page_pass(store) -> tuple[threading.Thread, threading.Event]:
    """Another page pass on *store*, held open until the returned event is set."""
    inside, release = threading.Event(), threading.Event()

    def other_pass():
        with memory_edit._page_pass(store):
            inside.set()
            if not release.wait(30):
                raise TimeoutError("the test never released the held pass")

    holder = threading.Thread(target=other_pass, daemon=True)
    holder.start()
    assert inside.wait(30)
    return holder, release


def test_a_page_pass_waits_for_another_on_its_store_and_a_write_does_not(store):
    """Two page passes side by side only slow each other down, so the second waits
    for the first; a write to the store waits for neither."""
    seed(store, count=3)
    holder, release = _hold_page_pass(store)
    finished = threading.Event()
    totals: list[int] = []

    def listing():
        totals.append(memory_edit.list_records(store, {}, sort="key")["total"])
        finished.set()

    lister = threading.Thread(target=listing, daemon=True)
    try:
        lister.start()
        assert store.set_semantic("user.zeta", "late", 1.0, "user_explicit") is None
        assert not finished.wait(0.5)
    finally:
        release.set()
        holder.join(30)
    assert finished.wait(30)
    assert totals == [5]


def test_a_page_pass_under_the_store_lock_does_not_wait_for_another(store):
    """A refresh or bulk edit reads a box's word matches under the store lock; waiting
    there for a pass that then waits for the lock would never finish."""
    seed(store, count=3)
    holder, release = _hold_page_pass(store)
    done = threading.Event()
    found: list[dict] = []

    def under_the_lock():
        with store._db_lock:
            found.append(memory_edit._word_matches(store, "language"))
        done.set()

    threading.Thread(target=under_the_lock, daemon=True).start()
    try:
        assert done.wait(30)
        assert found == [{"user.language": 1.0}]
    finally:
        release.set()
        holder.join(30)
