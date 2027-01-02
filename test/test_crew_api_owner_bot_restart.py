"""``POST /v1/crew/owner/bots/{slug}/restart``: Stop, then Reload session, on a Bot's chat.

The dashboard's own Stop and Reload are faked here; what is pinned is the order, the
queue hold around them, the answers, and that the hold always ends and the queue goes on.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_subagent_spawn_approval_parked as parked_approval
from aiohttp import web
from chat_test_helpers import _make_state
from guide_route_helpers import run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug

from kiro_crew import crew_pause
from kiro_crew import members as members_mod
from kiro_crew import session_lifecycle
from kiro_crew.agent_sdk import background_tasks as jobs
from kiro_crew.dashboard import (
    background_tasks,
    bot_restart_hold,
    chat_handlers,
)
from kiro_crew.dashboard import crew_api_owner_bot_restart as restart
from kiro_crew.dashboard import (
    mate_thread_wakes,
)
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard import (
    stop_report_hold,
    terminal_run_wake,
    turn_dispatch,
)
from kiro_crew.dashboard.handlers import crew_pause as crew_pause_handlers
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until, await_until

PATH = "/v1/crew/owner/bots/{slug}/restart"
#: The real one: the fixture fakes the name the route calls.
turn_stop_for_person = chat_handlers.stop_slot_turn_for_person
KEY = members_mod.DM_SLOT_KEY_PREFIX + "scout"


class _Turn:
    def __init__(self) -> None:
        self.ended = False

    def done(self) -> bool:
        return self.ended


@pytest.fixture
def chat(monkeypatch) -> SimpleNamespace:
    slot = _ChatSlot(KEY)
    slot.mode, slot.agent = members_mod.DM_SLOT_MODE, ORDINARY
    state = SimpleNamespace(
        owner_id="",
        _slots={KEY: slot},
        _background_tasks=set(),
        slot_exists=lambda _key: False,
        sessions=SimpleNamespace(get_provider=lambda _key: None),
        subagents=None,
    )
    steps: list[str] = []
    drained: list[int] = []
    flags = SimpleNamespace(compacting=False)

    async def stop(_state, the_slot, **kwargs):
        assert kwargs.get("escalate") is False, "a repeat must not drop the queue"
        steps.append(f"stop held={bot_restart_hold.holds(the_slot)} via={kwargs.get('source')}")
        the_slot.task.ended = True
        the_slot.task = None
        return {"ok": True}

    async def reload(_state, the_slot):
        steps.append(f"reload held={bot_restart_hold.holds(the_slot)}")
        return web.json_response({"ok": True})

    async def drain(_state, the_slot, **_kwargs):
        drained.append(len(the_slot._queue))
        return "drained"

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    monkeypatch.setattr(restart, "_reload", reload)
    monkeypatch.setattr(crew_pause_handlers, "drain_held_queue", drain)
    monkeypatch.setattr(session_lifecycle, "compaction_in_flight", lambda *_a: flags.compacting)
    return SimpleNamespace(slot=slot, state=state, steps=steps, drained=drained, flags=flags)


class _SubAgents:
    """The manager's side of a Bot's sub-agents: one runs, one waits for its start approval."""

    def __init__(self, steps: list[str], *, fails: bool = False) -> None:
        self.steps, self.fails = steps, fails
        self.rows = [{"id": "runs"}, {"id": "parked"}]

    async def cancel_for_parent(self, session: str) -> tuple[int, int]:
        self.steps.append("stop all")
        if self.fails:
            raise RuntimeError("no store")
        self.rows = [row for row in self.rows if row["id"] == "parked"]
        return (1, 0)

    def running_agents_for(self, session: str) -> list[dict[str, Any]]:
        return list(self.rows)

    async def cancel(self, agent_id: str) -> bool:
        self.steps.append(f"stop {agent_id}")
        self.rows = [row for row in self.rows if row["id"] != agent_id]
        return True


def _run(slot: _ChatSlot) -> None:
    slot.task = _Turn()  # type: ignore[assignment]


def _body(response: web.StreamResponse) -> tuple[int, dict[str, Any]]:
    assert isinstance(response, web.Response)
    return response.status, json.loads(response.text or "{}")


def _assert_untouched(answer: tuple[int, dict[str, Any]], code: str) -> None:
    """A 409 before anything was done says so with both fields."""
    status, body = answer
    error = body["error"]
    assert (status, error["code"], error["stopped"], error["replaced"]) == (409, code, False, False)


async def _restarted(chat) -> tuple[int, dict[str, Any]]:
    answer = _body(await restart._restarted(chat.state, chat.slot, ORDINARY, "rid"))
    await asyncio.gather(*list(chat.state._background_tasks))
    return answer


@pytest.mark.asyncio
async def test_a_running_turn_is_stopped_then_the_engine_replaced(chat) -> None:
    _run(chat.slot)
    chat.slot._queue.append({"id": "q1", "text": "next"})
    status, body = await _restarted(chat)
    assert status == 200
    assert body == {
        "object": "bot.restart",
        "bot": ORDINARY,
        "stopped": True,
        "replaced": True,
        "queued": 1,
    }
    assert chat.steps == ["stop held=True via=crew_api", "reload held=True"]
    assert not bot_restart_hold.holds(chat.slot)
    assert chat.drained == [1], "the held queue runs once, after the restart"


@pytest.mark.asyncio
async def test_an_idle_chat_is_only_reloaded(chat) -> None:
    status, body = await _restarted(chat)
    assert (status, body["stopped"], body["replaced"]) == (200, False, True)
    assert chat.steps == ["reload held=True"]


@pytest.mark.asyncio
async def test_a_message_sent_during_the_restart_queues_and_runs_after(chat, monkeypatch) -> None:
    async def reload(_state, the_slot):
        the_slot._queue.append({"id": "late", "text": "sent meanwhile"})
        return web.json_response({"ok": True})

    monkeypatch.setattr(restart, "_reload", reload)
    _run(chat.slot)
    status, _body_ = await _restarted(chat)
    assert status == 200
    assert chat.drained == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("was_running", [True, False])
async def test_sub_agents_are_stopped_not_a_reason_to_refuse(chat, was_running) -> None:
    chat.state.subagents = _SubAgents(chat.steps)
    if was_running:
        _run(chat.slot)
    status, body = await _restarted(chat)
    assert (status, body["stopped"], body["replaced"]) == (200, was_running, True)
    stop = ["stop held=True via=crew_api"] if was_running else []
    assert chat.steps == [*stop, "stop all", "stop parked", "reload held=True"]
    assert chat.state.subagents.rows == []


@pytest.mark.asyncio
async def test_a_sub_agent_that_cannot_be_stopped_does_not_refuse_it(chat) -> None:
    chat.state.subagents = _SubAgents(chat.steps, fails=True)
    status, _body_ = await _restarted(chat)
    assert status == 200
    assert chat.steps == ["stop all", "reload held=True"]


@pytest.mark.asyncio
async def test_a_sub_agent_that_is_slow_to_stop_does_not_hold_it_back(chat, monkeypatch) -> None:
    let_go = asyncio.Event()
    chat.state.subagents = _SubAgents(chat.steps)
    monkeypatch.setattr(chat.state.subagents, "cancel_for_parent", lambda _s: let_go.wait())

    async def waited_enough(_task) -> None:
        return None

    monkeypatch.setattr(restart, "_wait_for", waited_enough)
    status, _body_ = _body(await restart._restarted(chat.state, chat.slot, ORDINARY, "rid"))
    assert status == 200
    chat.state.subagents.rows.append({"id": "started by the next turn"})
    let_go.set()
    await asyncio.gather(*list(chat.state._background_tasks))
    left = [row["id"] for row in chat.state.subagents.rows]
    assert "parked" not in left, "its stop goes on after the answer"
    assert "started by the next turn" in left, "a run started after the restart goes on"


@pytest.mark.asyncio
async def test_a_run_parked_at_its_start_approval_ends(healthy_host_memory) -> None:
    async with parked_approval._parked(parent=KEY) as (manager, info, _approval):
        state = SimpleNamespace(subagents=manager, _background_tasks=set())
        await restart._stop_sub_agents(state, KEY)
        assert info.done and manager.running_agents_for(KEY) == []


@pytest.mark.asyncio
async def test_a_sub_agent_still_attached_does_not_refuse_the_reload(tmp_path, monkeypatch) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1", mode=members_mod.DM_SLOT_MODE)
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=False)
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.sessions.reset = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", MagicMock(return_value=None))
    state.subagents = MagicMock()
    state.subagents.running_agents_for = MagicMock(return_value=[{"id": "slow", "stalled": False}])
    attached = await chat_handlers._subagents_attached_response(
        state, slot, "dashboard:chat-1", "reload"
    )
    assert attached is not None, "the dashboard's own Reload would refuse here"
    assert (await restart._reload(state, slot)).status == 200
    state.sessions.reset.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [True, False])
async def test_a_job_of_the_old_engine_is_not_left_running(chat, monkeypatch, replaced) -> None:
    store = jobs.BackgroundTaskStore()
    monkeypatch.setattr(jobs, "STORE", store)
    monkeypatch.setattr(background_tasks, "slot_session", lambda _state, _key: "engine-session")
    store.upsert("engine-session", jobs.BACKEND_KAS, "job", status=jobs.STATUS_RUNNING)
    told: list[tuple[Any, ...]] = []
    monkeypatch.setattr(background_tasks, "_notice", lambda *args: told.append(args[1:]))
    if not replaced:

        async def refused(_state, _slot):
            return web.json_response({"code": "turn_in_flight"}, status=409)

        monkeypatch.setattr(restart, "_reload", refused)
    await _restarted(chat)
    task = store.get("engine-session", "job")
    assert task is not None and task.live is not replaced
    if replaced:
        assert task.status == jobs.STATUS_OUTCOME_UNKNOWN
        text = background_tasks._EXIT_NOTICE.format(count=1)
        assert told == [(KEY, text, background_tasks._STOP_ROW)], "told as an engine's exit is"
    else:
        assert told == []


@pytest.mark.asyncio
async def test_a_job_the_new_engine_started_is_not_ended(chat, monkeypatch) -> None:
    """The next turn's job has the same engine session id as the old engine's jobs."""
    store = jobs.BackgroundTaskStore()
    monkeypatch.setattr(jobs, "STORE", store)
    monkeypatch.setattr(background_tasks, "slot_session", lambda _state, _key: "engine-session")
    monkeypatch.setattr(background_tasks, "_notice", lambda *_args: None)
    store.upsert("engine-session", jobs.BACKEND_KAS, "old", status=jobs.STATUS_RUNNING)

    async def reload(_state, _slot):
        store.upsert("engine-session", jobs.BACKEND_KAS, "new", status=jobs.STATUS_RUNNING)
        return web.json_response({"ok": True})

    monkeypatch.setattr(restart, "_reload", reload)
    assert (await _restarted(chat))[0] == 200
    old, new = store.get("engine-session", "old"), store.get("engine-session", "new")
    assert old is not None and new is not None
    assert (old.live, new.live) == (False, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("was_running", [True, False])
@pytest.mark.parametrize("chat_is", ["linked", "another-bots", "not-a-bots", "replaced"])
async def test_a_chat_that_is_not_the_bots_own_is_not_touched(chat, chat_is, was_running) -> None:
    """Its session is someone else's: no turn, sub-agent or engine of it ends."""
    slot = chat.slot
    chat.state.subagents = _SubAgents(chat.steps)
    if was_running:
        _run(slot)
    if chat_is == "linked":
        slot.linked_session_key = "slack:1.2"
    elif chat_is == "another-bots":
        slot.agent = "someone-else"
    elif chat_is == "not-a-bots":
        slot.mode = ""
    else:
        chat.state._slots[KEY] = _ChatSlot(KEY)
    _assert_untouched(await _restarted(chat), "bot_state_unknown")
    assert chat.steps == [] and slot.turn_running is was_running
    assert not bot_restart_hold.holds(slot)


