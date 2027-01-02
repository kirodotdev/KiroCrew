"""A read of many memory rows takes a few steps of SQLite and returns what a plain read returns.

SQLite's driver gives the interpreter lock away at every row it hands over, so a request that
reads a whole population row by row waits thousands of times while another thread computes.
Every reader is compared with ``execute(sql).fetchall()``: the same rows, in the same order,
with the same types, on generated rows and on each value one step cannot carry. The budgets
at the end count statements and rows for one new chat and for one recall, the first after a
start and a later one, because how often the driver releases the lock for a row differs
between the Python versions.
"""

from __future__ import annotations

import json
import random
import struct
from collections.abc import Iterator
from contextlib import closing
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import vector_memory as vm
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_recall_filters import RecallFilters, eligibility_share
from kiro_crew.skills import SkillsLoader
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import (
    episodic_search,
    fact_vectors,
    lessons,
    one_step_reads,
    semantic,
)

sqlite3 = vm.sqlite3

_COLUMNS = ("key", "body", "weight", "n", "updated_at", "embedding")
_ROWS = 50
_TEXTS = [
    *(None, "", "plain", "15", "1.5", "null", "quotes \" ' and \\ and /", "nul \x00 inside"),
    *("\x01\x1f\x7f\b\f\n\r\t", "line \u2028 end", "東京 café", "\U0001f600\uffff", "[1, null"),
    *('{"rule": "x", "n": 1e400}', '"\\ud800"', "long " * 3000),
]
_INTEGERS = [None, 0, 1, -1, 2**63 - 1, -(2**63)]
_REALS = [None, 0.0, -0.0, 1.0, 0.1, 0.5, 2.0**-10, 1 / 3, 0.7000000000000001, -0.25]
_VECTORS = [None, b"", b"\x00", b"a\x00\xff\xfe", bytes(range(256)), struct.pack("<8f", *range(8))]
_ALL = f"SELECT {', '.join(_COLUMNS)} FROM memory_rows"


def _values(rnd: random.Random, i: int) -> tuple:
    weight = rnd.choice([*_REALS, rnd.random(), rnd.random()])
    stamp = f"2026-01-0{rnd.randrange(1, 4)}"  # many rows share one
    return (
        f"k{rnd.choice(['a', 'é', '東', chr(0xFFFF), chr(0x1F600)])}{i}",
        *(rnd.choice(_TEXTS), weight, rnd.choice(_INTEGERS), stamp, rnd.choice(_VECTORS)),
    )


