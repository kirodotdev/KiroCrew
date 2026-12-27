"""The newest page of a chat whose transcript has rotated is read from the live file.

A size rotation moves a transcript's oldest rows into ``sessions/archive/``. The
paging corpus puts them before the live rows, so a page read needs to know how
many there are, and nothing else about them while the page lies in the live
rows. Each rotation stores that count once its live rewrite has landed; a read
that finds a segment without one takes the full, archive-reading path, which
stores the counts once it has found no row in two files.

Every test compares the response with the corpus ``read_messages_chained_full``
returns, read through a second ``ConversationLog`` so the handler's own log
starts as cold as it is after a restart.
"""

from __future__ import annotations

import asyncio
import builtins
import io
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
from kiro_crew.history_files import _archive_lines

SLOT = "bot"
KEY = f"dashboard:{SLOT}"
LIMIT = 10
#: The Bot page's read, and the plain page read without its extras.
BOT_PAGE = f"?limit={LIMIT}&cursor=1&page_bytes=1&prompt_above=1"
PLAIN_PAGE = f"?limit={LIMIT}"


@pytest.fixture()
def rotating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Transcripts under *tmp_path* rotate at about 125 rows and keep 30."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 20_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 30)
    return tmp_path


def _append(log: ConversationLog, start: int, stop: int, key: str = KEY, **kwargs: Any) -> None:
    for i in range(start, stop):
        role = "user" if i % 2 == 0 else "assistant"
        log.append(key, role, f"row {i:04d} " + "x" * 60, mid=f"mid-{key}-{i}", **kwargs)


def _segments(root: Path, key: str = KEY) -> list[Path]:
    return sorted((root / "archive").glob(f"{key.replace(':', '_')}__*.jsonl"))


def _resident_slot(state: Any, name: str = SLOT) -> Any:
    """A slot whose window is the live file's rows, as a restore leaves it."""
    slot = state.get_or_create_slot(name)
    for row in state.conversation_log.read_messages_chained(f"dashboard:{name}"):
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


def _corpus(root: Path, key: str = KEY) -> list[str]:
    """The paging corpus's contents, read by a log that shares no cache with the handler."""
    return [m["content"] for m in ConversationLog(base_dir=root).read_messages_chained_full(key)]


def _recorded_rows(root: Path) -> int | None:
    """The archived-row count the chat's record vouches for, ``None`` when it does not."""
    return history_archive_text.rotated_row_count(root, KEY, root / "dashboard_bot.jsonl")


def _record(root: Path) -> Path:
    return root / "archive" / ".rotated" / "dashboard_bot.json"