@pytest.mark.asyncio
async def test_a_chat_linked_while_it_restarts_is_not_reloaded(tmp_path, monkeypatch) -> None:
    state, slot = _reloadable(tmp_path)

    async def linked(_state, _session) -> None:
        slot.linked_session_key = "slack:1.2"

    monkeypatch.setattr(restart, "_stop_sub_agents", linked)
    status, body = _body(await restart._restarted(state, slot, ORDINARY, "rid"))
    assert (status, body["error"]["replaced"]) == (404, False)
    state.sessions.reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_wait_reads_the_config_off_the_loop(monkeypatch) -> None:
    read_on: list[bool] = []

    def budget() -> float:
        read_on.append(threading.current_thread() is threading.main_thread())
        return 10.0

    monkeypatch.setattr(  # flake-ok: a stand-in reader, not a duration
        turn_dispatch, "native_cancel_ack_timeout_secs", budget
    )
    await restart._wait_for(asyncio.ensure_future(asyncio.sleep(0)))
    assert read_on == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier_stop", [False, True])
async def test_the_reports_that_go_back_in_the_queue_are_counted(
    chat, monkeypatch, earlier_stop
) -> None:
    """A stopped sub-agent reports while the Stop holds reports; an owner's earlier Stop keeps it."""
    slot = chat.slot
    chat.state.push_slots_update = lambda: None
    if earlier_stop:
        stop_report_hold.hold(chat.state, slot)

    async def stopped(_state, the_slot, **_kwargs):
        the_slot.task.ended, the_slot.task = True, None
        return {"ok": True}

    async def report(_state, _session) -> None:
        slot._held_reports.append({"id": "report"})

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", turn_stop_for_person)
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stopped)
    monkeypatch.setattr(restart, "_stop_sub_agents", report)
    slot._queue.append({"id": "q1", "text": "next"})
    _run(slot)
    _status, body = await _restarted(chat)
    assert body["queued"] == (1 if earlier_stop else 2)
    assert chat.drained == [body["queued"]], "the count is what the queue then holds"