def _open(path: Path | str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _fill(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    conn.execute(
        "CREATE TABLE memory_rows "
        "(key TEXT, body TEXT, weight REAL, n INTEGER, updated_at TEXT, embedding BLOB)"
    )
    conn.executemany("INSERT INTO memory_rows VALUES (?, ?, ?, ?, ?, ?)", rows)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    with closing(_open()) as conn:
        rnd = random.Random(7)
        _fill(conn, [_values(rnd, i) for i in range(_ROWS)])
        yield conn


def _plain(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> str:
    """The rows of a plain read, spelled so that every type and every last bit shows."""
    return repr([dict(row) for row in conn.execute(sql, params).fetchall()])


_packed = one_step_reads.PackedRows(*_COLUMNS, real="weight", vector="embedding")


# ── The same rows ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("step", [1, 7, _ROWS, 2_000])
@pytest.mark.parametrize(
    ("sql", "params"),
    [
        (_ALL, ()),
        (_ALL + " ORDER BY updated_at DESC, key", ()),
        (_ALL + " WHERE n IS NOT ? ORDER BY updated_at DESC, key LIMIT ? OFFSET ?", (1, 30, 4)),
        (_ALL + " WHERE key = ?", ("absent",)),
    ],
)
def test_packed_rows_are_the_rows_of_a_plain_read(conn, monkeypatch, step, sql, params) -> None:
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", step)
    assert repr(_packed(conn, sql, params)) == _plain(conn, sql, params)
    assert not conn.in_transaction


@pytest.mark.parametrize("step", [1, 7, _ROWS, 2_000])
@pytest.mark.parametrize(
    ("where", "params"),
    [("1", ()), ("n IS NOT ? OR n = ?", (1, 1)), ("n IS NOT ?", (1,)), ("key = ?", ("absent",))],
)
def test_steps_by_rowid_give_the_rows_of_a_plain_read(conn, monkeypatch, step, where, params):
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", step)
    conn.execute("DELETE FROM memory_rows WHERE rowid % 5 = 0")
    for old, new in ((1, -9), (2, 0), (_ROWS - 1, 2**63 - 1)):
        conn.execute("UPDATE memory_rows SET rowid = ? WHERE rowid = ?", (new, old))
    reader = one_step_reads.PackedRows(*_COLUMNS, real="weight", vector="embedding", by_rowid=True)
    sql = f"{_ALL} WHERE {where}"
    assert repr(reader(conn, sql, params)) == _plain(conn, sql, params)
    assert not conn.in_transaction


@pytest.mark.parametrize("rowid", ["", "NULL AS rowid, "])
def test_steps_by_rowid_read_a_view_that_has_none(conn, rowid) -> None:
    """A named store keeps its facts behind a view. SQLite refuses a view's rowid, or, in
    some builds, reads it as NULL, which no step finds."""
    conn.execute(f"CREATE VIEW memory_view AS SELECT {rowid}* FROM memory_rows")
    reader = one_step_reads.PackedRows(*_COLUMNS, real="weight", vector="embedding", by_rowid=True)
    sql = f"SELECT {', '.join(_COLUMNS)} FROM memory_view WHERE n IS NOT ?"
    rows = reader(conn, sql, (1,))
    assert rows and repr(rows) == _plain(conn, sql, (1,))
    assert not conn.in_transaction


def test_every_weight_of_a_dense_sample_keeps_its_last_bit(conn) -> None:
    """Confidences and importances lie in [0, 1]; the hard ones are near 0."""
    rnd = random.Random(11)
    weights = [(1 + rnd.random()) / 2**power for power in range(1, 11) for _ in range(200)]
    conn.execute("DELETE FROM memory_rows")
    conn.executemany("INSERT INTO memory_rows (weight) VALUES (?)", [(w,) for w in weights])
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    assert [row["weight"] for row in _packed(conn, _ALL, ())] == weights
    assert _ALL not in seen, "the sample went row by row, so it proves nothing"


@pytest.mark.parametrize(
    ("column", "odd"),
    [
        *(("body", b"\x00"), ("body", b"{}"), ("body", b"\xff\xfe"), ("n", 1.5)),
        *(("weight", 1e-5), ("weight", 3.5), ("weight", float("inf"))),
        *(("weight", "heavy"), ("weight", b"\x01")),
        *(("embedding", "text"), ("embedding", ""), ("embedding", 7)),
    ],
)
def test_a_value_one_step_cannot_carry_sends_the_read_row_by_row(
    conn, monkeypatch, column, odd
) -> None:
    """The odd row comes after steps that went through, and no row comes twice."""
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", 9)
    conn.execute(f"UPDATE memory_rows SET {column} = ? WHERE rowid = 31", (odd,))
    assert repr(_packed(conn, _ALL, ())) == _plain(conn, _ALL)
    assert not conn.in_transaction
    texts = "SELECT key, body, n FROM memory_rows"
    assert repr(one_step_reads.text_rows("key", "body", "n")(conn, texts, ())) == _plain(
        conn, texts
    )


def test_text_that_is_not_utf_8_raises_what_a_plain_read_raises(conn) -> None:
    conn.execute("UPDATE memory_rows SET body = CAST(X'ff41' AS TEXT) WHERE rowid = 9")
    with pytest.raises(sqlite3.OperationalError) as plain:
        _plain(conn, _ALL)
    for reader in (_packed, one_step_reads.text_rows(*_COLUMNS)):
        with pytest.raises(sqlite3.OperationalError) as packed:
            reader(conn, _ALL, ())
        assert str(packed.value) == str(plain.value)
        assert not conn.in_transaction


def test_a_utf_16_database_keeps_the_bytes_of_its_vectors() -> None:
    rnd = random.Random(5)
    with closing(_open()) as conn:
        conn.execute("PRAGMA encoding = 'UTF-16le'")
        _fill(conn, [_values(rnd, i) for i in range(_ROWS)])
        assert repr(_packed(conn, _ALL, ())) == _plain(conn, _ALL)


# ── One state, and the connection left as it was ──────────────────────────────


def test_a_read_of_several_steps_sees_one_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", 10)
    rnd = random.Random(3)
    with (
        closing(_open(tmp_path / "rows.db")) as conn,
        closing(_open(tmp_path / "rows.db")) as other,
    ):
        conn.execute("PRAGMA journal_mode = WAL")
        _fill(conn, [_values(rnd, i) for i in range(_ROWS)])
        before = [row[0] for row in conn.execute("SELECT key FROM memory_rows")]

        def collect(rows) -> list:
            first = next(rows)
            other.execute("DELETE FROM memory_rows WHERE rowid % 2 = 0")
            return [first, *rows]

        assert [row["key"] for row in _packed(conn, _ALL, (), collect)] == before
        assert len(_packed(conn, _ALL, ())) == _ROWS / 2


@pytest.mark.parametrize("odd", [None, b"\x00"])
def test_a_read_inside_a_transaction_leaves_it_open(conn, monkeypatch, odd) -> None:
    """It sees the rows that transaction wrote, whether it takes steps or goes row by row."""
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", 9)
    conn.execute("BEGIN")
    conn.execute("INSERT INTO memory_rows (key, body) VALUES ('uncommitted', ?)", (odd,))
    rows = _packed(conn, _ALL, ())
    assert rows[-1]["key"] == "uncommitted" and len(rows) == _ROWS + 1
    assert conn.in_transaction
    conn.execute("ROLLBACK")
    assert len(_packed(conn, _ALL, ())) == _ROWS


@pytest.mark.parametrize("odd_at", [None, 1, 20, _ROWS])
def test_a_collector_gets_every_row_once(conn, monkeypatch, odd_at) -> None:
    """What it made of the first steps is dropped when a later step cannot be carried."""
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", 7)
    if odd_at is not None:
        conn.execute("UPDATE memory_rows SET body = ? WHERE rowid = ?", (b"\x00", odd_at))
    collected: list[list[dict]] = []

    def collect(rows) -> list:
        collected.append([])
        for row in rows:
            collected[-1].append(row)
        return collected[-1]

    assert repr(_packed(conn, _ALL, (), collect)) == _plain(conn, _ALL)
    assert len(collected) == (1 if odd_at is None else 2)
    assert not conn.in_transaction


def test_a_collector_that_raises_ends_the_transaction(conn) -> None:
    def collect(rows) -> list:
        raise LookupError(next(iter(rows))["key"])

    with pytest.raises(LookupError):
        _packed(conn, _ALL, (), collect)
    assert not conn.in_transaction


def test_an_interrupt_ends_the_read(conn) -> None:
    """``close()`` interrupts a read and waits for its connection, so no second read starts."""
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    conn.set_progress_handler(lambda: 1, 1)
    for reader in (_packed, one_step_reads.text_rows(*_COLUMNS)):
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            reader(conn, _ALL, ())
    assert _ALL not in seen
    conn.set_progress_handler(None, 1)
    assert not conn.in_transaction


# ── The store's reads ─────────────────────────────────────────────────────────

_DIM = 8
_WORDS = ["deploy", "pipeline", "memory", "recall", "rust", "python", "tokyo", "café", "東京"]
_LESSONS_AS_STORED = (
    "SELECT key, value_json, confidence, source, created_at, updated_at, is_deleted, embedding "
    "FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%' "
)


def _vector(rnd: random.Random) -> bytes:
    values = [rnd.randrange(-8, 9) / 8 for _ in range(_DIM)]
    return struct.pack(f"<{_DIM}f", *values)


def _sentence(rnd: random.Random, i: int) -> str:
    return f"{' '.join(rnd.choice(_WORDS) for _ in range(6))} number {i}"


def _put_fact(store: VectorMemoryStore, rnd: random.Random, key: str, value: object, **odd) -> None:
    """One row of ``semantic_memory``; lessons and preferences live there too."""
    stamp = f"2026-01-{rnd.randrange(1, 28):02d}T00:00:00+00:00"
    row = {
        **{"key": key, "value_json": json.dumps(value, ensure_ascii=False), "source": "tool"},
        **{"confidence": rnd.random(), "created_at": stamp, "updated_at": stamp},
        **{"is_deleted": 0, "embedding": _vector(rnd), **odd},
    }
    store.db.execute(
        f"INSERT INTO semantic_memory ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )


def _lesson(rnd: random.Random, i: int, **fields: str) -> dict:
    return {"rule": f"Always {_sentence(rnd, i)}", "category": "tool", "negative": "", **fields}


def _store(tmp_path: Path, n: int, name: str = "mem.db") -> VectorMemoryStore:
    """*n* lessons, preferences, facts and episodes, with the rows a reader has to leave out."""
    store = VectorMemoryStore(db_path=tmp_path / name, embedding_dim=_DIM)
    store.init()
    store.embed_fn = lambda _text, *_a, **_k: [0.5, -0.5, 0.25, 0.0, 0.0, 0.5, 0.0, 0.125]
    rnd = random.Random(21)
    for i in range(n):
        _put_fact(store, rnd, f"lesson.{rnd.randrange(16**12):012x}", _lesson(rnd, i))
        _put_fact(store, rnd, f"pref.topic_{i}", _sentence(rnd, i))
        _put_fact(store, rnd, f"project.item_{i}.fact", _sentence(rnd, i))
        made = f"2026-02-{rnd.randrange(1, 28):02d}T00:00:00+00:00"
        store.db.execute(
            "INSERT INTO episodic_memories (id, conversation_id, text, embedding, tags, "
            "importance, created_at, last_accessed_at, is_deleted) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                *(f"e{i:05d}", f"c{i % 9}", _sentence(rnd, i), _vector(rnd), '["work"]'),
                *(rnd.random(), made, None if i % 3 else made, int(i % 7 == 6)),
            ),
        )
    _put_fact(store, rnd, "lesson.deleted", _lesson(rnd, n), is_deleted=1)
    _put_fact(store, rnd, "lesson.no_vector", _lesson(rnd, n), embedding=None)
    _put_fact(store, rnd, "lesson.old_width", _lesson(rnd, n), embedding=b"\x00" * 12)
    _put_fact(store, rnd, "lesson.scoped", _lesson(rnd, n, repo_scope="src/other"))
    _put_fact(store, rnd, "lesson.unreadable", None, value_json="{not json")
    for name in ("lesson.東京", "lesson.é", "lesson." + chr(0xFFFF), "lesson." + chr(0x1F600)):
        _put_fact(store, rnd, name, _lesson(rnd, n), updated_at="2026-01-09T00:00:00+00:00")
    store.db.commit()
    return store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[VectorMemoryStore]:
    store = _store(tmp_path, 40)
    yield store
    store.close()


@pytest.mark.parametrize("step", [3, 2_000])
def test_lessons_come_in_the_order_sqlite_gives(store, monkeypatch, step) -> None:
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", step)
    newest = _LESSONS_AS_STORED + "ORDER BY updated_at DESC, key"
    assert repr(store.get_lessons()) == _plain(store.db, newest)
    for limit, offset in [(1, 0), (5, 0), (5, 4), (500, 0), (5, 400)]:
        want = _plain(store.db, newest + " LIMIT ? OFFSET ?", (limit, offset))
        assert repr(store.get_lessons(limit=limit, offset=offset)) == want
    by_key = _LESSONS_AS_STORED + "AND key > ? ORDER BY key LIMIT ?"
    for after, limit in [("", 7), ("lesson.8", 7), ("lesson.東京", 7), ("", None)]:
        want = _plain(store.db, by_key, (after, -1 if limit is None else limit))
        assert repr(store.get_lessons(limit=limit, after_key=after)) == want


def test_episodes_by_id_are_the_stored_rows(store, monkeypatch) -> None:
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", 3)
    asked = [f"e{i:05d}" for i in range(0, 40, 2)] + ["absent"]
    got = store._get_episodic_batch(asked)
    columns = "id, conversation_id, text, tags, importance, created_at, last_accessed_at"
    want = store.db.execute(
        f"SELECT {columns} FROM episodic_memories WHERE is_deleted = 0 ORDER BY id"
    )
    assert repr(got) == repr({row["id"]: dict(row) for row in want if row["id"] in asked})


@pytest.mark.parametrize("least", [1, 10_000], ids=["matrix", "on the rows"])
@pytest.mark.parametrize("step", [7, 2_000])
def test_the_resident_sets_hold_the_stored_rows(store, monkeypatch, step, least) -> None:
    monkeypatch.setattr(one_step_reads, "STEP_ROWS", step)
    monkeypatch.setattr(fact_vectors, "MIN_ROWS", least)
    facts = store._semantic_scoring_set()
    want = [dict(row) for row in store.db.execute(semantic._SCORING_SELECT)]
    assert [facts.row(i) for i in range(len(facts.rows))] == want
    assert (facts.vectors is None) is (least > 1)

    episodes = store._episodic_scoring_set(_DIM)
    want = [dict(row) for row in store.db.execute(episodic_search._EPISODIC_SCORING_SELECT)]
    assert not store.db.in_transaction
    assert episodes.ids == [row["id"] for row in want]
    assert episodes.matrix.tobytes() == b"".join(row["embedding"] for row in want)
    assert episodes.importance.tolist() == [row["importance"] for row in want]
    assert episodes.text_lens.tolist() == [row["text_len"] for row in want]
    assert episodes.tag_sets == [frozenset({"work"})] * len(want)
    made = [vm.datetime.fromisoformat(row["created_at"]).timestamp() for row in want]
    assert episodes.created_ts.tolist() == made


def _only_lessons(tmp_path: Path, values: list[str]) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "few.db", embedding_dim=_DIM)
    store.init()
    rnd = random.Random(2)
    for i, value in enumerate(values):
        _put_fact(store, rnd, f"lesson.{i:03d}", None, value_json=value)
    store.db.commit()
    return store


@pytest.mark.parametrize("unreadable", [0, 3, lessons._FIRST_LESSONS, 20])
@pytest.mark.parametrize("good", [True, False])
def test_one_lesson_that_renders_is_found_behind_any_that_do_not(
    tmp_path: Path, unreadable: int, good: bool
) -> None:
    rows = ["{not json"] * unreadable + [json.dumps({"rule": "Always test", "category": "tool"})]
    with closing(_only_lessons(tmp_path, rows if good else rows[:-1])) as store:
        assert store.has_any_lesson() is good


# ── What one request takes from SQLite ────────────────────────────────────────


#: What one new chat and one recall may take, with room for a setting or two more. A read
#: that goes row by row again costs one row for each of the 400 records.
_MOST_STATEMENTS, _MOST_ROWS = 45, 30
#: The statements the first request may take on top, to read the resident sets.
_MOST_TO_LOAD = 20


@pytest.fixture
def counts(monkeypatch) -> SimpleNamespace:
    """Statements run and rows handed over, on every connection opened from here on."""
    counts = SimpleNamespace(statements=0, rows=0)

    class Cursor(sqlite3.Cursor):
        def execute(self, *args):
            counts.statements += 1
            return super().execute(*args)

        def _handed(self, rows: list) -> list:
            counts.rows += len(rows)
            return rows

        def fetchone(self):
            row = super().fetchone()
            counts.rows += row is not None
            return row

        def fetchmany(self, *args):
            return self._handed(super().fetchmany(*args))

        def fetchall(self):
            return self._handed(super().fetchall())

        def __next__(self):
            row = super().__next__()
            counts.rows += 1
            return row

    class Connection(sqlite3.Connection):
        def cursor(self, factory=Cursor):
            return super().cursor(factory)

        def execute(self, *args):
            return self.cursor().execute(*args)

    connect = sqlite3.connect
    monkeypatch.setattr(
        sqlite3, "connect", lambda *args, **kw: connect(*args, **{"factory": Connection, **kw})
    )
    return counts


_QUESTION = "how do I deploy the memory pipeline in tokyo"


def _new_chat(tmp_path: Path, store: VectorMemoryStore):
    """Builds the first message of one more new chat with each call."""
    memory = MemoryStore(workspace=tmp_path / "workspace")
    memory.vector_store = store
    builder = ContextBuilder(
        memory=memory,
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
        bot_name="Kiro",
    )
    chats = iter(range(99))

    def build() -> str:
        key = f"dashboard:chat-{next(chats)}"
        return builder.build_message(
            _QUESTION, True, session_key=key, provider_type="kiro", interactive=True
        )[0]

    return build


def _spent(counts: SimpleNamespace, work, *, first: bool) -> tuple[int, int]:
    """What *work* takes, the first time or after it."""
    if not first:
        work()
    counts.statements = counts.rows = 0
    assert work()
    return counts.statements, counts.rows


@pytest.mark.parametrize("when", ["first after a start", "later", "over the byte budget"])
@pytest.mark.parametrize("request_of", ["new chat", "recall"])
def test_a_request_takes_as_few_rows_from_a_large_store_as_from_a_small_one(
    tmp_path: Path, counts, monkeypatch, request_of: str, when: str
) -> None:
    """The first request reads the resident sets; over the budget every request does."""
    if when == "over the byte budget":
        monkeypatch.setattr(vm, "_semantic_scoring_max_bytes", lambda: 1)
        monkeypatch.setattr(vm, "_EPISODIC_SCORING_MAX_BYTES", 1)
    first = when == "first after a start"
    spent = []
    for n in (60, 400):
        with closing(_store(tmp_path, n, f"{n}.db")) as store:
            if request_of == "new chat":
                work = _new_chat(tmp_path / str(n), store)
            else:
                work = partial(store.recall, _QUESTION, cap=3000)
            spent.append(_spent(counts, work, first=first))
    (statements, rows), (more_statements, more_rows) = spent
    assert more_rows <= rows + 5 and more_statements <= statements + 4, spent
    assert more_rows <= _MOST_ROWS, spent
    assert more_statements <= _MOST_STATEMENTS + first * _MOST_TO_LOAD, spent


def test_a_recall_counts_the_lessons_it_read_for_its_block(
    tmp_path: Path, store, monkeypatch
) -> None:
    """The total is the one a separate count finds, and the lessons are read once."""
    reads: list[str] = []
    fetch = store._fetch_all_locked

    def watched(sql, *args, **kwargs):
        reads.append(sql)
        return fetch(sql, *args, **kwargs)

    monkeypatch.setattr(store, "_fetch_all_locked", watched)
    repository = tmp_path / "repository"
    (repository / "src" / "other").mkdir(parents=True)
    totals = []
    for project in (None, repository):
        reads.clear()
        totals.append(store.recall(_QUESTION, cap=3000, project_dir=project)["lessons_count"])
        assert len([sql for sql in reads if "key LIKE 'lesson.%'" in sql]) == 1
        assert totals[-1] == lessons.count_session_lessons(store, project)
    assert totals[1] == totals[0] + 1 > 40, "the scoped lesson counts in its repository only"
    found = store.recall(_QUESTION, cap=3000, filters=RecallFilters(kind="fact"))
    assert found["lessons_count"] == lessons.count_session_lessons(store, None)
    assert found["lessons_context"] == ""


def test_a_block_that_left_pinned_lessons_out_does_not_give_the_total(store) -> None:
    pinned = frozenset(row["key"] for row in store.get_lessons()[:5])
    with eligibility_share(store):
        store.get_lessons_context(_QUESTION, cap=900, exclude_keys=pinned)
        left_out = lessons.count_session_lessons(store, None)
    assert left_out == lessons.count_session_lessons(store, None)
