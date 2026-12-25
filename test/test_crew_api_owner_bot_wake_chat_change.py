# SPDX-License-Identifier: Apache-2.0
"""An owner's wake when its Bot's chat is another one now, while a Resume runs, and beside
an app's wake.

A Bot's chat key is derived from its memory store, so a Bot that moves to another store has
another chat. Driven as ``test_crew_api_owner_bot_wake.py`` drives the route.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from crew_pause_store import isolate_pause_store
from member_memory_helpers import write_member_manifest
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import BOT, _ends, _hold_app_refs, _key
from test_crew_pause import _req

from kiro_crew import crew_pause, memory_stores
from kiro_crew.config.loader import _invalidate_config_cache, config_path
from kiro_crew.dashboard import app_bot_wake, chat_handlers
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import goal_reminder, goal_setup, mate_thread_wakes
from kiro_crew.dashboard.handlers import crew_pause as pause_routes
from kiro_crew.testing.wait import async_wait_until

#: The data home, the route and a recorded dispatch, as the wake's own tests use them.
world = wake_tests.world


def _move_store(name: str = "moved", *, declared: bool = True) -> None:
    """*BOT* uses the memory store *name* from now on; undeclared, its chat has no key."""
    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    if declared:
        store = path.parent / "memory_stores" / name
        data["memory_stores"][name] = write_member_manifest(store, BOT)
    data["agents"][BOT]["memory_store"] = name
    path.write_text(json.dumps(data), encoding="utf-8")
    _invalidate_config_cache()


# ── the Bot's chat is another one now ──


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", [True, False], ids=["new-chat-open", "not-opened-yet"])
async def test_a_wake_waiting_in_a_chat_the_bot_left_ends_cancelled(world, opened) -> None:
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    _move_store()
    assert _key() != world.key
    if opened:
        await world.open()
    world.end()
    owner_wake.recheck(world.state)  # as the settings watcher does
    await world.over()
    assert world.turns == [] and _ends() == [("a", "cancelled")]
    # The next wake runs in the chat the Bot has now.
    assert (await world.wake("b"))[1]["status"] == "started"
    await world.started()
    assert world.turns[0]["key"] == _key() != world.key


@pytest.mark.asyncio
async def test_a_wake_waits_while_its_bots_chat_cannot_be_told(world) -> None:
    await world.open()
    world.busy()
    await world.wake()
    await world.held_back()
    _move_store("nowhere", declared=False)
    world.looks_before = world.looks
    world.end()
    owner_wake.recheck(world.state)
    await world.held_back()
    assert world.turns == [] and _ends() == [] and world.waiting == ["a"]
    assert owner_wake.wakes_of(world.state).look is not None
    _move_store(f"member-{BOT}")
    owner_wake.recheck(world.state)
    await world.started()
    assert world.turns[0]["key"] == world.key


@pytest.mark.asyncio
async def test_a_store_that_is_readable_again_lets_the_wake_run(world, monkeypatch) -> None:
    """The settings files did not change, so the failure must not have been remembered."""
    await world.open()
    world.busy()
    await world.wake()
    await world.held_back()
    of = memory_stores._named_store_dir

    def _away(_name: str) -> Any:
        raise memory_stores.UnknownMemoryStore("the directory is a link")

    monkeypatch.setattr(memory_stores, "_named_store_dir", _away)
    world.looks_before = world.looks
    world.end()
    owner_wake.recheck(world.state)
    await world.held_back()
    assert world.turns == [] and world.waiting == ["a"]
    # A new wake gets the store's own refusal, at the session limit too.
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 0)
    status, body, _ = await world.wake("b")
    assert (status, body["error"]["code"]) == (503, "store_unavailable")
    monkeypatch.setattr(memory_stores, "_named_store_dir", of)
    owner_wake.recheck(world.state)
    await world.started()


@pytest.mark.asyncio
async def test_the_limit_is_asked_about_the_chat_the_open_would_use(world, monkeypatch) -> None:
    await world.open()
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    assert (await world.wake())[0] == 202  # the open chat takes no further place
    await world.started()
    _move_store()
    status, body, _ = await world.wake("b")
    assert (status, body["error"].get("code")) == (429, "concurrency_limit")
    assert list(world.state._slots) == [world.key]


# ── while a Resume runs ──


@pytest.fixture
def resume(world, monkeypatch, tmp_path):
    """Resume the Bot through its route; a Continue of the stopped turn is recorded."""
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    monkeypatch.setattr(pause_routes, "_SETTLE_STEP_SECS", 0)
    monkeypatch.setattr(pause_routes, "_SETTLE_TRIES", 10**9)

    async def _allow(*_args: Any) -> None:
        return None

    async def _continue(_state: Any, slot: Any, **_kw: Any) -> str:
        world.turns.append({"key": slot.key, "prompt": "continue", "actor": "user"})
        world.busy(slot)
        return "resumed"

    monkeypatch.setattr(pause_routes, "_gate", _allow)
    monkeypatch.setattr(chat_handlers, "continue_slot_turn", _continue)
    return lambda: asyncio.ensure_future(pause_routes.api_crew_resume(_req(world.state, world.key)))


@pytest.mark.asyncio
async def test_a_resume_continues_the_stopped_turn_before_a_waiting_wake(
    world, monkeypatch, resume
) -> None:
    go = asyncio.Event()

    async def _load(_slot: Any) -> None:
        await go.wait()

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", _load)
    await world.open()
    world.busy()
    crew_pause.pause(world.key, [], [world.key])
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    resuming = resume()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    # The stopped turn ends while the Resume waits for it, and its end asks for the wake.
    world.looks_before = world.looks
    world.end("cancelled")
    mate_thread_wakes.schedule_flush(world.state, world.key)
    await async_wait_until(lambda: world.looks > world.looks_before and not world.flush_runs)
    go.set()
    assert (await asyncio.wait_for(resuming, 30)).status == 200
    assert [turn["prompt"] for turn in world.turns] == ["continue"]
    assert world.waiting == ["a"]
    world.end()
    await world.started(2)
    assert world.turns[1]["prompt"].startswith("[Program wake")


async def _end_the_resume(resuming: Any, how: str, worker: Any, monkeypatch: Any) -> None:
    """The Resume that waits for *worker* succeeds, fails or is cancelled."""
    if how == "cancelled":
        resuming.cancel()
        await asyncio.wait([resuming], timeout=30)
        assert resuming.cancelled()
        return

    def _fail(*_args: Any, **_kw: Any) -> bool:
        raise RuntimeError("no hand-back is recorded")

    if how == "failed":
        monkeypatch.setattr(crew_pause, "forget_resuming", _fail)
    worker.task, turn = None, worker.task
    turn.set_result(None)
    if how == "failed":
        with pytest.raises(RuntimeError, match="no hand-back"):
            await asyncio.wait_for(resuming, 30)
    else:
        assert (await asyncio.wait_for(resuming, 30)).status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["succeeds", "failed", "cancelled"])
async def test_a_waiting_wake_runs_once_the_resume_is_over(world, monkeypatch, resume, how) -> None:
    """The Bot was idle; one of its workers is slow to hand back."""
    await world.open()
    worker = world.state.get_or_create_slot(name="w1", agent=BOT)
    world.busy(worker)
    crew_pause.pause(world.key, ["w1"], ["w1"])
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    resuming = resume()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    # A wake sent now waits too, and is told so.
    assert (await world.wake("b"))[1]["status"] == "queued"
    await world.held_back()
    assert world.turns == []
    await _end_the_resume(resuming, how, worker, monkeypatch)
    await async_wait_until(lambda: any("#a, #b" in turn["prompt"] for turn in world.turns))


@pytest.mark.asyncio
async def test_a_resume_cancelled_in_its_first_write_leaves_no_wake_waiting(
    world, monkeypatch, resume
) -> None:
    await world.open()
    crew_pause.pause(world.key, [], [])
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    writing, go, drop = threading.Event(), threading.Event(), crew_pause.resume

    def _slow(root: str) -> Any:
        writing.set()
        assert go.wait(30)
        return drop(root)

    monkeypatch.setattr(crew_pause, "resume", _slow)
    resuming = resume()
    await async_wait_until(writing.is_set)
    resuming.cancel()
    await asyncio.sleep(0)
    go.set()
    await asyncio.wait([resuming], timeout=30)
    assert resuming.cancelled()
    await world.started()
    assert world.turns[0]["prompt"].startswith("[Program wake")


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["succeeds", "failed", "cancelled"])
async def test_a_goal_nudge_is_sent_once_the_resume_is_over(
    world, monkeypatch, resume, how
) -> None:
    monkeypatch.setattr(goal_setup, "POLL_SECS", 0)
    checks: list[str] = []
    idle_thread = goal_reminder._idle_thread
    monkeypatch.setattr(
        goal_reminder, "_idle_thread", lambda *args: (checks.append(""), idle_thread(*args))[1]
    )
    await world.open()
    worker = world.state.get_or_create_slot(name="w1", agent=BOT)
    world.busy(worker)
    crew_pause.pause(world.key, ["w1"], ["w1"])
    resuming = resume()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    nudge = asyncio.ensure_future(
        goal_setup._wait_and_send(world.state, BOT, BOT, lambda _rec, _tools: "[Goal set]")
    )
    await async_wait_until(lambda: len(checks) >= 2 or nudge.done())
    assert world.turns == [] and not nudge.done()
    await _end_the_resume(resuming, how, worker, monkeypatch)
    assert await asyncio.wait_for(nudge, 30) == "started"
    mine = [turn["prompt"] for turn in world.turns if turn["key"] == world.key]
    assert mine == ["[Goal set]"]


# ── beside an app's wake ──


@pytest.mark.asyncio
async def test_an_app_behind_the_owners_wake_is_told_queued(world, monkeypatch) -> None:
    monkeypatch.setattr(app_bot_wake, "still_granted", lambda _slug, wakes: wakes)
    await world.open()
    settle, asked, go = owner_wake.settle, asyncio.Event(), asyncio.Event()

    async def held(state: Any, key: str) -> set[str]:
        asked.set()
        await go.wait()
        return await settle(state, key)

    monkeypatch.setattr(owner_wake, "settle", held)
    assert (await world.wake())[1]["status"] == "started"
    await asyncio.wait_for(asked.wait(), 30)
    answer = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    go.set()
    await world.started()
    assert world.turns[0]["prompt"].startswith("[Program wake")
    assert answer == app_bot_wake.QUEUED


@pytest.mark.asyncio
async def test_an_app_behind_a_notice_is_told_queued(world) -> None:
    await world.open()
    mate_thread_wakes._notices(world.state).add(world.key)
    answer = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    assert answer == app_bot_wake.QUEUED


@pytest.mark.asyncio
async def test_an_apps_refs_keep_their_place_when_a_turn_starts_during_the_check(
    world, monkeypatch
) -> None:
    """The app waited longer than the owner's program, and one more app lost its grant."""
    await world.open()
    loop, checks = asyncio.get_running_loop(), []

    def check(_slug: str, wakes: dict[str, list[str]]) -> dict[str, list[str]]:
        if not checks:
            asyncio.run_coroutine_threadsafe(_a_turn_starts(), loop).result(30)
        checks.append(sorted(wakes))
        return {app: refs for app, refs in wakes.items() if app == "chatter"}

    async def _a_turn_starts() -> None:
        world.busy()
        assert (await world.wake("o"))[1]["status"] == "queued"

    monkeypatch.setattr(app_bot_wake, "still_granted", check)
    _hold_app_refs(world, "p")
    _hold_app_refs(world, "q", app="revoked")
    await async_wait_until(lambda: len(checks) == 1 and world.slot.running)
    await async_wait_until(
        lambda: "revoked" not in mate_thread_wakes.app_wakes(world.state)[world.key]
    )
    world.end()
    await world.started()
    world.end()
    await world.started(2)
    first, second = (turn["prompt"] for turn in world.turns)
    assert first == app_bot_wake.wake_prompt({"chatter": ["p"]})
    assert second == owner_wake.wake_prompt(["o"])
