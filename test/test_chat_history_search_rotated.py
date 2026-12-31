"""A chat's history search after a size rotation moved its oldest rows to the archive.

Slot detail pages the chain with each member's archived rows before its live rows
(``read_messages_chained_full``), so the chat shows those rows on scroll-up. Search,
counts, the preview read and the search cache index the same corpus
(``archived_prefix.page_reader``), so a word only the archive holds is found, at the
index slot detail shows it at. These tests rotate a real transcript; nothing waits on
a clock.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.history as history
from kiro_crew import chat_search_cache as csc
from kiro_crew import history_files
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.dashboard import archived_prefix
from kiro_crew.dashboard import chat_history_cached as chc
from kiro_crew.dashboard import chat_history_search as shs
from kiro_crew.dashboard.handlers.sessions import message_query
from kiro_crew.history import ConversationLog
from kiro_crew.history_projection import TranscriptRevisionChanged
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

KEY = "dashboard:chat-long-run"
SEARCH = "/api/chat/slots/{slot}/history/search"
COUNTS = "/api/chat/slots/{slot}/history/counts"
AROUND = "/api/chat/slots/{slot}/history/around"
#: A tool row of about 170 bytes on disk.
TOOL_OUTPUT = "x" * 100
#: Tool rows in one long run: they pass the lowered rotation size below once.
RUN_ROWS = 40

needs_fts5 = pytest.mark.skipif(not fts5_available(), reason="SQLite has no FTS5")


@pytest.fixture
def log(tmp_path, monkeypatch) -> ConversationLog:
    monkeypatch.setattr(shs, "slot_history_key", lambda slot: slot.key)
    # 10 MB and 200 lines in production; 6 KB and 10 lines here, so one run of
    # RUN_ROWS tool rows rotates and the live file keeps the rows after it.
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 6_000)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 10)
    return ConversationLog(base_dir=tmp_path)


def _long_run(log: ConversationLog, rows: int = RUN_ROWS) -> None:
    for i in range(rows):
        log.append(KEY, "tool", f"{TOOL_OUTPUT} {i}")
    # A rotation's archive write starts the hourly sweep on its own thread.
    sweep = history_files._cleanup_thread
    if sweep is not None:
        sweep.join(FALLBACK_TIMEOUT_SECS)
        assert not sweep.is_alive()


def _shown(log: ConversationLog, word: str) -> list[int]:
    """The slot detail indexes of the rows that hold *word*, oldest first."""
    rows = log.read_messages_chained_full(KEY)
    return [i for i, m in enumerate(rows) if word in str(m.get("content", ""))]


def _reader(log: ConversationLog):
    """``archived_prefix.page_reader`` over *log*, looked up at call time, so a tree
    that lacks it pages the log itself and fails on these tests' assertions."""
    choose = getattr(archived_prefix, "page_reader", None)
    return log if choose is None else choose(log)


def _rotated(log: ConversationLog) -> int:
    """A chat whose only ``zebrafish`` row a rotation moved to the archive."""
    log.append(KEY, "user", "the zebrafish tank needs a new filter")
    _long_run(log)
    log.append(KEY, "user", "continue")
    assert archived_prefix.count(log, KEY), "the transcript must have rotated"
    assert all("zebrafish" not in m.get("content", "") for m in log.read_messages(KEY))
    [index] = _shown(log, "zebrafish")
    return index


def _app(log: ConversationLog) -> web.Application:
    slot = SimpleNamespace(key=KEY, _app="", workspace=None, _history_key=KEY)
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={KEY: slot}, _chat_pins=[])
    app.router.add_get(SEARCH, shs.api_chat_slot_history_search)
    app.router.add_get(COUNTS, shs.api_chat_slot_history_counts)
    app.router.add_get(AROUND, shs.api_chat_slot_history_around)
    return app


async def _get(client, route: str, query: str) -> dict:
    resp = await client.get(route.format(slot=KEY) + "?" + query)
    assert resp.status == 200
    return await resp.json()


def _search(reader, **kw) -> dict:
    kw.setdefault("query", message_query("zebrafish"))
    for name in ("since", "until", "before"):
        kw.setdefault(name, None)
    return shs.search_history(reader, KEY, kind="", limit=kw.pop("limit", 30), **kw)


@pytest.mark.asyncio
async def test_a_word_only_the_archive_holds_is_found_where_the_chat_shows_it(log):
    index = _rotated(log)

    async with TestClient(TestServer(_app(log))) as client:
        found = await _get(client, SEARCH, "q=zebrafish")
        counted = await _get(client, COUNTS, "q=zebrafish")
        around = await _get(client, AROUND, f"start={index}&end={index + 1}")

    assert [hit["index"] for hit in found["hits"]] == [index]
    assert counted["counts"][""] == 1 and counted["complete"] is True
    assert [m["content"] for m in around["messages"]] == ["the zebrafish tank needs a new filter"]
    assert around["row_layout"] == found["row_layout"]


