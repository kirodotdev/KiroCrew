"""A Bot's Pause: conductor mode's Pause all with the Bot's own thread as the root.

Pause on a Bot's thread stops its turn and every running worker it dispatched at
every depth, leaves a turn waiting on the person alone and writes a Bot notice.
While it stands the Bot's thread is held by its own slot mode (a restart does not
free it), its hidden wakes wait, its Heartbeat and its own schedules skip without
counting as a failure, and a rebind to a new thread moves the pause with it.
Resume continues exactly what Pause stopped and delivers what waited.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_crew_pause
import test_mate_thread_wakes
import test_members_roster_agent_missing
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_pause_store import forget_and_reload, isolate_pause_store
from test_crew_pause import _fake_slot, _req, _row, _state
from test_mate_thread_wakes import _crewmate, _settle
from test_mate_thread_wakes import _State as WakeState
from test_mate_thread_wakes import _worker
from test_members_roster_agent_missing import _declare

from kiro_crew import crew_mode, crew_pause
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.testing.wait import await_until

#: The fixtures these tests share with the conductor mode pause, the worker-report
#: wake and the roster tests, registered here under the same names.
routes = test_crew_pause.routes
dispatched = test_mate_thread_wakes.dispatched
agents_dir = test_members_roster_agent_missing.agents_dir
_owner_caller = test_members_roster_agent_missing._owner_caller

BOT = "member-ada"
#: The run result every Bot-owned wake records while the Bot is paused.
PAUSED_SKIP = "skipped: the Bot is paused"


@pytest.fixture(autouse=True)
def _pause_store(tmp_path, _floor_monkeypatch):
    path = isolate_pause_store(_floor_monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    return path


def _bot_tree() -> list[dict[str, Any]]:
    """The Bot's thread runs; w1 and its own worker w2 run; w3 waits on an approval."""
    return [
        _row(BOT, mode="member", agent="ada", running=True),
        _row("w1", created_by=BOT, running=True),
        _row("w2", created_by="w1", running=True),
        _row("w3", created_by=BOT, running=True, pending_approval=True),
        _row("other", running=True),
    ]


def _bot_slot(key: str = BOT) -> Any:
    slot = _fake_slot(key)
    slot.mode = "member"
    slot.agent = "ada"
    slot.executor = ""
    slot._created_by = ""
    return slot


# ── (1) the routes answer a Bot's thread ──────────────────────────────────────


