"""``/history/prompts`` after a size rotation: ↑/↓ recall still reaches the prompts
the chat shows outside its live rows, which slot detail pages from the archive. Recall
reads that corpus through the derivation seam (``derive_messages_chained_full_with_keys``).
These tests drive the real route over a transcript that really rotated; nothing here
waits on a clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.history as history
from kiro_crew.dashboard import archived_prefix
from kiro_crew.dashboard import chat_history_prompts as chp
from kiro_crew.history import ConversationLog

PROMPTS = "/api/chat/slots/{slot}/history/prompts"
KEY = "dashboard:chat-long-run"
#: A tool row of about 170 bytes on disk.
TOOL_OUTPUT = "x" * 100
#: Tool rows in one long run: they pass the lowered rotation size below once.
RUN_ROWS = 40


def _app(log: ConversationLog) -> web.Application:
    app = web.Application()
    slot = SimpleNamespace(key=KEY, _app="", workspace=None, _history_key=KEY)
    app["state"] = SimpleNamespace(conversation_log=log, _slots={"chat-long-run": slot})
    app.router.add_get(PROMPTS, chp.api_chat_slot_history_prompts)
    return app


async def _recalled(log: ConversationLog, query: str = "") -> list[str]:
    async with TestClient(TestServer(_app(log))) as client:
        resp = await client.get(f"/api/chat/slots/chat-long-run/history/prompts{query}")
        assert resp.status == 200
        body = await resp.json()
    return [p["text"] for p in body["prompts"]]


def _shown_prompts(log: ConversationLog) -> list[str]:
    """The user rows of the corpus slot detail pages, oldest first."""
    return [m["content"] for m in log.read_messages_chained_full(KEY) if m.get("role") == "user"]


def _long_run(log: ConversationLog, rows: int = RUN_ROWS, **meta) -> None:
    """An agent run of *rows* tool rows with no prompt between them."""
    for i in range(rows):
        log.append(KEY, "tool", f"{TOOL_OUTPUT} {i}", **meta)


def _live_prompts(log: ConversationLog) -> list[str]:
    """The user rows the live file still holds, oldest first."""
    return [m["content"] for m in log.read_messages(KEY) if m.get("role") == "user"]


def _count_full_reads(log: ConversationLog, monkeypatch) -> list[str]:
    """Every whole-corpus read (live files plus archive) the route makes."""
    reads: list[str] = []
    real = log.derive_messages_chained_full_with_keys
    monkeypatch.setattr(
        log, "derive_messages_chained_full_with_keys", lambda k: reads.append(k) or real(k)
    )
    return reads


@pytest.fixture
def log(tmp_path, monkeypatch) -> ConversationLog:
    monkeypatch.setattr(chp, "slot_history_key", lambda slot: slot.key)
    # 10 MB and 200 lines in production; 6 KB and 10 lines here, so one run of
    # RUN_ROWS tool rows rotates and the live file keeps the rows after it.
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 6_000)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 10)
    return ConversationLog(base_dir=tmp_path)


@pytest.mark.asyncio
async def test_the_prompt_before_a_long_run_is_recalled_after_a_rotation(log, monkeypatch):
    log.append(KEY, "user", "set up the repo")
    log.append(KEY, "user", "now run the whole test suite and fix what fails")
    _long_run(log)

    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"
    assert _shown_prompts(log) == [
        "set up the repo",
        "now run the whole test suite and fix what fails",
    ]

    shown = _shown_prompts(log)
    full_reads = _count_full_reads(log, monkeypatch)

    assert await _recalled(log) == shown
    assert full_reads == [KEY], "one read of the corpus slot detail pages"


def test_a_prompt_repeated_across_two_rotations_keeps_its_oldest_id(log, tmp_path):
    # *limit* entries at the live first row still walk on: the run can go on into the archive.
    log.append(KEY, "user", "same", mid="old")
    _long_run(log, 2 * RUN_ROWS)
    log.append(KEY, "user", "same", mid="new")
    assert len(list((tmp_path / "archive").glob("*.jsonl"))) >= 2, "it must have rotated twice"
    assert _live_prompts(log) == ["same"]

    prompts = chp.read_prompts(log, KEY, limit=1)

    assert [(p["text"], p.get("id")) for p in prompts] == [("same", "old")]


@pytest.mark.asyncio
async def test_a_rotated_chat_recalls_its_archived_prompts_behind_a_live_one(log, monkeypatch):
    log.append(KEY, "user", "archived prompt")
    _long_run(log)
    log.append(KEY, "user", "live prompt")
    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"
    assert _live_prompts(log) == ["live prompt"]
    full_reads = _count_full_reads(log, monkeypatch)

    assert await _recalled(log) == ["archived prompt", "live prompt"]
    assert full_reads == [KEY]


@pytest.mark.asyncio
async def test_a_later_chain_members_archived_prompt_is_recalled(log):
    # A second transcript in the same tab rotates: its archive sits between live files.
    for text in ("first", "second", "third"):
        log.append("dashboard:chat-first-member", "user", f"{text} older prompt", tab_id="tab-1")
    log.append(KEY, "user", "archived prompt", tab_id="tab-1")
    _long_run(log, tab_id="tab-1")
    assert log.chain_mid_rotation(KEY), "the later member must have rotated"

    assert await _recalled(log, "?limit=2") == _shown_prompts(log)[-2:]


@pytest.mark.asyncio
async def test_live_rows_holding_more_prompts_than_asked_read_no_archive(log, monkeypatch):
    log.append(KEY, "user", "archived prompt")
    _long_run(log)
    for text in ("first live", "second live", "third live"):
        log.append(KEY, "user", text)
    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"
    assert _live_prompts(log) == ["first live", "second live", "third live"]
    full_reads = _count_full_reads(log, monkeypatch)

    assert await _recalled(log, "?limit=2") == ["second live", "third live"]
    assert full_reads == []


@pytest.mark.asyncio
async def test_an_unreadable_archive_leaves_the_live_rows_prompts(log, monkeypatch):
    log.append(KEY, "user", "archived prompt")
    _long_run(log)
    log.append(KEY, "user", "live prompt")
    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"

    def _unreadable(key):
        raise OSError("rotated archive is incomplete")

    monkeypatch.setattr(log, "derive_messages_chained_full_with_keys", _unreadable)

    assert await _recalled(log) == ["live prompt"]


@pytest.mark.asyncio
async def test_a_chat_whose_transcript_withholds_derivation_recalls_its_live_rows(log):
    """The seam refuses a restricted line, so the live rows' prompts are the answer."""
    log.append(KEY, "user", "archived prompt")
    _long_run(log)
    log.append(KEY, "user", "live prompt")
    await asyncio.to_thread(log.update_metadata, KEY, {"memory_mode": "incognito"})
    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"
    assert _shown_prompts(log) == ["archived prompt", "live prompt"]

    assert await _recalled(log) == ["live prompt"]


def test_a_display_floor_in_the_live_rows_leaves_the_archive_unread(log, monkeypatch):
    log.append(KEY, "user", "archived prompt")
    _long_run(log)
    log.append(KEY, "user", "before the floor")
    floor = log.read_messages(KEY)[-1]["ts"]
    for i in range(5):
        log.append(KEY, "tool", f"after the floor {i}")
    log.append(KEY, "user", "after the floor")
    assert archived_prefix.count(log, KEY) > 0, "the transcript must have rotated"
    assert _live_prompts(log) == ["before the floor", "after the floor"]
    full_reads = _count_full_reads(log, monkeypatch)

    prompts = chp.read_prompts(log, KEY, limit=20, floor=floor)

    assert [p["text"] for p in prompts] == ["after the floor"]
    assert full_reads == []


@pytest.mark.asyncio
async def test_a_chat_that_never_rotated_reads_only_its_live_rows(log, monkeypatch):
    log.append(KEY, "user", "hello")
    for i in range(20):
        log.append(KEY, "assistant", f"step {i}")
    full_reads = _count_full_reads(log, monkeypatch)

    assert await _recalled(log) == ["hello"]
    assert full_reads == []
