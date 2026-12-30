"""When a slow tool's result is written, and that every read finds it wherever a page ends.

``test_late_results_random_saves`` mixes everything. These are the single cases that matter
to a person: a result with no row to go on, a stop, a disk that fails, a crash, an edit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_late_results_random_saves import KEY, NAME, WINDOW, _Chat, _plain

from kiro_crew import history as history_module
from kiro_crew import history_late_results, history_state_places
from kiro_crew.dashboard import chat_persistence, late_results
from kiro_crew.dashboard.chat_persistence import save_all_slots_to_history
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_rows import read_rotated_range


@pytest.fixture
def chat(tmp_path, monkeypatch) -> _Chat:
    """A chat whose turn runs, with one tool row on disk and its call still open."""
    chat = _Chat(tmp_path, monkeypatch, 0)
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 10**8)
    chat.say()
    chat.call()
    chat.flush()
    chat.whole = 0
    return chat


def _end(chat: _Chat, output: str = "outneedle") -> dict:
    row = next(m for m in reversed(chat.slot.messages) if m["role"] == "tool")
    row["meta"].update(done=True, output=output)
    chat.slot._dirty = True
    return row


def _on_disk(chat: _Chat) -> list[dict]:
    return [json.loads(line) for line in chat.path.read_text().splitlines()[1:]]


def _carriers(chat: _Chat) -> list[dict]:
    return [row for row in _on_disk(chat) if history_late_results.carried(row)]


def test_a_result_goes_out_with_the_next_row(chat) -> None:
    before = chat.path.read_bytes()
    _end(chat)
    chat.say()
    chat.flush()
    assert chat.whole == 0 and len(_carriers(chat)) == 1
    # Only the first line's own fields may differ from a plain append, and here none does.
    assert chat.path.read_bytes().startswith(before)
    assert not chat.slot._dirty


def test_a_longer_title_is_carried_whole(chat) -> None:
    """The guard for sensitive sessions may find only the row that carries it."""
    row = _end(chat)
    row["content"] += " /work/notes"
    row["meta"]["input"] = "/work/notes"
    chat.say()
    chat.flush()
    [carrier] = _carriers(chat)
    assert chat.whole == 0
    assert ("tool", row["content"]) in history_late_results.row_texts(carrier)


@pytest.mark.parametrize(
    "first, arguments, appends",
    [
        ("Tool: bash", None, True),
        ("Tool: mcp__notes_find", "", True),
        ("Tool: bash", "ls /work", False),
        ("Tool: Read File", None, False),
        ("Tool: /work/notes", None, False),
        ("Tool: key7", None, False),
        ("Approved: bash", None, False),
    ],
)
def test_a_new_title_without_arguments_is_added_only_over_a_tools_name(
    chat, first, arguments, appends
) -> None:
    """Any other first title may be one that was taken back, so it has to leave the file."""
    chat.call()
    row = chat.slot.messages[-1]
    row["content"] = first
    if arguments is not None:
        row["meta"]["input"] = arguments
    chat.flush()
    chat.whole, before = 0, chat.path.read_bytes()
    row["content"] = "Tool: echo titleneedle"
    _end(chat)
    chat.say()
    chat.save()
    assert chat.whole == (0 if appends else 1)
    assert chat.path.read_bytes().startswith(before) is appends
    assert (first in chat.path.read_text()) is appends
    [saved] = [r for r in chat.read() if r["meta"]["mid"] == row["meta"]["mid"]]
    assert (saved["content"], saved["meta"]) == (row["content"], row["meta"])
    chat.restart()


def test_a_second_new_title_takes_the_first_one_out_of_the_file(chat) -> None:
    chat.call()
    row = chat.slot.messages[-1]
    row["content"] = "Tool: bash"
    chat.flush()
    chat.whole, row["content"] = 0, "Tool: echo oneneedle"
    chat.say()
    chat.save()
    assert chat.whole == 0 and "oneneedle" in chat.path.read_text()
    row["content"] = "Tool: echo twoneedle"
    chat.say()
    chat.save()
    assert chat.whole == 1 and "oneneedle" not in chat.path.read_text()
    chat.restart()
    assert "twoneedle" in chat.path.read_text()


@pytest.mark.parametrize("now", ["Tool: other", "Tool: run 2 /work"])
def test_a_row_that_left_the_window_gets_its_title_and_says_the_first_one_too(chat, now) -> None:
    while len(chat.slot.messages) < WINDOW:
        chat.say()
    chat.flush()
    row = _end(chat)
    first = row["content"]
    row["content"], row["meta"]["input"] = now, "/work"
    while any(kept is row for kept in chat.slot.messages):
        chat.slot.append("user", "words", "")
    chat.state._flush_dirty_slots()
    rows = chat.read()
    [saved] = [r for r in rows if r["meta"]["mid"] == row["meta"]["mid"]]
    assert saved["meta"]["output"] == "outneedle" and saved["content"] == now
    said = [
        text for r in rows for role, text in history_late_results.row_texts(r) if role == "tool"
    ]
    assert any(first in text for text in said)


@pytest.mark.parametrize("size, longest", [(1, 50), (2, 25), (100, 0)])
def test_a_result_with_no_row_to_go_on_waits_by_the_size_of_the_file(
    chat, monkeypatch, size, longest
) -> None:
    """A small chat is written at the next flush, as before; a big one after 50 s."""
    monkeypatch.setattr(late_results, "_LONGEST_WAIT_BYTES", chat.path.stat().st_size * size)
    longest = max(0, 60 / size - 10)
    _end(chat)
    start = chat.clock.monotonic() + 5
    while chat.whole == 0:
        chat.flush()  # asserts that what is missing on disk keeps the chat dirty
        assert chat.clock.monotonic() - start <= longest + 5
    assert chat.clock.monotonic() - start >= longest
    assert not chat.slot._dirty and not _carriers(chat)
    assert "outneedle" in json.dumps(_on_disk(chat)[-1])


def test_the_end_of_the_turn_does_not_wait(chat) -> None:
    _end(chat)
    chat.slot._turn_admission_reserved = False
    chat.flush()
    assert chat.whole == 1 and not chat.slot._dirty


def test_a_stop_of_the_gateway_writes_what_is_owed(chat) -> None:
    _end(chat)
    chat.flush()
    assert chat.whole == 0 and chat.slot._dirty and chat.slot.running
    save_all_slots_to_history(chat.state)
    chat.check(waiting=False)
    assert "outneedle" in chat.path.read_text()


@pytest.mark.parametrize("new_row", [True, False])
def test_a_save_that_fails_loses_nothing(chat, monkeypatch, new_row) -> None:
    _end(chat)
    if new_row:
        chat.say()

    def full(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    before = chat.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", full)
        patch.setattr(os, "fsync", full)
        patch.setattr(chat_persistence, "atomic_write", full)
        chat.clock.advance(100)
        chat.state._flush_dirty_slots()
        assert chat.slot._dirty
        assert chat.path.read_bytes() == before
    chat.clock.advance(100)
    chat.flush()
    chat.flush()
    assert not chat.slot._dirty
    chat.check(waiting=False)
    assert chat.path.read_text().count("outneedle") == 1


def test_a_crash_while_a_result_waits_costs_that_result_only(chat) -> None:
    row = _end(chat)
    chat.flush()
    assert chat.slot._dirty
    held = list(chat.rows)
    chat.slot._turn_admission_reserved = False
    chat.reopen()
    assert [r["meta"]["mid"] for r in chat.read()] == [r["meta"]["mid"] for r in held]
    [lost] = [r for r in chat.read() if r["meta"]["mid"] == row["meta"]["mid"]]
    assert "output" not in lost["meta"]
    chat.say()
    chat.save()


@pytest.mark.parametrize("how", ["output withheld", "title changed", "row cut", "carrier cut"])
def test_what_a_person_or_a_check_takes_back_leaves_the_file(chat, how) -> None:
    row = _end(chat)
    chat.say()
    chat.flush()
    assert "outneedle" in chat.path.read_text() and _carriers(chat)
    if how == "output withheld":
        row["meta"]["output"] = "withheld"
    elif how == "title changed":
        row["content"] = "Tool: other"
    else:
        keep = len(chat.slot.messages) - (1 if how == "carrier cut" else 2)
        del (
            chat.slot.messages[keep:],
            chat.rows[len(chat.rows) - (1 if how == "carrier cut" else 2) :],
        )
        chat.slot._disk_window_len = min(chat.slot._disk_window_len, keep)
        chat.slot._pending_rewrite = True
    chat.slot._dirty = True
    chat.save()
    kept = how in ("title changed", "carrier cut")
    assert ("outneedle" in chat.path.read_text()) is kept
    if how == "output withheld":
        chat.end_turn()
        assert "outneedle" not in chat.path.read_text()
    chat.restart()


def test_a_carrier_whose_own_call_changes_keeps_what_it_carries(chat) -> None:
    """The next row is a tool row too. It leaves the window with the first one's result."""
    _end(chat)
    chat.call()
    chat.flush()
    [carrier] = _carriers(chat)
    assert carrier["role"] == "tool" and chat.whole == 0
    _end(chat, "second")
    chat.say()
    chat.flush()
    assert chat.whole == 0 and len(_carriers(chat)) == 2
    for _ in range(40):
        chat.say()
        chat.flush()
    chat.restart()
    assert "outneedle" in json.dumps(chat.read())


