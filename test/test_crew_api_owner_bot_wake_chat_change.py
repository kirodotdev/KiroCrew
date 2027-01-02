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
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from crew_pause_store import isolate_pause_store
from member_memory_helpers import write_member_manifest
from slack_gateway_cron_exec_coverage_helpers import _cron_cb, _job, _make_orchestrator
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import BOT, _ends, _hold_app_refs, _key
from test_crew_pause import _req

from kiro_crew import bot_pause, crew_pause, member_goals, memory_stores
from kiro_crew.config.loader import _invalidate_config_cache, config_path
from kiro_crew.cron import CronService
from kiro_crew.dashboard import app_bot_wake, chat_handlers
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import goal_reminder, goal_setup, mate_thread_wakes, page_refresh
from kiro_crew.dashboard.handlers import crew_pause as pause_routes
from kiro_crew.dashboard.handlers import members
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


@pytest.mark.asyncio
async def test_with_the_live_session_ceiling_lifted_a_wake_opens_the_moved_chat_past_it(
    world, monkeypatch, runtime_fabric_on
) -> None:
    await world.open()
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    _move_store()
    assert (await world.wake())[0] == 202
    await world.started()
    assert _key() in world.state._slots and _key() != world.key


@pytest.mark.asyncio
async def test_a_store_that_moves_after_the_limit_check_opens_no_session_past_it(
    world, monkeypatch
) -> None:
    await world.open()
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    open_thread = members.open_member_thread

    async def _moved_first(*args: Any, **kwargs: Any) -> Any:
        _move_store()
        return await open_thread(*args, **kwargs)

    monkeypatch.setattr(members, "open_member_thread", _moved_first)
    status, body, _ = await world.wake()
    assert list(world.state._slots) == [world.key]
    assert (status, body["error"].get("code")) == (429, "concurrency_limit")
    # Nothing was left behind that would refuse the open once there is room.
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 2)
    assert (await world.wake("b"))[0] == 202


@pytest.mark.asyncio
async def test_the_owners_own_open_is_not_held_to_the_wakes_limit(world, monkeypatch) -> None:
    await world.open()
    monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 1)
    _move_store()
    # The dashboard and a channel open the chat without the wake's refusal.
    await world.open()
    assert set(world.state._slots) == {world.key, _key()} and world.key != _key()


@pytest.mark.asyncio
async def test_an_apps_wake_never_goes_to_the_chat_the_bot_left(world, monkeypatch) -> None:
    monkeypatch.setattr(app_bot_wake, "still_granted", lambda _slug, wakes: wakes)
    await world.open()
    _move_store()
    # Nobody opened the new chat yet: as for a Bot whose chat was never opened.
    answer = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    assert answer == app_bot_wake.NO_THREAD
    assert mate_thread_wakes.app_wakes(world.state) == {}
    await world.open()
    mate_thread_wakes._notice_checked(world.state).add(_key())
    answer = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    assert answer == app_bot_wake.STARTED
    await world.started()
    assert world.turns[0]["key"] == _key() != world.key


@pytest.mark.asyncio
async def test_an_apps_ref_that_waits_never_runs_in_the_chat_the_bot_left(
    world, monkeypatch
) -> None:
    monkeypatch.setattr(app_bot_wake, "still_granted", lambda _slug, wakes: wakes)
    await world.open()
    world.busy()
    answer = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    assert answer == app_bot_wake.QUEUED
    _move_store()
    world.end()
    await async_wait_until(lambda: not mate_thread_wakes.app_wakes(world.state).get(world.key))
    await async_wait_until(lambda: world.key not in mate_thread_wakes._tasks(world.state))
    assert world.turns == []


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


