"""``memory_verdicts``: what ``memory_rate`` writes, and that recall ranks nothing by it.

RFC ``docs/request-for-change/rfc-recall-reinforces.md``, section 11, row P1. Every
test of that row that is about the table is here by name; the refusals and the
tool's reply are in ``test_memory_rate_route.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone

import pytest
from memory_verdict_keys_helpers import _fixed_version_keys  # noqa: F401 -- autouse

from kiro_crew import memory_verdicts as mv
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard import member_memory_records as records
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database

DAY = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)


def _open_v2(path):
    create_member_database(path, member_id="alice", store_id="member-alice")
    return open_member_database(path, member_id="alice", store_id="member-alice")


@pytest.fixture
def v2(tmp_path):
    store = _open_v2(tmp_path / "member-alice" / "memory.db")
    try:
        assert store.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
        assert store.set_semantic("project.db2", "postgres 14", 0.9, "user_explicit") is None
        assert store.write_episodic("Moved the nightly postgres build to a new runner.")
        mv.ensure_key(store)
        yield store
    finally:
        store.close()


@pytest.fixture
def v1(tmp_path):
    store = VectorMemoryStore(db_path=tmp_path / "v1.db")
    store.init()
    try:
        assert store.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
        assert store.write_episodic("Moved the nightly postgres build to a new runner.")
        mv.ensure_key(store)
        yield store
    finally:
        store.close()


def _episode(store) -> str:
    return str(
        store.db.execute("SELECT id FROM episodic_memories WHERE is_deleted = 0").fetchone()[0]
    )


def _rows(store) -> dict[str, dict]:
    with store._db_lock:
        if not mv._exists(store.db):
            return {}
        cursor = store.db.execute(f"SELECT {', '.join(mv._COLUMNS)} FROM memory_verdicts")
        return {row[0]: dict(zip(mv._COLUMNS, row)) for row in cursor.fetchall()}


def _scores(store, query: str = "project db postgres nightly build") -> list[tuple]:
    """Every row recall returns for *query*, with each score it reports, in order."""
    result = store.recall(query, cap=3000)
    retrieval = result.get("retrieval") or {}
    return [
        (group, row.get("id"), row.get("score"), (row.get("retrieval") or {}).get("cosine"))
        for group in ("facts", "episodes")
        for row in retrieval.get(group) or ()
    ]


# ---- the P1 row, by name ----------------------------------------------------------


def test_a_rating_writes_one_row(v2):
    assert mv.rate(v2, "key:project.db", "helped", now=DAY) == {"outcome": mv.RATED}
    rows = _rows(v2)
    assert list(rows) == ["key:project.db"]
    row = rows["key:project.db"]
    assert row["helped"] == 1.0 and row["wrong"] == 0.0 and row["helped_n"] == 1
    assert row["last_verdict"] == "helped" and row["last_day"] == "2026-12-17"
    assert row["last_helped_at"] == DAY.isoformat() and row["prev_helped_at"] is None


def test_a_second_rating_the_same_day_writes_nothing(v2):
    mv.rate(v2, "key:project.db", "helped", now=DAY)
    before = _rows(v2)
    later = DAY + timedelta(hours=12)
    assert mv.rate(v2, "key:project.db", "helped", now=later) == {"outcome": mv.ALREADY}
    # A wrong after a wrong, too: only a wrong after a helped replaces it.
    mv.rate(v2, "key:project.db2", "wrong", now=DAY)
    assert mv.rate(v2, "key:project.db2", "wrong", now=later) == {"outcome": mv.ALREADY}
    assert mv.rate(v2, "key:project.db2", "helped", now=later) == {"outcome": mv.ALREADY}
    assert _rows(v2)["key:project.db"] == before["key:project.db"]


def test_helped_then_wrong_the_same_day_changes_to_wrong_and_restores_last_helped_at(v2):
    first = DAY - timedelta(days=3)
    mv.rate(v2, "key:project.db", "helped", now=first)
    mv.rate(v2, "key:project.db", "helped", now=DAY)
    assert _rows(v2)["key:project.db"]["helped_n"] == 2
    answer = mv.rate(v2, "key:project.db", "wrong", now=DAY + timedelta(hours=1))
    assert answer == {"outcome": mv.CHANGED}
    row = _rows(v2)["key:project.db"]
    assert row["helped_n"] == 1
    assert row["last_helped_at"] == first.isoformat()
    assert row["last_verdict"] == "wrong" and row["wrong"] == 1.0
    # The taken-back helped leaves only the first one, decayed over three days.
    assert row["helped"] == pytest.approx(0.5 ** (3 / mv.HALF_LIFE_DAYS), rel=1e-3)
    # The day is spent: nothing more today.
    assert mv.rate(v2, "key:project.db", "helped", now=DAY + timedelta(hours=2)) == {
        "outcome": mv.ALREADY
    }


def test_an_older_day_never_reopens_the_daily_cap(v2):
    # A call that read its clock yesterday but writes after today's verdict.
    mv.rate(v2, "key:project.db", "helped", now=DAY)
    before = _rows(v2)["key:project.db"]
    assert mv.rate(v2, "key:project.db", "helped", now=DAY - timedelta(hours=10)) == {
        "outcome": mv.ALREADY
    }
    assert _rows(v2)["key:project.db"] == before
    assert mv.rate(v2, "key:project.db", "helped", now=DAY + timedelta(hours=1)) == {
        "outcome": mv.ALREADY
    }


def test_the_day_is_read_after_the_write_lock_is_held(v2, monkeypatch):
    order: list[str] = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            order.append("now")
            return DAY

    monkeypatch.setattr(mv, "datetime", Clock)
    v2.db.set_trace_callback(lambda sql: order.append(sql) if sql.startswith("BEGIN") else None)
    try:
        mv.rate(v2, "key:project.db", "helped")
    finally:
        v2.db.set_trace_callback(None)
    assert order[:2] == ["BEGIN IMMEDIATE", "now"]


def test_a_later_day_wrong_keeps_helped_n_and_last_helped_at(v2):
    mv.rate(v2, "key:project.db", "helped", now=DAY)
    assert mv.rate(v2, "key:project.db", "wrong", now=DAY + timedelta(days=1)) == {
        "outcome": mv.RATED
    }
    row = _rows(v2)["key:project.db"]
    assert row["helped_n"] == 1 and row["last_helped_at"] == DAY.isoformat()
    assert row["last_verdict"] == "wrong" and row["wrong"] == 1.0


def test_a_replaced_by_adds_one_helped_to_the_named_row(v2):
    mv.rate(v2, "key:project.db2", "helped", now=DAY - timedelta(days=2))
    answer = mv.rate(v2, "key:project.db", "wrong", "[memory:key:project.db2]", now=DAY)
    assert answer == {"outcome": mv.RATED, "replaced_by": mv.RATED}
    rows = _rows(v2)
    assert rows["key:project.db"]["replaced_by"] == "key:project.db2"
    assert rows["key:project.db2"]["helped_n"] == 2
    assert rows["key:project.db2"]["last_helped_at"] == DAY.isoformat()


def test_an_edit_resets_the_row(v2):
    mv.rate(v2, "key:project.db", "helped", now=DAY - timedelta(days=1))
    mv.rate(v2, "key:project.db", "wrong", now=DAY)
    assert mv.read(v2, ["key:project.db"], now=DAY)["key:project.db"]["last_verdict"] == "wrong"
    assert v2.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    # The corrected value does not inherit the wrong: it reads as no verdict ...
    assert mv.read(v2, ["key:project.db"], now=DAY) == {}
    # ... and the next verdict, the same day, starts from zero.
    assert mv.rate(v2, "key:project.db", "helped", now=DAY + timedelta(hours=1)) == {
        "outcome": mv.RATED
    }
    row = _rows(v2)["key:project.db"]
    assert (row["helped"], row["wrong"], row["helped_n"]) == (1.0, 0.0, 1)


def test_an_edit_back_to_the_old_value_is_still_a_new_version(v2):
    mv.rate(v2, "key:project.db", "wrong", now=DAY)
    assert v2.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    assert v2.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
    assert mv.read(v2, ["key:project.db"], now=DAY) == {}


def _shown(store, ident: str) -> str:
    """The version recall shows for *ident* now."""
    with store._db_lock:
        return mv.find(store, ident).shown


def test_a_stale_version_is_refused_and_writes_nothing(v2):
    seen = _shown(v2, "key:project.db")
    assert v2.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    assert mv.rate(v2, f"[memory:key:project.db@{seen}]", "wrong", now=DAY) == {"outcome": mv.STALE}
    assert not mv._exists(v2.db)
    # A replaced_by read before its edit is not credited; the wrong itself lands.
    other = _shown(v2, "key:project.db2")
    assert v2.set_semantic("project.db2", "postgres 17", 0.9, "user_explicit") is None
    answer = mv.rate(v2, "key:project.db", "wrong", f"key:project.db2@{other}", now=DAY)
    assert answer == {"outcome": mv.RATED, "replaced_by": mv.STALE}
    assert set(_rows(v2)) == {"key:project.db"}


@pytest.mark.parametrize("which", ["v2", "v1"])
def test_the_current_version_is_rated(which, request):
    store = request.getfixturevalue(which)
    episode = _episode(store)
    for ident in ("key:project.db", episode):
        assert mv.rate(store, f"[memory:{ident}@{_shown(store, ident)}]", "helped", now=DAY) == {
            "outcome": mv.RATED
        }
    assert set(_rows(store)) == {"key:project.db", episode}


def test_a_bare_id_is_rated_as_today(v2):
    assert v2.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    assert mv.rate(v2, "[memory:key:project.db]", "helped", now=DAY) == {"outcome": mv.RATED}


def test_the_version_follows_the_value_and_reaches_the_recall_line(v2):
    from kiro_crew.memory_recall import context_line_head

    before = _shown(v2, "key:project.db")
    assert v2.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    after = _shown(v2, "key:project.db")
    # Fixed values, so this cannot differ by chance between runs.
    secret = mv.key(v2)
    assert (before, after) == (
        mv.version({"value_json": '"postgres 13"'}, secret),
        mv.version({"value_json": '"postgres 16"'}, secret),
    )
    assert before != after and len(after) == mv.VERSION_CHARS
    row = {"id": "key:project.db", "version": after}
    assert context_line_head(row, episodic=False) == f"[memory:key:project.db@{after}] "
    assert context_line_head({"id": "markdown:notes.md"}, episodic=False) == (
        "[memory:markdown:notes.md] "
    )
    # An agent that writes the version in capitals still names it.
    assert mv.rate(v2, f"key:project.db@{after.upper()}", "helped", now=DAY) == {
        "outcome": mv.RATED
    }


def test_the_version_is_keyed_and_carries_no_bits_of_the_value(v2, tmp_path):
    import hashlib
    import hmac

    # Two values that differ only inside a span a reply would redact.
    shown = {"value_json": '"token sk-AAAA1111"'}
    other = {"value_json": '"token sk-BBBB2222"'}
    secret = mv.key(v2)
    assert secret and len(secret) == 32
    # The first key of the fixed test sequence (memory_verdict_keys_helpers): every
    # version a test checks is the same on every run.
    assert secret == hashlib.sha256(b"memory-verdict-key-0").digest()
    for row in (shown, other):
        expected = hmac.new(
            secret, ("f\0" + row["value_json"]).encode("utf-8"), hashlib.sha256
        ).hexdigest()[: mv.VERSION_CHARS]
        assert mv.version(row, secret) == expected
    # Without the store's key the version cannot be computed, so it confirms no guess:
    # a second store holding the same value shows a version made with its own key.
    twin = _open_v2(tmp_path / "member-bob" / "memory.db")
    try:
        mv.ensure_key(twin)
        assert mv.key(twin) != secret
    finally:
        twin.close()
    # A store with no key shows no version at all.
    assert mv.version(shown, None) == ""
    # The key never reaches a reply.
    result = v2.recall("project db postgres", cap=3000)
    assert secret.hex() not in json.dumps(result)


def test_a_failed_key_write_leaves_no_transaction_open(tmp_path, monkeypatch):
    store = _open_v2(tmp_path / "member-dave" / "memory.db")
    try:
        real = store.db

        class Refusing:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, sql, *args):
                if sql.startswith("INSERT OR IGNORE INTO memory_verdict_key"):
                    # The write starts, as a lock lost part way would leave it.
                    real.execute(sql, *args)
                    raise sqlite3.OperationalError("database is locked")
                return real.execute(sql, *args)

        with monkeypatch.context() as patch:
            patch.setattr(type(store), "db", property(lambda _self: Refusing()))
            with pytest.raises(sqlite3.OperationalError):
                mv.ensure_key(store)
        assert not real.in_transaction
        assert mv.key(store) is None
    finally:
        store.close()


def test_a_store_with_its_key_writes_nothing_more(v2):
    statements: list[str] = []
    v2.db.set_trace_callback(statements.append)
    try:
        delattr(v2, mv._KEY_ATTR)
        mv.ensure_key(v2)
    finally:
        v2.db.set_trace_callback(None)
    assert not any(s.lstrip().upper().startswith(("INSERT", "CREATE")) for s in statements)


def test_recall_shows_the_version_of_the_row_it_returns(v2):
    result = v2.recall("project db postgres", cap=3000)
    facts = result["retrieval"]["facts"]
    shown = {row["id"]: row["version"] for row in facts}
    assert shown["key:project.db"] == _shown(v2, "key:project.db")
    assert f"[memory:key:project.db@{shown['key:project.db']}]" in result["semantic_context"]
    # The budget already counted the suffix: the lines fit the cap as returned.
    assert result["total_chars"] <= 3000


def test_a_made_up_id_writes_nothing(v2):
    for raw in ("key:project.nope", "no-such-episode", "", "   ", "markdown:notes.md", "a b c"):
        assert mv.rate(v2, raw, "helped", now=DAY) == {"outcome": mv.NOT_FOUND}
    assert not mv._exists(v2.db)


def test_two_processes_rating_at_once_keep_both(tmp_path):
    path = tmp_path / "member-alice" / "memory.db"
    store = _open_v2(path)
    keys = [f"project.k{i}" for i in range(40)]
    for key in keys:
        assert store.set_semantic(key, f"value {key}", 0.9, "user_explicit") is None
    store.close()
    script = textwrap.dedent("""
        import sys
        import time
        from datetime import datetime, timezone
        from pathlib import Path

        from kiro_crew import memory_verdicts as mv
        from kiro_crew.vector_memory import open_member_database

        store = open_member_database(Path(sys.argv[1]), member_id="alice", store_id="member-alice")
        part = int(sys.argv[2])
        # One day for both processes, so a run across UTC midnight still shares it.
        day = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        read_row = mv._row

        marks = Path(sys.argv[1]).parent
        waited = []

        def slow_read(db, ident):
            # The first read of the shared row, inside this process's transaction,
            # waits until the other process is about to take the write lock for the
            # same row. So the other one asks for the lock while this one holds it:
            # with BEGIN IMMEDIATE it waits, without it both read the row unrated.
            row = read_row(db, ident)
            if ident == "key:project.k0" and not waited:
                waited.append(1)
                deadline = time.monotonic() + 60
                while not (marks / f"asking-{1 - part}").exists():
                    if time.monotonic() > deadline:
                        sys.exit("the other process never asked for the lock")
                    time.sleep(0.01)
                # Give it the moment it needs to reach BEGIN IMMEDIATE.
                time.sleep(0.2)
            return row

        mv._row = slow_read
        out = []
        for i in range(40):
            # Every process rates the shared row, and its own half of the others.
            if i == 0:
                (marks / f"asking-{part}").touch()
            out.append(mv.rate(store, "key:project.k0", "helped", now=day)["outcome"])
            if i % 2 == part:
                out.append(mv.rate(store, f"key:project.k{i}", "helped", now=day)["outcome"])
        store.close()
        print(",".join(out))
        """)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(path), str(part)],
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        for part in (0, 1)
    ]
    outs = []
    try:
        for proc in procs:
            out, err = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
            assert proc.returncode == 0, err
            outs.append(out.strip().split(","))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    store = open_member_database(path, member_id="alice", store_id="member-alice")
    try:
        rows = _rows(store)
        # Each process's own rows all landed: no write lost the other's.
        assert set(rows) == {f"key:{k}" for k in keys}
        assert all(row["helped_n"] == 1 for row in rows.values())
        # The shared row took exactly one verdict between the two processes.
        flat = [o for out in outs for o in out]
        assert flat.count(mv.RATED) == 40
    finally:
        store.close()


def _fill(store, idents: list[str]) -> None:
    """Every kind of table content: real verdicts, a stale version, huge sums."""
    mv.rate(store, idents[0], "helped", now=DAY - timedelta(days=5))
    mv.rate(store, idents[0], "wrong", idents[-1], now=DAY)
    for n, ident in enumerate(idents[1:]):
        mv.rate(store, ident, "helped" if n % 2 else "wrong", now=DAY)
    with store._db_lock:
        store.db.execute(
            "INSERT OR REPLACE INTO memory_verdicts VALUES "
            "('key:project.ghost', 'x', 1e9, 1e9, ?, 99, ?, NULL, 'wrong', ?, NULL)",
            (DAY.isoformat(), DAY.isoformat(), "2026-12-17"),
        )
        for ident in idents[1:]:
            store.db.execute(
                "UPDATE memory_verdicts SET helped = 1e9, wrong = 0, helped_n = 999 WHERE ident = ?",
                (ident,),
            )
        store.db.commit()


@pytest.mark.parametrize("which", ["v2", "v1"])
def test_recall_scores_are_unchanged_with_any_table_content(which, request):
    store = request.getfixturevalue(which)
    idents = ["key:project.db", _episode(store)]
    if which == "v2":
        idents.insert(1, "key:project.db2")
    empty = _scores(store)
    assert empty, "the query must return rows for the comparison to mean anything"
    _fill(store, idents)
    assert len(_rows(store)) >= len(idents)
    assert _scores(store) == empty
    assert _scores(store, "postgres") == _scores(store, "postgres")
    with store._db_lock:
        store.db.execute("DROP TABLE memory_verdicts")
        store.db.commit()
    assert _scores(store) == empty


# ---- nearby inputs that reach the same code --------------------------------------


@pytest.mark.parametrize("which", ["v2", "v1"])
def test_every_id_spelling_names_the_same_memory(which, request):
    store = request.getfixturevalue(which)
    episode = _episode(store)
    spellings = {
        "key:project.db": [
            "[memory:key:project.db]",
            "key:project.db",
            "project.db",
            "fact project.db",
            "fact key:project.db",
            "fact project.db, from your starter",
            "[fact project.db]",
            "[fact project.db, from your starter]",
        ],
        episode: [f"[memory:{episode}]", episode, f"episode {episode}", f"[episode {episode}]"],
    }
    for ident, forms in spellings.items():
        found = {mv.find(store, form) for form in forms}
        assert len(found) == 1 and next(iter(found)).ident == ident


def test_a_pinned_lesson_label_is_rateable(v2):
    assert v2.write_lesson("Run postgres migrations before deploy", "tool", applies="always")
    key = v2.get_lessons()[0]["key"]
    assert mv.rate(v2, f"[directive {key}]", "helped", now=DAY) == {"outcome": mv.RATED}
    assert f"key:{key}" in _rows(v2)


def test_a_memory_deleted_between_recall_and_rating_writes_nothing(v2):
    assert v2.delete_semantic("project.db", "user_explicit")
    assert mv.rate(v2, "key:project.db", "helped", now=DAY) == {"outcome": mv.NOT_FOUND}
    episode = _episode(v2)
    mv.rate(v2, episode, "helped", now=DAY)
    assert v2.delete_episodic(episode)
    # Its verdict row stays and reads as none.
    assert episode in _rows(v2) and mv.read(v2, [episode], now=DAY) == {}


def test_a_replaced_by_that_names_nothing_or_itself_still_records_the_wrong(v2):
    assert mv.rate(v2, "key:project.db", "wrong", "key:project.gone", now=DAY) == {
        "outcome": mv.RATED,
        "replaced_by": mv.NOT_FOUND,
    }
    assert mv.rate(v2, "key:project.db2", "wrong", "project.db2", now=DAY) == {
        "outcome": mv.RATED,
        "replaced_by": mv.SAME_MEMORY,
    }
    rows = _rows(v2)
    assert rows["key:project.db"]["replaced_by"] is None
    assert set(rows) == {"key:project.db", "key:project.db2"}


def test_a_replaced_by_row_already_rated_today_takes_no_second_helped(v2):
    mv.rate(v2, "key:project.db2", "helped", now=DAY)
    answer = mv.rate(v2, "key:project.db", "wrong", "key:project.db2", now=DAY)
    assert answer == {"outcome": mv.RATED, "replaced_by": mv.ALREADY}
    assert _rows(v2)["key:project.db2"]["helped_n"] == 1


def test_two_stores_never_share_a_verdict(v2, tmp_path):
    other = _open_v2(tmp_path / "member-bob" / "memory.db")
    try:
        assert other.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
        mv.rate(v2, "key:project.db", "helped", now=DAY)
        assert _rows(other) == {}
        assert mv.rate(other, "key:project.db", "wrong", now=DAY) == {"outcome": mv.RATED}
        assert _rows(v2)["key:project.db"]["last_verdict"] == "helped"
    finally:
        other.close()


def test_sums_decay_with_the_half_life_and_never_grow_on_a_clock_jump(v2):
    mv.rate(v2, "key:project.db", "helped", now=DAY)
    later = DAY + timedelta(days=mv.HALF_LIFE_DAYS)
    assert mv.read(v2, ["key:project.db"], now=later)["key:project.db"]["helped"] == 0.5
    earlier = DAY - timedelta(days=30)
    assert mv.read(v2, ["key:project.db"], now=earlier)["key:project.db"]["helped"] == 1.0


def test_a_rating_commits_at_the_stores_own_sync_level(v2, monkeypatch):
    level = v2.db.execute("PRAGMA synchronous").fetchone()[0]
    # The store opens at FULL under WAL: an acknowledged rating survives a power cut.
    assert level == 2 and v2.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    seen: list[int] = []
    apply = mv._apply

    def spying(db, *args, **kwargs):
        seen.append(db.execute("PRAGMA synchronous").fetchone()[0])
        return apply(db, *args, **kwargs)

    monkeypatch.setattr(mv, "_apply", spying)
    assert mv.rate(v2, "key:project.db", "helped", now=DAY)["outcome"] == mv.RATED
    assert seen == [level]
    assert v2.db.execute("PRAGMA synchronous").fetchone()[0] == level


class _Interrupted(BaseException):
    """A BaseException that is not an Exception, as a KeyboardInterrupt is."""


def _busy(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _fails(*_args, **_kwargs):
    raise sqlite3.IntegrityError("upsert failed")


def _interrupted(*_args, **_kwargs):
    raise _Interrupted()


@pytest.mark.parametrize(
    ("where", "fault", "raised"),
    [
        ("find", _busy, sqlite3.OperationalError),
        ("_apply", _fails, sqlite3.IntegrityError),
        ("_apply", _interrupted, _Interrupted),
    ],
    ids=["error-after-begin", "upsert-error", "base-exception"],
)
def test_every_failed_rating_rolls_back(v2, monkeypatch, where, fault, raised):
    monkeypatch.setattr(mv, where, fault)
    with pytest.raises(raised):
        mv.rate(v2, "key:project.db", "helped", now=DAY)
    assert not v2.db.in_transaction
    assert not mv._exists(v2.db)


def test_a_busy_begin_leaves_no_transaction_open(v2, tmp_path):
    timeout = v2.db.execute("PRAGMA busy_timeout").fetchone()[0]
    holder = sqlite3.connect(str(tmp_path / "member-alice" / "memory.db"), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    v2.db.execute("PRAGMA busy_timeout = 0")
    try:
        # Another process holds the write lock: BEGIN IMMEDIATE itself fails.
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            mv.rate(v2, "key:project.db", "helped", now=DAY)
    finally:
        v2.db.execute(f"PRAGMA busy_timeout = {int(timeout)}")
        holder.execute("ROLLBACK")
        holder.close()
    assert not v2.db.in_transaction
    assert not mv._exists(v2.db)


def test_a_wrong_verdict_is_refused_by_name():
    with pytest.raises(ValueError):
        mv.rate(None, "key:x", "useless")  # type: ignore[arg-type]


def test_the_records_api_carries_the_verdict_fields_on_v2_and_v1(v2, v1):
    for store in (v2, v1):
        episode = _episode(store)
        entries = [{"kind": "fact", "id": "project.db"}, {"kind": "episode", "id": episode}]
        assert records._verdicts(store, entries) == {}
        mv.rate(store, "key:project.db", "wrong", episode, now=DAY)
        rated = records._verdicts(store, entries)
        assert set(rated) == {"project.db", episode}
        assert set(rated["project.db"]) == {
            "helped",
            "wrong",
            "helped_n",
            "last_helped_at",
            "last_verdict",
            "last_day",
            "replaced_by",
        }
        assert rated["project.db"]["replaced_by"] == episode
        assert rated[episode]["helped_n"] == 1


def test_the_hint_goes_to_half_of_the_sessions_by_a_hash_of_the_key():
    keys = [f"dashboard:chat-{i}" for i in range(400)]
    shown = [k for k in keys if mv.show_hint(k)]
    assert 150 < len(shown) < 250
    # The same key always lands in the same half, so a reader recomputes it.
    assert [mv.show_hint(k) for k in keys] == [mv.show_hint(k) for k in keys]


@pytest.mark.parametrize(
    ("kind", "raw", "named"),
    [
        ("fact", "key:project.db@ab12", "project.db"),
        ("fact", "project.db@AB12", "project.db"),
        (
            "episode",
            "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0@cd34",
            "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0",
        ),
        ("fact", "team@example", "team@example"),
        ("fact", "[memory:key:project.db@ab12]", "project.db"),
        ("directive", "[memory:key:style.tabs]", "style.tabs"),
        (
            "episode",
            "[memory:0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0@cd34]",
            "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0",
        ),
    ],
)
def test_a_pin_takes_the_id_a_recall_line_shows_with_its_version(kind, raw, named):
    from kiro_crew.dashboard.handlers.pinned_memory import _target

    assert _target({"kind": kind, "id": raw}) == (kind, named)


def test_a_redacted_snapshot_leaves_the_version_key_behind(v2, tmp_path):
    import shutil

    from kiro_crew import snapshot_redact as redact

    assert mv.key(v2) is not None
    v2.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    copy = tmp_path / "copy" / "memory.db"
    copy.parent.mkdir()
    shutil.copy(tmp_path / "member-alice" / "memory.db", copy)
    redact._redact_database(copy, redact.RedactionReport(), "memory.db", product=True)
    conn = sqlite3.connect(str(copy))
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema")}
    finally:
        conn.close()
    assert "memory_verdict_key" not in tables
    # VACUUM runs after the drop: the key's bytes are not left in a free page.
    assert mv.key(v2) not in copy.read_bytes()
    # The store itself keeps its key.
    assert v2.db.execute("SELECT count(*) FROM memory_verdict_key").fetchone()[0] == 1


def _holding_the_lock(store):
    """A thread that holds *store*'s writer lock until the returned event is set."""
    import threading

    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with store._db_lock:
            held.set()
            done.wait(FALLBACK_TIMEOUT_SECS)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(FALLBACK_TIMEOUT_SECS)
    return done, thread


