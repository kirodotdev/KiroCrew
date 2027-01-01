"""Pause all and the commands a session runs in the background.

A command that runs past about a minute leaves its turn and goes on as a background job.
Pause all stops it too, counts its session as stopped, and Resume all continues that
session once; a turn the engine starts for a job's end does no work while the pause stands.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_crew_pause
import test_kas_background_jobs_bots
from crew_pause_store import isolate_pause_store
from dashboard_approval_helpers import _complete_event, _make_slot, _patch_stats
from test_background_stop_notices import _Provider
from test_crew_pause import _TREE, _fake_slot, _req, _row, _state
from test_kas_background_jobs_bots import (
    _async_events,
    _bot_thread,
    _kas_jobs_session,
    _run,
    _text,
)

from kiro_crew import crew_mode, crew_pause
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import crew_pause_jobs
from kiro_crew.hooks import ToolHookResult

_routes = test_crew_pause.routes
_jobs_on = test_kas_background_jobs_bots._jobs_on

REFUSED = bt.JobCallError("no such job", refused=True)


@pytest.fixture(autouse=True)
def _pause_store(tmp_path, _floor_monkeypatch):
    path = isolate_pause_store(_floor_monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    return path


@pytest.fixture
def routes(_routes, monkeypatch):
    """The pause routes of ``test_crew_pause``; w4, whose turn ended, has none to stop."""
    from kiro_crew.dashboard import chat_handlers

    stop = chat_handlers.stop_slot_turn

    async def _stop(state: Any, slot: Any, **kw: Any) -> dict[str, Any]:
        if slot.key == "w4":
            return {"ok": True, "info": "not running"}
        return await stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop)
    return _routes


@pytest.fixture
def jobs(monkeypatch):
    """``jobs(key, ...)``: each session named has one running job, on its own engine."""
    providers: dict[str, _Provider] = {}
    monkeypatch.setattr(
        bt,
        "provider_session",
        lambda p: next(
            ((f"sid-{k}", bt.BACKEND_KAS) for k, made in providers.items() if made is p), ("", "")
        ),
    )
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: p in providers.values())

    def start(*keys: str) -> dict[str, _Provider]:
        for key in keys:
            providers[key] = _Provider()
            bt.STORE.upsert(f"sid-{key}", bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        return providers

    yield start
    for key in providers:
        bt.STORE.forget(f"sid-{key}")


def _crew(rows: list[dict[str, Any]], providers: dict[str, _Provider]) -> Any:
    state = _state(rows)
    for row in rows:
        state.get_slot(row["key"]).linked_session_key = ""
    state.sessions = MagicMock()
    state.sessions.get_provider = lambda key: providers.get(key.removeprefix("dashboard:"))
    return state


def _cancels(provider: _Provider) -> int:
    return sum(method == bt.METHOD_JOB_CANCEL for method, _params in provider.calls)


@pytest.mark.asyncio
async def test_pause_all_stops_a_background_command_and_resume_continues_its_session(routes, jobs):
    """w4's turn ended while its command runs on; w1's turn runs beside one of its own."""
    providers = jobs("w1", "w4")
    state = _crew(_TREE, providers)
    resp = await routes.handler.api_crew_pause(_req(state))
    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert body["stopped"] == ["w1", "w3", "w4"] and body["not_stopped"] == []
    assert [_cancels(providers[k]) for k in ("w1", "w4")] == [1, 1]
    # The model is told that the stop was a pause, before the engine is asked.
    assert providers["w4"].calls[0][0] == bt.METHOD_STEER
    assert "paused the whole crew" in providers["w4"].notes()[0]
    assert routes.calls["notice"] == [{"kind": "crew_paused_notice", "stopped": 3}]
    assert crew_pause.record("root")["stopped"] == ["root", "w1", "w3", "w4"]
    resp = await routes.handler.api_crew_resume(_req(state))
    assert resp.status == 200, resp.text
    assert sorted(routes.calls["continue"]) == ["root", "w1", "w3", "w4"]


@pytest.mark.asyncio
async def test_a_command_that_left_a_process_counts_as_stopped(routes, jobs, monkeypatch):
    """The engine confirmed the end; a process the command detached does not undo the stop."""
    from kiro_crew.agent_sdk import job_leftovers as jl

    providers = jobs("w4")
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    monkeypatch.setattr(
        jl,
        "check_jobs",
        lambda provider, session_id, tasks: {
            t.id: jl.LeftCheck(True, (jl.Leftover(4242, "sleep", 0.0),)) for t in tasks
        },
    )
    resp = await routes.handler.api_crew_pause(_req(_crew(_TREE, providers)))
    assert json.loads(resp.text)["stopped"] == ["w1", "w3", "w4"]
    assert crew_pause.record("root")["stopped"] == ["root", "w1", "w3", "w4"]


@pytest.mark.asyncio
async def test_the_note_does_not_say_that_a_command_was_stopped_before_it_was(routes, jobs):
    """The note goes out before the stop, and the command can end by itself in between."""
    providers = jobs("w4")
    # The engine finds it ended already, so no second note corrects the first.
    providers["w4"].answers[bt.METHOD_JOB_CANCEL] = {
        "results": [{"jobId": "job-1", "wasRunning": False, "confirmed": True}]
    }
    await routes.handler.api_crew_pause(_req(_crew(_TREE, providers)))
    note = providers["w4"].notes()[0]
    assert "is stopping" in note and "stopped" not in note
    assert "If one ended by itself before that, use its result and do not run it again." in note


@pytest.mark.asyncio
async def test_a_command_the_engine_did_not_stop_is_not_reported_as_stopped(routes, jobs):
    providers = jobs("w1", "w4")
    for key in ("w1", "w4"):
        providers[key].answers[bt.METHOD_JOB_CANCEL] = REFUSED
    resp = await routes.handler.api_crew_pause(_req(_crew(_TREE, providers)))
    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert body["stopped"] == ["w3"] and body["not_stopped"] == ["w1", "w4"]
    assert "still runs" in providers["w4"].notes()[-1]
    # w1's turn did stop, so Resume all continues it; nothing of w4 stopped.
    assert crew_pause.record("root")["stopped"] == ["root", "w1", "w3"]


@pytest.mark.asyncio
async def test_a_session_a_person_stopped_is_not_continued_for_its_command(routes, jobs):
    """Its command still ran when Pause all came: that stops, and the Stop still counts."""
    providers = jobs("w4")
    state = _crew(_TREE, providers)
    slot = state.get_slot("w4")
    slot._slot_app = ""
    crew_pause.note_idle_stop(slot)
    resp = await routes.handler.api_crew_pause(_req(state))
    assert json.loads(resp.text)["stopped"] == ["w1", "w3", "w4"]
    assert _cancels(providers["w4"]) == 1
    # Among the stopped, so its own Continue stays offered.
    assert crew_pause.record("root")["ended"] == ["w4"]
    # The turn the engine starts for the stopped command's end is owed nothing either.
    assert crew_pause.owe_turn("w4", asked=False) is False
    await routes.handler.api_crew_resume(_req(state))
    assert "w4" not in routes.calls["continue"]


@pytest.mark.asyncio
async def test_a_command_whose_end_is_not_confirmed_still_owes_its_session_a_continue(routes, jobs):
    providers = jobs("w4")
    providers["w4"].answers[bt.METHOD_JOB_CANCEL] = {
        "results": [{"jobId": "job-1", "wasRunning": True, "confirmed": False}]
    }
    state = _crew(_TREE, providers)
    resp = await routes.handler.api_crew_pause(_req(state))
    body = json.loads(resp.text)
    assert body["stopped"] == ["w1", "w3"] and body["not_stopped"] == ["w4"]
    await routes.handler.api_crew_resume(_req(state))
    assert "w4" in routes.calls["continue"]


@pytest.mark.asyncio
async def test_a_stop_still_under_way_when_pause_all_comes_is_kept(routes, jobs):
    """The stopped command's end starts a turn: Resume all continues the worker for none."""
    providers = jobs("w1")
    state = _crew(_TREE, providers)
    slot = state.get_slot("w1")
    slot._slot_app = ""
    slot.running = True
    crew_pause.note_stop(slot)
    assert (await routes.handler.api_crew_pause(_req(state))).status == 200
    assert crew_pause.record("root")["ended"] == ["w1"]
    slot._turn_generation += 1
    assert crew_pause.owe_turn("w1", asked=False) is False
    slot.running = False
    await routes.handler.api_crew_resume(_req(state))
    assert "w1" not in routes.calls["continue"]