def _asks(chat: _Chat, given: str) -> dict:
    row = next(m for m in reversed(chat.slot.messages) if m["role"] == "tool")
    row["meta"]["input"] = given
    chat.slot._dirty = True
    return row


@pytest.mark.parametrize(
    "size, longest, new_row",
    [(1, 50, False), (2, 20, False), (100, 0, False), (1, 50, True), (100, 0, True)],
)
def test_the_arguments_of_a_call_that_never_ends_are_saved_in_time(
    chat, monkeypatch, size, longest, new_row
) -> None:
    """In a small chat at the next flush, as before. A new row takes them, if there is one."""
    monkeypatch.setattr(late_results, "_LONGEST_WAIT_BYTES", chat.path.stat().st_size * size)
    _asks(chat, "argneedle")
    start = chat.clock.monotonic() + 5
    while "argneedle" not in chat.path.read_text():
        if new_row:
            chat.say()
        chat.flush()
        assert chat.clock.monotonic() - start <= longest + 5
    assert chat.clock.monotonic() - start >= longest - 5 * new_row * bool(longest)
    assert chat.whole == (0 if new_row else 1) and not chat.slot._dirty
    chat.restart()


def test_a_value_taken_back_while_the_call_runs_leaves_the_file_at_once(chat) -> None:
    _asks(chat, "argneedle")
    chat.clock.advance(100)
    chat.flush()
    chat.clock.advance(100)
    chat.flush()
    assert "argneedle" in chat.path.read_text() and not chat.slot._dirty
    _asks(chat, "withheld")
    chat.flush()
    assert chat.slot.running and "argneedle" not in chat.path.read_text()


