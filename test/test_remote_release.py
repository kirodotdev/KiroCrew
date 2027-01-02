"""Letting go what the end of a remote credential paused (``dashboard.remote_woken.clear``): the
owner's Resume and the Continue of one worker, and what may not be lost on the way to them."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import test_crew_pause_resume_first as paused_crew
import test_remote_woken as woken
from chat_test_helpers import _make_state
from test_crew_pause import _req
from test_remote_end_stages import _applied, _idle, _marked, _restart, kit
from test_remote_ended import _restarted, _state_of, _texts, _typed

from kiro_crew import crew_pause
from kiro_crew.dashboard import (
    chat_handlers,
    crew_pause_jobs,
    limit_continue,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import (
    mate_thread_wakes,
    remote_ended,
    remote_woken,
    webhook_inbox,
    webhook_wake_inbox,
)
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND
from kiro_crew.dashboard.handlers import crew_pause as handler
from kiro_crew.dashboard.handlers import members_thread
from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.subagent_manager import spawn_tree
from kiro_crew.taskq import TaskStoreUnavailable
from kiro_crew.testing.wait import async_wait_until

BOT, GRANT, NEW = woken.BOT, woken.GRANT, "member-ada--mem-two"
routes, ending, _store = woken.routes, woken.ending, woken._store
__all__ = ["kit"]  # a fixture, registered by the import


@pytest.fixture
def world(routes, tmp_path, monkeypatch):
    """The Bot is paused for an end that is over; the turn that w1 ran was the owner's."""
    state = _make_state(tmp_path)
    state.get_or_create_slot(BOT, agent="ada", mode="member")
    for key in ("w1", "w2"):
        state.get_or_create_slot(key)._created_by = BOT
    state._mate_wakes_taken_back = True
    monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "changed", lambda _state: 1)
    crew_pause.pause(BOT, ["w1", "w2"], ["w1"], owner_only=True)
    return state


async def _resume(state: Any) -> Any:
    return await handler.api_crew_resume(_req(state, BOT))


async def _continue(state: Any, key: str = "w1") -> Any:
    return await chat_handlers.api_chat_slot_continue(_req(state, key))


def _reload(text: str) -> None:
    """The next start of the gateway finds *text* in the pause file."""
    crew_pause._path().write_text(text)
    crew_pause._loaded_from = None
    crew_pause.load()