@pytest.mark.asyncio
async def test_a_turn_that_goes_on_is_not_reported_as_stopped_for_its_command(
    routes, jobs, monkeypatch
):
    """A compaction refuses the stop of w1's turn, and the engine stops w1's command."""
    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr(
        chat_handlers, "stop_slot_turn", AsyncMock(return_value={"ok": True, "info": "compacting"})
    )
    state = _crew(_TREE, jobs("w1"))
    state.get_slot("w1").running = True
    body = json.loads((await routes.handler.api_crew_pause(_req(state))).text)
    assert "w1" in body["not_stopped"]


@pytest.mark.asyncio
async def test_a_session_that_waits_on_the_person_keeps_its_command(routes, jobs):
    providers = jobs("w2")
    resp = await routes.handler.api_crew_pause(_req(_crew(_TREE, providers)))
    assert json.loads(resp.text)["stopped"] == ["w1", "w3"]
    assert _cancels(providers["w2"]) == 0


def test_the_worker_list_and_the_pause_ask_one_question(jobs):
    providers = jobs("w4")
    state = _crew(_TREE, providers)
    stops = {
        row["key"]: crew_pause_jobs.pause_stops(state, row, state.get_slot(row["key"]))
        for row in _TREE
    }
    assert stops == {
        "root": True,
        "w1": True,
        "w2": False,  # it waits on the person
        "w3": True,
        "w4": True,  # only its command runs
        "other": True,
    }
    assert crew_pause_jobs.pause_stops(state, _row("gone"), None) is False
    # No live session to ask: nothing of it runs.
    assert crew_pause_jobs.pause_stops(state, _row("w9"), _fake_slot("w9")) is False


@pytest.mark.parametrize("stopped_by_person", [False, True])
@pytest.mark.asyncio
async def test_a_turn_for_a_jobs_end_does_no_work_while_the_crew_is_paused(
    tmp_path, monkeypatch, _jobs_on, stopped_by_person
):
    state, client, _slot = _bot_thread(tmp_path, ToolHookResult.allow())
    slot = _make_slot("chat-w1")  # a conductor's worker, not a Bot's own thread
    _kas_jobs_session(monkeypatch)
    if stopped_by_person:
        crew_pause.note_idle_stop(slot)
    crew_pause.pause("root", [slot.key], [slot.key] if stopped_by_person else [])
    bt.STORE.upsert("sid-bot", bt.BACKEND_KAS, "job-1", status=bt.STATUS_CANCELLED)
    client.cancel = AsyncMock()
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events([_text("I start it again."), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)
    # The engine runs that turn already, so it is cancelled there, not only left unread.
    client.cancel.assert_awaited()
    record = crew_pause.record("root")
    # Resume all continues the session, unless a person had stopped it.
    assert record["owed"] == ([] if stopped_by_person else [slot.key])
    assert record.get("ended", []) == ([slot.key] if stopped_by_person else [])
