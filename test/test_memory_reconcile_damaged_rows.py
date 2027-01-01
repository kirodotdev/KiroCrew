"""A hand-damaged memory row costs only itself: the store opens and every other lesson works.

Two faults made one damaged row fail far more than that row:

* The metadata journal (``memory_record_metadata``) wrote each row as JSON, and JSON
  has no bytes type, so a BLOB where text belongs raised "Object of type bytes is not
  JSON serializable" in the open-time reconcile: Global memory never opened and every
  new chat failed. No text stands for the bytes faithfully, so such a row is left out
  (``binary_columns``): of the journal, the lesson reads, consolidation and the Records
  list, and the row itself is never changed until a person repairs it.
* The lesson read paths each decoded ``value_json`` with their own ``except`` list,
  and most let ``RecursionError`` (a value nested past the interpreter's limit)
  through, so a chat start's population check, a lesson write and the dashboard's
  lesson list raised. Every lesson read goes through
  ``lesson_value_decode.decode_lesson_value``.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import memory_edit
from kiro_crew import memory_reconcile_child as child
from kiro_crew import memory_record_metadata as meta
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers import cron
from kiro_crew.history_consolidation_memory import _semantic_snapshot, _semantic_snapshot_in_pages
from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
from kiro_crew.testing.wait import default_timeout
from kiro_crew.vector_memory import VectorMemoryStore

GOOD = "Always run the formatter before you commit"
BAD = "Never force push to a shared branch"
DEEP = "[" * 100_000 + "]" * 100_000

#: A BLOB in a lesson row, and a phrase delete_lesson finds that row by.
BINARY_CASES = [
    pytest.param("value_json", b"\xff\xfe not text", "not text", id="value-not-utf8"),
    pytest.param(
        "value_json", b'"Keep lessons in sync."', "lessons in sync", id="value-json-bytes"
    ),
    pytest.param("source", b"\xff", "force push", id="other-column"),
    pytest.param("updated_at", b"\xff", "force push", id="timestamp"),
    pytest.param("confidence", b"\x01", "force push", id="confidence"),
]
FULL = pytest.mark.parametrize("full", [False, True], ids=["noted-row", "full-pass"])


async def _run_inline(fn, *args, **kwargs):
    return fn(*args, **kwargs)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "memory.db"


@pytest.fixture
def in_process(monkeypatch):
    """Run the full pass in this process; the child is covered by its own test below."""
    monkeypatch.setattr(child, "run_full_pass_in_child", lambda *_a, **_k: False)


def _raw(path, *statements):
    db = sqlite3.connect(path)
    try:
        for sql, params in statements:
            db.execute(sql, params)
        db.commit()
    finally:
        db.close()


def _seed_lessons(path, *rules: str) -> str:
    """The lessons *rules* (GOOD and BAD by default); returns the key of the last one."""
    store = VectorMemoryStore(db_path=path)
    store.init()
    try:
        for rule in rules or (GOOD, BAD):
            store.write_lesson(rule)
        last = (rules or (GOOD, BAD))[-1]
        return next(r["key"] for r in store.get_lessons() if last in r["value_json"])
    finally:
        store.close()


def _damage(path, key: str, column: str, value: object, *, full: bool) -> None:
    """Write *value* into *column* of the row *key*; *full* also drops the reconcile marker."""
    statements = [(f"UPDATE semantic_memory SET {column} = ? WHERE key = ?", (value, key))]
    if full:
        statements.append(("DELETE FROM memory_reconcile_state", ()))
    _raw(path, *statements)


def _open(path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=path)
    store.init()
    return store


def _revisions(path, record_id: str) -> list[dict]:
    db = sqlite3.connect(path)
    try:
        rows = db.execute(
            "SELECT before_json, after_json FROM memory_revisions WHERE record_id = ? "
            "AND status = 'accepted' ORDER BY id",
            (record_id,),
        ).fetchall()
    finally:
        db.close()
    return [
        {"before": json.loads(b) if b else None, "after": json.loads(a) if a else None}
        for b, a in rows
    ]


def _latest_snapshot(path, key: str) -> dict:
    revisions = _revisions(path, meta.record_id_for("directive", key))
    assert revisions and revisions[-1]["after"]
    return revisions[-1]["after"]


def _stored(path, table: str, pk: str, ident: str, column: str) -> tuple[str, object]:
    db = sqlite3.connect(path)
    try:
        return db.execute(
            f"SELECT typeof({column}), {column} FROM {table} WHERE {pk} = ?", (ident,)
        ).fetchone()
    finally:
        db.close()


def _binary_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == meta.__name__ and "holding binary data" in r.getMessage()
    ]


def _stored_value(path, key: str) -> str:
    db = sqlite3.connect(path)
    try:
        return db.execute(
            "SELECT value_json FROM semantic_memory WHERE key = ?", (key,)
        ).fetchone()[0]
    finally:
        db.close()


# ── a row holding a BLOB where text belongs is left out, and left as it is ───


@FULL
@pytest.mark.parametrize(("column", "value", "_phrase"), BINARY_CASES)
def test_a_binary_lesson_row_is_left_out_and_the_store_opens(
    path, caplog, in_process, full, column, value, _phrase
):
    bad_key = _seed_lessons(path)
    record_id = meta.record_id_for("directive", bad_key)
    journalled = _revisions(path, record_id)
    _damage(path, bad_key, column, value, full=full)

    with caplog.at_level(logging.WARNING, logger=meta.__name__):
        store = _open(path)  # raised TypeError: Object of type bytes is not JSON serializable
    try:
        for context in (store.get_lessons_context(), store.get_lessons_context(background=True)):
            assert GOOD in context and BAD not in context and "in sync" not in context
        assert bad_key not in [row["key"] for row in store.get_lessons()]
        assert len(store.get_lessons()) == store.count_lessons() == 1
        assert store.has_any_lesson()
    finally:
        store.close()

    # Not journalled and not changed: the journal still holds the row as it was written.
    assert _revisions(path, record_id) == journalled
    assert _stored(path, "semantic_memory", "key", bad_key, column) == ("blob", value)
    warnings = _binary_warnings(caplog)
    assert len(warnings) == 1 and bad_key in warnings[0] and f"({column})" in warnings[0]
    assert value.decode("latin-1") not in warnings[0]  # names the row, never its value


def test_a_named_store_with_a_lesson_that_is_not_utf8_opens(tmp_path, monkeypatch, in_process):
    """Its ``semantic_memory`` is a view, so the value is stored in ``memory_items``."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = tmp_path / "memory_stores" / "team" / "memory.db"
    path.parent.mkdir(parents=True)
    bad_key = _seed_lessons(path)
    damage = "UPDATE memory_items SET value_json = CAST(? AS TEXT) WHERE key = ?"
    _raw(path, (damage, (b'"never \xff force push"', bad_key)))

    store = _open(path)
    try:
        assert GOOD in store.get_lessons_context() and store.count_lessons() == 1
    finally:
        store.close()