@pytest.mark.asyncio
async def test_pause_and_resume_answer_a_bot_thread_at_every_depth(routes, monkeypatch):
    from kiro_crew.dashboard import mate_thread_wakes

    flushed: list[str] = []
    monkeypatch.setattr(mate_thread_wakes, "schedule_flush", lambda _s, key: flushed.append(key))
    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert body["paused"] is True and body["stopped"] == ["w1", "w2"]
    # The Stop button's own mechanism, never a hard kill; the approval is left as it is.
    assert sorted(key for key, _ in routes.calls["stop"]) == [BOT, "w1", "w2"]
    rec = crew_pause.record(BOT)
    assert rec["stopped"] == [BOT, "w1", "w2"] and rec["tree"] == ["w1", "w2", "w3"]
    assert crew_pause.holds_turn("w3") and not crew_pause.holds_turn("other")

    resp = await routes.handler.api_crew_resume(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    assert sorted(routes.calls["continue"]) == [BOT, "w1", "w2"]
    assert crew_pause.record(BOT) is None
    # What waited for the Bot (worker reports, app wakes) is delivered now.
    assert flushed == [BOT]


@pytest.mark.asyncio
async def test_the_notice_on_a_bot_thread_uses_the_bots_wording(routes, monkeypatch):
    from kiro_crew.dashboard import state as dash_state

    texts: list[str] = []
    monkeypatch.setattr(
        dash_state,
        "append_and_surface",
        lambda _st, _slot, _role, text, _cls, *, meta: (
            texts.append(text),
            routes.calls["notice"].append(meta),
        ),
    )
    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert routes.calls["notice"] == [{"kind": "crew_paused_notice", "stopped": 2, "bot": True}]
    assert texts == ["You paused this bot. 2 workers stopped. Resume from its profile."]


@pytest.mark.asyncio
async def test_a_conductor_mode_notice_is_unchanged(routes):
    rows = [
        _row("root", agent="kirocrew-conductor", running=True),
        _row("w1", created_by="root", running=True),
    ]
    await routes.handler.api_crew_pause(_req(_state(rows)))
    assert routes.calls["notice"] == [{"kind": "crew_paused_notice", "stopped": 1}]


# ── (2) the three root checks hold a Bot's thread by its own slot mode ───────


def test_a_paused_bot_thread_is_held_by_its_mode_after_a_restart():
    crew_pause.pause(BOT, ["w1"], [BOT])
    forget_and_reload()
    # The slot frame has not walked since the restart: nothing is a known mate root.
    assert crew_mode.known_mate_roots() == frozenset()
    assert crew_pause.holds_slot(_bot_slot())
    # A record left behind for a key that is no root holds nothing as a root.
    plain = _fake_slot(BOT)
    plain.mode = ""
    plain.agent = "kirocrew"
    plain._created_by = "chat-parent"
    assert not crew_pause.holds_slot(plain)


def test_a_paused_bot_opens_no_session_and_its_refusal_names_its_profile():
    from kiro_crew.dashboard.session_control_parts import session_create

    crew_pause.pause(BOT, [], [])
    forget_and_reload()
    with pytest.raises(session_create.SessionControlError) as refused:
        session_create._refuse_if_crew_paused(BOT, _bot_slot())
    assert refused.value.code == "crew_paused"
    assert "its profile" in str(refused.value) and "Board" not in str(refused.value)


@pytest.mark.asyncio
async def test_continue_on_a_paused_bot_thread_is_refused_naming_its_profile(tmp_path):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers  # noqa: F401  (binds continue_turn's names)
    from kiro_crew.dashboard.chat_api.continue_turn import api_chat_slot_continue

    state = _make_state(tmp_path)
    state.get_or_create_slot(BOT, agent="ada", mode="member")
    crew_pause.pause(BOT, [], [BOT])
    forget_and_reload()
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", "/x", app=app, match_info={"slot": BOT})
    resp = await api_chat_slot_continue(req)
    assert resp.status == 409
    body = json.loads(resp.text)
    assert body == {
        "error": "this bot is paused; resume it from its profile",
        "code": "crew_paused",
    }


def test_a_held_worker_of_a_bot_gets_the_bots_wording_and_a_crew_member_the_boards():
    from kiro_crew import bot_pause

    crew_pause.pause(BOT, ["w1"], ["w1"])
    crew_pause.pause("chat-root", ["w9"], ["w9"])
    assert bot_pause.paused_text(_fake_slot("w1"), "send") == (
        "This bot is paused. Resume it from its profile."
    )
    assert bot_pause.paused_text(_fake_slot("w9"), "send") == (
        "This crew is paused. Resume it from the Board."
    )


# ── (3) hidden wakes wait while the Bot is paused ─────────────────────────────


@pytest.mark.asyncio
async def test_a_worker_report_waits_while_the_bot_is_paused_and_comes_after_resume(dispatched):
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    mate, worker = _crewmate(), _worker()
    state = WakeState(mate, worker)
    crew_pause.pause(mate.key, [worker.key], [])
    wakes.note_turn_end(state, worker, "Three milestones fit")
    await _settle(state)
    assert dispatched == []

    crew_pause.resume(mate.key)
    wakes.schedule_flush(state, mate.key)
    await _settle(state)
    assert len(dispatched) == 1 and "Three milestones fit" in dispatched[0][1]


def test_a_hidden_turn_starts_nothing_while_the_bot_is_paused(monkeypatch):
    from kiro_crew.dashboard import mate_welcome, turn_dispatch

    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _s: False)
    spawned: list[Any] = []
    monkeypatch.setattr(turn_dispatch, "spawn_guarded_turn", lambda *a, **k: spawned.append(a))
    crew_pause.pause(BOT, [], [])
    state = SimpleNamespace(run_background_turn=MagicMock(), push_slots_update=MagicMock())
    assert mate_welcome.dispatch_hidden_turn(state, _bot_slot(), "hi", human_seen=False) is False
    assert spawned == []