def test_a_chat_moved_to_another_file_starts_with_nothing_known(chat) -> None:
    _end(chat)
    known = chat.slot._late_results
    assert known.open and known.path == str(chat.path)
    other = chat.path.with_name("another.jsonl")
    late_results.carry_over(chat.slot, other, "", [{"role": "user"}], ["{}"], [])
    now = chat.slot._late_results
    assert now.path == str(other) and not now.open


def _end_out_of_the_window(chat: _Chat) -> dict:
    """The call ends, and its row leaves the window before a save sees the result."""
    while len(chat.slot.messages) < WINDOW:
        chat.say()
    chat.flush()
    row = _end(chat)
    while any(kept is row for kept in chat.slot.messages):
        chat.slot.append("user", "words", "")
    return row


def _output_of(chat: _Chat, row: dict) -> list[str | None]:
    metas = [r.get("meta") or {} for r in chat.read()]
    return [meta.get("output") for meta in metas if meta.get("mid") == row["meta"]["mid"]]


def test_nothing_is_written_for_a_row_that_was_archived_meanwhile(chat, monkeypatch) -> None:
    """Another writer's append rotates the file. The archive is not changed afterwards."""
    row = _end_out_of_the_window(chat)
    log = chat.state.conversation_log
    log.mark_consolidated(KEY, len(log.read_messages(KEY)), log.rotation_generation(KEY))
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 2_000)
    log.append(KEY, "user", "from another writer")
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 10**8)
    assert row["meta"]["mid"] not in chat.path.read_text()
    for _ in range(3):
        chat.slot.append("user", "words", "")
        chat.clock.advance(100)
        chat.state._flush_dirty_slots()
    assert not chat.slot._dirty and not _carriers(chat)
    assert "outneedle" not in chat.path.read_text() and _output_of(chat, row) == [None]