@pytest.fixture
def check_in(world, monkeypatch):
    """Fire one of the Bot's check-ins, as its schedule does."""
    member_goals.set_goal(BOT, BOT, "Keep docs current", by="user")
    member_goals.set_schedules(BOT, BOT, {"daily": True, "heartbeat": True})
    monkeypatch.setattr(goal_reminder, "RESUME_POLL_SECS", 0, raising=False)
    looks, read = [], member_goals.read_goals
    world.check_in_looks = looks

    def _read(*args: Any) -> Any:
        looks.append(args)
        return read(*args)

    monkeypatch.setattr(member_goals, "read_goals", _read)

    world.refreshes = []

    async def _refresh(_crons: Any, slug: str, _member: str) -> int:
        world.refreshes.append(slug)
        return 0

    monkeypatch.setattr(page_refresh, "run_page_refresh", _refresh)

    def _dispatch(_state: Any, slot: Any, _prompt: str, **_kw: Any) -> bool:
        world.turns.append({"key": slot.key, "prompt": "check-in", "actor": "gateway"})
        world.busy(slot)
        return True

    monkeypatch.setattr("kiro_crew.dashboard.mate_welcome.dispatch_hidden_turn", _dispatch)

    async def _fire(cadence: str, run: Any = None, **again: Any) -> Any:
        """The check-in's run, once it is over or waits (it looked a second time).
        *run* is the gateway's cron callback, when the check-in goes through it."""
        world.job = _job(managed_by=goal_reminder.managed_key(BOT, cadence))
        fired = asyncio.ensure_future(
            run(world.job) if run else goal_reminder.fire(world.state, world.job, **again)
        )
        await async_wait_until(lambda: fired.done() or len(looks) > 1)
        return fired

    return _fire


@pytest.mark.asyncio
@pytest.mark.parametrize("cadence", ["daily", "heartbeat"])
@pytest.mark.parametrize("fires", ["while-the-turn-ends", "once-it-ended"])
async def test_a_check_in_during_a_resume_runs_after_the_stopped_turn(
    world, monkeypatch, resume, check_in, cadence, fires
) -> None:
    go, loading = asyncio.Event(), asyncio.Event()

    async def _load(_slot: Any) -> None:
        loading.set()
        await go.wait()

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", _load)
    await world.open()
    world.busy()
    crew_pause.pause(world.key, [], [world.key])
    resuming = resume()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    if fires == "while-the-turn-ends":
        fired = await check_in(cadence)
    world.end("cancelled")
    await asyncio.wait_for(loading.wait(), 30)
    if fires == "once-it-ended":
        fired = await check_in(cadence)
    go.set()
    assert (await asyncio.wait_for(resuming, 30)).status == 200
    assert [turn["prompt"] for turn in world.turns] == ["continue"]
    world.end()
    assert await asyncio.wait_for(fired, 30) == "started"
    assert [turn["prompt"] for turn in world.turns] == ["continue", "check-in"]
    # The page's refresh scripts need no turn: they ran as the Heartbeat fired, once.
    assert world.refreshes == ([BOT] if cadence == "heartbeat" else [])


@pytest.mark.asyncio
async def test_a_check_in_as_a_resume_starts_is_not_read_as_paused(
    world, monkeypatch, resume, check_in
) -> None:
    lifted, lift = threading.Event(), crew_pause.resume

    def _slow_lift(root: str) -> Any:
        assert lifted.wait(30)
        return lift(root)

    monkeypatch.setattr(crew_pause, "resume", _slow_lift)
    await world.open()
    world.busy()
    crew_pause.pause(world.key, [], [world.key])
    resuming = resume()
    await async_wait_until(lambda: crew_pause.resume_running(world.key))
    fired = await check_in("heartbeat")
    lifted.set()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    world.end("cancelled")
    assert (await asyncio.wait_for(resuming, 30)).status == 200
    world.end()
    assert await asyncio.wait_for(fired, 30) == "started"
    assert [turn["prompt"] for turn in world.turns] == ["continue", "check-in"]