@pytest.mark.asyncio
async def test_a_goal_nudge_waits_while_the_bot_is_paused_and_is_sent_after_resume(monkeypatch):
    from kiro_crew import member_goals, member_mate_tools
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard import goal_reminder, goal_setup, mate_welcome
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

    slot = _bot_slot()
    state = SimpleNamespace(get_slot=lambda key: slot if key == BOT else None)
    sent: list[Any] = []
    passes: list[str] = []
    monkeypatch.setattr(goal_setup, "POLL_SECS", 0)
    # The deadline set as the wait starts is already spent.
    monkeypatch.setattr(goal_setup, "WAIT_SECS", 0.0)
    real_idle_thread = goal_reminder._idle_thread

    def idle_thread(*args: Any) -> Any:
        passes.append("checked")
        # The bound is back only for a deadline a held pass re-arms.
        monkeypatch.setattr(goal_setup, "WAIT_SECS", FALLBACK_TIMEOUT_SECS)
        return real_idle_thread(*args)

    monkeypatch.setattr(goal_reminder, "_idle_thread", idle_thread)
    monkeypatch.setattr(
        members_mod, "read_dm_binding", lambda _slug: {"member": "ada", "slot_key": BOT}
    )
    monkeypatch.setattr(member_goals, "read_goals", lambda _s, _m: {"goals": []})
    monkeypatch.setattr(member_mate_tools, "member_has_mate_tools", lambda _m: True)
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append(a[1]))

    crew_pause.pause(BOT, [], [])
    task = asyncio.create_task(
        goal_setup._wait_and_send(state, "ada", "ada", lambda _rec, _tools: "[Goal set]")
    )
    # The thread is idle, yet two passes of the wait start nothing.
    await async_wait_until(lambda: len(passes) >= 2 or task.done())
    assert sent == [] and not task.done()

    crew_pause.resume(BOT)
    assert await await_until(task, what="the nudge after Resume") == "started"
    assert sent == [slot]


# ── (5) a paused Bot's own schedules skip, not fail ───────────────────────────


def _cfg() -> Any:
    return SimpleNamespace(agents={"ada": SimpleNamespace(member_id="ada-id")})


def _bind(monkeypatch) -> None:
    """The paused Bot's binding, and no live config snapshot (the fire reads ``_cfg``).

    ``live`` is set once for the whole test: a ``patch`` per fire would nest when
    two runs fire together and restore the wrong object on the way out.
    """
    from kiro_crew import members as members_mod

    monkeypatch.setattr("kiro_crew.slack.gateway.live", SimpleNamespace(snapshot=lambda: None))
    monkeypatch.setattr(
        members_mod,
        "read_dm_binding",
        lambda slug: {"member": "ada", "slot_key": BOT} if slug == "ada" else None,
    )


def _gateway() -> Any:
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gw = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gw._cfg = _cfg()
    gw.dashboard_state = None
    gw._no_crons = True
    gw._running_script_ids = set()
    gw._alert_cron_failure = AsyncMock()
    gw._cron_capture = AsyncMock(return_value=SimpleNamespace(cron_execution=None, cron_agent=""))
    return gw


class _Dispatched(Exception):
    """The fire got past the pause check and on to the app-job refusal after it."""


def _past_the_skip(monkeypatch) -> list[str]:
    """The step after the skip raises :class:`_Dispatched`; the list records each reach."""
    reached: list[str] = []

    def _app_job(job: Any, *_a: Any) -> bool:
        reached.append(job.id)
        raise _Dispatched()

    monkeypatch.setattr("kiro_crew.slack.gateway._app_job_runs_as_bot", _app_job)
    return reached


async def _callback(gw: Any) -> Any:
    captured: list[Any] = []

    async def _create(on_job=None, **_kw):
        captured.append(on_job)
        svc = MagicMock()
        svc.quarantined_store = None
        return svc

    with patch("kiro_crew.slack.gateway.CronService") as svc_cls:
        svc_cls.create = AsyncMock(side_effect=_create)
        await gw._init_cron()
    return captured[0]


def _job(**kw: Any) -> CronJob:
    kw.setdefault("schedule", CronSchedule(kind="every", every_secs=3600))
    return CronJob(id=kw.pop("id", "j1"), name="bot job", message="check in", **kw)


