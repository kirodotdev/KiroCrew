"""A save of a chat that another save of the same chat overtook.

Each save copies the chat first and then waits for the transcript lock. While a turn
runs, the turn's rows and every message the person queues are saved too, so newer rows
and a newer queue can be committed between the copy and the lock. The save that waited
must not put the older ones back. It must not give up either: it can hold the answer that
has just ended, or a pin or folder move that the other save has already written, so that a
refusal would leave in the file what the person was told is not. It gives up only when its
chat, copied again, could take back what the file holds.

The thread below holds the real lock until the save under test has read all that it
reads before it waits.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_folder_app, _make_state

from kiro_crew import history_line_writes
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.chat_runner import _flush_segment
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.cron_inject import hydrate_slot_from_history
from kiro_crew.dashboard.slot_persistence import write_guards
from kiro_crew.dashboard.state_parts import slot_transcript
from kiro_crew.dashboard.transcript_binding import bind_transcript
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

pytestmark = pytest.mark.asyncio


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _busy_chat(state, *answers: str, name: str = "s1", waiting: bool = True):
    """A saved chat whose turn runs, with one message *waiting* for it."""
    slot = state.get_or_create_slot(name)
    slot.append("user", "the running turn")
    slot.drain()
    if waiting:
        slot.queue_append("first")
    for answer in answers:
        slot.append("assistant", answer)
    assert _save_slot_to_history(state, slot)
    return slot


def _tell_when_copied(monkeypatch) -> threading.Event:
    """Set once a save has its copy of the chat and knows its file, the last it reads."""
    copied, routing = threading.Event(), write_guards.routing_snapshot

    def read_and_tell(slot):
        read = routing(slot)
        copied.set()
        return read

    monkeypatch.setattr(write_guards, "routing_snapshot", read_and_tell)
    return copied


async def _overtaken(
    state,
    slot,
    monkeypatch,
    save: Callable[[], Awaitable[Any]],
    *,
    meanwhile: Callable[[], object] = lambda: None,
    overtaker: Callable[[], bool] | None = None,
) -> Any:
    """The result of *save*, which waits while another save of the chat commits.

    *meanwhile* changes the chat after *save* copied it. Then *overtaker* commits (when
    not given, an ordinary save of the chat as it is now) and lets the lock go.
    """
    log, key = state.conversation_log, slot_history_key(slot)
    locked, changed = threading.Event(), threading.Event()
    commit = overtaker or (lambda: _save_slot_to_history(state, slot))

    def the_other_save() -> bool:
        with log._locked(key):
            locked.set()
            assert changed.wait(default_timeout()), "the chat was never changed"
            return commit()

    other = asyncio.create_task(asyncio.to_thread(the_other_save))
    await async_wait_until(locked.is_set, describe=lambda: "the other save got no lock")
    copied = _tell_when_copied(monkeypatch)
    waiting = asyncio.ensure_future(save())
    try:
        await async_wait_until(copied.is_set, describe=lambda: "the save copied no chat")
        meanwhile()
    finally:
        changed.set()
    assert await await_until(other, what="the other save") is True
    return await await_until(waiting, what="the overtaken save")


async def _on_disk(state, slot, key: str = "") -> tuple[dict, list[str]]:
    """The chat's saved first line, and the text of its saved rows."""
    log, key = state.conversation_log, key or slot_history_key(slot)
    line = await asyncio.to_thread(log._read_metadata, key)
    rows = await asyncio.to_thread(log.read_messages, key)
    return line, [row["content"] for row in rows]


def _queued(line: dict) -> list[str]:
    return [entry["content"] for entry in line.get("queued_prompts") or []]


def _commit_copy(state, slot, monkeypatch, taken) -> bool:
    """A save that made the copy *taken* commits now."""
    with monkeypatch.context() as patch:
        patch.setattr(write_guards, "paired_window_snapshot", lambda *_args: taken)
        return _save_slot_to_history(state, slot)


