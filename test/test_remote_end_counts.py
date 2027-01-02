"""What the end of a remote credential counts, keeps and says (``dashboard.remote_woken``): each
piece of work that goes is named once, and what the owner typed is still known at the Resume."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import test_remote_woken as woken
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_remote_end_stages import _dropped, _idle, _marked, _restart, kit
from test_remote_ended import _restarted, _texts, _typed
from test_remote_release import NEW, PRESSES, _continue, _reload, _resume, world
from turn_harness import TurnScript, run_turn

from kiro_crew import autonudge, crew_pause
from kiro_crew.dashboard import (
    chat_handlers,
    limit_continue,
    owed_tabs,
    remote_ended,
    remote_woken,
    webhook_inbox,
    webhook_wake_inbox,
)
from kiro_crew.dashboard.handlers import crew_pause as handler
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until

BOT, GRANT = woken.BOT, woken.GRANT
routes, ending, _store = woken.routes, woken.ending, woken._store
__all__ = ["kit", "world"]  # fixtures, registered by the import


async def _end_it(kit: Any) -> None:
    """The credential ends and its end is applied, to an idle Bot."""
    await _marked(kit)
    _idle(kit)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(lambda: not remote_woken.ending(BOT) and crew_pause.root_paused(BOT))


# ── what is counted ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("module", [webhook_inbox, webhook_wake_inbox])
async def test_a_webhook_message_behind_the_queued_one_is_counted_and_goes(
    kit, monkeypatch, module
) -> None:
    """One message of a webhook waits in the chat at a time, the others in the webhook's inbox."""
    chat = _ChatSlot("w1")
    chat.queue_append("build 8 failed", meta={DELIVERY_ID_META_KEY: "d-8"})
    kit.slots["w1"]._queue = chat._queue
    held = {"d-8": "build 8 failed", "d-9": "build 9 failed"}
    cancelled: list[str] = []

    async def held_for(key: str) -> dict[str, str]:
        return dict(held) if key == "w1" else {}

    async def drop_card(_key: str, delivery: str) -> bool:
        cancelled.append(delivery)
        held.pop(delivery, None)
        return True

    monkeypatch.setattr(module, "held_for", held_for)
    monkeypatch.setattr(module, "drop_card", drop_card)
    await _end_it(kit)
    assert held == {} and set(cancelled) == {"d-8", "d-9"} and _dropped(kit) == [2]
    (told,) = [meta for meta in kit.calls["notice"] if "dropped" in meta]
    assert sorted(one["text"] for one in told["items"]) == ["build 8 failed", "build 9 failed"]
    # One that comes during the pause is dropped by the Resume, and said there.
    held["d-10"] = "build 10 failed"
    assert (await _resume(kit.state)).status == 200
    assert held == {} and _dropped(kit) == [2, 1]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_an_inbox_that_cannot_be_read_holds_the_resume(routes, world, monkeypatch) -> None:
    async def unreadable(_key: str) -> dict[str, str]:
        raise OSError("no")

    monkeypatch.setattr(webhook_inbox, "held_for", unreadable)
    resp = await _resume(world)
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    assert crew_pause.root_paused(BOT)


@pytest.fixture
def inbox(monkeypatch):
    """What waits in the webhook inbox of each chat."""
    held: dict[str, dict[str, str]] = {}

    async def held_for(key: str) -> dict[str, str]:
        return dict(held.get(key, {}))

    async def drop_card(key: str, delivery: str) -> bool:
        held[key].pop(delivery, None)
        return True

    monkeypatch.setattr(webhook_inbox, "held_for", held_for)
    monkeypatch.setattr(webhook_inbox, "drop_card", drop_card)
    return held


