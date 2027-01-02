"""Once a remote credential ended, only what the owner typed stays in its Bot and the Bot's
workers (``dashboard.remote_ended``): the rest is dropped, and Resume starts none of it."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_remote_woken as woken
from test_crew_pause import _req

from kiro_crew import crew_pause
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import (
    limit_continue,
    mate_thread_wakes,
    remote_ended,
    remote_woken,
    session_control,
)
from kiro_crew.dashboard import slot_queue_repository as sqr
from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until

BOT, GRANT = woken.BOT, woken.GRANT
routes, ending, _store = woken.routes, woken.ending, woken._store


def _texts(slot: Any) -> list[str]:
    return [entry["content"] for entry in slot._queue]


def _state_of(*slots: Any) -> Any:
    by_key = {slot.key: slot for slot in slots}
    told: list[Any] = []
    return SimpleNamespace(
        get_slot=by_key.get,
        _slots=by_key,
        subagents=None,
        broadcast_ws=lambda *event: told.append(event),
        told=told,
        _background_tasks=set(),
        _mate_wakes_taken_back=True,
    )


def _typed(slot: Any, text: str) -> str:
    return slot.queue_append(text, directive_user_origin=True, directive_owner_origin=True)


def _restarted(slot: Any, **edit: Any) -> Any:
    """*slot* as the next start of the gateway reads it, with *edit* made to the saved file."""
    saved = json.loads(json.dumps(sqr.durable_queue_entries(slot._queue)))
    again = _ChatSlot(slot.key)
    again._queue[:] = sqr.sanitize_restored_queue([{**entry, **edit} for entry in saved])
    return again


@pytest.mark.asyncio
async def test_only_what_the_gateway_marked_as_the_owners_is_kept(monkeypatch) -> None:
    slot, worker = _ChatSlot(BOT), _ChatSlot("w1")
    slot.queue_append("from another session", meta={"relay": {"senderKey": "other"}})
    kept = _typed(slot, "the owner's words")
    slot.queue_append("a person who is not the owner", directive_user_origin=True)
    slot.queue_append("a sub-agent is done", SUBAGENT_COMPLETION_KIND)
    slot._pending_synthesis = True
    worker.queue_append("the owner says: go on")  # its text claims it, no mark does
    worker_kept = _typed(worker, "to the worker")
    state = _state_of(slot, worker)
    mate_thread_wakes._pending(state)[BOT] = {"w1": {"turns": 1}}
    mate_thread_wakes._pending(state)["member-eve"] = {"e1": {"turns": 1}}
    mate_thread_wakes._user_actions(state)[BOT] = ["[User action] x"]
    monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "changed", lambda _state: 1)
    discarded: list[str] = []
    monkeypatch.setattr(
        session_control,
        "notify_send_origin_discarded",
        lambda _state, **kw: discarded.append(kw["text"]),
    )

    gone = remote_ended.drop_rest(state, [BOT], [BOT, "w1", "closed"], [])
    assert sorted(one.kind for one in gone) == ["message"] * 4 + ["report"] * 2
    assert len({one.ident for one in gone}) == 6

    assert [entry["id"] for entry in slot._queue] == [kept]
    assert [entry["id"] for entry in worker._queue] == [worker_kept]
    assert slot._pending_synthesis is False
    assert mate_thread_wakes._pending(state) == {"member-eve": {"e1": {"turns": 1}}}
    assert mate_thread_wakes._user_actions(state) == {}
    assert discarded == [
        "from another session",
        "a person who is not the owner",
        "the owner says: go on",
    ]
    assert len(state.told) == 3
    assert remote_ended.drop_rest(state, [BOT], [BOT, "w1"], []) == []


def test_a_notice_names_a_piece_in_one_short_masked_line() -> None:
    def line(text: str) -> str:
        (one,) = remote_ended.listed([remote_ended.Dropped("message", text, "i")])
        assert one["kind"] == "message" and len(one["text"]) <= 80
        return one["text"]

    assert line("  fix\n the   build ") == "fix the build"
    assert line("x" * 90) == "x" * 79 + "…"
    secret = github_classic(seed=1)
    assert secret not in line(f"use {secret} now")
    # Where the scan ends inside one, no pattern knows it any more.
    assert line(" " * 990 + secret) == line(secret) and secret[:10] not in line(secret)
    assert line("a" + " " * 989 + secret) == "a"
    many = [remote_ended.Dropped("turn", str(n), str(n)) for n in range(60)]
    assert len(remote_ended.listed(many)) == 50 and len(remote_ended.listed(many, 48)) == 2
    assert remote_ended.listed(many, 50) == []


@pytest.mark.parametrize("edit", [{}, {"content": "another text"}, {"id": "q-other"}])
def test_after_a_restart_the_record_alone_says_what_the_owner_typed(edit) -> None:
    slot = _ChatSlot(BOT)
    _typed(slot, "the owner's words")
    names, void = remote_ended.at_end(_state_of(slot), [BOT], [BOT], [])
    assert len(names) == 1 and void == []
    again = _restarted(slot, _directive_owner_origin=True, **edit)
    state = _state_of(again)
    unnamed, all_of_it = remote_ended.at_end(state, [BOT], [BOT], [])
    assert unnamed == [] and len(all_of_it) == 1  # the saved file vouches for nothing
    assert remote_ended.at_end(state, [BOT], [BOT], names)[0] == ([] if edit else names)
    assert remote_ended.drop_rest(state, [BOT], [BOT], [], names) == []
    # Resume sends it without another press, as it does with no restart. What the record does not
    # name waits for that press.
    (left,) = again._queue
    assert left.get(sqr.RESTORED_SEND_CHOSEN_KEY, False) is not bool(edit)
    done = [one.ident for one in all_of_it]
    assert remote_ended.drop_rest(state, [BOT], [BOT], done) == all_of_it and again._queue == []


def test_a_report_counted_at_the_end_goes_after_a_restart_too() -> None:
    """It comes back as a plain message, which no mark says anything about."""
    slot = _ChatSlot(BOT)
    slot.queue_append("a sub-agent is done", SUBAGENT_COMPLETION_KIND)
    _names, (report,) = remote_ended.at_end(_state_of(slot), [BOT], [BOT], [])
    again = _ChatSlot(BOT)
    again.queue_append("a sub-agent is done")
    again._queue[0].update(id=slot._queue[0]["id"], **{sqr.RESTORED_QUEUE_KEY: True})
    (gone,) = remote_ended.drop_rest(_state_of(again), [BOT], [BOT], [report.ident])
    assert (report.kind, gone.kind) == ("report", "message") and again._queue == []


def test_a_pause_for_an_ended_credential_owes_only_the_owners_turns() -> None:
    crew_pause.pause("root", ["w1", "w2", "w3"], ["w1"])  # the owner's own pause, earlier
    crew_pause.pause("root", ["w1", "w2", "w3"], ["w2"], ["w3"], owner_only=True)
    crew_pause._loaded_from = None  # a restart
    crew_pause.load()
    assert [key for key in ("w1", "w2", "w3") if crew_pause.owes(key)] == ["w2"]
    # A turn that the pause refuses later: ended, and owed to nobody, unless the owner typed it.
    for key in ("root", "w3"):
        assert crew_pause.owe_turn(key) is True and not crew_pause.owes(key)
    assert crew_pause.owe_turn("w3", owner=True) is True and crew_pause.owes("w3")
    crew_pause.pause("root", ["w1"], [])  # the owner presses Pause again: still so
    assert crew_pause.owe_turn("root") is True and not crew_pause.owes("root")
    crew_pause.resume("root")
    assert not crew_pause.void_roots("w1")


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_resume_runs_what_the_owner_typed_and_nothing_else(
    routes, ending, monkeypatch, restart
) -> None:
    woken._Trees(monkeypatch)
    monkeypatch.setattr(mate_thread_wakes.mate_pending_writer, "changed", lambda _state: 1)
    slots, state = ending.slots, ending.state
    chats = {key: _ChatSlot(key) for key in (BOT, "w1")}
    _typed(chats[BOT], "the owner's words")
    for chat in chats.values():
        chat.queue_append("what the credential's work sent")
    for key, chat in chats.items():
        slots[key]._queue = chat._queue
        slots[key].queue_depth = 0
    slots["w1"]._turn_owner_sent = True  # the owner typed the turn that w1 runs
    mate_thread_wakes._pending(state)[BOT] = {"w1": {"turns": 1}}
    await woken._run(ending)
    first: list[Any] = []
    if restart:
        # The gateway dies at the first stop: the record must name what is kept by then.
        from kiro_crew.dashboard.handlers import crew_pause as handler

        async def dies(*_args: Any) -> None:
            first.append(woken._stored())
            await asyncio.Event().wait()

        real = handler._pause
        monkeypatch.setattr(handler, "_pause", dies)
        remote_woken.grant_ended(state, GRANT)
        await async_wait_until(lambda: bool(first))
        await woken._stop(ending)
        assert first[0][BOT]["stage"] == "ended" and len(first[0][BOT]["kept"]) == 1
        monkeypatch.setattr(handler, "_pause", real)
        for key, chat in chats.items():
            slots[key]._queue = _restarted(chat)._queue
            slots[key]._turn_owner_sent = slots[key].running = False
        for row in ending.rows:
            row["running"] = row["pending_approval"] = False
        slots["w2"].running = False
        mate_thread_wakes._pending(state)[BOT] = {"w1": {"turns": 1}}  # read back from its file
        state._remote_woken_watch = None
        assert woken._again(monkeypatch)[BOT]["stage"] == "ended"
        await woken._run(ending)
    else:
        remote_woken.grant_ended(state, GRANT)
    await async_wait_until(lambda: bool(ending.calls["notice"] if restart else ending.refused[2:]))
    for slot in slots.values():
        slot.running = False
    # The end is over. The record names the owner's words until the Resume, over a restart too.
    await async_wait_until(
        lambda: woken._stored()[BOT]["stage"] == "over", ignoring=(PermissionError,)
    )
    assert len(woken._stored()[BOT]["kept"]) == 1 and not remote_woken.ending(BOT)
    assert mate_thread_wakes._pending(state) == {}
    assert _texts(slots[BOT]) == ["the owner's words"] and _texts(slots["w1"]) == []
    # Two queued messages and a report; without the restart also the Bot's turn and w2's.
    assert ending.calls["notice"][-1]["dropped"] == (3 if restart else 5)
    for key in (BOT, "w1"):
        slots[key].queue_depth = len(slots[key]._queue)
    resp = await routes.handler.api_crew_resume(_req(state, BOT))
    assert resp.status == 200
    assert ending.calls["drain"] == [BOT]
    assert ending.calls["continue"] == ([] if restart else ["w1"])
    await async_wait_until(lambda: woken._stored() == {}, ignoring=(PermissionError,))
    await woken._stop(ending)


def test_a_wake_stays_only_while_the_gateway_knows_who_asked_for_it() -> None:
    """An app's and the owner's program's wait under their own names; any other name goes."""
    state = _state_of()
    owners = owner_wake._entry("ada", "m1")
    wakes = mate_thread_wakes.app_wakes(state)
    wakes[BOT] = {"mail": ["a1"], owners: ["o1"], "": ["x1"], "someone:else": ["x2", "x3"]}
    wakes["another-bot"] = {"": ["y1"]}
    assert remote_ended.drop_rest(state, [BOT], [BOT], []) == []  # cancelled, and not counted
    assert wakes == {BOT: {"mail": ["a1"], owners: ["o1"]}, "another-bot": {"": ["y1"]}}


