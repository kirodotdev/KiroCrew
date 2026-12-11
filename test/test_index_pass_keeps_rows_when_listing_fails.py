"""A pass whose directory listing fails must not empty the search index or the chunk store.

``list_sessions`` answers ``[]`` with ``complete=False`` when the session folder
cannot be read (a ``scandir`` OSError such as EIO on a flaky disk or EMFILE
under load). The index worker's two passes (``backfill_index`` and
``backfill_chunks``) read that empty listing as "every session left the window"
and dropped every row: the next pass re-read and re-indexed every transcript, and
every embedded chunk's vector was gone for the gateway's fill to recompute.

Counts rows, vectors and re-indexed sessions; the failure is raised from the real
listing call. No clock is waited on: the transcripts carry a fixed mtime past the
quiet window, and the listing memo is off.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
from pathlib import Path

import pytest

from kiro_crew import history_listing_memo, history_search
from kiro_crew import history_vectors_index as chunking
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.history_search_listing import ListingRow

pytestmark = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

_SESSIONS = 20
_TOKENIZER = chunking.Tokenizer(lambda text: len(text.split()), "words-1")
#: A fixed mtime far older than the backfill quiet window, so no pass defers a file.
_SETTLED_MTIME = 1_700_000_000
_LISTING_ERRORS = pytest.mark.parametrize("code", [errno.EIO, errno.EMFILE], ids=["EIO", "EMFILE"])


@pytest.fixture
def no_listing_memo(monkeypatch: pytest.MonkeyPatch) -> None:
    # In the worker every gateway append moves the folder or the files, so the
    # listing is re-read; here the memo would answer the failing pass from before.
    monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _write(base: Path, key: str, text: str, *, mode: str = "persistent") -> None:
    lines = [
        json.dumps({"_type": "metadata", "title": f"session {key}", "memory_mode": mode}),
        json.dumps({"role": "user", "content": text}),
        json.dumps({"role": "assistant", "content": f"reply about {text}"}),
    ]
    path = base / f"{key}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.utime(path, (_SETTLED_MTIME, _SETTLED_MTIME))


def _seeded(tmp_path: Path) -> Path:
    base = tmp_path / "sessions"
    base.mkdir()
    for n in range(_SESSIONS):
        _write(base, f"chat{n:03d}", f"topic number {n} deployment notes")
    return base


def _index_pass(projection) -> dict[str, int]:
    """One keyword pass with no time budget, so a slow runner cannot cut it short."""
    return projection.backfill_index(budget_secs=math.inf)  # flake-ok: no budget, not a wait


def _listing_fails_once(monkeypatch: pytest.MonkeyPatch, base: Path, code: int) -> list[int]:
    """Make the next ``scandir`` of *base* raise *code*, as a flaky disk or a full fd table does."""
    real = os.scandir
    failed: list[int] = []

    def scandir(path=".", *args, **kwargs):
        if not failed and os.fspath(path) == os.fspath(base):
            failed.append(code)
            raise OSError(code, os.strerror(code), os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    return failed


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == history_search.__name__ and r.levelno == logging.WARNING
    ]


def _vectors(store) -> int:
    return len(store.vector_rows("sig", chunking.chunker_value(_TOKENIZER)))


def _embed_all(store) -> None:
    """Stand in for the gateway's fill: every pending chunk gets a vector."""
    pending = store.pending_batch(10_000)
    assert store.write_vectors([(cid, b"\x00" * 8) for cid, _ in pending], "sig") == len(pending)