def test_a_rewind_that_leaves_no_row_with_room_keeps_the_result(chat, monkeypatch) -> None:
    """The row that carried it is taken out. It is on the disk already, so it may not go."""
    row = _end_out_of_the_window(chat)
    chat.state._flush_dirty_slots()
    assert _output_of(chat, row) == ["outneedle"] and _carriers(chat)
    for module in (late_results, history_late_results):
        monkeypatch.setattr(module, "RECORD_CAP", 2_000)
    del chat.slot.messages[1:]
    chat.slot.messages[0]["content"] = "w" * 1_600
    chat.slot._disk_window_len = 1
    chat.slot._pending_rewrite = chat.slot._dirty = True
    assert chat_persistence._save_slot_to_history(chat.state, chat.slot) is True
    chat.slot._turn_admission_reserved = False
    chat.reopen()
    assert _output_of(chat, row) == ["outneedle"] and not _carriers(chat)


@pytest.mark.asyncio
@pytest.mark.parametrize("noted", [True, False])
async def test_an_edit_works_when_no_row_has_room_for_a_result(
    chat, tmp_path, monkeypatch, noted
) -> None:
    """The result goes on its own row, too long or not, as a whole write always did.

    So it does when the new file cannot be noted (``history_state_places.replaced``)."""
    if not noted:
        broken = MagicMock(side_effect=RuntimeError("no place"))
        monkeypatch.setattr(history_state_places, "_replacement", broken)
    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None))
    chat.state.sessions = _make_state(tmp_path / "other").sessions
    chat.state.sessions._session_map.get = MagicMock(return_value="")

    def saved_without_its_row() -> dict:
        row = _end_out_of_the_window(chat)
        while chat.slot.messages[0]["role"] != "user":
            chat.slot.append("user", "words", "")
        chat.state._flush_dirty_slots()
        return row

    # Off the loop, as the gateway flushes: on it another thread gives the transcript's lock
    # back, and a flush that comes meanwhile leaves the chat for the next one.
    row = await asyncio.to_thread(saved_without_its_row)
    assert _output_of(chat, row) == ["outneedle"] and _carriers(chat)
    chat.slot._turn_admission_reserved = False
    lines = chat.path.read_text().splitlines()
    longest = max(len(line) for line in lines)
    [own] = [line for line in lines if json.loads(line).get("content") == row["content"]]
    grown = json.loads(own)
    grown["meta"]["input"] = "i" * (270 + longest - len(own))
    chat.path.write_text(chat.path.read_text().replace(own, json.dumps(grown)))
    for module in (late_results, history_late_results):
        monkeypatch.setattr(module, "RECORD_CAP", 300 + longest)
    async with TestClient(TestServer(_make_app(chat.state))) as client:
        url, first = f"/api/chat/slots/{NAME}/rewind", chat.slot._disk_older_count
        reply = await client.post(url, json={"at_message_index": first, "content": "w" * longest})
        assert reply.status == 200, await reply.json()
    assert _output_of(chat, row) == ["outneedle"] and not _carriers(chat)
    assert chat.read()[-1]["content"] == "w" * longest


