"""The member database is the sole learned authority and opens never provision it."""

import json
import logging
import os
import subprocess
import sys
import textwrap
from contextlib import closing
from datetime import datetime, timedelta, timezone

# pysqlite3 omits Connection.iterdump; use the same SQL dumper on either driver.
from sqlite3.dump import _iterdump as iter_sql_dump

import pytest

from kiro_crew import memory_record_metadata, memory_schema, memory_stores
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.hooks import FileTooLargeError
from kiro_crew.memory import MemoryStore
from kiro_crew.vector_memory import (
    VectorMemoryStore,
    create_member_database,
    open_member_database,
    read_member_database_identity,
)


def test_empty_pysqlite_package_admission_uses_reader_fallback(tmp_path):
    # A fresh interpreter exercises both selectors without reloading shared
    # application modules or leaking the fabricated package into other tests.
    script = textwrap.dedent("""
        import sqlite3
        import sys
        from pathlib import Path
        from types import ModuleType, SimpleNamespace

        sys.modules['pysqlite3'] = ModuleType('pysqlite3')
        from kiro_crew import execution_context, memory_stores, vector_memory
        from kiro_crew.config.sections import KiroCrewAgentConfig, MemoryStoreConfig

        assert not hasattr(sys.modules['pysqlite3'], 'connect')
        assert vector_memory.sqlite3 is sqlite3
        path = Path.cwd() / 'memory_stores' / 'alice-store' / 'memory.db'
        vector_memory.create_member_database(path, member_id='alice-id', store_id='alice-store')
        config = SimpleNamespace(
            agents={'alice': KiroCrewAgentConfig(member_id='alice-id', memory_store='alice-store')},
            memory_stores={'alice-store': MemoryStoreConfig(
                owner_member='alice', owner_member_id='alice-id', memory_version=2)},
        )
        admitted = execution_context.resolve_member_execution(config, 'alice')
        checks = (
            lambda: execution_context.validate_execution(admitted),
            lambda: memory_stores.require_memory_store('alice-store', config=config),
        )
        for check in checks:
            check()
        path.unlink()
        for damaged in (False, True):
            if damaged:
                path.write_bytes(b'existing damaged data')
            for check in checks:
                try:
                    check()
                except memory_stores.UnknownMemoryStore as error:
                    assert 'Global was not used' in str(error)
                    assert isinstance(error.__cause__, sqlite3.Error)
                else:
                    raise AssertionError('Unreadable member database was admitted')
                assert admitted.store.store_id == 'alice-store'
                assert not (Path.cwd() / 'memory.db').exists()
                if damaged:
                    assert path.read_bytes() == b'existing damaged data'
                else:
                    assert not path.exists()
        """)
    env = dict(os.environ, KIROCREW_HOME=str(tmp_path), KIRO_HOME=str(tmp_path / "kiro"))
    env.update(TMPDIR=str(tmp_path), TMP=str(tmp_path), TEMP=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def member_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    path = tmp_path / "memory_stores" / "alice-store" / "memory.db"
    create_member_database(path, member_id="alice-id", store_id="alice-store")
    store = open_member_database(path, member_id="alice-id", store_id="alice-store")
    try:
        yield store
    finally:
        store.close()


def test_open_refuses_missing_corrupt_and_mismatched_without_overwriting(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    directory = tmp_path / "memory_stores" / "alice-store"
    directory.mkdir(parents=True)
    path = directory / "memory.db"
    with pytest.raises(sqlite3.OperationalError):
        open_member_database(path, member_id="alice", store_id="alice-store")
    assert not path.exists()
    path.write_bytes(b"existing damaged data")
    before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        open_member_database(path, member_id="alice", store_id="alice-store")
    assert path.read_bytes() == before
    with pytest.raises(FileExistsError):
        create_member_database(path, member_id="alice", store_id="alice-store")
    assert path.read_bytes() == before
    path = directory / "valid.db"
    create_member_database(path, member_id="alice", store_id="alice-store")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="identity"):
        open_member_database(path, member_id="bob", store_id="alice-store")
    assert path.read_bytes() == before
    assert read_member_database_identity(path) == ("alice", "alice-store")


def test_history_search_and_edits_share_database_without_learned_files(member_db):
    facade = MemoryStore(
        workspace=member_db._db_path.parent, memory_version=2, vector_store=member_db
    )
    facade.init()
    facade.append_history("The release codename is aurora.")
    assert "aurora" in facade.read_recent_history()
    assert facade.search("aurora")[0]["path"].startswith("history:")
    old = facade.read_editable_history()
    facade.append_history("A concurrent session added a note.")
    assert not facade.write_today_history(
        "stale", expected_baseline=old, validate_current=lambda value: None
    )
    current = facade.read_editable_history()
    assert facade.write_today_history(
        "Current release: borealis", expected_baseline=current, validate_current=lambda value: None
    )
    assert not facade.search("aurora")
    assert facade.search("borealis")
    assert member_db.db.execute("SELECT revision FROM memory_history").fetchone()[0] == 3
    assert not (member_db._db_path.parent / "memory").exists()
    assert not (member_db._db_path.parent / "memory_index.db").exists()
    assert not (member_db._db_path.parent / "lessons.jsonl").exists()


def test_obsolete_full_transcript_receipt_schema_refuses_without_repair(member_db):
    from kiro_crew.vector_memory import sqlite3 as reader_sqlite

    path = member_db._db_path
    member_db.db.execute("DROP TABLE memory_consolidations")
    member_db.db.execute(
        "CREATE TABLE memory_consolidations (source_id TEXT PRIMARY KEY, session_key TEXT, "
        "source_snapshot TEXT, receipt_json TEXT, created_at TEXT)"
    )
    member_db.db.commit()
    member_db.close()
    before = path.read_bytes()
    with pytest.raises(reader_sqlite.Error, match="source_total"):
        read_member_database_identity(path)
    with pytest.raises(reader_sqlite.Error, match="source_total"):
        open_member_database(path, member_id="alice-id", store_id="alice-store")
    assert path.read_bytes() == before


@pytest.mark.parametrize("reader", ["read_history_entries", "read_editable_history"])
def test_member_history_refuses_oversized_body_before_materializing(member_db, reader):
    limit = MemoryStore._HISTORY_SNAPSHOT_MAX_BYTES
    day = datetime.now().astimezone().date().isoformat()
    # Seed only the history row: this is a read-bound test, not an FTS write test.
    with member_db.db:
        member_db.db.execute(
            "INSERT INTO memory_history VALUES (?,?,1,?)", (day, "x" * (limit + 1), "now")
        )
    changes = member_db.db.total_changes

    def refuse_oversized_decode(raw):
        assert len(raw) <= limit, "SQLite returned the oversized body to Python"
        return raw.decode("utf-8")

    original = member_db.db.text_factory
    member_db.db.text_factory = refuse_oversized_decode
    try:
        with pytest.raises(FileTooLargeError):
            getattr(member_db, reader)()
    finally:
        member_db.db.text_factory = original
    assert member_db.db.total_changes == changes
    assert (
        member_db.db.execute(
            "SELECT length(CAST(content AS BLOB)) FROM memory_history WHERE day=?", (day,)
        ).fetchone()[0]
        == limit + 1
    )


@pytest.mark.parametrize("content", ["ééé", "a\x00bbbb", "🌙🌙"])
def test_member_history_first_day_budget_counts_utf8_bytes(member_db, content):
    with member_db.db:
        member_db.db.execute(
            "INSERT INTO memory_history VALUES ('2026-09-18',?,1,'now')", (content,)
        )
    with pytest.raises(FileTooLargeError):
        member_db.read_history_entries(max_bytes=5)


@pytest.mark.parametrize("reader", ["read_history_entries", "read_editable_history"])
def test_member_history_exact_byte_limit_returns_complete_unicode(member_db, reader):
    limit = MemoryStore._HISTORY_SNAPSHOT_MAX_BYTES
    day = datetime.now().astimezone().date().isoformat()
    content = "🌙" * (limit // 4)
    with member_db.db:
        member_db.db.execute("INSERT INTO memory_history VALUES (?,?,1,'now')", (day, content))
    result = getattr(member_db, reader)()
    assert (result[0]["content"] if isinstance(result, list) else result) == content


def test_member_history_total_budget_preserves_whole_newest_days(member_db):
    rows = [("2026-09-16", "🌙"), ("2026-09-17", "a\x00b"), ("2026-09-18", "éé")]
    with member_db.db:
        member_db.db.executemany("INSERT INTO memory_history VALUES (?,?,1,'now')", rows)
    changes = member_db.db.total_changes
    entries = member_db.read_history_entries(max_bytes=7)
    assert [(entry["date"], entry["content"]) for entry in entries] == rows[1:]
    assert sum(len(entry["content"].encode("utf-8")) for entry in entries) == 7
    assert member_db.db.total_changes == changes
    assert [
        tuple(row)
        for row in member_db.db.execute("SELECT day,content FROM memory_history ORDER BY day")
    ] == rows


def consolidate(store, **overrides):
    arguments = dict(
        source_id="span-1",
        session_key="chat:alice",
        source_total=len(overrides.get("messages", [])),
        snapshot={},
        messages=[],
        result={
            "semantic": [{"key": "project.codename", "value": "aurora", "confidence": 0.9}],
            "episodic": [{"text": "The team approved the aurora release."}],
            "lessons": [{"rule": "Check release notes before shipping"}],
            "history_entry": "Approved the aurora release.",
        },
    )
    arguments.update(overrides)
    return store.apply_consolidation(**arguments)


_WORK_EMAIL = {"subject": "user", "predicate": "work_email", "scope": ""}


def _identity_holders(store) -> list[str]:
    return [
        row[0]
        for row in store.db.execute(
            "SELECT record_id FROM memory_record_meta WHERE subject='user' "
            "AND predicate='work_email' AND status='active'"
        )
    ]


@pytest.mark.parametrize("seeded", [False, True], ids=["same-batch", "existing-fact"])
def test_consolidation_reuses_the_key_that_holds_a_fact_identity(member_db, seeded):
    """A new key carrying an identity another active fact already holds must
    land on that fact, not INSERT a second row into the unique identity index."""
    if seeded:
        assert (
            member_db.set_semantic(
                "user.work_email", "a@example.com", 1, "user_explicit", metadata=_WORK_EMAIL
            )
            is None
        )
    items = [
        {"key": key, "value": "a@example.com", "confidence": 0.9, "metadata": _WORK_EMAIL}
        for key in (("user.email",) if seeded else ("user.work_email", "user.email"))
    ]
    receipt = consolidate(member_db, result={"semantic": items})
    assert receipt["source_id"] == "span-1"
    assert _identity_holders(member_db) == ["key:user.work_email"]
    assert [row[0] for row in member_db.db.execute("SELECT key FROM semantic_memory")] == [
        "user.work_email"
    ]


def test_consolidation_receipt_deduplicates_lost_ack_across_reopen(member_db):
    first = consolidate(member_db)
    assert first == {"source_id": "span-1", "semantic": 1, "episodic": 1, "lessons": 1}
    baseline = list(iter_sql_dump(member_db.db))
    assert consolidate(member_db, result={"history_entry": "different retry extraction"}) == first
    assert list(iter_sql_dump(member_db.db)) == baseline
    assert member_db.search_memory("aurora")
    path = member_db._db_path
    member_db.close()
    reopened = open_member_database(path, member_id="alice-id", store_id="alice-store")
    try:
        assert consolidate(reopened) == first
        assert list(iter_sql_dump(reopened.db)) == baseline
    finally:
        reopened.close()


def _lesson_values(store) -> dict[str, dict]:
    return {
        json.loads(row["value_json"])["rule"]: json.loads(row["value_json"])
        for row in store.get_lessons()
    }


def test_consolidation_persists_the_authored_lesson_tier(member_db, caplog):
    """The member-store consolidation path builds the lesson value itself, so it
    must carry the tier the model stated: both literals round-trip, an omitted
    key lands unstated (absent, not ``null``), and a misspelling is logged and
    still lands unstated rather than dropping the correction."""
    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        receipt = consolidate(
            member_db,
            result={
                "lessons": [
                    {"rule": "Never force-push a shared branch", "applies": "always"},
                    {"rule": "The flaky shard was the arm64 runner", "applies": "on_topic"},
                    {"rule": "A rule with no tier stays unstated"},
                    {"rule": "A misspelled tier still lands", "applies": "Directive"},
                ]
            },
        )
    assert receipt["lessons"] == 4
    values = _lesson_values(member_db)
    assert values["Never force-push a shared branch"]["applies"] == "always"
    assert values["The flaky shard was the arm64 runner"]["applies"] == "on_topic"
    assert "applies" not in values["A rule with no tier stays unstated"]
    assert "applies" not in values["A misspelled tier still lands"]
    assert any("unrecognized applies tier" in r.getMessage() for r in caplog.records)
    # Only the closed-set reason is logged, never the untrusted value.
    assert all("Directive" not in r.getMessage() for r in caplog.records)


def _span_with(*facts: dict) -> dict:
    """A full extraction whose semantic list is *facts* after one plain fact."""
    return {
        "semantic": [
            {"key": "project.codename", "value": "aurora", "confidence": 0.9},
            *facts,
        ],
        "episodic": [{"text": "The team approved the aurora release."}],
        "lessons": [{"rule": "Check release notes before shipping"}],
        "history_entry": "Approved the aurora release.",
    }


def _assert_rest_of_span_landed(store) -> None:
    assert json.loads(store.get_semantic("project.codename")["value_json"]) == "aurora"
    assert store.has_episodic_text("The team approved the aurora release.")
    assert [value["rule"] for value in _lesson_values(store).values()] == [
        "Check release notes before shipping"
    ]
    assert "Approved the aurora release." in store.read_editable_history()


def test_consolidation_drops_an_unknown_metadata_field_and_lands_the_span(member_db, caplog):
    """One fact's unknown metadata field must not roll back the span: that fact
    lands with its known fields, every other output lands beside it, the
    committed receipt counts the drop, and the warning names the field but
    never repeats its value."""
    fact = {
        "key": "user.work_email",
        "value": "a@example.com",
        "confidence": 0.9,
        "metadata": {**_WORK_EMAIL, "evidence": "UNSTORED_EVIDENCE_VALUE"},
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        receipt = consolidate(member_db, result=_span_with(fact))
    assert receipt == {
        "source_id": "span-1",
        "semantic": 2,
        "episodic": 1,
        "lessons": 1,
        "metadata_fields_dropped": 1,
    }
    assert member_db.consolidation_receipt("span-1")["receipt"] == receipt
    _assert_rest_of_span_landed(member_db)
    # The fact kept its known identity fields; the dropped name and its value
    # reach neither the record, its revision snapshots nor any other table.
    stored = memory_record_metadata.get_record_metadata(member_db.db, "key:user.work_email")
    assert (stored["subject"], stored["predicate"]) == ("user", "work_email")
    assert "evidence" not in stored
    for (metadata_json,) in member_db.db.execute("SELECT metadata_json FROM memory_revisions"):
        snapshots = json.loads(metadata_json)
        assert all("evidence" not in snapshots.get(side, {}) for side in ("before", "after"))
    assert "UNSTORED_EVIDENCE_VALUE" not in "\n".join(iter_sql_dump(member_db.db))
    dropped = [r.getMessage() for r in caplog.records if "unknown metadata" in r.getMessage()]
    assert len(dropped) == 1
    assert "'evidence'" in dropped[0] and "'user.work_email'" in dropped[0]
    assert all("UNSTORED_EVIDENCE_VALUE" not in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("metadata", "reason", "unlogged"),
    [
        (
            {**_WORK_EMAIL, "valid_from": "ISO date only if stated"},
            "valid_from must be an ISO date or timestamp",
            "ISO date only if stated",
        ),
        (
            {**_WORK_EMAIL, "valid_until": "9999-12-31T23:59:59-05:00"},
            "valid_until is out of the supported date range",
            "9999-12-31",
        ),
        (
            {"subject": "ß" * 600, "predicate": "work_email"},
            "subject must be text of at most 1024 characters",
            "ßß",
        ),
        (
            {**_WORK_EMAIL, "category": json.loads('"\\ud800"')},
            "category contains unpaired surrogate characters",
            "\ud800",
        ),
        (["subject", "predicate"], "Memory metadata must be an object", None),
    ],
    ids=[
        "placeholder-date",
        "out-of-range-date",
        "casefold-overlong-subject",
        "lone-surrogate",
        "not-an-object",
    ],
)
def test_consolidation_skips_only_the_fact_whose_known_metadata_is_invalid(
    member_db, caplog, metadata, reason, unlogged
):
    """A known field with an invalid value, or metadata that is not an object,
    skips its own fact the way a bad confidence does; the span and its receipt
    still commit. The cases include the prompt's placeholder echoed back as a
    date, an offset date past the calendar's end in UTC, a subject that only
    casefolding lengthens past the bound, and a lone surrogate that JSON parses
    but SQLite cannot encode: each would otherwise fail later, inside the
    span's transaction."""
    fact = {"key": "user.work_email", "value": "a@example.com", "confidence": 0.9}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        receipt = consolidate(member_db, result=_span_with({**fact, "metadata": metadata}))
    assert receipt == {
        "source_id": "span-1",
        "semantic": 1,
        "episodic": 1,
        "lessons": 1,
        "metadata_rejected": 1,
    }
    assert member_db.consolidation_receipt("span-1")["receipt"] == receipt
    _assert_rest_of_span_landed(member_db)
    assert member_db.get_semantic("user.work_email") is None
    assert _identity_holders(member_db) == []
    skipped = [r.getMessage() for r in caplog.records if "invalid metadata" in r.getMessage()]
    assert len(skipped) == 1
    assert "'user.work_email'" in skipped[0] and reason in skipped[0]
    if unlogged is not None:
        assert all(unlogged not in r.getMessage() for r in caplog.records)


def test_a_correction_whose_evidence_the_record_cannot_store_stays_pending(member_db):
    """The verified-correction evidence becomes the record's ``source_ref``. A
    replacement statement that fits its own bound but not with the session
    prefix leaves the change as a review proposal, and the span still lands."""
    old, new = "a" * 500, "b" * 500
    assert member_db.set_semantic("project.note", old, 1, "user_explicit") is None
    before = member_db.with_record_metadata([member_db.get_semantic("project.note")])[0]
    statement = f"replace {old} with {new}"
    assert len(statement) <= 1024
    messages = [
        {"role": "user", "content": statement, "ts": datetime.now(timezone.utc).isoformat()}
    ]
    correction = {"key": "project.note", "value": new, "confidence": 0.9}
    receipt = consolidate(
        member_db,
        result=_span_with({**correction, "correction_quote": statement}),
        snapshot={"project.note": before},
        messages=messages,
    )
    assert receipt == {"source_id": "span-1", "semantic": 1, "episodic": 1, "lessons": 1}
    _assert_rest_of_span_landed(member_db)
    assert json.loads(member_db.get_semantic("project.note")["value_json"]) == old
    pending = member_db.db.execute(
        "SELECT COUNT(*) FROM memory_revisions WHERE record_id='key:project.note' "
        "AND status='conflict'"
    ).fetchone()[0]
    assert pending == 1


async def _one_pass(member_db, monkeypatch, turns: list[dict], extraction: dict):
    """Run one consolidation pass of ``chat:alice`` over *turns*, its model answering
    *extraction*; returns the consolidator and its transcript log."""
    from unittest.mock import AsyncMock, MagicMock

    from consolidation_lease_helpers import lease_aware_log

    from kiro_crew.context import ContextBuilder
    from kiro_crew.history_consolidation import HistoryConsolidator

    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (turns, len(turns), 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    writer = HistoryConsolidator(log, memory, vector_store=member_db, migrated=True)
    writer._call_llm = AsyncMock(return_value=extraction)
    writer._note_failed_attempt = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.store_of_session", lambda *_: "alice-store")
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda *_: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=member_db))
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda **_: memory)
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", lambda **_: None)
    await writer._consolidate("chat:alice")
    return writer, log


@pytest.mark.asyncio
async def test_unknown_metadata_field_commits_the_span_on_its_one_billed_extraction(
    member_db, monkeypatch
):
    """Through the consolidator: the extraction carrying an unknown metadata
    field commits on its only model call, advances the transcript marker and
    charges no failed attempt, so no retry re-bills the span."""
    first = {
        "role": "user",
        "content": "My work email is a@example.com.",
        "meta": {HUMAN_TURN_META_KEY: True},
    }
    second = {"role": "assistant", "content": "Noted your work email."}
    extraction = {
        "history_entry": "Recorded the work email.",
        "semantic": [
            {
                "key": "user.work_email",
                "value": "a@example.com",
                "confidence": 1.0,
                "metadata": {**_WORK_EMAIL, "evidence": "stated in chat"},
            }
        ],
    }

    writer, log = await _one_pass(member_db, monkeypatch, [first, second], extraction)

    assert writer._call_llm.await_count == 1
    writer._note_failed_attempt.assert_not_awaited()
    log.mark_consolidated.assert_called_once_with("chat:alice", 2, 0)
    assert _identity_holders(member_db) == ["key:user.work_email"]
    assert "Recorded the work email." in member_db.read_editable_history()


_EDITOR = {"subject": "user", "predicate": "editor", "scope": ""}
_SWITCH = "replace vim with emacs"


def _editor_on_vim(store) -> dict:
    """The owner's ``user.editor`` is vim; returns the pass's pre-model snapshot of it."""
    assert store.set_semantic("user.editor", "vim", 1, "user_explicit", metadata=_EDITOR) is None
    return {"user.editor": store.with_record_metadata([store.get_semantic("user.editor")])[0]}


def _switch_turn(snapshot: dict, said: str = _SWITCH) -> dict:
    """The person's turn *said*, a second after the fact's last change in *snapshot*."""
    at = datetime.fromisoformat(snapshot["user.editor"]["updated_at"]) + timedelta(seconds=1)
    return {
        "role": "user",
        "content": said,
        "ts": at.isoformat(),
        "meta": {HUMAN_TURN_META_KEY: True},
    }


def _switch(key: str = "user.editor") -> dict:
    """The person's correction as the model extracts it, under *key*."""
    return {
        "key": key,
        "value": "emacs",
        "confidence": 1.0,
        "metadata": _EDITOR,
        "correction_quote": _SWITCH,
    }


@pytest.mark.parametrize(
    "again", ["user.editor", "user.text_editor"], ids=["same-key", "same-identity"]
)
def test_a_correction_named_twice_lands_once_with_the_rest_of_the_span(member_db, again):
    """The extraction can name the person's correction twice, under its key or under
    another key with the same identity. The first copy writes the new value, so the
    second is skipped and the span lands with the correction once."""
    snapshot = _editor_on_vim(member_db)
    receipt = consolidate(
        member_db,
        result=_span_with(_switch(), _switch(again)),
        snapshot=snapshot,
        messages=[_switch_turn(snapshot)],
    )

    assert receipt == {"source_id": "span-1", "semantic": 2, "episodic": 1, "lessons": 1}
    _assert_rest_of_span_landed(member_db)
    assert json.loads(member_db.get_semantic("user.editor")["value_json"]) == "emacs"
    # One accepted change: the owner's vim is revision 1 and emacs revision 2.
    meta = memory_record_metadata.get_record_metadata(member_db.db, "key:user.editor")
    assert meta["revision"] == 2
    assert member_db.get_semantic("user.text_editor") is None


@pytest.mark.parametrize("other", ["nano", "emacs"])
def test_a_correction_whose_fact_another_writer_changed_still_fails_the_span(member_db, other):
    """A fact another writer changed while the model ran fails the span, so the retry
    extracts again from current memory. A single copy of the correction keeps that
    guard even when the other writer stored the value it asks for: only the span's
    own earlier write of that value lets a second copy through."""
    snapshot = _editor_on_vim(member_db)
    assert member_db.set_semantic("user.editor", other, 1, "user_explicit") is None

    with pytest.raises(ValueError, match="Memory changed since extraction"):
        consolidate(
            member_db,
            result=_span_with(_switch()),
            snapshot=snapshot,
            messages=[_switch_turn(snapshot)],
        )

    assert json.loads(member_db.get_semantic("user.editor")["value_json"]) == other
    assert member_db.consolidation_receipt("span-1") is None


@pytest.mark.parametrize(
    "earlier, deleted", [("nano", False), ("emacs", True)], ids=["another-value", "deleted"]
)
def test_this_sessions_row_at_another_value_or_deleted_still_fails_the_span(
    member_db, earlier, deleted
):
    """Only a live row that already holds the correction's value lets a copy through.
    One pass of a session runs at a time, so no pass meets such a row; an earlier pass
    and a stale snapshot build one here. A row this session's consolidation holds at
    another value, or holds at this value but deleted, still fails the span."""
    snapshot = _editor_on_vim(member_db)
    said = f"replace vim with {earlier}"
    consolidate(
        member_db,
        source_id="span-0",
        result={"semantic": [{**_switch(), "value": earlier, "correction_quote": said}]},
        snapshot=snapshot,
        messages=[_switch_turn(snapshot, said)],
    )
    assert member_db.get_semantic("user.editor")["source"] == "consolidation:chat:alice"
    if deleted:
        assert member_db.delete_semantic("user.editor", "user_explicit")

    with pytest.raises(ValueError, match="Memory changed since extraction"):
        consolidate(
            member_db,
            result=_span_with(_switch()),
            snapshot=snapshot,
            messages=[_switch_turn(snapshot)],
        )

    assert member_db.consolidation_receipt("span-1") is None


@pytest.mark.asyncio
async def test_a_correction_named_twice_commits_on_its_one_billed_extraction(
    member_db, monkeypatch
):
    """Through the consolidator: a span naming its correction twice commits on its
    only model call and charges no failed attempt, so no retry bills it again."""
    snapshot = _editor_on_vim(member_db)
    extraction = {
        "history_entry": "Switched the editor to emacs.",
        "semantic": [_switch(), _switch()],
        "episodic": [{"text": "The person moved their editor setup over to emacs today."}],
    }
    reply = {"role": "assistant", "content": "Noted: emacs from now on."}

    turns = [_switch_turn(snapshot), reply]

    writer, log = await _one_pass(member_db, monkeypatch, turns, extraction)

    assert writer._call_llm.await_count == 1
    writer._note_failed_attempt.assert_not_awaited()
    log.mark_consolidated.assert_called_once_with("chat:alice", 2, 0)
    assert json.loads(member_db.get_semantic("user.editor")["value_json"]) == "emacs"
    assert member_db.has_episodic_text("The person moved their editor setup over to emacs today.")
    assert "Switched the editor to emacs." in member_db.read_editable_history()


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Guam", "Pacific/Kiritimati", "America/St_Johns"])
def test_member_activity_index_lists_entries_not_history_stamps(member_db, local_tz, zone):
    """The member writer's day header and time stamps never take an index slot."""
    local_tz(zone)
    facade = MemoryStore(
        workspace=member_db._db_path.parent, memory_version=2, vector_store=member_db
    )
    facade.init()
    for name in ("Alphaquartz", "Betaquartz", "Gammaquartz"):
        facade.append_history(f"{name} entry")
    index = facade.activity_index()
    titles = [line.split(": ", 1)[1] for line in index.splitlines() if line.startswith("- ")]
    assert titles == ["Gammaquartz entry", "Betaquartz entry", "Alphaquartz entry"]


def test_history_does_not_duplicate_full_bodies_in_a_revision_table(member_db):
    member_db.append_history("A retained authoritative history entry.")
    before = member_db.read_editable_history()
    assert member_db.replace_today_history(
        "The owner edited today's history.",
        expected_baseline=before,
        validate_current=lambda _: None,
    )
    assert member_db.read_editable_history() == "The owner edited today's history."
    tables = {row[0] for row in member_db.db.execute("SELECT name FROM sqlite_schema")}
    assert "memory_history_revisions" not in tables
    assert "memory_revisions" in tables


def test_consolidation_retains_only_compact_source_evidence(member_db):
    messages = [{"role": "user", "content": "UNRETAINED_TRANSCRIPT_秘密" * 1000}]
    consolidate(member_db, messages=messages)
    row = dict(member_db.db.execute("SELECT * FROM memory_consolidations").fetchone())
    assert "source_snapshot" not in row
    assert "session_key" not in row
    assert row["source_count"] == 1
    assert row["source_total"] == 1
    assert len(row["source_digest"]) == 64
    assert "UNRETAINED_TRANSCRIPT" not in json.dumps(row)


@pytest.mark.parametrize("change", ["content", "count", "total"])
def test_committed_receipt_refuses_changed_source_without_rewriting(member_db, change):
    messages = [{"content": "Original source 中文", "role": "user"}]
    first = consolidate(member_db, messages=messages, source_total=3)
    before = list(iter_sql_dump(member_db.db))
    # Dictionary insertion order is not a source edit.
    assert (
        consolidate(
            member_db,
            messages=[{"role": "user", "content": "Original source 中文"}],
            source_total=3,
        )
        == first
    )
    if change == "content":
        messages[0]["content"] = "Edited source"
    elif change == "count":
        messages.append({"role": "user", "content": "Additional source"})
    with pytest.raises(ValueError, match="source identity changed"):
        consolidate(member_db, messages=messages, source_total=4 if change == "total" else 3)
    assert list(iter_sql_dump(member_db.db)) == before


def test_consolidation_failure_rolls_back_history_facts_index_and_receipt(member_db, monkeypatch):
    before = list(iter_sql_dump(member_db.db))
    original = member_db._write_history

    def fail_after_history(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated disk failure before receipt")

    monkeypatch.setattr(member_db, "_write_history", fail_after_history)
    with pytest.raises(RuntimeError, match="disk failure"):
        consolidate(member_db)
    assert list(iter_sql_dump(member_db.db)) == before
    assert not member_db.search_memory("aurora")


def test_recall_has_no_database_writes_and_fts_tracks_revision_mutations(member_db, caplog):
    member_db.set_semantic("project.codename", "aurora", 1, "user_explicit")
    member_db.write_episodic("Aurora release notes are ready for review.", defer_embedding=True)
    before = list(iter_sql_dump(member_db.db))
    changes = member_db.db.total_changes
    with caplog.at_level("DEBUG", logger="kiro_crew.vector_memory"):
        member_db.recall("aurora release")
    assert "aurora release" not in caplog.text
    member_db.search_memory("aurora")
    assert member_db.db.total_changes == changes
    assert list(iter_sql_dump(member_db.db)) == before
    member_db.delete_semantic("project.codename", "user_explicit")
    assert all(row["path"] != "key:project.codename" for row in member_db.search_memory("aurora"))


def test_fts_finds_a_word_after_a_control_character_in_a_value_at_write_and_rebuild(member_db):
    member_db.set_semantic("project.codename", "alpha\nbravo\tcharlie\x1bdelta", 1, "user_explicit")
    assert member_db.write_episodic("Saved under C:\\new for review.", defer_embedding=True)

    def paths(query):
        return [row["path"] for row in member_db.search_memory(query)]

    for indexed_by in ("write", "rebuild"):
        for word in ("bravo", "charlie", "delta"):
            assert paths(word) == ["key:project.codename"], (indexed_by, word)
        for escaped in ("nbravo", "tcharlie", "u001bdelta"):
            assert paths(escaped) == [], (indexed_by, escaped)
        assert len(paths("new")) == 1, indexed_by  # an episode's backslash is its own text
        member_db.rebuild_memory_index()


@pytest.mark.parametrize(
    "write",
    [
        lambda store, text: store.set_semantic("project.codename", text, 1, "user_explicit"),
        lambda store, text: store.append_history(f"The release codename is {text}."),
    ],
    ids=["record", "history"],
)
def test_a_write_deletes_its_old_search_row_by_index_lookup(member_db, write):
    write(member_db, "aurora")
    statements: list[str] = []
    member_db.db.set_trace_callback(statements.append)
    try:
        write(member_db, "borealis")
    finally:
        member_db.db.set_trace_callback(None)
    deletes = [s for s in statements if s.upper().startswith("DELETE FROM MEMORY_FTS")]
    assert deletes
    for statement in deletes:
        plan = member_db.db.execute(
            "EXPLAIN QUERY PLAN " + statement, (None,) * statement.count("?")
        ).fetchall()
        assert any("INDEX memory_fts_path" in row[-1] for row in plan), (statement, plan)


@pytest.mark.parametrize("blocked", [False, True])
def test_admission_adds_the_search_path_index_to_a_store_made_without_it(
    tmp_path, monkeypatch, caplog, blocked
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    path = tmp_path / "memory_stores" / "alice-store" / "memory.db"
    create_member_database(path, member_id="alice-id", store_id="alice-store")
    with closing(sqlite3.connect(path)) as db:  # every store provisioned before the index
        db.execute("DROP INDEX memory_fts_path")
        db.commit()
    if blocked:  # any OperationalError, as a lock held past busy_timeout raises
        monkeypatch.setattr(
            memory_schema, "MEMBER_FTS_PATH_INDEX_SQL", "CREATE INDEX memory_fts_path ON gone(c0)"
        )
    with caplog.at_level("WARNING", logger="kiro_crew.vector_memory"):
        store = open_member_database(path, member_id="alice-id", store_id="alice-store")
    try:
        added = store.db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_fts_path'")
        assert (added.fetchone() is None) is blocked
        assert ("will retry" in caplog.text) is blocked
        store.set_semantic("project.codename", "aurora", 1, "user_explicit")
        # An older build still writes by path; SQLite keeps the index current.
        store.db.execute("DELETE FROM memory_fts WHERE path='key:project.codename'")
        store.db.execute(
            "INSERT INTO memory_fts(path,content) VALUES ('key:project.codename','borealis')"
        )
        store.db.commit()
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert [row["path"] for row in store.search_memory("borealis")] == ["key:project.codename"]
        store.set_semantic("project.codename", "cassini", 1, "user_explicit")
        assert not store.search_memory("borealis")
        assert [row["path"] for row in store.search_memory("cassini")] == ["key:project.codename"]
    finally:
        store.close()
    assert read_member_database_identity(path) == ("alice-id", "alice-store")


@pytest.mark.parametrize("query_embedding", [None, [1.0, 0.0, 0.0]])
def test_legacy_recall_diagnostics_do_not_record_query(tmp_path, caplog, query_embedding):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=3)
    store.init()
    try:
        store.write_episodic("Release notes are ready", defer_embedding=True)
        with caplog.at_level("DEBUG", logger="kiro_crew.vector_memory"):
            store.search_episodic(query_embedding, query_text="private aurora release")
        assert "Episodic" in caplog.text
        assert "private aurora release" not in caplog.text
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["appended", "edited", "shortened", "key-order"])
@pytest.mark.parametrize("restart", [False, True])
async def test_lost_transcript_ack_recovers_committed_prefix_without_another_model_call(
    member_db, monkeypatch, change, restart
):
    from unittest.mock import AsyncMock, MagicMock

    from consolidation_lease_helpers import lease_aware_log

    from kiro_crew.context import ContextBuilder
    from kiro_crew.history_consolidation import HistoryConsolidator

    log = lease_aware_log()
    first = {"role": "user", "content": "The release codename is aurora 中文."}
    second = {"role": "assistant", "content": "Recorded the original decision."}
    log.snapshot_for_consolidation.return_value = ([first, second], 2, 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    writer = HistoryConsolidator(log, memory, vector_store=member_db, migrated=True)
    writer._call_llm = AsyncMock(return_value={"history_entry": "Approved aurora."})
    writer._note_failed_attempt = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.store_of_session", lambda *_: "alice-store")
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda *_: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=member_db))
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda **_: memory)

    def reject_legacy_lesson_store(**_):
        raise AssertionError("V2 consolidation must not open JSONL learning")

    monkeypatch.setattr(ContextBuilder, "get_lessons_for", reject_legacy_lesson_store)
    log.mark_consolidated.side_effect = OSError("lost acknowledgement")
    with pytest.raises(OSError, match="lost acknowledgement"):
        await writer._consolidate("chat:alice")
    before = list(iter_sql_dump(member_db.db))
    assert "Approved aurora" in member_db.read_editable_history()
    messages = [first, second, {"role": "user", "content": "Another decision arrived later."}]
    if change == "edited":
        messages[0] = dict(first, content="The old prefix was edited.")
    elif change == "shortened":
        messages = [first]
    elif change == "key-order":
        messages[0] = dict(reversed(list(first.items())))
    log.snapshot_for_consolidation.return_value = (messages, len(messages), 0, 0)
    log.mark_consolidated.side_effect = None
    log.mark_consolidated.reset_mock()
    model = writer._call_llm
    reopened = None
    if restart:
        path = member_db._db_path
        member_db.close()
        reopened = open_member_database(path, member_id="alice-id", store_id="alice-store")
        monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=reopened))
        writer = HistoryConsolidator(log, memory, vector_store=reopened, migrated=True)
        writer._call_llm = model
    try:
        if change in {"edited", "shortened"}:
            with pytest.raises(ValueError, match="source changed"):
                await writer._consolidate("chat:alice")
            log.mark_consolidated.assert_not_called()
        else:
            await writer._consolidate("chat:alice")
            log.mark_consolidated.assert_called_once_with("chat:alice", 2, 0)
        assert model.await_count == 1
        assert list(iter_sql_dump((reopened or member_db).db)) == before
    finally:
        if reopened is not None:
            reopened.close()


