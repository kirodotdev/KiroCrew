"""A message that a closed chat never ran, and that its saved queue does not hold.

Each one ends in exactly one place. It rings the bell with its whole text, unless its
sender was cut off, and nothing runs it later.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from conftest_resets_slot_close import _no_closing_chat_carried
from test_chat_close_interrupts_turn import _start_turn, _state
from test_webhook_inbox_restart import (
    busy_chat,
    desk_fixture,
    life_fixture,
    waiting,
    wired_fixture,
)
from webhook_connection_helpers import add_bot

from kiro_crew import webhooks
from kiro_crew.dashboard import chat_handlers, slot_close_handoff, webhook_inbox, webhook_queue
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_STEER_META,
    CRON_NOTIFICATION_KIND,
)
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.dashboard.slot_queue_repository import MAX_DURABLE_QUEUE_BYTES
from kiro_crew.dashboard.slot_registry import SlotRegistry
from kiro_crew.dashboard.state import _load_notifications, _rewrite_notifications
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT
from kiro_crew.notifications.bus import _MAX_BODY_LEN, payload_from_legacy
from kiro_crew.portable_events import worker
from kiro_crew.security.redaction_switch import always_scan
from kiro_crew.testing.wait import async_wait_until, await_until

__all__ = ["desk_fixture", "life_fixture", "wired_fixture"]

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(60)]


def _notes(state) -> list[dict]:
    return [n for n in state._notification_log if "was closed before" in n["title"]]


def _bell(state) -> list[str]:
    return [n["body"] for n in _notes(state)]


async def test_a_webhook_message_in_the_bell_does_not_run_after_a_restart(desk, life):
    """The gateway stops before the inbox looks at the closed chat again. A Bot's own
    thread is the chat that every wake opens again."""
    add_bot("code-reviewer")
    made = await desk.connect("bot", "code-reviewer")
    first = await life.start()
    desk.agent.hold = True
    assert (await desk.send(made["token"], "build-7 failed"))[1]["status"] == "started"
    await async_wait_until(lambda: desk.agent.prompts)
    [slot] = [s for s in desk.state._slots.values() if s.running]
    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "queued"
    for look in first._tasks.values():
        look.cancel()

    await chat_handlers.close_slot(desk.state, slot, slot.key)
    assert _bell(desk.state) == ["build-8 failed"]
    await life.die(slot)
    inbox = await life.start()
    await async_wait_until(lambda: not waiting(inbox, slot))
    if (opened := desk.state.get_slot(slot.key)) is not None:
        await desk.quiet(opened)

    assert len(desk.agent.prompts) == 1
    assert _bell(desk.state) == ["build-8 failed"]


async def test_a_message_of_an_ended_connection_does_not_ring(desk, monkeypatch):
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.send(made["token"], "build-7 failed")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "queued"
    monkeypatch.setattr(webhooks, "token_expired", lambda *_args: True)

    await chat_handlers.close_slot(desk.state, slot, slot.key)

    assert _bell(desk.state) == []
    assert len(desk.agent.prompts) == 1


async def test_a_waiting_webhook_message_cannot_be_edited(desk):
    """So its frame is always the one the gateway wrote, and the bell can take it off."""
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.send(made["token"], "build-7 failed")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(made["token"], "build-8 failed")
    [card] = slot._queue

    edit = await desk.client.patch(
        f"/api/chat/slots/{slot.key}/queue/{card['id']}", json={"content": "build-9 failed"}
    )

    assert edit.status == 404
    assert "build-8 failed" in card["content"]


async def test_a_typed_message_too_long_for_the_saved_queue_rings_whole(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    long_text = "".join(f"line {n}\n" for n in range(6000)).strip()
    slot.queue_append(long_text)
    slot.queue_append("short")

    await chat_handlers.close_slot(state, slot, "s1")
    await await_until(asyncio.gather(turn, return_exceptions=True), what="turn over")

    saved = state.conversation_log._read_metadata("dashboard:s1")["queued_prompts"]
    assert [q["content"] for q in saved] == ["short"]
    assert "".join(_bell(state)) == long_text


@pytest.mark.parametrize("sender", ["a person", "a job"])
async def test_a_message_the_turn_gives_back_after_the_close_rings(tmp_path, monkeypatch, sender):
    """The cancelled turn outlives the close and gives its unread steer back at its end."""
    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "explain the plan", "msg msg-u")
    let_go = asyncio.Event()

    async def a_turn_that_ends_late():
        while not let_go.is_set():
            try:
                await let_go.wait()
            except asyncio.CancelledError:
                pass
        await chat_runner._hand_off_queue(state, slot, drain=True, allow_automatic_successor=True)

    slot.task = turn = asyncio.ensure_future(a_turn_that_ends_late())
    await asyncio.sleep(0)
    slot._pending_steers.append("use the other file")
    if sender == "a job":
        slot._steer_admissions["use the other file"] = {
            chat_runner.WIRE_AUTOMATION_META_KEY: "backup"
        }

    await chat_handlers.close_slot(state, slot, "s1")
    assert _bell(state) == []
    let_go.set()
    await await_until(turn, what="the late end of the turn")
    await async_wait_until(lambda: not state._background_tasks)

    assert _bell(state) == ["use the other file"]
    assert slot.task is turn or slot.task is None


async def test_a_message_too_long_to_save_rings_when_the_chat_is_handed_over(tmp_path, monkeypatch):
    """The hand-over reports the short message as lost, and no word of the long one."""
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    long_text = "x" * MAX_DURABLE_QUEUE_BYTES
    slot.queue_append(long_text)
    slot.queue_append("short")
    flushed = chat_handlers._drain_file_changes_flush

    async def sent_into_during_the_close(closing):
        await flushed(closing)
        state.get_or_create_slot("s1")

    monkeypatch.setattr(chat_handlers, "_drain_file_changes_flush", sent_into_during_the_close)
    await chat_handlers.close_slot(state, slot, "s1")
    await await_until(asyncio.gather(turn, return_exceptions=True), what="turn over")

    assert state.get_slot("s1") is not slot
    assert "".join(_bell(state)) == long_text
    lost = [n for n in state._notification_log if "Queued prompts lost" in n["title"]]
    assert [n["count"] for n in lost] == [1]


async def test_a_message_that_both_looks_see_rings_once(tmp_path, monkeypatch):
    """The second look, when the turn ends, rings only what came back since the first."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "explain the plan", "msg msg-u")  # a chat with no row saves no queue
    let_go = asyncio.Event()

    async def a_turn_that_ends_late():
        while not let_go.is_set():
            try:
                await let_go.wait()
            except asyncio.CancelledError:
                pass
        slot.queue_insert(0, "use the other file")
        slot.queue_insert(0, "wake up", meta={AUTOMATION_STEER_META: {"cycle": 1}})

    slot.task = turn = asyncio.ensure_future(a_turn_that_ends_late())
    await asyncio.sleep(0)
    slot.queue_append("backup is done", kind=CRON_NOTIFICATION_KIND)
    slot.queue_append("saved")

    await chat_handlers.close_slot(state, slot, "s1")
    assert _bell(state) == ["backup is done"]
    let_go.set()
    await await_until(turn, what="the late end of the turn")
    await async_wait_until(lambda: not state._background_tasks)

    assert len(slot._queue) == 4
    assert _bell(state) == ["backup is done", "use the other file"]