@pytest.mark.asyncio
async def test_a_resume_that_ends_during_the_page_refresh_still_holds_the_check_in(
    world, monkeypatch, resume, check_in
) -> None:
    refreshing, refreshed = asyncio.Event(), asyncio.Event()

    async def _refresh(*_args: Any) -> int:
        refreshing.set()
        await refreshed.wait()
        return 0

    monkeypatch.setattr(page_refresh, "run_page_refresh", _refresh)
    await world.open()
    world.busy()
    crew_pause.pause(world.key, [], [world.key])
    resuming = resume()
    await async_wait_until(lambda: crew_pause.record(world.key) is None)
    firing = asyncio.ensure_future(check_in("heartbeat"))
    await asyncio.wait_for(refreshing.wait(), 30)
    world.end("cancelled")
    assert (await asyncio.wait_for(resuming, 30)).status == 200
    refreshed.set()
    fired = await asyncio.wait_for(firing, 30)
    assert not fired.done()
    world.end()
    assert await asyncio.wait_for(fired, 30) == "started"
    assert [turn["prompt"] for turn in world.turns] == ["continue", "check-in"]


@pytest.mark.asyncio
async def test_a_check_in_that_starts_over_waits_though_the_resume_is_over(world, check_in) -> None:
    await world.open()
    world.busy()  # the turn that Resume continued
    ends = goal_reminder._monotonic() + goal_reminder.RESUME_WAIT_SECS
    fired = await check_in("daily", deadline=ends)  # flake-ok: the product's own 25 minutes
    assert not fired.done()
    world.end()
    assert await asyncio.wait_for(fired, 30) == "started"


@pytest.fixture
def waiting_check_in(world, resume, check_in):
    """A Heartbeat that waits for a Resume, which waits for the stopped turn to end."""

    async def _wait() -> tuple[Any, Any]:
        await world.open()
        world.busy()
        crew_pause.pause(world.key, [], [world.key])
        resuming = resume()
        await async_wait_until(lambda: crew_pause.record(world.key) is None)
        fired = await check_in("heartbeat")
        assert not fired.done()
        return resuming, fired

    return _wait


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["switched-off", "deleted", "gateway-stops", "paused-again"])
async def test_a_waiting_check_in_ends_without_running(
    world, monkeypatch, waiting_check_in, change
) -> None:
    resuming, fired = await waiting_check_in()
    if change == "paused-again":
        # Pause waits for the Resume to end, so the turn it continued runs by then.
        world.end("cancelled")
        assert (await asyncio.wait_for(resuming, 30)).status == 200
        crew_pause.pause(world.key, [], [world.key])
        expected = bot_pause.PAUSED_SKIP
    elif change == "switched-off":
        member_goals.set_schedules(BOT, BOT, {"heartbeat": False})
        expected = "skipped: switch off or no goal"
    elif change == "deleted":
        monkeypatch.setattr(goal_reminder.members_mod, "read_dm_binding", lambda _slug: None)
        expected = "skipped: no Bot thread"
    else:
        monkeypatch.setattr(goal_reminder, "gateway_stopping", lambda: True)
        expected = goal_reminder.STOPPING_SKIP
    # The stopped turn, or the one Resume continued, still runs: the wait ends before it does.
    assert await asyncio.wait_for(fired, 30) == expected
    if change != "paused-again":
        assert not resuming.done()
        world.end("cancelled")
        assert (await asyncio.wait_for(resuming, 30)).status == 200
    assert [turn["prompt"] for turn in world.turns] == ["continue"]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_began", ["before-it-fired", "during-its-reads"])