@FULL
@pytest.mark.parametrize("column", ["value_json", "source", "updated_at"])
def test_a_lesson_that_is_not_utf8_costs_only_its_own_row(path, caplog, in_process, full, column):
    bad_key, damaged = _seed_lessons(path), b'"never \xff force push"'
    _damage(path, bad_key, column, damaged, full=full)
    as_text = f"UPDATE semantic_memory SET {column} = CAST({column} AS TEXT) WHERE key = ?"
    _raw(path, (as_text, (bad_key,)))

    with caplog.at_level(logging.WARNING, logger=meta.__name__):
        store = _open(path)  # raised OperationalError: Could not decode to UTF-8 column
    try:
        assert GOOD in store.get_lessons_context()
        assert bad_key not in [row["key"] for row in store.get_lessons()]
        assert len(store.get_lessons()) == store.count_lessons() == 1
    finally:
        store.close()

    assert _stored(path, "semantic_memory", "key", bad_key, column) == ("blob", damaged)
    (warning,) = _binary_warnings(caplog)
    assert bad_key in warning and f"({column})" in warning and "never" not in warning


def test_a_damaged_lesson_vector_is_cleared_and_the_lesson_stays(path, caplog, in_process):
    """As a BLOB the bytes would be read as float32 values and scored."""
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "embedding", b"\xff" * 16, full=True)
    _raw(path, ("UPDATE semantic_memory SET embedding = CAST(embedding AS TEXT)", ()))

    with caplog.at_level(logging.WARNING, logger=meta.__name__):
        store = _open(path)
    try:
        assert BAD in store.get_lessons_context() and store.count_lessons() == 2
    finally:
        store.close()
    assert _stored(path, "semantic_memory", "key", bad_key, "embedding") == ("null", None)
    assert [r for r in caplog.records if "cleared 1 damaged lesson vector" in r.getMessage()]


@pytest.mark.parametrize("nested", [False, True], ids=["own-transaction", "callers-transaction"])
def test_a_lesson_journalled_before_the_damaged_one_is_still_counted_and_named(
    path, caplog, nested
):
    """The pass that met the damage had adopted it already; the second one reports it."""
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "value_json", b"\xff", full=True)
    _raw(
        path,
        ("UPDATE semantic_memory SET value_json = CAST(value_json AS TEXT)", ()),
        ("DELETE FROM memory_revisions", ()),
        ("DELETE FROM memory_record_meta", ()),
    )
    db = sqlite3.connect(path)
    try:
        with caplog.at_level(logging.WARNING, logger=meta.__name__), db:
            if nested:  # as ``kirocrew doctor --reconcile-memory`` runs it
                db.execute("BEGIN IMMEDIATE")
            assert meta.reconcile(db, full=True) == 1
    finally:
        db.close()
    assert [r for r in caplog.records if "adopted 1 lesson(s)" in r.getMessage()]