def test_many_big_results_on_one_row(chat) -> None:
    for _ in range(12):
        chat.call()
    chat.flush()
    for i, row in enumerate([m for m in chat.slot.messages if m["role"] == "tool"]):
        row["meta"].update(done=True, output=f"{i}:" + 'é\n"{' * 60_000)
    chat.slot._dirty = True
    chat.whole = 0
    chat.say()
    chat.flush()
    assert chat.whole == 0 and len(_carriers(chat)) == 1
    chat.restart()


def test_output_so_far_is_kept_when_its_row_leaves_the_window(chat) -> None:
    """The call still runs. Nothing changes its row after that, so this is the last chance."""
    while len(chat.slot.messages) < WINDOW:
        chat.say()
    chat.flush()
    row = next(m for m in chat.slot.messages if m["role"] == "tool")
    row["meta"]["output"] = "sofarneedle"
    chat.slot._dirty = True
    while any(kept is row for kept in chat.slot.messages):
        chat.slot.append("user", "words", "")
    assert chat.slot.running
    chat.state._flush_dirty_slots()
    [saved] = [r for r in chat.read() if r["meta"]["mid"] == row["meta"]["mid"]]
    assert saved["meta"]["output"] == "sofarneedle" and not saved["meta"].get("done")


def _three_long_results(chat: _Chat, monkeypatch) -> list[str]:
    """Three calls that ended with more output than one row may hold. The ids of their rows."""
    chat.call()
    chat.call()
    chat.flush()
    tools = [m for m in chat.slot.messages if m["role"] == "tool"]
    for row in tools:
        row["meta"].update(done=True, output="x" * 1_000)
    chat.slot._dirty = True
    for module in (late_results, history_late_results):
        monkeypatch.setattr(module, "RECORD_CAP", 2_500, raising=False)
    chat.whole = 0
    return [row["meta"]["mid"] for row in tools]


def _ended(chat: _Chat) -> list[str]:
    assert max(map(len, chat.path.read_text().splitlines())) < 2_500
    return [r["meta"]["mid"] for r in chat.read() if r["meta"].get("output") == "x" * 1_000]


def test_results_too_long_for_one_row_are_written_whole(chat, monkeypatch) -> None:
    """A row over the record limit is not read again, so a save may not make one."""
    owners = _three_long_results(chat, monkeypatch)
    chat.say()
    chat.flush()
    assert chat.whole == 1 and _ended(chat) == owners and len(owners) == 3


def test_a_whole_write_spreads_long_results_over_rows_with_room(chat, monkeypatch) -> None:
    owners = _three_long_results(chat, monkeypatch)
    for _ in range(WINDOW):  # they leave the window before a save sees them
        chat.slot.append("user", "words", "")
    chat.state._flush_dirty_slots()
    assert _ended(chat) == owners and len(owners) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("may_save", [True, False])
async def test_a_fork_while_the_turn_runs_has_the_last_word(chat, monkeypatch, may_save) -> None:
    """Also when the fork may not save the chat first."""
    from kiro_crew.dashboard import chat_fork

    chat.slot.append("assistant", "Build ", "")
    chat.slot.append("tool", "Tool: run", "", meta={"tool_call_id": "c-x"})
    chat.state._flush_dirty_slots()
    chat.slot.messages[-2]["content"] = "Build complete."
    chat.slot._dirty = True
    if not may_save:
        real = chat_fork.read_consistent_transcript

        async def unrepresented(*args: Any, **kwargs: Any) -> Any:
            got = await real(*args, **kwargs)
            return dataclasses.replace(got, disk_holds_unrepresented=True)

        monkeypatch.setattr(chat_fork, "read_consistent_transcript", unrepresented)
    before = chat.path.read_bytes()
    async with TestClient(TestServer(_make_app(chat.state))) as client:
        reply = await client.post(f"/api/chat/slots/{NAME}/fork", json={})
        body = await reply.json()
        assert reply.status == 200, body
    child = chat.state._slots[body["key"]]
    assert "Build complete." in [m["content"] for m in child.messages]
    assert (chat.path.read_bytes() == before) is not may_save