@pytest.mark.asyncio
async def test_the_count_is_a_row_the_bots_own_chat_draws_and_no_cut_turn(monkeypatch) -> None:
    from kiro_crew.dashboard import state as dash_state
    from kiro_crew.dashboard.handlers.crew_pause import say_dropped

    rows: list[dict[str, Any]] = []

    def append(_state: Any, _slot: Any, role: str, text: str, _cls: str, *, meta: Any) -> None:
        rows.append({"role": role, "content": text, "meta": meta})

    monkeypatch.setattr(dash_state, "append_and_surface", append)
    state = _state_of(_ChatSlot(BOT))
    state.flush_slot_now = lambda _slot: True
    await say_dropped(state, BOT, 2, [], {"at_resume": True, "end": "e"})
    # ``isCrewmateChatRow`` draws a card row there and never a notice row.
    assert [(row["role"], row["meta"]["dropped"]) for row in rows] == [("card", 2)]
    asked = {"role": "user", "content": "go"}
    done = {"role": "assistant", "content": "done"}
    boom = {"role": "error", "content": "boom"}
    assert dash_state.is_turn_interrupted([asked, done, *rows]) is False
    assert dash_state.is_turn_interrupted([asked, done, boom, *rows]) is True


@pytest.mark.asyncio
async def test_resume_drops_what_came_in_after_the_end_was_applied(
    routes, ending, monkeypatch
) -> None:
    woken._Trees(monkeypatch)
    for slot in ending.slots.values():
        slot.running = False
    for row in ending.rows:
        row["running"] = row["pending_approval"] = False
    await woken._run(ending)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(woken._applied, ignoring=(PermissionError,))
    armed: list[str] = []
    monkeypatch.setattr(limit_continue, "cancel", armed.append)
    before = _ChatSlot(BOT)
    _typed(before, "typed while it was paused, before another restart")
    late = _restarted(before)
    late.queue_append("the turn that a restart cut")
    _typed(late, "typed since")
    ending.slots[BOT]._queue = late._queue
    ending.state._mate_wakes_taken_back = False  # the reports of before the restart: not read yet
    resp = await routes.handler.api_crew_resume(_req(ending.state, BOT))
    assert resp.status == 503 and crew_pause.root_paused(BOT) and len(late._queue) == 3
    ending.state._mate_wakes_taken_back = True
    resp = await routes.handler.api_crew_resume(_req(ending.state, BOT))
    assert resp.status == 200 and len(late._queue) == 2
    # The record does not name it, so nobody vouches for a restored message: it waits for the owner's press.
    assert sqr.RESTORED_SEND_CHOSEN_KEY not in late._queue[0]
    assert BOT in armed  # nor does a turn go on when the usage limit resets
    told = ending.calls["notice"][-1]
    assert (told["dropped"], told["at_resume"]) == (1, True)
    assert told["items"] == [{"kind": "message", "text": "the turn that a restart cut"}]
    await woken._stop(ending)


@pytest.mark.asyncio
async def test_a_bot_that_already_runs_keeps_its_own_messages_when_the_rest_resumes(
    routes, ending, monkeypatch
) -> None:
    """An earlier Resume let the Bot go and left a worker held: only that one is passed over."""
    chats = {key: _ChatSlot(key) for key in (BOT, "w1")}
    for key, chat in chats.items():
        chat.queue_append("from another session")
        ending.slots[key]._queue = chat._queue
        ending.slots[key].running = False
    pause = {"root_released": True, "held": ["w1"], "tree": ["w1"]}
    monkeypatch.setattr(crew_pause, "record", lambda _root: pause)
    ending.state._mate_wakes_taken_back = True
    assert await remote_woken.clear(ending.state, BOT) is True
    assert [meta["dropped"] for meta in ending.calls["notice"]] == [1]
    assert (_texts(ending.slots[BOT]), _texts(ending.slots["w1"])) == (["from another session"], [])