async def test_a_finished_answer_is_saved_though_a_queue_save_commits_first(state, monkeypatch):
    """The queue's save copied the chat before the answer ended, so it has no answer."""
    slot = await asyncio.to_thread(_busy_chat, state)
    slot.queue_append("second")
    before_the_answer = write_guards.paired_window_snapshot(slot, None, None)
    slot.append("assistant", "the whole answer")

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        overtaker=lambda: _commit_copy(state, slot, monkeypatch, before_the_answer),
    )

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "the whole answer"], "the answer is not in the file"
    assert saved is True
    assert _queued(line) == ["first", "second"]


@pytest.mark.parametrize("edit", ["pin", "folder"])
async def test_a_pin_or_folder_move_commits_with_the_newer_queue(state, monkeypatch, edit):
    slot = await asyncio.to_thread(_busy_chat, state)
    async with TestClient(TestServer(_make_folder_app(state))) as http:
        folder = await (await http.post("/api/chat/folders", json={"name": "Work"})).json()
        field, value = {"pin": ("pinned", True), "folder": ("folder_id", folder["id"])}[edit]

        async def press() -> tuple[int, dict]:
            answer = await http.patch(f"/api/chat/slots/s1/{edit}", json={field: value})
            return answer.status, await answer.json()

        status, answer = await _overtaken(
            state, slot, monkeypatch, press, meanwhile=lambda: slot.queue_append("second")
        )

    line, _rows = await _on_disk(state, slot)
    # The answer and the file say the same: a restart shows what the person was told.
    assert (status, line.get(field)) == (200, value), answer
    assert getattr(slot, field) == value
    assert _queued(line) == ["first", "second"]
    assert not slot.queue_persist_pending


async def test_a_pin_is_saved_though_older_rows_leave_the_file_meanwhile(state, monkeypatch):
    """The other save also moves the rows from before the window to the archive."""
    slot = await asyncio.to_thread(_busy_chat, state, "an old answer", "the last answer")
    log, key = state.conversation_log, slot_history_key(slot)
    slot_transcript._fold_head(slot, 2)
    await asyncio.to_thread(log.update_metadata, key, {"last_consolidated": 3})
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1)

    async with TestClient(TestServer(_make_folder_app(state))) as http:

        async def press() -> int:
            return (await http.patch("/api/chat/slots/s1/pin", json={"pinned": True})).status

        status = await _overtaken(
            state, slot, monkeypatch, press, meanwhile=lambda: slot.queue_append("second")
        )

    line, rows = await _on_disk(state, slot)
    assert line.get("rotation_generation") == 1, "the other save moved no row"
    assert (status, line.get("pinned")) == (200, True)
    assert _queued(line) == ["first", "second"]
    assert rows == ["the last answer"]
    everything = await asyncio.to_thread(log.read_messages_chained_full, key)
    assert [row["content"] for row in everything] == [
        "the running turn",
        "an old answer",
        "the last answer",
    ]


@pytest.mark.parametrize("queued", [["second"], []], ids=["a-message-waits", "the-same-queue"])
async def test_a_save_that_copied_too_early_takes_nothing_back(state, monkeypatch, queued):
    """Also when the queue, which has not moved, does not tell that the copy is old."""
    slot = await asyncio.to_thread(_busy_chat, state)
    slot.append("assistant", "half of the answer")

    def the_turn_goes_on() -> None:
        for message in queued:
            slot.queue_append(message)
        slot.append("assistant", "the other half")

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=the_turn_goes_on,
    )

    line, rows = await _on_disk(state, slot)
    assert saved is True
    assert rows == ["the running turn", "half of the answer", "the other half"]
    assert _queued(line) == ["first", *queued]


async def test_a_message_that_was_removed_does_not_wait_again(state, monkeypatch):
    """Two saves bring the queue back to what it was before the waiting save read it."""
    slot = await asyncio.to_thread(_busy_chat, state, waiting=False)
    slot.queue_append("taken back by the person")

    def saved_and_then_removed() -> bool:
        saved = _save_slot_to_history(state, slot)
        slot.queue_pop()
        return saved and _save_slot_to_history(state, slot)

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        overtaker=saved_and_then_removed,
    )

    line, rows = await _on_disk(state, slot)
    assert _queued(line) == [], "the removed message waits again"
    assert rows == ["the running turn"]
    assert saved is True