@pytest.mark.asyncio
async def test_v2_member_memory_extracts_an_over_budget_head_slice_by_slice(member_db, monkeypatch):
    """On the V2 member store: a non-final sub-slice of an over-budget
    head COMMITS (its receipt satisfies the source-total guard and the replay
    digest hashes the slice), the sub-offset advances, and the message marker
    stays put. Regression guard for the member-commit path, which the ordinary
    (V1) sub-chunking tests do not exercise.
    """
    from unittest.mock import AsyncMock, MagicMock

    from consolidation_lease_helpers import lease_aware_log

    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import _CONSOLIDATION_PROMPT_BUDGET_CHARS
    from kiro_crew.history_consolidation import HistoryConsolidator

    head = {"role": "user", "content": "h" * (_CONSOLIDATION_PROMPT_BUDGET_CHARS * 2)}
    # last_consolidated == 0: the over-budget head is the first unconsolidated
    # message — the exact scenario where a naive source_total==offset==0 would
    # trip apply_consolidation's `source_total < len(messages)` guard.
    marker = {"value": 0, "sub": 0}

    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = ([head], 1, 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)

    def _mark(key, offset, generation=None):
        marker["value"] = offset
        marker["sub"] = 0

    def _advance_sub(key, offset, sub_offset, generation):
        marker["sub"] = sub_offset

    log.mark_consolidated.side_effect = _mark
    log.advance_consolidation_sub_offset.side_effect = _advance_sub

    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    writer = HistoryConsolidator(log, memory, vector_store=member_db, migrated=True)
    writer._call_llm = AsyncMock(return_value={"history_entry": "Extracted a slice."})
    writer._note_failed_attempt = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.store_of_session", lambda *_: "alice-store")
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda *_: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=member_db))
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda **_: memory)
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", lambda **_: None)

    await writer._consolidate("chat:alice", include_history=True)

    # The slice committed to the member store without raising, the message
    # marker did NOT move past the head, and the durable sub-offset advanced.
    writer._note_failed_attempt.assert_not_awaited()
    assert marker["value"] == 0, "the whole over-budget head must not be marked consolidated"
    assert marker["sub"] > 0, "a non-final slice advances the durable sub-offset"
    assert "Extracted a slice" in member_db.read_editable_history()


