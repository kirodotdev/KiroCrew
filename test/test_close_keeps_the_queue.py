"""A chat that is closing starts nothing from its queue.

A turn that ends because its chat is being closed leaves the next message in the
queue. A turn started there would run in a chat the person just closed, and for a
deleted chat it would write the deleted file again. The close saves the queue, so
the message waits when the chat is opened again. A close that fails leaves the chat
open, and then the queue runs as after any other turn.

The turn is the real ``_run_chat`` on a fake client, the closes are the real routes,
and the transcript is read back from disk.
"""

from __future__ import annotations

import asyncio
import itertools
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from slot_close_recreation_race_helpers import _Req
from test_chat_close_interrupts_turn import _start_turn, _state

from kiro_crew import webhook_connections
from kiro_crew.dashboard import chat_handlers, chat_runner, session_deliver, slot_close_handoff
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.chat_utils_injected_rows import APP_MESSAGE_END, APP_MESSAGE_PREFIX
from kiro_crew.dashboard.handlers import _remove_slot_for_history_key
from kiro_crew.dashboard.handlers.sessions import _capture_history_delete_claim
from kiro_crew.dashboard.state import CRON_NOTIFY_END, CRON_NOTIFY_PREFIX
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(60)]

_WAITING = "and then the second thing"


async def _busy_with_one_waiting(tmp_path, monkeypatch, *, meta=None):
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    slot.queue_append(_WAITING, meta=meta)
    return state, slot, turn


async def _over(turn) -> None:
    await await_until(
        asyncio.ensure_future(asyncio.gather(turn, return_exceptions=True)), what="turn over"
    )


def _waiting(slot) -> list[str]:
    return [item["content"] for item in slot._queue]


def _rows(slot) -> list[str]:
    return [m["content"] for m in slot.messages if m.get("role") == "user"]


_PROGRAM_NOTES = [
    ("backup", "backup is done"),
    ("ci", "build is red\n\nsee the log"),
    ("planner", "board moved"),
]


async def _queue_program_messages(state, slot, only: str = "") -> None:
    """Queue one message of each program kind, in the frames their real senders write."""
    (_, cron_text), (_, hook_text), (_, app_text) = _PROGRAM_NOTES
    for text, origin in (
        (
            f'{CRON_NOTIFY_PREFIX}"backup"]\n{cron_text}\n{CRON_NOTIFY_END}',
            session_deliver.cron("backup"),
        ),
        (
            webhook_connections.frame_message("ci", hook_text, "Fix it.\n\nThen report."),
            session_deliver.webhook("ci"),
        ),
        (
            f'{APP_MESSAGE_PREFIX}"planner"]\n{app_text}\n{APP_MESSAGE_END}',
            session_deliver.app("planner"),
        ),
    ):
        if only in ("", origin.label):
            assert await session_deliver.deliver(state, slot, text, origin) == "queued"


def _closed_notes(state) -> list[dict]:
    return [n for n in state._notification_log if "was closed before" in n["title"]]


@pytest.mark.parametrize(
    "meta", [None, {"peer_sender": "release-bot"}], ids=["typed", "from-a-bot"]
)
async def test_a_closed_chat_keeps_the_waiting_message_in_its_saved_queue(
    tmp_path, monkeypatch, meta
):
    state, slot, turn = await _busy_with_one_waiting(tmp_path, monkeypatch, meta=meta)

    async with TestClient(TestServer(_make_app(state))) as http:
        assert (await http.delete("/api/chat/slots/s1")).status == 200
        await _over(turn)

    assert slot.task in (None, turn), "the closing chat started another turn"
    assert _waiting(slot) == [_WAITING]
    log = ConversationLog(base_dir=tmp_path)
    key = slot_history_key(slot)
    line = log._read_metadata(key)
    assert line["closed"]
    assert [q["content"] for q in line["queued_prompts"]] == [_WAITING]
    assert _WAITING not in [m.get("content") for m in log._read_messages(key)]