@pytest.mark.parametrize("begins", ["before-the-second-copy", "while-it-is-made"])
async def test_a_message_on_the_way_to_its_turn_is_not_lost(state, monkeypatch, begins):
    """One step of the event loop takes it from the queue and adds its row."""
    slot = await asyncio.to_thread(_busy_chat, state)
    loop = asyncio.get_running_loop()
    state.bind_serving_loop(loop)
    monkeypatch.setattr(write_guards, "_LOOP_STEP_WAIT_SECONDS", default_timeout(), raising=False)
    ask_the_loop = loop.call_soon_threadsafe
    taken_out, go_on = threading.Event(), threading.Event()

    def to_its_turn() -> None:
        message = slot.queue_pop()["content"]
        taken_out.set()
        assert go_on.wait(default_timeout()), "the second copy was never made"
        slot.append("user", message)

    def begin() -> None:
        go_on.clear()
        ask_the_loop(to_its_turn)
        assert taken_out.wait(default_timeout()), "the event loop did not get to the message"

    def committed_with_the_message_in_the_queue() -> bool:
        committed = _save_slot_to_history(state, slot)
        copy, this_thread = write_guards.paired_window_snapshot, threading.get_ident()

        def copy_in_the_step(*args):
            if not taken_out.is_set():
                begin()
            taken = copy(*args)
            go_on.set()
            return taken

        def the_save_waits_for_the_step(*args, **kwargs):
            if threading.get_ident() != this_thread:
                go_on.set()
            return ask_the_loop(*args, **kwargs)

        if begins == "before-the-second-copy":
            begin()
        monkeypatch.setattr(write_guards, "paired_window_snapshot", copy_in_the_step)
        monkeypatch.setattr(loop, "call_soon_threadsafe", the_save_waits_for_the_step)
        return committed

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=lambda: slot.queue_append("second"),
        overtaker=committed_with_the_message_in_the_queue,
    )

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "first"], "the message is in neither place"
    assert _queued(line) == ["second"]
    assert saved is True


async def test_a_stalled_loop_costs_no_row_that_a_close_saved(state, monkeypatch):
    """No new copy can be made, and the one that the turn's save has is older than the file."""
    slot = await asyncio.to_thread(_busy_chat, state)
    monkeypatch.setattr(write_guards, "_loop_step_over", lambda *_args: False, raising=False)

    def one_row_more_and_closed() -> None:
        state._slots.pop("s1")
        slot.append("assistant", "the files it changed")

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=one_row_more_and_closed,
        overtaker=lambda: _save_slot_to_history(state, slot, closed=True),
    )

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "the files it changed"], "the older copy was written"
    assert line.get("closed") is True
    assert saved is True


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
async def test_a_stalled_loop_costs_a_closed_chat_no_words(state, monkeypatch, closed):
    """No new copy can be made. The next flush saves an open chat, nothing saves a closed one."""
    slot = await asyncio.to_thread(_busy_chat, state)
    slot.append("chunk", "the turn's ", "chunk")
    before_the_last_words = write_guards.paired_window_snapshot(slot, None, None)
    _flush_segment(state, slot, "the turn's last words")
    if closed:
        state._slots.pop("s1")
    monkeypatch.setattr(write_guards, "_loop_step_over", lambda *_args: False, raising=False)

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        overtaker=lambda: _commit_copy(state, slot, monkeypatch, before_the_last_words),
    )

    _line, rows = await _on_disk(state, slot)
    assert saved is closed
    assert rows == ["the running turn", *(["the turn's last words"] if closed else [])]
    assert closed or slot._dirty is True, "a refused save stays owed to the next flush"