async def test_a_cron_ceiling_tightened_during_the_wait_stops_the_check_in(
    world, monkeypatch, check_in, resume_began
) -> None:
    """Through the gateway's cron callback, whose gate allowed it as it fired."""
    await world.open()
    resuming: set[str] = set()
    monkeypatch.setattr(crew_pause, "_resuming_roots", resuming)
    begins = [world.key]
    if resume_began == "before-it-fired":
        resuming.add(begins.pop())

    def _language(*_args: Any) -> str:
        if begins:
            resuming.add(begins.pop())  # the last read before the turn would start
        return ""

    monkeypatch.setattr("kiro_crew.dashboard.mate_welcome.hidden_turn_language", _language)
    gate, sel, orch = SimpleNamespace(reason="", asked=0), MagicMock(), _make_orchestrator()

    def _vet(_job: Any) -> str:
        gate.asked += 1
        return gate.reason

    monkeypatch.setattr(orch, "dashboard_state", world.state)
    monkeypatch.setattr(orch, "_alert_cron_failure", AsyncMock())
    loads: list[str] = []
    load = goal_reminder._load_thread

    async def _load(state: Any, key: str) -> str:
        loads.append(key)
        return await load(state, key)

    monkeypatch.setattr(goal_reminder, "_load_thread", _load)
    async with _cron_cb(orch, gate_reason=_vet, sel_obj=sel) as callback:
        fired = await check_in("heartbeat", run=callback)
        # Its fourth look is a wait's own in both cases, also after the start over.
        await async_wait_until(lambda: fired.done() or len(world.check_in_looks) > 3)
        assert not fired.done() and gate.asked == 1
        loaded = list(loads)
        gate.reason = "capabilities.cron off"
        resuming.clear()
        assert await asyncio.wait_for(fired, 30) is None
    assert world.turns == [] and gate.asked == 2 and loads == [*loaded, world.key]
    job = world.job
    assert (job.last_status, job.last_error) == ("error", "capabilities.cron off")
    assert job.fire_time_denied and not job.result_produced and job.consecutive_failures == 0
    (row,) = [call.kwargs for call in sel.log_tool_invocation.call_args_list]
    assert (row["tool_name"], row["outcome"]) == ("cron_goal_checkin", "denied")
    orch._alert_cron_failure.assert_awaited_once_with(job, "capabilities.cron off", denied=True)


@pytest.fixture
def during_the_language_read(monkeypatch):
    """Run a change once, inside the language read of the next turn."""

    def _arrange(change: Any) -> None:
        changes = [change]

        def _language(*_args: Any) -> str:
            if changes:
                changes.pop()()
            return ""

        monkeypatch.setattr("kiro_crew.dashboard.mate_welcome.hidden_turn_language", _language)

    return _arrange


@pytest.mark.asyncio
async def test_a_cron_permission_taken_away_after_the_wait_stops_the_check_in(
    world, monkeypatch, check_in, during_the_language_read
) -> None:
    await world.open()
    resuming, denied = {world.key}, []
    monkeypatch.setattr(crew_pause, "_resuming_roots", resuming)
    during_the_language_read(lambda: denied.append("capabilities.cron off"))

    async def _stops(_job: Any) -> bool:
        return bool(denied)

    fired = await check_in("daily", stops=_stops)
    assert not fired.done()
    resuming.clear()
    assert await asyncio.wait_for(fired, 30) == ""
    assert denied and world.turns == []


@pytest.mark.asyncio
async def test_a_check_in_switched_off_while_its_cron_permission_is_asked_does_not_run(
    world, monkeypatch, check_in
) -> None:
    await world.open()
    resuming, asked, answer = {world.key}, asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(crew_pause, "_resuming_roots", resuming)

    async def _stops(_job: Any) -> bool:
        asked.set()
        await answer.wait()
        return False

    fired = await check_in("heartbeat", stops=_stops)
    resuming.clear()
    await asyncio.wait_for(asked.wait(), 30)
    member_goals.set_schedules(BOT, BOT, {"heartbeat": False})
    answer.set()
    assert await asyncio.wait_for(fired, 30) == "skipped: switch off or no goal"
    assert world.turns == []


@pytest.mark.asyncio
async def test_a_check_in_that_starts_over_asks_for_its_cron_permission(world, check_in) -> None:
    """The Resume it started over for is over, so this pass itself does not wait."""
    await world.open()

    async def _stops(_job: Any) -> bool:
        return True

    ends = goal_reminder._monotonic() + goal_reminder.RESUME_WAIT_SECS
    fired = await check_in("daily", deadline=ends, stops=_stops)  # flake-ok: the product's own
    assert await asyncio.wait_for(fired, 30) == ""
    assert world.turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["switched-off", "monitor-loop"])
