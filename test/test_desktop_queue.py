"""A request of the desktop panel that waits for the one before it, then starts by itself.

The panel's asks and Stops, its words (``POST /api/chat``), the chats' queues and their drains
are real, and so is what starts a run of a turn's words (``desktop_run.begin``). The turn itself
is a stand-in that ends when a test says so; the hold runs on fakes.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, AsyncIterator, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import steer_requeue_helpers
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_desktop_routine import _job, _Looks, _stored

from kiro_crew.computer_use import desktop_agent
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.config import KiroCrewConfig
from kiro_crew.cron_service.claims import _RunClaim
from kiro_crew.dashboard import (
    chat_handlers,
    chat_runner,
    desktop_queue,
    desktop_routine,
    desktop_run,
    desktop_run_end,
    queue_edit_hold,
    webhook_queue,
)
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
from kiro_crew.dashboard.slot_queue_repository import (
    PUT_BACK_KEY,
    RESTORED_QUEUE_KEY,
    RESTORED_SEND_CHOSEN_KEY,
)
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.subagent_manager import spawn_tree
from kiro_crew.testing.wait import async_wait_until, finished

_patch_sel = steer_requeue_helpers._patch_sel
pytestmark = [pytest.mark.usefixtures("_patch_sel"), pytest.mark.asyncio]
FACTS = desk.Facts(computer_use_on=True, preview=True)
NOT_STARTED = "I did not start this. "


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[hold_mod.Hold]:
    fresh = hold_mod.Hold(idle_reader=lambda _t: 3600.0, frontmost=lambda _p: True)
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


class _Panel:
    """The panel as the gateway sees it, and the turns its words started."""

    def __init__(self, client: TestClient, agent: Any) -> None:
        self.client, self.agent, self.state = client, agent, agent.state
        #: slot key -> what ends the turn that runs there.
        self.turns: dict[str, asyncio.Event] = {}
        #: The words of every turn whose run started, and of every one whose did not.
        self.began: list[str] = []
        self.refused: list[str] = []
        self.sent = 0
        #: How often the line looked at a request that waits.
        self.looked = 0

    async def ask(self, *, new: bool = True, waits: bool = True) -> "tuple[int, dict[str, Any]]":
        self.sent += 1
        body = {"new": new, "send_id": f"desktop-{self.sent}", **({"waits": True} if waits else {})}
        answer = await self.client.post(f"{desk.PATH}/ask", json=body)
        return answer.status, await answer.json()

    async def say(
        self, words: str, *, steer: bool = False, **ask: Any
    ) -> "tuple[dict[str, Any], dict[str, Any]]":
        """Ask, then send *words*: both answers."""
        status, asked = await self.ask(**ask)
        assert status == 200, asked
        return asked, await self.send(words, asked["slot"], steer=steer)

    async def send(self, words: str, slot: str, *, steer: bool = False) -> "dict[str, Any]":
        body = {"slot": slot, "message": words, "meta": {"sendId": f"desktop-{self.sent}"}}
        if steer:
            body["steer"] = True
        answer = await self.client.post("/api/chat?ws=1", json=body)
        return {"status": answer.status, **await answer.json()}

    async def chat(self, words: str, slot: str) -> "dict[str, Any]":
        """Send *words* from the chat page: no request of the panel."""
        body = {"slot": slot, "message": words, "meta": {"sendId": f"page-{words}"}}
        return await (await self.client.post("/api/chat?ws=1", json=body)).json()

    async def stop(
        self, *, ago: float = 0.0, fresh: bool = False, lost: bool = False
    ) -> "dict[str, Any]":
        """*ago*, *fresh*: as the app sends it, and at once or later. Else as the panel does."""
        at = f"?pressed={int((time.time() - ago) * 1000)}" if ago else "?lost=1" if lost else ""
        at += "&fresh=1" if fresh else ""
        return await (await self.client.post(f"{desk.PATH}/stop{at}")).json()

    async def waiting(self) -> int:
        return (await (await self.client.get(desk.PATH)).json())["waiting"]

    async def end(self, slot: str) -> None:
        task = self.state._slots[slot].task
        self.turns.pop(slot).set()
        await async_wait_until(task.done, describe=lambda: "the turn's end")

    async def until(self, *began: str) -> None:
        await async_wait_until(
            lambda: self.began == list(began),
            describe=lambda: f"{began}, not {self.began}",
        )

    async def looks(self) -> None:
        """Two whole looks of the line at what waits, from now."""
        upto = self.looked + 3 * max(1, len(self.agent.line))
        await async_wait_until(lambda: self.looked >= upto, describe=lambda: f"look {upto}")


@pytest_asyncio.fixture
async def panel(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, held: hold_mod.Hold
) -> AsyncIterator[_Panel]:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(desk, "preview_on", lambda: True)
    monkeypatch.setattr(desk, "read_facts", lambda: FACTS)
    monkeypatch.setattr(desk, "_allowed_now", lambda _front: True)
    monkeypatch.setattr(desktop_queue, "LOOK_SECS", 0.0)

    async def voice_stop(request: Any) -> Any:
        request[desk.RUN_KEY] = held.snapshot().run_id
        return await desk.api_desktop_agent_stop(request)

    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    app = _make_app(state)
    app.router.add_get(desk.PATH, desk.api_desktop_agent_read)
    app.router.add_post(f"{desk.PATH}/ask", desk.api_desktop_agent_ask)
    app.router.add_post(f"{desk.PATH}/stop", desk.api_desktop_agent_stop)
    app.router.add_post(f"{desk.PATH}/pause", desk.api_desktop_agent_pause)
    app.router.add_post(f"{desk.PATH}/resume", desk.api_desktop_agent_resume)
    app.router.add_post(f"{desk.PATH}/voice-stop", voice_stop)
    app.router.add_post("/api/chat/slots/{slot}/interrupt", turn_stop.api_chat_slot_interrupt)
    desk.bind_desktop_agent(app, is_macos=lambda: True)
    agent = desk.desktop_agent_for(app)
    assert agent is not None
    agent.read_facts = lambda: FACTS

    async def turn(state_: Any, slot: Any, message: str, **how: Any) -> None:
        [row] = [r for r in slot.messages if r.get("role") == "user"][-1:]
        runs = SimpleNamespace(
            state=state_,
            slot=slot,
            message=message,
            regenerate_hint=None,
            _current_replay_message=row,
            _directive_owner_origin=how.get("_directive_owner_origin", False),
            _directive_user_origin=how.get("_directive_user_origin", False),
            _synthetic_recovery_turn=False,
            _synthetic_payload=False,
            _queued_entries=(),
            _prompt_depth=0,
            _desktop_began=None,
        )
        if await desktop_run.begin(runs):
            here.refused.append(message)
            return
        run = held.snapshot()
        here.began.append(message)
        over = here.turns[slot.key] = asyncio.Event()
        try:
            await over.wait()
        finally:
            held.turn_ended(run.session_key, run_id=run.run_id)
            stopped, slot._stop_state = slot._stop_state, "idle"  # as a turn's end leaves it
            if slot._queue and stopped != "killing" and not slot._desktop_stopping:
                await chat_runner._start_next_queued_turn(state_, slot)

    stands = desktop_queue.Line._stands

    def looked(line: Any, request: Any) -> bool:
        here.looked += 1
        return stands(line, request)

    monkeypatch.setattr(desktop_queue.Line, "_stands", looked)
    monkeypatch.setattr(chat_runner, "_run_chat", turn)
    monkeypatch.setattr(chat_handlers, "_run_chat", turn)
    async with TestClient(TestServer(app)) as client:
        here = _Panel(client, agent)
        yield here
        if (serving := agent.line._serving) is not None:  # it starts no turn behind this
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
        for slot in state._slots.values():
            slot._queue.clear()  # nor does the end of a turn
            if slot.task is not None:
                slot.task.cancel()
                await asyncio.gather(slot.task, return_exceptions=True)
    desktop_agent.identity.clear_lookups()


async def test_requests_wait_their_turn_and_start_by_themselves_in_order(panel: _Panel) -> None:
    first, sent = await panel.say("one")
    assert "waits" not in first and "queued" not in sent
    await panel.until("one")
    second, sent = await panel.say("two")
    assert second["waits"] is True and sent["queued"] is True
    third, _ = await panel.say("three")
    assert len({first["slot"], second["slot"], third["slot"]}) == 3
    await panel.looks()
    assert panel.began == ["one"] and await panel.waiting() == 2
    # The panel stays with the run that goes on.
    assert panel.agent.current_slot().key == first["slot"]
    await panel.end(first["slot"])
    await panel.until("one", "two")
    assert panel.agent.current_slot().key == second["slot"] and await panel.waiting() == 1
    await panel.end(second["slot"])
    await panel.until("one", "two", "three")
    assert await panel.waiting() == 0 and panel.refused == []


async def test_two_that_wait_in_one_chat_start_one_after_the_other(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    for words in ("two", "three"):
        asked, _ = await panel.say(words, new=False)
        assert asked["slot"] == first["slot"]
    await panel.end(first["slot"])
    await panel.until("one", "two")
    await panel.looks()
    assert panel.began == ["one", "two"]
    await panel.end(first["slot"])
    await panel.until("one", "two", "three")


async def test_a_panel_that_does_not_ask_to_wait_is_told_busy_as_before(panel: _Panel) -> None:
    first, _ = await panel.say("one", waits=False)
    await panel.until("one")
    for new in (True, False):
        status, answer = await panel.ask(new=new, waits=False)
        assert (status, answer["code"]) == (409, desk.ERR_BUSY)
    assert len(panel.state._slots) == 1 and first["slot"] in panel.state._slots
    bad = await panel.client.post(f"{desk.PATH}/ask", json={"waits": "yes"})
    assert (bad.status, (await bad.json())["code"]) == (400, "invalid_waits")


async def test_a_stop_ends_what_waits_and_says_so(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    same, _ = await panel.say("three", new=False)
    assert same["slot"] == first["slot"]
    stopping = asyncio.create_task(panel.stop())
    await async_wait_until(lambda: panel.agent.stop is not None, describe=lambda: "the Stop")
    panel.turns.pop(first["slot"]).set()
    assert (await stopping)["cleared"] == 2
    await async_wait_until(
        lambda: sorted(panel.refused) == ["three", "two"], describe=lambda: str(panel.refused)
    )
    assert panel.began == ["one"] and await panel.waiting() == 0
    for key, words in ((second["slot"], "two"), (first["slot"], "three")):
        said, line = panel.state._slots[key].messages[-2:]
        assert said["content"] == words and line["content"].startswith(NOT_STARTED)


@pytest.mark.parametrize("fresh", [True, False], ids=["the_press_itself", "sent_again"])
async def test_a_stop_of_the_app_ends_what_was_asked_for_before_its_press(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, fresh: bool
) -> None:
    """It says when it was pressed: the app signs in first, and sends one again that got no
    answer. What was drawn since stays only where it is sent again."""
    drawn: list[float] = []
    monkeypatch.setattr(desktop_agent, "end_drawings", lambda *_a, ago: drawn.append(ago))
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    panel.agent.asked_at -= 60.0
    [two] = panel.agent.line._requests
    two.ask = replace(two.ask, made=two.ask.made - 60.0)
    third, _ = await panel.say("three")  # behind the press
    stopping = asyncio.create_task(panel.stop(ago=30.0, fresh=fresh))
    await async_wait_until(lambda: panel.agent.stop is not None, describe=lambda: "the Stop")
    assert panel.agent.line.ended() == 1 and [ago > 0 for ago in drawn] == [not fresh]
    panel.turns.pop(first["slot"]).set()
    await stopping
    await panel.until("one", "three")
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    # One more of that Stop is not of the run that was asked for since, which tells no more of it.
    assert (await panel.stop(ago=30.0))["cleared"] == 0
    assert panel.agent.hold.snapshot().state == "running"
    await panel.end(third["slot"])


async def test_a_request_right_after_stop_is_taken(panel: _Panel, held: hold_mod.Hold) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    # The Stop goes on: a helper of the run has not ended yet.
    run = held.stop(ending=True)
    status, answer = await panel.ask(waits=False)
    assert (status, answer["code"]) == (409, desk.ERR_BUSY)
    asked, _ = await panel.say("two")
    assert asked["waits"] is True
    await panel.end(first["slot"])
    await panel.looks()
    assert panel.began == ["one"]
    held.stop_done(run.run_id)
    await panel.until("one", "two")
    assert held.snapshot().state == "running"


async def test_a_request_goes_before_a_routine_that_waited_first(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both wait for the run that goes on. The request keeps its place also while nothing goes on
    and an open editor holds it."""
    monkeypatch.setattr(desktop_routine, "_WAIT_LOOK_SECS", 0.0)
    monkeypatch.setattr(desktop_routine, "_screen_locked", lambda: False)
    routine, looks = _job(), _Looks(monkeypatch)
    _stored(panel, routine)
    first, _ = await panel.say("one")
    await panel.until("one")
    claim = _RunClaim("scheduled", time.time())
    waits = asyncio.create_task(desktop_routine.wait_to_start(panel.state, routine, claim))
    await looks.more()
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    [entry] = slot._queue
    queue_edit_hold.place_edit_hold(panel.state, slot, entry, "tab")
    await panel.end(first["slot"])
    await looks.more()
    assert not waits.done() and panel.began == ["one"]
    queue_edit_hold.release_edit_hold(entry)
    await panel.until("one", "two")
    await looks.more()
    assert not waits.done()
    await panel.end(second["slot"])
    await finished(waits, "the routine's wait")
    assert claim.gate_said[1] == ""