@pytest.mark.asyncio
async def test_a_fork_keeps_both_replies_of_one_id(chat) -> None:
    """A chat that was brought in can have them. Nothing of either is unsaved."""
    for text in ("first ", "second."):
        chat.slot.append("assistant", text, "")
        chat.slot.messages[-1]["meta"]["mid"] = "m-both"
    chat.slot._turn_admission_reserved = False
    chat.slot._dirty = True
    saved = await chat_persistence.save_slot_off_loop(chat.state, chat.slot, best_effort=False)
    assert saved is True
    async with TestClient(TestServer(_make_app(chat.state))) as client:
        reply = await client.post(f"/api/chat/slots/{NAME}/fork", json={})
        body = await reply.json()
        assert reply.status == 200, body
    said = [m["content"] for m in chat.state._slots[body["key"]].messages]
    assert [text for text in said if text in ("first ", "second.")] == ["first ", "second."]


def test_a_copy_takes_only_what_memory_has_not_saved(chat) -> None:
    """The file can have more of a row than memory: the copy keeps that."""
    chat.call()
    chat.flush()
    done, waits = [m for m in chat.slot.messages if m["role"] == "tool"]
    waits["meta"]["output"] = "so far"
    rows = chat.read()
    for row in rows:
        row["meta"]["seen"] = "from the file"
    got = {r["meta"]["mid"]: r["meta"] for r in late_results.with_unsaved(chat.slot, rows)}
    assert all(meta["seen"] == "from the file" for meta in got.values())
    assert got[waits["meta"]["mid"]]["output"] == "so far"
    assert "output" not in got[done["meta"]["mid"]]


# -- reading -----------------------------------------------------------------------


def _two_shapes(folder: Path) -> tuple[ConversationLog, ConversationLog]:
    """The same chat with each result on its own row, and on rows after it."""
    logs = []
    for late in (False, True):
        rows: list[dict] = []
        carried: dict[int, dict] = {}
        for i in range(48):
            role = "tool" if i % 3 == 1 else "assistant" if i % 3 == 2 else "user"
            row = {"role": role, "content": f"row {i}", "ts": f"2026-10-11T10:00:{i:02d}"}
            row["meta"] = {"mid": f"m-{i}"}
            gained: dict[str, Any] = {}
            if role == "tool":
                gained = {"done": True, "output": f"out {i}", "crew_tool": {"kind": "read"}}
            elif role == "assistant" and i % 2:
                row["content"] += " "
                gained = {"row_text": {"role": role, "at": len(row["content"]), "text": "end."}}
            if gained and late and i < 47:  # the last row has none after it
                carried.setdefault(min(47, i + (1, 2, 7, 20)[i % 4]), {})[f"m-{i}"] = gained
            elif gained:
                row["content"] += (gained.pop("row_text", None) or {}).get("text", "")
                row["meta"].update(gained)
            rows.append(row)
        for at, results in carried.items():
            rows[at] = history_late_results.carrying(rows[at], results)
        base = folder / str(late)
        base.mkdir()
        head = {"_type": "metadata", "created_at": "2026-10-11T09:00:00"}
        text = "".join(json.dumps(r) + "\n" for r in [head, *rows])
        (base / f"{KEY}.jsonl").write_text(text)
        logs.append(ConversationLog(base_dir=base))
    return logs[0], logs[1]


