# SPDX-License-Identifier: Apache-2.0
"""What reaches a Bot's chat between a restart's Stop and its Reload (RFC section 8.2, item 2).

A message, a goal check-in and an owner's wake come in through their own real paths; the
engine's Stop and Reload are faked, and a turn is recorded in place of a model.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import BOT

from kiro_crew import member_goals
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import crew_api_owner_bot_restart as restart
from kiro_crew.dashboard import goal_reminder, mate_thread_wakes, mate_welcome
from kiro_crew.dashboard.handlers import crew_pause as crew_pause_handlers
from kiro_crew.testing.wait import async_wait_until

#: The data home, the wake route and a recorded wake turn, as the wake's own tests use them.
world = wake_tests.world


async def _message(world: Any) -> None:
    # The test app signs nobody in; with no owner named, the sender is the machine's own.
    world.state.owner_id = ""
    async with TestClient(TestServer(_make_app(world.state))) as client:
        sent = {"slot": world.key, "message": "hi"}
        assert (await client.post("/api/chat?ws=1", json=sent)).status == 200


async def _check_in(world: Any) -> None:
    job = SimpleNamespace(managed_by=goal_reminder.managed_key(BOT, "daily"))
    outcome = await goal_reminder.fire(world.state, job)
    waits = goal_reminder.QUEUE_WAITS_SKIP if world.slot._queue else "started"
    assert outcome == waits


async def _wake(world: Any) -> None:
    assert (await world.wake())[0] == 202
    await world.held_back()


ARRIVALS = {"message": _message, "check-in": _check_in, "wake": _wake}


async def _restart(world: Any, monkeypatch, arrive) -> tuple[int, dict[str, Any]]:
    """One restart of the Bot, with *arrive* between its Stop and its Reload."""
    state, slot = world.state, world.slot

    async def stop(_state, the_slot, **_kwargs):
        if the_slot.task is not None:
            world.end()
        return {"ok": True}

    async def reload(_state, _slot):
        return web.json_response({"ok": True})

    async def between(_state, _session):
        await arrive()

    async def drain(_state, the_slot, **_kwargs):
        # The queued message's turn, over: its end lets what waits go on.
        the_slot._queue.clear()
        mate_thread_wakes.schedule_flush(state, the_slot.key)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop)
    monkeypatch.setattr(restart, "_reload", reload)
    monkeypatch.setattr(restart, "_stop_sub_agents", between)
    monkeypatch.setattr(crew_pause_handlers, "drain_held_queue", drain)
    answer = await restart._restarted(state, slot, BOT, "rid")
    assert isinstance(answer, web.Response)
    # Its own last step: the holds it set are lifted and the queue goes on.
    await async_wait_until(lambda: not any(_lifts(t) for t in state._background_tasks))
    return answer.status, json.loads(answer.text or "{}")


def _lifts(task: asyncio.Task[Any]) -> bool:
    return getattr(task.get_coro(), "__name__", "") == restart._let_queue_go.__name__


@pytest.fixture
def started(world, monkeypatch) -> list[str]:
    """The turns that began, by what began them."""
    turns: list[str] = []

    async def run_chat(_state, slot, _message, **_kwargs):
        turns.append("message")
        await asyncio.Event().wait()

    def dispatch(_state, slot, _prompt, **kwargs):
        turns.append("check-in" if kwargs.get("goal_checkin") else "wake")
        world.busy(slot)
        return True

    monkeypatch.setattr(chat_handlers, "_run_chat", run_chat)
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    member_goals.set_goal(BOT, BOT, "Keep docs current", by="user")
    member_goals.set_schedules(BOT, BOT, {"daily": True})
    return turns


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [False, True], ids=["empty-queue", "a-message-waits"])
@pytest.mark.parametrize("stopped", [False, True], ids=["was-idle", "stopped-a-turn"])
@pytest.mark.parametrize("arrival", list(ARRIVALS))
async def test_what_arrives_before_the_reload(
    world, monkeypatch, started, arrival, stopped, queued
) -> None:
    await world.open()
    if stopped:
        world.busy()
    if queued:
        world.slot.queue_insert(0, "next")
    starts = {"message": True, "check-in": not queued, "wake": not queued and not stopped}[arrival]

    status, body = await _restart(world, monkeypatch, lambda: ARRIVALS[arrival](world))

    if starts:
        error = body["error"]
        assert (status, error["code"]) == (409, "turn_started")
        assert (error["stopped"], error["replaced"]) == (stopped, False)
        assert started == [arrival]
        return
    assert (status, body["stopped"], body["replaced"]) == (200, stopped, True)
    if arrival == "wake":
        await async_wait_until(lambda: started == ["wake"])
    else:
        assert started == [], "this check-in is skipped, not kept"


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["before", "during"])
async def test_a_wake_after_the_owners_own_stop_waits_for_the_next_turn(
    world, monkeypatch, started, pressed
) -> None:
    await world.open()

    async def owner_stops() -> None:
        await chat_handlers.stop_slot_turn_for_person(world.state, world.slot, person=True)

    async def arrive() -> None:
        if pressed == "during":
            await owner_stops()
        await _wake(world)

    if pressed == "during":
        world.busy()
    else:
        mate_thread_wakes.hold_after_stop(world.state, world.slot)
    status, body = await _restart(world, monkeypatch, arrive)
    assert (status, body["replaced"]) == (200, True)
    await world.held_back()
    assert started == [] and world.waiting == ["a"]
    # The next turn in the chat ends the hold, and its end lets the wake run.
    world.busy()
    world.let_go()
    world.end()
    await async_wait_until(lambda: started == ["wake"])