def test_the_key_read_never_waits_for_a_writer(v2):
    delattr(v2, mv._KEY_ATTR)
    done, thread = _holding_the_lock(v2)
    try:
        # Another thread writes: this read answers at once, with no version.
        assert mv.key(v2) is None
    finally:
        done.set()
        thread.join(FALLBACK_TIMEOUT_SECS)
    assert mv.key(v2) is not None


def test_a_mode_recall_reads_the_key_on_its_snapshot_while_a_writer_holds_the_lock(v2):
    from kiro_crew import memory_recall_tools

    assert v2._readers.enabled
    delattr(v2, mv._KEY_ATTR)
    done, thread = _holding_the_lock(v2)
    try:
        result = memory_recall_tools.run(v2, "latest", "postgres", None, lambda text: text)
    finally:
        done.set()
        thread.join(FALLBACK_TIMEOUT_SECS)
    assert f"[memory:key:project.db@{_shown(v2, 'key:project.db')}]" in result["context"]


def test_a_busy_first_check_still_finds_the_key_and_writes_nothing(v2, monkeypatch):
    delattr(v2, mv._KEY_ATTR)
    calls: list[object] = []
    real = mv.key

    def busy_first(store, db=None):
        calls.append(db)
        return None if db is None else real(store, db)

    monkeypatch.setattr(mv, "key", busy_first)
    statements: list[str] = []
    v2.db.set_trace_callback(statements.append)
    try:
        mv.ensure_key(v2)
    finally:
        v2.db.set_trace_callback(None)
    assert calls[0] is None and calls[1] is not None
    assert not any(s.lstrip().upper().startswith(("INSERT", "CREATE")) for s in statements)