async def test_the_oldest_of_three_saves_takes_nothing_back(state, monkeypatch):
    """It comes last, and the save before it had to copy the chat again as well."""
    slot = await asyncio.to_thread(_busy_chat, state, waiting=False)
    copy = write_guards.paired_window_snapshot

    def a_message_waits_runs_and_is_answered() -> bool:
        slot.queue_append("second")
        while_it_waits = copy(slot, None, None)
        slot.append("user", slot.queue_pop()["content"])
        slot.append("assistant", "its answer")

        def copy_and_be_overtaken(*args):
            taken = copy(*args)
            monkeypatch.setattr(write_guards, "paired_window_snapshot", copy)
            assert _commit_copy(state, slot, monkeypatch, while_it_waits)
            return taken

        monkeypatch.setattr(write_guards, "paired_window_snapshot", copy_and_be_overtaken)
        return _save_slot_to_history(state, slot)

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        overtaker=a_message_waits_runs_and_is_answered,
    )

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "second", "its answer"], "the older rows came back"
    assert _queued(line) == []
    assert saved is True


async def test_a_cards_answer_that_commits_first_stays(state, monkeypatch):
    """It is in the file before memory shows it, and its record says so."""
    slot = await asyncio.to_thread(_busy_chat, state, "the card")
    row = {"role": "user", "content": "the card's answer", "meta": {"mid": "card-1"}}
    answered = [*slot.messages, row]
    swap = write_guards.AppliedSwap((), {}, {}, added=(row,), after=slot.messages[-1])

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=lambda: slot.queue_append("second"),
        overtaker=lambda: _save_slot_to_history(
            state,
            slot,
            answered,
            retired_rows=[],
            after_commit_under_lock=lambda: write_guards.publish_swap(slot, swap),
        ),
    )

    line, rows = await _on_disk(state, slot)
    assert saved is True
    assert rows == ["the running turn", "the card", "the card's answer"]
    assert _queued(line) == ["first", "second"]


@pytest.mark.parametrize("edited", [False, True], ids=["alone", "then-an-edit"])
async def test_a_regenerate_that_commits_first_is_not_undone(state, monkeypatch, edited):
    """Its record is gone once memory shows it, and says nothing of an edit that follows."""
    slot = await asyncio.to_thread(_busy_chat, state, "the old answer", "the new answer")
    turn, old, new = slot.messages
    swapped = dict(new, variants=[{"content": "the old answer"}, {"content": "the new answer"}])
    swap = write_guards.AppliedSwap(retired=(old,), reply=new, swapped=swapped)

    def regenerated() -> bool:
        committed = _save_slot_to_history(
            state,
            slot,
            [turn, swapped],
            retired_rows=[old],
            after_commit_under_lock=lambda: write_guards.publish_swap(slot, swap),
        )
        if not edited:
            return committed
        slot.messages = [turn, swapped]
        write_guards.finish_swap(slot)
        return committed and _save_slot_to_history(state, slot, [turn])

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=lambda: slot.queue_append("second"),
        overtaker=regenerated,
    )

    line, rows = await _on_disk(state, slot)
    kept = [] if edited else ["the new answer"]
    assert rows == ["the running turn", *kept], "the waiting save took a commit back"
    assert _queued(line) == ["first", "second"]
    assert saved is False
    assert slot._dirty is True, "a refused save stays owed to the next flush"