@pytest.mark.asyncio
async def test_a_compacting_idle_chat_is_told_as_compacting(chat) -> None:
    chat.flags.compacting = True
    status, body = await _restarted(chat)
    assert (status, body["error"]["code"], body["error"]["stopped"]) == (409, "compacting", False)
    assert chat.steps == []


@pytest.mark.asyncio
async def test_a_turn_that_does_not_end_is_told_as_not_stopped(chat, monkeypatch) -> None:
    async def stop(_state, _slot, **_kwargs):
        return {"ok": True}

    async def no_wait(_task, _limit=None) -> None:
        return None

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    monkeypatch.setattr(restart, "_wait_for", no_wait)
    _run(chat.slot)
    status, body = await _restarted(chat)
    assert (status, body["error"]["code"]) == (409, "turn_not_stopped")
    assert (body["error"]["stopped"], body["error"]["replaced"]) == (False, False)
    assert chat.steps == [], "no Reload"


@pytest.mark.asyncio
async def test_a_new_turn_after_the_stop_is_told_as_started(chat, monkeypatch) -> None:
    async def stop(_state, the_slot, **_kwargs):
        the_slot.task.ended = True
        the_slot.task = _Turn()
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    _run(chat.slot)
    status, body = await _restarted(chat)
    assert (status, body["error"]["code"]) == (409, "turn_started")
    assert (body["error"]["stopped"], body["error"]["replaced"]) == (True, False)
    assert chat.steps == [], "no Reload"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer, code",
    [
        ({"ok": True, "info": "compacting", "compacting": True}, "compacting"),
        ({"ok": False, "code": "cron_pause_not_saved"}, "stop_refused"),
        ({"ok": False, "code": "owner_only"}, "stop_refused"),
    ],
)
async def test_a_stop_that_does_not_take_reloads_nothing(chat, monkeypatch, answer, code) -> None:
    async def stop(_state, _slot, **_kwargs):
        return answer

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    _run(chat.slot)
    status, body = await _restarted(chat)
    assert (status, body["error"]["code"], body["error"]["stopped"]) == (409, code, False)
    if code == "stop_refused":
        assert body["error"]["stop_code"] == answer["code"]
    assert chat.steps == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal, during, code",
    [
        ({"code": "turn_in_flight"}, "nothing", "engine_busy"),
        ({"code": "turn_in_flight"}, "turn", "turn_started"),
        ({"code": "turn_in_flight"}, "admission", "turn_started"),
        ({"code": "turn_in_flight"}, "compaction", "compacting"),
    ],
)
@pytest.mark.parametrize("was_running", [True, False])
async def test_a_reload_that_refuses_says_the_turn_stopped_and_the_engine_stayed(
    chat, monkeypatch, refusal, during, code, was_running
) -> None:
    async def reload(_state, the_slot):
        if during == "turn":
            the_slot.task = _Turn()
        if during == "admission":
            the_slot._turn_admission_reserved = True
        if during == "compaction":
            chat.flags.compacting = True
        return web.json_response(refusal, status=409)

    monkeypatch.setattr(restart, "_reload", reload)
    if was_running:
        _run(chat.slot)
    chat.slot._queue.append({"id": "q1", "text": "next"})
    status, body = await _restarted(chat)
    assert status == 409
    assert body["error"]["code"] == code
    assert (body["error"]["stopped"], body["error"]["replaced"]) == (was_running, False)
    assert not bot_restart_hold.holds(chat.slot) and chat.drained == [1]


