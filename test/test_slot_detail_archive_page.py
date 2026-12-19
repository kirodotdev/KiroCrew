"""A slot-detail page wholly in a chat's archived rows reads only those rows.

Once a Bot's chat rotates, most of its history sits in ``sessions/archive/``.
The full reader parses every archived row and collapses the whole corpus on each
request; for "load earlier" past the live rows,
``archived_prefix.archive_page`` reads the page's rows by byte offset instead
(``history_archive_rows.read_rotated_range``). Every test checks the response
against the full reader's for the same request.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_archive_text
from kiro_crew.history import ConversationLog

SLOT = "bot"
KEY = f"dashboard:{SLOT}"


def _rows_module() -> Any:
    """``kiro_crew.history_archive_rows``, imported per test so a tree without it fails each test."""
    from kiro_crew import history_archive_rows

    return history_archive_rows


@pytest.fixture()
def rotating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Transcripts under *tmp_path* rotate at about 125 rows and keep 30."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 20_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 30)
    return tmp_path  # the suite conftest resets the row-offset memo


def _append(log: ConversationLog, start: int, stop: int, prompts: int = 7) -> None:
    for i in range(start, stop):
        # A prompt every *prompts* rows, so a prompt-above scan has something to find.
        role = "user" if i % prompts == 0 else "assistant"
        log.append(KEY, role, f"row {i:04d} " + "x" * 60, mid=f"mid-{i}")


def _resident_slot(state: Any) -> Any:
    slot = state.get_or_create_slot(SLOT)
    for row in state.conversation_log.read_messages_chained(KEY):
        slot.append(
            row["role"],
            row["content"],
            ts=row["ts"],
            broadcast=False,
            meta=row.get("meta"),
            mint_mid=False,
        )
    slot.drain()
    slot._resumed_count = slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return slot


def _live(root: Path) -> Path:
    return root / "dashboard_bot.jsonl"


def _record(root: Path) -> Path:
    return root / "archive" / ".rotated" / "dashboard_bot.json"


def _archived(root: Path) -> int:
    count = history_archive_text.rotated_row_count(root, KEY, _live(root))
    assert count
    return count


def _full_reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = state.conversation_log.read_messages_chained_full

    def recording(key: str) -> list[dict]:
        calls.append(key)
        return real(key)

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_full", recording)
    return calls


async def _get(state: Any, query: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{SLOT}{query}")
        assert resp.status == 200, await resp.text()
        return await resp.json()


async def _full_reader_answer(state: Any, query: str, monkeypatch: pytest.MonkeyPatch) -> dict:
    with monkeypatch.context() as forced:
        forced.setattr("kiro_crew.dashboard.archived_prefix.count", lambda *_a: None)
        return await _get(state, query)


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [False, True])
async def test_a_deep_page_reads_no_full_corpus(
    rotating: Path, monkeypatch: pytest.MonkeyPatch, prompt: bool
) -> None:
    """Pages across segment boundaries, at the first row and at the last archived row."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    assert len(list((rotating / "archive").glob("dashboard_bot__*.jsonl"))) >= 4
    archived = _archived(rotating)
    _resident_slot(state)
    extra = "&page_bytes=1&prompt_above=1" if prompt else ""

    full_reads = _full_reads(state, monkeypatch)
    for before in (1, 7, 40, 125, 126, 250, archived - 1, archived):
        query = f"?limit=20&before={before}{extra}"
        full_reads.clear()
        data = await _get(state, query)
        assert full_reads == [], before
        assert data == await _full_reader_answer(state, query, monkeypatch), before
        assert data["total"] == 600
        if prompt and before > 20:
            assert data["prompt_above"] is not None