@pytest.mark.parametrize("closed_again", [False, True], ids=["open", "closed-again"])
@pytest.mark.parametrize("opened_as", ["the-files-tab", "a-new-tab"])
@pytest.mark.parametrize(
    "when", ["a-message-waits", "the-same-queue", "after-the-opening", "after-a-jobs-row"]
)
async def test_a_chat_that_was_closed_and_opened_again_is_not_taken_back(
    state, monkeypatch, when, opened_as, closed_again
):
    """The closed chat's turn saves what it still has to say, and the chat went on without it.

    The person cut the last answer there, sent the waiting message again, pinned the chat.
    """
    slot = await asyncio.to_thread(_busy_chat, state, "the answer that is cut")
    log, key = state.conversation_log, slot_history_key(slot)

    def closed_and_opened_again() -> bool:
        if when == "after-a-jobs-row":
            log.append(key, "assistant", "a job's row, which the closed chat never showed")
        state._slots.pop("s1")
        done = [_save_slot_to_history(state, slot, closed=True)]
        opened = state.get_or_create_slot("s1")
        hydrate_slot_from_history(opened, log.read_messages(key))
        if opened_as == "the-files-tab":
            opened._tab_id = slot._tab_id
        kept = opened.messages[:1]
        done.append(_save_slot_to_history(state, opened, kept))
        opened.messages = kept
        opened.append("user", "first")
        opened.queue_append("second")
        opened.pinned = True
        slot.append("assistant", "the turn's last words")
        done.append(_save_slot_to_history(state, opened))
        if closed_again:
            state._slots.pop("s1")
            done.append(_save_slot_to_history(state, opened, closed=True))
        return all(done)

    async def save() -> bool:
        return await asyncio.to_thread(_save_slot_to_history, state, slot)

    if when.startswith("after-"):
        assert await asyncio.to_thread(closed_and_opened_again)
        saved = await save()
    else:
        saved = await _overtaken(
            state,
            slot,
            monkeypatch,
            save,
            meanwhile=lambda: when == "a-message-waits" and slot.queue_append("second"),
            overtaker=closed_and_opened_again,
        )

    line, rows = await _on_disk(state, slot)
    assert _queued(line) == ["second"], "a message that has run waits again"
    assert line.get("pinned") is True, "the pin of the opened chat is gone"
    assert rows == ["the running turn", "first", "the turn's last words"]
    assert saved is True


@pytest.mark.parametrize("changed", ["the-name", "the-name-twice", "the-pin-before-it-is-read"])
async def test_a_closed_chat_keeps_what_changed_on_its_line_alone(state, changed):
    """No row moved, and the closed chat's turn has the line as it was."""
    slot = await asyncio.to_thread(_busy_chat, state)
    slot.title = "its old name"
    log, key = state.conversation_log, slot_history_key(slot)
    state._slots.pop("s1")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, closed=True)
    if changed == "the-name":
        await asyncio.to_thread(log.update_metadata, key, {"title": "its new name"})
    elif changed == "the-name-twice":  # the second file has the size, time and inode of the first
        path, left = log._path(key), slot._disk_left[1]
        path.write_bytes(path.read_bytes().replace(b"its old name", b"its new name"))
        os.utime(path, ns=(left[2], left[2]))
        assert history_line_writes.file_identity(path) == left
        history_line_writes.note(path, left, (0, 0, 0, 0))
        history_line_writes.note(path, (0, 0, 0, 0), left)
    else:
        opened = _rehydrate_slot_from_history(state, "s1", adopt_closed=True, _lazy_tail=[])
        assert opened is not None and opened.window_pending
        opened.pinned = True
        assert await asyncio.to_thread(_save_slot_to_history, state, opened, force=True)
        state._slots.pop("s1")
        assert await asyncio.to_thread(_save_slot_to_history, state, opened, closed=True)
        assert opened.window_pending, "the rows were read"
    slot.append("assistant", "the turn's last words")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot)

    line, rows = await _on_disk(state, slot)
    if changed == "the-pin-before-it-is-read":
        assert line.get("pinned") is True
    else:
        assert line["title"] == "its new name"
    assert rows == ["the running turn", "the turn's last words"]


@pytest.mark.parametrize("shares", ["with-a-job", "with-a-channel"])
async def test_a_late_row_does_not_bring_the_tab_back_that_shares_its_file(state, shares):
    """Such a tab opens again when its file is newer than the close."""
    job, channel = shares == "with-a-job", "slack_1700000000.000100"
    slot = state.get_or_create_slot("s1", linked_session_key="cron:j1" if job else "")
    if not job:  # a tab that no binding was found for
        state._slots.pop("s1")
        slot = state.get_or_create_slot(channel)
        slot.channel_origin = True
    log, key = state.conversation_log, slot_history_key(slot)
    slot.append("user", "the running turn")
    state._slots.pop(slot.key)
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, closed=True)
    await asyncio.to_thread(log.update_metadata, key, {"title": "its new name"})
    path, before_the_close = log._path(key), 1_600_000_000
    os.utime(path, (before_the_close, before_the_close))
    slot.append("assistant", "the turn's last words")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot)

    line, rows = await _on_disk(state, slot)
    assert (line["title"], line["closed"]) == ("its new name", True)
    assert rows == ["the running turn", "the turn's last words"]
    assert path.stat().st_mtime == before_the_close