@pytest.mark.parametrize(
    "settles, saved_back",
    [(True, False), (False, False), (False, True)],
    ids=["settled", "still-moving", "still-moving-and-saved-back"],
)
async def test_a_queue_save_that_overtakes_the_archive_does_not_fail_the_close(
    tmp_path, monkeypatch, settles, saved_back
):
    """The message was queued right before the close, and its own save is still running.

    The archive reads the queue again under the lock. It is refused, and tried again, only
    when the queue differs at every look, also when the saved queue is back to what it was.
    """
    state, slot, turn = await _busy_with_one_waiting(tmp_path, monkeypatch)
    log, save, archives = state.conversation_log, chat_handlers.save_slot_off_loop, []
    read, look, looks = log.get_metadata_status, type(slot).durable_queue_view, itertools.count()

    def the_queue_save_commits_first(key):
        monkeypatch.setattr(log, "get_metadata_status", read)
        before, slot._queue_persisted_sig = slot._queue_persisted_sig, "the newer queue"
        if saved_back:
            slot._queue_persisted_sig = before
        if not settles:
            monkeypatch.setattr(
                type(slot), "durable_queue_view", lambda _slot: ([{"id": next(looks)}], 1)
            )
        return read(key)

    async def archive(*args, **kwargs):
        if not archives:
            monkeypatch.setattr(log, "get_metadata_status", the_queue_save_commits_first)
        archives.append(await save(*args, **kwargs))
        monkeypatch.setattr(type(slot), "durable_queue_view", look)
        return archives[-1]

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", archive)
    async with TestClient(TestServer(_make_app(state))) as http:
        assert (await http.delete("/api/chat/slots/s1")).status == 200
        await _over(turn)

    assert archives == ([True] if settles else [False, True])
    assert state.get_slot("s1") is None and slot.task in (None, turn)
    line = ConversationLog(base_dir=tmp_path)._read_metadata(slot_history_key(slot))
    assert line["closed"] and [q["content"] for q in line["queued_prompts"]] == [_WAITING]


#: How a chat with every kind of message waiting goes away -> (the typed message is still
#: saved as waiting, the person is told it is lost, the programs' messages are in the bell).
#: No row starts a turn or the sub-agent summary. A close that fails keeps the chat, and
#: ``test_a_close_that_fails_lets_the_queue_run`` has that row.
_WHERE_IT_GOES = {
    "closed": (True, False, True),
    "archived in bulk": (True, False, True),
    "closed, then opened": (True, False, True),
    "opened during the close": (True, False, True),
    "sent into during the close": (False, True, True),
    "sent into during a bulk archive": (False, True, True),
    "deleted during the close": (False, False, False),
    "deleted during a bulk archive": (False, False, False),
    "deleted": (False, False, False),
}


