"""The rest of a conductor's `wait` that a queued message ended comes back as a wake-up.

The inbox store, the cron engine on its own store, the signatures and the tab are real; what
the chat takes is recorded, as in ``test_schedule_wakes.py``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from member_memory_helpers import make_request

from kiro_crew import crew_mode
from kiro_crew.agent_sdk import open_calls
from kiro_crew.channel_host import inbox_worker, wake_batch, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.cron import CronStoreBusy
from kiro_crew.dashboard import kept_pause
from kiro_crew.dashboard.handlers import automation
from kiro_crew.portable_events.store import Account
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes, pause_stops
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
SESSION = "dashboard:tab-1"
ENTRY = {"path": "wakes.db", "account": "crew"}
WAIT = {"seconds": 300, "reason": "the pump settles, then read it"}
ENDED = {"end_wait": "w1", "end_wait_reason": "queued"}


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        seen.append({"event": message.event, **kw})

    async def conversation(state: Any, slot: Any, op: object) -> Any:
        return CHAT

    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr(inbox_worker, "_receive", receive)
    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: CHAT)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: slot.follows)
    return seen


@pytest.fixture
def world(taken: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One tab that runs a turn with one open `wait`."""
    slot = SimpleNamespace(
        key="tab-1",
        linked_session_key="",
        turn_running=True,
        task=object(),
        _stop_generation=0,
        follows=True,
        agent="kirocrew-conductor",
        agent_kind="",
        mode="",
        crew_mode_agent="",
    )
    it = SimpleNamespace(
        slot=slot, call=dict(WAIT), state=None, provider=MagicMock(), request_ids=[]
    )
    agents = SimpleNamespace(
        get_provider=lambda _key: it.provider,
        channel_key_for_stem=lambda _name: "",
    )
    it.sessions = agents
    monkeypatch.setattr(crew_mode, "conductor_agents", lambda: frozenset({"kirocrew-conductor"}))

    def take(provider: Any, tool: str, *, seconds: int, request_id: str = "") -> Any:
        assert tool == "wait"
        it.request_ids.append(request_id)
        if it.call is None or it.call["seconds"] != seconds:
            return None
        call, it.call = it.call, None
        return call

    monkeypatch.setattr(open_calls, "take_only_open_call", take)
    monkeypatch.setattr(kept_pause, "_CALL_LOOK_SECS", 0)
    return it


async def _start(world: Any) -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    slots = {"tab-1": world.slot}
    state = SimpleNamespace(
        get_slot=lambda _key: None,
        notification_bus=bell,
        _slots=slots,
        sessions=world.sessions,
        push_slots_update=lambda: None,
    )
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    state._wakes = wakes
    world.state = state
    return wakes


async def _ping(world: Any, reply: Any = None, *, attested=True, **body: Any) -> dict[str, Any]:
    """One ping of the open `wait`: by default the one that ends it for a queued message."""
    reply = dict(ENDED) if reply is None else reply
    body = {"wait_id": "w1", "seconds": 300, "remaining": 200, **body}
    request = make_request(
        world.state,
        "/api/session-keepalive",
        body=body,
        internal=True,
        session=SESSION,
        attested=attested,
    )
    await kept_pause.after_ping(request, world.state, world.slot, None, body, reply)
    return reply


def _waits_again(world: Any, reason: str, seconds: int = 300) -> None:
    world.slot.task = object()
    world.call = {"seconds": seconds, "reason": reason}