@_LISTING_ERRORS
def test_a_failed_listing_keeps_every_keyword_index_row(
    tmp_path, monkeypatch, caplog, no_listing_memo, code
):
    base = _seeded(tmp_path)
    projection = ConversationLog(base_dir=base)._catalog_projection
    caplog.set_level(logging.WARNING, logger=history_search.__name__)
    try:
        assert _index_pass(projection)["indexed"] == _SESSIONS
        assert _warnings(caplog) == [], "a complete listing warned"

        failed = _listing_fails_once(monkeypatch, base, code)
        during = _index_pass(projection)
        assert failed == [code], "the pass did not reach the failing folder read"
        warned = _warnings(caplog)

        kept = len(projection.search_index.indexed_keys())
        after = _index_pass(projection)
    finally:
        projection.search_index.close()

    assert during["dropped"] == 0, f"one failed listing dropped {during['dropped']} rows"
    assert kept == _SESSIONS, f"index rows after a failed listing: {kept} of {_SESSIONS}"
    assert after["indexed"] == 0, f"the next pass re-indexed {after['indexed']} transcripts"
    assert len(warned) == 1, warned
    assert os.strerror(code) in warned[0]
    assert _warnings(caplog) == warned, "the good pass after it warned too"


@_LISTING_ERRORS
def test_a_failed_listing_keeps_every_chunk_and_vector(
    tmp_path, monkeypatch, caplog, no_listing_memo, code
):
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    store = chunking.vector_store_for(base)
    caplog.set_level(logging.WARNING, logger=history_search.__name__)
    try:
        assert chunking.backfill_chunks(log, store, _TOKENIZER)["indexed"] == _SESSIONS
        _embed_all(store)
        vectors_before = _vectors(store)
        assert vectors_before >= _SESSIONS

        failed = _listing_fails_once(monkeypatch, base, code)
        during = chunking.backfill_chunks(log, store, _TOKENIZER)
        assert failed == [code], "the pass did not reach the failing folder read"
        warned = _warnings(caplog)

        held = len(store.indexed_keys())
        vectors_after = _vectors(store)
        after = chunking.backfill_chunks(log, store, _TOKENIZER)
    finally:
        store.close()
        log._catalog_projection.search_index.close()

    assert during["dropped"] == 0, f"one failed listing dropped {during['dropped']} sessions"
    assert held == _SESSIONS, f"chunked sessions after a failed listing: {held} of {_SESSIONS}"
    assert vectors_after == vectors_before, f"vectors: {vectors_after} of {vectors_before}"
    assert after["indexed"] == 0, f"the next pass re-chunked {after['indexed']} transcripts"
    assert len(warned) == 1, warned
    assert os.strerror(code) in warned[0]


def test_the_next_complete_listing_drops_what_really_left_both_stores(
    tmp_path, monkeypatch, caplog, no_listing_memo
):
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    projection = log._catalog_projection
    store = chunking.vector_store_for(base)
    caplog.set_level(logging.WARNING, logger=history_search.__name__)
    try:
        _index_pass(projection)
        chunking.backfill_chunks(log, store, _TOKENIZER)
        (base / "chat000.jsonl").unlink()

        _listing_fails_once(monkeypatch, base, errno.EIO)
        assert _index_pass(projection)["dropped"] == 0
        _listing_fails_once(monkeypatch, base, errno.EIO)
        assert chunking.backfill_chunks(log, store, _TOKENIZER)["dropped"] == 0
        assert "chat000" in projection.search_index.indexed_keys()
        assert "chat000" in store.indexed_keys()
        # Both passes of one worker cycle, and any later failed ones, warn once.
        assert len(_warnings(caplog)) == 1, _warnings(caplog)

        assert _index_pass(projection)["dropped"] == 1
        assert chunking.backfill_chunks(log, store, _TOKENIZER)["dropped"] == 1
        index_keys = projection.search_index.indexed_keys()
        chunk_keys = store.indexed_keys()
    finally:
        store.close()
        projection.search_index.close()

    assert "chat000" not in index_keys and len(index_keys) == _SESSIONS - 1
    assert "chat000" not in chunk_keys and len(chunk_keys) == _SESSIONS - 1