@pytest.mark.asyncio
async def test_what_waits_in_the_inbox_of_a_closed_chat_goes_too(kit, inbox) -> None:
    """Else it runs when the chat is opened again."""
    bell = woken._bell(kit.state)
    del kit.slots[BOT]
    inbox[BOT] = {"d-9": "build 9 failed"}
    await _end_it(kit)
    assert inbox[BOT] == {}
    (note,) = bell.log
    assert "1 in all" in note["body"] and "- build 9 failed" in note["body"]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_the_bell_says_it_once_and_only_its_file_ends_the_row(kit, inbox) -> None:
    """A notice that the bell's file refused is still owed, and one that it holds is not made again
    by a gateway that died before the row was written."""
    bell = woken._bell(kit.state)
    bell.holds = False
    del kit.slots[BOT]
    await _marked(kit)
    _idle(kit)
    row = {**remote_woken._woken[BOT], "stage": "cleaned", "done": ["a"]}
    row["items"] = [{"kind": "message", "text": "build 9 failed"}]
    crew_pause.pause(BOT, ["w1"], [], owner_only=True)
    await asyncio.to_thread(remote_woken._change, BOT, lambda _row: row)
    await woken._run(kit)
    looks = len(kit.looks)
    remote_woken._watch(kit.state).look.set()
    await async_wait_until(lambda: len(kit.looks) > looks)
    assert woken._stored()[BOT]["stage"] == "cleaned"
    bell.holds = True
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    await asyncio.to_thread(remote_woken._change, BOT, lambda _row: row)
    remote_woken._watch(kit.state).look.set()
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    assert [note["key"] for note in bell.log] == [f"dropped-work:{row['end']}:1"]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_webhook_message_whose_turn_started_is_not_counted_as_dropped(kit, inbox) -> None:
    """Its inbox forgets it a moment after the turn began: nobody has to ask for it again."""
    row = {"role": "inject", "content": "build 8 failed", "meta": {DELIVERY_ID_META_KEY: "d-8"}}
    kit.slots["w1"].messages = [row]
    inbox["w1"] = {"d-8": "build 8 failed", "d-9": "build 9 failed"}
    await _end_it(kit)
    assert inbox["w1"] == {"d-8": "build 8 failed"} and _dropped(kit) == [1]
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "_write", "key"), PRESSES)
async def test_a_webhook_message_that_comes_while_the_press_saves_goes_too(
    routes, world, monkeypatch, inbox, press, _write, key
) -> None:
    world.get_slot(key).queue_append("from another session")
    real = remote_ended.saved

    async def saved(*args: Any) -> bool:
        inbox.setdefault(key, {"d-9": "build 9 failed"})
        return await real(*args)

    monkeypatch.setattr(remote_ended, "saved", saved)
    assert (await press(world)).status == 200
    assert inbox[key] == {} and sum(m["dropped"] for m in routes.calls["notice"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [False, True])
async def test_a_webhook_message_that_the_saved_chat_holds_ran_and_is_not_dropped(
    routes, world, monkeypatch, inbox, closed
) -> None:
    """Also with the chat closed before its inbox let the message go. A file that cannot be read
    says nothing, so the Bot stays paused."""
    slot = world.get_slot("w2")
    slot.append("inject", "build 8 failed", meta={DELIVERY_ID_META_KEY: "d-8"})
    assert world.flush_slot_now(slot)
    slot.messages.clear()
    if closed:
        del world._slots["w2"]
    inbox["w2"] = {"d-8": "build 8 failed", "d-9": "build 9 failed"}
    with monkeypatch.context() as patch:
        busy = Mock(side_effect=PermissionError("the file is held"))
        patch.setattr(world.conversation_log, "read_newest_first", busy)
        assert (await _resume(world)).status == 503
    assert crew_pause.root_paused(BOT) and len(inbox["w2"]) == 2
    assert (await _resume(world)).status == 200
    assert inbox["w2"] == {"d-8": "build 8 failed"}
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "write", "key"), PRESSES)
async def test_a_webhook_message_that_comes_during_the_write_of_a_press_goes_too(
    routes, world, monkeypatch, inbox, press, write, key
) -> None:
    """After the last look at the inbox. It hands nothing in until it was read once more, so the
    message starts no turn in the chat that was just let go."""
    real = getattr(crew_pause, write)

    def let_go(name: str) -> Any:
        assert key in remote_ended.to_reread(world)
        inbox[key] = {"d-9": "build 9 failed"}
        return real(name)

    monkeypatch.setattr(crew_pause, write, let_go)
    assert (await press(world)).status == 200
    assert not remote_ended.to_reread(world)
    await async_wait_until(lambda: inbox[key] == {} and bool(routes.calls["notice"]))
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
async def test_an_inbox_that_fails_after_the_press_hands_nothing_in_until_it_is_read(
    routes, world, monkeypatch, inbox
) -> None:
    monkeypatch.setattr(remote_woken, "RETRY_MAX_SECS", 0.01)  # flake-ok: a pace, not a deadline
    real, let_go, fails = webhook_inbox.held_for, crew_pause.resume, []

    async def held_for(key: str) -> dict[str, str]:
        if fails:
            fails.append(1)
            raise OSError("busy")
        return await real(key)

    def resume(name: str) -> Any:
        inbox["w2"] = {"d-9": "build 9 failed"}
        fails.append(1)
        return let_go(name)

    monkeypatch.setattr(webhook_inbox, "held_for", held_for)
    monkeypatch.setattr(crew_pause, "resume", resume)
    assert (await _resume(world)).status == 200
    await async_wait_until(lambda: len(fails) > 3)
    assert "w2" in remote_ended.to_reread(world) and inbox["w2"]
    fails.clear()
    await async_wait_until(lambda: inbox["w2"] == {} and bool(routes.calls["notice"]))
    assert not remote_ended.to_reread(world)


@pytest.fixture
def armed(kit, monkeypatch):
    """w1 waits for its usage limit to reset."""
    waits = {"w1": "2027-01-01T00:00:00+00:00"}
    monkeypatch.setattr(limit_continue, "armed_resume_iso", lambda slot: waits.get(slot.key))
    monkeypatch.setattr(limit_continue, "cancel", lambda key: waits.pop(key, None))
    kit.slots["w1"].messages = [{"role": "user", "content": "fix the build"}]
    return waits