@pytest.mark.asyncio
async def test_a_queued_message_leaves_the_rest_of_the_pause_to_one_wake(world, taken) -> None:
    wakes = await _start(world)
    try:
        before = time.time()
        assert (await _ping(world))["end_wait_kept"] is True
        (job,) = wakes._jobs_of(CHAT)
        assert before + 199 <= job.schedule.at_ts <= time.time() + 201
        assert job.header.startswith("w1:1:") and job.delete_after_run
        await wakes._fire(job)
        await wakes._fire(job)
        assert len(taken) == 1 and WAIT["reason"] in taken[0]["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("sent, named", [("toolu_1", "toolu_1"), (7, ""), (None, "")])
async def test_the_ping_names_its_own_call(world, taken, sent, named) -> None:
    wakes = await _start(world)
    try:
        await _ping(world, tool_call_id=sent)
        assert world.request_ids[0] == named
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent, kind, stamp, kept",
    [
        ("kirocrew-conductor", "", "", True),
        ("a former conductor", "", "a former conductor", True),
        ("kirocrew-conductor", "member", "", False),
        ("kirocrew", "", "a former conductor", False),
        ("kirocrew-worker", "", "", False),
    ],
)
async def test_the_keepalive_route_keeps_a_pause_for_a_conductor_alone(
    world, monkeypatch, agent, kind, stamp, kept
) -> None:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.handlers.sessions_parts import live_turn
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("tab-1")
    for name, value in vars(world.slot).items():
        if name not in ("key", "turn_running", "follows"):
            setattr(slot, name, value)
    monkeypatch.setattr(type(slot), "turn_running", True)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: True)
    monkeypatch.setattr(live_turn, "_displaying_slot", lambda _state, _key: slot)
    monkeypatch.setattr(chat_runner, "turn_end_starts", lambda *a, **kw: frozenset({"m"}))
    world.slot = slot
    slot.agent, slot.agent_kind = agent, kind
    setattr(slot, crew_mode.STAMP_FIELD, stamp)
    wakes = await _start(world)
    try:
        request = make_request(
            world.state,
            "/api/session-keepalive",
            body={"wait_id": "w1", "seconds": 300, "remaining": 200},
            internal=True,
            session=SESSION,
            attested=True,
        )
        response = await live_turn.api_session_keepalive(request)
        reply = json.loads(response.body)
        assert reply["end_wait_reason"] == "queued"
        assert ("end_wait_kept" in reply, len(wakes.kept_pauses(CHAT))) == (kept, int(kept))
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("follows, code", [(False, "0"), (wake_rights.LISTED, "2")])
async def test_it_has_no_more_rights_than_the_turn_that_waited(world, follows, code) -> None:
    world.slot.follows = follows
    wakes = await _start(world)
    try:
        assert (await _ping(world))["end_wait_kept"] is True
        assert wakes._jobs_of(CHAT)[0].header.startswith(f"w1:{code}:")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why",
    ["job_end", "no conductor", "unattested", "no call", "other call", "process", "no turn", "off"],
)
async def test_nothing_is_kept_and_nothing_is_said(world, why: str) -> None:
    wakes = await _start(world)
    try:
        reply = dict(ENDED)
        if why == "job_end":
            reply["end_wait_reason"] = why
        elif why == "no conductor":
            world.slot.agent = "kirocrew"
        elif why == "no call":
            world.call = None
        elif why == "other call":
            world.call["seconds"] = 60
        elif why == "process":
            world.call["until_pid"] = 4711
        elif why == "no turn":
            world.slot.turn_running = False
        elif why == "off":
            world.state._wakes = None
        said = dict(reply)
        assert await _ping(world, reply, attested=why != "unattested") == said
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


async def _removed() -> None:
    while kept_pause._tasks:  # one of them can start the next
        await asyncio.wait_for(asyncio.gather(*kept_pause._tasks), default_timeout())
        # A gather of done tasks does not yield; let their discard callbacks run.
        await asyncio.sleep(0)


def _said(wakes: ChatWakes) -> list[list[str]]:
    jobs = sorted(wakes.kept_pauses(CHAT), key=lambda job: job.schedule.at_ts)
    return [kept_pause._reasons(job) for job in jobs]