@pytest.mark.asyncio
async def test_a_reload_that_fails_still_lets_the_queue_go(chat, monkeypatch) -> None:
    async def reload(_state, _slot):
        return web.json_response({"error": "boom", "code": "start_failed"}, status=500)

    monkeypatch.setattr(restart, "_reload", reload)
    chat.slot._queue.append({"id": "q1", "text": "next"})
    status, body = await _restarted(chat)
    assert (status, body["error"]["code"], body["error"]["replaced"]) == (
        500,
        "restart_failed",
        False,
    )
    assert not bot_restart_hold.holds(chat.slot) and chat.drained == [1]


def _starts(monkeypatch, end) -> None:
    """The Reload's engine start, as ``schedule_eager_spawn`` runs one: *end* is its outcome."""

    def schedule(_state, slot, *, on_ended, **_kwargs):
        assert slot._eager_spawn_failures == 0, "the owner asked for this start"

        async def start() -> None:
            on_ended(await end())

        slot._eager_spawn_task = asyncio.get_running_loop().create_task(start())
        return slot._eager_spawn_task

    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", schedule)


def _reloadable(tmp_path, key: str = "chat-1", **kwargs: Any) -> tuple[Any, _ChatSlot]:
    state = _make_state(tmp_path)
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=False)
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.sessions.reset = AsyncMock(return_value=True)
    kwargs.setdefault("mode", members_mod.DM_SLOT_MODE)
    slot = state.get_or_create_slot(key, **kwargs)
    slot.agent = ORDINARY
    return state, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, RuntimeError("no engine")])