@needs_fts5
@pytest.mark.asyncio
async def test_a_cache_built_before_the_rotation_finds_the_archived_row(log, monkeypatch):
    monkeypatch.setattr(chc, "BUILD_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    log.append(KEY, "user", "the zebrafish tank needs a new filter")
    csc.store_for(log._dir).update(log, KEY, chc.cache_entry)
    _long_run(log)
    log.append(KEY, "user", "continue")
    assert archived_prefix.count(log, KEY), "the transcript must have rotated"

    async with TestClient(TestServer(_app(log))) as client:
        found = await _get(client, SEARCH, "q=zebrafish")
        counted = await _get(client, COUNTS, "q=zebrafish")

    assert found.get("complete") is True, "the cache answers"
    assert [hit["index"] for hit in found["hits"]] == _shown(log, "zebrafish") == [0]
    assert counted["counts"][""] == 1


@needs_fts5
@pytest.mark.asyncio
async def test_a_build_queued_before_the_first_rotation_indexes_the_archived_rows(log):
    log.append(KEY, "user", "the zebrafish tank needs a new filter")
    # The one build thread waits here, so the first search's build runs after the rotation.
    gate = threading.Event()
    chc._builds().submit(gate.wait)
    try:
        async with TestClient(TestServer(_app(log))) as client:
            first = await _get(client, SEARCH, "q=zebrafish")
            build = chc._updates.get(chc._marker(csc.store_for(log._dir), KEY))
            assert first.get("indexing") is True
            assert build is not None and not build.done()
            await asyncio.to_thread(_long_run, log)
            await asyncio.to_thread(log.append, KEY, "user", "continue")
            assert archived_prefix.count(log, KEY), "the transcript must have rotated"
            gate.set()
            await asyncio.wait_for(build, FALLBACK_TIMEOUT_SECS)

            found = await _get(client, SEARCH, "q=zebrafish")
            counted = await _get(client, COUNTS, "q=zebrafish")
    finally:
        gate.set()

    assert found.get("complete") is True, "the cache answers"
    assert [hit["index"] for hit in found["hits"]] == _shown(log, "zebrafish") == [0]
    assert counted["counts"][""] == 1


@needs_fts5
def test_paging_lists_each_hit_once_across_the_archive_and_the_live_rows(log):
    for i in range(3):
        log.append(KEY, "user", f"zebrafish note {i}")
        _long_run(log)
    log.append(KEY, "user", "zebrafish note live")
    assert len(list((log._dir / "archive").glob("*.jsonl"))) >= 2, "it must rotate twice"
    shown = _shown(log, "zebrafish")
    reader = _reader(log)
    snap = csc.store_for(log._dir).update(reader, KEY, chc.cache_entry)

    for answer in (
        lambda before: _search(reader, before=before, limit=1),
        lambda before: chc.search_cached(
            csc.store_for(log._dir),
            snap,
            query=message_query("zebrafish"),
            kind="",
            since=None,
            until=None,
            before=before,
            limit=1,
        ),
    ):
        listed: list[int] = []
        before = None
        while True:
            page = answer(before)
            listed += [hit["index"] for hit in page["hits"]]
            before = page["next_before"]
            if before is None:
                break
        assert sorted(listed) == shown and len(listed) == len(shown) == 4


def test_a_sweep_that_removes_a_segment_changes_the_row_layout(log):
    _rotated(log)
    layout = shs.row_layout(_reader(log), KEY)
    # A retention sweep removes the oldest segment first.
    min((log._dir / "archive").glob("*.jsonl")).unlink()

    assert shs.row_layout(_reader(log), KEY) != layout


def test_a_page_in_the_live_rows_reads_no_archived_row(log, monkeypatch):
    _rotated(log)
    corpus = log.read_messages_chained_full(KEY)
    full_reads: list[str] = []
    real = log.read_messages_chained_full
    monkeypatch.setattr(
        log, "read_messages_chained_full", lambda key: full_reads.append(key) or real(key)
    )
    reader = _reader(log)

    probe = reader.read_messages_chained_page(KEY, limit=0)
    newest = reader.read_messages_chained_page(KEY, limit=5, expected_revision=probe.revision)

    assert (probe.total, newest.total) == (len(corpus), len(corpus))
    assert newest.messages == corpus[-5:] and newest.next_before == len(corpus) - 5
    assert full_reads == []


def test_a_write_during_the_corpus_read_fails_only_a_pinned_page(log, monkeypatch):
    _rotated(log)
    real = log.read_messages_chained_full

    def read_then_write(key: str) -> list[dict]:
        rows = real(key)
        log.append(KEY, "user", "a row written meanwhile")
        return rows

    monkeypatch.setattr(log, "read_messages_chained_full", read_then_write)
    reader = _reader(log)

    oldest = reader.read_messages_chained_page(KEY, limit=1, before=1)
    assert [m["content"] for m in oldest.messages] == ["the zebrafish tank needs a new filter"]
    probe = log.read_messages_chained_page(KEY, limit=0)
    with pytest.raises(TranscriptRevisionChanged):
        reader.read_messages_chained_page(KEY, limit=1, before=1, expected_revision=probe.revision)