@pytest.mark.parametrize(
    "fields",
    [{"member_id": "ada-id"}, {"agent_id": "ada"}, {"agent_id": "ada", "script": "print(1)"}],
    ids=["member-id", "agent", "script"],
)
@pytest.mark.asyncio
async def test_a_paused_bots_own_schedule_skips_without_failing(monkeypatch, fields):
    _bind(monkeypatch)
    reached = _past_the_skip(monkeypatch)
    crew_pause.pause(BOT, [], [])
    gw = _gateway()
    callback = await _callback(gw)
    job = _job(**fields)
    assert await callback(job) == PAUSED_SKIP
    if job.script:
        assert job.last_result == PAUSED_SKIP and job.result_produced and not job.quiet_run
    else:
        # A persistent message job keeps its prior result (none here).
        assert job.last_result is None and not job.result_produced
    assert job.last_status != "error" and job.consecutive_failures == 0
    assert job.fire_time_denied is True
    gw._alert_cron_failure.assert_not_awaited()
    assert reached == []


@pytest.mark.asyncio
async def test_a_paused_skip_keeps_a_persistent_message_jobs_last_result(monkeypatch):
    from kiro_crew.cron_service.identity import cron_prior_result_context

    _bind(monkeypatch)
    _past_the_skip(monkeypatch)
    crew_pause.pause(BOT, [], [])
    callback = await _callback(_gateway())
    job = _job(agent_id="ada")
    job.last_result = "the real last report"
    assert await callback(job) == PAUSED_SKIP
    # The next run after Resume is still told what it reported last.
    assert job.last_result == "the real last report" and not job.result_produced
    assert "the real last report" in cron_prior_result_context(job)
    # No result of its own to show, so no blank run-history row.
    assert job.quiet_run is True


@pytest.mark.parametrize(
    "fields, paused",
    [
        ({"agent_sequence": ["ada", "writer"]}, BOT),
        ({"agent_id": "ada"}, "chat-root"),
        ({"agent_id": "writer"}, BOT),
        ({"member_id": "ada-id", "agent_sequence": ["ada", "writer"]}, BOT),
    ],
    ids=["several-agents", "conductor-pause", "another-agent", "member-bound-several-agents"],
)
@pytest.mark.asyncio
async def test_a_schedule_that_is_not_the_paused_bots_alone_still_runs(monkeypatch, fields, paused):
    _bind(monkeypatch)
    reached = _past_the_skip(monkeypatch)
    crew_pause.pause(paused, [], [])
    gw = _gateway()
    callback = await _callback(gw)
    with pytest.raises(_Dispatched):
        await callback(_job(**fields))
    assert reached == ["j1"]


@pytest.mark.asyncio
async def test_a_paused_bots_one_time_schedule_parks_and_a_delete_after_run_one_is_kept(
    tmp_path, monkeypatch
):
    import contextlib

    import kiro_crew.cron as cron_mod
    from kiro_crew.cron import CronService
    from kiro_crew.testing.wait import await_until

    _bind(monkeypatch)
    crew_pause.pause(BOT, [], [])
    callback = await _callback(_gateway())
    monkeypatch.setattr(
        cron_mod,
        "sel",
        SimpleNamespace(sel=lambda: SimpleNamespace(log_api_access=lambda **_: None)),
    )

    service = CronService(base_dir=tmp_path, on_job=callback)
    await service.start()
    service._arm_timer = lambda: None  # type: ignore[method-assign]
    task, service._timer_task = service._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    try:
        once = await service.add_job_async("once", "m", at_ts=time.time() - 1, agent_id="ada")
        kept = await service.add_job_async(
            "kept", "m", at_ts=time.time() - 1, agent_id="ada", delete_after_run=True
        )
        with patch(
            "kiro_crew.cron.admission_check",
            return_value=SimpleNamespace(admitted=True, reason=""),
        ):
            await service._on_timer()
            for job_id in (once.id, kept.id):
                claim = service._claims.get(job_id)
                if claim is not None and claim.task is not None:
                    await await_until(claim.task, what="the one-shot's run")
    finally:
        await service.stop()
    stored = CronService(base_dir=tmp_path)
    for job_id in (once.id, kept.id):
        job = stored.get_job(job_id)
        assert job is not None, "a paused Bot's one-shot was consumed"
        assert job.enabled is False and job.last_status != "error"
        # Set aside, it says why rather than nothing.
        assert job.last_result == PAUSED_SKIP and job.consecutive_failures == 0