async def test_a_memory_pass_costs_the_turn_of_a_closed_chat_no_words(state):
    """It notes on the line how far it read, and the turn still completes a row that is saved."""
    slot = await asyncio.to_thread(_busy_chat, state, "the turn's")
    log, key = state.conversation_log, slot_history_key(slot)
    state._slots.pop("s1")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, closed=True)
    await asyncio.to_thread(log.update_metadata, key, {"last_consolidated": 1})
    slot.update_message(slot.messages[-1]["ts"], content="the turn's last words")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot)

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "the turn's last words"]
    assert line["last_consolidated"] == 1


@pytest.mark.parametrize("answer", ["ends", "is-stopped", "fills-the-window"])
async def test_an_answer_that_streams_while_its_chat_is_closed_is_saved(state, monkeypatch, answer):
    """Each piece is a row until the answer ends. Then one row takes their place, above a Stop."""
    slot = await asyncio.to_thread(_busy_chat, state)
    if answer == "fills-the-window":
        monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", 3)
    for piece in ("the ", "whole ", "answer"):
        slot.append("chunk", piece, "chunk")
    if answer == "is-stopped":
        slot.append("system", "Stopped", json.dumps({"kind": "stop_event"}))
    state._slots.pop("s1")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, closed=True)
    assert _rehydrate_slot_from_history(state, "s1", adopt_closed=True) is not None
    _flush_segment(state, slot, "the whole answer")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot) is True

    _line, rows = await _on_disk(state, slot)
    stop = ["Stopped"] if answer == "is-stopped" else []
    assert rows == ["the running turn", *stop, "the whole answer"], "the answer is not in the file"


async def test_a_chat_that_was_never_saved_since_it_was_read_adds_only_its_new_rows(state):
    """The others are from the file, and the chat that was opened again has cut one there."""
    await asyncio.to_thread(_busy_chat, state, "the answer that is cut")
    state._slots.pop("s1")
    slot = _rehydrate_slot_from_history(state, "s1")
    state._slots.pop("s1")
    opened = _rehydrate_slot_from_history(state, "s1")
    assert await asyncio.to_thread(_save_slot_to_history, state, opened, opened.messages[:1])
    slot.append("assistant", "the turn's last words")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot) is True

    _line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn", "the turn's last words"]


async def test_a_chat_that_was_opened_again_keeps_the_name_it_got_there(state):
    """A rename writes the name alone: the first line still has the id of the closed slot."""
    slot = await asyncio.to_thread(_busy_chat, state)
    log, key = state.conversation_log, slot_history_key(slot)
    state._slots.pop("s1")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, closed=True)
    state.get_or_create_slot("s1")
    await asyncio.to_thread(log.update_metadata, key, {"title": "its new name"})
    slot.append("assistant", "the turn's last words")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot) is True

    line, rows = await _on_disk(state, slot)
    assert line["title"] == "its new name"
    assert rows == ["the running turn", "the turn's last words"]


@pytest.mark.parametrize("when", ["before-the-lock", "before-the-second-copy"])
async def test_a_chat_that_was_bound_to_a_job_leaves_its_old_file(state, monkeypatch, when):
    """What the slot shows after the binding is the job's chat, not the file's."""
    log = state.conversation_log
    await asyncio.to_thread(log.append, "cron:j1", "assistant", "the job's result")
    slot = await asyncio.to_thread(_busy_chat, state, name="cron-j1")
    old_key = slot_history_key(slot)
    at_once = when == "before-the-lock"

    def bind() -> None:
        slot.linked_session_key = "cron:j1"
        bind_transcript(state, slot)
        hydrate_slot_from_history(slot, log.read_messages("cron:j1"))

    def bound_to_the_job() -> bool:
        if at_once:
            bind()
        committed = _save_slot_to_history(state, slot)
        copy = write_guards.paired_window_snapshot

        def bind_and_copy(*args):
            if not slot.linked_session_key:
                bind()
            return copy(*args)

        monkeypatch.setattr(write_guards, "paired_window_snapshot", bind_and_copy)
        return committed

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=lambda: slot.queue_append("second"),
        overtaker=bound_to_the_job,
    )

    line, rows = await _on_disk(state, slot, old_key)
    assert rows == ["the running turn"], "the job's rows are in the chat's old file"
    assert _queued(line) == (["first"] if at_once else ["first", "second"])
    assert saved is False