async def test_the_answer_waits_for_the_new_engine(tmp_path, monkeypatch, failure) -> None:
    state, slot = _reloadable(tmp_path)
    slot._eager_spawn_failures = 3
    up = asyncio.Event()

    async def end():
        await up.wait()
        return failure

    _starts(monkeypatch, end)
    answer = asyncio.ensure_future(restart._restarted(state, slot, ORDINARY, "rid"))
    await async_wait_until(lambda: slot._eager_spawn_task is not None)
    assert not answer.done(), "the engine has not started yet"
    up.set()
    status, body = _body(await await_until(answer))
    if failure is None:
        assert (status, body["replaced"]) == (200, True)
    else:
        assert (status, body["error"]["code"], body["error"]["replaced"]) == (
            500,
            "restart_failed",
            False,
        )
        assert "the new one could not start" in body["error"]["message"]


@pytest.mark.asyncio
async def test_a_slow_start_goes_on_after_the_answer(tmp_path, monkeypatch) -> None:
    state, slot = _reloadable(tmp_path)
    up = asyncio.Event()

    async def end():
        await up.wait()

    _starts(monkeypatch, end)
    monkeypatch.setattr(restart, "START_WAIT_SECS", 0)
    assert (await restart._reload(state, slot)).status == 200
    start = slot._eager_spawn_task
    assert start is not None and not start.done()
    up.set()
    await await_until(start)


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["replaced", "refused", "cancelled"])
@pytest.mark.parametrize("earlier_stop", [False, True])
async def test_what_the_stop_held_goes_on_after_the_restart(
    chat, monkeypatch, ends, earlier_stop
) -> None:
    """Its own holds end with it; one the owner's earlier Stop left stays."""
    slot, order = chat.slot, []
    run = terminal_run_wake.Run(slot, terminal_run_wake.session_of(slot), int)
    run.send()
    chat.state._terminal_sessions = {"t": SimpleNamespace(run=run)}
    chat.state.push_slots_update = lambda: None
    slot._held_reports = []
    if earlier_stop:
        mate_thread_wakes.hold_after_stop(chat.state, slot)
        stop_report_hold.hold(chat.state, slot)
        run.stopped = True

    async def stopped(_state, the_slot, **_kwargs):
        the_slot.task.ended, the_slot.task = True, None
        return {"ok": True}

    async def reload(_state, _slot):
        assert mate_thread_wakes.stop_held(chat.state, KEY), "no wake starts a turn here"
        slot._held_reports.append({"id": "report"})
        if ends == "cancelled":
            raise asyncio.CancelledError
        return web.json_response({"code": "x"}, status=200 if ends == "replaced" else 409)

    async def drain(_state, the_slot, **_kwargs):
        order.append([item["id"] for item in the_slot._queue])

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", turn_stop_for_person)
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stopped)
    monkeypatch.setattr(restart, "_reload", reload)
    monkeypatch.setattr(crew_pause_handlers, "drain_held_queue", drain)
    monkeypatch.setattr(
        mate_thread_wakes, "schedule_flush", lambda _state, key: order.append(f"wakes {key}")
    )
    _run(slot)
    try:
        await _restarted(chat)
    except asyncio.CancelledError:
        assert ends == "cancelled"
        await asyncio.gather(*list(chat.state._background_tasks))
    assert mate_thread_wakes.stop_held(chat.state, KEY) is earlier_stop
    assert stop_report_hold.holds(slot) is earlier_stop
    assert run.stopped is earlier_stop
    assert order == ([] if earlier_stop else [["report"], f"wakes {KEY}"])


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", [None, "with no turn", "on a new turn"])
async def test_a_stop_pressed_while_the_new_engine_starts_stays(
    tmp_path, monkeypatch, pressed
) -> None:
    """The restart lifts what its own Stop held, never what a later press of the owner holds."""
    state, slot = _reloadable(tmp_path, KEY)
    run = terminal_run_wake.Run(slot, terminal_run_wake.session_of(slot), int)
    run.send()
    state._terminal_sessions = {"t": SimpleNamespace(run=run)}
    up, flushed = asyncio.Event(), []

    async def end():
        await up.wait()

    async def stopped(_state, the_slot, **_kwargs):
        if the_slot.task is not None:
            the_slot.task.ended, the_slot.task = True, None
        return {"ok": True}

    _starts(monkeypatch, end)
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stopped)
    monkeypatch.setattr(mate_thread_wakes, "schedule_flush", lambda _s, key: flushed.append(key))
    _run(slot)
    answer = asyncio.ensure_future(restart._restarted(state, slot, ORDINARY, "rid"))
    await async_wait_until(lambda: slot._eager_spawn_task is not None)
    if pressed == "on a new turn":
        # What the start of a person's turn does to the holds (``turn_dispatch_gates``).
        mate_thread_wakes.release_stop_hold(state, KEY)
        stop_report_hold.release(state, slot)
        terminal_run_wake.release(state, slot)
        _run(slot)
    if pressed:
        await turn_stop_for_person(state, slot, person=True)
    flushed.clear()
    up.set()
    assert _body(await await_until(answer))[0] == 200
    await await_until(asyncio.gather(*list(state._background_tasks)))
    held = pressed is not None
    assert mate_thread_wakes.stop_held(state, KEY) is held
    assert stop_report_hold.holds(slot) is held
    assert run.stopped is held
    assert flushed == ([] if held else [KEY])