def _archive_opens(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every archive segment a read opens from here on.

    A newest page starts a timer that indexes the newest segment for "load
    earlier", off the read. On a loaded runner it fires before the assertion, or
    during a later test, so what that thread opens is left out.
    """
    opened: list[str] = []
    real_open = builtins.open

    def spy(file: Any, *args: Any, **kwargs: Any) -> Any:
        if (
            isinstance(file, (str, os.PathLike))
            and Path(file).parent.name == "archive"
            and threading.current_thread().name != "archive-offsets"
        ):
            opened.append(Path(file).name)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    return opened


def _full_reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every call of the full, archive-reading reader."""
    calls: list[str] = []
    real = state.conversation_log.read_messages_chained_full

    def recording(key: str) -> list[dict]:
        calls.append(key)
        return real(key)

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_full", recording)
    return calls


async def _get(state: Any, query: str, name: str = SLOT) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{name}{query}")
        assert resp.status == 200, await resp.text()
        return await resp.json()


def _assert_newest_page(data: dict, corpus: list[str], limit: int = LIMIT) -> None:
    """*data* is the newest *limit* rows of *corpus*, with the full read's row numbers."""
    assert [m["content"] for m in data["messages"]] == corpus[-limit:]
    assert data["total"] == len(corpus)
    assert data["next_before"] == len(corpus) - limit
    assert data["has_more"] is True


async def _assert_same_as_full_reader(
    state: Any, query: str, monkeypatch: pytest.MonkeyPatch
) -> dict:
    """The response to *query* equals the one the full reader gives for it."""
    data = await _get(state, query)
    with monkeypatch.context() as forced:
        forced.setattr("kiro_crew.dashboard.archived_prefix.count", lambda *_a: None)
        full = await _get(state, query)
    assert data == full
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("rows,query", [(150, BOT_PAGE), (240, PLAIN_PAGE), (600, BOT_PAGE)])
async def test_newest_page_of_a_rotated_chat_opens_no_archive_file(
    rotating: Path, monkeypatch: pytest.MonkeyPatch, rows: int, query: str
) -> None:
    """One, two and many archive files: the page and its row numbers equal the full read's."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, rows)
    segments = _segments(rotating)
    assert len(segments) >= {150: 1, 240: 2, 600: 4}[rows]
    corpus = _corpus(rotating)
    assert len(corpus) == rows
    _resident_slot(state)

    opened = _archive_opens(monkeypatch)
    data = await _get(state, query)

    assert opened == []
    _assert_newest_page(data, corpus)
    if query == BOT_PAGE:
        assert data["cursor"]["from"] == rows - LIMIT
        assert data["prompt_above"]["index"] < rows - LIMIT

    # "Load earlier" walks from there down through the archived rows.
    seen = [m["content"] for m in data["messages"]]
    while data["has_more"]:
        data = await _get(state, f"?limit=50&before={data['next_before']}")
        assert data["total"] == rows
        seen = [m["content"] for m in data["messages"]] + seen
    assert seen == corpus


@pytest.mark.asyncio
async def test_a_restored_row_reads_its_page_without_loading_its_window(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first open after a restart: no window in memory, none loaded, no archive read."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    corpus = _corpus(rotating)
    slot = state.get_or_create_slot(SLOT)
    loads: list[Any] = []

    class _PendingWindow:
        def read(self, _slot: Any) -> tuple[list[dict], list[set[str]]]:
            loads.append("read")
            return [], []

        def __call__(self, _slot: Any, messages: Any = None, claims: Any = None) -> None:
            loads.append("load")

    slot._lazy_window = _PendingWindow()
    assert slot.window_pending

    opened = _archive_opens(monkeypatch)
    data = await _get(state, BOT_PAGE)

    assert opened == [] and loads == []
    _assert_newest_page(data, corpus)
    assert data["prompt_above"]["index"] == 240 - LIMIT - 2


@pytest.mark.asyncio
async def test_a_refresh_with_a_cursor_reads_the_same_as_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    _resident_slot(state)
    cursor = (await _get(state, BOT_PAGE))["cursor"]
    echo = f"&from={cursor['from']}&since={cursor['since']}&digest={cursor['digest']}"

    data = await _assert_same_as_full_reader(state, BOT_PAGE + echo, monkeypatch)

    assert data["delta"] == {"from": cursor["from"], "since": cursor["since"]}


@pytest.mark.asyncio
async def test_rows_not_saved_yet_follow_the_live_rows(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    slot = _resident_slot(state)
    slot.append("user", "a question not saved yet", broadcast=False)
    slot.append("assistant", "an answer not saved yet", broadcast=False)
    slot.drain()
    corpus = _corpus(rotating) + ["a question not saved yet", "an answer not saved yet"]

    opened = _archive_opens(monkeypatch)
    data = await _get(state, PLAIN_PAGE)

    assert opened == []
    _assert_newest_page(data, corpus)
    await _assert_same_as_full_reader(state, BOT_PAGE, monkeypatch)


@pytest.mark.asyncio
async def test_a_page_longer_than_the_live_file_is_filled_from_the_archive(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after a rotation the live file holds fewer rows than a page."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    assert len(state.conversation_log.read_messages_chained(KEY)) < 200
    _resident_slot(state)

    _assert_newest_page(await _get(state, "?limit=200"), _corpus(rotating), limit=200)


@pytest.mark.asyncio
async def test_a_rotation_cut_off_half_way_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows in both files: the archive write landed, the live rewrite did not."""
    state = _make_state(rotating)
    log = state.conversation_log
    await asyncio.to_thread(_append, log, 0, 240)
    path = log._path(KEY)
    head = path.read_text(encoding="utf-8").splitlines(keepends=True)[1:21]
    _archive_lines(path.stem, head, reason="rotate", base=rotating)
    assert _recorded_rows(rotating) is None
    _resident_slot(state)
    full_reads = _full_reads(state, monkeypatch)

    data = await _get(state, BOT_PAGE)

    assert full_reads
    corpus = _corpus(rotating)
    assert len(corpus) == 240  # the twenty rows are served once
    _assert_newest_page(data, corpus)
    # The read that found the overlap stored no count for the unfinished segment.
    assert _recorded_rows(rotating) is None

    # The next append rotates again. It leaves out the twenty rows the cut-off
    # segment already holds, so no row is archived twice and the record, which a
    # later read then trusts, counts every archived row once.
    await asyncio.to_thread(_append, log, 240, 400)
    state = _make_state(rotating)
    _resident_slot(state)
    corpus = _corpus(rotating)
    assert len(corpus) == 400
    _assert_newest_page(await _get(state, BOT_PAGE), corpus)
    assert _recorded_rows(rotating) == len(corpus) - len(log.read_messages(KEY))


@pytest.mark.asyncio
async def test_a_later_chain_member_that_rotated_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its archived rows sit between rows of the live chain, not before them."""
    state = _make_state(rotating)
    log = state.conversation_log
    older, name = "dashboard:chat-1-100", "chat-2-200"
    key = f"dashboard:{name}"
    _append(log, 0, 6, key=older, tab_id="tabchain0001")
    await asyncio.to_thread(_append, log, 6, 246, key=key, tab_id="tabchain0001")
    assert log.chained_keys(key) == [older, key]
    assert _segments(rotating, key) and not _segments(rotating, older)
    from kiro_crew.dashboard import archived_prefix

    assert archived_prefix.count(log, key) is None
    _resident_slot(state, name)
    full_reads = _full_reads(state, monkeypatch)

    data = await _get(state, BOT_PAGE, name)

    assert full_reads
    _assert_newest_page(data, _corpus(rotating, key))


@pytest.mark.asyncio
async def test_a_first_chain_member_that_rotated_is_a_counted_prefix(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the oldest member rotated: its archived rows come before every live row."""
    state = _make_state(rotating)
    log = state.conversation_log
    older, name = "dashboard:chat-1-100", "chat-2-200"
    key = f"dashboard:{name}"
    await asyncio.to_thread(_append, log, 0, 240, key=older, tab_id="tabchain0001")
    _append(log, 240, 300, key=key, tab_id="tabchain0001")
    assert _segments(rotating, older) and not _segments(rotating, key)
    corpus = _corpus(rotating, key)
    assert len(corpus) == 300
    _resident_slot(state, name)

    opened = _archive_opens(monkeypatch)
    data = await _get(state, BOT_PAGE, name)

    assert opened == []
    _assert_newest_page(data, corpus)


@pytest.mark.asyncio
async def test_a_rotation_that_lands_during_the_read_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat is written while its page is read: the page must not miss the moved rows."""
    from kiro_crew.dashboard import chat_handlers

    state = _make_state(rotating)
    log = state.conversation_log
    await asyncio.to_thread(_append, log, 0, 240)
    before = len(_segments(rotating))
    _resident_slot(state)
    compose = chat_handlers._bounded_slot_page

    def compose_then_rotate(*args: Any, **kwargs: Any) -> Any:
        page = compose(*args, **kwargs)
        if len(_segments(rotating)) == before:
            _append(log, 240, 340)
        return page

    monkeypatch.setattr(chat_handlers, "_bounded_slot_page", compose_then_rotate)
    full_reads = _full_reads(state, monkeypatch)

    data = await _get(state, PLAIN_PAGE)

    assert len(_segments(rotating)) > before
    assert full_reads
    _assert_newest_page(data, _corpus(rotating))


@pytest.mark.asyncio
async def test_a_window_loaded_before_a_rotation_is_not_served_twice(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot's row count names the file as it was; its rows are in the archive now."""
    state = _make_state(rotating)
    log = state.conversation_log
    _append(log, 0, 90)
    assert not _segments(rotating)
    _resident_slot(state)
    await asyncio.to_thread(_append, log, 90, 240)
    assert _segments(rotating)

    data = await _get(state, PLAIN_PAGE)

    _assert_newest_page(data, _corpus(rotating))


@pytest.mark.asyncio
async def test_a_save_that_puts_archived_rows_back_is_not_counted_twice(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer rotates under a loaded slot; the slot's next save writes its window back."""
    state = _make_state(rotating)
    log = state.conversation_log
    _append(log, 0, 90)
    slot = _resident_slot(state)
    await asyncio.to_thread(_append, log, 90, 130)
    assert _segments(rotating) and _recorded_rows(rotating)
    slot.append("user", "a prompt typed after the rotation", broadcast=False)
    slot.drain()
    await asyncio.to_thread(state.flush_slot_now, slot)
    live = log.read_messages_chained(KEY)
    assert live[0]["content"].startswith("row 0000"), "the save must have restored archived rows"

    # The archived rows are in both files, so the record does not vouch for them.
    assert _recorded_rows(rotating) is None
    corpus = _corpus(rotating)
    assert len(corpus) == len(live)
    _assert_newest_page(await _get(state, BOT_PAGE), corpus)

    # The next rotation archives those rows a second time; the read still dedupes.
    await asyncio.to_thread(_append, log, 130, 260)
    assert len(_segments(rotating)) >= 2
    state = _make_state(rotating)
    _resident_slot(state)
    corpus = _corpus(rotating)
    assert len(corpus) == len(set(corpus)) == 261
    _assert_newest_page(await _get(state, BOT_PAGE), corpus)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [PLAIN_PAGE, BOT_PAGE])
async def test_equal_rows_on_both_sides_of_the_cut_stay_with_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    """Rows without ids: the full read takes the first live row for a copy of the last archived one."""
    rows = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"legacy {i:04d} " + "y" * 60,
            "ts": f"2025-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
        }
        for i in range(200)
    ]
    # One append rotates and keeps thirty rows: the cut falls between these two.
    rows[171] = dict(rows[170])
    head = {"_type": "metadata", "created_at": "2025-01-01T00:00:00+00:00", "last_consolidated": 0}
    (rotating / "dashboard_bot.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in [head, *rows]), encoding="utf-8"
    )
    state = _make_state(rotating)
    await asyncio.to_thread(
        state.conversation_log.append,
        KEY,
        "assistant",
        "the row that rotates " + "z" * 60,
        mid="mid-t",
    )
    assert _segments(rotating)
    assert _recorded_rows(rotating) is None
    _resident_slot(state)

    data = await _assert_same_as_full_reader(state, query, monkeypatch)

    assert data["total"] == 200