@pytest.mark.parametrize("mode", ["persistent", "incognito"])
@pytest.mark.parametrize("how", _WHERE_IT_GOES)
async def test_where_each_waiting_message_goes_when_the_chat_goes_away(
    tmp_path, monkeypatch, how, mode
):
    typed_waits, told_it_is_lost, in_the_bell = _WHERE_IT_GOES[how]
    state = _state(tmp_path, monkeypatch)
    state.subagents = MagicMock()
    log = state.conversation_log
    slot = state.get_or_create_slot("s1", memory_mode=mode)
    key = slot_history_key(slot)
    slot.append("user", "explain the plan", "msg msg-u")
    await chat_handlers.save_slot_off_loop(state, slot)
    turn = slot.task = asyncio.ensure_future(asyncio.Event().wait())
    slot.queue_append(_WAITING)
    await _queue_program_messages(state, slot)
    slot._pending_synthesis = True
    launched: list[str] = []

    async def clear(_state, _slot):
        return chat_runner.SYNTHESIS_CLEAR

    async def the_turn_ends_as_the_close_begins(closing, _name):
        turn.cancel()
        await chat_runner._finish_queue_cycle(state, closing)
        return True

    monkeypatch.setattr(chat_runner, "synthesis_fire_verdict", clear)
    monkeypatch.setattr(
        chat_runner, "_launch_synthesis", lambda _state, closing: launched.append(closing.key)
    )
    monkeypatch.setattr(
        chat_handlers, "_await_guarded_history_write", the_turn_ends_as_the_close_begins
    )
    flushed = chat_handlers._drain_file_changes_flush
    settled = chat_handlers._await_takeover_ordering_settled
    opening: list[asyncio.Task] = []
    open_waits = asyncio.Event()

    async def the_open_waits(*args):
        open_waits.set()
        return await settled(*args)

    monkeypatch.setattr(chat_handlers, "_await_takeover_ordering_settled", the_open_waits)
    # An open answers ``resume_conflict`` to a close of its own instant, and the two share
    # one on a clock as coarse as Windows' (``close_before_resume``).
    stamp = chat_handlers.note_slot_closed
    monkeypatch.setattr(chat_handlers, "note_slot_closed", lambda *args: stamp(*args) - 60.0)

    async with TestClient(TestServer(_make_app(state))) as http:

        async def open_it():
            answer = await http.post("/api/chat/slots/s1/resume", json={"name": "s1", "key": key})
            assert answer.status == 200, await answer.text()

        async def in_the_close(closing):
            await flushed(closing)
            if how.startswith("sent into"):
                state.get_or_create_slot("s1", memory_mode=mode)
            elif how == "opened during the close":
                # An open waits for the close's save, so the close goes on once it waits.
                opening.append(asyncio.create_task(open_it()))
                await await_until(open_waits, what="the open reaching the close's save")
            elif how.startswith("deleted during"):
                log.delete_session(key)

        monkeypatch.setattr(chat_handlers, "_drain_file_changes_flush", in_the_close)
        if how == "deleted":
            claim = _capture_history_delete_claim(state, key)
            log.delete_session(key)
            await _remove_slot_for_history_key(state, key, delete_claim=claim)
        elif "bulk" in how:
            turn.cancel()
            await _over(turn)
            slot.created_at = "2020-01-01T00:00:00+00:00"
            for row in slot.messages:
                row["ts"] = slot.created_at
            assert (await chat_handlers.api_chat_slots_cleanup(_Req(state, "s1"))).status == 200
        else:
            await chat_handlers.close_slot(state, slot, "s1")
        if how == "closed, then opened":
            await open_it()
        for opened in opening:
            await await_until(opened, what="the chat open again")

    await _over(turn)
    now = state.get_slot("s1")
    assert now is not slot
    assert (now is not None) == ("opened" in how or "sent into" in how)
    assert now is None or (now.task is None and not launched)
    assert slot.task in (None, turn) and launched == []
    saved = log._read_metadata(key).get("queued_prompts", []) if log.has_log(key) else []
    waits = _waiting(now) if now is not None else [q["content"] for q in saved]
    assert waits == ([_WAITING] if typed_waits else [])
    assert log.has_log(key) == (not how.startswith("deleted"))
    lost = [n for n in state._notification_log if "Queued prompts lost" in n["title"]]
    assert len(lost) == told_it_is_lost
    notes = _closed_notes(state)
    assert [(n["title"].split(":")[0], n["body"]) for n in notes] == (
        _PROGRAM_NOTES if in_the_bell else []
    )
    assert {bool(n.get("restricted")) for n in notes} <= {mode == "incognito"}


