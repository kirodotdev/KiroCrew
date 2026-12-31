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
from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import kept_pause
from kiro_crew.dashboard.handlers import automation
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import default_timeout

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
    )
    it = SimpleNamespace(slot=slot, call=dict(WAIT), state=None, provider=MagicMock())
    agents = SimpleNamespace(
        get_agent=lambda _key: it.agent,
        get_provider=lambda _key: it.provider,
        channel_key_for_stem=lambda _name: "",
    )
    it.agent, it.sessions = "kirocrew-conductor", agents
    monkeypatch.setattr(crew_mode, "conductor_agents", lambda: frozenset({"kirocrew-conductor"}))

    def take(provider: Any, tool: str, *, seconds: int) -> Any:
        assert tool == "wait"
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
@pytest.mark.parametrize(
    "agent, kept", [("kirocrew-conductor", True), ("kirocrew", False), ("kirocrew-worker", False)]
)
async def test_the_keepalive_route_keeps_a_pause_for_a_conductor_alone(
    world, monkeypatch, agent, kept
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
    world.slot, world.agent = slot, agent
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
            world.agent = "kirocrew"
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
    await asyncio.wait_for(asyncio.gather(*kept_pause._tasks), default_timeout())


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
        assert _said(wakes) == [["again 1", "again 0", WAIT["reason"]]]
        await _removed()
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


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", [False, True], ids=["its run waits", "its run gave up"])
async def test_a_stop_drops_a_wake_that_was_sent_already(world, taken, gone) -> None:
    wakes = await _start(world)
    try:
        await _ping(world)
        (job,) = wakes.kept_pauses(CHAT)
        event = f"sch_{job.id}_{int(job.schedule.at_ts)}"
        assert wakes.quiet_state(CHAT, event) is None
        if gone:
            await wakes.remove_called_off([job.id])
        held = kept_pause.hold(world.state, world.slot)
        assert held == [job.id] and wakes.quiet_state(CHAT, event) == "gone"
        assert wakes.quiet_state(CHAT, "sch_other_1") is None
        kept_pause.drop(world.state, world.slot, held)
        await _removed()
        assert wakes._jobs_of(CHAT) == [] and kept_pause.hold(world.state, world.slot) == []
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == []
    finally:
        await wakes.stop()
    wakes = await _start(world)
    try:
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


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
        if answer == "raises late":
            await _removed()  # any other Stop answers once they are off the disk
        stays = answer in ("compacting", "raises")
        assert wakes.kept_pauses(CHAT) == wakes._jobs_of(CHAT) == (kept if stays else [])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_slow_disk_does_not_hold_a_stop(world, monkeypatch) -> None:
    wakes = await _start(world)
    gate = asyncio.Event()
    remove = wakes.remove_called_off

    async def slow(ids: list[str]) -> None:
        await gate.wait()
        await remove(ids)

    monkeypatch.setattr(wakes, "remove_called_off", slow)
    monkeypatch.setattr(kept_pause, "_REMOVE_SECS", 0)
    try:
        await _ping(world)
        await kept_pause.dropped(world.state, world.slot, kept_pause.hold(world.state, world.slot))
        assert wakes.kept_pauses(CHAT) == [] and len(wakes._jobs_of(CHAT)) == 1
        gate.set()
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        gate.set()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_while_it_is_stored_keeps_only_an_earlier_pause(world, monkeypatch) -> None:
    wakes = await _start(world)
    await _ping(world)
    earlier = wakes.kept_pauses(CHAT)
    _waits_again(world, "another step")
    monkeypatch.setattr(kept_pause, "_joins", lambda *a: False)
    real = wakes.schedule

    async def schedule(*args: Any, **kw: Any) -> Any:
        made = await real(*args, **kw)
        world.slot._stop_generation += 1
        return made

    monkeypatch.setattr(wakes, "schedule", schedule)
    try:
        assert "end_wait_kept" not in await _ping(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == wakes.kept_pauses(CHAT) == earlier != []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True], ids=["before the ping", "while it is stored"])
async def test_a_turn_a_stop_is_still_ending_keeps_nothing(world, monkeypatch, late) -> None:
    from kiro_crew import crew_pause

    wakes = await _start(world)
    slot, taken, over = world.slot, asyncio.Event(), asyncio.Event()
    slot.running, slot._queue, slot._turn_generation = True, [], 3
    real = wakes.schedule

    async def ends() -> dict[str, Any]:
        taken.set()  # The engine is asked, and the turn runs until it answers.
        await over.wait()
        return {"ok": True}

    async def schedule(*args: Any, **kw: Any) -> Any:
        made = await real(*args, **kw)
        press.append(asyncio.create_task(crew_pause.stop_for_person(slot, ends(), save=False)))
        await taken.wait()
        return made

    press: list[asyncio.Task[Any]] = []
    try:
        if late:
            monkeypatch.setattr(wakes, "schedule", schedule)
        else:
            press.append(asyncio.create_task(crew_pause.stop_for_person(slot, ends(), save=False)))
            await taken.wait()
            slot._stop_generation += 1
        assert "end_wait_kept" not in await _ping(world)
        await _removed()
        assert wakes._jobs_of(CHAT) == []
    finally:
        over.set()
        await asyncio.gather(*press)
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