#: How each press lets go: the press, what writes the pause file for it, and a chat it lets go.
PRESSES = [(_resume, "resume", "w2"), (_continue, "release", "w1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "write", "key"), PRESSES)
async def test_a_late_arrival_is_off_the_disk_before_the_pause_is(
    routes, world, monkeypatch, press, write, key
) -> None:
    """One waits at the press, and one comes while the first leaves the disk. A gateway that dies
    before the pause file is written finds the whole pause again; after it, none."""
    files, steps, real, saved = [], [], getattr(crew_pause, write), remote_ended.saved
    slot = world.get_slot(key)
    slot.queue_append("from another session")

    def let_go(name: str) -> Any:
        steps.append("pause")
        files.append(crew_pause._path().read_text())
        assert _texts(slot) == [] and crew_pause.holds_turn(key)
        return real(name)

    async def looked(*args: Any) -> bool:
        files.append(crew_pause._path().read_text())
        done = await saved(*args)
        if key not in args[1]:
            return done  # the Bot's other chats, before the notice
        steps.append("saved")
        if steps == ["saved"]:
            slot.queue_append("and one more")
        return done

    monkeypatch.setattr(crew_pause, write, let_go)
    monkeypatch.setattr(remote_ended, "saved", looked)
    resp = await press(world)
    assert resp.status == 200 and _texts(slot) == []
    assert steps == ["saved", "saved", "pause"]
    told = [(meta["dropped"], meta["at_resume"]) for meta in routes.calls["notice"]]
    assert told == [(1, True), (1, True)]
    after = crew_pause._path().read_text()
    for text in files:
        _reload(text)
        rec = crew_pause.record(BOT)
        assert rec["owner_only"] is True and not rec["root_released"]
        assert (rec["held"], rec["stopped"]) == (["w1", "w2"], ["w1"])
    _reload(after)
    assert not crew_pause.holds_turn(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "write", "key"), PRESSES)
@pytest.mark.parametrize("full", ["the chat", "the pause"])
async def test_nothing_goes_on_while_a_write_fails(
    routes, world, monkeypatch, press, write, key, full
) -> None:
    """Of what was dropped, or of the pause. The owner presses again once the disk has room."""
    world.get_slot(key).queue_append("from another session")
    before, room = crew_pause.record(BOT), []
    saved, stores = remote_ended.saved, crew_pause.atomic_write

    async def looked(*args: Any) -> bool:
        return await saved(*args) and (full != "the chat" or bool(room))

    def store(*args: Any, **kwargs: Any) -> None:
        if full == "the pause" and not room:
            raise OSError("disk full")
        stores(*args, **kwargs)

    monkeypatch.setattr(remote_ended, "saved", looked)
    monkeypatch.setattr(crew_pause, "atomic_write", store)
    if full == "the chat":
        resp = await press(world)
        assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    else:
        with pytest.raises(OSError, match="disk full"):
            await press(world)
    assert crew_pause.record(BOT) == before and crew_pause.holds_turn(key)
    assert routes.calls["continue"] == routes.calls["drain"] == []
    _reload(crew_pause._path().read_text())
    assert crew_pause.record(BOT) == before
    room.append(1)
    assert (await press(world)).status == 200
    assert routes.calls["continue"] == ["w1"] and not crew_pause.holds_turn(key)
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
async def test_a_press_that_is_cut_off_leaves_it_to_the_next_to_say_what_went(
    routes, world, monkeypatch
) -> None:
    """Nobody knows yet that it is off the disk."""
    real = remote_ended.saved
    world.get_slot("w2").queue_append("from another session")
    waits = asyncio.Event()

    async def never(*_args: Any) -> bool:
        waits.set()
        return await asyncio.Future()

    monkeypatch.setattr(remote_ended, "saved", never)
    press = asyncio.ensure_future(_resume(world))
    await async_wait_until(waits.is_set)
    press.cancel()
    with pytest.raises(asyncio.CancelledError):
        await press
    assert routes.calls["notice"] == [] and crew_pause.root_paused(BOT)
    monkeypatch.setattr(remote_ended, "saved", real)
    assert (await _resume(world)).status == 200
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
async def test_a_worker_the_owner_continued_is_no_part_of_the_bots_resume(routes, world) -> None:
    assert (await _continue(world)).status == 200
    for key in ("w1", "w2"):
        world.get_slot(key).queue_append("from another session")
    assert (await _resume(world)).status == 200
    assert _texts(world.get_slot("w1")) == ["from another session"]
    assert _texts(world.get_slot("w2")) == []
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("press", [_resume, _continue])
@pytest.mark.parametrize("waits", ["typed", "typed before a restart", "sent before a restart"])
async def test_only_what_the_owner_sent_runs_by_itself(routes, world, press, waits) -> None:
    slot = world.get_slot("w1")
    if waits == "sent before a restart":
        slot.queue_append("the words")
    else:
        _typed(slot, "the words")
    if "restart" in waits:
        slot._queue[:] = _restarted(slot)._queue
    assert (await press(world)).status == 200
    # It waits as a card; the owner's own turn, which the end stopped, goes on.
    runs = waits == "typed"
    assert routes.calls["drain"] == (["w1"] if runs else [])
    assert routes.calls["continue"] == ([] if runs else ["w1"])
    assert _texts(slot) == ["the words"] and routes.calls["notice"] == []
    assert not any(one.get(remote_ended.RESTORED_SEND_CHOSEN_KEY) for one in slot._queue)


@pytest.mark.asyncio
@pytest.mark.parametrize("press", ["resume", "continue"])
@pytest.mark.parametrize("bot", ["there", "deleted", "deleted, and a new one has its name"])
@pytest.mark.parametrize("paused_by", ["the end", "the end, then the owner", "the owner"])
@pytest.mark.parametrize("worker", ["stopped", "idle"])
async def test_no_press_is_refused_over_a_card_from_before_a_restart(
    tmp_path, monkeypatch, press, bot, paused_by, worker
) -> None:
    """With the real Continue: a turn that a pause stopped reads as ended on purpose, and that
    must not refuse the press while what the owner typed during the pause waits as a card."""
    root, key = paused_crew.ROOT, paused_crew.KEY
    desk = paused_crew._desk(tmp_path, monkeypatch, key)
    desk.state._mate_wakes_taken_back = True
    if bot != "there":
        del desk.state._slots[root]
    if "new one" in bot:
        desk.state.get_or_create_slot("chat-heir")
        crew_pause.pause("chat-heir", [], [])
    desk.slot.append("system", "Stopped", "msg", meta={"kind": "stop_event"})
    _typed(desk.slot, "the words")
    desk.slot._queue[:] = _restarted(desk.slot)._queue
    for by in paused_by.split(", then "):
        stopped = [key] if worker == "stopped" else []
        crew_pause.pause(root, [key], stopped, **({"owner_only": True} if "end" in by else {}))
    if paused_by == "the owner" and (press, worker) == ("continue", "idle"):
        # As before this rule: only the Bot's Resume lets this one go.
        assert await paused_crew._press_continue(desk) == 409
        press = "resume"
    if press == "resume":
        assert (await paused_crew._resume(desk))["ok"] is True
    else:
        assert await paused_crew._press_continue(desk) == 200
    runs = worker == "stopped" or press == "continue"
    await async_wait_until(lambda: len(desk.turns) == runs and not desk.slot.running)
    assert not crew_pause.holds_turn(key)
    # A plain Pause sends the card in place of the turn it stopped; after an end it waits.
    sent = runs and paused_by == "the owner"
    assert ("the words" in "".join(desk.turns)) is sent
    assert _texts(desk.slot) == ([] if sent else ["the words"])
    assert crew_pause.root_paused("chat-heir") is ("new one" in bot)


def _cut_resume(desk: Any, *, paused_by: str, edit: Any = None, later: bool = False) -> None:
    """A Resume wrote the pause file and the gateway died before it handed the turn back. Two more
    starts: the first writes the file again, for another crew. *edit* changes what it finds."""
    root, key = paused_crew.ROOT, paused_crew.KEY
    desk.state._mate_wakes_taken_back = True
    desk.slot.queue_append("the words")
    desk.slot._queue[:] = _restarted(desk.slot)._queue
    how = {"owner_only": True} if paused_by == "the end" else {}
    crew_pause.pause(root, [key], [key], **how)
    crew_pause.resume(root)
    doc = json.loads(crew_pause._path().read_text())
    assert doc["resuming"] == {root: [key]} and "the words" not in json.dumps(doc)
    if edit is not None:
        edit(doc)
    _reload(json.dumps(doc))
    crew_pause.pause("chat-other", ["w9"], ["w9"])
    if later:
        crew_pause.pause(root, [key], [])
    _reload(crew_pause._path().read_text())
    assert crew_pause.record(root)["stopped"] == [key]


#: What a damaged file, or one from before the item, says of the cards that wait.
DAMAGED = {
    "whole": None,
    "missing": lambda doc: doc.pop("cards_wait", None),
    "no list": lambda doc: doc.update(cards_wait={"x": 1}),
    "no keys": lambda doc: doc.update(cards_wait=[7]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("press", ["resume", "continue"])
@pytest.mark.parametrize("item", DAMAGED)
@pytest.mark.parametrize("later", [False, True], ids=["", "paused again"])
async def test_a_resume_cut_by_a_restart_sends_no_card_the_owner_did_not_choose(
    tmp_path, monkeypatch, press, item, later
) -> None:
    desk = paused_crew._desk(tmp_path, monkeypatch, paused_crew.KEY)
    _cut_resume(desk, paused_by="the end", edit=DAMAGED[item], later=later)
    if press == "resume":
        assert (await paused_crew._resume(desk))["ok"] is True
    else:
        assert await paused_crew._press_continue(desk) == 200
    assert await paused_crew._settle(desk) == ["continued"]
    assert _texts(desk.slot) == ["the words"]
    assert not any(one.get(RESTORED_SEND_CHOSEN_KEY) for one in desk.slot._queue)
    # It is over: the owner's next Pause is an ordinary one.
    crew_pause.forget_root(paused_crew.ROOT)
    crew_pause.pause(paused_crew.ROOT, [paused_crew.KEY], [paused_crew.KEY])
    assert (await paused_crew._resume(desk))["ok"] is True
    assert (await paused_crew._settle(desk))[1:] == ["the words"]


@pytest.mark.asyncio
@pytest.mark.parametrize("press", ["resume", "continue"])
async def test_a_cut_resume_of_the_owners_own_pause_still_sends_its_card(
    tmp_path, monkeypatch, press
) -> None:
    desk = paused_crew._desk(tmp_path, monkeypatch, paused_crew.KEY)
    _cut_resume(desk, paused_by="the owner")
    if press == "resume":
        assert (await paused_crew._resume(desk))["ok"] is True
    else:
        assert await paused_crew._press_continue(desk) == 200
    assert await paused_crew._settle(desk) == ["the words"]


@pytest.mark.asyncio
@pytest.mark.parametrize("press", ["resume", "continue"])
async def test_a_press_that_was_refused_leaves_the_card_waiting(
    tmp_path, monkeypatch, press
) -> None:
    """The turn could not go on yet, so the pause holds it again, for the next press."""
    desk = paused_crew._desk(tmp_path, monkeypatch, paused_crew.KEY)
    _cut_resume(desk, paused_by="the end")
    real = chat_handlers.continue_slot_turn
    refuse = AsyncMock(side_effect=chat_handlers.SlotContinueRefusal("not now", "slot_stopping"))
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", refuse)
    if press == "resume":
        assert (await paused_crew._resume(desk))["failed"] == [paused_crew.KEY]
    else:
        assert await paused_crew._press_continue(desk) == 409
    _reload(crew_pause._path().read_text())
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", real)
    assert (await paused_crew._resume(desk))["ok"] is True
    assert await paused_crew._settle(desk) == ["continued"]
    assert _texts(desk.slot) == ["the words"]


@pytest.mark.asyncio
async def test_one_workers_continue_leaves_what_waits_for_the_others(routes, world) -> None:
    for key in (BOT, "w1", "w2"):
        world.get_slot(key).queue_append("from another session")
    mate_thread_wakes._user_actions(world)[BOT] = ["[User action] x"]
    assert (await _continue(world)).status == 200
    assert [_texts(world.get_slot(key)) for key in (BOT, "w1", "w2")] == [
        ["from another session"],
        [],
        ["from another session"],
    ]
    assert mate_thread_wakes._user_actions(world)[BOT] == ["[User action] x"]
    assert crew_pause.root_paused(BOT) and crew_pause.record(BOT)["held"] == ["w2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("press", [_resume, _continue])
async def test_nothing_goes_on_while_the_record_cannot_be_read(
    routes, world, monkeypatch, press
) -> None:
    monkeypatch.setattr(remote_woken, "_woken", None)
    resp = await press(world)
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    assert crew_pause.record(BOT)["held"] == ["w1", "w2"]
    remote_woken.load()
    assert (await press(world)).status == 200


@pytest.mark.asyncio
async def test_a_pause_of_the_owners_own_is_lifted_without_the_record(
    routes, world, monkeypatch
) -> None:
    crew_pause.forget_root(BOT)
    crew_pause.pause(BOT, ["w1"], ["w1"])
    monkeypatch.setattr(remote_woken, "_woken", None)
    assert (await _resume(world)).status == 200


@pytest.mark.asyncio
async def test_no_worker_goes_on_before_the_pause_of_an_end_is_written(
    routes, world, monkeypatch
) -> None:
    crew_pause.forget_root(BOT)
    woken._mark(monkeypatch, stage="ended")
    resp = await _continue(world)
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    assert routes.calls["continue"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", ["while the turns stop", "once the Bot is paused"])
async def test_what_the_owner_types_during_the_pause_outlasts_a_restart(
    kit, monkeypatch, dies
) -> None:
    """The gateway dies right after the message is on disk, before any other look at the queue."""
    chat = _ChatSlot(BOT)
    chat.queue_append("from another session")
    kit.slots[BOT]._queue = chat._queue
    await _marked(kit)
    await woken._run(kit)
    real, stops = handler._stop_reading_wake, []

    async def hangs(*_args: Any) -> Any:
        stops.append(1)
        return await asyncio.Future()

    if dies == "while the turns stop":
        monkeypatch.setattr(handler, "_stop_reading_wake", hangs)
        remote_woken.grant_ended(kit.state, GRANT)
        await async_wait_until(lambda: bool(stops))
    else:
        remote_woken.grant_ended(kit.state, GRANT)
        await async_wait_until(
            lambda: woken._stored()[BOT]["stage"] == "paused", ignoring=(PermissionError,)
        )
    assert crew_pause.holds_turn(BOT)
    await woken._stop(kit)
    if dies == "while the turns stop":
        assert _texts(chat) == ["from another session"]  # on disk still: it is void all the same
    _typed(chat, "the owner's words")
    kit.slots[BOT]._queue = _restarted(chat)._queue
    monkeypatch.setattr(handler, "_stop_reading_wake", real)
    await _restart(kit, monkeypatch)
    await _applied(kit)
    (left,) = kit.slots[BOT]._queue
    assert left["content"] == "the owner's words"
    assert RESTORED_SEND_CHOSEN_KEY not in left  # it waits until the owner sends it
    items = [one["text"] for meta in kit.calls["notice"] for one in meta.get("items", ())]
    assert items.count("from another session") == 1 and "the owner's words" not in items
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_kept_report_starts_no_turn_until_the_credential_is_known(kit, monkeypatch) -> None:
    """After a restart the record of grants cannot be read for a while."""
    await _marked(kit)
    _idle(kit)
    ends, flushed = dict(kit.grants.ends), []
    kit.grants.ends.clear()
    monkeypatch.setattr(
        mate_thread_wakes, "schedule_flush", lambda _state, key: flushed.append(key)
    )
    slot = kit.slots[BOT]
    await _restart(kit, monkeypatch)
    assert mate_thread_wakes.wake_held(kit.state, BOT, slot) is True  # before the first look
    looks = len(kit.looks)
    await async_wait_until(lambda: len(kit.looks) > looks + 1)
    assert mate_thread_wakes.wake_held(kit.state, BOT, slot) is True and flushed == []
    assert mate_thread_wakes.wake_held(kit.state, "other", kit.slots["other"]) is False
    kit.grants.ends.update(ends)
    await async_wait_until(lambda: flushed == [BOT])
    assert mate_thread_wakes.wake_held(kit.state, BOT, slot) is False
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_pause_file_that_cannot_be_read_is_no_deleted_bot(kit, monkeypatch) -> None:
    await _marked(kit)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: remote_woken._woken[BOT]["stage"] == remote_woken.PAUSED_BOT)
    real, tries = crew_pause.read_bytes_with_retry, []

    def read(*args: Any, **kwargs: Any) -> bytes:
        tries.append(1)
        if len(tries) < 5:
            raise OSError("busy")
        return real(*args, **kwargs)

    monkeypatch.setattr(crew_pause, "read_bytes_with_retry", read)
    stages: list[str] = []
    change = remote_woken._change

    def watched(root: str, *args: Any) -> None:
        stages.append("read" if len(tries) >= 5 else "blind")
        change(root, *args)

    monkeypatch.setattr(remote_woken, "_change", watched)
    await _restart(kit, monkeypatch)
    await _applied(kit)
    assert set(stages) == {"read"} and crew_pause.root_paused(BOT)
    await woken._stop(kit)


# ── what is counted, and named ───────────────────────────────────────────────


def test_each_click_is_a_piece_of_its_own(monkeypatch) -> None:
    from kiro_crew.dashboard.mate_user_actions import MAX_PENDING_LINES

    monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "changed", lambda _state: 1)
    monkeypatch.setattr(mate_thread_wakes, "is_crewmate_thread", lambda _slot: True)
    monkeypatch.setattr(mate_thread_wakes, "schedule_flush", lambda *_a: None)
    state, seen = _state_of(_ChatSlot(BOT)), []

    def press(times: int) -> None:
        for _ in range(times):
            assert mate_thread_wakes.queue_user_action(state, BOT, "[User action] yes")

    press(2)
    listed = remote_ended.waiting(state, [BOT], [BOT], [])
    press(1)
    again = remote_ended.waiting(state, [BOT], [BOT], [])
    assert again[:2] == listed and len(again) == 3  # asked again, the same pieces
    for times in (0, 1, MAX_PENDING_LINES + 2):  # the last time the oldest made room
        press(times)
        seen += remote_ended.drop_rest(state, [BOT], [BOT], [])
    assert len({one.ident for one in seen}) == len(seen) == 3 + 1 + MAX_PENDING_LINES + 2
    monkeypatch.setattr(remote_ended, "_START", "the next start")
    later = _state_of(_ChatSlot(BOT))
    mate_thread_wakes._user_actions(later)[BOT] = ["[User action] yes"]
    (one,) = remote_ended.waiting(later, [BOT], [BOT], [])
    assert one.ident not in {old.ident for old in seen}


def test_a_dropped_report_is_named_by_what_it_says() -> None:
    state = _state_of()
    mate_thread_wakes._pending(state)[BOT] = {
        "w1": {"title": "the worker", "reply": "the build is green"},
        "w2": {"title": "the other worker", "reply": ""},
    }
    texts = [one.text for one in remote_ended.waiting(state, [BOT], [], [])]
    assert texts == ["the build is green", "the other worker"]


@pytest.mark.asyncio
async def test_another_bots_webhook_does_not_hold_this_bot(monkeypatch) -> None:
    state = _state_of()
    state.flush_slot_now = lambda _slot: True

    async def stays(_chat: str, _delivery: str) -> bool:
        return False

    for module in (webhook_inbox, webhook_wake_inbox):
        monkeypatch.setattr(module, "drop_card", stays)
    remote_ended._webhooks(state).add(("member-eve", "d-1"))
    assert await remote_ended.saved(state, [BOT]) is True
    assert await remote_ended.saved(state, ["member-eve"]) is False


# ── the credential given back ────────────────────────────────────────────────


@pytest.fixture
def credential(tmp_path, monkeypatch):
    """A real record of grants with one credential, whose time is over; the Bot works for it."""
    audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(la, "sel", lambda: audit)
    monkeypatch.setattr(entry, "sel", lambda: audit)
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    now = time.time()
    monkeypatch.setattr(store, "_clock", lambda: now - 2 * 86400)
    terms = entry.EntryTerms("Phone", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE, days=1)
    grant = str(entry.create(store, terms, caller="owner")[0]["grant_id"])
    monkeypatch.setattr(store, "_clock", lambda: now)
    woken._mark(monkeypatch, grant=grant)
    monkeypatch.setattr(remote_woken, "_told", {})
    return store, grant


def _renew(store: Any, grant: str) -> Any:
    return entry.renew(store, grant, 30, caller="owner", keep_end=remote_woken.keep_end)


@pytest.mark.parametrize("breaks", ["before", "after", ""])
def test_a_renewal_writes_the_end_before_it_takes_the_old_time_away(
    credential, monkeypatch, breaks
) -> None:
    """It looks under the lock of the grants, so no time runs out between its look and its write."""
    store, grant = credential
    old = store._load()["grants"][grant]["expires_at"]
    full = Mock(side_effect=OSError("disk full"))
    if breaks:
        module, name = (
            (remote_woken, "atomic_write") if breaks == "before" else (entry, "write_audited")
        )
        monkeypatch.setattr(module, name, full)
        with pytest.raises(OSError):
            _renew(store, grant)
    else:
        assert _renew(store, grant) is not None
    assert (store._load()["grants"][grant]["expires_at"] == old) is bool(breaks)
    if breaks != "before":  # a gateway that starts now still stops the Bot
        row = woken._again(monkeypatch)[BOT]
        assert (row["stage"], row["why"]) == ("ended", "expired")


def test_nothing_is_given_back_while_the_grants_cannot_be_read(credential, monkeypatch) -> None:
    store, grant = credential
    monkeypatch.setattr(store, "grants", Mock(side_effect=OSError("busy")))
    with pytest.raises(OSError, match="busy"):
        remote_woken.keep_end(grant)


# ── the Bot's chat key ───────────────────────────────────────────────────────

PREVIOUS = {"member": "ada", "slot_key": BOT}


def _move() -> None:
    members_thread._bind_thread("ada", "ada", PREVIOUS, NEW, "two")


@pytest.mark.parametrize("stage", ["ended", "paused", "cleaned"])
def test_a_bot_keeps_its_chat_while_an_end_is_applied(monkeypatch, stage) -> None:
    bound: list[Any] = []
    monkeypatch.setattr(
        members_thread.members_mod, "write_dm_binding", lambda *_a, **kw: bound.append(kw)
    )
    woken._mark(monkeypatch, stage=stage)
    with pytest.raises(OSError):
        _move()
    assert bound == [] and set(remote_woken._woken) == {BOT}  # so a restart finds no half of it


@pytest.mark.parametrize("dies", ["before", "after"])
def test_a_move_cut_in_two_leaves_no_chat_of_the_bot_out(monkeypatch, dies) -> None:
    """The gateway dies at the write of the binding, before it or after it."""
    state, files = woken._gateway(), []
    woken._mark(monkeypatch)

    def binding(*_a: Any, **_kw: Any) -> None:
        files.append(remote_woken._path().read_text())

    monkeypatch.setattr(members_thread.members_mod, "write_dm_binding", binding)
    _move()
    if dies == "after":
        files[:] = [remote_woken._path().read_text()]
    remote_woken._path().write_text(files[0])
    woken._again(monkeypatch)
    assert remote_woken.limited(state, "dashboard:w1") is True
    remote_woken._tell(GRANT, "")
    assert remote_woken.ending(BOT) and remote_woken.ending(NEW)  # whichever is bound now
    assert {BOT, NEW} == set(remote_woken._chats(next(iter(remote_woken._woken))))


@pytest.mark.asyncio
async def test_the_end_after_a_cut_move_holds_the_chat_the_bot_still_has(kit, monkeypatch) -> None:
    """The record names the new chat, and the gateway died before the binding did."""
    await _marked(kit)
    await asyncio.to_thread(remote_woken.moved, BOT, NEW)
    _idle(kit)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await _applied(kit)
    assert crew_pause.root_paused(NEW) and crew_pause.holds_turn(BOT)
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_wake_after_a_cut_move_makes_no_second_record(monkeypatch) -> None:
    woken._grants(monkeypatch)
    woken._mark(monkeypatch)
    monkeypatch.setattr(remote_woken, "_woken", {NEW: {**woken.FRESH, "was": [BOT]}})
    state = woken._gateway()
    assert await remote_woken.mark(state, BOT, "grt_two", 0) is True
    ((root, row),) = remote_woken._woken.items()
    assert (root, row["was"], row["grant"]) == (NEW, [BOT], "grt_two")


@pytest.mark.asyncio
@pytest.mark.parametrize("left", ["sub-agent", "job", "unknown"])
async def test_another_bot_waits_for_all_that_the_old_ones_workers_left(monkeypatch, left) -> None:
    """w2's turn is over. What it started is not."""
    state = woken._gateway(
        rows=[woken._row("w1", created_by=BOT), woken._row("w2", created_by="w1")]
    )
    woken._mark(monkeypatch)
    runs = [True]

    async def tree(_manager: Any, root: str) -> set[str]:
        if runs and left == "unknown":
            raise TaskStoreUnavailable("busy")
        return {"a9"} if runs and left == "sub-agent" and root == "dashboard:w2" else set()

    monkeypatch.setattr(spawn_tree, "tree_at_work", tree)
    monkeypatch.setattr(crew_pause_jobs, "_provider", lambda _state, slot: slot.key)
    monkeypatch.setattr(
        crew_pause_jobs, "_running_jobs", lambda key: runs if left == "job" and key == "w2" else []
    )
    if left == "unknown":  # its caller refuses the new Bot then, too
        with pytest.raises(TaskStoreUnavailable):
            await remote_woken.retire(state, BOT)
    else:
        assert await remote_woken.retire(state, BOT) is False
    assert BOT in remote_woken._woken
    runs.clear()
    assert await remote_woken.retire(state, BOT) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", [BOT, "member-ada--mem-old"], ids=["its chat", "the one before"])
@pytest.mark.parametrize("left", ["turn", "cut turn", "message", "report", "summary", "limit"])
async def test_another_bot_waits_for_what_still_starts_a_turn_in_an_old_worker(
    monkeypatch, left, chat
) -> None:
    """In a worker of the chat the Bot has, and in one of a chat it had before."""
    state = woken._gateway(rows=[woken._row("w1", created_by=chat)])
    woken._mark(monkeypatch, was=["member-ada--mem-old"])
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value=set()))
    worker = state.get_slot("w1")
    state._boot_resume_held, armed = [], dict[str, str]()
    monkeypatch.setattr(limit_continue, "armed_resume_iso", lambda slot: armed.get(slot.key))
    entry = {"id": "q1", "content": "from another session"}
    if left == "cut turn":  # the resume after a restart holds it until the credential is known
        state._boot_resume_held = ["w1"]
    elif left == "limit":
        armed["w1"] = "2027-01-01T00:00:00+00:00"
    elif left == "summary":
        worker._pending_synthesis = True
    elif left == "turn":
        worker.running = True
    else:
        worker._queue = [entry | ({"kind": SUBAGENT_COMPLETION_KIND} if left == "report" else {})]
    assert await remote_woken.retire(state, BOT) is False and BOT in remote_woken._woken
    state._boot_resume_held, worker._queue = [], []
    worker.running = worker._pending_synthesis = False
    armed.clear()
    assert await remote_woken.retire(state, BOT) is True and remote_woken._woken == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("waits", ["typed", "sent before a restart", "held by a Stop", "left cut"])
async def test_another_bot_does_not_wait_for_what_only_the_owner_starts(monkeypatch, waits) -> None:
    """Else what nobody presses would keep the name taken for good."""
    state = woken._gateway(rows=[woken._row("w1", created_by=BOT)])
    woken._mark(monkeypatch)
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value=set()))
    chat, worker = _ChatSlot("w1"), state.get_slot("w1")
    if waits == "typed":
        _typed(chat, "the owner's words")
    elif waits == "held by a Stop":  # a sub-agent's report, and the turn that sums it up
        worker._reports_held = worker._pending_synthesis = True
        worker._held_reports = [{"id": "q1", "content": "done", "kind": SUBAGENT_COMPLETION_KIND}]
    elif waits == "left cut":  # the resume after a restart is over, and did not take this turn
        state._boot_resume_held, state._boot_resume_settled = ["w1"], True
        remote_woken._watch(state).standing.add(GRANT)
    else:
        chat.queue_append("from another session")
        chat = _restarted(chat)
    worker._queue = chat._queue
    assert await remote_woken.retire(state, BOT) is True


@pytest.mark.asyncio
async def test_the_end_that_waits_for_a_busy_bot_keeps_it_in_its_chat(kit, monkeypatch) -> None:
    await _marked(kit)
    monkeypatch.setattr(members_thread.members_mod, "write_dm_binding", lambda *_a, **_k: None)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: "w2" in kit.refused)
    with pytest.raises(OSError):
        await asyncio.to_thread(_move)
    _idle(kit)
    await _applied(kit)
    await asyncio.to_thread(_move)
    assert crew_pause.root_paused(NEW) and not crew_pause.root_paused(BOT)
    await woken._stop(kit)