def test_another_database_error_is_raised_as_it_is():
    db = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            meta.reconcile(db)
    finally:
        db.close()


@pytest.mark.parametrize("value", [b"", b"0", b"\xef\xbb\xbf"], ids=["empty", "zero", "bom"])
def test_a_binary_deleted_flag_leaves_the_row_out_of_the_journal(path, in_process, value):
    """SQL reads ``is_deleted = 0``, which a BLOB never equals; the journal is not asked."""
    bad_key = _seed_lessons(path)
    record_id = meta.record_id_for("directive", bad_key)
    journalled = _revisions(path, record_id)
    _damage(path, bad_key, "is_deleted", value, full=True)
    store = _open(path)
    try:
        assert bad_key not in [row["key"] for row in store.get_lessons()]
        assert GOOD in store.get_lessons_context() and BAD not in store.get_lessons_context()
    finally:
        store.close()
    assert _revisions(path, record_id) == journalled
    assert _stored(path, "semantic_memory", "key", bad_key, "is_deleted") == ("blob", value)


@FULL
def test_a_repaired_row_is_journalled_and_read_again(path, caplog, in_process, full):
    bad_key = _seed_lessons(path)
    written = _stored_value(path, bad_key)
    _damage(path, bad_key, "value_json", b"\xff\xfe not text", full=full)
    _open(path).close()
    # The person rewrites the column as text: the change-noting trigger notes it.
    _damage(path, bad_key, "value_json", written + " ", full=full)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=meta.__name__):
        store = _open(path)
    try:
        assert BAD in store.get_lessons_context()
    finally:
        store.close()
    assert _latest_snapshot(path, bad_key)["value_json"] == written + " "
    assert not _binary_warnings(caplog)


@pytest.mark.parametrize("written", ["before-the-open", "while-open"])
@pytest.mark.parametrize(("column", "value", "phrase"), BINARY_CASES)
def test_a_lesson_delete_leaves_a_binary_row_alone(
    path, in_process, column, value, phrase, written
):
    bad_key = _seed_lessons(path)
    if written == "before-the-open":
        _damage(path, bad_key, column, value, full=False)
    store = _open(path)
    try:
        if written == "while-open":
            _damage(path, bad_key, column, value, full=False)
        # The delete scan never meets the row, so it cannot fail journalling it.
        assert store.delete_lesson(phrase) is False
        assert store.delete_lesson("formatter") is True
        assert store.get_lessons() == []
    finally:
        store.close()
    assert _stored(path, "semantic_memory", "key", bad_key, column) == ("blob", value)


def test_a_binary_episode_is_left_out_of_the_journal(path, caplog, in_process):
    _seed_lessons(path)
    _raw(
        path,
        (
            "INSERT INTO episodic_memories (id, text, created_at) VALUES ('e1', ?, '2026-01-01')",
            (b"\xff episode",),
        ),
        ("DELETE FROM memory_reconcile_state", ()),
    )
    with caplog.at_level(logging.WARNING, logger=meta.__name__):
        _open(path).close()
    assert _revisions(path, meta.record_id_for("episode", "e1")) == []
    assert _stored(path, "episodic_memories", "id", "e1", "text") == ("blob", b"\xff episode")
    assert any("'e1' (text)" in warning for warning in _binary_warnings(caplog))


def test_the_child_pass_leaves_a_binary_row_out(path):
    bad_key = _seed_lessons(path)
    journalled = _revisions(path, meta.record_id_for("directive", bad_key))
    _damage(path, bad_key, "value_json", b"\xff", full=True)
    # Half the test's own timeout, so a stalled child fails here and is joined.
    assert child.run_full_pass_in_child(str(path), timeout=default_timeout()) is True
    assert _stored(path, "semantic_memory", "key", bad_key, "value_json") == ("blob", b"\xff")
    assert _revisions(path, meta.record_id_for("directive", bad_key)) == journalled


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("column", "value"),
    [("value_json", b"\xff\xfe not text"), ("confidence", b"\x01"), ("key", b"lesson.blob")],
)
async def test_consolidation_leaves_a_binary_row_out(path, in_process, column, value):
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, column, value, full=False)
    store = _open(path)
    try:
        _, _, rows, entries = await _semantic_snapshot(
            logging.getLogger(__name__), store, private_policy=False, run_pool=_run_inline
        )
    finally:
        store.close()
    assert len(rows) == len(entries) == 1
    json.dumps(entries)  # raised TypeError: Object of type bytes is not JSON serializable
    assert entries[0]["value_json"] == GOOD