@pytest.mark.asyncio
async def test_a_prompt_many_chunks_up_is_found(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan reads up chunk by chunk until it meets the prompt, as the full reader finds it."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600, 1000)
    archived = _archived(rotating)
    assert archived > 2 * 200 + 20
    _resident_slot(state)
    query = f"?limit=20&before={archived}&page_bytes=1&prompt_above=1"
    full_reads = _full_reads(state, monkeypatch)
    data = await _get(state, query)
    assert full_reads == []
    assert data["prompt_above"]["index"] == 0
    assert data == await _full_reader_answer(state, query, monkeypatch)


@pytest.mark.asyncio
async def test_a_page_reaching_the_live_rows_keeps_its_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that ends past the archived rows is not an archive page."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    archived = _archived(rotating)
    _resident_slot(state)
    query = f"?limit=20&before={archived + 5}"
    assert await _get(state, query) == await _full_reader_answer(state, query, monkeypatch)


@pytest.mark.asyncio
async def test_a_deep_page_beside_one_live_row_reads_no_full_corpus(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A last row over the budget is the whole live file; a deep page still reads its rows."""
    state = _make_state(rotating)
    log = state.conversation_log
    await asyncio.to_thread(_append, log, 0, 100)
    await asyncio.to_thread(log.append, KEY, "assistant", "row 0100 " + "x" * 30_000, mid="m-100")
    assert len(log._read_messages(KEY)) == 1
    _resident_slot(state)
    query = "?limit=20&before=60"
    want = await _full_reader_answer(state, query, monkeypatch)
    full_reads = _full_reads(state, monkeypatch)
    assert await _get(state, query) == want
    assert full_reads == []
    assert want["total"] == 101


def test_a_range_equals_the_full_archive_read(rotating: Path) -> None:
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    every = log.read_rotated_messages(KEY)
    assert len(every) == _archived(rotating)
    for start, end in [
        (0, 1),
        (0, len(every)),
        (100, 140),
        (120, 260),
        (len(every) - 3, len(every)),
    ]:
        assert _rows_module().read_rotated_range(rotating, _live(rotating), start, end) == (
            every[start:end]
        )
    # A range past the archived rows ends with them, as a slice does.
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, len(every) + 1) == every


@pytest.mark.parametrize("damage", ["count", "missing"])
def test_a_record_that_disagrees_answers_none(rotating: Path, damage: str) -> None:
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    stored = json.loads(_record(rotating).read_text(encoding="utf-8"))
    name = sorted(stored["segments"])[1]
    if damage == "count":
        stored["segments"][name][2] += 1
    else:
        del stored["segments"][name]
    _record(rotating).write_text(json.dumps(stored), encoding="utf-8")
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, 300) is None


@pytest.mark.parametrize(
    "written, stands_for",
    [(b'{"role"', b'x"role"'), (b'"content"', b'"_type"  ')],
    ids=["not-json", "control-record"],
)
def test_a_row_that_does_not_read_back_answers_none(
    rotating: Path, written: bytes, stands_for: bytes
) -> None:
    """A row changed under an unchanged size and time stamp is not served."""
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    segment = history_archive_text.rotated_segment_paths(rotating, KEY)[0]
    stat = segment.stat()
    header, first, rest = segment.read_bytes().split(b"\n", 2)
    assert written in first
    segment.write_bytes(b"\n".join([header, first.replace(written, stands_for, 1), rest]))
    os.utime(segment, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert segment.stat().st_size == stat.st_size
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, 5) is None
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 5, 10) is not None


def test_a_segments_index_holds_only_its_message_rows(tmp_path: Path) -> None:
    """Blank lines and control records are passed over, as the full reader passes them."""
    rows = [b'{"role": "user"}', b' {"role": "assistant"}', b'{"role": "user", "content": "last"}']
    segment = tmp_path / "seg.jsonl"
    segment.write_bytes(
        b"\n".join(
            [b'{"reason": "rotate"}', rows[0], b"", b"  ", b'{"_type": "note"}', rows[1], rows[2]]
        )
    )
    starts, ends = _rows_module()._row_offsets(segment)
    data = segment.read_bytes()
    assert [data[start:end] for start, end in zip(starts, ends)] == rows


@pytest.mark.parametrize(
    "data",
    [None, b"", b"{broken\n", b'{"reason": "compact"}\n', b'{"reason": "rotate"}\n{"_type" oops\n'],
    ids=["missing", "empty", "broken-header", "other-reason", "broken-control-record"],
)
def test_a_segment_that_is_not_a_readable_rotation_has_no_index(
    tmp_path: Path, data: bytes | None
) -> None:
    segment = tmp_path / "seg.jsonl"
    if data is not None:
        segment.write_bytes(data)
    assert _rows_module()._row_offsets(segment) is None


@pytest.mark.asyncio
async def test_a_segment_that_does_not_index_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    _resident_slot(state)
    monkeypatch.setattr(_rows_module(), "_row_offsets", lambda _path: None)
    full_reads = _full_reads(state, monkeypatch)
    data = await _get(state, "?limit=20&before=50")
    assert full_reads
    assert [m["content"][:8] for m in data["messages"]] == [f"row {i:04d}" for i in range(30, 50)]


def test_a_large_segment_is_digested_off_the_rotation(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digests land after the rotation returns; until then a rotation reads the segment."""
    inline_rows = history_archive_text._REMEMBER_INLINE_ROWS
    monkeypatch.setattr(history_archive_text, "_REMEMBER_INLINE_ROWS", 0)
    history_archive_text._digest_memo.clear()
    gate = threading.Event()
    entered = threading.Event()
    started: list[threading.Thread] = []
    real_digest = history_archive_text._digest_lines

    def held(lines: Any, **kwargs: Any) -> Any:
        started.append(threading.current_thread())
        entered.set()
        if not gate.wait(10):
            raise AssertionError("the test never released the digest")
        return real_digest(lines, **kwargs)

    monkeypatch.setattr(history_archive_text, "_digest_lines", held)
    log = ConversationLog(base_dir=rotating)
    try:
        _append(log, 0, 130)
        assert _archived(rotating) > 0
        assert entered.wait(10), "the background digest never started"
        assert started[0] is not threading.main_thread()
        assert len(history_archive_text._digest_memo) == 0
    finally:
        # Released and joined even when an assertion above fails, so no worker
        # fills the process-wide memos after the fixture resets them.
        gate.set()
        for worker in started:
            worker.join(10)
    assert not any(worker.is_alive() for worker in started)
    assert len(history_archive_text._digest_memo) == 1
    # The same thread indexed the segment's rows for "load earlier".
    (segment,) = (rotating / "archive").glob("dashboard_bot__*.jsonl")
    assert _rows_module()._offsets_memo.get(history_archive_text._segment_key(segment))
    # The rest digests inline, so no worker outlives the test.
    monkeypatch.setattr(history_archive_text, "_digest_lines", real_digest)
    monkeypatch.setattr(history_archive_text, "_REMEMBER_INLINE_ROWS", inline_rows)
    _append(log, 130, 600)
    rows = log.read_messages_chained_full(KEY)
    assert [r["content"][:8] for r in rows] == [f"row {i:04d}" for i in range(600)]