@pytest.mark.parametrize("over", [False, True], ids=["resumed in its turn", "and once it is over"])
@pytest.mark.parametrize("reason", [hold_mod.REASON_PERSON, hold_mod.REASON_VOICE])
async def test_none_starts_while_the_run_before_it_is_paused(
    panel: _Panel, held: hold_mod.Hold, reason: str, over: bool
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    held.pause(reason)
    if over:
        await panel.end(first["slot"])
        await panel.looks()
        assert panel.began == ["one"] and await panel.waiting() == 1
        assert held.snapshot().state == "paused"  # the panel shows Resume
        await panel.client.post(f"{desk.PATH}/resume")
    else:
        await panel.client.post(f"{desk.PATH}/resume")
        await panel.end(first["slot"])
    await panel.until("one", "two")
    assert held.snapshot().state == "running"


async def test_the_live_voices_stop_is_for_its_run_alone(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    stopping = asyncio.create_task(panel.client.post(f"{desk.PATH}/voice-stop"))
    await async_wait_until(lambda: panel.agent.stop is not None, describe=lambda: "the Stop")
    panel.turns.pop(first["slot"]).set()
    assert (await (await stopping).json())["cleared"] == 0
    await panel.until("one", "two")


@pytest.mark.parametrize("how", ["taken back", "its chat closed"])
async def test_one_that_is_taken_back_holds_up_no_other(panel: _Panel, how: str) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    await panel.say("three")
    slot = panel.state._slots[second["slot"]]
    if how == "taken back":
        slot._queue.clear()
    else:
        del panel.state._slots[slot.key]
    await panel.end(first["slot"])
    await panel.until("one", "three")


async def test_words_that_never_came_hold_up_no_other(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.ask()  # and no words
    await panel.say("three")
    await panel.end(first["slot"])
    await panel.looks()
    assert panel.began == ["one"]
    monkeypatch.setattr(desktop_queue, "ASK_SECS", -1.0)  # flake-ok: over at once
    await panel.until("one", "three")


@pytest.mark.parametrize("named", [True, False])
async def test_run_now_on_a_card_that_waits_stops_no_turn_before_it(
    panel: _Panel, named: bool
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two", new=False)
    slot = panel.state._slots[first["slot"]]
    await panel.chat("from the page", slot.key)
    entry, page = slot._queue
    answer = await panel.client.post(
        f"/api/chat/slots/{slot.key}/interrupt", json={"queue_id": entry["id"]} if named else {}
    )
    assert answer.status == 409 and (await answer.json())["code"] == "queue_item_unavailable"
    assert slot.running and slot._stop_state == "idle" and slot._queue == [entry, page]
    await panel.end(first["slot"])
    await panel.until("one", "two")


async def test_computer_use_off_and_on_starts_none_that_waited(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    [entry] = slot._queue
    queue_edit_hold.place_edit_hold(panel.state, slot, entry, "tab")
    await panel.end(first["slot"])
    desk.computer_use_turned_off(panel.state)
    queue_edit_hold.release_edit_hold(entry)
    await queue_edit_hold.drain_if_idle(panel.state, slot)
    await async_wait_until(lambda: bool(panel.refused), describe=lambda: "the answer")
    assert panel.refused == ["two"] and panel.began == ["one"] and await panel.waiting() == 0


async def test_a_conversation_to_be_cleared_is_cleared_before_the_request(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    slot._pending_discard_conversation_key = f"dashboard:{slot.key}"
    await panel.end(first["slot"])
    await panel.looks()
    assert panel.began == ["one"] and await panel.waiting() == 1
    slot._pending_discard_conversation_key = None
    await panel.until("one", "two")


async def test_one_that_waits_goes_before_a_later_ask_that_could_join_the_run(
    panel: _Panel, held: hold_mod.Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    monkeypatch.setattr(held, "turn_ended", lambda *_a, **_k: None)
    held.turn_left_helpers(held.snapshot().run_id)  # its sub-agents work on
    slot = panel.state._slots[first["slot"]]
    panel.turns.pop(slot.key)
    slot.task.cancel()
    await asyncio.gather(slot.task, return_exceptions=True)
    third, _ = await panel.say("three", new=False)
    assert third["waits"] is True and third["slot"] == first["slot"]


async def test_only_the_first_of_two_asks_joins_the_run_at_once(
    panel: _Panel, held: hold_mod.Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    monkeypatch.setattr(held, "turn_ended", lambda *_a, **_k: None)
    held.turn_left_helpers(held.snapshot().run_id)
    slot = panel.state._slots[first["slot"]]
    panel.turns.pop(slot.key)
    slot.task.cancel()
    await asyncio.gather(slot.task, return_exceptions=True)
    _, second = await panel.ask(new=False)
    joined = slot._desktop_ask
    _, third = await panel.ask(new=False)
    assert "waits" not in second and third["waits"] is True and slot._desktop_ask is joined


async def test_words_being_edited_wait_for_the_edit(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    [entry] = slot._queue
    queue_edit_hold.place_edit_hold(panel.state, slot, entry, "tab")
    await panel.end(first["slot"])
    await panel.looks()
    assert panel.began == ["one"]
    entry["content"] = "two, but shorter"
    queue_edit_hold.release_edit_hold(entry)
    await panel.until("one", "two, but shorter")


async def test_no_other_message_is_merged_into_words_that_a_stop_ended(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import KiroCrewConfig

    merges = KiroCrewConfig()
    merges.dashboard.merge_queued_messages = True
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: merges))
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("send it")
    slot = panel.state._slots[second["slot"]]
    slot.queue_append("a word from the chat page", meta={"sendId": "page-1"})
    slot._queue[1].update(_directive_user_origin=True, _directive_owner_origin=True)
    stopping = asyncio.create_task(panel.stop())
    await async_wait_until(lambda: panel.refused == ["send it"], describe=lambda: "the line")
    panel.turns.pop(first["slot"]).set()
    await stopping
    assert not [words for words in panel.began if "send it" in words]


async def test_what_was_selected_and_is_to_be_forgotten_reaches_no_model(panel: _Panel) -> None:
    await panel.say("one")
    await panel.until("one")
    line = panel.agent.line

    async def asks(words: bool, read: int) -> Any:
        context = desk.FrontContext(selection="a secret of the person's", id=f"c{read}", read=read)
        panel.agent.front = desk.FrontApp("Notes", "com.example.notes", context=context)
        panel.sent += 1
        shown = {"id": f"c{read}", "selection": True, "document": True}
        body = {"new": True, "waits": True, "send_id": f"desktop-{panel.sent}", "context": shown}
        answer = await (await panel.client.post(f"{desk.PATH}/ask", json=body)).json()
        if words:
            await panel.send("translate this", answer["slot"])
        return line._requests[-1]

    said, silent = await asks(True, 7), await asks(False, 8)
    assert said.ask.front.context.selection and silent.ask.front.context.selection
    desk._forget_context(panel.agent, 7)
    assert said.ask.front.context is None and said.ask.front.name == "Notes"
    assert silent.ask.front.context is not None, "another summon's"
    desk._forget_context(panel.agent, 8)
    assert silent.ask.front.context is None and line._requests == [said, silent]


@pytest.mark.parametrize("looked", [False, True])
async def test_a_card_that_was_taken_back_is_not_said_to_wait(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, looked: bool
) -> None:
    """*looked*: whether the line saw the card go before its words came a second time."""
    await panel.say("one")
    await panel.until("one")
    if not looked:
        monkeypatch.setattr(desktop_queue, "LOOK_SECS", 3600.0)  # flake-ok: it never looks
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    slot.queue_remove_by_id(slot._queue[0]["id"])
    if looked:
        await async_wait_until(lambda: not len(panel.agent.line), describe=lambda: "the look")
    again = await panel.send("two", second["slot"])
    assert slot._queue == [] and "queued" not in again
    if looked:  # the chat says that they start nothing
        await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    else:
        assert (again["status"], again["code"]) == (409, "desktop_agent_not_taken")
    assert panel.began == ["one"]


async def test_words_that_go_back_name_no_editor_when_another_request_only_waits(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desktop_queue, "LOOK_SECS", 3600.0)  # flake-ok: it never looks
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two", new=False)
    await panel.say("three", new=False)
    slot = panel.state._slots[first["slot"]]
    slot.queue_remove_by_id(slot._queue[0]["id"])
    panel.sent -= 1  # the words of "two" come once more
    again = await panel.send("two", slot.key)
    assert (again["status"], again["why"]) == (409, "")
    [entry] = slot._queue
    queue_edit_hold.place_edit_hold(panel.state, slot, entry, "tab")
    again = await panel.send("two", slot.key)
    assert (again["status"], again["why"]) == (409, "editor")


async def test_who_is_typing_is_asked_about_what_the_words_become(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A steer passes the typing lease, and a request that waits is none."""
    asked: list[Any] = []
    monkeypatch.setattr(
        chat_handlers, "_composer_locked_answer", lambda *args: asked.append(args[-1])
    )
    await panel.say("one")
    await panel.until("one")
    await panel.say("two", new=False, steer=True)
    assert not asked[-1]


async def test_a_waiting_request_is_the_persons_words_as_one_that_starts_at_once(
    panel: _Panel,
) -> None:
    await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    [entry] = panel.state._slots[second["slot"]]._queue
    # No mark that other parts of the chat take for another sender's (the workflow router's).
    assert "drains_alone" not in entry["meta"]
    words = {
        "_directive_owner_origin": True,
        "_directive_user_origin": True,
        "_from_composer": True,
        "_message_is_typed": True,
        "_prompt_depth": 0,
    }
    turn = MagicMock(**words)
    for name in desktop_run._person_asked.__code__.co_names:
        if name not in words and name.startswith("_") and name != "_alone":
            setattr(turn, name, None)
    turn.regenerate_hint = None
    for entries, fast in (((), True), ((entry,), True), ((entry, entry), False)):
        turn._queued_entries = entries
        assert desktop_run._person_asked(turn) is fast
    turn._queued_entries = ({**entry, "edit_rev": 1},)
    assert desktop_run._person_asked(turn) is False


async def test_a_try_that_starts_nothing_tells_the_pages_and_comes_again_later(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pages may have read the chat as working during the try."""
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    did: list[Any] = []
    told: list[bool] = []

    async def none_starts(*_a: Any, **_k: Any) -> bool:
        assert slot._turn_admission_reserved
        did.append("a try")
        return False

    async def sleep(secs: float) -> None:
        did.extend([secs] if secs else [])  # a look comes at once here
        await asyncio.sleep(0)

    def push() -> None:  # the turn that ended can tell the pages of its own things
        if asyncio.current_task() is panel.agent.line._serving:
            told.append(slot._turn_admission_reserved)

    with monkeypatch.context() as held_back:
        held_back.setattr(chat_runner, "_start_next_queued_turn", none_starts)
        held_back.setattr(panel.state, "push_slots_update", push)
        held_back.setattr(
            desktop_queue, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": sleep})
        )
        await panel.end(first["slot"])
        await async_wait_until(lambda: len(did) > 4, describe=lambda: "three tries")
        assert did[:5] == ["a try", desktop_queue.RETRY_SECS] * 2 + ["a try"]
        assert told[:2] == [False, False] and len(told) <= did.count("a try")
    await panel.until("one", "two")


async def test_only_so_many_may_wait(panel: _Panel, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_queue, "MAX_WAITING", 1)
    await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    chats = len(panel.state._slots)
    status, answer = await panel.ask()
    assert (status, answer["code"]) == (409, desk.ERR_BUSY)
    assert len(panel.state._slots) == chats and await panel.waiting() == 1


async def test_run_now_leaves_a_card_that_must_wait_where_it_is(panel: _Panel) -> None:
    from kiro_crew.dashboard.chat_handlers import _dispatch_run_now_idle

    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    [entry] = slot._queue
    said = await _dispatch_run_now_idle(
        panel.state,
        slot,
        entry["id"],
        {},
        replaced=lambda: None,
        reauthorize=lambda: None,
        refuse=lambda _error, code: code,
    )
    assert said == "queue_item_unavailable" and slot._queue == [entry]
    await panel.end(first["slot"])
    await panel.until("one", "two")


async def test_an_editor_on_the_next_card_keeps_the_one_before_it_too(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    slot.queue_append("from the chat page", meta={"sendId": "page-1"})
    queue_edit_hold.place_edit_hold(panel.state, slot, slot._queue[1], "tab")
    await panel.end(first["slot"])
    await panel.looks()
    assert panel.began == ["one"]
    queue_edit_hold.release_edit_hold(slot._queue[1])
    await panel.until("one", "two")


async def test_a_refusal_takes_no_later_ask_with_it(panel: _Panel) -> None:
    slot = panel.state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    await panel.ask(new=False, waits=False)
    await panel.ask(new=False, waits=False)
    panel.agent.line.not_taken("desktop-1")
    assert slot._desktop_ask.send_id == "desktop-2"
    # Nor its own, where the words are in the chat already, or one is being let in: sent twice.
    slot._turn_admission_reserved = True
    panel.agent.line.not_taken("desktop-2")
    slot._turn_admission_reserved = False
    slot.append("user", "again", meta={"sendId": "desktop-2"})
    panel.agent.line.not_taken("desktop-2")
    assert slot._desktop_ask.send_id == "desktop-2"


async def test_words_that_a_turn_of_the_chat_page_kept_out_hold_up_no_later_request(
    panel: _Panel,
) -> None:
    slot = panel.state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    await panel.ask(new=False)
    await panel.chat("chat", slot.key)
    await panel.until("chat")
    assert (await panel.send("one", slot.key))["code"] == desktop_run.ERR_NOT_TAKEN
    await panel.end(slot.key)
    assert slot._desktop_ask is None and not panel.agent.line.in_use()


@pytest.mark.parametrize("waits", [False, True])
async def test_an_ask_sent_again_is_the_one_it_was_with_what_was_selected(
    panel: _Panel, waits: bool
) -> None:
    if waits:
        await panel.say("one")
        await panel.until("one")
    context = desk.FrontContext(selection="the text they selected", id="c1")
    panel.agent.front = desk.FrontApp("Notes", "com.example.notes", context=context)
    shown = {"id": "c1", "selection": True, "document": True}
    body = {"new": True, "waits": True, "send_id": "desktop-again", "context": shown}
    first = await panel.client.post(f"{desk.PATH}/ask", json=body)
    asked, chats = await first.json(), len(panel.state._slots)
    # The answer was lost: the page asks once more, and nothing of the first ask goes.
    answer = await panel.client.post(f"{desk.PATH}/ask", json=body)
    assert (first.status, answer.status, await answer.json()) == (200, 200, asked)
    assert asked.get("waits", False) is waits and len(panel.state._slots) == chats
    slot = panel.state._slots[asked["slot"]]
    line = panel.agent.line
    [ask] = [r.ask for r in line._requests] if waits else [slot._desktop_ask]
    assert ask.front.context == context and len(line) == int(waits)


async def test_words_sent_twice_are_one_card(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, sent = await panel.say("two")
    again = await panel.send("two", second["slot"])
    slot = panel.state._slots[second["slot"]]
    assert again["queue_id"] == sent["queue_id"] and len(slot._queue) == 1
    await panel.end(first["slot"])
    await panel.until("one", "two")


@pytest.mark.parametrize("new", [True, False], ids=["in_an_idle_chat", "behind_a_turn"])
async def test_words_sent_twice_at_once_are_one_card(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, new: bool
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, sent = await panel.say("two", new=new)
    # The second send looked before the first one's words stood there.
    look, looks = desktop_run.sent_again, iter([None])
    monkeypatch.setattr(desktop_run, "sent_again", lambda *at: next(looks, look(*at)))
    again = await panel.send("two", second["slot"])
    slot = panel.state._slots[second["slot"]]
    [entry] = slot._queue
    # Both answers name the card that stands there.
    assert sent["queue_id"] == again["queue_id"] == entry["id"] and entry["content"] == "two"
    await panel.end(first["slot"])
    await panel.until("one", "two")
    assert slot._queue == []


async def test_words_that_wait_never_steer_the_turn_that_runs(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    slot = panel.state._slots[first["slot"]]
    slot._acp_client = MagicMock(supports_steer=True)
    asked, sent = await panel.say("two", new=False, steer=True)
    assert asked["slot"] == first["slot"] and sent["queued"] is True
    slot._acp_client.steer.assert_not_called()


async def test_words_whose_ask_a_stop_ends_while_they_are_on_their_way_end_with_it(
    panel: _Panel,
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    _status, asked = await panel.ask()
    slot = panel.state._slots[asked["slot"]]
    line, meta = panel.agent.line, {"sendId": f"desktop-{panel.sent}"}
    line.clear()  # between the send's first look and its place in the queue
    queue_id = slot.queue_append("two", meta=dict(meta))
    desktop_run.hold_words(panel.state, slot, meta, queue_id)
    [entry] = slot._queue
    assert queue_edit_hold.WAITS_KEY not in entry
    # Their turn says that they were not started, as with a Stop that found them there.
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    assert line.ended() == 1
    await panel.end(first["slot"])


async def test_what_a_summon_read_can_go_while_the_words_are_on_their_way(panel: _Panel) -> None:
    """They start without it."""
    first, _ = await panel.say("one")
    await panel.until("one")
    _status, asked = await panel.ask()
    [two], read = panel.agent.line._requests, desk.FrontContext(selection="a", id="c7", read=7)
    two.ask = replace(two.ask, front=desk.FrontApp("Notes", "com.example.notes", context=read))
    desk._forget_context(panel.agent, 7)
    assert two.ask.front.context is None
    assert (await panel.send("two", asked["slot"]))["queued"] is True
    await panel.end(first["slot"])
    await panel.until("one", "two")


async def test_of_two_asks_the_one_made_first_goes_first_however_long_it_is_read(
    panel: _Panel,
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("three")
    [three] = panel.agent.line._requests
    three.ask = replace(three.ask, made=time.time() + 60.0)
    await panel.say("two")
    await panel.end(first["slot"])
    await panel.until("one", "two")


@pytest.mark.parametrize("waits", [True, False])
async def test_an_ask_that_a_stop_ended_before_its_words_came_is_over(
    panel: _Panel, waits: bool
) -> None:
    """*waits*: as one that waited it counts, once its words stand in the chat."""
    if waits:
        await panel.say("one")
        await panel.until("one")
    _status, asked = await panel.ask()
    line = panel.agent.line
    assert line.clear() == 0 == line.ended()
    panel.sent -= 1  # the ask's answer was lost, so the panel sends it again
    status, again = await panel.ask()
    assert (status, again["code"]) == (409, desk.ERR_STOPPED)
    await panel.send("two", asked["slot"])
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    assert line.ended() == int(waits)
    assert panel.began == (["one"] if waits else [])


async def test_a_later_stop_forgets_no_ask_that_one_before_it_ended(panel: _Panel) -> None:
    await panel.say("one")
    await panel.until("one")
    line, asked = panel.agent.line, []
    for _ in range(2):
        asked.append((await panel.ask())[1])
        line.clear()
    for number in (2, 3):  # both answers were lost, so the panel sends both asks again
        panel.sent = number - 1
        status, again = await panel.ask()
        assert (status, again["code"]) == (409, desk.ERR_STOPPED)
    # Only those of the last Stop count for it.
    for number, words in ((2, "two"), (3, "three")):
        panel.sent = number
        await panel.send(words, asked[number - 2]["slot"])
    await async_wait_until(
        lambda: sorted(panel.refused) == ["three", "two"], describe=lambda: str(panel.refused)
    )
    assert line.ended() == 1


async def test_pause_everything_keeps_what_waits_until_go_on(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    """Also between two requests, when no run goes on."""
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    [entry] = panel.state._slots[second["slot"]]._queue
    queue_edit_hold.place_edit_hold(panel.state, panel.state._slots[second["slot"]], entry, "tab")
    await panel.end(first["slot"])
    assert held.snapshot().state == "idle"
    paused = await (await panel.client.post(f"{desk.PATH}/pause")).json()
    assert (paused["run"]["state"], paused["waiting"]) == ("paused", 1)
    queue_edit_hold.release_edit_hold(entry)
    await panel.looks()
    assert panel.began == ["one"]
    await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


@pytest.mark.parametrize(
    ("presses", "status"),
    [((30.0,), 200), ((0.0,), 409), ((0.0, 30.0), 409), ((None,), 200)],
    ids=["before_the_ask", "after_it", "after_it_and_an_older_one_last", "of_the_live_voice"],
)
async def test_a_stop_that_comes_in_while_an_ask_is_read_ends_it_if_pressed_later(
    panel: _Panel,
    held: hold_mod.Hold,
    monkeypatch: pytest.MonkeyPatch,
    presses: "tuple[float | None, ...]",
    status: int,
) -> None:
    """The app signs in before it sends its Stop, and sends one again that got no answer. The
    live voice's is for its run alone."""
    first, _ = await panel.say("one")
    await panel.until("one")
    panel.agent.asked_at -= 60.0
    reads, stop_now, loop = panel.agent.read_facts, held.stop, asyncio.get_running_loop()
    heard, stops, left = threading.Event(), [], list(presses)

    async def stop(ago: "float | None") -> None:
        if ago is None:
            await panel.client.post(f"{desk.PATH}/voice-stop")
        else:
            await panel.stop(ago=ago)

    def stop_meanwhile() -> Any:
        while left:
            stops.append(asyncio.run_coroutine_threadsafe(stop(left.pop(0)), loop))
            assert heard.wait(20.0)
            heard.clear()
        return reads()

    monkeypatch.setattr(held, "stop", lambda *a, **k: (stop_now(*a, **k), heard.set())[0])
    monkeypatch.setattr(panel.agent, "read_facts", stop_meanwhile)
    assert (await panel.ask())[0] == status
    panel.turns.pop(first["slot"]).set()
    await asyncio.gather(*map(asyncio.wrap_future, stops))


@pytest.mark.parametrize("begun", [True, False], ids=["its_turn_runs", "its_words_still_to_come"])
async def test_a_stop_ends_the_run_and_its_helpers_though_a_later_ask_joined_it(
    panel: _Panel, held: hold_mod.Hold, monkeypatch: pytest.MonkeyPatch, begun: bool
) -> None:
    """The app signs in before it sends its Stop. The turn of the run was over at the press."""
    asked, _ = await panel.say("one")
    await panel.until("one")
    run, key = held.snapshot(), asked["slot"]
    held.turn_left_helpers(run.run_id)
    with monkeypatch.context() as at_work:
        at_work.setattr(held, "turn_ended", lambda *_a, **_k: None)
        await panel.end(key)
    panel.agent.asked_at -= 60.0
    if begun:
        await panel.say("two", new=False)
        await panel.until("one", "two")
    else:
        assert "waits" not in (await panel.ask(new=False))[1]
    assert (held.snapshot().run_id, held.snapshot().helpers) == (run.run_id, True)
    tree = MagicMock()
    tree.return_value.look = AsyncMock(return_value=True)
    monkeypatch.setattr(spawn_tree, "TreeStop", tree)
    panel.state.subagents = MagicMock()
    stopping = asyncio.create_task(panel.stop(ago=30.0, fresh=True))
    await async_wait_until(
        lambda: panel.agent.stop is not None or stopping.done(), describe=lambda: "the Stop"
    )
    if begun:
        panel.turns.pop(key).set()
    assert (await stopping)["run"]["state"] == "stopped"
    tree.assert_called_once_with(panel.state.subagents, run.session_key)
    tree.return_value.look.assert_awaited()
    if not begun:
        await panel.send("two", key)
        await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "its words")
    assert not held.snapshot().turn_open


@pytest.mark.parametrize("sent_as", ["fresh", "drawn"])
@pytest.mark.parametrize(("ago", "status"), [(0.0, 409), (60.0, 200)], ids=["before_it", "after"])
async def test_a_stop_ends_an_ask_being_read_though_a_later_one_was_let_in(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, ago: float, status: int, sent_as: str
) -> None:
    """The app signs in before it sends its Stop, and what is asked for meanwhile goes on."""
    reads, loop, sent = panel.agent.read_facts, asyncio.get_running_loop(), []
    clock = [1000.0]  # the ask that is still being read when Stop is pressed
    monkeypatch.setattr(desk, "time", SimpleNamespace(time=lambda: clock[0]))

    async def later_ask_then_stop() -> None:
        pressed = int((1001.0 - ago) * 1000)
        clock[0] = 1002.0
        await panel.say("later")
        await panel.until("later")
        said = await panel.client.post(f"{desk.PATH}/stop?pressed={pressed}&{sent_as}=1")
        assert (await said.json())["run"]["state"] == "running"

    def meanwhile() -> Any:
        if not sent:
            sent.append(asyncio.run_coroutine_threadsafe(later_ask_then_stop(), loop))
            sent[0].result(60.0)
        return reads()

    monkeypatch.setattr(panel.agent, "read_facts", meanwhile)
    assert (await panel.ask())[0] == status
    assert panel.began == ["later"]


async def test_the_part_of_a_stop_that_is_left_ends_what_waited_at_its_press(
    panel: _Panel,
) -> None:
    """The run ended by itself before the app's Stop came through."""
    await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    [two] = panel.agent.line._requests
    two.ask = replace(two.ask, made=two.ask.made - 60.0)
    await panel.say("three")
    pressed = int((time.time() - 30.0) * 1000)
    said = await panel.client.post(f"{desk.PATH}/stop?drawn=1&pressed={pressed}")
    now = await said.json()
    assert (now["cleared"], now["waiting"], now["run"]["state"]) == (1, 1, "running")
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: second["slot"])


async def test_a_pause_as_a_request_is_about_to_start_keeps_it(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The drain that takes its card off the queue reads files first."""
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    reads, paused = webhook_queue.read_connections, []

    async def pause_meanwhile(slot: Any) -> Any:
        if slot.key == second["slot"] and not paused:
            paused.append(await panel.client.post(f"{desk.PATH}/pause"))
        return await reads(slot)

    monkeypatch.setattr(webhook_queue, "read_connections", pause_meanwhile)
    monkeypatch.setattr(desktop_queue, "RETRY_SECS", 0.0)
    await panel.end(first["slot"])
    await async_wait_until(lambda: bool(paused), describe=lambda: "the drain")
    await panel.looks()
    assert (panel.began, panel.refused, await panel.waiting()) == (["one"], [], 1)
    await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


async def test_a_pause_goes_with_the_last_card_that_it_kept(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    queue_edit_hold.place_edit_hold(panel.state, slot, slot._queue[0], "an editor")
    await panel.end(first["slot"])
    await panel.client.post(f"{desk.PATH}/pause")
    await async_wait_until(lambda: held.snapshot().state == "paused", describe=lambda: "a pause")
    slot.queue_remove_by_id(slot._queue[0]["id"])
    await async_wait_until(lambda: held.snapshot().state == "idle", describe=lambda: "its end")
    assert await panel.waiting() == 0


async def test_a_stop_that_is_sent_again_leaves_a_pause_made_since(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    panel.agent.asked_at -= 60.0
    await panel.say("two")
    await panel.client.post(f"{desk.PATH}/pause")
    again = asyncio.create_task(panel.stop(ago=30.0))
    await async_wait_until(lambda: panel.agent.stop is not None, describe=lambda: "the Stop")
    await panel.end(first["slot"])
    await again
    await async_wait_until(lambda: held.snapshot().state == "paused", describe=lambda: "a pause")
    await panel.looks()
    assert panel.began == ["one"]
    await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


async def test_a_pause_outlives_the_run_before_what_waits(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    """Also of a run that is over since nobody could tell what goes on of it."""
    first, _ = await panel.say("one")
    await panel.until("one")
    run = held.snapshot()
    await panel.say("two")
    held.pause(hold_mod.REASON_TAKEOVER)  # the person took an app back
    await panel.looks()
    held.turn_ended(run.session_key, reason=hold_mod.REASON_UNREADABLE, run_id=run.run_id)
    assert held.snapshot().state == "idle"
    await panel.end(first["slot"])
    await async_wait_until(lambda: held.snapshot().state == "paused", describe=lambda: "a pause")
    await panel.looks()
    assert panel.began == ["one"] and held.snapshot().reason == hold_mod.REASON_TAKEOVER
    await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


@pytest.mark.parametrize("taken", [True, False], ids=["taken_over", "left_alone"])
@pytest.mark.parametrize("ends", ["with_its_turn", "after_its_helpers"])
async def test_a_takeover_just_before_an_end_that_cannot_be_read_waits_for_resume(
    panel: _Panel, held: hold_mod.Hold, monkeypatch: pytest.MonkeyPatch, ends: str, taken: bool
) -> None:
    """The line does not look between the two. Without a takeover the next one starts by itself."""
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.say("two")
    slot, run = panel.state._slots[first["slot"]], held.snapshot()

    async def nobody_can_tell(*_args: Any) -> None:
        if taken:
            held.pause(hold_mod.REASON_TAKEOVER)

    monkeypatch.setattr(desktop_run_end, "_work_left", nobody_can_tell)
    monkeypatch.setattr(desktop_run_end, "WATCH_SECS", 0.0)
    if ends == "with_its_turn":
        await desktop_run_end.turn_over(panel.state, slot)
    else:
        await desktop_run_end._watch(panel.state, slot, run.session_key, run.run_id)
    over = held.snapshot()
    assert (over.state, over.reason) == ("idle", hold_mod.REASON_UNREADABLE)
    await panel.end(first["slot"])
    if taken:
        await async_wait_until(
            lambda: held.snapshot().state == "paused", describe=lambda: "a pause"
        )
        await panel.looks()
        assert panel.began == ["one"] and held.snapshot().reason == hold_mod.REASON_TAKEOVER
        await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


async def test_a_request_behind_a_stop_of_a_paused_run_needs_no_resume(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    await panel.client.post(f"{desk.PATH}/pause")
    panel.agent.asked_at -= 60.0
    await panel.say("two")  # typed right after the press, which the app is still sending
    await panel.looks()
    stopping = asyncio.create_task(panel.stop(ago=30.0, fresh=True))
    await async_wait_until(lambda: panel.agent.stop is not None, describe=lambda: "the Stop")
    panel.turns.pop(first["slot"]).set()
    await stopping
    await panel.until("one", "two")
    assert held.snapshot().state == "running" and panel.refused == []


async def test_pause_everything_while_a_stop_goes_on_keeps_what_waits_behind_it(
    panel: _Panel, held: hold_mod.Hold
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    run = held.stop(ending=True)
    await panel.say("two")
    paused = await (await panel.client.post(f"{desk.PATH}/pause")).json()
    assert paused["run"]["state"] == "stopped"
    await panel.end(first["slot"])
    held.stop_done(run.run_id)
    await async_wait_until(lambda: held.snapshot().state == "paused", describe=lambda: "a pause")
    await panel.looks()
    # Who can not wait does not go before it either.
    status, answer = await panel.ask(waits=False)
    assert (status, answer["code"]) == (409, desk.ERR_BUSY)
    assert panel.began == ["one"] and held.snapshot().state == "paused"
    await panel.client.post(f"{desk.PATH}/resume")
    await panel.until("one", "two")


@pytest.mark.parametrize("by", ["resume", "stop"])
async def test_such_a_pause_ends_with_what_it_is_for(
    panel: _Panel, held: hold_mod.Hold, by: str
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    run = held.stop(ending=True)
    await panel.say("two")
    await panel.client.post(f"{desk.PATH}/pause")
    if by == "resume":
        await panel.client.post(f"{desk.PATH}/resume")
    else:
        panel.agent.line.clear()
        await panel.say("three")
    await panel.end(first["slot"])
    held.stop_done(run.run_id)
    await panel.until("one", "two" if by == "resume" else "three")


async def test_a_stop_from_before_leaves_a_request_that_starts_just_then(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app sends a Stop again that got no answer, as the next request is on its way."""
    first, _ = await panel.say("one")
    await panel.until("one")
    panel.agent.asked_at -= 60.0
    await panel.say("two")
    starts = chat_runner._start_next_queued_turn

    async def meanwhile(*args: Any, **how: Any) -> bool:
        if how.get("required_queue_id"):
            await panel.stop(ago=30.0)
        return await starts(*args, **how)

    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", meanwhile)
    await panel.end(first["slot"])
    await panel.until("one", "two")
    assert panel.refused == []


async def test_the_words_of_the_first_ask_pass_those_that_wait_behind_it(panel: _Panel) -> None:
    slot = panel.state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    await panel.ask(new=False)
    _status, behind = await panel.ask(new=False)
    assert behind["waits"] is True
    await panel.send("two", slot.key)
    panel.sent = 1
    assert (await panel.send("one", slot.key))["status"] == 200
    await panel.until("one")
    await panel.end(slot.key)
    await panel.until("one", "two")


async def test_a_restart_starts_none_of_them(panel: _Panel) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    second, _ = await panel.say("two")
    slot = panel.state._slots[second["slot"]]
    # What the next process reads back of the queue, with nothing that waits in memory.
    from kiro_crew.dashboard.slot_queue_repository import _DURABLE_QUEUE_KEYS

    assert queue_edit_hold.WAITS_KEY not in _DURABLE_QUEUE_KEYS
    slot._queue[0].pop(queue_edit_hold.WAITS_KEY)
    panel.agent.line._requests.clear()
    await panel.end(first["slot"])
    await queue_edit_hold.drain_if_idle(panel.state, slot)
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    assert panel.began == ["one"]
    assert slot.messages[-1]["content"].startswith(NOT_STARTED)


@pytest.mark.parametrize("behind", [False, True], ids=["one that starts at once", "one that waits"])
async def test_refused_words_hold_up_no_later_request(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, behind: bool
) -> None:
    """The panel has its words back and asks again: nothing is on its way any more."""
    first: "dict[str, Any]" = {}
    if behind:
        first, _ = await panel.say("one")
        await panel.until("one")
    monkeypatch.setattr(
        chat_handlers,
        "_composer_locked_answer",
        lambda *_a: web.json_response({"code": "composer_locked"}, status=409),
    )
    asked, sent = await panel.say("again")
    assert sent["code"] == "composer_locked" and asked.get("waits", False) is behind
    assert await panel.waiting() == 0 and panel.agent.line.in_use() is behind
    monkeypatch.setattr(chat_handlers, "_composer_locked_answer", lambda *_a: None)
    await panel.say("again")
    if behind:
        await panel.end(first["slot"])
    await panel.until(*["one"][: int(behind)], "again")


async def test_a_card_the_person_took_back_is_none_that_a_stop_ended(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    await panel.say("one")
    await panel.until("one")
    monkeypatch.setattr(desktop_queue, "LOOK_SECS", 3600.0)  # flake-ok: it never looks
    second, _ = await panel.say("two")
    await panel.say("three")
    await panel.ask()  # its words are on their way: the panel keeps them, and no chat has them
    slot = panel.state._slots[second["slot"]]
    slot.queue_remove_by_id(slot._queue[0]["id"])
    assert panel.agent.line.clear() == 1 == panel.agent.line.ended()
    assert await panel.waiting() == 0


async def test_a_second_stop_leaves_the_words_of_a_request_in_the_chat(panel: _Panel) -> None:
    """The chat has a turn of its own, with no run of the desktop agent."""
    slot = panel.state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    await panel.chat("chat", slot.key)
    await panel.until("chat")
    stops = [asyncio.create_task(panel.stop())]
    await async_wait_until(lambda: slot._stop_state != "idle", describe=lambda: "the first Stop")
    asked, sent = await panel.say("two", new=False)
    assert asked["waits"] is True and sent["queued"] is True
    slot.queue_append("from the chat page", meta={"sendId": "page-1"})
    stops.append(asyncio.create_task(panel.stop()))
    await async_wait_until(lambda: panel.agent.line.ended() == 1, describe=lambda: "the second")
    await asyncio.gather(*stops)
    if (over := panel.turns.pop(slot.key, None)) is not None:
        over.set()
    await async_wait_until(lambda: panel.refused == ["two"], describe=lambda: "the line")
    said, line = slot.messages[-2:]
    assert said["content"] == "two" and line["content"].startswith(NOT_STARTED)
    assert panel.began == ["chat"]


@pytest.mark.parametrize("again", [{"ago": 30.0}, {"lost": True}], ids=["sent again", "page gone"])
@pytest.mark.parametrize("of", ["one", "chat"], ids=["the panel's run", "the chat's own turn"])
async def test_a_stop_that_nobody_pressed_again_is_no_second_press(
    panel: _Panel, of: str, again: "dict[str, Any]"
) -> None:
    """The app got no answer to the first, or the panel's page went after it: the turn ends as it
    was asked to, and the chat keeps what waits there."""
    slot = panel.state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    await (panel.say("one", new=False) if of == "one" else panel.chat("chat", slot.key))
    await panel.until(of)
    slot.queue_append("from the chat page", meta={"sendId": "page-1"})
    stops = [asyncio.create_task(panel.stop())]
    await async_wait_until(lambda: slot._stop_state != "idle", describe=lambda: "the first Stop")
    asked, _ = await panel.say("two", new=False)
    assert asked["waits"] is True
    panel.agent.asked_at -= 60.0  # what goes on was asked for before the press
    how = slot._stop_state
    await panel.stop(**again)
    assert (slot._stop_state, how) == ("soft_pending", "soft_pending")
    assert [entry["content"] for entry in slot._queue] == ["from the chat page", "two"]
    stops.append(asyncio.create_task(panel.stop(ago=0.001, fresh=True)))  # and this one is
    await async_wait_until(lambda: slot._stop_state != how, describe=lambda: "the second press")
    if (over := panel.turns.pop(slot.key, None)) is not None:
        over.set()
    await asyncio.gather(*stops)


@pytest.mark.parametrize("named", [True, False])
async def test_run_now_on_another_card_of_the_chat_starts_that_one(
    panel: _Panel, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """With none *named*, the first one."""
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = True  # it still goes alone
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: config)
    first, _ = await panel.say("one")
    await panel.until("one")
    slot = panel.state._slots[first["slot"]]
    await panel.chat("first", slot.key)
    await panel.chat("second", slot.key)
    await panel.say("two", new=False)
    first_card, second_card, waits = slot._queue
    picked, other = (second_card, first_card) if named else (first_card, second_card)
    first_card[PUT_BACK_KEY] = second_card[PUT_BACK_KEY] = "one turn"  # as after a sign-in

    async def ends(*_a: Any, **_k: Any) -> str:
        panel.turns.pop(slot.key).set()
        return "soft"

    panel.state.sessions.stop_turn = ends
    pressed = await panel.client.post(
        f"/api/chat/slots/{slot.key}/interrupt", json={"queue_id": picked["id"]} if named else {}
    )
    assert pressed.status == 200
    await panel.until("one", picked["content"])
    assert slot._queue == [other, waits]
    await panel.end(slot.key)
    await panel.until("one", picked["content"], "two")


async def test_run_now_with_no_card_named_starts_a_restored_card_at_the_head(
    panel: _Panel,
) -> None:
    """The turn's end passes over such a card, and what is behind it is the panel's request."""
    first, _ = await panel.say("one")
    await panel.until("one")
    slot = panel.state._slots[first["slot"]]
    await panel.chat("restored", slot.key)
    await panel.say("two", new=False)
    slot._queue[0][RESTORED_QUEUE_KEY] = True

    async def ends(*_a: Any, **_k: Any) -> str:
        panel.turns.pop(slot.key).set()
        return "soft"

    panel.state.sessions.stop_turn = ends
    pressed = await panel.client.post(f"/api/chat/slots/{slot.key}/interrupt", json={})
    assert pressed.status == 200
    await panel.until("one", "restored")
    await panel.end(slot.key)
    await panel.until("one", "restored", "two")
    assert panel.refused == []


@pytest.mark.parametrize("behind_a_restored_one", [False, True])
async def test_run_now_with_no_card_named_keeps_its_card_first_as_a_request_joins(
    panel: _Panel, behind_a_restored_one: bool
) -> None:
    """The request is made while the turn before the card is being stopped. A card that was
    restored waits for the person all the while."""
    first, _ = await panel.say("one")
    await panel.until("one")
    slot = panel.state._slots[first["slot"]]
    if behind_a_restored_one:
        await panel.chat("restored", slot.key)
        slot._queue[0][RESTORED_QUEUE_KEY] = True
    restored = list(slot._queue)
    await panel.chat("picked", slot.key)

    async def ends(*_a: Any, **_k: Any) -> str:
        asked, _ = await panel.say("two", new=False)
        assert (asked["slot"], asked["waits"]) == (slot.key, True)
        panel.turns.pop(slot.key).set()
        return "soft"

    panel.state.sessions.stop_turn = ends
    pressed = await panel.client.post(f"/api/chat/slots/{slot.key}/interrupt", json={})
    assert pressed.status == 200
    await panel.until("one", "picked")
    await panel.end(slot.key)
    await panel.until("one", "picked", "two")
    assert slot._queue == restored


async def test_run_now_with_no_card_named_leaves_a_restored_card_to_the_person(
    panel: _Panel,
) -> None:
    first, _ = await panel.say("one")
    await panel.until("one")
    slot = panel.state._slots[first["slot"]]
    await panel.chat("restored", slot.key)
    slot._queue[0][RESTORED_QUEUE_KEY] = True
    [card], turn = slot._queue, slot.task

    async def ends(*_a: Any, **_k: Any) -> str:
        panel.turns.pop(slot.key).set()
        return "soft"

    panel.state.sessions.stop_turn = ends
    pressed = await panel.client.post(f"/api/chat/slots/{slot.key}/interrupt", json={})
    assert pressed.status == 200
    await async_wait_until(turn.done, describe=lambda: "the turn's end")
    assert (panel.began, slot._queue, slot.running) == (["one"], [card], False)
    assert RESTORED_SEND_CHOSEN_KEY not in card