@pytest.mark.parametrize("vectors", [False, True], ids=["newest", "relevance"])
def test_the_consolidation_walk_ends_at_a_binary_key_without_repeating(path, in_process, vectors):
    """SQLite orders a BLOB after every text value, so no text row follows it."""
    _seed_lessons(path, GOOD, BAD, "Pin every dependency version", "Write the test first")
    store = _open(path)
    try:
        keys = sorted(row["key"] for row in store.get_lessons())
        assert len(keys) == 4
        store.db.execute("UPDATE semantic_memory SET key = ? WHERE key = ?", (b"z", keys[1]))
        store.db.commit()
        walked = _semantic_snapshot_in_pages(store, 1, vectors=vectors)
    finally:
        store.close()
    assert [row["key"] for row in walked] == [keys[0], *keys[2:]]


def test_the_records_list_leaves_a_binary_row_out(path, in_process):
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "source", b"\xff", full=False)
    store = _open(path)
    try:
        for facets in (False, True):
            body = memory_edit.list_records(store, {}, facets=facets)
            json.dumps(body)  # raised TypeError while hashing the row for its revision
            ids = [entry["id"] for entry in body["entries"]]
            assert bad_key not in ids and any(i.startswith("lesson.") for i in ids)
    finally:
        store.close()


async def _list_lessons(store: VectorMemoryStore) -> tuple[int, dict]:
    request = MagicMock()
    request.app = {"state": MagicMock()}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    request.query = {}
    with (
        patch.object(cron, "_blocks_reads_session", return_value=False),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=(None, None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=store)),
        patch.object(
            cron.ContextBuilder, "get_memory_for", return_value=MagicMock(vector_store=store)
        ),
        patch.object(cron, "_get_active_workspace", return_value="default"),
        patch.object(cron, "_sel", return_value=MagicMock()),
    ):
        resp = await cron.api_lessons(request)
    return resp.status, json.loads(resp.text)


@pytest.mark.asyncio
@FULL
async def test_a_binary_timestamp_does_not_break_the_lessons_page(path, in_process, full):
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "updated_at", b"\xff", full=full)
    store = _open(path)
    try:
        status, body = await _list_lessons(store)  # raised TypeError: bytes in json_response
    finally:
        store.close()
    assert status == 200
    assert [row["rule"] for row in body["lessons"]] == [GOOD]


# ── every lesson read skips a row that does not decode ───────────────────────


@pytest.mark.parametrize(
    "stored",
    ["not json", b"\x80 not text", DEEP, 7],
    ids=["not-json", "blob-not-utf8", "nested-past-the-limit", "not-text"],
)
def test_decode_lesson_value_answers_unreadable_and_never_raises(stored):
    assert decode_lesson_value(stored) is UNREADABLE


def test_decode_lesson_value_reads_text_and_no_blob():
    assert decode_lesson_value('"rule"') == "rule"
    assert decode_lesson_value('{"rule": "r"}') == {"rule": "r"}
    assert decode_lesson_value("null") is None  # a stored null is not UNREADABLE
    # A BLOB is a row edited by hand and is left out, even when its bytes are JSON.
    assert decode_lesson_value(b'{"rule": "r"}') is UNREADABLE


@FULL
def test_a_lesson_value_nested_past_the_limit_costs_only_its_own_row(path, in_process, full):
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "value_json", DEEP, full=full)

    store = _open(path)  # raised RecursionError while searching the value for email addresses
    try:
        assert GOOD in store.get_lessons_context()
        assert store.has_any_lesson()
        assert store.has_any_decodable_lesson()
        # The write scan decodes every lesson in scope; it raised RecursionError.
        assert store.write_lesson("Prefer small reviewable pull requests")
        assert store.delete_lesson("formatter")
    finally:
        store.close()


@pytest.mark.parametrize("value", [DEEP, b"\x80 not text"], ids=["nested-past-the-limit", "blob"])
def test_a_store_whose_only_lesson_is_damaged_reads_as_holding_none(path, in_process, value):
    """The population checks decide which store answers a chat start; they raised here."""
    key = _seed_lessons(path, BAD)
    _damage(path, key, "value_json", value, full=False)
    store = _open(path)
    try:
        assert store.has_any_lesson() is False
        assert store.has_any_decodable_lesson() is False
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [DEEP, b"\x80 not text"], ids=["nested-past-the-limit", "blob"])
async def test_the_dashboard_lesson_list_skips_a_damaged_row(path, in_process, value):
    bad_key = _seed_lessons(path)
    _damage(path, bad_key, "value_json", value, full=False)
    store = _open(path)
    try:
        status, body = await _list_lessons(store)  # raised RecursionError / UnicodeDecodeError
    finally:
        store.close()
    assert status == 200
    assert [row["rule"] for row in body["lessons"]] == [GOOD]