def test_an_unreadable_file_drops_only_its_own_rows(tmp_path, monkeypatch, caplog, no_listing_memo):
    """One file whose stat fails loses its own rows, as before, and holds back no other drop.

    Its privacy is unknown while it cannot be read, so its rows go; the folder
    itself listed, so the sessions that really left still leave.
    """
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    projection = log._catalog_projection
    store = chunking.vector_store_for(base)
    caplog.set_level(logging.WARNING, logger=history_search.__name__)
    real_row = projection._listing_row
    unreadable = os.fspath(base / "chat005.jsonl")

    def listing_row(path, key, entry):
        if path == unreadable:
            return ListingRow("unreadable", None, False, None, None, True)
        return real_row(path, key, entry)

    try:
        _index_pass(projection)
        chunking.backfill_chunks(log, store, _TOKENIZER)
        (base / "chat000.jsonl").unlink()
        monkeypatch.setattr(projection, "_listing_row", listing_row)
        assert projection.list_sessions_status()[1] is False

        assert _index_pass(projection)["dropped"] == 2
        assert chunking.backfill_chunks(log, store, _TOKENIZER)["dropped"] == 2
        index_keys = projection.search_index.indexed_keys()
        chunk_keys = store.indexed_keys()
    finally:
        store.close()
        projection.search_index.close()

    for keys in (index_keys, chunk_keys):
        assert "chat005" not in keys and "chat000" not in keys and len(keys) == _SESSIONS - 2
    assert _warnings(caplog) == [], "the listing names an unreadable file itself"


def test_a_removed_folder_still_empties_both_stores(tmp_path, monkeypatch, no_listing_memo):
    """A folder that is gone lists complete and empty, so nothing is left to index."""
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    projection = log._catalog_projection
    store = chunking.vector_store_for(base)
    try:
        _index_pass(projection)
        chunking.backfill_chunks(log, store, _TOKENIZER)
        # The stores stay open on their own files; only the listing looks elsewhere.
        monkeypatch.setattr(log, "_dir", tmp_path / "removed")
        assert projection.list_sessions_status() == ([], True)

        assert _index_pass(projection)["dropped"] == _SESSIONS
        assert chunking.backfill_chunks(log, store, _TOKENIZER)["dropped"] == _SESSIONS
        index_keys = projection.search_index.indexed_keys()
        chunk_keys = store.indexed_keys()
    finally:
        store.close()
        projection.search_index.close()

    assert index_keys == set()
    assert chunk_keys == set()


def test_a_complete_listing_still_drops_a_private_session(tmp_path, no_listing_memo):
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    store = chunking.vector_store_for(base)
    try:
        chunking.backfill_chunks(log, store, _TOKENIZER)
        _write(base, "chat001", "topic number 1 deployment notes", mode="incognito")

        assert chunking.backfill_chunks(log, store, _TOKENIZER)["dropped"] == 1
        held = store.indexed_keys()
    finally:
        store.close()
        log._catalog_projection.search_index.close()

    assert "chat001" not in held and len(held) == _SESSIONS - 1


def test_the_listing_readers_answer_as_before(tmp_path, monkeypatch, no_listing_memo):
    """Other callers of the listing see the same shapes and rows as before."""
    base = _seeded(tmp_path)
    log = ConversationLog(base_dir=base)
    projection = log._catalog_projection
    try:
        sessions, complete = projection.list_sessions_status()
        assert complete is True
        assert [s["key"] for s in sessions] == [s["key"] for s in log.list_sessions()]
        window = chunking.search_window(log)
        assert [s["key"] for s in window] == [
            s["key"]
            for s in history_search._searchable(log.list_sessions())[
                : history_search._facade_search_scan_window()
            ]
        ]

        _listing_fails_once(monkeypatch, base, errno.EIO)
        assert projection.list_sessions_status() == ([], False)
        _listing_fails_once(monkeypatch, base, errno.EIO)
        assert chunking.search_window(log) == []
    finally:
        projection.search_index.close()
