"""A resumed chat whose oldest rows were rotated to archive/ pages back to them.

A size rotation moves a transcript's oldest rows into ``sessions/archive/``. Slot
detail pages a corpus that starts with those rows, so the ``next_before`` cursor a
client sends back counts them. The resume route's first page must carry the same
cursor, or "load older" after a revive lands on the wrong rows.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

import kiro_crew.history as history_module
from kiro_crew import history_archive_text
from kiro_crew.dashboard import archived_prefix

_ROWS = 1200
#: Rows the resume route's first page carries (``recent = slot.messages[-200:]``).
_RESUME_PAGE = 200
_KEY = "dashboard:rot1"


def _row_no(message: dict) -> int:
    return int(message["content"].split()[0].removeprefix("row-"))


def _row_nos(messages: list[dict]) -> list[int]:
    """The transcript rows among *messages*, by number; an approval card is not one."""
    return [_row_no(m) for m in messages if m.get("content", "").startswith("row-")]


async def _chat(
    tmp_path,
    monkeypatch,
    rows: int = _ROWS,
    max_bytes: int = 60_000,
    stop_at_rotation: bool = False,
    drop_record: bool = False,
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", max_bytes)
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 200)
    state = _make_state(tmp_path)
    log = state.conversation_log
    for i in range(rows):
        log.append(_KEY, "user" if i % 2 == 0 else "assistant", f"row-{i:04d} " + "x" * 150)
        if stop_at_rotation and log.read_rotated_messages_chained(_KEY):
            break
    await asyncio.to_thread(
        log.update_metadata, _KEY, {"closed": True, "closed_at": 1.0, "title": "Rotated"}
    )
    if drop_record:
        # A chat rotated before the archive kept its row-count record.
        history_archive_text._record_file(log._dir, _KEY).unlink()
        assert archived_prefix.count(log, _KEY) is None, "fixture: the count must be unknown"
    return state


async def _walk_back(client: TestClient, first: dict) -> list[int]:
    """Row numbers from the oldest reachable row to the newest, paging back from *first*."""
    rows = _row_nos(first["messages"])
    cursor, more = first["next_before"], first["has_more"]
    for _ in range(100):
        if not more:
            break
        resp = await client.get(f"/api/chat/slots/rot1?before={cursor}&limit=50")
        assert resp.status == 200
        page = await resp.json()
        rows = _row_nos(page["messages"]) + rows
        cursor, more = page["next_before"], page["has_more"]
    return rows


_RECORD = pytest.mark.parametrize("drop_record", [False, True], ids=["recorded", "unrecorded"])


@pytest.mark.asyncio
@_RECORD
async def test_revived_rotated_chat_pages_back_through_every_older_row(
    tmp_path, monkeypatch, drop_record
):
    state = await _chat(tmp_path, monkeypatch, drop_record=drop_record)
    assert state.conversation_log.read_rotated_messages_chained(_KEY), "fixture must rotate"
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        assert resp.status == 200
        first = await resp.json()
        detail = await (await client.get("/api/chat/slots/rot1?limit=200")).json()
        walked = await _walk_back(client, first)

    assert (first["next_before"], first["has_more"], first["total"]) == (
        detail["next_before"],
        detail["has_more"],
        detail["total"],
    ), "the resume page's cursor differs from the one slot detail serves for the same rows"
    assert walked == list(range(_ROWS)), (
        "paging back from the resume page skipped or reordered rows: "
        f"{walked[:3]}..{walked[-3:]} ({len(walked)} rows)"
    )


@pytest.mark.asyncio
@_RECORD
async def test_resume_of_an_open_rotated_chat_carries_the_same_cursor(
    tmp_path, monkeypatch, drop_record
):
    state = await _chat(tmp_path, monkeypatch, drop_record=drop_record)
    async with TestClient(TestServer(_make_app(state))) as client:
        assert (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).status == 200
        again = await (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).json()
        detail = await (await client.get("/api/chat/slots/rot1?limit=200")).json()
        walked = await _walk_back(client, again)

    assert (again["next_before"], again["has_more"]) == (detail["next_before"], detail["has_more"])
    assert walked == list(range(_ROWS))


@pytest.mark.asyncio
async def test_an_open_chat_that_rotated_after_it_opened_repeats_no_row(tmp_path, monkeypatch):
    state = await _chat(tmp_path, monkeypatch)
    log = state.conversation_log
    async with TestClient(TestServer(_make_app(state))) as client:
        assert (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).status == 200
        # The open slot keeps the row count it loaded with while a rotation
        # moves more of the live file to archive/.
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 1)
        monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", _RESUME_PAGE // 2)
        with log._lock:
            log._maybe_rotate(log._path(_KEY), _KEY)
        assert len(log.read_messages_chained(_KEY)) <= _RESUME_PAGE // 2, "fixture must rotate"
        again = await (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).json()
        walked = await _walk_back(client, again)

    assert walked == list(range(_ROWS)), (
        "paging back from the open chat's resume skipped or repeated rows: "
        f"{walked[:3]}..{walked[-3:]} ({len(walked)} rows)"
    )


@pytest.mark.asyncio
async def test_an_open_chat_with_an_answered_approval_card_skips_no_row(tmp_path, monkeypatch):
    state = await _chat(tmp_path, monkeypatch)
    async with TestClient(TestServer(_make_app(state))) as client:
        assert (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).status == 200
        # An answered approval card sits in the open slot's window, never on disk.
        state.get_slot("rot1").append(
            "permission", "Allow it?", cls=json.dumps({"resolved": "allow"}), broadcast=False
        )
        again = await (
            await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        ).json()
        walked = await _walk_back(client, again)

    assert walked == list(range(_ROWS)), (
        "paging back from the open chat's resume skipped or repeated rows: "
        f"{walked[:3]}..{walked[-3:]} ({len(walked)} rows)"
    )


@pytest.mark.asyncio
async def test_archived_rows_still_at_the_live_head_are_not_counted_twice(tmp_path, monkeypatch):
    state = await _chat(tmp_path, monkeypatch)
    log = state.conversation_log
    # A rotation interrupted after it wrote its segment and before it rewrote
    # the live file leaves the segment's rows at the head of the live file too.
    newest = history_archive_text.rotated_segment_paths(log._dir, _KEY)[-1]
    archived_rows = newest.read_text(encoding="utf-8").splitlines(keepends=True)[1:]
    live = log._path(_KEY)
    meta, *rows = live.read_text(encoding="utf-8").splitlines(keepends=True)
    live.write_text(meta + "".join(archived_rows + rows), encoding="utf-8")
    assert archived_prefix.count(log, _KEY) is None, "fixture: the count must be unknown"
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        first = await resp.json()
        walked = await _walk_back(client, first)

    assert walked == list(range(_ROWS)), (
        "paging back from the resume page skipped or repeated rows: "
        f"{walked[:3]}..{walked[-3:]} ({len(walked)} rows)"
    )


@pytest.mark.asyncio
async def test_rotated_chat_whose_live_file_fits_one_page_still_offers_the_archive(
    tmp_path, monkeypatch
):
    state = await _chat(tmp_path, monkeypatch, stop_at_rotation=True)
    log = state.conversation_log
    live = await asyncio.to_thread(log.read_messages_chained, _KEY)
    total = len(live) + len(log.read_rotated_messages_chained(_KEY))
    assert 0 < len(live) <= _RESUME_PAGE, "fixture: the live file must fit one resume page"
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        first = await resp.json()
        walked = await _walk_back(client, first)

    assert first["has_more"] is True, "the archived rows were not offered"
    assert walked == list(range(total))


@pytest.mark.asyncio
async def test_a_chat_that_never_rotated_keeps_its_cursor(tmp_path, monkeypatch):
    rows = _RESUME_PAGE + 100
    state = await _chat(tmp_path, monkeypatch, rows=rows, max_bytes=10 * 1024 * 1024)
    assert not state.conversation_log.read_rotated_messages_chained(_KEY)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        first = await resp.json()
        walked = await _walk_back(client, first)

    assert (first["next_before"], first["total"], first["has_more"]) == (
        rows - _RESUME_PAGE,
        rows,
        True,
    )
    assert walked == list(range(rows))


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", ["after", "before"])
@pytest.mark.parametrize("older_rows", [3, 0])
async def test_a_chain_whose_later_member_rotated_pages_back_through_its_archive(
    tmp_path, monkeypatch, older_rows, opened
):
    """However many live rows the older file has, none included, and whether the tab
    was opened before that rotation or after it."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    log = state.conversation_log
    # Only ``dashboard:chat-*`` transcripts join a tab chain.
    tab, older, later = "tabrot0001", "dashboard:chat-1-100", "dashboard:chat-2-200"
    head = {"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00", "tab_id": tab}
    log._path(older).write_text(json.dumps(head) + "\n", encoding="utf-8")
    for i in range(older_rows):
        log.append(older, "user", f"older-{i}", tab_id=tab)
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", _RESUME_PAGE)
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 10**9)

    def rotate() -> None:
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 60_000)
        with log._lock:
            log._maybe_rotate(log._path(later), later)

    for i in range(_ROWS):
        role = "user" if i % 2 == 0 else "assistant"
        log.append(later, role, f"row-{i:04d} " + "x" * 150, tab_id=tab)
    await asyncio.to_thread(
        log.update_metadata, later, {"closed": True, "closed_at": 1.0, "title": "Rotated"}
    )
    assert log.chained_keys(later) == [older, later]

    async def resume(client: TestClient) -> dict:
        resp = await client.post(
            "/api/chat/slots/chat-2-200/resume", json={"key": later, "title": "chain"}
        )
        assert resp.status == 200
        return await resp.json()

    if opened == "after":
        rotate()
    async with TestClient(TestServer(_make_app(state))) as client:
        first = await resume(client)
        if opened == "before":
            rotate()
            first = await resume(client)
        assert log.chain_mid_rotation(later), "fixture: the later member must rotate"
        corpus = await asyncio.to_thread(log.read_messages_chained_full, later)
        assert len(corpus) == older_rows + _ROWS
        before = first["next_before"]
        assert before == len(corpus) - _RESUME_PAGE
        if opened == "after":
            assert first["total"] == len(corpus)
        resp = await client.get(f"/api/chat/slots/chat-2-200?limit=50&before={before}")
        older_page = (await resp.json())["messages"]

    # The rows just above the page are the newer file's archived ones.
    assert [m["content"] for m in older_page] == [
        m["content"] for m in corpus[before - 50 : before]
    ]