@pytest.mark.asyncio
async def test_a_paused_skip_leaves_a_failing_schedules_outcome_and_failure_count(
    tmp_path, monkeypatch
):
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.execution import close_run

    _bind(monkeypatch)
    crew_pause.pause(BOT, [], [])
    service = CronService(base_dir=tmp_path, on_job=await _callback(_gateway()))
    job = _job(
        agent_id="ada",
        last_status="error",
        last_error="boom",
        last_error_kind="throttle",
        consecutive_failures=2,
        last_failure_hash="h1",
        last_failure_at=123.0,
    )
    await service._execute(job)
    # Not a success: the auto-pause budget and the failure alert's dedup stand.
    assert job.consecutive_failures == 2
    assert (job.last_failure_hash, job.last_failure_at) == ("h1", 123.0)
    assert (job.last_status, job.last_error, job.last_error_kind) == ("error", "boom", "throttle")
    # Its own history row still reads the skip, not a failure.
    _, status, _ = close_run(job, started_at=1000.0, generation=1, being_cancelled=False)
    assert status == "skipped"


def test_the_export_still_counts_a_several_agent_schedule_naming_the_bot():
    from kiro_crew import bot_pause
    from kiro_crew.dashboard.handlers.member_export import _wakes

    seq = _job(agent_sequence=["ada", "writer"])
    assert _wakes(seq, "ada", "ada-id")
    assert not bot_pause.runs_as_bot_alone(seq, "ada", "ada-id")
    assert bot_pause.runs_as_bot_alone(_job(agent_id="ada"), "ada", "ada-id")
    assert bot_pause.runs_as_bot_alone(_job(member_id="ada-id"), "ada", "ada-id")
    assert not bot_pause.runs_as_bot_alone(_job(member_id="bo-id", agent_id="ada"), "ada", "ada-id")
    bound = _job(member_id="ada-id", agent_sequence=["ada", "writer"])
    assert _wakes(bound, "ada", "ada-id")
    assert not bot_pause.runs_as_bot_alone(bound, "ada", "ada-id")
    stale = _job(member_id="ada-id", script="print(1)", agent_sequence=["ada", "writer"])
    assert bot_pause.runs_as_bot_alone(stale, "ada", "ada-id")


# ── (6) a rebind moves the pause to the Bot's new thread ──────────────────────


def test_a_rebind_moves_the_pause_to_the_new_thread(monkeypatch):
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers import members_thread

    new = f"{BOT}.memory-store2"
    monkeypatch.setattr(members_mod, "write_dm_binding", lambda *a, **k: {})
    crew_pause.pause(BOT, ["w1"], [BOT, "w1"])
    members_thread._bind_thread("ada", "ada", {"member": "ada", "slot_key": BOT}, new, "store2")
    assert crew_pause.record(BOT) is None
    rec = crew_pause.record(new)
    # Its workers stay held; the old thread's stopped turn is not continued there.
    assert rec["tree"] == ["w1"] and rec["stopped"] == ["w1"]
    forget_and_reload()
    assert crew_pause.root_paused(new) and not crew_pause.root_paused(BOT)


