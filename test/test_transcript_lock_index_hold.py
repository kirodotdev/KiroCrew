"""The search index worker builds its rows without the transcript lock.

Building a long chat's keyword row or chunk rows reads every message and takes
seconds; done under the lock it made every writer of the chat wait, and a writer
in another process gave up after the acquire bound. Covers: the read holds no
lock, a delete or a segment purge landing mid-read leaves no row, a long hold
and an acquire timeout name their holder, and the dashboard's periodic save
skips a busy chat instead of waiting.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import history, history_locks
from kiro_crew import history_vectors_index as chunking
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.history import ConversationLog, HistoryLockTimeout
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

KEY = "dashboard_long"
_TOKENIZER = chunking.Tokenizer(lambda text: len(text.split()), "words-1")


def _chat(base: Path, rows: int = 6) -> ConversationLog:
    log = ConversationLog(base_dir=base)
    for i in range(rows):
        log.append(KEY, "user" if i % 2 == 0 else "assistant", f"row {i} about the lock")
    return log


def _during_read(monkeypatch: pytest.MonkeyPatch, log: ConversationLog, act) -> list[object]:
    """Run *act* while the index read is under way; returns what the lock looked like."""
    seen: list[object] = []
    real = ConversationLog._iter_message_texts

    def reading(self, key: str, **kwargs) -> Iterator[str]:
        seen.append(log._flock_hold_witness(key))
        yield from real(self, key, **kwargs)
        # Once every row is read, before anything is written.
        act()

    monkeypatch.setattr(ConversationLog, "_iter_message_texts", reading)
    return seen


def _index_keys(log: ConversationLog) -> set[str]:
    return set(log._catalog_projection.search_index.indexed_keys())


def _chunk_keys(base: Path) -> set[str]:
    import sqlite3

    path = base / ".index" / "session_vectors.db"
    if not path.exists():
        return set()
    db = sqlite3.connect(path)
    try:
        return {row[0] for row in db.execute("SELECT DISTINCT session_key FROM chunk_ref")}
    except sqlite3.OperationalError:  # the table is created by the first write
        return set()
    finally:
        db.close()


def _chunk(log: ConversationLog, base: Path) -> str:
    store = chunking.vector_store_for(base)
    try:
        return chunking.chunk_session(log, store, KEY, _TOKENIZER)
    finally:
        store.close()


@pytest.fixture(autouse=True)
def _close_search_indexes(_floor_monkeypatch):
    """Close the SQLite search index every ``ConversationLog`` here opened lazily."""
    created: list[ConversationLog] = []
    real_init = ConversationLog.__init__

    def tracking_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        created.append(self)

    _floor_monkeypatch.setattr(ConversationLog, "__init__", tracking_init)
    yield
    for log in created:
        index = getattr(log._catalog_projection, "_index", None)
        if index is not None:
            index.close()


needs_fts5 = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")
# Windows reads under the lock (``history_index_hold.read_hold``) and its ctime is a creation time.
posix_only = pytest.mark.skipif(not IS_POSIX, reason="Windows reads under the lock")


@needs_fts5
@posix_only
def test_the_keyword_row_is_read_without_the_lock(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    seen = _during_read(monkeypatch, log, lambda: None)

    assert log._catalog_projection.index_session(KEY) is True

    assert seen == [None]
    assert _index_keys(log) == {KEY}


@needs_fts5
def test_a_delete_during_the_keyword_read_leaves_no_row(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    deleter = ConversationLog(base_dir=tmp_path)
    _during_read(monkeypatch, log, lambda: deleter.delete_session(KEY))

    assert log._catalog_projection.index_session(KEY) is False

    assert not log._path(KEY).exists()
    assert _index_keys(log) == set()


@needs_fts5
def test_a_segment_purged_during_the_keyword_read_leaves_no_row(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 400)
    log = _chat(tmp_path, rows=24)
    segments = rotated_segment_paths(tmp_path, KEY)
    assert segments, "the chat never rotated"
    _during_read(monkeypatch, log, lambda: segments[0].unlink())

    assert log._catalog_projection.index_session(KEY) is False

    assert _index_keys(log) == set()


@needs_fts5
def test_the_keyword_row_is_written_under_the_lock(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    index = log._catalog_projection.search_index
    real_sync = type(index).sync
    held: list[object] = []

    def sync_under(self, key, **kwargs):
        held.append(log._flock_hold_witness(key))
        return real_sync(self, key, **kwargs)

    monkeypatch.setattr(type(index), "sync", sync_under)

    assert log._catalog_projection.index_session(KEY) is True

    assert len(held) == 1 and held[0] is not None


@needs_fts5
def test_the_old_keyword_row_is_dropped_without_the_lock(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    assert log._catalog_projection.index_session(KEY) is True
    log.append(KEY, "user", "one more row")
    index = log._catalog_projection.search_index
    real_drop = type(index).drop
    held: list[object] = []

    def drop_watched(self, keys, **kwargs):
        keys = list(keys)
        if KEY in keys:
            held.append(log._flock_hold_witness(KEY))
        return real_drop(self, keys, **kwargs)

    monkeypatch.setattr(type(index), "drop", drop_watched)

    assert log._catalog_projection.index_session(KEY) is True

    assert held == [None]
    assert set(index.fresh_keys({KEY: log._path(KEY).stat()})) == {KEY}


@needs_fts5
@posix_only
def test_a_segment_moved_away_and_back_during_the_read_leaves_no_row(tmp_path, monkeypatch) -> None:
    """A delete that is refused puts the segments back with the same name, inode and mtime."""
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 400)
    log = _chat(tmp_path, rows=24)
    segment = rotated_segment_paths(tmp_path, KEY)[0]
    aside = tmp_path / "aside.jsonl"

    def away_and_back() -> None:
        replace_with_retry(segment, aside)
        replace_with_retry(aside, segment)

    _during_read(monkeypatch, log, away_and_back)

    assert log._catalog_projection.index_session(KEY) is False

    assert _index_keys(log) == set()


@needs_fts5
def test_a_reindex_drops_the_old_row_without_a_wal_truncate(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    assert log._catalog_projection.index_session(KEY) is True
    log.append(KEY, "user", "one more row")
    index = log._catalog_projection.search_index
    truncates: list[object] = []
    real_truncate = type(index)._truncate_wal
    monkeypatch.setattr(
        type(index),
        "_truncate_wal",
        lambda self, conn: truncates.append(conn) or real_truncate(self, conn),
    )

    assert log._catalog_projection.index_session(KEY) is True

    assert truncates == []


@needs_fts5
def test_on_windows_the_read_stays_under_the_lock(tmp_path, monkeypatch) -> None:
    """Windows refuses to delete a file a reader holds open, so there a delete waits."""
    from kiro_crew import history_index_hold

    log = _chat(tmp_path)
    monkeypatch.setattr(history_index_hold, "_READ_UNLOCKED", False)
    seen = _during_read(monkeypatch, log, lambda: None)

    assert log._catalog_projection.index_session(KEY) is True

    assert len(seen) == 1 and seen[0] is not None


@posix_only
def test_the_chunk_rows_are_read_without_the_lock(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    seen = _during_read(monkeypatch, log, lambda: None)

    assert _chunk(log, tmp_path) == chunking.INDEXED

    assert seen == [None]
    assert _chunk_keys(tmp_path) == {KEY}


def test_the_chunk_rows_are_written_under_the_lock(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    real_sync = chunking.SessionVectorStore.sync_session
    held: list[object] = []

    def sync_under(self, key, *args, **kwargs):
        held.append(log._flock_hold_witness(key))
        return real_sync(self, key, *args, **kwargs)

    monkeypatch.setattr(chunking.SessionVectorStore, "sync_session", sync_under)

    assert _chunk(log, tmp_path) == chunking.INDEXED

    assert len(held) == 1 and held[0] is not None


def test_on_windows_the_chunk_privacy_check_stays_under_the_lock(tmp_path, monkeypatch) -> None:
    from kiro_crew import history_index_hold

    log = _chat(tmp_path)
    monkeypatch.setattr(history_index_hold, "_READ_UNLOCKED", False)
    real_check = ConversationLog._withhold_if_restricted
    held: list[object] = []

    def check_watched(self, key):
        held.append(log._flock_hold_witness(key))
        return real_check(self, key)

    monkeypatch.setattr(ConversationLog, "_withhold_if_restricted", check_watched)

    assert _chunk(log, tmp_path) == chunking.INDEXED

    assert held and all(h is not None for h in held)


def test_a_delete_during_the_chunk_read_leaves_no_rows(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    deleter = ConversationLog(base_dir=tmp_path)
    _during_read(monkeypatch, log, lambda: deleter.delete_session(KEY))

    assert _chunk(log, tmp_path) == chunking.RETRY

    assert _chunk_keys(tmp_path) == set()


def test_a_chat_turned_private_during_the_chunk_read_loses_its_rows(tmp_path, monkeypatch) -> None:
    log = _chat(tmp_path)
    writer = ConversationLog(base_dir=tmp_path)
    _during_read(
        monkeypatch, log, lambda: writer.update_metadata(KEY, {"memory_mode": "incognito"})
    )

    assert _chunk(log, tmp_path) == chunking.RETRY

    assert _chunk_keys(tmp_path) == set()


def test_a_long_hold_is_logged_with_its_caller(tmp_path, monkeypatch, caplog) -> None:
    log = _chat(tmp_path, rows=1)
    monkeypatch.setattr(
        history_locks, "_LONG_HOLD_LOG_S", -1.0
    )  # flake-ok: a threshold below any hold, not a wait

    with caplog.at_level(logging.WARNING, logger="kiro_crew.history"):
        with log._locked(KEY):
            pass

    held = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.history" and "held the transcript lock" in r.getMessage()
    ]
    assert len(held) == 1
    assert KEY in held[0]
    assert "test_transcript_lock_index_hold.py" in held[0]
    assert "test_a_long_hold_is_logged_with_its_caller" in held[0]


@pytest.mark.parametrize("seam", ["publication_hold", "derive_messages", "derive_messages_chained"])
def test_a_long_derivation_hold_names_its_caller_not_the_seam(
    tmp_path, monkeypatch, caplog, seam
) -> None:
    log = _chat(tmp_path, rows=1)
    monkeypatch.setattr(
        history_locks, "_LONG_HOLD_LOG_S", -1.0
    )  # flake-ok: a threshold below any hold, not a wait

    with caplog.at_level(logging.WARNING, logger="kiro_crew.history"):
        if seam == "publication_hold":
            with log.publication_hold(KEY):
                pass
        else:
            getattr(log, seam)(KEY)

    held = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.history" and "held the transcript lock" in r.getMessage()
    ]
    assert len(held) == 1
    entry, caller = held[0].split(" at ", 1)[1].split(" < ")
    assert entry.startswith("history_derivation.py:")
    assert entry.endswith(f" {seam}")
    assert caller.startswith("test_transcript_lock_index_hold.py:")
    assert caller.endswith(" test_a_long_derivation_hold_names_its_caller_not_the_seam")


@contextlib.contextmanager
def _held(base: Path, *, other_spelling: bool) -> Iterator[None]:
    """A thread named ``test-holder`` holds the chat's lock until the block ends.

    With *other_spelling* it reaches the chat through a symlinked folder name,
    made beside *base*, so *base* must be a subfolder of the test's own tmp_path. The
    in-process lock is keyed by that name, so the holder shares only the sidecar's
    ``flock`` with the code under test, exactly as a holder in another process does.
    """
    if other_spelling:
        alias = base.parent / f"{base.name}-alias"
        alias.symlink_to(base, target_is_directory=True)
        base = alias
    release = threading.Event()
    taken = threading.Event()

    def hold() -> None:
        with ConversationLog(base_dir=base)._locked(KEY):
            taken.set()
            release.wait(FALLBACK_TIMEOUT_SECS)

    holder = threading.Thread(target=hold, name="test-holder", daemon=True)
    holder.start()
    try:
        assert taken.wait(FALLBACK_TIMEOUT_SECS), "the holder never took the lock"
        yield
    finally:
        release.set()
        holder.join(FALLBACK_TIMEOUT_SECS)


@pytest.mark.skipif(not IS_POSIX, reason="a symlinked folder name needs POSIX")
def test_an_acquire_timeout_names_the_holder(tmp_path, monkeypatch, caplog) -> None:
    base = tmp_path / "sessions"
    base.mkdir()
    log = _chat(base, rows=1)
    # The lock table is the host's (a procfs mounted subset=pid has none), so the
    # owner lookup answers from the sidecar this test's holder took.
    lock_ino = log._lock_path(KEY).stat().st_ino
    looked: list[int] = []

    def owner(st):
        looked.append(st.st_ino)
        return os.getpid() if st.st_ino == lock_ino else None

    monkeypatch.setattr(history_locks.platform_compat, "flock_owner_pid", owner)
    monkeypatch.setattr(
        history, "_FLOCK_ACQUIRE_TIMEOUT_S", 0.2
    )  # flake-ok: the holder holds until released, so the timeout always fires

    with _held(base, other_spelling=True):
        with caplog.at_level(logging.WARNING, logger="kiro_crew.history"):
            with pytest.raises(HistoryLockTimeout):
                log.append(KEY, "user", "waits")

    timed_out = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.history"
        and "not acquired within" in r.getMessage()
        and KEY in r.getMessage()
    ]
    assert len(timed_out) == 1
    assert f"held by pid {os.getpid()} (this process" in timed_out[0]
    assert looked == [lock_ino]


@pytest.mark.skipif(not IS_POSIX, reason="a symlinked sidecar needs POSIX")
def test_taking_the_lock_writes_nothing_through_a_symlinked_sidecar(tmp_path) -> None:
    log = _chat(tmp_path, rows=1)
    lock_path = log._lock_path(KEY)
    target = tmp_path / "not-a-lock.txt"
    target.write_text("keep me", encoding="utf-8")
    lock_path.unlink(missing_ok=True)
    lock_path.symlink_to(target)
    fresh = ConversationLog(base_dir=tmp_path)

    fresh.append(KEY, "user", "through the lock")

    assert target.read_text(encoding="utf-8") == "keep me"


def _state(base: Path, monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.state import DashboardState

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: base)
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=base),
    )
    slot = cp._rehydrate_slot_from_history(state, "long")
    assert slot is not None
    state._slots[slot.key] = slot
    slot.append("user", "unsaved", "msg msg-u", ts="t9999", meta={"mid": "m-new"}, mint_mid=False)
    slot.drain()
    slot._dirty = True
    return state, slot


@pytest.mark.parametrize("other_spelling", [False, True], ids=["same-process-lock", "flock-only"])
def test_the_periodic_save_skips_a_busy_chat_and_saves_it_next_pass(
    tmp_path, monkeypatch, caplog, other_spelling
) -> None:
    if other_spelling and not IS_POSIX:
        pytest.skip("a symlinked folder name needs POSIX")
    base = tmp_path / "sessions"
    base.mkdir()
    _chat(base, rows=4)
    state, slot = _state(base, monkeypatch)
    # The skip is proved by what the acquire did, not by how long it took: the
    # in-process lock was asked with no wait, and the flock poll never slept.
    asked: list[bool] = []
    real_hold = history_locks._hold_file_lock

    def hold_spied(lock, key, no_wait):
        if threading.current_thread().name == "test-flush":
            asked.append(no_wait)
        return real_hold(lock, key, no_wait)

    slept: list[float] = []
    real_time = history._time

    class _NoSleep:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def sleep(self, secs: float) -> None:
            if threading.current_thread().name == "test-flush":
                slept.append(secs)
                raise AssertionError("the periodic save polled the busy lock")
            real_time.sleep(secs)

    monkeypatch.setattr(history_locks, "_hold_file_lock", hold_spied)
    # Through the facade: ``_time`` is mirrored onto every owner of the family.
    monkeypatch.setattr(history, "_time", _NoSleep())

    with caplog.at_level(logging.WARNING):
        with _held(base, other_spelling=other_spelling):
            flusher = threading.Thread(
                target=state._flush_dirty_slots, name="test-flush", daemon=True
            )
            flusher.start()
            # A hang guard only: the save under test never waits on the holder.
            flusher.join(FALLBACK_TIMEOUT_SECS)
            finished = not flusher.is_alive()
        flusher.join(FALLBACK_TIMEOUT_SECS)

    assert finished, "the periodic save waited on the busy chat"
    assert asked and all(asked)
    assert slept == []
    assert slot._dirty is True
    assert "unsaved" not in log_text(base)
    assert not [r for r in caplog.records if "Flush failed" in r.getMessage()]
    assert not [r for r in caplog.records if "Failed to save slot" in r.getMessage()]

    state._flush_dirty_slots()

    assert slot._dirty is False
    assert "unsaved" in log_text(base)


def log_text(base: Path) -> str:
    return ConversationLog(base_dir=base)._path(KEY).read_text(encoding="utf-8")