async def test_an_edit_that_commits_first_is_not_undone(state, monkeypatch):
    """The edit is in the file before memory shows it, and nothing says so but the file."""
    slot = await asyncio.to_thread(_busy_chat, state, "the answer that the edit drops")
    edited = slot.messages[:1]

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot),
        meanwhile=lambda: slot.queue_append("second"),
        overtaker=lambda: _save_slot_to_history(state, slot, edited),
    )

    line, rows = await _on_disk(state, slot)
    assert saved is False
    assert rows == ["the running turn"], "the waiting save put the dropped answer back"
    assert _queued(line) == ["first", "second"]
    assert slot._dirty is True, "a refused save stays owed to the next flush"


async def test_a_save_that_starts_while_an_edit_is_saved_is_refused(state, monkeypatch):
    """It copies the chat between the edit's write and the edit's mark for the queue."""
    slot = await asyncio.to_thread(_busy_chat, state, "the answer that the edit drops")
    slot.queue_append("second")
    edited, mark = slot.messages[:1], type(slot)._queue_persisted_sig
    started = []

    with ThreadPoolExecutor(1) as executor:

        def start_a_save_and_mark(marked, value) -> None:
            if not started:
                copied = _tell_when_copied(monkeypatch)
                started.append(executor.submit(_save_slot_to_history, state, slot))
                assert copied.wait(default_timeout()), "the save copied no chat"
            mark.fset(marked, value)

        monkeypatch.setattr(
            type(slot), "_queue_persisted_sig", property(mark.fget, start_a_save_and_mark)
        )
        assert await asyncio.to_thread(_save_slot_to_history, state, slot, edited) is True
        saved = await await_until(asyncio.wrap_future(started[0]), what="the save")

    line, rows = await _on_disk(state, slot)
    assert rows == ["the running turn"], "the save put the dropped answer back"
    assert _queued(line) == ["first", "second"]
    assert saved is False
    assert slot._dirty is True, "a refused save stays owed to the next flush"


async def test_a_callers_own_older_snapshot_is_refused(state, monkeypatch):
    """The window was frozen by the caller, before the waiting message became a row."""
    slot = await asyncio.to_thread(_busy_chat, state)
    frozen = list(slot.messages)

    def the_waiting_message_starts() -> None:
        slot.append("user", slot.queue_pop()["content"])

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot, frozen),
        meanwhile=the_waiting_message_starts,
    )

    line, rows = await _on_disk(state, slot)
    assert saved is False
    assert rows == ["the running turn", "first"], "the older window took a message back"
    assert _queued(line) == [], "the older queue was put back"
    assert slot._dirty is True, "a refused save stays owed to the next flush"


async def test_a_callers_own_snapshot_is_refused_though_the_queue_came_back(state, monkeypatch):
    """A message waited and ran meanwhile: the queue is as it was, the file is not."""
    slot = await asyncio.to_thread(_busy_chat, state, waiting=False)
    frozen = list(slot.messages)

    def a_message_waits_and_runs() -> bool:
        slot.queue_append("second")
        saved = _save_slot_to_history(state, slot)
        slot.append("user", slot.queue_pop()["content"])
        return saved and _save_slot_to_history(state, slot)

    saved = await _overtaken(
        state,
        slot,
        monkeypatch,
        lambda: asyncio.to_thread(_save_slot_to_history, state, slot, frozen),
        overtaker=a_message_waits_and_runs,
    )

    line, rows = await _on_disk(state, slot)
    assert saved is False
    assert rows == ["the running turn", "second"], "the older window took a message back"
    assert _queued(line) == []
    assert slot._dirty is True, "a refused save stays owed to the next flush"
