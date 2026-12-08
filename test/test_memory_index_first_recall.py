"""What a store's first recall does with the index on, before the index exists.

The index is on by default, so every store's first recall passes through here on
every install. Two things it must never do: wait for another connection's write
lock (the recall falls back to the full scan instead), and write to the store for an
index whose backend cannot open on this interpreter.
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)

from kiro_crew.memory_index import changelog, store_index
from kiro_crew.memory_index.store_index import IndexSettings, index_for
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Takes the store's write lock, says so, and holds it until a line arrives on stdin.
_HOLD_WRITE_LOCK = (
    "import sqlite3, sys\n"
    "db = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=30)\n"
    "db.execute('BEGIN IMMEDIATE')\n"
    "print('held', flush=True)\n"
    "sys.stdin.readline()\n"
    "db.execute('ROLLBACK')\n"
)


def _index(store, monkeypatch, missing: str = ""):  # noqa: F811
    monkeypatch.setattr(store_index, "missing_dependency", lambda _name: missing)
    store._index_settings = IndexSettings(mode="on")
    return index_for(store)


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_a_first_recall_never_waits_for_another_writer(store, monkeypatch):  # noqa: F811
    index = _index(store, monkeypatch)
    statements: list[str] = []
    # Another PROCESS holds the write lock: SQLite's file locks never conflict
    # within one process, so a second connection here could not block anything.
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_WRITE_LOCK, str(store._db_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        # Held throughout, so no other thread of this store installs the log meanwhile.
        with store._db_lock:
            changelog.strip_now(store.db)
            assert not changelog.is_installed(store.db, store._lineage)
            store.db.set_trace_callback(statements.append)
            try:
                assert index._ensure_log() is False, "a busy store answers by scanning"
                assert not changelog.is_installed(store.db, store._lineage)
            finally:
                store.db.set_trace_callback(None)
    finally:
        holder.communicate("release\n", timeout=FALLBACK_TIMEOUT_SECS)
    begin = statements.index("BEGIN IMMEDIATE")
    assert "PRAGMA busy_timeout=0" in statements[:begin], "the attempt must not wait"
    assert statements[begin + 1 :].count("PRAGMA busy_timeout=5000") == 1
    # The next recall, with the lock free, installs the log.
    assert index._ensure_log()
    assert changelog.is_installed(store.db, store._lineage)


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_a_backend_that_cannot_open_never_writes_a_change_log(store, monkeypatch):  # noqa: F811
    index = _index(store, monkeypatch, missing="usearch is not installed")

    assert index._usable() is None
    assert index._usable() is None

    assert not changelog.is_installed(store.db, store._lineage)
    assert index._open_failed and index._failed == "usearch is not installed"


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_a_missing_backend_strips_a_log_an_earlier_run_installed(store, monkeypatch):  # noqa: F811
    index = _index(store, monkeypatch, missing="usearch is not installed")
    with store._db_lock:
        changelog.install(store.db, store._lineage)
        store.db.commit()
    assert changelog.is_present(store.db)
    statements: list[str] = []
    store.db.set_trace_callback(statements.append)
    try:
        assert index._usable() is None
    finally:
        store.db.set_trace_callback(None)

    assert not changelog.is_present(store.db), "nothing would trim it any more"
    begin = statements.index("BEGIN IMMEDIATE")
    assert "PRAGMA busy_timeout=0" in statements[:begin], "the strip must not wait"


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_a_follower_with_the_backend_missing_leaves_the_log_alone(store, monkeypatch):  # noqa: F811
    """A recall-pool child reads the log the gateway keeps: only the gateway strips it."""
    with store._db_lock:
        changelog.install(store.db, store._lineage)
        store.db.commit()
    store._index_follower = True
    index = _index(store, monkeypatch, missing="usearch is not installed")
    assert index.follower

    assert index._usable() is None

    assert changelog.is_installed(store.db, store._lineage), "the gateway's log must stay"


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_the_log_strip_holds_the_store_lock(store, monkeypatch):  # noqa: F811
    """The shared connection serves every thread, so the strip's transaction runs
    under the store's lock even when called on its own."""
    index = _index(store, monkeypatch, missing="usearch is not installed")
    with store._db_lock:
        changelog.install(store.db, store._lineage)
        store.db.commit()
    held: list[bool] = []
    real = changelog.strip_now

    def strip_now(db):
        held.append(store._db_lock.held_by_current_thread())
        return real(db)

    monkeypatch.setattr(changelog, "strip_now", strip_now)
    index._strip_log_now()
    assert held == [True]
    assert not changelog.is_present(store.db)


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_the_probe_runs_once_per_install(store, monkeypatch):  # noqa: F811
    index = _index(store, monkeypatch)
    asked: list[str] = []

    def probe(name: str) -> str:
        asked.append(name)
        return "usearch is not installed"

    monkeypatch.setattr(store_index, "missing_dependency", probe)
    index._usable()
    index._usable()
    assert asked == ["local"], "a missing backend is not probed on every recall"

    store_index.note_backend_installed()
    index._usable()
    assert asked == ["local", "local"], "an install makes the next recall look again"


@pytest.mark.parametrize("store", ["v2"], indirect=True)
def test_an_install_that_lands_during_the_probe_is_retried(store, monkeypatch):  # noqa: F811
    index = _index(store, monkeypatch)
    asked: list[str] = []

    def probe(name: str) -> str:
        asked.append(name)
        if len(asked) == 1:
            # The install finishes while this probe still sees the package missing.
            store_index.note_backend_installed()
        return "usearch is not installed"

    monkeypatch.setattr(store_index, "missing_dependency", probe)
    index._usable()
    index._usable()
    assert asked == ["local", "local"], "the install counts as newer than the failure"


def test_a_strip_never_drops_a_trigger_it_did_not_create():
    """``_`` in the trigger prefix is a LIKE wildcard; the match must be exact."""
    import sqlite3

    from kiro_crew.memory_index import changelog

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE notes (body TEXT)")
    db.execute("CREATE TRIGGER memory_index_logbook AFTER INSERT ON notes BEGIN SELECT 1; END")
    assert not changelog.is_present(db)
    changelog.strip(db)
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type = 'trigger'")]
    assert names == ["memory_index_logbook"]