@pytest.mark.asyncio
async def test_a_pause_interrupted_again_has_one_wake(world) -> None:
    wakes = await _start(world)
    try:
        await _ping(world)
        for n in range(2):
            _waits_again(world, f"again {n}", 200)
            assert (await _ping(world, seconds=200, remaining=195 - n))["end_wait_kept"] is True
            await _removed()
        assert _said(wakes) == [["again 1", "again 0", WAIT["reason"]]]
        assert len(wakes._jobs_of(CHAT)) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why, remaining", [("sooner", 50), ("later", 290), ("other rights", 200), ("full", 200)]
)
async def test_a_pause_that_does_not_fit_keeps_its_own_wake(world, monkeypatch, why, remaining):
    wakes = await _start(world)
    try:
        await _ping(world)
        (first,) = wakes.kept_pauses(CHAT)
        if why == "other rights":
            world.slot.follows = False
        elif why == "full":
            monkeypatch.setattr(kept_pause, "_REASONS_MAX", 1)
        _waits_again(world, "another step")
        assert (await _ping(world, remaining=remaining))["end_wait_kept"] is True
        assert first in wakes.kept_pauses(CHAT)
        assert sorted(_said(wakes)) == [["another step"], [WAIT["reason"]]]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_longest_text_of_a_pause_is_delivered(world, taken) -> None:
    wakes = await _start(world)
    try:
        for n in range(kept_pause._REASONS_MAX + 1):
            _waits_again(world, f"{n}" + "\U0001f600" * 600)
            assert (await _ping(world))["end_wait_kept"] is True
            await _removed()
        # The ninth reason does not fit, so it is one of two wakes and none is dropped.
        assert sorted(map(len, _said(wakes))) == [1, kept_pause._REASONS_MAX]
        for job in wakes.kept_pauses(CHAT):
            await wakes._fire(job)
        texts = [event["own_text"] for event in taken]
        assert len(texts) == 2 and all(kept_pause._TAIL in text for text in texts)
        assert max(map(len, texts)) < 5000
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wait_in_the_wakes_own_turn_does_not_repeat_its_step(world, taken) -> None:
    wakes = await _start(world)
    try:
        await _ping(world, remaining=0)
        (job,) = wakes.kept_pauses(CHAT)
        await wakes._fire(job)
        assert len(taken) == 1
        # Its job is there until its turn ends, and a message ends a `wait` of that turn.
        _waits_again(world, "the next step", 60)
        await _ping(world, seconds=60, remaining=10)
        assert ["the next step"] in _said(wakes)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_for_the_same_time_and_a_pause_leave_each_other_alone(world) -> None:
    wakes = await _start(world)
    try:
        own = await wakes.schedule(CHAT, "mine", {"at_ts": time.time() + 200}, follows=True)
        assert (await _ping(world))["end_wait_kept"] is True
        assert _said(wakes) == [[WAIT["reason"]]]
        kept_pause.drop(world.state, world.slot, kept_pause.hold(world.state, world.slot))
        await _removed()
        assert [(job.id, job.message) for job in wakes._jobs_of(CHAT)] == [(own["id"], "mine")]
    finally:
        await wakes.stop()


async def _stop(world: Any) -> None:
    await kept_pause.dropped(world.state, world.slot, kept_pause.hold(world.state, world.slot))


async def _empty(wakes: ChatWakes) -> None:
    """Until nothing waits in the inbox of the chat."""

    async def empty() -> bool:
        news = wakes.news_for(CHAT)
        if news is not None:  # None once its reader is done
            news.set()
        page = await asyncio.to_thread(wakes._open().backlog, after=None)
        return not any(chat_wakes._holds(box) for box in page["inboxes"])

    await async_wait_until(empty)