@pytest.mark.asyncio
async def test_a_second_restart_while_one_runs_is_refused(chat, monkeypatch) -> None:
    entered, go_on = asyncio.Event(), asyncio.Event()

    async def reload(_state, _slot):
        entered.set()
        await go_on.wait()
        return web.json_response({"ok": True})

    monkeypatch.setattr(restart, "_reload", reload)
    first = asyncio.ensure_future(restart._restarted(chat.state, chat.slot, ORDINARY, "a"))
    await await_until(entered)
    answer = _body(await restart._restarted(chat.state, chat.slot, ORDINARY, "b"))
    _assert_untouched(answer, "restart_in_progress")
    go_on.set()
    assert _body(await await_until(first))[0] == 200


@pytest.mark.asyncio
async def test_a_cancelled_restart_ends_its_hold_and_the_queue_goes_on(chat, monkeypatch) -> None:
    entered = asyncio.Event()

    async def reload(_state, _slot):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(restart, "_reload", reload)
    chat.slot._queue.append({"id": "q1", "text": "next"})
    running = asyncio.ensure_future(restart._restarted(chat.state, chat.slot, ORDINARY, "a"))
    await await_until(entered)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(running)
    assert not bot_restart_hold.holds(chat.slot)
    await async_wait_until(lambda: chat.drained == [1])