async def test_an_edited_program_message_keeps_its_whole_text(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.task = asyncio.ensure_future(asyncio.Event().wait())
    await _queue_program_messages(state, slot)
    for item in slot._queue:
        item["content"] = "my own\n\nwords"

    await chat_handlers.close_slot(state, slot, "s1")

    assert [n["body"] for n in _closed_notes(state)] == ["my own\n\nwords"] * 3


async def test_a_closing_chat_starts_no_summary_of_its_sub_agents(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    state.subagents = MagicMock()
    slot = state.get_or_create_slot("s1")
    slot._pending_synthesis = True
    launched: list[str] = []

    async def clear(_state, _slot):
        return chat_runner.SYNTHESIS_CLEAR

    monkeypatch.setattr(chat_runner, "synthesis_fire_verdict", clear)
    monkeypatch.setattr(
        chat_runner, "_launch_synthesis", lambda _state, closing: launched.append(closing.key)
    )
    slot.begin_close()
    await chat_runner._finish_queue_cycle(state, slot)
    await chat_runner._run_pending_synthesis(state, slot)

    assert launched == []
    assert slot.task is None
    assert slot._pending_synthesis, "a close that fails still owes the summary"


async def test_a_refused_close_asks_for_the_held_summary_again(tmp_path, monkeypatch):
    """The turn ended while the close was still deciding, and the queue is empty."""
    state = _state(tmp_path, monkeypatch)
    state.subagents = MagicMock()
    slot = state.get_or_create_slot("s1")
    slot._pending_synthesis = True
    launched = asyncio.Event()

    async def clear(_state, _slot):
        return chat_runner.SYNTHESIS_CLEAR

    async def turn_ends_and_the_close_is_refused(closing, _name):
        await chat_runner._finish_queue_cycle(state, closing)
        assert not launched.is_set()
        return False

    monkeypatch.setattr(chat_runner, "_SYNTHESIS_RECHECK_SECS", 0)
    monkeypatch.setattr(chat_runner, "synthesis_fire_verdict", clear)
    monkeypatch.setattr(chat_runner, "_launch_synthesis", lambda *_args: launched.set())
    monkeypatch.setattr(
        chat_handlers, "_await_guarded_history_write", turn_ends_and_the_close_is_refused
    )
    with pytest.raises(chat_handlers.SlotCloseError):
        await chat_handlers.close_slot(state, slot, "s1")

    assert state.get_slot("s1") is slot
    await await_until(launched, what="the held summary")


async def test_a_close_that_begins_while_the_next_message_is_being_chosen_holds_it(
    tmp_path, monkeypatch
):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.queue_append(_WAITING)

    from kiro_crew.dashboard import webhook_queue

    async def close_begins(_slot):
        slot.begin_close()
        return {}

    monkeypatch.setattr(webhook_queue, "read_connections", close_begins)

    assert await chat_runner._start_next_queued_turn(state, slot) is False
    assert slot.task is None
    assert _waiting(slot) == [_WAITING]
    assert _rows(slot) == []


@pytest.mark.parametrize("sender", ["a person", "backup", "ci", "planner"])
async def test_a_close_that_fails_lets_the_queue_run(tmp_path, monkeypatch, sender):
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    if sender == "a person":
        slot.queue_append(_WAITING)
    else:
        await _queue_program_messages(state, slot, only=sender)
    (waiting,) = _waiting(slot)

    async def save_fails(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", save_fails)
    async with TestClient(TestServer(_make_app(state))) as http:
        assert (await http.delete("/api/chat/slots/s1")).status == 500
        await _over(turn)
        assert state.get_slot("s1") is slot
        await async_wait_until(lambda: slot.task is not turn and not slot._queue)

    assert waiting in [m["content"] for m in slot.messages]
    assert _closed_notes(state) == []
    slot.task.cancel()
    await _over(slot.task)


async def test_the_queue_of_a_failed_close_waits_for_the_turn_to_end(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.queue_append(_WAITING)
    release = asyncio.Event()
    slot.task = asyncio.ensure_future(release.wait())
    drained: list[tuple[list[str], bool]] = []

    async def drain(_state, keys):
        drained.append((keys, slot.task.done()))

    monkeypatch.setattr(chat_runner, "_drain_parked_queues", drain)
    slot.begin_close()
    slot_close_handoff._reopen_after_failed_close(state, slot)
    (follow_up,) = state._background_tasks
    assert not slot.is_closing
    release.set()
    await await_until(follow_up, what="follow-up drain")

    assert drained == [(["s1"], True)]


async def test_another_close_still_at_work_keeps_the_queue(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.queue_append(_WAITING)
    slot.begin_close()
    slot.begin_close()

    slot_close_handoff._reopen_after_failed_close(state, slot)

    assert slot.is_closing
    assert not state._background_tasks


async def test_deleting_a_busy_chat_starts_nothing_and_its_file_stays_gone(tmp_path, monkeypatch):
    state, slot, turn = await _busy_with_one_waiting(tmp_path, monkeypatch)
    key = slot_history_key(slot)
    log = state.conversation_log
    claim = _capture_history_delete_claim(state, key)
    log.delete_session(key)

    await _remove_slot_for_history_key(state, key, delete_claim=claim)
    await _over(turn)

    assert state.get_slot("s1") is None
    assert slot.task in (None, turn), "the deleted chat started another turn"
    assert _waiting(slot) == [_WAITING]
    assert not log.has_log(key)