def test_deleting_a_chat_removes_its_record(rotating: Path) -> None:
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 240)
    assert _record(rotating).exists()

    assert log.delete_session(KEY)

    assert not _record(rotating).exists()
    assert _recorded_rows(rotating) == 0


@pytest.mark.asyncio
async def test_an_empty_archive_file_counts_no_rows(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A segment a crash left empty holds no row; it does not send every read to the archive."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    (rotating / "archive" / "dashboard_bot__20000101-000000.jsonl").touch()
    corpus = _corpus(rotating)
    _resident_slot(state)

    first = await _get(state, BOT_PAGE)
    opened = _archive_opens(monkeypatch)
    second = await _get(state, BOT_PAGE)

    assert opened == []
    assert first == second
    _assert_newest_page(second, corpus)


@pytest.mark.asyncio
async def test_an_archive_with_no_stored_count_is_counted_once(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive made before the count was stored: one full read, then none."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    corpus = _corpus(rotating)
    _record(rotating).unlink()
    assert _recorded_rows(rotating) is None
    _resident_slot(state)
    opened = _archive_opens(monkeypatch)

    _assert_newest_page(await _get(state, BOT_PAGE), corpus)
    assert opened, "the first read has to count the archive"
    assert _recorded_rows(rotating) == len(corpus) - len(
        state.conversation_log.read_messages_chained(KEY)
    )

    # After a restart nothing is cached in memory; the stored counts answer.
    restarted = _make_state(rotating)
    _resident_slot(restarted)
    del opened[:]
    _assert_newest_page(await _get(restarted, BOT_PAGE), corpus)
    assert opened == []


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing", "stale", "unreadable", "head", "negative"])
async def test_a_record_that_cannot_be_trusted_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 240)
    corpus = _corpus(rotating)
    assert _recorded_rows(rotating) == len(corpus) - len(
        state.conversation_log.read_messages_chained(KEY)
    )
    segment = _segments(rotating)[0].name
    stored = json.loads(_record(rotating).read_text(encoding="utf-8"))
    if damage == "missing":
        del stored["segments"][segment]
    elif damage == "stale":
        # The count was recorded for another file of this name.
        stored["segments"][segment][1] += 1
    elif damage == "head":
        # The live file does not start with the row the record names.
        stored["live_head"] = "mid:some-other-row"
    elif damage == "negative":
        stored["segments"][segment][2] = -5
    _record(rotating).write_text(
        "not json" if damage == "unreadable" else json.dumps(stored), encoding="utf-8"
    )
    assert _recorded_rows(rotating) is None
    _resident_slot(state)
    full_reads = _full_reads(state, monkeypatch)

    data = await _get(state, BOT_PAGE)

    assert full_reads
    _assert_newest_page(data, corpus)


@pytest.mark.asyncio
async def test_a_segment_retention_removed_leaves_the_rest_counted(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    _segments(rotating)[0].unlink()
    corpus = _corpus(rotating)
    assert len(corpus) < 600
    _resident_slot(state)

    opened = _archive_opens(monkeypatch)
    data = await _get(state, BOT_PAGE)

    assert opened == []
    _assert_newest_page(data, corpus)


@pytest.mark.asyncio
async def test_a_chat_with_only_discarded_rows_archived_keeps_the_bounded_page(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``compact`` segment holds rows a rewind dropped: no row of the corpus, read once."""
    state = _make_state(rotating)
    log = state.conversation_log
    _append(log, 0, 40)
    _archive_lines(
        log._path(KEY).stem,
        [json.dumps({"role": "user", "content": "dropped by a rewind"}) + "\n"],
        reason="compact",
        base=rotating,
    )
    _resident_slot(state)
    full_reads = _full_reads(state, monkeypatch)

    first = await _get(state, PLAIN_PAGE)
    opened = _archive_opens(monkeypatch)
    second = await _get(state, PLAIN_PAGE)

    assert full_reads == [] and opened == []
    assert first == second
    assert [m["content"] for m in first["messages"]] == _corpus(rotating)[-LIMIT:]
    assert first["total"] == 40 and first["next_before"] == 30


@pytest.mark.asyncio
async def test_a_prompt_only_the_archive_holds_is_still_found(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan for the prompt above the page goes on into the archived rows."""
    state = _make_state(rotating)
    log = state.conversation_log
    log.append(KEY, "user", "the one typed prompt", mid="mid-prompt")
    for i in range(1, 240):
        await asyncio.to_thread(
            log.append, KEY, "assistant", f"row {i:04d} " + "x" * 60, mid=f"mid-{i}"
        )
    assert all(m["role"] == "assistant" for m in log.read_messages_chained(KEY))
    _resident_slot(state)

    data = await _assert_same_as_full_reader(state, BOT_PAGE, monkeypatch)

    assert data["prompt_above"]["index"] == 0
    assert data["prompt_above"]["message"]["content"] == "the one typed prompt"
