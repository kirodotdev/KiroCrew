"""A damaged session_index.db is removed and rebuilt, with one warning.

The index is derived data: every row is a copy of a transcript still on disk, so
a file SQLite calls damaged is removed and a new, empty index opens in its place
for the next backfill to refill. A file that will not go, or an open that fails
for any other reason, leaves the index off and logs one warning. Only the index
and its own sidecars may go; the transcripts beside them never do.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import pytest

from kiro_crew import history_index, history_search
from kiro_crew._sqlite_compat import fts5_available, sqlite3
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import INDEX_FILENAME, SessionSearchIndex
from kiro_crew.history_search import parse_search_query
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

_GARBAGE = b"this is not a database " * 400


def _truncated_index(tmp_path: Path) -> bytes:
    """A valid index cut to 100 bytes: SQLite reads it as malformed."""
    good = tmp_path / "good" / INDEX_FILENAME
    SessionSearchIndex(good).close()
    return good.read_bytes()[:100]


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == history_index.__name__ and r.levelno == logging.WARNING
    ]


def _hits(index: SessionSearchIndex, query: str) -> set[str]:
    needles, _phrase, _floor = parse_search_query(query)
    _fresh, per_needle = index.shortlist({}, needles)
    assert per_needle is not None
    return set().union(*per_needle.values())


def _sync(index: SessionSearchIndex, folder: Path, key: str, text: str) -> None:
    path = folder / f"{key}.jsonl"
    path.write_text(text, encoding="utf-8")
    st = path.stat()
    index.sync(
        key, mtime_ns=st.st_mtime_ns, size=st.st_size, dev=st.st_dev, ino=st.st_ino, texts=[text]
    )


@pytest.mark.parametrize("shape", ["garbage", "truncated"])
def test_damaged_index_is_removed_and_reopened_empty(tmp_path, opened, caplog, shape):
    data = _GARBAGE if shape == "garbage" else _truncated_index(tmp_path)
    folder = tmp_path / "sessions"
    db = folder / ".index" / INDEX_FILENAME
    db.parent.mkdir(parents=True)
    db.write_bytes(data)
    transcript = folder / "chat-a.jsonl"
    transcript.write_text('{"role": "user", "content": "keep me"}\n', encoding="utf-8")
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert index.available
    # A working index again: a row written now is found by the shortlist.
    _sync(index, folder, "chat-b", "quarterly report draft")
    assert "chat-b" in _hits(index, "quarterly")
    # Removed, not kept as a copy: it holds message text a later delete could not scrub.
    assert sorted(p.name for p in db.parent.iterdir() if "corrupt" in p.name) == []
    assert transcript.read_text(encoding="utf-8") == '{"role": "user", "content": "keep me"}\n'
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert str(db) in messages[0] and "removed it and started an empty index" in messages[0]


def test_damaged_index_the_backfill_refills(tmp_path, monkeypatch, caplog):
    """The projection's own instance comes back on, and one backfill fills it."""
    monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat-a", "user", "the quarterly report draft is in review")
    db = tmp_path / ".index" / INDEX_FILENAME
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(_GARBAGE)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)
    projection = log._catalog_projection
    try:
        assert projection.search_index.available
        report = projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
        assert report["indexed"] == 1
    finally:
        projection.search_index.close()
    assert (tmp_path / "chat-a.jsonl").exists()
    assert len(_warnings(caplog)) == 1


def test_damaged_index_that_will_not_go_stays_off_and_says_so(
    tmp_path, opened, monkeypatch, caplog
):
    """Another program holding the file (Windows) keeps today's behaviour, with a warning."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    real_unlink = Path.unlink

    def refuse(self, *args, **kwargs):
        if self == db:
            raise PermissionError(32, "The process cannot access the file", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert not index.available
    assert db.read_bytes() == _GARBAGE
    messages = _warnings(caplog)
    assert len(messages) == 1 and "kept in place" in messages[0] and str(db) in messages[0]


@pytest.mark.parametrize("linked", ["", "-wal"])
def test_a_symlinked_damaged_index_is_left_alone(tmp_path, opened, caplog, linked):
    """Removing a link would strand its target's message text where no delete reaches it."""
    folder = tmp_path / ".index"
    folder.mkdir()
    db = folder / INDEX_FILENAME
    target = tmp_path / f"elsewhere{linked}"
    target.write_bytes(_GARBAGE)
    link = folder / (INDEX_FILENAME + linked)
    if linked:
        db.write_bytes(_GARBAGE)
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable here: {exc}")
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert not index.available
    assert link.is_symlink() and target.read_bytes() == _GARBAGE
    messages = _warnings(caplog)
    assert len(messages) == 1
    # A linked sidecar is refused by the open itself, before any damage is read.
    assert ("is a symlink" if not linked else str(db)) in messages[0]


