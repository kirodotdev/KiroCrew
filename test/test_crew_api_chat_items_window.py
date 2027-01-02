"""``GET /v1/crew/chats/{chat_id}/items`` on a long chat: a page from its newest rows.

The newest page, and a page after a cursor near the newest end, are read from the
chat's newest rows alone (the dashboard's own bounded page), never from the whole
transcript, and they are the pages the whole read gives, byte for byte. A page the
newest rows cannot give (the oldest page, a cursor deep in the history) is read from
the whole transcript, as before. A restricted line is refused before any row is read.

Runs on a real dashboard state and conversation log (``chat_test_helpers``) holding
many finished turns, each a question, a tool call over two rows and a reply.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_chat_items as items_tests
from chat_test_helpers import _make_state
from test_crew_api_chats import _row
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_chat_items as items_mod

OWNER = items_tests.OWNER
#: One listable chat on slot doubles, as ``test_crew_api_chat_items`` builds it.
world = items_tests.world
#: Turns in the long chat: 4 rows each, so the newest window (400 rows) is a slice.
TURNS = 300


def _turn(state: Any, slot: Any, n: int) -> None:
    """One finished turn, written to the window and to the log with the same ids."""
    rows = [
        ("user", f"question {n}", {}),
        ("tool", "Tool: run", {"tool_call_id": f"call-{n}", "kind": "execute", "input": f"ls {n}"}),
        (
            "tool",
            "Tool: run",
            {"tool_call_id": f"call-{n}", "kind": "execute", "input": f"ls {n}", "output": "ok"},
        ),
        ("assistant", f"answer {n}", {}),
    ]
    for role, content, meta in rows:
        row = slot.append(role, content, meta=dict(meta))
        state.conversation_log.append(
            "dashboard:c1", role, content, mid=row["meta"]["mid"], extra_meta=dict(meta)
        )


@pytest.fixture
def long_chat(tmp_path, monkeypatch, world) -> SimpleNamespace:
    """``world`` with its chat ``c1`` on a real state and log holding :data:`TURNS` turns."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    slot = state.get_or_create_slot("c1")
    for n in range(TURNS):
        _turn(state, slot, n)
    slot.drain()
    world.rows[:] = [_row("c1", 1)]
    world.state = state
    full = state.conversation_log.derive_messages_chained_full_with_keys
    world.full_reads = []

    def counted(key: str) -> Any:
        world.full_reads.append(key)
        return full(key)

    monkeypatch.setattr(state.conversation_log, "derive_messages_chained_full_with_keys", counted)
    return world


async def _get(world, query: str) -> Any:
    status, body = await items_tests._read(world, world.chat, query)
    assert status == 200, body
    return body


async def _whole(world, query: str, monkeypatch) -> Any:
    """The page the whole read gives for *query*."""

    async def _none(*_args: Any, **_kw: Any) -> None:
        return None

    with monkeypatch.context() as m:
        m.setattr(items_mod, "_window_items", _none)
        return await _get(world, query)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "limit=100", "order=desc&limit=7"])
async def test_the_newest_page_reads_no_whole_transcript_and_matches_it(
    long_chat, monkeypatch, query
) -> None:
    got = await _get(long_chat, query)
    assert long_chat.full_reads == []
    assert got["has_more"] is True
    assert json.dumps(got) == json.dumps(await _whole(long_chat, query, monkeypatch))