@pytest.mark.asyncio
async def test_a_stop_holds_over_a_restart_when_the_store_was_busy(world, taken, monkeypatch):
    wakes = await _start(world)

    async def busy(ids: list[str]) -> None:
        raise CronStoreBusy("busy")

    monkeypatch.setattr(wakes, "remove_pauses", busy)
    try:
        await _ping(world)
        await _stop(world)
        await _removed()
        _waits_again(world, "a newer step")
        assert (await _ping(world))["end_wait_kept"] is True
    finally:
        await wakes.stop()
    wakes = await _start(world)
    try:
        stopped, newer = sorted(wakes._jobs_of(CHAT), key=lambda job: job.created_ts)
        assert wakes.kept_pauses(CHAT) == [newer]
        await asyncio.wait_for(wakes._fire(stopped), default_timeout())
        assert taken == [] and not stopped.last_error
        await asyncio.wait_for(wakes._fire(newer), default_timeout())
        assert len(taken) == 1 and "a newer step" in taken[0]["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_pause_and_a_stop_in_one_tick_of_the_clock_keep_their_order(world, monkeypatch):
    # The Windows clock can stand still for 15 ms.
    still = SimpleNamespace(time=lambda at=time.time(): at)
    wakes = await _start(world)
    monkeypatch.setattr(kept_pause, "time", still)
    monkeypatch.setattr(pause_stops, "time", still, raising=False)
    try:
        await _ping(world)
        await _stop(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == []
        _waits_again(world, "a newer step")
        assert (await _ping(world))["end_wait_kept"] is True
        assert len(wakes.kept_pauses(CHAT)) == 1
        await _stop(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [True, False], ids=["signed", "no signing key"])
@pytest.mark.parametrize("restart", ["never", "before the stop", "after the stop"])
async def test_a_stop_drops_a_wake_that_waits_in_the_inbox(
    world, taken, monkeypatch, signed, restart
) -> None:
    ran = inbox_worker._receive
    busy = True
    tab = SimpleNamespace(key="tab-1", linked_session_key="", dashboard_state=None)

    async def receive(*args: Any, **kw: Any) -> Any:
        # The tab asks once more as it takes the turn: a Stop can come after the look.
        if busy or not kw["admit_also"](tab):
            return NotNow("the session runs a turn")
        return await ran(*args, **kw)

    def no_key() -> bytes:
        raise OSError("no key")

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    # A reader that ends in the middle of a look leaves its lease to run out.
    monkeypatch.setitem(Account.claim.__kwdefaults__, "lease_seconds", 2)
    if not signed:
        monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", no_key)
    wakes = await _start(world)
    try:
        await _ping(world, remaining=0)
        (job,) = wakes.kept_pauses(CHAT)
        # Its fire gives up while the chat is busy: the job goes, and its event stays.
        monkeypatch.setattr("kiro_crew.cron_service.execution.effective_wake_budget", lambda _j: 0)
        monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0)
        await wakes._fire(job)
        await wakes.remove_pauses([job.id])
        assert any(map(chat_wakes._holds, wakes._open().backlog(after=None)["inboxes"]))
        if restart == "before the stop":
            await wakes.stop()
            wakes = await _start(world)
        await _stop(world)
        if restart == "after the stop":
            await wakes.stop()
            wakes = await _start(world)
        busy = False
        await _empty(wakes)
        assert taken == []
    finally:
        await wakes.stop()
    wakes = await _start(world)  # Nothing of the chat can run any more, so its row goes.
    try:
        assert not wakes.stops
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_between_the_look_and_the_turn_refuses_the_turn(world) -> None:
    wakes = await _start(world)
    try:
        await _ping(world, remaining=0)
        (job,) = wakes.kept_pauses(CHAT)
        event = {"id": f"schp_{job.id}_{int(job.schedule.at_ts)}"}
        rows = [wake_batch.Row("d1", "s", event, signed) for signed in (True, None)]
        checks = [wake_batch.admits([row], wakes, CHAT) for row in rows]
        tab = SimpleNamespace(key="tab-1", linked_session_key="", dashboard_state=None)
        assert [check(tab) for check in checks] == [True, True]
        held = kept_pause.hold(world.state, world.slot)
        assert [check(tab) for check in checks] == [False, False]
        kept_pause.undo(world.state, held)
        assert [check(tab) for check in checks] == [True, True]
        run_now = f"schp_{job.id}_{chat_wakes.manual_occurrence(time.time())}"
        assert wakes.pause_state(CHAT, run_now) is None
        other = wake_batch.Row("d2", "s", {"id": "sch_other_1"}, True)
        await _stop(world)
        assert wakes.pause_state(CHAT, run_now) == "off"
        assert wake_batch.admits([other], wakes, CHAT)(tab) is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_pause_that_comes_due_during_a_declined_stop_comes(world, taken, monkeypatch):
    monkeypatch.setattr(wake_batch, "HOLD_LOOK_SECS", 0)
    wakes = await _start(world)
    try:
        await _ping(world, remaining=0)
        (job,) = wakes.kept_pauses(CHAT)
        held = kept_pause.hold(world.state, world.slot)
        fire = asyncio.ensure_future(wakes._fire(job))
        # Until the reader looked at it and set it aside.
        seen = asyncio.Event()
        real = wakes.pause_state

        def pause_state(chat: Any, event_id: object) -> str | None:
            seen.set()
            return real(chat, event_id)

        wakes.pause_state = pause_state
        await asyncio.wait_for(seen.wait(), default_timeout())
        assert taken == [] and not fire.done()
        kept_pause.undo(world.state, held)
        await asyncio.wait_for(fire, default_timeout())
        assert len(taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_replaced_pause_never_comes_while_the_store_is_busy(world, taken, monkeypatch):
    wakes = await _start(world)

    async def busy(ids: list[str]) -> None:
        raise CronStoreBusy("busy")

    monkeypatch.setattr(wakes, "remove_pauses", busy)
    try:
        await _ping(world)
        (first,) = wakes.kept_pauses(CHAT)
        _waits_again(world, "again")
        assert (await _ping(world))["end_wait_kept"] is True
        await _removed()
        assert len(wakes._jobs_of(CHAT)) == 2 and _said(wakes) == [["again", WAIT["reason"]]]
        await asyncio.wait_for(wakes._fire(first), default_timeout())
        event = f"schp_{first.id}_{int(first.schedule.at_ts)}"
        assert taken == [] and wakes.pause_state(CHAT, event) == "off"
    finally:
        await wakes.stop()
    wakes = await _start(world)  # The busy store still has it.
    try:
        assert len(wakes._jobs_of(CHAT)) == 2 and _said(wakes) == [["again", WAIT["reason"]]]
        await asyncio.wait_for(wakes._fire(first), default_timeout())
        assert taken == [] and wakes.pause_state(CHAT, event) == "off"
    finally:
        await wakes.stop()


def test_a_replaced_pause_is_forgotten_once_nothing_of_it_can_run(tmp_path) -> None:
    stops = pause_stops.PauseStops()
    stops.expect("box")
    stops.supersede("box", ["old"])
    assert not stops.keep_only(set(), {})  # Its job may be on its way to the store.
    asyncio.run(stops.save(tmp_path))
    stops = pause_stops.PauseStops()
    stops.load(tmp_path)
    assert not stops.keep_only(set(), {"old": "box"})
    assert not stops.keep_only({"box"}, {})
    assert stops.keep_only(set(), {"new": "box"}) and stops.state("box", 1.0, "old") is None
    assert stops.keep_only(set(), {}) and not stops


@pytest.mark.asyncio
@pytest.mark.parametrize("due", ["9" * 400, "9" * 16, "²"], ids=["huge", "long", "no digit"])
async def test_an_id_with_no_time_a_clock_can_show_names_no_pause(world, due: str) -> None:
    wakes = await _start(world)
    try:
        await _ping(world)
        await _stop(world)
        assert wakes.pause_state(CHAT, f"schp_j_{due}") is None
        assert wakes.pause_state(CHAT, "schp_j_1000") == "off"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_counts_when_its_file_could_not_be_read(world) -> None:
    wakes = await _start(world)
    await _ping(world)
    await wakes.stop()
    (chat_wakes.store_dir() / pause_stops.FILE_NAME).write_text("{", encoding="utf-8")
    wakes = await _start(world)
    try:
        assert len(wakes.kept_pauses(CHAT)) == 1
        await _stop(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_during_the_first_start_is_not_forgotten(world) -> None:
    wakes = await _start(world)
    try:
        # A pause whose job is not in the store yet, and a Stop of it.
        began = time.time()
        wakes.stops.expect(CHAT.inbox)
        await _stop(world)
        await wakes._forget_stops()
        assert wakes.stops.state(CHAT.inbox, began, "j") == "off"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_of_a_chat_with_no_kept_pause_writes_nothing(world, tmp_path) -> None:
    wakes = await _start(world)
    try:
        await wakes.schedule(CHAT, "mine", {"at_ts": time.time() + 200}, follows=True)
        await _stop(world)
        assert not list(tmp_path.rglob(pause_stops.FILE_NAME))
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_pause_all_while_it_is_stored_keeps_it(world, monkeypatch) -> None:
    wakes = await _start(world)
    real = wakes.schedule

    async def schedule(*args: Any, **kw: Any) -> Any:
        world.slot._stop_generation += 1  # What Pause all moves; no person's Stop is noted.
        return await real(*args, **kw)

    monkeypatch.setattr(wakes, "schedule", schedule)
    try:
        assert (await _ping(world))["end_wait_kept"] is True
        await _removed()
        assert len(wakes.kept_pauses(CHAT)) == 1
    finally:
        await wakes.stop()


def test_the_text_cancels_only_a_schedule_for_the_same_pause() -> None:
    tail = kept_pause._TAIL
    assert "about a minute of the time this wake-up was due stands for this same pause: " in tail
    assert "Leave every other one, also one that asks for such a step at another time" in tail


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["stopped", "compacting", "raises", "raises late"])
async def test_only_a_stop_that_takes_calls_the_pauses_off(world, monkeypatch, answer) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import mate_thread_wakes, stop_report_hold, terminal_run_wake
    from kiro_crew.dashboard.chat_api import turn_stop

    wakes = await _start(world)
    slot = world.slot
    slot._stop_state, slot._queue = "idle", []

    async def stop(_slot: Any, told: Any) -> dict[str, Any]:
        assert wakes.kept_pauses(CHAT) == []  # held before the turn's end can start one
        if answer == "raises late":
            slot._stop_generation += 1
        if answer.startswith("raises"):
            raise RuntimeError("no")
        return {"ok": True, "compacting": answer == "compacting"}

    monkeypatch.setattr(crew_pause, "stop_for_person", stop)
    monkeypatch.setattr(turn_stop, "stop_slot_turn", lambda *a, **kw: None)
    monkeypatch.setattr(mate_thread_wakes, "hold_after_stop", lambda *a: None)
    monkeypatch.setattr(stop_report_hold, "hold", lambda *a: None)
    monkeypatch.setattr(terminal_run_wake, "hold", lambda *a: [])
    try:
        await _ping(world)
        kept = wakes.kept_pauses(CHAT)
        call = turn_stop.stop_slot_turn_for_person(world.state, slot, person=True, by_agent=True)
        if answer.startswith("raises"):
            with pytest.raises(RuntimeError):
                await call
        else:
            await call
        await _removed()
        stays = answer in ("compacting", "raises")
        assert wakes.kept_pauses(CHAT) == wakes._jobs_of(CHAT) == (kept if stays else [])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_slow_disk_does_not_hold_a_stop(world, monkeypatch) -> None:
    wakes = await _start(world)
    gate = asyncio.Event()
    save = wakes.save_stops

    async def slow() -> None:
        await gate.wait()
        await save()

    try:
        await _ping(world)
        monkeypatch.setattr(wakes, "save_stops", slow)
        monkeypatch.setattr(kept_pause, "_SAVE_SECS", 0)
        await _stop(world)
        assert wakes.kept_pauses(CHAT) == [] and len(wakes._jobs_of(CHAT)) == 1
        gate.set()
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        gate.set()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_declined_stop_while_it_is_stored_keeps_both_pauses(world, monkeypatch) -> None:
    wakes = await _start(world)
    await _ping(world)
    earlier = wakes.kept_pauses(CHAT)
    _waits_again(world, "another step")
    monkeypatch.setattr(kept_pause, "_joins", lambda *a: False)
    real = wakes.schedule

    async def schedule(*args: Any, **kw: Any) -> Any:
        made = await real(*args, **kw)
        kept_pause.hold(world.state, world.slot)
        return made

    monkeypatch.setattr(wakes, "schedule", schedule)
    try:
        await _ping(world)
        await _removed()
        assert wakes.kept_pauses(CHAT) == []
        kept_pause.undo(world.state, CHAT.inbox)
        assert len(earlier) == 1 and earlier[0] in wakes.kept_pauses(CHAT)
        assert len(wakes.kept_pauses(CHAT)) == 2
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True], ids=["before the ping", "while it is stored"])
async def test_a_turn_a_stop_is_still_ending_keeps_nothing(world, monkeypatch, late) -> None:
    from kiro_crew import crew_pause

    wakes = await _start(world)
    slot = world.slot
    slot.running, slot._queue, slot._turn_generation = True, [], 3
    real = wakes.schedule

    async def schedule(*args: Any, **kw: Any) -> Any:
        made = await real(*args, **kw)
        await _stop(world)
        return made

    try:
        if late:
            monkeypatch.setattr(wakes, "schedule", schedule)
        else:
            await _stop(world)
            crew_pause.note_stop(slot)  # The engine is asked, and the turn runs until it answers.
        assert "end_wait_kept" not in await _ping(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_slow_store_does_not_hold_the_ping(world, monkeypatch) -> None:
    wakes = await _start(world)
    gate = asyncio.Event()

    async def schedule(*args: Any, **kw: Any) -> Any:
        await gate.wait()
        return {"id": "j", "next": 0}

    monkeypatch.setattr(wakes, "schedule", schedule)
    monkeypatch.setattr(kept_pause, "_KEEP_SECS", 0)
    try:
        assert "end_wait_kept" not in await _ping(world)
    finally:
        gate.set()
        await wakes.stop()


def test_only_the_one_open_call_gives_its_arguments() -> None:
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    spent: set[str] = set()
    calls = {"c1": {"arguments": {**WAIT, "__purpose": "x"}}, "c2": dict(WAIT)}
    named = SimpleNamespace(mcp_server_name="kirocrew-core", tool_name="wait")
    tracker = SimpleNamespace(
        states=lambda: [(call_id, named) for call_id in calls],
        is_spent=spent.__contains__,
        spend=lambda call_id: spent.add(call_id) is None,
    )
    raw = {scoped_tool_cache_key("s", call_id): given for call_id, given in calls.items()}
    handle = SimpleNamespace(_tool_tracker=tracker, _session_id="s", _tool_call_raw_params=raw)
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    assert open_calls.take_only_open_call(provider, "wait") is None
    del calls["c2"]
    assert open_calls.take_only_open_call(provider, "wait", seconds=60) is None
    assert open_calls.take_only_open_call(provider, "wait", seconds=300) == WAIT
    assert open_calls.take_only_open_call(provider, "wait") is None
    assert open_calls.take_only_open_call(None, "wait") is None


def test_a_call_that_may_be_a_sub_agents_still_competes() -> None:
    """With the conductor's ``wait`` open and a child's not yet owned, which one asks is not
    known: neither is spent."""
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    spent: set[str] = set()
    own = SimpleNamespace(mcp_server_name="kirocrew-core", tool_name="wait")
    child = SimpleNamespace(
        mcp_server_name="kirocrew-core", tool_name="wait", owner_confirmed=False
    )
    states = [("c1", own), ("c2", child)]
    tracker = SimpleNamespace(
        states=lambda: list(states),
        is_spent=spent.__contains__,
        spend=lambda call_id: spent.add(call_id) is None,
    )
    raw = {scoped_tool_cache_key("s", call_id): dict(WAIT) for call_id, _ in states}
    handle = SimpleNamespace(_tool_tracker=tracker, _session_id="s", _tool_call_raw_params=raw)
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    assert open_calls.take_only_open_call(provider, "wait", seconds=300) is None
    assert spent == set()
    states.pop()
    assert open_calls.take_only_open_call(provider, "wait", seconds=300) == WAIT
    states[0] = ("c1", child)
    spent.clear()
    assert open_calls.take_only_open_call(provider, "wait", seconds=300) is None