async def test_what_changes_during_a_check_ins_last_reads_stops_it(
    world, monkeypatch, check_in, during_the_language_read, change
) -> None:
    await world.open()
    driven: list[str] = []
    monkeypatch.setattr(goal_reminder, "_monitor_loop_drives", lambda key: key in driven)
    if change == "switched-off":
        during_the_language_read(lambda: member_goals.set_schedules(BOT, BOT, {"heartbeat": False}))
        expected = "skipped: switch off or no goal"
    else:
        during_the_language_read(lambda: driven.append(world.key))
        expected = goal_reminder.LOOP_SKIP
    fired = await check_in("heartbeat")
    assert await asyncio.wait_for(fired, 30) == expected
    assert world.turns == []


@pytest.mark.asyncio
async def test_a_pause_and_its_resume_during_the_last_reads_do_not_skip_the_check_in(
    world, monkeypatch, resume, check_in, during_the_language_read
) -> None:
    """The Resume runs and has not lifted the pause record yet."""
    await world.open()
    resuming: set[str] = set()
    monkeypatch.setattr(crew_pause, "_resuming_roots", resuming)

    def _pause_and_resume() -> None:
        resuming.add(world.key)
        crew_pause.pause(world.key, [], [])

    during_the_language_read(_pause_and_resume)
    fired = await check_in("daily")
    # Its fourth look is a wait's own: two in the first pass, one as it starts over.
    await async_wait_until(lambda: fired.done() or len(world.check_in_looks) > 3)
    assert not fired.done() and crew_pause.holds_slot(world.slot) and world.turns == []
    crew_pause.resume(world.key)
    resuming.clear()
    assert await asyncio.wait_for(fired, 30) == "started"
    assert [turn["prompt"] for turn in world.turns] == ["check-in"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cadence, during",
    [
        ("heartbeat", "_load_thread"),
        ("heartbeat", "stale_line_for"),
        ("daily", "stale_line_for"),
        ("weekly", "finished_tasks"),
    ],
)
async def test_a_resume_that_begins_during_a_check_ins_reads_goes_first(
    world, monkeypatch, resume, check_in, cadence, during
) -> None:
    """Pause and Resume land in one read, and the turn they stopped still runs after it."""
    await world.open()
    member_goals.set_schedules(BOT, BOT, {cadence: True})
    loop, read, resuming = asyncio.get_running_loop(), getattr(goal_reminder, during), []

    async def _pause_and_resume() -> None:
        if not resuming:
            world.busy()
            crew_pause.pause(world.key, [], [world.key])
            resuming.append(resume())
            await async_wait_until(lambda: crew_pause.record(world.key) is None)

    async def _load(*args: Any) -> str:
        await _pause_and_resume()
        return await read(*args)

    def _read(*args: Any) -> Any:
        asyncio.run_coroutine_threadsafe(_pause_and_resume(), loop).result(30)
        return read(*args)

    monkeypatch.setattr(goal_reminder, during, _load if during == "_load_thread" else _read)
    fired = await check_in(cadence)
    # Its fourth look is a wait's own, whichever read the Resume began in.
    await async_wait_until(lambda: fired.done() or len(world.check_in_looks) > 3)
    assert not fired.done() and world.turns == []
    world.end("cancelled")
    assert (await asyncio.wait_for(resuming[0], 30)).status == 200
    assert not fired.done()
    world.end()
    assert await asyncio.wait_for(fired, 30) == "started"
    assert [turn["prompt"] for turn in world.turns] == ["continue", "check-in"]
    assert world.refreshes == ([BOT] if cadence == "heartbeat" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["approval-mode", "bot"])