@pytest.mark.asyncio
async def test_a_rewind_during_the_bounded_read_falls_back_to_the_whole_read(
    long_chat, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    state = long_chat.state
    slot = state._slots["c1"]
    log = state.conversation_log
    kept = slot.messages[:-4]

    async def rewind_before_read(func, *args, **kwargs):
        if func == log.derive_within_chain:
            # Persist and install the truncated window after the reader captured the old one.
            assert await asyncio.to_thread(_save_slot_to_history, state, slot, kept)
            slot.messages = kept
        return await asyncio.to_thread(func, *args, **kwargs)

    monkeypatch.setattr(items_mod, "asyncio", SimpleNamespace(to_thread=rewind_before_read))
    query = "limit=5"
    got = await _get(long_chat, query)
    assert got["data"][0]["content"][0]["text"] == f"answer {TURNS - 2}"
    assert long_chat.full_reads == ["dashboard:c1"]
    assert got == await _whole(long_chat, query, monkeypatch)


@pytest.mark.asyncio
async def test_a_stream_chunk_during_the_bounded_read_keeps_the_bounded_page(
    long_chat, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream

    state = long_chat.state
    slot = state._slots["c1"]
    prompt = slot.append("user", "next question")
    monkeypatch.setattr(slot, "task", asyncio.current_task())
    crew_api_chat_stream.open_turn(state, slot, TURNS + 1, prompt["meta"]["mid"])
    slot.append("assistant", "first segment of the running reply")
    slot.append("chunk", "streamed text", "chunk").update(seq=1, gen=1)
    query = "limit=5"
    expected = await _whole(long_chat, query, monkeypatch)
    assert [item["content"][0]["text"] for item in expected["data"][:2]] == [
        "next question",
        f"answer {TURNS - 1}",
    ]
    long_chat.full_reads.clear()

    async def append_chunk_after_read(func, *args, **kwargs):
        result = await asyncio.to_thread(func, *args, **kwargs)
        if func == state.conversation_log.derive_within_chain:
            slot.append("chunk", " more text", "chunk").update(seq=2, gen=1)
        return result

    monkeypatch.setattr(items_mod, "asyncio", SimpleNamespace(to_thread=append_chunk_after_read))
    assert await _get(long_chat, query) == expected
    assert long_chat.full_reads == []


@pytest.mark.asyncio
async def test_a_page_after_a_cursor_near_the_newest_end_matches_the_whole_read(
    long_chat, monkeypatch
) -> None:
    # One window, smaller than the chat, so no window is the whole chat.
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", (400,))
    first = await _get(long_chat, "limit=20")
    older = await _get(long_chat, f"limit=20&after={first['last_id']}")
    assert long_chat.full_reads == []
    # Oldest first, a cursor is placed by the whole read: an older item may share its id.
    newer = await _get(long_chat, f"order=asc&after={first['data'][5]['id']}")
    assert long_chat.full_reads == ["dashboard:c1"]
    assert older["data"][0]["id"] != first["last_id"]
    assert json.dumps(older) == json.dumps(
        await _whole(long_chat, f"limit=20&after={first['last_id']}", monkeypatch)
    )
    assert json.dumps(newer) == json.dumps(
        await _whole(long_chat, f"order=asc&after={first['data'][5]['id']}", monkeypatch)
    )
    # A tool call comes whole: its arguments and output from both of its rows.
    calls = [i for i in older["data"] if i["type"] == "mcp_call"]
    assert calls and all(c["output"] == "ok" for c in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["order=asc", "order=asc&limit=100"])
async def test_the_oldest_page_is_read_from_the_whole_transcript(
    long_chat, monkeypatch, query
) -> None:
    # One window, smaller than the chat: the oldest page is not in it.
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", (400,))
    got = await _get(long_chat, query)
    assert long_chat.full_reads == ["dashboard:c1"]
    assert got["data"][0]["content"][0]["text"] == "question 0"
    assert json.dumps(got) == json.dumps(await _whole(long_chat, query, monkeypatch))


@pytest.mark.asyncio
async def test_a_cursor_deep_in_the_history_is_read_from_the_whole_transcript(
    long_chat, monkeypatch
) -> None:
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", (400,))
    oldest = await _get(long_chat, "order=asc&limit=10")
    long_chat.full_reads.clear()
    query = f"limit=10&after={oldest['data'][-1]['id']}"
    got = await _get(long_chat, query)
    assert long_chat.full_reads == ["dashboard:c1"]
    # The nine items older than the tenth oldest.
    assert len(got["data"]) == 9 and got["has_more"] is False
    assert json.dumps(got) == json.dumps(await _whole(long_chat, query, monkeypatch))


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["order=asc&limit=5", "order=asc&after=msg_x"])
async def test_an_oldest_first_page_goes_straight_to_the_whole_read(
    long_chat, monkeypatch, query
) -> None:
    windows: list[int] = []
    real = items_mod._newest_rows

    async def counted(state: Any, slot: Any, want: int, **kw: Any) -> Any:
        windows.append(want)
        return await real(state, slot, want, **kw)

    monkeypatch.setattr(items_mod, "_newest_rows", counted)
    await items_tests._read(long_chat, long_chat.chat, query)
    assert windows == []
    assert long_chat.full_reads == ["dashboard:c1"]


@pytest.mark.asyncio
async def test_a_page_that_needs_a_wider_cut_reads_the_rows_once(long_chat, monkeypatch) -> None:
    windows: list[int] = []
    real = items_mod._newest_rows

    async def counted(state: Any, slot: Any, want: int, **kw: Any) -> Any:
        windows.append(want)
        return await real(state, slot, want, **kw)

    monkeypatch.setattr(items_mod, "_newest_rows", counted)
    # 100 items need more than the 400-row cut's turns only when the page is large:
    # limit=100 with a cursor 250 items back needs the 1,600-row cut.
    first = await _get(long_chat, "limit=100")
    second = await _get(long_chat, f"limit=100&after={first['last_id']}")
    third = await _get(long_chat, f"limit=100&after={second['last_id']}")
    assert windows == [items_mod._WINDOW_ROWS[-1]] * 3
    assert long_chat.full_reads == []
    query = f"limit=100&after={second['last_id']}"
    assert json.dumps(third) == json.dumps(await _whole(long_chat, query, monkeypatch))


@pytest.mark.asyncio
async def test_a_short_chat_is_read_whole_from_its_newest_rows(
    world, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    slot = state.get_or_create_slot("c1")
    for n in range(3):
        _turn(state, slot, n)
    slot.drain()
    world.rows[:] = [_row("c1", 1)]
    world.state = state
    got = await _get(world, "order=asc")
    assert [i["content"][0]["text"] for i in got["data"] if i["type"] == "message"] == [
        "question 0",
        "answer 0",
        "question 1",
        "answer 1",
        "question 2",
        "answer 2",
    ]
    assert got["has_more"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("raised", "status"), [("withheld", 404), ("busy", 409)])
async def test_a_line_the_derivation_seam_refuses_reads_no_row(
    long_chat, monkeypatch, raised, status
) -> None:
    from kiro_crew.history import TranscriptBusy, TranscriptWithheld

    error = TranscriptBusy("locked") if raised == "busy" else TranscriptWithheld("restricted")
    log = long_chat.state.conversation_log

    def refuse(key: str) -> None:
        raise error

    pages: list[Any] = []
    real_page = log.read_messages_chained_page
    monkeypatch.setattr(log, "_withhold_if_restricted", refuse)
    monkeypatch.setattr(
        log, "read_messages_chained_page", lambda *a, **kw: pages.append(a) or real_page(*a, **kw)
    )
    got, body = await items_tests._read(long_chat, long_chat.chat, "")
    assert got == status
    assert pages == []
    assert "question" not in json.dumps(body)


@pytest.mark.asyncio
async def test_archived_rows_are_counted_inside_the_chain_fence(long_chat, monkeypatch) -> None:
    from kiro_crew.dashboard import archived_prefix

    log = long_chat.state.conversation_log
    held: list[bool] = []
    real_hold = log.derive_within_chain

    def hold(key: str, read: Any) -> Any:
        held.append(True)
        return real_hold(key, read)

    def count(conv_log: Any, key: str) -> int:
        # Counted while the fence is held; a chat whose archive holds rows is read whole.
        assert held, "the archived rows were counted outside the chain fence"
        return 3

    monkeypatch.setattr(log, "derive_within_chain", hold)
    monkeypatch.setattr(archived_prefix, "count", count)
    got = await _get(long_chat, "limit=5")
    assert held and long_chat.full_reads == ["dashboard:c1"]
    assert got["data"][0]["content"][0]["text"] == f"answer {TURNS - 1}"


@pytest.mark.asyncio
async def test_a_chain_that_grows_past_the_fence_is_refused(long_chat, monkeypatch) -> None:
    log = long_chat.state.conversation_log
    real = log.chained_keys
    calls: list[str] = []

    def grown(key: str) -> list[str]:
        calls.append(key)
        # The fence resolves the chain twice; the page reader sees a new member after.
        return real(key) if len(calls) <= 2 else ["dashboard:other", key]

    monkeypatch.setattr(log, "chained_keys", grown)
    got, body = await items_tests._read(long_chat, long_chat.chat, "")
    assert got == 409 and body["error"]["code"] == "chat_busy"
    assert "question" not in json.dumps(body)
