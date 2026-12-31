"""The session search index finds an FTS hit's entry by an index, not by a scan.

``_candidates_from`` maps every FTS hit to its ``session_entry`` row. Joined with no
index on ``session_entry.fts_rowid``, SQLite may plan a scan of every entry for every
hit: a second per word on a large index. ``sync`` builds the index under its own write
lock, an open never does, and a file that has none yet still answers the same rows.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import history_search, mcp_core
from kiro_crew._sqlite_compat import fts5_available, sqlite3
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import INDEX_FILENAME, SessionSearchIndex
from kiro_crew.history_search import parse_search_query
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

CALLER = "dashboard:global-v1"
INDEX_NAME = "session_entry_fts_rowid"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """Six indexed chats, one of them incognito, under a data home of their own."""
    monkeypatch.setenv("KIROCREW_SESSION_KEY", CALLER)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The transcripts below are written moments before the backfill reads them.
    monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    log = ConversationLog(base_dir=sessions)
    for i in range(5):
        key = f"dashboard_chat-{i:03d}"
        log.append(key, "user", f"walrus question {i} about the deploy pipeline")
        log.append(key, "assistant", "walrus answer" if i % 2 else "an answer")
        at = 1_700_000_000 + i
        os.utime(sessions / f"{key}.jsonl", (at, at))
    log.append("dashboard_chat-hidden", "user", "a walrus in an incognito chat")
    log.update_metadata("dashboard_chat-hidden", {"memory_mode": "incognito"})
    report = log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    assert report["indexed"] == 6
    log._catalog_projection.search_index.close()
    return tmp_path


def _db(home: Path) -> Path:
    return home / "sessions" / ".index" / INDEX_FILENAME


def _has_index(db: Path) -> bool:
    conn = sqlite3.connect(str(db))
    try:
        return bool(
            conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='index' AND name=?", (INDEX_NAME,)
            ).fetchone()
        )
    finally:
        conn.close()


def _drop_index(db: Path) -> None:
    """Make the file one an older build wrote: same tables, no rowid index."""
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
        conn.commit()
    finally:
        conn.close()


def _search() -> list[str]:
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "walrus", "limit": 50})
    return [line.split("`")[1] for line in out.splitlines() if line.startswith("**")]


def _sync_one(home: Path, opened) -> None:
    """One ordinary write, as the index worker makes for a changed chat."""
    index = opened(SessionSearchIndex(_db(home)))
    path = home / "sessions" / "dashboard_chat-000.jsonl"
    st = path.stat()
    index.sync(
        "dashboard_chat-000",
        mtime_ns=st.st_mtime_ns,
        size=st.st_size,
        dev=st.st_dev,
        ino=st.st_ino,
        texts=["walrus question 0 about the deploy pipeline", "an answer"],
    )
    index.close()


def test_a_sync_builds_the_index_and_the_candidate_lookup_uses_it(home, opened):
    _drop_index(_db(home))
    _sync_one(home, opened)
    assert _has_index(_db(home))

    index = opened(SessionSearchIndex(_db(home)))
    conn = index._ensure_open()
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    needles, _phrase, _floor = parse_search_query("walrus pipeline")
    _fresh, per_needle = index.shortlist({}, needles)
    conn.set_trace_callback(None)
    assert per_needle and all(per_needle.values())
    lookups = [s for s in statements if "MATCH" in s]
    assert lookups, "the shortlist ran no candidate lookup"
    for statement in lookups:
        plan = " | ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {statement}"))
        assert f"USING INDEX {INDEX_NAME}" in plan, plan
        assert "SCAN session_entry" not in plan and "SCAN e" not in plan, plan


def test_opening_a_file_without_the_index_does_not_build_it(home, opened):
    _drop_index(_db(home))
    index = opened(SessionSearchIndex(_db(home)))
    assert index.available
    assert index._ensure_open().total_changes == 0
    assert not _has_index(_db(home))


def test_the_same_hits_in_the_same_order_with_and_without_the_index(home, opened):
    _drop_index(_db(home))
    old_file = _search()
    _sync_one(home, opened)
    assert _has_index(_db(home))
    assert _search() == old_file
    assert old_file[:1] and set(old_file) == {f"dashboard_chat-{i:03d}" for i in range(5)}
    assert "dashboard_chat-hidden" not in old_file, "the access filter still applies"


_CHILD = """
import sys
from pathlib import Path
from kiro_crew.history_index import SessionSearchIndex
from kiro_crew.history_search import parse_search_query
index = SessionSearchIndex(Path(sys.argv[1]))
assert index.available, "the second process could not open the index"
needles, _phrase, _floor = parse_search_query("walrus")
_fresh, per_needle = index.shortlist({}, needles)
print(",".join(sorted(next(iter(per_needle.values())))))
index.close()
"""


def test_a_second_process_opens_and_searches_while_the_index_is_being_built(home):
    """WAL lets the reader in; the test guards that an open never builds the index,
    which would make it wait out ``busy_timeout`` behind this build and fail."""
    db = _db(home)
    _drop_index(db)
    builder = sqlite3.connect(str(db), isolation_level=None)
    try:
        # The build holds the write lock, as a sync that creates the index does.
        builder.execute("BEGIN IMMEDIATE")
        builder.execute(f"CREATE INDEX {INDEX_NAME} ON session_entry(fts_rowid)")
        env = dict(os.environ)
        src = str(Path(kiro_crew.__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
        child = subprocess.run(
            [sys.executable, "-c", _CHILD, str(db)],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        builder.execute("COMMIT")
    finally:
        builder.close()
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip().split(",") == sorted(
        [f"dashboard_chat-{i:03d}" for i in range(5)] + ["dashboard_chat-hidden"]
    )
    assert _has_index(db)


def test_a_failed_index_build_still_stores_the_row(tmp_path, opened, monkeypatch):
    from kiro_crew import history_index

    monkeypatch.setattr(
        history_index, "_ENTRY_ROWID_INDEX_SQL", "CREATE INDEX broken ON nowhere(x)"
    )
    index = opened(SessionSearchIndex(tmp_path / "session_index.db"))
    path = tmp_path / "chat-new.jsonl"
    path.write_text("a walrus", encoding="utf-8")
    st = path.stat()
    index.sync(
        "chat-new",
        mtime_ns=st.st_mtime_ns,
        size=st.st_size,
        dev=st.st_dev,
        ino=st.st_ino,
        texts=["a walrus"],
    )
    assert index.fresh_keys({"chat-new": st}), "the sync stored no row"


_JOINED = (
    "SELECT e.session_key FROM {table} t"
    " JOIN session_entry e ON e.fts_rowid = t.rowid"
    " WHERE {table} MATCH ?"
)


@pytest.mark.parametrize("built", [False, True], ids=["old-file", "indexed"])
def test_the_lookup_finds_what_the_join_found_in_both_tables(tmp_path, opened, built):
    index = opened(SessionSearchIndex(tmp_path / "session_index.db"))
    texts = {
        "chat-latin": "the walrus reviews the deploy pipeline",
        "chat-cjk": "\u5185\u5b58\u6cc4\u6f0f\u5bfc\u81f4\u5360\u7528\u4e00\u76f4\u6da8",
        "chat-both": "walrus \u5185\u5b58 notes",
        "chat-none": "nothing to see here",
    }
    for key, text in texts.items():
        path = tmp_path / f"{key}.jsonl"
        path.write_text(text, encoding="utf-8")
        st = path.stat()
        index.sync(
            key,
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            dev=st.st_dev,
            ino=st.st_ino,
            texts=[text],
        )
    conn = index._ensure_open()
    if not built:
        conn.execute(f"DROP INDEX {INDEX_NAME}")
    for query in ("walrus", "pipeline", "\u5185\u5b58", "\u6cc4\u6f0f"):
        needles, _phrase, _floor = parse_search_query(query)
        lookups = SessionSearchIndex._lookups(needles)
        assert lookups, query
        got = SessionSearchIndex._candidates_from(conn, lookups)
        for pos, table, expr in lookups:
            joined = {r[0] for r in conn.execute(_JOINED.format(table=table), (expr,))}
            assert got[pos] == joined, (query, table)
            assert joined, (query, table)