def test_a_damaged_index_with_another_hard_link_is_left_alone(tmp_path, opened, caplog):
    """The other name would keep every message after the rebuild, where no delete reaches it."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    other = tmp_path / "staging-name"
    try:
        os.link(db, other)
    except OSError as exc:
        pytest.skip(f"hard links unavailable here: {exc}")
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert not index.available
    assert db.read_bytes() == _GARBAGE and other.read_bytes() == _GARBAGE
    messages = _warnings(caplog)
    assert len(messages) == 1 and "has another hard link" in messages[0]


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX permission bits")
def test_the_new_index_is_no_wider_than_the_damaged_one(tmp_path, opened, monkeypatch):
    """A rebuild never makes the message text readable by more accounts than before."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    db.chmod(0o600)
    # Owner-only preparation skips folders it does not own (an operator's
    # redirected .index); the rebuild must not fall back to SQLite's 0644 there.
    monkeypatch.setattr(history_index, "prepare_owner_only_sqlite", lambda _path: None)
    old_umask = os.umask(0o022)
    try:
        index = opened(SessionSearchIndex(db))
    finally:
        os.umask(old_umask)

    assert index.available
    for name in (INDEX_FILENAME, INDEX_FILENAME + "-wal", INDEX_FILENAME + "-shm"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) & 0o077 == 0, name


def test_a_damaged_index_another_process_removes_mid_recovery_still_opens(
    tmp_path, opened, monkeypatch, caplog
):
    """The file vanishing between the damaged open and the removal is not an error."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    real = SessionSearchIndex._ensure_open
    calls = {"n": 0}

    def damaged_then_removed(self):
        calls["n"] += 1
        if calls["n"] <= 2:
            if calls["n"] == 2:
                db.unlink()  # the other process's recovery, between our two opens
            raise sqlite3.DatabaseError("file is not a database")
        return real(self)

    monkeypatch.setattr(SessionSearchIndex, "_ensure_open", damaged_then_removed)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert index.available
    assert _warnings(caplog) == []


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX permission bits")
def test_an_index_rebuilt_after_another_process_removed_it_is_owner_only(
    tmp_path, opened, monkeypatch
):
    """The re-open after a concurrent removal creates the file 0600, not SQLite's 0644."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    db.chmod(0o600)
    real = SessionSearchIndex._ensure_open
    calls = {"n": 0}

    def damaged_then_removed(self):
        calls["n"] += 1
        if calls["n"] <= 2:
            if calls["n"] == 2:
                db.unlink()  # the other process's recovery, between our two opens
            raise sqlite3.DatabaseError("file is not a database")
        return real(self)

    monkeypatch.setattr(SessionSearchIndex, "_ensure_open", damaged_then_removed)
    # A redirected .index, which owner-only preparation leaves alone.
    monkeypatch.setattr(history_index, "prepare_owner_only_sqlite", lambda _path: None)
    old_umask = os.umask(0o022)
    try:
        index = opened(SessionSearchIndex(db))
    finally:
        os.umask(old_umask)

    assert index.available
    for name in (INDEX_FILENAME, INDEX_FILENAME + "-wal", INDEX_FILENAME + "-shm"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) & 0o077 == 0, name


def test_a_new_index_that_cannot_be_created_falls_back_to_the_scan(
    tmp_path, opened, monkeypatch, caplog
):
    """A filesystem error while creating the replacement leaves the index off, never raises."""
    db = tmp_path / INDEX_FILENAME
    db.write_bytes(_GARBAGE)
    real_open = os.open

    def refuse(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(db):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(history_index.os, "open", refuse)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert not index.available
    messages = _warnings(caplog)
    assert len(messages) == 1 and "a new one did not open" in messages[0] and str(db) in messages[0]


def test_an_index_that_is_not_damaged_is_never_removed(tmp_path, opened, monkeypatch, caplog):
    """A lock or a full disk is not damage: the file stays, the index stays off, one warning."""
    db = tmp_path / INDEX_FILENAME
    SessionSearchIndex(db).close()
    before = db.read_bytes()

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history_index, "enable_wal", locked)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert not index.available
    assert db.read_bytes() == before
    messages = _warnings(caplog)
    assert len(messages) == 1 and "could not be opened" in messages[0]


def test_an_index_another_process_just_rebuilt_is_kept(tmp_path, opened, monkeypatch, caplog):
    """A damage error followed by a good re-open means someone else replaced the file."""
    db = tmp_path / INDEX_FILENAME
    first = opened(SessionSearchIndex(db))
    _sync(first, tmp_path, "chat-a", "quarterly report draft")
    first.close()
    real = SessionSearchIndex._ensure_open
    calls = {"n": 0}

    def damaged_once(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.DatabaseError("file is not a database")
        return real(self)

    monkeypatch.setattr(SessionSearchIndex, "_ensure_open", damaged_once)
    caplog.set_level(logging.WARNING, logger=history_index.__name__)

    index = opened(SessionSearchIndex(db))

    assert index.available
    assert "chat-a" in _hits(index, "quarterly")
    assert _warnings(caplog) == []