async def test_a_message_given_back_right_after_the_save_rings(tmp_path, monkeypatch):
    """The saved line, not the queue in memory, tells which messages the save took."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "explain the plan", "msg msg-u")
    slot.queue_append("saved")
    save = chat_handlers.save_slot_off_loop

    async def then_a_steer_comes_back(*args, **kwargs):
        saved = await save(*args, **kwargs)
        slot.queue_insert(0, "use the other file")
        return saved

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", then_a_steer_comes_back)
    await chat_handlers.close_slot(state, slot, "s1")

    saved = state.conversation_log._read_metadata("dashboard:s1")["queued_prompts"]
    assert [q["content"] for q in saved] == ["saved"]
    assert _bell(state) == ["use the other file"]


async def test_a_drop_that_the_inbox_cannot_write_still_rings(desk, life, monkeypatch):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    tried: list[str] = []

    def disk_full(_chat, delivery_id):
        tried.append(delivery_id)
        raise OSError("disk full")

    monkeypatch.setattr(inbox._drops, "drop", disk_full)
    for look in inbox._tasks.values():
        look.cancel()

    await chat_handlers.close_slot(desk.state, slot, slot.key)

    assert len(tried) == 1
    assert _bell(desk.state) == ["build-8 failed"]


async def test_a_key_on_the_cut_between_two_notes_stays_in_one(tmp_path, monkeypatch):
    """A reader who gets each note redacted by itself never sees half a key."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    key = "AKIA" + "Z" * 16
    text = "word " * ((_MAX_BODY_LEN - 10) // 5) + f"{key} end"
    slot.queue_append(text, kind=CRON_NOTIFICATION_KIND)

    await chat_handlers.close_slot(state, slot, "s1")

    assert "".join(_bell(state)) == text
    assert [key in body for body in _bell(state)] == [False, True]


async def test_a_key_of_many_lines_on_the_cut_is_redacted_whole(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    line = "Qh4Tm2Vx9KpRc7Lw" * 4
    label = "RSA PRIVATE" + " KEY-----"
    pem = "\n".join([f"-----BEGIN {label}", *[line] * 20, f"-----END {label}"])
    filler = "word " * ((_MAX_BODY_LEN - 600) // 5)
    slot.queue_append(f"{filler}{pem} end", kind=CRON_NOTIFICATION_KIND)

    with always_scan():
        await chat_handlers.close_slot(state, slot, "s1")

    told = "".join(_bell(state))
    assert told.startswith(filler) and told.endswith(" end")
    assert line not in told


async def _stop_looking(inbox, slot) -> None:
    """The inbox looks at the chat only when the test makes it. Stopped between two looks:
    one cut short keeps its lease, and the next look would find nothing to take."""
    async with inbox._locks[slot.key]:
        for look in inbox._tasks.values():
            look.cancel()


def _bell_on_disk() -> list[str]:
    return [n["body"] for n in _load_notifications() if "was closed before" in n["title"]]


async def _restarted(desk, life, slot):
    """The next gateway life, once it has settled what the last one left."""
    await life.die(slot)
    inbox = await life.start()
    await async_wait_until(lambda: not waiting(inbox, slot))
    if (opened := desk.state.get_slot(slot.key)) is not None:
        await desk.quiet(opened)


def _stop_before_the_drop(monkeypatch) -> list[list[str]]:
    """The gateway stops between the bell and the drop; what the bell's file held then."""
    on_disk: list[list[str]] = []

    async def stopped(_chat, _delivery_id):
        on_disk.append(_bell_on_disk())
        raise RuntimeError("the gateway stopped here")

    monkeypatch.setattr(webhook_inbox, "drop_card", stopped)
    return on_disk


async def test_a_stop_between_the_bell_and_the_drop_loses_and_runs_nothing(desk, life, monkeypatch):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    await _stop_looking(inbox, slot)
    on_disk = _stop_before_the_drop(monkeypatch)

    with always_scan():  # the bell redacts a note's key too, and the inbox must still know it
        await chat_handlers.close_slot(desk.state, slot, slot.key)

    assert on_disk == [["build-8 failed"]]
    await _restarted(desk, life, slot)
    assert len(desk.agent.prompts) == 1
    assert _bell(desk.state) == _bell_on_disk() == ["build-8 failed"]


async def test_a_bell_that_cannot_be_written_records_no_drop(desk, life, monkeypatch):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    await _stop_looking(inbox, slot)
    dropped: list[str] = []
    monkeypatch.setattr(
        inbox._drops, "drop", lambda _chat, delivery_id: dropped.append(delivery_id)
    )
    bell = desk.state._notification_coordinator
    monkeypatch.setattr(bell, "_rewrite_all", lambda _rows: False)
    monkeypatch.setattr(bell, "_persist_one", lambda _note: False)

    await chat_handlers.close_slot(desk.state, slot, slot.key)

    assert dropped == []
    assert _bell(desk.state) == ["build-8 failed"]


async def test_a_chat_deleted_while_the_bell_refuses_its_note_rings_nothing(
    desk, life, monkeypatch
):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    await _stop_looking(inbox, slot)

    def deleted_meanwhile(_rows):
        desk.state.conversation_log._path(slot_history_key(slot)).unlink()
        return False

    monkeypatch.setattr(desk.state._notification_coordinator, "_rewrite_all", deleted_meanwhile)
    await chat_handlers.close_slot(desk.state, slot, slot.key)

    assert _bell(desk.state) == []
    assert not slot_close_handoff.close_at_work(slot.key)


async def test_the_missing_part_of_a_message_is_added_after_a_restart(desk, life, monkeypatch):
    """A stop between the writes of two parts. The message waits while the bell's file
    refuses the second part, and never runs."""
    text = "".join(f"line {n}\n" for n in range(3000)).strip()
    slot, _, inbox = await busy_chat(desk, life, text)
    await _stop_looking(inbox, slot)
    _stop_before_the_drop(monkeypatch)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    first, second = _notes(desk.state)
    desk.state._notification_log.remove(second)
    _rewrite_notifications(desk.state._notification_log)
    bell, refused = desk.state._notification_coordinator, []
    write = bell._rewrite_all
    monkeypatch.setattr(bell, "_rewrite_all", lambda rows: refused.append(rows))

    await life.die(slot)
    inbox = await life.start()
    await async_wait_until(lambda: len(refused) > 1)
    assert waiting(inbox, slot) == 1
    assert _notes(desk.state) == [first]
    monkeypatch.setattr(bell, "_rewrite_all", write)
    await async_wait_until(lambda: not waiting(inbox, slot))

    assert len(desk.agent.prompts) == 1
    assert "".join(_bell(desk.state)) == "".join(_bell_on_disk()) == text
    assert len(_notes(desk.state)) == 2


async def test_the_inbox_leaves_a_message_alone_until_the_close_has_rung(desk, life, monkeypatch):
    """Settled before the bell holds it, a stop right then would lose the message."""
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    await _stop_looking(inbox, slot)
    looks: list[bool | None] = []
    save = chat_handlers.save_slot_off_loop

    async def looked_at_during_the_save(*args, **kwargs):
        # A hand-over can end the close's takeover watch before its last save.
        monkeypatch.setattr(SlotRegistry, "takeover_ordering_pending", lambda *_args: False)
        looks.append(await inbox._dispatch(slot.key))
        return await save(*args, **kwargs)

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", looked_at_during_the_save)
    bell = desk.state._notification_coordinator
    write, writing, go_on = bell._rewrite_all, threading.Event(), threading.Event()

    def held_write(rows):
        writing.set()
        return go_on.wait(30) and write(rows)

    monkeypatch.setattr(bell, "_rewrite_all", held_write)
    closing = asyncio.create_task(chat_handlers.close_slot(desk.state, slot, slot.key))
    try:
        await async_wait_until(lambda: writing.is_set() or closing.done())
        looks.append(await inbox._dispatch(slot.key))
        polled_soon = slot.key in inbox._waiting
    finally:
        go_on.set()
        await await_until(closing, what="the close")

    assert looks == [False, False] and polled_soon
    assert await inbox._dispatch(slot.key) is True
    assert waiting(inbox, slot) == 0
    assert len(desk.agent.prompts) == 1
    assert _bell(desk.state) == ["build-8 failed"]


async def test_every_message_the_inbox_keeps_for_a_closed_chat_rings_once(desk, life):
    """Only one waits in the chat's own queue; the inbox tells the others itself."""
    texts = ["build-8 failed", "build-9 failed", "build-10 failed"]
    slot, _, inbox = await busy_chat(desk, life, *texts)

    await chat_handlers.close_slot(desk.state, slot, slot.key)
    await async_wait_until(lambda: not waiting(inbox, slot))

    assert _bell(desk.state) == _bell_on_disk() == texts
    await _restarted(desk, life, slot)
    assert _bell(desk.state) == texts
    assert len(desk.agent.prompts) == 1


async def test_the_inbox_keeps_a_closed_chats_message_until_the_bell_is_written(
    desk, life, monkeypatch
):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    await _stop_looking(inbox, slot)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    assert await inbox._dispatch(slot.key) is True
    bell = desk.state._notification_coordinator
    write = bell._rewrite_all
    monkeypatch.setattr(bell, "_rewrite_all", lambda _rows: False)

    assert await inbox._dispatch(slot.key) is False
    assert waiting(inbox, slot) == 1
    monkeypatch.setattr(bell, "_rewrite_all", write)
    assert await inbox._dispatch(slot.key) is True

    assert waiting(inbox, slot) == 0
    assert _bell(desk.state) == _bell_on_disk() == ["build-8 failed", "build-9 failed"]


async def test_the_inbox_rings_nothing_for_a_deleted_chat(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    await _stop_looking(inbox, slot)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    desk.state.conversation_log._path(slot_history_key(slot)).unlink()
    assert await inbox._dispatch(slot.key) is True
    assert await inbox._dispatch(slot.key) is True

    assert waiting(inbox, slot) == 0
    assert _bell(desk.state) == ["build-8 failed"]


def _raise_unreadable(*_args, **_kwargs):
    raise PermissionError("the file is held")


@pytest.mark.parametrize(
    ("fault", "rows"),
    [
        ("unreadable once", "first line only"),
        ("unreadable once", "rows too"),
        ("blank first line", ""),
        ("damaged first line", ""),
    ],
)
async def test_the_inbox_keeps_a_message_while_the_chats_file_does_not_say_closed(
    desk, life, monkeypatch, fault, rows
):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    await _stop_looking(inbox, slot)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    assert await inbox._dispatch(slot.key) is True
    log = desk.state.conversation_log
    path = log._path(slot_history_key(slot))
    port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
    with monkeypatch.context() as patch:
        if fault == "unreadable once":
            unreadable = ({}, METADATA_LINE_TRANSIENT)
            patch.setattr(log, "_read_metadata_state", lambda _key: unreadable)
            if rows == "rows too":
                patch.setattr(log, "read_newest_first", _raise_unreadable)
        else:
            first = b"\n" if fault == "blank first line" else b"{broken\n"
            path.write_bytes(first + path.read_bytes().split(b"\n", 1)[1])
        for _ in range(worker.MAX_TRIES + 1):
            await inbox._dispatch(slot.key)

    assert _bell(desk.state) == ["build-8 failed"]
    [box] = port.backlog()["inboxes"]
    if fault == "unreadable once":
        # No failed delivery is counted, so it is told as soon as the file can be read.
        assert (box["waiting"], box["parked"]) == (1, 0)
        assert await inbox._dispatch(slot.key) is True
        assert _bell(desk.state) == ["build-8 failed", "build-9 failed"]
    else:
        assert (box["waiting"], box["parked"]) == (0, 1)


async def test_a_message_the_chat_already_took_does_not_ring_after_its_close(
    desk, life, monkeypatch
):
    """Its inbox entry outlived the turn: the acknowledgement was lost before a restart."""
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    await _stop_looking(inbox, slot)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    assert await inbox._dispatch(slot.key) is True
    ids = []

    async def look(_slot_key, message):
        ids.append(message.event["id"])
        return worker.NotNow("only looked at")

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "_receive", look)
        await inbox._dispatch(slot.key)
    [left] = ids
    log = desk.state.conversation_log
    with open(log._path(slot_history_key(slot)), "a", encoding="utf-8") as f:
        row = {"role": "inject", "content": "build-9 failed", "meta": {DELIVERY_ID_META_KEY: left}}
        f.write(json.dumps(row) + "\n")

    assert await inbox._dispatch(slot.key) is True

    assert waiting(inbox, slot) == 0
    assert _bell(desk.state) == ["build-8 failed"]


async def test_a_close_that_a_test_cut_short_is_forgotten_before_and_after_each_test():
    slot_close_handoff._closing_chats["s1"] += 1
    guard = _no_closing_chat_carried()
    next(guard)
    at_setup = slot_close_handoff.close_at_work("s1")
    slot_close_handoff._closing_chats["s1"] += 1
    next(guard, None)
    assert (at_setup, slot_close_handoff.close_at_work("s1")) == (False, False)


async def test_a_chat_deleted_during_the_connection_read_rings_nothing(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    slot.queue_append("backup is done", kind=CRON_NOTIFICATION_KIND)
    read = webhook_queue.read_connections

    async def deleted_meanwhile(closing):
        found = await read(closing)
        state.conversation_log._path(slot_history_key(closing)).unlink()
        return found

    monkeypatch.setattr(webhook_queue, "read_connections", deleted_meanwhile)
    await chat_handlers.close_slot(state, slot, "s1")
    await await_until(asyncio.gather(turn, return_exceptions=True), what="turn over")

    assert _bell(state) == []


async def test_a_message_given_back_while_the_hand_over_counts_rings(tmp_path, monkeypatch):
    """The hand-over reports only the messages it counted before its read of the file."""
    state = _state(tmp_path, monkeypatch)
    slot, turn = await _start_turn(state, finish=False)
    slot.queue_append("short")
    flushed, save = chat_handlers._drain_file_changes_flush, chat_handlers.save_slot_off_loop
    log = state.conversation_log
    read = log.get_metadata_status

    async def sent_into_during_the_close(closing):
        await flushed(closing)
        state.get_or_create_slot("s1")

    def a_steer_comes_back(key):
        monkeypatch.setattr(log, "get_metadata_status", read)
        slot.queue_insert(0, "use the other file")
        return read(key)

    async def then_the_new_chat_goes(*args, **kwargs):
        saved = await save(*args, **kwargs)
        state._slots.pop("s1", None)
        monkeypatch.setattr(log, "get_metadata_status", a_steer_comes_back)
        return saved

    monkeypatch.setattr(chat_handlers, "_drain_file_changes_flush", sent_into_during_the_close)
    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", then_the_new_chat_goes)
    await chat_handlers.close_slot(state, slot, "s1")
    await await_until(asyncio.gather(turn, return_exceptions=True), what="turn over")

    assert [q["content"] for q in slot._queue] == ["use the other file", "short"]
    assert _bell(state) == ["use the other file"]


async def test_a_very_long_message_leaves_room_for_the_other_notes(tmp_path, monkeypatch):
    """Its first note says how much is missing, then starts where the message starts."""
    state = _state(tmp_path, monkeypatch)
    for number in range(150):
        state.notification_bus.push(payload_from_legacy("agent", f"older {number}", "", {}))
    slot = state.get_or_create_slot("s1")
    text = "the start " + "word " * 820_000
    slot.queue_append(text)
    slot.queue_append("backup is done", kind=CRON_NOTIFICATION_KIND)

    await chat_handlers.close_slot(state, slot, "s1")

    first, *others, short = _bell(state)
    assert short == "backup is done"
    assert len(others) + 1 == 20
    said, start = first.split("\n\n")
    assert start.startswith("the start word")
    kept = start + "".join(others)
    assert text.startswith(kept)
    assert f"{len(text) - len(kept)} characters" in said
    assert max(map(len, [first, *others])) <= _MAX_BODY_LEN
    older = [n["title"] for n in state._notification_log if n["title"].startswith("older")]
    assert older == [f"older {number}" for number in range(150)]


async def test_every_message_gets_a_note_before_the_rest_is_shared_in_order(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    for name in "abcdef":
        slot.queue_append(f"{name} " * 300_000, kind=CRON_NOTIFICATION_KIND)
    for number in range(10):
        slot.queue_append(f"backup {number} is done", kind=CRON_NOTIFICATION_KIND)

    await chat_handlers.close_slot(state, slot, "s1")

    told = _bell(state)
    assert [sum(body.endswith(f"{name} ") for body in told) for name in "abcdef"] == [
        20,
        20,
        20,
        20,
        9,
        1,
    ]
    assert told[90:] == [f"backup {number} is done" for number in range(10)]
    assert sum("characters of this message" in body for body in told) == 6


async def test_a_missing_part_of_a_cut_message_is_made_again_the_same(desk, life, monkeypatch):
    monkeypatch.setattr(slot_close_handoff, "MAX_NOTES_PER_MESSAGE", 2, raising=False)
    text = "".join(f"line {n}\n" for n in range(4300)).strip()
    slot, _, inbox = await busy_chat(desk, life, text)
    await _stop_looking(inbox, slot)
    _stop_before_the_drop(monkeypatch)
    await chat_handlers.close_slot(desk.state, slot, slot.key)
    told = _bell(desk.state)
    first, second = _notes(desk.state)
    assert "characters of this message" in first["body"].split("\n\n")[0]
    desk.state._notification_log.remove(first)
    _rewrite_notifications(desk.state._notification_log)

    await _restarted(desk, life, slot)

    assert len(desk.agent.prompts) == 1
    assert sorted(_bell(desk.state)) == sorted(_bell_on_disk()) == sorted(told)


async def test_more_messages_than_the_bell_takes_are_counted_in_one_note(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    long_text = "word " * (_MAX_BODY_LEN // 5)
    for number in range(130):
        text = long_text if number == 99 else f"backup {number} is done"
        slot.queue_append(text, kind=CRON_NOTIFICATION_KIND)

    await chat_handlers.close_slot(state, slot, "s1")

    told = _bell(state)
    assert told[:99] == [f"backup {number} is done" for number in range(99)]
    assert len(told) == 100
    said, start = told[99].rsplit("\n\n", 1)
    assert "30 more messages" in said
    assert f"{len(long_text) - len(start)} characters" in said
    assert long_text.startswith(start) and start
    assert len(told[99]) <= _MAX_BODY_LEN


async def test_a_full_bell_still_takes_what_the_turn_gives_back(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    let_go = asyncio.Event()

    async def a_turn_that_ends_late():
        while not let_go.is_set():
            try:
                await let_go.wait()
            except asyncio.CancelledError:
                pass
        slot.queue_insert(0, "use the other file")

    slot.task = turn = asyncio.ensure_future(a_turn_that_ends_late())
    await asyncio.sleep(0)
    for number in range(130):
        slot.queue_append(f"backup {number} is done", kind=CRON_NOTIFICATION_KIND)

    await chat_handlers.close_slot(state, slot, "s1")
    let_go.set()
    await await_until(turn, what="the late end of the turn")
    await async_wait_until(lambda: not state._background_tasks)

    assert len(_bell(state)) == 100
    assert _bell(state)[-1] == "use the other file"