def test_a_rebind_moves_a_worker_turn_owed_in_memory_only(monkeypatch):
    new = f"{BOT}.memory-store2"
    crew_pause.pause(BOT, ["w1", "w2"], [BOT, "w1"])

    def _fail(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(crew_pause, "atomic_write", _fail)
        # The dispatch gate ends the root's and w2's held turns; the file refuses both.
        assert crew_pause.owe_turn(BOT) is True and crew_pause.owe_turn("w2") is True
    assert crew_pause.rename_root(BOT, new) is True
    for _ in range(2):  # in memory, then from the file after a restart
        rec = crew_pause.record(new)
        # Resume still continues w2; the old thread's own turn stays behind.
        assert rec["stopped"] == ["w1", "w2"] and rec["owed"] == ["w2"]
        forget_and_reload()


def test_a_pause_that_cannot_move_keeps_the_old_binding_and_fails_the_rebind(monkeypatch):
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers import members_thread

    previous = members_mod.write_dm_binding("ada", member="ada", slot_key=BOT)
    crew_pause.pause(BOT, ["w1"], [BOT, "w1"])

    def refuse(old: str, new: str) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(crew_pause, "rename_root", refuse)
    with pytest.raises(OSError):
        members_thread._bind_thread("ada", "ada", previous, f"{BOT}.memory-store2", "store2")
    # The binding still names the thread the pause stands on, so the next open retries.
    assert members_mod.read_dm_binding("ada")["slot_key"] == BOT
    assert crew_pause.root_paused(BOT)


def test_a_first_bind_or_an_unpaused_bot_moves_nothing():
    assert crew_pause.rename_root("", BOT) is False
    assert crew_pause.rename_root(BOT, f"{BOT}.memory-x") is False
    assert crew_pause.paused_roots() == []


# ── (8) the roster row says the Bot is paused ─────────────────────────────────


@pytest.mark.asyncio
async def test_the_roster_row_carries_paused_only_while_the_bot_is_paused(
    tmp_path, agents_dir, _owner_caller
):
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_state

    from kiro_crew import members as members_mod
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.dashboard.handlers.members import api_members

    state = _make_state(tmp_path)
    _declare(agents_dir, "kirocrew", "captain")
    cfg = KiroCrewConfig.load()
    cfg.agents["ada"] = KiroCrewAgentConfig(kiro_agent="captain")
    cfg.agents["bo"] = KiroCrewAgentConfig(kiro_agent="captain")
    cfg.save()
    members_mod.write_dm_binding("ada", member="ada", slot_key=BOT)
    members_mod.write_dm_binding("bo", member="bo", slot_key="member-bo")

    @web.middleware
    async def _auth(request: web.Request, handler):
        request.setdefault("app", "")
        request.setdefault("user", "dashboard")
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = state
    app.router.add_get("/api/members", api_members)

    async def _rows() -> dict[str, dict[str, Any]]:
        async with TestClient(TestServer(app)) as client:
            body = await (await client.get("/api/members")).json()
        return {row["name"]: row for row in body["members"]}

    crew_pause.pause(BOT, [], [])
    forget_and_reload()
    rows = await _rows()
    assert rows["ada"]["slot_key"] == BOT and rows["ada"].get("paused") is True
    assert [name for name, row in rows.items() if "paused" in row] == ["ada"]
    crew_pause.resume(BOT)
    assert "paused" not in (await _rows())["ada"]


def test_the_worker_list_says_when_a_resume_released_the_root_with_a_worker_held():
    from kiro_crew.dashboard.handlers.crew_pause import pause_view

    crew_pause.pause(BOT, ["w1"], ["w1"])
    assert pause_view(BOT)["root_released"] is False
    # A Resume whose hand-back of w1 did not finish holds w1 again, and frees the root.
    crew_pause.resume(BOT)
    crew_pause.forget_resuming(["w1"], root=BOT, pending=["w1"], root_pending=False)
    view = pause_view(BOT)
    assert view is not None and view["stopped"] == ["w1"] and view["root_released"] is True
    # The Schedules tab reads what the cron and check-in gates read.
    assert not crew_pause.root_paused(BOT) and BOT not in crew_pause.paused_roots()


@pytest.mark.asyncio
async def test_pause_all_stops_a_bots_job_wake_and_resume_does_not_continue_it(routes):
    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    # The Bot's thread is streaming a job's wake when Pause all is pressed.
    slots[BOT]._turn_kas_wake_sid = "sid-bot"
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    # Stopped, like the workers, but owed nothing: Resume all continues only w1, w2.
    assert sorted(k for k, _ in routes.calls["stop"]) == [BOT, "w1", "w2"]
    assert crew_pause.record(BOT)["stopped"] == ["w1", "w2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [False, True], ids=["pause", "a-persons-stop-too"])
async def test_a_message_behind_a_bots_job_turn_waits_out_the_pause(
    routes, monkeypatch, tmp_path, person: bool
):
    """Its first try failed and the job's turn ran before the retry. No Continue stands in
    for it, so Resume all sends the retry itself, unless a person pressed Stop as well."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers, chat_runner
    from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

    real = _make_state(tmp_path)
    slot = real.get_or_create_slot(BOT, agent="ada", mode="member")
    meta = {TURN_ACTOR_META_KEY: "user", chat_runner._RECOVERY_TURN_META_KEY: "t1"}
    slot.queue_insert(0, "the message", kind=SYNTHETIC_RECOVERY_KIND, meta=meta)
    monkeypatch.setattr(chat_runner, "_waiting_job_wake", lambda *_a: slot)
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", lambda *_a: None)
    assert chat_runner._start_waiting_job_wake(real, slot, ("user", "t1")) is True
    slot._turn_kas_wake_sid = "sid-bot"
    real_stop = chat_handlers.stop_slot_turn

    async def _stop(state, stopped, **kw):
        if stopped is slot:
            slot._stopping = True
            slot._stopping = False
            if person:
                crew_pause.note_stop(slot)
        return await real_stop(state, stopped, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop)
    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows} | {BOT: slot}
    state = _state(rows, slots)
    state.sessions = real.sessions
    resp = await routes.handler.api_crew_pause(_req(state, BOT))
    assert resp.status == 200, resp.text
    assert BOT not in crew_pause.record(BOT)["stopped"]

    await chat_runner._drop_revoked_replays(real, slot)
    assert [q["content"] for q in slot._queue] == ([] if person else ["the message"])


@pytest.mark.asyncio
async def test_a_turn_that_read_a_wake_while_pause_was_written_is_not_continued(
    routes, monkeypatch
):
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    real_stop = chat_handlers.stop_slot_turn

    async def _stop_after_wake(state, slot, **kw):
        if slot.key == BOT:
            slot._turn_kas_wake_sid = "sid-bot"  # it took a queued wake meanwhile
        return await real_stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop_after_wake)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    assert BOT not in crew_pause.record(BOT)["stopped"]


@pytest.mark.asyncio
async def test_a_typed_turn_after_the_wake_is_continued_by_resume(routes, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = "sid-bot"
    real_stop = chat_handlers.stop_slot_turn

    async def _stop_typed_successor(state, slot, **kw):
        if slot.key == BOT:
            slot._turn_kas_wake_sid = ""  # the wake ended and a queued message started
        return await real_stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop_typed_successor)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    assert BOT in crew_pause.record(BOT)["stopped"]


def test_a_resume_all_running_counts_as_in_flight_for_its_root():
    assert crew_pause.resume_in_flight(BOT) is False
    with crew_pause.resuming_root(BOT):
        assert crew_pause.resume_in_flight(BOT) is True
    assert crew_pause.resume_in_flight(BOT) is False


@pytest.mark.asyncio
async def test_a_resume_of_an_unpaused_bot_marks_nothing_in_flight(routes, monkeypatch):
    seen: list[bool] = []
    from kiro_crew.dashboard.handlers import crew_pause as handler_mod

    real = handler_mod._resume

    async def _spy(request):
        seen.append(crew_pause.resume_in_flight(BOT))
        return await real(request)

    monkeypatch.setattr(handler_mod, "_resume", _spy)
    rows = [_row(BOT, mode="member", agent="ada")]
    resp = await routes.handler.api_crew_resume(_req(_state(rows, {BOT: _bot_slot()}), BOT))
    assert resp.status == 409
    assert seen == [False]


@pytest.mark.asyncio
async def test_a_wake_that_opens_after_the_stop_leaves_the_typed_turn_owed(routes, monkeypatch):
    # The typed turn stops, then a job's wake opens on the slot before the dispatch
    # gate cancels it: its mark is not the stopped turn's, so Resume all still
    # continues the typed request.
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    slots[BOT]._turn_generation = 1
    real_stop = chat_handlers.stop_slot_turn

    async def _stop_then_wake(state, slot, **kw):
        out = await real_stop(state, slot, **kw)
        if slot.key == BOT:
            slot._turn_generation = 2  # a new turn opened: the job's wake
            slot._turn_kas_wake_sid = "sid-bot"
        return out

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop_then_wake)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    assert BOT in crew_pause.record(BOT)["stopped"]


@pytest.mark.asyncio
async def test_a_bot_turn_is_recorded_only_once_its_stop_shows_it_typed(routes, monkeypatch):
    # The first record holds no Bot turn: a write that fails after the stop (or a
    # restart before it) can then leave no Continue for a wake. A typed turn whose
    # write fails is not continued, and the pause says its file was not saved.
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    real_stop = chat_handlers.stop_slot_turn
    first: list[list[str]] = []

    def _refuse(*_a, **_k):
        raise OSError("disk full")

    async def _stop_then_refuse(state, slot, **kw):
        if slot.key == BOT:
            first.append(list(crew_pause.record(BOT)["stopped"]))
            monkeypatch.setattr(crew_pause, "_commit", _refuse)
        return await real_stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop_then_refuse)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert first == [["w1", "w2"]]
    assert resp.status == 500, resp.text
    assert json.loads(resp.text)["code"] == "pause_file_unsaved"
    assert BOT not in crew_pause.record(BOT)["stopped"]


@pytest.mark.asyncio
async def test_a_typed_bot_turn_is_recorded_before_a_slower_stop_ends(routes, monkeypatch):
    # The Bot's typed turn is written as soon as its own stop returns, so a restart
    # while a worker's stop still runs keeps the Bot's Continue.
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    loop = asyncio.get_running_loop()
    recorded = asyncio.Event()
    real_pause = crew_pause.pause

    def _spy_pause(root, tree, stopped, ended=()):
        out = real_pause(root, tree, stopped, ended)
        if BOT in stopped and not tree:
            loop.call_soon_threadsafe(recorded.set)
        return out

    monkeypatch.setattr(crew_pause, "pause", _spy_pause)
    real_stop = chat_handlers.stop_slot_turn
    seen: list[bool] = []

    async def _slow_worker_stop(state, slot, **kw):
        if slot.key == "w1":
            # The pause's stop swallows an expired wait, so the outcome is kept here.
            try:
                await await_until(recorded, what="the Bot's typed turn recorded")
            except AssertionError:
                seen.append(False)
            else:
                seen.append(True)
        return await real_stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _slow_worker_stop)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert resp.status == 200, resp.text
    assert seen == [True]
    assert BOT in crew_pause.record(BOT)["stopped"]


@pytest.mark.asyncio
async def test_a_typed_turn_whose_early_write_fails_is_written_after_the_stops(routes, monkeypatch):
    # A full pause file can refuse the early write until ``settle_stopped`` frees
    # room; the typed turn is written again after it, as it was before.
    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    real_pause = crew_pause.pause
    refused: list[bool] = []

    def _refuse_first_typed_write(root, tree, stopped, ended=()):
        if BOT in stopped and not tree and not refused:
            refused.append(True)
            raise OSError("the pause file would exceed its cap")
        return real_pause(root, tree, stopped, ended)

    monkeypatch.setattr(crew_pause, "pause", _refuse_first_typed_write)
    resp = await routes.handler.api_crew_pause(_req(_state(rows, slots), BOT))
    assert refused == [True]
    assert resp.status == 200, resp.text
    assert BOT in crew_pause.record(BOT)["stopped"]


@pytest.mark.asyncio
async def test_a_bot_on_a_session_with_jobs_off_is_recorded_before_its_stop(routes, monkeypatch):
    # No job can wake it, so its stop is recorded first as before: a later failed
    # write or a restart keeps its Continue.
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import chat_handlers

    rows = _bot_tree()
    slots = {r["key"]: _fake_slot(r["key"]) for r in rows}
    slots[BOT] = _bot_slot()
    slots[BOT].linked_session_key = ""
    slots[BOT]._turn_kas_wake_sid = ""
    state = _state(rows, slots)
    state.sessions = SimpleNamespace(get_provider=lambda _key: object())
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-bot", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: False)
    real_stop = chat_handlers.stop_slot_turn
    first: list[list[str]] = []

    async def _stop_seeing_record(state, slot, **kw):
        if slot.key == BOT:
            first.append(list(crew_pause.record(BOT)["stopped"]))
        return await real_stop(state, slot, **kw)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop_seeing_record)
    resp = await routes.handler.api_crew_pause(_req(state, BOT))
    assert resp.status == 200, resp.text
    assert first == [[BOT, "w1", "w2"]]
    assert BOT in crew_pause.record(BOT)["stopped"]
    # On a session with jobs on, the same turn waits for its stop to be recorded.
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    from kiro_crew.dashboard import background_tasks as dash_bt

    assert dash_bt.may_wake(state, slots[BOT]) is True