@pytest.mark.asyncio
async def test_a_first_rotation_while_a_resume_loads_counts_no_row_twice(tmp_path, monkeypatch):
    """The window was loaded before the rotation, so its own count has the moved rows."""
    state = await _chat(tmp_path, monkeypatch, max_bytes=10**9)
    log, real = state.conversation_log, archived_prefix.live_offset

    async def rotates_first(*args, **kwargs):
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 60_000)
        with log._lock:
            log._maybe_rotate(log._path(_KEY), _KEY)
        assert archived_prefix.count(log, _KEY), "fixture must rotate"
        return await real(*args, **kwargs)

    monkeypatch.setattr(archived_prefix, "live_offset", rotates_first)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        first = await resp.json()
        walked = await _walk_back(client, first)

    assert (first["next_before"], first["total"]) == (_ROWS - _RESUME_PAGE, _ROWS)
    assert walked == list(range(_ROWS))


@pytest.mark.asyncio
async def test_an_unreadable_archive_answers_the_live_window_cursor(tmp_path, monkeypatch):
    state = await _chat(tmp_path, monkeypatch)
    live = len(await asyncio.to_thread(state.conversation_log.read_messages_chained, _KEY))

    def unlistable(conv_log, key):
        raise OSError("archive unlistable")

    monkeypatch.setattr(archived_prefix, "count", unlistable)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/rot1/resume", json={"key": _KEY, "title": "rot1"})
        assert resp.status == 200
        first = await resp.json()

    assert (first["next_before"], first["total"], first["has_more"]) == (
        live - _RESUME_PAGE,
        live,
        True,
    ), "a failed archive count must leave the live-window cursor as it was"