def _all_reads(log: ConversationLog) -> dict[str, Any]:
    got: dict[str, Any] = {}

    def note(name: str, rows: Any) -> None:
        log._invalidate_cache(KEY)
        got[name] = [_plain(row) for row in rows]

    for end in range(1, 49):
        for limit in (1, 2, 5, 16, 48):
            page = log.read_messages_chained_page(KEY, limit=limit, before=end)
            note(f"page {limit} before {end}", page.messages)
        note(f"from {end}", log._read_projection.read_rows_from(KEY, end)[0])
        window = log._read_projection.read_rows_window(
            KEY, lambda _n, at=end: (at, lambda rows: len(rows) >= 4), step=3
        )
        note(f"window {end}", window[0])
        note(f"tail {end}", log.read_messages_chained_tail(KEY, end))
        note(
            f"newest {end}",
            log.read_newest_first(KEY, lambda rows, n=end: [r for r, _ in zip(rows, range(n))]),
        )
    note("oldest first", log.read_oldest_first(KEY, list))
    note("whole", log.read_messages(KEY))
    note("recent", log.recent(KEY, 9, roles=("assistant", "tool")))
    return got


@pytest.mark.parametrize("paged", [True, False])
def test_a_page_that_ends_before_the_result_still_shows_it(tmp_path, monkeypatch, paged) -> None:
    own, late = _two_shapes(tmp_path)
    if paged:  # as for a file the message cache cannot hold
        monkeypatch.setattr(type(own._read_projection), "_too_big_to_cache", lambda *_a, **_k: True)
    want, got = _all_reads(own), _all_reads(late)
    assert want["whole"][1]["meta"]["output"] == "out 1"
    for name, rows in want.items():
        assert got[name] == rows, name


def _text(role: str, at: int, text: str) -> dict:
    return {"row_text": {"role": role, "at": at, "text": text}}


def test_a_page_reads_no_further_than_the_last_word_of_its_reply(tmp_path) -> None:
    reply = {"role": "assistant", "content": "it ", "meta": {"mid": "m-r"}}
    rows = [
        history_late_results.carrying({"role": "user", "content": "x"}, {"m-r": said})
        for said in (_text("assistant", 3, "is "), _text("assistant", 6, "done"))
    ]
    path = tmp_path / "a.jsonl"
    more = history_late_results.carrying(rows[0], {"m-r": _text("assistant", 10, " not this")})
    path.write_text("".join(json.dumps(row) + "\n" for row in [*rows, more]))
    [whole] = history_late_results.completed([reply], path, 0)
    assert whole["content"] == "it is done"
    assert history_late_results.merged([reply, *rows])[0]["content"] == "it is done"
    [newest, *_] = list(history_late_results.newest_first([*reversed(rows), reply]))[::-1]
    assert newest["content"] == "it is done"


def test_a_range_of_the_archive_shows_each_result_on_its_row(tmp_path, monkeypatch) -> None:
    chat = _Chat(tmp_path, monkeypatch, 0)
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 6_000)
    for i in range(60):
        chat.call()
        chat.flush()
        chat.say()
        chat.say()
        if i % 2:
            _end(chat, f"out {i}")
        chat.flush()
        if i % 10 == 9:
            chat.end_turn()  # a file is rotated between turns
    log = chat.state.conversation_log
    whole = [_plain(row) for row in chat.read()]
    archived = len(log.read_rotated_messages(KEY))
    assert archived > 40
    asked = 0
    for start in range(0, archived, 3):
        for size in (1, 2, 7):
            rows = read_rotated_range(log._dir, chat.path, start, min(archived, start + size))
            if rows is not None:
                asked += 1
                assert [_plain(r) for r in rows] == whole[start : min(archived, start + size)]
    assert asked > archived / 2
    assert NAME in chat.state._slots


@pytest.mark.parametrize(
    "now, said",
    [
        ({"command_line": "ls -l", "dir": "/work"}, True),
        ({"command": "ls -l /work"}, True),
        ({"command": "withheld", "cwd": "/work", "wait": 5}, False),
        ({"command": "ls -l", "cwd": "/work", "wait": 6}, False),
        ({"cwd": "/work"}, False),
        (["ls -l", "/work"], False),
    ],
)
def test_new_arguments_may_wait_only_if_they_say_all_the_old_ones_did(now, said) -> None:
    old = {"command": "ls -l", "cwd": "/work", "wait": 5}
    assert (
        late_results._repeats("input", {"input": json.dumps(old)}, {"input": json.dumps(now)})
        is said
    )