def test_member_database_cannot_open_a_separate_index_or_migrate_global_files(member_db):
    facade = MemoryStore(
        workspace=member_db._db_path.parent, memory_version=2, vector_store=member_db
    )
    before = list(iter_sql_dump(member_db.db))
    with pytest.raises(ValueError, match="full-text search"):
        facade._get_db()
    with pytest.raises(ValueError, match="legacy learned files"):
        member_db.migrate_from_markdown()
    assert list(iter_sql_dump(member_db.db)) == before
    assert not (member_db._db_path.parent / "memory_index.db").exists()


@pytest.mark.parametrize("kind", ["fact", "directive", "episode"])
@pytest.mark.parametrize("change", ["content", "space"])
def test_member_backfill_rejects_late_content_or_model_space(member_db, monkeypatch, kind, change):
    from kiro_crew import memory_edit

    if kind == "fact":
        member_db.set_semantic("project.name", "aurora", 1, "user_explicit")
        identity = "key:project.name"
    elif kind == "directive":
        member_db.write_lesson("Review aurora before shipping", category="knowledge")
        identity = "key:" + member_db.get_lessons()[0]["key"]
    else:
        assert member_db.write_episodic("The aurora release was approved.", defer_embedding=True)
        identity = member_db.get_episodic_list(limit=1)[0]["id"]
    member_db._embedding_dim = 3
    member_db.reconcile_embedding_space("model-a", clear_when_unknown=True)

    def embed(text):
        if change == "space":
            # A second connection changes durable model space while inference runs.
            other = open_member_database(
                member_db._db_path, member_id="alice-id", store_id="alice-store", embedding_dim=3
            )
            try:
                other.reconcile_embedding_space("model-b", clear_when_unknown=True)
            finally:
                other.close()
        else:
            preview = memory_edit.preview_edit(
                member_db,
                "alice-store",
                b"synthetic-secret",
                {
                    "selection": {"query": {"q": "aurora", "kind": kind}},
                    "operation": {
                        "type": "replace_text",
                        "find": "aurora",
                        "replacement": "borealis",
                    },
                },
            )
            memory_edit.apply_edit(
                member_db, "alice-store", b"synthetic-secret", preview["preview_id"]
            )
        return [1.0, 0.0, 0.0]

    member_db.embed_fn = embed
    member_db.backfill_missing_embeddings(pace=False)
    row = member_db.db.execute("SELECT * FROM memory_items WHERE id=?", (identity,)).fetchone()
    assert row["embedding"] is None
    if change == "content":
        assert "borealis" in str(dict(row))
    else:
        assert member_db.recorded_embedding_space() == "model-b"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_restricted_consolidation_never_reads_transcript_or_opens_memory(
    member_db, monkeypatch, mode
):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
    from kiro_crew.history_consolidation import _CONSOLIDATION_REFUSED, HistoryConsolidator

    execution = ExecutionContext(
        "alice-id", MemoryStoreRef("alice-store", "alice-id"), "member", "kirocrew", mode
    )
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda _: execution)
    log = MagicMock()
    writer = HistoryConsolidator(log, MagicMock(), vector_store=member_db)
    writer._call_llm = AsyncMock()
    before = list(iter_sql_dump(member_db.db))
    assert await writer._consolidate("chat:alice") is _CONSOLIDATION_REFUSED
    log.get_metadata.assert_not_called()
    log.snapshot_for_consolidation.assert_not_called()
    writer._call_llm.assert_not_awaited()
    assert list(iter_sql_dump(member_db.db)) == before