async def test_a_wake_whose_bot_changes_during_the_language_read_starts_nothing(
    world, during_the_language_read, gone
) -> None:
    """The language is read for the owner's answer to a card, which then is not owed."""
    await world.open()
    actions = mate_thread_wakes._user_actions(world.state)
    actions[world.key] = ["answered"]

    def _change() -> None:
        wake_tests._edit_config(
            lambda agents: (
                agents.pop(BOT) if gone == "bot" else agents[BOT].update(approval_mode="")
            )
        )
        actions.pop(world.key)

    during_the_language_read(_change)
    assert (await world.wake())[0] == 202
    await world.over()
    assert actions == {} and world.turns == [] and _ends() == [("a", "cancelled")]


@pytest.mark.asyncio
async def test_an_answer_that_arrives_while_the_wake_is_checked_gets_the_language(
    world, monkeypatch
) -> None:
    await world.open()
    settle, reads = owner_wake.settle, []

    async def _answered_meanwhile(state: Any, key: str) -> set[str]:
        found = await settle(state, key)
        if not reads and not world.turns:
            mate_thread_wakes._user_actions(state).setdefault(key, ["answered"])
        return found

    monkeypatch.setattr(owner_wake, "settle", _answered_meanwhile)
    monkeypatch.setattr(
        "kiro_crew.dashboard.mate_welcome.hidden_turn_language",
        lambda *_args: reads.append(len(world.turns)) or "",
    )
    assert (await world.wake())[0] == 202
    await world.started()
    assert reads == [0] and "answered" in world.turns[0]["prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_ends", [True, False])
async def test_a_check_in_that_waited_too_long_is_recorded_as_busy(
    world, monkeypatch, waiting_check_in, resume_ends
) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(goal_reminder, "_monotonic", lambda: clock.now)
    resuming, fired = await waiting_check_in()
    if resume_ends:
        world.end("cancelled")
        assert (await asyncio.wait_for(resuming, 30)).status == 200
    assert not fired.done()
    clock.now = goal_reminder.RESUME_WAIT_SECS
    assert await asyncio.wait_for(fired, 30) == "skipped: the Bot is busy"
    if not resume_ends:
        world.end("cancelled")
        await asyncio.wait_for(resuming, 30)
    assert [turn["prompt"] for turn in world.turns] == ["continue"]


@pytest.mark.asyncio
async def test_a_waiting_check_in_holds_up_no_other_schedule(tmp_path, waiting_check_in) -> None:
    resuming, fired = await waiting_check_in()
    other = asyncio.Event()

    async def _on_job(job: Any) -> None:
        if job.name == "check-in":
            await fired
        else:
            other.set()

    crons = CronService(base_dir=tmp_path / "crons", on_job=_on_job)
    waiting = crons.add_job("check-in", "m", every_secs=3600)
    second = crons.add_job("other", "m", every_secs=3600)
    first_run = asyncio.ensure_future(crons.run_job(waiting.id))
    await async_wait_until(lambda: crons.is_running(waiting.id))
    await asyncio.wait_for(crons.run_job(second.id), 30)
    assert other.is_set() and crons.is_running(waiting.id) and not fired.done()
    fired.cancel()
    resuming.cancel()
    first_run.cancel()
    await asyncio.wait([fired, resuming, first_run], timeout=30)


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


@pytest.mark.asyncio
async def test_a_ref_that_misses_the_turn_about_to_start_is_told_queued(world, monkeypatch) -> None:
    await world.open()
    loop, late = asyncio.get_running_loop(), []

    def check(_slug: str, wakes: dict[str, list[str]]) -> dict[str, list[str]]:
        if not late:
            wake = app_bot_wake.request_wake(world.state, "other", BOT, "q")
            late.append(asyncio.run_coroutine_threadsafe(wake, loop).result(30))
        return wakes

    monkeypatch.setattr(app_bot_wake, "still_granted", check)
    first = await app_bot_wake.request_wake(world.state, "chatter", BOT, "p")
    await world.started()
    assert world.turns[0]["prompt"] == app_bot_wake.wake_prompt({"chatter": ["p"]})
    assert (first, late) == (app_bot_wake.STARTED, [app_bot_wake.QUEUED])
    world.end()
    await world.started(2)
    assert world.turns[1]["prompt"] == app_bot_wake.wake_prompt({"other": ["q"]})