@pytest.mark.asyncio
async def test_a_bot_its_owner_paused_stays_held(chat, monkeypatch) -> None:
    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: True)
    chat.slot._queue.append({"id": "q1", "text": "next"})
    status, _body_ = await _restarted(chat)
    assert status == 200
    assert chat.drained == [], "the owner's Pause still holds the queue"


def test_the_hold_is_the_slot_not_its_name() -> None:
    old, new = _ChatSlot(KEY), _ChatSlot(KEY)
    assert bot_restart_hold.take(old)
    try:
        assert bot_restart_hold.holds(old) and not bot_restart_hold.holds(new)
        assert not bot_restart_hold.take(old)
    finally:
        bot_restart_hold.release(old)
    assert not bot_restart_hold.holds(old)


# ── the route ────────────────────────────────────────────────────────────────


def _route() -> tuple[str, str, Any]:
    app = web.Application()
    routes_pkg.register_all(app)
    return next(
        (r.method, r.resource.canonical, r.handler)
        for r in app.router.routes()
        if r.method == "POST" and r.resource is not None and r.resource.canonical == PATH
    )


def _post(state: Any, *, who: str = "owner"):
    async def go(client):
        r = await client.post(PATH.format(slug=_slug(ORDINARY)), headers={"X-Test-Auth": who})
        return r.status, await r.json()

    return run_guide_app(go, state, extra_routes=[_route()])


def test_a_bot_with_no_chat_has_nothing_to_restart(chat) -> None:
    _seed()
    chat.state._slots.clear()
    _assert_untouched(_post(chat.state), "no_chat")


def test_a_chat_the_restore_has_not_built_yet_is_not_read_as_no_chat(chat) -> None:
    _seed()
    chat.state._slots.clear()
    members_mod.write_dm_binding(_slug(ORDINARY), member=ORDINARY, slot_key=KEY)
    chat.state.slot_exists = lambda key: key == KEY
    _assert_untouched(_post(chat.state), "bot_state_unknown")


def test_a_bot_that_is_gone_is_not_found(chat) -> None:
    status, body = _post(chat.state)
    assert status == 404


@pytest.mark.parametrize("who", ["app", "internal", "internal-app"])
def test_only_the_machine_owner_restarts(chat, who) -> None:
    _seed()
    members_mod.write_dm_binding(_slug(ORDINARY), member=ORDINARY, slot_key=KEY)
    status, body = _post(chat.state, who=who)
    assert status in (403, 404)
    assert chat.steps == []