@pytest.mark.asyncio
async def test_a_turn_that_waits_for_the_usage_limit_is_counted(kit, armed) -> None:
    await _end_it(kit)
    assert armed == {} and _dropped(kit) == [1]
    told = kit.calls["notice"][-1]
    assert told["items"] == [{"kind": "worker", "text": "fix the build"}]
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_stop_of_the_gateway_counts_the_turns_that_wait_for_the_usage_limit(
    kit, armed
) -> None:
    """The stop forgets such a wait, so no later start knows of it."""
    await _marked(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await remote_woken.count_cut(kit.state, frozenset())
    row = woken._stored()[BOT]
    assert row["items"] == [{"kind": "worker", "text": "fix the build"}] and len(row["done"]) == 1


@pytest.mark.asyncio
async def test_a_stop_of_the_gateway_reads_no_chat_that_it_does_not_cut(kit, monkeypatch) -> None:
    """A Bot's many idle chats would take the little time there is, and nothing would be counted."""
    await _marked(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    read: list[str] = []

    async def load(slot: Any) -> None:
        read.append(slot.key)

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", load)
    await remote_woken.count_cut(kit.state, {"w1"})
    assert len(woken._stored()[BOT]["done"]) == 1 and set(read) == {"w1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("key", "kind"), [("w1", "worker"), (BOT, "turn")])
async def test_each_turn_that_the_pause_ends_at_its_start_is_counted_once(
    routes, world, key, kind
) -> None:
    """Nobody is owed it after an end, so the Resume says that it went. An idle Bot is in no list
    of its pause, and its own chat is held all the same."""
    roots = crew_pause.void_roots(key)
    assert roots == [BOT]
    for text in ("fix the build", "and the docs"):
        world.get_slot(key).append("user", text)
        for _ in range(2):
            await remote_woken.turn_voided(world, key, roots)
    assert (await _resume(world)).status == 200
    (told,) = routes.calls["notice"]
    assert (told["dropped"], told["at_resume"]) == (2, True)
    assert [one["text"] for one in told["items"]] == ["fix the build", "and the docs"]
    assert {one["kind"] for one in told["items"]} == {kind}


@pytest.mark.asyncio
@pytest.mark.parametrize("disk", ["works", "refuses"])
async def test_a_turn_ended_at_its_start_while_the_end_is_applied_is_in_its_count(
    kit, monkeypatch, disk
) -> None:
    await _marked(kit)
    crew_pause.pause(BOT, ["w1"], [], owner_only=True)
    remote_woken.grant_ended(kit.state, GRANT)
    if disk == "refuses":

        async def refuses(*_args: Any, **_kw: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(remote_woken, "_count", refuses)
    await remote_woken.turn_voided(kit.state, "w1", [BOT])
    counted = len(remote_woken._woken[BOT]["done"])
    late = len(remote_woken._watch(kit.state).late.get(BOT, []))
    assert (counted, late) == ((1, 0) if disk == "works" else (0, 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", ["read", "cannot be read"])
async def test_the_dispatch_gate_hands_over_the_turn_it_ends(monkeypatch, rows) -> None:
    told: list[str] = []
    real = remote_woken.turn_voided

    async def voided(state: Any, key: str, roots: list[str]) -> None:
        told.append(key)
        await real(state, key, roots)

    async def unreadable(*_args: Any) -> Any:
        raise OSError("no")

    monkeypatch.setattr(remote_woken, "turn_voided", voided)
    if rows == "cannot be read":
        monkeypatch.setattr(remote_ended, "turn_of", unreadable)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: True)
    monkeypatch.setattr(crew_pause, "void_roots", lambda _key: [BOT])
    monkeypatch.setattr(crew_pause, "owe_turn", lambda _key, **_: True)
    seen: list[Any] = []
    await run_turn(TurnScript(events=[], setup=seen.append))
    (turn,) = seen
    assert told == [turn.slot.key]
    # On disk at once: a gateway that is killed here still owes the owner the line.
    row = woken._stored()[BOT] if rows == "read" else {"done": []}
    assert len(row["done"]) == (rows == "read")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["the owner", "somebody else"])
async def test_a_send_that_the_pause_ends_before_its_turn_is_handed_over(
    tmp_path, monkeypatch, sender
) -> None:
    """The Bot is paused for an end while a send is on its way to its turn."""
    state, turns = _make_state(tmp_path), []

    async def turn(*_args: Any, **_kw: Any) -> None:
        turns.append(1)

    async def paused(*_args: Any) -> None:
        crew_pause.pause(BOT, ["w1"], [], owner_only=True)

    monkeypatch.setattr(chat_handlers, "_run_chat", turn)
    monkeypatch.setattr(chat_handlers, "maybe_auto_link_slack", paused)
    monkeypatch.setattr(chat_handlers, "maybe_auto_tag", AsyncMock())
    owners = sender == "the owner"
    monkeypatch.setattr(
        source_providers, "is_host_owner_dashboard_request", lambda _request: owners
    )
    state.get_or_create_slot("w1")
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": "w1", "message": "the words"})
        assert (await resp.json())["stopped"] is True
    assert turns == []
    assert crew_pause.owes("w1") is owners
    items = [] if owners else woken._stored()[BOT]["items"]
    assert [one["text"] for one in items] == ([] if owners else ["the words"])


# ── what is said ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "write", "key"), PRESSES)
async def test_what_comes_in_during_the_write_of_a_press_goes_and_is_said(
    routes, world, monkeypatch, press, write, key
) -> None:
    """After the last look, while the pause file is written."""
    slot, real = world.get_slot(key), getattr(crew_pause, write)

    def let_go(name: str) -> Any:
        slot.queue_append("from another session")
        return real(name)

    monkeypatch.setattr(crew_pause, write, let_go)
    assert (await press(world)).status == 200
    assert _texts(slot) == [] and key not in routes.calls["drain"]
    await async_wait_until(lambda: bool(routes.calls["notice"]))
    assert [(m["dropped"], m["at_resume"]) for m in routes.calls["notice"]] == [(1, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "write", "key"), PRESSES)
async def test_a_press_that_is_cut_off_during_its_write_still_drops_what_came_in(
    routes, world, monkeypatch, press, write, key
) -> None:
    """The write goes on without the request, and nobody else looks after it."""
    slot, real = world.get_slot(key), getattr(crew_pause, write)
    at_write, go = threading.Event(), threading.Event()

    def let_go(name: str) -> Any:
        at_write.set()
        assert go.wait(20)
        return real(name)

    monkeypatch.setattr(crew_pause, write, let_go)
    pressed = asyncio.ensure_future(press(world))
    await async_wait_until(at_write.is_set)
    slot.queue_append("from another session")
    pressed.cancel()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    await async_wait_until(lambda: bool(routes.calls["notice"]))
    assert _texts(slot) == [] and [m["dropped"] for m in routes.calls["notice"]] == [1]
    # The owner's stopped turn was not handed back, so the next Resume still owes it, on disk too.
    assert routes.calls["continue"] == []
    for restart in (False, True):
        if restart:
            _reload(crew_pause._path().read_text())
        assert crew_pause.record(BOT)["stopped"] == ["w1"] and crew_pause.holds_turn("w1")
    monkeypatch.setattr(crew_pause, write, real)
    assert (await _resume(world)).status == 200
    assert routes.calls["continue"] == ["w1"]


#: Where a press is cut, the stopped turn then, and the next one: ``gone`` before the press,
#: ``ends`` at the cut or ``stays``; ``none``, ``sent`` and not past the gate yet, ``runs``, or
#: ``passes`` the gate while the worker is held again. One chat runs one turn, and none past the
#: gate before the write; a Continue looks at the queue only once the stopped turn is gone.
CUTS = [
    *((_continue, "before the write", old, "none") for old in ("gone", "ends", "stays")),
    *((_continue, at, "stays", "none") for at in ("after the write", "at the inbox")),
    *(
        (_continue, at, old, new)
        for at, olds in {
            "after the write": ("gone", "ends"),
            "at the inbox": ("gone", "ends"),
            "at the order": ("gone",),
            "at the queue": ("gone",),
            "at the Continue": ("gone",),
        }.items()
        for old in olds
        for new in ("none", "sent", "runs", "passes")
    ),
    *((_resume, "before the write", old, "none") for old in ("gone", "ends", "stays")),
    *((_resume, at, "stays", "none") for at in ("after the write", "at the inbox")),
    *(
        (_resume, at, old, new)
        for at, olds in {
            "after the write": ("gone", "ends"),
            "at the inbox": ("gone", "ends"),
            "at the Continue": ("gone",),
        }.items()
        for old in olds
        for new in ("none", "sent", "runs", "passes")
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("press", "at", "old", "new"), CUTS)
async def test_wherever_a_press_is_cut_the_turn_goes_on_or_is_still_owed(
    routes, world, monkeypatch, press, at, old, new
) -> None:
    slot, write = world.get_slot("w1"), "release" if press is _continue else "resume"
    here, go, tasks = threading.Event(), threading.Event(), []

    def turn() -> Any:
        tasks.append(asyncio.ensure_future(asyncio.Event().wait()))
        return tasks[-1]

    def stop_here(module: Any, name: str) -> None:
        real = getattr(module, name)

        async def waits(*args: Any, **kwargs: Any) -> Any:
            here.set()
            await async_wait_until(go.is_set)
            return await real(*args, **kwargs)

        monkeypatch.setattr(module, name, waits)

    if at.endswith("the write"):
        let_go = getattr(crew_pause, write)

        def writes(name: str) -> Any:
            taken = let_go(name) if at == "after the write" else None
            here.set()
            assert go.wait(20)
            return let_go(name) if at == "before the write" else taken

        monkeypatch.setattr(crew_pause, write, writes)
    elif at == "at the inbox":
        stop_here(remote_woken, "_read_again")
    elif at == "at the order":
        stop_here(handler, "continues_first")
    elif at == "at the queue":
        monkeypatch.setattr(handler, "continues_first", AsyncMock(return_value=False))
        monkeypatch.setattr(handler, "runs_queued", lambda *_a, **_kw: True)
        stop_here(handler, "drain_held_queue")
    else:
        stop_here(chat_handlers, "continue_slot_turn")
    if new == "passes":
        holds = "rehold" if press is _continue else "forget_resuming"
        hold = getattr(crew_pause, holds)

        def passes(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(crew_pause, holds, hold)
            slot._turns_started += 1
            return hold(*args, **kwargs)

        monkeypatch.setattr(crew_pause, holds, passes)
    if old != "gone":
        slot.task = turn()
    pressed = asyncio.ensure_future(press(world))
    await async_wait_until(here.is_set)
    if old == "ends":
        slot.task = None
    if new in ("sent", "runs"):
        slot.task = turn()
        slot._turns_started += new == "runs"
    pressed.cancel()
    if at.endswith("the write") or at == "at the inbox":  # these go on without the request
        go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    go.set()
    owed = new in ("none", "sent")
    for restart in (False, True):
        if restart:
            _reload(crew_pause._path().read_text())
        assert (crew_pause.owes("w1"), crew_pause.holds_turn("w1")) == (owed, owed)
    for task in tasks:
        task.cancel()


@pytest.mark.asyncio
async def test_a_bot_whose_turn_starts_as_it_is_held_again_is_not_paused(
    routes, world, monkeypatch
) -> None:
    """Of the two stopped turns only the worker's is still owed, and it alone is held."""
    await asyncio.to_thread(crew_pause.resume, BOT)
    await asyncio.to_thread(crew_pause.forget_resuming, [BOT, "w1", "w2"])
    await asyncio.to_thread(crew_pause.keep_pending, BOT, ["w1"], root_pending=True)
    hold = crew_pause.forget_resuming

    def passes(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(crew_pause, "forget_resuming", hold)
        world.get_slot(BOT)._turns_started += 1
        return hold(*args, **kwargs)

    monkeypatch.setattr(crew_pause, "forget_resuming", passes)
    monkeypatch.setattr(handler, "_hand_back", AsyncMock(return_value="running"))
    answer = await _resume(world)
    assert answer.status == 200 and json.loads(answer.text)["paused"] is True
    for restart in (False, True):
        if restart:
            _reload(crew_pause._path().read_text())
        assert crew_pause.record(BOT)["stopped"] == ["w1"]
        assert crew_pause.holds_turn("w1") and not crew_pause.root_paused(BOT)


async def _cut(pressed: Any, times: int) -> None:
    """The request of *pressed* is cut *times* times, and each is felt before the next."""
    for left in range(times, -1, -1):
        for _ in range(5):
            await asyncio.sleep(0)
        if left:
            pressed.cancel()


def _stops_in(monkeypatch: Any, name: str, before: Any = None) -> tuple[Any, Any]:
    """The next ``crew_pause.<name>`` waits, in its thread, for the second event; the first says
    that it is there."""
    at_write, go, real = threading.Event(), threading.Event(), getattr(crew_pause, name)

    def waits(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(crew_pause, name, real)
        if before is not None:
            before()
        at_write.set()
        assert go.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(crew_pause, name, waits)
    return at_write, go


@pytest.mark.asyncio
@pytest.mark.parametrize("cuts", [1, 2, 3])
@pytest.mark.parametrize("turn", ["none", "passes"])
@pytest.mark.parametrize("press", [_continue, _resume])
async def test_however_often_a_press_is_cut_its_lock_is_held_until_it_is_put_right(
    routes, world, monkeypatch, press, turn, cuts
) -> None:
    """The write that holds the worker again is slow. Until it, and the one after it for a turn
    that started meanwhile, are done, no new pause is let in: what is owed is owed, and the new
    pause stands whole."""
    slot, order = world.get_slot("w1"), []

    async def waits(*_args: Any, **_kwargs: Any) -> Any:
        await asyncio.Event().wait()

    def passes() -> None:
        slot._turns_started += turn == "passes"

    name = "rehold" if press is _continue else "forget_resuming"
    at_write, go = _stops_in(monkeypatch, name, passes)
    at_continue = Mock(side_effect=waits)
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", at_continue)
    pressed = asyncio.ensure_future(press(world))
    await async_wait_until(lambda: at_continue.called)
    pressed.cancel()
    await async_wait_until(at_write.is_set)

    async def pause() -> None:
        async with handler._ROOT_LOCKS.hold(BOT):
            order.append((crew_pause.owes("w1"), crew_pause.holds_turn("w1")))
            await asyncio.to_thread(crew_pause.pause, BOT, ["w1", "w2"], ["w2"])

    paused = asyncio.ensure_future(pause())
    await _cut(pressed, cuts - 1)
    held = not pressed.done() and not paused.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    await paused
    owed = turn == "none"
    assert held and order == [(owed, owed)]
    for restart in (False, True):
        if restart:
            _reload(crew_pause._path().read_text())
        assert crew_pause.root_paused(BOT) and crew_pause.holds_turn("w2")
        assert crew_pause.record(BOT)["stopped"] == (["w1", "w2"] if owed else ["w2"])


@pytest.mark.asyncio
@pytest.mark.parametrize("cuts", [1, 2, 3])
@pytest.mark.parametrize("press", [_continue, _resume])
async def test_however_often_a_press_is_cut_as_it_lets_go_the_turn_is_still_owed(
    routes, world, monkeypatch, press, cuts
) -> None:
    """The write that lets go is slow, and it is over before the worker is held again."""
    at_write, go = _stops_in(monkeypatch, "release" if press is _continue else "resume")
    pressed = asyncio.ensure_future(press(world))
    await async_wait_until(at_write.is_set)
    await _cut(pressed, cuts)
    held = not pressed.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    assert held and routes.calls["continue"] == []
    for restart in (False, True):
        if restart:
            _reload(crew_pause._path().read_text())
        assert crew_pause.record(BOT)["stopped"] == ["w1"] and crew_pause.holds_turn("w1")


@pytest.mark.asyncio
@pytest.mark.parametrize("cuts", [1, 2, 3])
async def test_a_refused_continue_that_is_cut_holds_its_worker_again_under_the_lock(
    routes, world, monkeypatch, cuts
) -> None:
    refused = chat_handlers.SlotContinueRefusal("sub-agents are running", "slot_subagents_running")
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", AsyncMock(side_effect=refused))
    at_write, go = _stops_in(monkeypatch, "rehold")
    pressed = asyncio.ensure_future(_continue(world))
    await async_wait_until(at_write.is_set)
    await _cut(pressed, cuts)
    held = not pressed.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    assert held and crew_pause.record(BOT)["stopped"] == ["w1"] and crew_pause.holds_turn("w1")


@pytest.mark.asyncio
@pytest.mark.parametrize("cuts", [1, 2, 3])
async def test_a_pause_that_is_cut_leaves_no_write_for_after_its_lock(
    routes, world, monkeypatch, cuts
) -> None:
    """One worker's stop is being written and another's has not returned when the request is cut:
    a late write would pause again what the next Resume all let go."""
    await asyncio.to_thread(crew_pause.resume, BOT)
    await asyncio.to_thread(crew_pause.forget_resuming, [BOT, "w1", "w2"])
    at_write, go, real, over = threading.Event(), threading.Event(), crew_pause.pause, []

    def pause(root: str, tree: list[str], stopped: list[str], *args: Any, **kwargs: Any) -> Any:
        if tree == [] and stopped == ["w1"]:  # as its own stop returned
            at_write.set()
            assert go.wait(20)
            over.append("written")
        return real(root, tree, stopped, *args, **kwargs)

    async def stopped(_state: Any, key: str) -> tuple[bool, bool]:
        if key != "w1":
            await asyncio.Event().wait()
        return True, False

    monkeypatch.setattr(crew_pause, "pause", pause)
    monkeypatch.setattr(handler, "_stop_reading_wake", stopped)
    monkeypatch.setattr(handler.crew_pause_jobs, "pause_stops", lambda _s, row, _slot: True)
    monkeypatch.setattr(handler, "_job_wakes", lambda _state, keys: set(keys))
    pressed = asyncio.ensure_future(handler.api_crew_pause(woken._req(world, BOT)))
    await async_wait_until(at_write.is_set)
    await _cut(pressed, cuts)
    held = not pressed.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await pressed
    assert held and over == ["written"]
    assert (await _resume(world)).status == 200 and crew_pause.record(BOT) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["said", "counted"])
async def test_an_end_told_during_a_write_of_the_record_stands(kit, monkeypatch, change) -> None:
    """The write began on the row as it was. What it did is done to the ended row too."""
    await _marked(kit)
    one, two = (remote_ended.Dropped("turn", text, text) for text in ("one", "two"))
    await remote_woken._count(BOT, [one])
    real = remote_woken._write

    def write(rows: Any) -> None:
        real(rows)
        if remote_woken._woken[BOT]["stage"] == "woken":
            remote_woken.grant_ended(kit.state, GRANT, "revoked")

    monkeypatch.setattr(remote_woken, "_write", write)
    if change == "said":
        assert await remote_woken._say_late(kit.state, BOT, ())
    else:
        await remote_woken._count(BOT, [two])
    done = [] if change == "said" else ["one", "two"]
    row = remote_woken._woken[BOT]
    assert (row["stage"], row["why"], row["done"]) == ("ended", "revoked", done)
    assert remote_woken.ending(BOT) and (await _resume(kit.state)).status == 503
    assert await asyncio.to_thread(remote_woken._write_ends)
    assert woken._stored()[BOT] == row


@pytest.mark.asyncio
async def test_nothing_is_kept_in_memory_of_a_bot_once_its_drops_are_on_disk(
    routes, world, monkeypatch
) -> None:
    late = remote_woken._watch(world).late
    assert (await _resume(world)).status == 200
    assert late == {}
    one, two = (remote_ended.Dropped("turn", text, text) for text in ("one", "two"))
    real = remote_woken._count

    async def count(*args: Any, **kwargs: Any) -> None:
        await real(*args, **kwargs)
        if late[BOT] == [one]:  # the same one is written by another press, and one comes
            monkeypatch.setattr(remote_woken, "_count", real)
            await remote_woken._write_late(world, BOT)
            late[BOT] = [two]

    monkeypatch.setattr(remote_woken, "_count", count)
    late[BOT] = [one]
    await remote_woken._write_late(world, BOT)
    assert late == {BOT: [two]}
    await remote_woken._write_late(world, BOT)
    assert late == {} and woken._stored()[BOT]["done"] == ["one", "two"]


@pytest.mark.asyncio
async def test_nothing_is_said_of_a_chat_whose_drop_is_not_on_disk(
    routes, world, monkeypatch
) -> None:
    """One worker's Continue fails there, and another's works: what the first one's chat still
    holds may come back at a restart."""
    world.get_slot("w1").queue_append("from another session")
    real, full = remote_ended.saved, ["w1"]

    async def saved(state: Any, keys: Any) -> bool:
        return await real(state, keys) and not {*full} & {*keys}

    monkeypatch.setattr(remote_ended, "saved", saved)
    assert (await _continue(world, "w1")).status == 503
    assert (await _continue(world, "w2")).status == 200
    assert routes.calls["notice"] == []
    await woken._stop(SimpleNamespace(state=world))  # what asks again in the background
    full.clear()
    # A gateway that is killed has it on disk, and says it after the next press.
    woken._again(monkeypatch)
    assert (await _resume(world)).status == 200
    await async_wait_until(lambda: woken._stored() == {}, ignoring=(PermissionError,))
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
async def test_a_press_that_failed_says_nothing_until_one_works(routes, world, monkeypatch) -> None:
    """What waits is dropped by the first press, and it is one line, also when the disk is full."""
    world.get_slot("w2").queue_append("from another session")
    real, room = remote_ended.saved, []

    async def saved(*args: Any) -> bool:
        return await real(*args) and bool(room)

    monkeypatch.setattr(remote_ended, "saved", saved)
    for _ in range(2):
        assert (await _resume(world)).status == 503
    world.get_slot("w2").queue_append("and one more")
    room.append(1)
    assert (await _resume(world)).status == 200
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [2]


@pytest.mark.asyncio
async def test_what_another_press_drops_meanwhile_is_left_to_that_press(
    routes, world, monkeypatch
) -> None:
    """Nobody knows yet that it is off the disk."""
    one, other = (remote_ended.Dropped("turn", text, text) for text in ("one", "two"))
    await remote_woken._count(BOT, [one], make=True)

    async def saved(*_args: Any) -> bool:
        await remote_woken._count(BOT, [other])
        return True

    monkeypatch.setattr(remote_ended, "saved", saved)
    assert await remote_woken._say_late(world, BOT, ())
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]
    assert woken._stored()[BOT]["done"] == ["two"]
    assert await remote_woken._say_late(world, BOT, ())
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1, 1]
    texts = [one["text"] for meta in routes.calls["notice"] for one in meta["items"]]
    assert texts == ["one", "two"]


@pytest.mark.asyncio
async def test_a_wake_while_it_is_said_does_not_make_it_said_twice(
    routes, world, monkeypatch
) -> None:
    woken._grants(monkeypatch)
    await remote_woken._count(BOT, [remote_ended.Dropped("turn", "one", "one")], make=True)
    told = remote_woken.ends_told(GRANT)

    async def saved(*_args: Any) -> bool:
        return await remote_woken.mark(world, BOT, GRANT, told)

    monkeypatch.setattr(remote_ended, "saved", saved)
    for _ in range(2):
        assert await remote_woken._say_late(world, BOT, ())
    row = woken._stored()[BOT]
    assert (row["stage"], row["done"], row["items"]) == ("woken", [], [])
    assert [meta["dropped"] for meta in routes.calls["notice"]] == [1]


@pytest.mark.asyncio
async def test_a_resumes_notice_never_stands_for_that_of_the_next_end(kit, monkeypatch) -> None:
    """The disk refused to note that the first was said, and then the next credential ended."""
    await _marked(kit)
    _idle(kit)
    one, two = (remote_ended.Dropped("turn", text, text) for text in ("one", "two"))
    await remote_woken._count(BOT, [one])
    with monkeypatch.context() as refused:
        refused.setattr(remote_woken, "_told_of", Mock(side_effect=OSError("disk full")))
        assert await remote_woken._say_late(kit.state, BOT, ())
    await remote_woken._count(BOT, [two])
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    assert _dropped(kit) == [1, 2]
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [False, True])
async def test_a_piece_that_came_before_the_retry_of_a_notice_is_named(
    kit, monkeypatch, closed
) -> None:
    """The first notice is written and the disk refuses to note it, so it is tried again."""
    bell = woken._bell(kit.state)
    await _marked(kit)
    if closed:
        del kit.slots[BOT]
    one, two = (remote_ended.Dropped("turn", text, text) for text in ("one", "two"))
    await remote_woken._count(BOT, [one])
    with monkeypatch.context() as refused:
        refused.setattr(remote_woken, "_told_of", Mock(side_effect=OSError("disk full")))
        for _ in range(2):  # the same pieces are said once
            assert await remote_woken._say_late(kit.state, BOT, ())
    await remote_woken._count(BOT, [two])
    assert await remote_woken._say_late(kit.state, BOT, ())
    assert woken._stored()[BOT]["done"] == []
    if closed:
        assert ["- two" in note["body"] for note in bell.log] == [False, True]
    else:
        assert _dropped(kit) == [1, 2]


@pytest.mark.parametrize(
    ("stage", "same"),
    [("woken", False), ("ended", True), ("paused", True), ("cleaned", False), ("over", False)],
)
def test_an_end_that_began_while_a_notice_was_said_keeps_its_id(stage, same) -> None:
    row = {**remote_woken._BLANK, "stage": stage, "end": "e"}
    assert (remote_woken._told_of(row, row)["end"] == "e") is same


@pytest.mark.asyncio
async def test_each_chat_of_a_moved_bot_says_why_it_is_paused(kit, monkeypatch) -> None:
    """A move that was cut can leave the Bot in the chat it had before."""
    old = "member-ada--mem-old"
    woken._mark(monkeypatch, was=[old])
    await asyncio.to_thread(remote_woken._change, BOT, lambda row: row)
    kit.slots["w1"]._queue = [{"id": "q1", "content": "from another session"}]
    _idle(kit)
    kit.slots[old] = _ChatSlot(old)
    said: list[tuple[str, bool]] = []

    async def say(_state: Any, chat: str, _role: str, _cls: str, _text: str, meta: Any) -> None:
        said.append((chat, "dropped" in meta))

    monkeypatch.setattr(handler, "_say", say)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    assert sorted(said) == sorted([(BOT, False), (old, False), (BOT, True), (old, True)])
    await woken._stop(kit)


# ── what the owner typed ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_what_the_owner_typed_goes_out_at_the_resume_after_a_later_restart(
    kit, monkeypatch
) -> None:
    """The end was over before the restart, so its record still has to name the message."""
    chat = _ChatSlot("w1")
    _typed(chat, "the owner's words")
    kit.slots["w1"]._queue = chat._queue
    await _end_it(kit)
    assert woken._stored()[BOT]["stage"] == "over"
    assert not remote_woken.limited(kit.state, "dashboard:w1")
    kit.slots["w1"]._queue = _restarted(chat)._queue
    await _restart(kit, monkeypatch)
    await remote_woken.first_look(kit.state)
    assert not remote_woken.unsettled(kit.state, "w1")
    assert (await _resume(kit.state)).status == 200
    (entry,) = kit.slots["w1"]._queue
    assert entry[RESTORED_SEND_CHOSEN_KEY] is True
    await async_wait_until(lambda: woken._stored() == {}, ignoring=(PermissionError,))
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_record_that_is_over_goes_with_its_bot_and_limits_nobody(kit) -> None:
    woken._mark_over(kit)
    await asyncio.to_thread(crew_pause.load)
    # A sub-agent that nobody can place is limited only while some Bot is.
    assert remote_woken.limited(kit.state, "subagent:gone") is False
    await asyncio.to_thread(remote_woken.moved, BOT, NEW)
    assert woken._stored()[NEW]["kept"] == ["q1:hash"] and BOT not in woken._stored()


@pytest.mark.asyncio
async def test_the_last_workers_continue_takes_the_record_that_is_over_away(
    routes, world, monkeypatch
) -> None:
    """That press lifts the whole pause. A record that stayed would pause the Bot again at a later
    start that finds a damaged pause file. A write that fails is tried again."""
    stored = json.loads(crew_pause._path().read_text())
    stored["paused"][BOT].update(root_released=True)
    _reload(json.dumps(stored))
    monkeypatch.setattr(remote_woken, "_woken", None)
    monkeypatch.setattr(remote_woken, "RETRY_MAX_SECS", 0)
    woken._mark_over(None)
    real, fails = remote_woken._change, [OSError("full")]

    def change(*args: Any) -> None:
        if fails:
            raise fails.pop()
        real(*args)

    monkeypatch.setattr(remote_woken, "_change", change)
    assert (await _continue(world, "w1")).status == 200
    assert crew_pause.record(BOT) is not None and BOT in woken._stored()
    assert (await _continue(world, "w2")).status == 200
    assert crew_pause.record(BOT) is None
    await async_wait_until(
        lambda: woken._stored() == {} and remote_woken._woken == {}, ignoring=(PermissionError,)
    )
    assert fails == []


@pytest.mark.asyncio
@pytest.mark.parametrize("for_end", [True, False])
async def test_a_pause_put_back_keeps_the_record_only_when_it_is_for_the_end(
    world, monkeypatch, for_end
) -> None:
    """A refused Continue puts the pause for the end back. A Resume that could not hand a worker
    back holds it by an ordinary pause, whose own Resume asks for no record."""
    monkeypatch.setattr(remote_woken, "_woken", None)
    woken._mark_over(None)
    crew_pause.resume(BOT)
    crew_pause.pause(BOT, ["w1"], ["w1"], owner_only=for_end)
    await remote_woken._settle(world, BOT)
    assert list(woken._stored()) == ([BOT] if for_end else [])


@pytest.mark.asyncio
async def test_a_new_wake_takes_the_place_of_a_record_that_is_over(kit) -> None:
    chat = _ChatSlot("w1")
    _typed(chat, "the owner's words")
    kit.slots["w1"]._queue = chat._queue
    await _end_it(kit)
    told = remote_woken.ends_told(GRANT)
    assert await remote_woken.mark(kit.state, BOT, GRANT, told) is True
    row = woken._stored()[BOT]
    assert row["stage"] == "woken"
    # The old pause still stands: after a restart its Resume sends what the owner typed.
    kit.slots["w1"]._queue = _restarted(chat)._queue
    assert (await _resume(kit.state)).status == 200
    (entry,) = kit.slots["w1"]._queue
    assert entry[RESTORED_SEND_CHOSEN_KEY] is True
    await remote_woken._settle(kit.state, BOT)
    assert woken._stored()[BOT]["stage"] == "woken"  # the Resume of the old pause leaves it
    await woken._stop(kit)


@pytest.mark.parametrize("first", ["another card", "the chosen one"])
def test_a_chosen_card_runs_from_any_place_in_the_queue(first) -> None:
    slot = _ChatSlot("w1")
    _typed(slot, "one")
    _typed(slot, "two")
    slot = _restarted(slot)
    assert not handler.runs_queued(slot, stopped=False, cards_wait=True)
    chosen = slot._queue[1 if first == "another card" else 0]
    chosen[RESTORED_SEND_CHOSEN_KEY] = True
    assert handler.runs_queued(slot, stopped=False, cards_wait=True)
    assert handler._chosen_card(slot) is chosen


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", [1, None], ids=["the second is chosen", "none is"])
async def test_a_drain_sends_the_chosen_card_past_the_first(monkeypatch, chosen) -> None:
    slot = _ChatSlot("w1")
    _typed(slot, "one")
    _typed(slot, "two")
    slot = _restarted(slot)
    if chosen:
        slot._queue[chosen][RESTORED_SEND_CHOSEN_KEY] = True
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", AsyncMock(return_value=True))
    state = SimpleNamespace(get_slot=lambda _key: slot, push_slots_update=Mock())
    assert await handler.drain_held_queue(state, slot, send_restored=True) == "drained"
    marked = [bool(card.get(RESTORED_SEND_CHOSEN_KEY)) for card in slot._queue]
    assert marked == ([False, True] if chosen else [True, False])


# ── the pause file ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["{", "[]", '{"paused": 7}', f'{{"paused": {{"{BOT}": null}}}}'])
async def test_a_damaged_pause_file_pauses_the_bot_again(kit, monkeypatch, text) -> None:
    """Else the Bot's work would go on: that file held the only pause. What the owner typed during
    that pause is not dropped by the new one: it waits as a card."""
    await _marked(kit)
    await woken._run(kit)
    remote_woken.grant_ended(kit.state, GRANT)
    await async_wait_until(
        lambda: woken._stored()[BOT]["stage"] == "paused", ignoring=(PermissionError,)
    )
    await woken._stop(kit)
    _idle(kit)
    chat = _ChatSlot("w1")
    _typed(chat, "typed during the pause")
    kit.slots["w1"]._queue = _restarted(chat)._queue
    crew_pause._path().write_text(text)
    crew_pause._loaded_from = None
    crew_pause.load()
    assert crew_pause.lost(BOT) and not crew_pause.root_paused(BOT)
    woken._again(monkeypatch)
    assert remote_woken.unsettled(kit.state, "w1")  # a restart's resume leaves it out
    await _restart(kit, monkeypatch)
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    assert crew_pause.root_paused(BOT) and crew_pause.record(BOT)["owner_only"] is True
    assert _texts(kit.slots["w1"]) == ["typed during the pause"]
    await woken._stop(kit)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["cleaned", "over"])
async def test_a_pause_lost_after_the_end_was_applied_comes_back(kit, monkeypatch, stage) -> None:
    """Nobody pressed Resume, so a waiting wake must not start the Bot. What went is said once."""
    woken._mark_over(kit, stage=stage, done=["a"], items=[{"kind": "turn", "text": "x"}])
    crew_pause._path().parent.mkdir(parents=True, exist_ok=True)
    crew_pause._path().write_text("{")
    _idle(kit)
    remote_woken._watch(kit.state)
    await remote_woken.first_look(kit.state)
    assert remote_woken.holds_wake(kit.state, BOT) and remote_woken.ending(BOT)
    await woken._run(kit)
    await async_wait_until(lambda: crew_pause.root_paused(BOT) and not remote_woken.ending(BOT))
    assert crew_pause.record(BOT)["owner_only"] is True and not crew_pause.lost(BOT)
    assert woken._stored()[BOT]["kept"] == ["q1:hash"]
    assert _dropped(kit) == ([1] if stage == "cleaned" else [])
    assert (await _resume(kit.state)).status == 200  # lifted by the owner, so it is not lost
    assert not crew_pause.lost(BOT) and not remote_woken.ending(BOT)
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_damaged_pause_file_is_made_good_for_each_bot_over_a_restart(
    kit, monkeypatch
) -> None:
    """The new pause of the first Bot writes the file anew, and the gateway dies before the second
    one's: that file still says that a pause is missing."""
    eve = "member-eve"
    woken._mark_over(kit)
    rows = {key: {**remote_woken._woken[BOT], "end": key} for key in (BOT, eve)}
    remote_woken._write(rows)
    monkeypatch.setattr(remote_woken, "_woken", rows)
    crew_pause._path().parent.mkdir(parents=True, exist_ok=True)
    crew_pause._path().write_text("{")
    crew_pause._loaded_from = None
    crew_pause.load()
    crew_pause.pause(BOT, ["w1"], [], owner_only=True)
    _idle(kit)
    await _restart(kit, monkeypatch)
    await async_wait_until(lambda: crew_pause.root_paused(eve) and not remote_woken.ending(eve))
    assert crew_pause.record(eve)["owner_only"] is True and crew_pause.root_paused(BOT)
    # Nothing is missing now: a Bot that is woken later is not paused over this damage.
    await async_wait_until(lambda: not crew_pause.lost("member-new"))
    crew_pause.pause("chat-other", [], [])
    assert "damaged" not in json.loads(crew_pause._path().read_text())
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_damaged_pause_file_is_made_good_when_no_bot_was_woken(kit, monkeypatch) -> None:
    """The first look comes before the saved chats are back, and there is a next one."""
    crew_pause._path().parent.mkdir(parents=True, exist_ok=True)
    crew_pause._path().write_text("{")
    crew_pause._loaded_from = None
    kit.state.restoring = True
    monkeypatch.setattr(owed_tabs, "over", lambda state: not state.restoring)
    watch = remote_woken._watch(kit.state)
    await remote_woken.first_look(kit.state)
    assert crew_pause.lost("any chat")
    assert await remote_woken._look(kit.state, watch) == remote_woken.RESTORE_LOOK_SECS
    kit.state.restoring = False
    with monkeypatch.context() as unreadable:  # the file cannot be read just then
        unreadable.setattr(crew_pause, "ensure_loaded", AsyncMock(return_value=False))
        assert await remote_woken._look(kit.state, watch) is not None
    assert await remote_woken._look(kit.state, watch) is None
    crew_pause.pause("chat-other", [], [])
    assert "damaged" not in json.loads(crew_pause._path().read_text())


def test_a_whole_pause_file_keeps_no_list_of_the_pauses_that_were() -> None:
    for n in range(3):
        crew_pause.pause(f"chat-{n}", [], [])
        crew_pause.resume(f"chat-{n}")
    assert not crew_pause._seen


@pytest.mark.parametrize("text", [None, "{}", '{"paused": {}}'])
def test_a_pause_file_that_is_whole_or_not_there_lost_nothing(text) -> None:
    if text is not None:
        crew_pause._path().parent.mkdir(parents=True, exist_ok=True)
        crew_pause._path().write_text(text)
    crew_pause._loaded_from = None
    assert crew_pause.lost(BOT)  # nobody can say before it is read
    crew_pause.load()
    assert crew_pause.lost(BOT) is (text == "{}")


@pytest.mark.asyncio
async def test_the_last_step_does_not_wait_for_the_pause_file(kit, monkeypatch) -> None:
    woken._mark(monkeypatch, stage="cleaned", done=["a"], items=[{"kind": "turn", "text": "x"}])
    await asyncio.to_thread(remote_woken._change, BOT, lambda row: row)

    async def unreadable() -> bool:
        return False

    monkeypatch.setattr(crew_pause, "ensure_loaded", unreadable)
    await woken._run(kit)
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    assert _dropped(kit) == [1]
    # Nobody can say that its pause still stands, so no waiting wake starts the Bot.
    assert crew_pause.lost(BOT) and remote_woken.holds_wake(kit.state, BOT)
    await woken._stop(kit)


@pytest.mark.asyncio
async def test_a_restart_asks_no_credential_before_it_says_who_waits(kit, monkeypatch) -> None:
    """A store of credentials that hangs must not hold the chats of everybody else."""
    await _marked(kit)
    woken._again(monkeypatch)
    kit.state._remote_woken_watch = None

    def asked(_grant: str) -> float:
        raise AssertionError("asked")

    monkeypatch.setattr(remote_woken, "_ends_at", asked)
    await remote_woken.first_look(kit.state)
    assert remote_woken.unsettled(kit.state, "w1") is True
    assert remote_woken.unsettled(kit.state, "other") is False


# ── the gateway's own patrol ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_end_removes_the_patrols_that_the_gateway_armed(kit, monkeypatch) -> None:
    """Such a patrol wakes the Bot for open work long after the Resume. A watch that somebody
    asked for, one that is stopped, and those of other chats stay."""

    def loop(name: str, **kw: Any) -> Any:
        return SimpleNamespace(**{"id": name, "active": True, "default_patrol": True, **kw})

    loops = {
        BOT: loop("bot"),
        "w1": loop("w1", default_patrol=False),
        "w2": loop("w2", active=False),
        "other": loop("other"),
    }
    busy = [1]

    async def remove(loop_id: str, *, precondition: Any, stop_reason: str) -> bool:
        assert crew_pause.root_paused(BOT) and stop_reason
        if busy:  # the store was busy: asked again
            busy.pop()
            return False
        (key,) = [key for key, one in loops.items() if one.id == loop_id and precondition(one)]
        del loops[key]
        return True

    service = SimpleNamespace(get_by_slot=loops.get, remove=remove)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    await _end_it(kit)
    assert set(loops) == {"w1", "w2", "other"} and busy == []
    assert _dropped(kit) == []  # it is no work that the owner could ask for again
    await woken._stop(kit)
