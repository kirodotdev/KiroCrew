"""Characterization: Bot check-in cases the event-routing matrix found unpinned.

Event-routing plan, Phase 0 (matrix ``loops.md``, section CI). Each test pins TODAY's
behaviour of one ``MISSING`` row; its docstring starts with the row id. The neighbours
these complete are ``test_char_goal_checkin_outcomes.py`` (busy skip, dispatch-False,
prompt goldens) and ``test_member_goals_heartbeat.py`` (the heartbeat's own skips).
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from guide_route_helpers import DashboardTurn, FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew import member_goals
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.model import CronSchedule
from kiro_crew.cron_service.schedule import compute_next_run_ts
from kiro_crew.dashboard import goal_reminder, mate_welcome
from kiro_crew.monitoring.models import MonitorBudgets
from kiro_crew.testing.wait import finished

_NY = ZoneInfo("America/New_York")


class _Job:
    def __init__(self, slug: str, cadence: str) -> None:
        self.managed_by = goal_reminder.managed_key(slug, cadence)


def _bot(cadence: str) -> tuple[FakeState, Any, str]:
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {cadence: True})
    return state, slot, slug


def _record_dispatch(mp: pytest.MonkeyPatch) -> list[tuple]:
    sent: list[tuple] = []
    mp.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k)))
    mp.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    return sent


def _fire(state: Any, job: Any) -> str:
    return asyncio.run(goal_reminder.fire(state, job))


# ── clock edges ──


def _next_local(expr: str, after: datetime) -> datetime:
    job = CronJob(
        id="goal-heartbeat-dst",
        name="Heartbeat",
        message="m",
        schedule=CronSchedule(kind="cron", cron_expr=expr),
    )
    job.timezone = "America/New_York"
    nxt = compute_next_run_ts(job, after.timestamp())
    assert nxt is not None
    return datetime.fromtimestamp(nxt, timezone.utc).astimezone(_NY)


def test_a_heartbeat_window_across_spring_forward_skips_the_missing_hour() -> None:
    """CI-16: a 30-minute Heartbeat with active hours 1-4 on the spring-forward night.

    The zone is injected on the job (the record's IANA name), so the host zone never
    enters. 02:00-02:59 does not exist that night in New York: after 01:45 EST the
    next wake is 03:00 EDT, then 03:30 EDT; no wake lands in the missing hour.
    """
    expr = goal_reminder.cron_expr_for(
        member_goals.CADENCE_HEARTBEAT, {"interval": 30, "active_from": 1, "active_to": 4}
    )
    assert expr == "*/30 1-3 * * *"
    first = _next_local(expr, datetime(2026, 3, 8, 1, 45, tzinfo=_NY))
    assert first.isoformat() == "2026-03-08T03:00:00-04:00"
    second = _next_local(expr, first)
    assert second.isoformat() == "2026-03-08T03:30:00-04:00"


def test_an_hourly_heartbeat_fires_once_for_the_repeated_fall_back_hour() -> None:
    """CI-16: on the fall-back night 01:00-01:59 happens twice in New York.

    After the 01:00 EDT wake, the next hourly wake is 02:00 EST: the repeated 01:00 EST
    gets no second wake, so each wall-clock slot fires once.
    """
    expr = goal_reminder.cron_expr_for(member_goals.CADENCE_HEARTBEAT, {"interval": 60})
    after = datetime(2026, 11, 1, 1, 0, tzinfo=_NY)  # fold=0: the EDT 01:00
    assert _next_local(expr, after).isoformat() == "2026-11-01T02:00:00-05:00"


def test_a_daily_check_in_inside_the_missing_hour_runs_an_hour_late() -> None:
    """CI-16: a daily check-in at 02:30 on the spring-forward day runs at 03:30 EDT.

    Finding: ER "Backward compatibility" asks that local-time behaviour across DST be
    kept, without saying what a nonexistent time does; today the cron store moves it
    forward an hour (not skipped), and a fall-back 01:30 runs once (EDT), not twice.
    """
    expr = goal_reminder.cron_expr_for(member_goals.CADENCE_DAILY, {"time": "02:30"})
    assert expr == "30 2 * * *"
    spring = _next_local(expr, datetime(2026, 3, 7, 3, 0, tzinfo=_NY))
    assert spring.isoformat() == "2026-03-08T03:30:00-04:00"
    once = _next_local("30 1 * * *", datetime(2026, 11, 1, 1, 40, tzinfo=_NY))
    assert once.isoformat() == "2026-11-02T01:30:00-05:00"


# ── fire-time skips ──


def test_an_unreadable_goal_record_skips_and_dispatches_nothing(_floor_monkeypatch) -> None:
    """CI-23: ``read_goals`` raising ``GoalsUnreadable`` is a named skip, no turn."""
    state, _slot, slug = _bot("daily")
    sent = _record_dispatch(_floor_monkeypatch)

    def unreadable(_slug: str, _member: str) -> dict:
        raise member_goals.GoalsUnreadable("damaged")

    _floor_monkeypatch.setattr(member_goals, "read_goals", unreadable)
    assert _fire(state, _Job(slug, "daily")) == "skipped: goal record unreadable"
    assert sent == []


@pytest.mark.parametrize("binding", [{}, {"member": ""}, {"slot_key": "x"}])
def test_a_job_left_behind_by_a_deleted_bot_skips(_floor_monkeypatch, binding: dict) -> None:
    """CI-25: a check-in whose Bot has no DM binding (deleted, or a half-written one)
    answers ``skipped: no Bot thread`` and dispatches nothing."""
    state, _slot, slug = _bot("heartbeat")
    sent = _record_dispatch(_floor_monkeypatch)
    _floor_monkeypatch.setattr(goal_reminder.members_mod, "read_dm_binding", lambda _s: binding)
    assert _fire(state, _Job(slug, "heartbeat")) == "skipped: no Bot thread"
    assert sent == []


def test_a_job_whose_key_names_no_valid_slug_skips(_floor_monkeypatch) -> None:
    """CI-25: a hand-edited ``managed_by`` with an invalid slug is the same skip."""
    sent = _record_dispatch(_floor_monkeypatch)

    class Job:
        managed_by = goal_reminder.MANAGED_PREFIXES["daily"] + "../not a slug"

    assert _fire(FakeState(), Job()) == "skipped: no Bot thread"
    assert sent == []


def test_no_dashboard_state_skips_before_any_read(_floor_monkeypatch) -> None:
    """CI-26: with no dashboard running the check-in skips before reading anything."""
    sent = _record_dispatch(_floor_monkeypatch)

    def no_read(_slug: str) -> dict:
        raise AssertionError("the binding must not be read without a dashboard")

    _floor_monkeypatch.setattr(goal_reminder.members_mod, "read_dm_binding", no_read)
    assert _fire(None, _Job("scout", "daily")) == "skipped: the dashboard is not running"
    assert sent == []


def test_a_pause_that_lands_during_the_reads_skips_the_dispatch(_floor_monkeypatch) -> None:
    """CI-28: a Pause recorded while the off-loop reads run (here, during the language
    read just before dispatch) still answers ``PAUSED_SKIP``."""
    from kiro_crew import bot_pause, crew_pause

    state, slot, slug = _bot("heartbeat")
    sent = _record_dispatch(_floor_monkeypatch)
    paused = [False]

    def language(*_a: Any) -> str:
        paused[0] = True
        return ""

    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", language)
    _floor_monkeypatch.setattr(crew_pause, "holds_slot", lambda s: paused[0] and s is slot)
    assert _fire(state, _Job(slug, "heartbeat")) == bot_pause.PAUSED_SKIP
    assert paused == [True] and sent == []


def test_a_parked_send_resumed_by_the_load_makes_the_check_in_skip(_floor_monkeypatch) -> None:
    """CI-31: a restart left an accepted send parked; loading the thread resumes it
    first, so the check-in then reads the thread as busy and skips (nothing queued)."""
    from kiro_crew.dashboard import chat_persistence, slot_queue_repository

    state, slot, slug = _bot("heartbeat")
    state._slots.pop(slot.key)
    sent = _record_dispatch(_floor_monkeypatch)

    async def rehydrate(st: Any, key: str, **_k: Any) -> Any:
        st._slots[key] = slot
        return slot

    async def drain(_st: Any) -> None:
        slot.task = DashboardTurn()  # the parked send is now this thread's turn

    _floor_monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", rehydrate)
    _floor_monkeypatch.setattr(slot_queue_repository, "drain_restored_parked_sends", drain)
    assert _fire(state, _Job(slug, "heartbeat")) == "skipped: the Bot is busy"
    assert sent == []


@pytest.mark.parametrize("change", ["remote", "mode", "agent"])
def test_a_slot_that_is_not_the_bots_local_dm_thread_is_not_open(change: str) -> None:
    """CI-32: a remote-executor slot, a non-DM slot and another agent's slot all read
    as ``skipped: the Bot's thread is not open``."""
    _seed()
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    if change == "remote":
        slot.executor = "remote"
    elif change == "mode":
        slot.mode = "chat"
    else:
        slot.agent = "someone-else"
    assert goal_reminder._idle_thread(state, slot.key, ORDINARY) == (
        None,
        "skipped: the Bot's thread is not open",
    )


@pytest.mark.parametrize("cadence", ["daily", "weekly", "monthly"])
def test_a_loop_driving_the_thread_does_not_skip_the_report_check_ins(
    _floor_monkeypatch, cadence: str
) -> None:
    """CI-38: only the Heartbeat reads ``_monitor_loop_drives``. A daily, weekly or
    monthly check-in starts its turn while a loop that will fire again is bound."""
    from kiro_crew import ledger_wake

    state, _slot, slug = _bot(cadence)
    sent = _record_dispatch(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ledger_wake, "worker_loop_will_fire", lambda *_a: True)
    assert _fire(state, _Job(slug, cadence)) == "started"
    assert len(sent) == 1


def test_a_structured_monitor_on_the_thread_does_not_skip_the_heartbeat(
    _floor_monkeypatch, tmp_path: Path
) -> None:
    """CI-40: a ``monitor_watch`` loop leaves ``max_cycles`` and ``max_runtime_secs``
    at 0, so ``worker_loop_will_fire`` reads it as unbounded and the Heartbeat runs.
    ``worker_looping`` agrees here: no loop on the slot is counted as driving it."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew import ledger_wake

    state, slot, slug = _bot("heartbeat")
    sent = _record_dispatch(_floor_monkeypatch)
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")

    async def arm() -> AutoNudgeService:
        svc = AutoNudgeService(base_dir=tmp_path / "nudge")
        loop = await svc.add_monitor(
            slot_key=slot.key,
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(max_runtime_secs=600),
            now=time.time(),
        )
        assert (loop.active, loop.max_cycles, loop.max_runtime_secs) == (True, 0, 0)
        return svc

    svc = asyncio.run(arm())
    try:
        _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
        assert ledger_wake.worker_loop_will_fire(svc, slot.key) is False
        assert _fire(state, _Job(slug, "heartbeat")) == "started"
        assert len(sent) == 1
    finally:
        svc.stop()


def test_an_unbounded_prompt_loop_on_the_thread_does_not_skip_the_heartbeat(
    _floor_monkeypatch,
) -> None:
    """CI-41: an active prompt loop with no cycle cap and no runtime budget is not
    counted (it would hide a stall forever), so the Heartbeat still starts its turn."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew import ledger_wake
    from kiro_crew.autonudge_service.model import NudgeLoop

    state, slot, slug = _bot("heartbeat")
    sent = _record_dispatch(_floor_monkeypatch)
    loop = NudgeLoop(id="loop-1", slot_key=slot.key, message="keep going", created_ts=1.0)
    assert (loop.active, loop.max_cycles, loop.max_runtime_secs) == (True, 0, 0)

    class _Loops:
        def get_by_slot(self, key: str) -> NudgeLoop | None:
            return loop if key == slot.key else None

    svc = _Loops()
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    assert ledger_wake.worker_loop_will_fire(svc, slot.key) is False
    assert _fire(state, _Job(slug, "heartbeat")) == "started"
    loop.max_cycles = 5  # bounded now: the same loop drives the thread
    assert _fire(state, _Job(slug, "heartbeat")) == goal_reminder.LOOP_SKIP
    assert len(sent) == 1


# ── Run Now on a managed job ──


@pytest.mark.asyncio
async def test_run_now_hands_a_managed_check_in_to_the_same_callback(tmp_path: Path) -> None:
    """CI-43: ``run_job`` (Run Now / ``kirocrew cron trigger``) on a Heartbeat job hands
    that job, ``managed_by`` intact, to the service's ``on_job`` -- the gateway callback
    that routes it to ``goal_reminder.fire`` (pinned by
    ``test_slack_gateway_cron_exec_coverage_message_arm.py``). The callback's outcome
    is the run's result, and a second Run Now while the job is claimed is refused."""
    seen: list[str] = []
    release = asyncio.Event()

    async def on_job(job: CronJob) -> str | None:
        seen.append(job.managed_by)
        assert goal_reminder.is_reminder_job(job)
        await release.wait()
        job.set_run_result("skipped: the Bot is busy")
        return "skipped: the Bot is busy"

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = None
    key = goal_reminder.managed_key("scout", member_goals.CADENCE_HEARTBEAT)
    job = await svc.add_managed_job_async(
        key,
        name="Heartbeat: Scout",
        message="Heartbeat for Scout.",
        cron_expr="0 * * * *",
        timezone="UTC",
        silent=True,
        hide_in_chat=True,
    )
    try:
        first = asyncio.ensure_future(svc.run_job(job.id))
        assert svc.is_running(job.id)
        assert await finished(svc.run_job(job.id), "the duplicate Run Now refusal") is False
        release.set()
        assert await asyncio.wait_for(first, 30) is True
        assert seen == [key]
        runs, total = await svc._history.get_job_history(job.id)
        assert total == 1
        assert "skipped: the Bot is busy" in str(runs[0])
    finally:
        release.set()
        await svc.stop()
