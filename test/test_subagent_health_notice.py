"""A running sub-agent tells its parent when it stalls or has run long.

With no tool-call or wall-clock limit by default the parent model decides what a quiet or
long-running child needs, so the reaper sends it the facts (``subagent_manager/health_notice``):
when it flags a run stalled, and when a run passes a run-time milestone. A notice is bounded
per run and never stops anything. The manager's ``on_health_notice`` callback is the
gateway's delivery; here it is a recorder.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from subagent_helpers import _mock_ctx_builder, _mock_sessions

from kiro_crew import subagent as subagent_module
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL
from kiro_crew.platform.context import PlatformCompositionError, current_context, scoped_context
from kiro_crew.subagent import VERDICT_DEAD, SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import health_notice as hn
from kiro_crew.subagent_manager import usage_limit_park
from kiro_crew.taskq.dependency import KIND_DEPENDENCY_UNAVAILABLE, DependencySignal
from kiro_crew.taskq.model import WAITING_CHILDREN, WAITING_DEPENDENCY
from kiro_crew.taskq.waits import EVIDENCE_DEPENDENCY_ADAPTER, EVIDENCE_LIVENESS_ORACLE
from kiro_crew.testing.clock import ManualClock

# Every SubagentManager built here opens tasks.db; close them at teardown.
pytestmark = pytest.mark.usefixtures("close_subagent_managers")


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, subagent_module)
    clock.install(monkeypatch, hn)
    return clock


_STALL = hn.REASON_STALLED
#: The wait record of a park the dependency adapter reported, and of an in-place stop recovery.
_ADAPTER_PARK = {"state": WAITING_DEPENDENCY, "evidence_source": EVIDENCE_DEPENDENCY_ADAPTER}
_RECOVERY_PARK = {"state": WAITING_DEPENDENCY, "evidence_source": EVIDENCE_LIVENESS_ORACLE}


def _info(**overrides: object) -> SubagentInfo:
    info = SubagentInfo(id="a1b2c3d4", task="build the thing", agent="worker")
    for key, value in overrides.items():
        setattr(info, key, value)
    return info


def _manager_double(callback: object) -> SimpleNamespace:
    return SimpleNamespace(_on_health_notice=callback)


# ── the text ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("secs", "text"),
    [(0, "0s"), (59, "59s"), (120, "2m 00s"), (3600, "1h 00m"), (3725, "1h 02m"), (-4, "0s")],
)
def test_a_duration_reads_as_hours_minutes_or_seconds(secs, text) -> None:
    assert hn.format_duration(secs) == text


@pytest.mark.parametrize(
    ("reason", "summary", "verdict", "liveness_lines"),
    [
        (
            hn.REASON_STALLED,
            "has had no output for 2m 05s and may be stuck",
            VERDICT_DEAD,
            ["Liveness check at 00:00:40 UTC: dead"],
        ),
        (hn.REASON_LONG_RUNNING, "has been running for 1h 02m", "", []),
    ],
    ids=["stall", "milestone"],
)
def test_notice_contains_only_measured_facts_and_fixed_text(
    reason, summary, verdict, liveness_lines
) -> None:
    markers = ("AGENT_MARKER", "TASK_MARKER", "TOOL_MARKER")
    info = _info(
        agent=markers[0], task=markers[1], last_tool=markers[2], tool_count=12, credits=3.25
    )

    text = hn.build_notice(
        info,
        reason,
        idle_secs=125,
        elapsed_secs=3725,
        verdict=verdict,
        verdict_at=40.0 if verdict else None,
        now=45.0,
    )

    assert not any(marker in text for marker in markers)
    assert text.splitlines() == [
        "[Subagent health notice]",
        f"Sub-agent `a1b2c3d4` {summary}.",
        "Running 1h 02m, idle 2m 05s, 12 tool calls, 3.2 credits.",
        *liveness_lines,
        "This is an automatic notice from Kiro Crew, not a message from the user. It "
        "states what was seen at 00:00:45 UTC: nothing was stopped, and the sub-agent may "
        "have resumed or finished since.",
        "Read spawn_status for `a1b2c3d4` before you act. If it is working or has "
        "finished, do nothing: its completion event still arrives. If it is stuck or off "
        "track, correct it with spawn_steer or end it with spawn_stop (the partial result "
        "is kept and spawn_continue can resume it).",
    ]


def test_a_notice_is_a_dated_observation_that_sends_the_parent_to_the_live_state() -> None:
    """The turn engine may retry or replay the notice's turn after the child moved on, so
    the text claims nothing about now: it is dated and asks for a live read first."""
    text = hn.build_notice(_info(), hn.REASON_STALLED, idle_secs=125, elapsed_secs=900, now=45.0)

    assert "It states what was seen at 00:00:45 UTC" in text
    assert "may have resumed or finished since" in text
    assert "still running" not in text
    assert "Read spawn_status for `a1b2c3d4` before you act." in text


# ── when one is sent ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_with_no_gateway_callback_nothing_is_sent_and_nothing_is_counted() -> None:
    info = _info(stalled=True)

    sent = await hn.notify_parent(
        _manager_double(None), info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1
    )

    assert sent is False
    assert info._health_notices == 0


@pytest.mark.parametrize(
    ("fields", "reason", "expected"),
    [
        ({"done": True}, hn.REASON_LONG_RUNNING, False),
        ({"_ending_claimed": True}, hn.REASON_LONG_RUNNING, False),
        ({"_ending_claimed": True, "stalled": True}, hn.REASON_STALLED, False),
        ({"user_stopped": True}, hn.REASON_LONG_RUNNING, False),
        ({"_reap_started": True}, hn.REASON_LONG_RUNNING, False),
        ({"reaped": True}, hn.REASON_LONG_RUNNING, False),
        ({"stalled": True}, hn.REASON_STALLED, True),
        ({"stalled": True, "_usage_limit_wait": True}, hn.REASON_STALLED, False),
        ({"stalled": True, "_awaiting_approval": True}, hn.REASON_STALLED, False),
        ({"stalled": True, "_prompt_hooks_running": True}, hn.REASON_STALLED, False),
        ({"stalled": True, "_jobs_wait": True}, hn.REASON_STALLED, False),
        # Waits with no bound of their own stay with the stall check: the report before a
        # park, a recovery between attempts, a start gate.
        ({"stalled": True, "_dependency_parking": True}, hn.REASON_STALLED, True),
        ({"stalled": True, "_recovering": True}, hn.REASON_STALLED, True),
        ({"stalled": True, "_gate_wait_started_mono": 0.0}, hn.REASON_STALLED, True),
        ({"stalled": True, "_slot_released": True, "_wait_record": _ADAPTER_PARK}, _STALL, False),
        ({"_slot_released": True, "_wait_record": _ADAPTER_PARK}, hn.REASON_LONG_RUNNING, True),
        # A dependency record another source wrote (an in-place stop recovery) is not one.
        ({"stalled": True, "_slot_released": True, "_wait_record": _RECOVERY_PARK}, _STALL, True),
        # The record alone, with the slot still held, is not a park.
        ({"stalled": True, "_wait_record": _ADAPTER_PARK}, _STALL, True),
        (
            {"stalled": True, "_slot_released": True, "_wait_record": {"state": WAITING_CHILDREN}},
            hn.REASON_STALLED,
            True,
        ),
        ({"_usage_limit_wait": True}, hn.REASON_LONG_RUNNING, True),
        ({"stalled": False}, hn.REASON_STALLED, False),
        ({}, hn.REASON_LONG_RUNNING, True),
        ({}, "", True),
        ({}, None, True),
    ],
)
def test_notice_fact_holds(fields, reason, expected) -> None:
    assert hn.notice_fact_holds(_info(**fields), reason) is expected


@pytest.mark.asyncio
async def test_a_stopping_run_sends_nothing(clock) -> None:
    callback = AsyncMock(return_value=True)
    info = _info(user_stopped=True, done=False)

    sent = await hn.notify_parent(
        _manager_double(callback), info, hn.REASON_LONG_RUNNING, idle_secs=1, elapsed_secs=3600
    )

    assert sent is False
    callback.assert_not_awaited()
    assert info._health_notices == 0


@pytest.mark.asyncio
async def test_a_finished_run_sends_nothing() -> None:
    callback = AsyncMock(return_value=True)

    sent = await hn.notify_parent(
        _manager_double(callback),
        _info(done=True, stalled=True),
        hn.REASON_STALLED,
        idle_secs=1,
        elapsed_secs=1,
    )

    assert sent is False
    callback.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_notice_reaches_the_callback_with_the_run_and_the_text() -> None:
    callback = AsyncMock(return_value=True)
    info = _info(stalled=True)

    sent = await hn.notify_parent(
        _manager_double(callback), info, hn.REASON_STALLED, idle_secs=130, elapsed_secs=900
    )

    assert sent is True
    callback.assert_awaited_once()
    seen_info, text = callback.await_args.args
    assert seen_info is info
    assert text.startswith(hn.SUBAGENT_HEALTH_PREFIX)
    assert info._health_notices == 1


@pytest.mark.asyncio
async def test_the_gateway_is_told_which_fact_the_notice_states() -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager_double(callback)

    await hn.notify_parent(
        manager, _info(stalled=True), hn.REASON_STALLED, idle_secs=1, elapsed_secs=1
    )
    await hn.notify_parent(
        manager, _info(id="b2c3d4e5"), hn.REASON_LONG_RUNNING, idle_secs=1, elapsed_secs=1
    )

    assert [call.kwargs for call in callback.await_args_list] == [
        {"reason": "stalled"},
        {"reason": "long_running"},
    ]


def _queued_notice(run_id: str, reason: str, queue_id: str) -> dict:
    return {
        "id": queue_id,
        "content": "notice",
        "kind": "subagent_health_prompt",
        "meta": {"subagentHealth": {"id": run_id, "reason": reason}},
    }


def test_the_drain_drops_a_queued_notice_whose_fact_has_passed() -> None:
    """The entry waits for the slot's lock, and its child can end or stream again in that
    wait, so the drain reads the run again at its last point before the dequeue."""
    from kiro_crew.dashboard.chat_runner import _drop_stale_health_notices

    runs = {
        "still": _info(id="still", parent_session_key="dashboard:main", stalled=True),
        "resumed": _info(id="resumed", parent_session_key="dashboard:main", stalled=False),
        "ended": _info(id="ended", parent_session_key="dashboard:main", stalled=True, done=True),
        "stopping": _info(
            id="stopping", parent_session_key="dashboard:main", user_stopped=True, done=False
        ),
        "long": _info(id="long", parent_session_key="dashboard:main", stalled=False),
        "other": _info(id="other", parent_session_key="dashboard:elsewhere", stalled=True),
    }
    state = MagicMock()
    state.subagents.get = runs.get
    slot = MagicMock(key="main", linked_session_key="")
    slot._queue = [
        _queued_notice("still", "stalled", "q1"),
        _queued_notice("resumed", "stalled", "q2"),
        _queued_notice("ended", "stalled", "q3"),
        _queued_notice("long", "long_running", "q4"),
        _queued_notice("other", "stalled", "q5"),
        _queued_notice("gone", "long_running", "q6"),
        _queued_notice("stopping", "long_running", "q8"),
        {"id": "q7", "content": "a person's message", "kind": ""},
    ]
    slot.queue_remove_by_id = MagicMock(
        side_effect=lambda qid: slot._queue.remove(next(i for i in slot._queue if i["id"] == qid))
    )
    slot.messages = []

    _drop_stale_health_notices(state, slot)

    # Kept: a run still stalled, a long run still running, and what is not a notice.
    assert [item["id"] for item in slot._queue] == ["q1", "q4", "q7"]

    # A person's Stop landed while the notices waited: none of them starts a turn.
    slot._reports_held = True
    _drop_stale_health_notices(state, slot)

    assert [item["id"] for item in slot._queue] == ["q7"]


@pytest.mark.asyncio
async def test_a_second_notice_inside_the_minimum_gap_is_held_back(clock) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager_double(callback)
    info = _info(stalled=True)

    first = await hn.notify_parent(manager, info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1)
    second = await hn.notify_parent(manager, info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1)

    assert (first, second) == (True, False)
    assert callback.await_count == 1


@pytest.mark.asyncio
async def test_a_run_sends_at_most_its_cap_of_notices() -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager_double(callback)
    info = _info(stalled=True)

    for _ in range(hn.NOTICE_MAX_PER_RUN + 5):
        info._health_last_at = 0.0  # the gap is its own test; this one counts the cap
        await hn.notify_parent(manager, info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1)

    assert callback.await_count == hn.NOTICE_MAX_PER_RUN
    assert info._health_notices == hn.NOTICE_MAX_PER_RUN


@pytest.mark.asyncio
async def test_a_delivery_that_raises_never_propagates_and_waits_out_the_gap(clock) -> None:
    callback = AsyncMock(side_effect=RuntimeError("tab gone"))
    manager = _manager_double(callback)
    info = _info(stalled=True)

    sent = await hn.notify_parent(manager, info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1)
    again = await hn.notify_parent(manager, info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1)

    assert (sent, again) == (False, False)
    assert info._health_notices == 0, "only a delivered notice counts toward the cap"
    assert callback.await_count == 1, "an unreachable parent is not retried every sweep"


@pytest.mark.asyncio
async def test_a_callback_that_declines_is_reported_as_not_delivered() -> None:
    callback = AsyncMock(return_value=False)

    info = _info(stalled=True)

    sent = await hn.notify_parent(
        _manager_double(callback), info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=1
    )

    assert sent is False
    assert info._health_notices == 0


@pytest.mark.asyncio
async def test_a_declined_milestone_is_owed_and_sent_after_the_gap() -> None:
    callback = AsyncMock(side_effect=[False, True])
    manager = _manager_double(callback)
    info = _info()

    first = await hn.notify_run_milestone(manager, info, 3700)
    assert first is False
    assert info._health_milestones_passed == 0, "the milestone is still owed"
    info._health_last_at = 0.0  # the gap has passed
    second = await hn.notify_run_milestone(manager, info, 3800)

    assert second is True
    assert info._health_milestones_passed == 1


# ── run-time milestones ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_milestones_fall_at_one_hour_then_each_doubling() -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager_double(callback)
    info = _info()
    sent_at = []

    for elapsed in (3599, 3600, 3601, 7199, 7200, 14399, 14400):
        info._health_last_at = 0.0  # the gap is its own test
        if await hn.notify_run_milestone(manager, info, elapsed):
            sent_at.append(elapsed)

    assert sent_at == [3600, 7200, 14400]
    assert "has been running for 1h 00m" in callback.await_args_list[0].args[1]


@pytest.mark.asyncio
async def test_milestone_idle_excludes_a_forward_wall_clock_step(monkeypatch) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, hn)
    info = _info(
        last_activity=clock.time() - 3605,
        _last_activity_mono=clock.monotonic() - 5,
        _exec_started_mono=clock.monotonic() - 3600,
    )
    callback = AsyncMock(return_value=True)

    await hn.notify_run_milestone(_manager_double(callback), info, 3600)

    callback.assert_awaited_once()
    assert "Running 1h 00m, idle 5s," in callback.await_args.args[1]


@pytest.mark.asyncio
async def test_a_sweep_that_finds_several_milestones_passed_sends_one_notice() -> None:
    callback = AsyncMock(return_value=True)
    info = _info()

    sent = await hn.notify_run_milestone(_manager_double(callback), info, 8 * 3600 + 5)

    assert sent is True
    assert callback.await_count == 1
    assert info._health_milestones_passed == 4, "1h, 2h, 4h and 8h are all behind it"
    info._health_last_at = 0.0
    assert await hn.notify_run_milestone(_manager_double(callback), info, 9 * 3600) is False


# ── the reaper's two senders ─────────────────────────────────────────────────


def _manager(callback: object, **kwargs: object) -> SubagentManager:
    manager = SubagentManager(
        sessions=_mock_sessions(),
        ctx_builder=_mock_ctx_builder(),
        on_health_notice=callback,  # type: ignore[arg-type]
        is_yolo=lambda: True,
        **kwargs,  # type: ignore[arg-type]
    )
    manager._fire_event = AsyncMock()  # type: ignore[method-assign]
    return manager


@pytest.mark.asyncio
async def test_flagging_a_run_stalled_tells_its_parent_with_the_liveness_reading(
    monkeypatch,
) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, subagent_module)
    clock.install(monkeypatch, hn)
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    now = clock.time()
    info = _info(turns=1, last_activity=now - 200, _exec_paused_secs=3300.0)
    # The run carries its monotonic start stamp, so idle time is read on that clock.
    info._exec_started_mono = clock.monotonic() - 3600
    info._last_activity_mono = clock.monotonic() - 200
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_DEAD, "child exited")
    )

    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall("a1b2c3d4", info, now)

    assert info.stalled is True
    callback.assert_awaited_once()
    text = callback.await_args.args[1]
    assert "may be stuck" in text
    assert "Running 5m 00s, idle" in text
    assert f"Liveness check at {hn._clock(now)}: {VERDICT_DEAD}" in text.splitlines()


@pytest.mark.asyncio
async def test_stall_notice_is_delivered_even_if_credential_policy_raises(clock) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _info(turns=1, last_activity=clock.time() - 200)
    info._last_activity_mono = clock.monotonic() - 200
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_DEAD, "EVIDENCE_MARKER")
    )
    redact = Mock(side_effect=PlatformCompositionError("credential policy unavailable"))
    context = replace(current_context(), credentials=SimpleNamespace(redact=redact))

    with scoped_context(context), patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall(info.id, info, clock.time())

    assert info.stalled is True
    callback.assert_awaited_once()
    assert "EVIDENCE_MARKER" not in callback.await_args.args[1]
    redact.assert_not_called()


@pytest.mark.asyncio
async def test_a_stall_flagged_inside_the_gap_is_told_once_the_gap_has_passed(monkeypatch) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, subagent_module)  # the reaper's stall check reads this one
    clock.install(monkeypatch, hn)
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    flagged_at = clock.time()
    info = _info(turns=1, last_activity=flagged_at - 200, _exec_paused_secs=3300.0)
    info._exec_started_mono = clock.monotonic() - 3600
    info._last_activity_mono = clock.monotonic() - 200
    info._health_last_at = clock.monotonic()  # a notice went out a moment ago

    async def liveness_check_that_takes_30s(_info: SubagentInfo) -> tuple[str, str]:
        clock.advance(30)
        return VERDICT_DEAD, "child exited"

    manager._stall_verdict = liveness_check_that_takes_30s  # type: ignore[method-assign]

    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall("a1b2c3d4", info, flagged_at)

    assert info.stalled is True
    # The reading is dated when it returned, not when the sweep that asked began.
    read_at = flagged_at + 30
    assert info._stall_notice_owed == (VERDICT_DEAD, read_at)
    callback.assert_not_awaited()

    clock.advance(700)
    info._health_last_at = clock.monotonic() - hn.NOTICE_MIN_GAP_SECS - 1
    await manager._maybe_flag_stall("a1b2c3d4", info, clock.time())

    callback.assert_awaited_once()
    # The deferred notice still says what the liveness check found, and when.
    told = callback.await_args.args[1]
    assert f"Liveness check at {hn._clock(read_at)}: {VERDICT_DEAD}" in told.splitlines()
    assert "Running 17m 10s, idle" in told
    assert info._stall_notice_owed is None
    clock.advance(60)
    await manager._maybe_flag_stall("a1b2c3d4", info, clock.time())
    callback.assert_awaited_once()


@pytest.mark.asyncio
async def test_dependency_park_and_wake_separate_two_periods_of_silence(clock, monkeypatch) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _running(clock, 10)
    manager._agents[info.id] = info
    manager._running_count = 1
    signal = DependencySignal(
        kind=KIND_DEPENDENCY_UNAVAILABLE, dependency_scope="provider:test", source="test"
    )
    verdict = SimpleNamespace(outcome="wait", retry_at=clock.time() + 300, attempts=1)
    coordinator = SimpleNamespace(wait_deadline_secs=0, backoff_max_secs=0)
    monkeypatch.setattr(
        manager, "dependency_coordinator_async", AsyncMock(return_value=coordinator)
    )
    monkeypatch.setattr(
        type(manager._run_events), "_dependency_verdict", AsyncMock(return_value=verdict)
    )
    monkeypatch.setattr(manager, "_taskq_pump", MagicMock())
    monkeypatch.setattr(manager, "_drain_queue", MagicMock())

    async def grant_after_two_sweeps(run, **kwargs):
        assert run._slot_released and run._wait_record["state"] == WAITING_DEPENDENCY
        for seconds in (240, 60):
            clock.advance(seconds)
            await manager._maybe_flag_stall(run.id, run, clock.time())
        assert not run.stalled
        callback.assert_not_awaited()
        return manager._admission.resume_grant({"_resume_id": run.id})

    monkeypatch.setattr(manager, "_await_lane_resume", grant_after_two_sweeps)
    with patch("kiro_crew.subagent.record_slow_command"), patch("kiro_crew.subagent.sel"):
        assert await manager._yield_for_dependency(info, signal) is True
        await manager._maybe_flag_stall(info.id, info, clock.time())
        assert info._stall_suspect_at == 0.0
        clock.advance(121)
        await manager._maybe_flag_stall(info.id, info, clock.time())
        assert not info.stalled
        clock.advance(60)
        await manager._maybe_flag_stall(info.id, info, clock.time())
    assert info.stalled
    callback.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_in_place_stop_recovery_is_left_to_the_stall_check(clock, monkeypatch) -> None:
    manager = _manager(AsyncMock())
    info = _running(clock, 10)
    manager._agents[info.id] = info
    manager._running_count = 1
    monkeypatch.setattr(type(manager._admission), "taskq_store", lambda self: None)
    monkeypatch.setattr(manager, "_drain_queue", MagicMock())

    seen: list[bool] = []

    async def grant(run, **kwargs):
        assert run._slot_released and run._wait_record["state"] == WAITING_DEPENDENCY
        seen.append(hn.crew_owns_the_wait(run))
        return manager._admission.resume_grant({"_resume_id": run.id})

    monkeypatch.setattr(manager, "_await_lane_resume", grant)
    with patch("kiro_crew.subagent.sel"):
        assert await manager._yield_for_stop_recovery(
            info, SimpleNamespace(stop_reason=STOP_REASON_TOOL_STALL)
        )
    # Its record is a dependency wait the liveness oracle wrote, with no scheduled wake.
    assert seen == [False]


@pytest.mark.asyncio
async def test_fresh_activity_ends_a_stall_and_a_later_silence_is_told_afresh(clock) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _running(clock, 3600)
    info.stalled = True
    info._health_last_at = clock.monotonic()
    info._stall_notice_owed = (VERDICT_DEAD, clock.time())
    clock.advance(hn.NOTICE_MIN_GAP_SECS + 1)
    info.last_activity = clock.time()  # a path that stamps activity and leaves the flag
    info._last_activity_mono = clock.monotonic()

    await manager._maybe_flag_stall(info.id, info, clock.time())

    callback.assert_not_awaited()
    assert info._stall_notice_owed is None
    assert info.stalled is False
    manager._fire_event.assert_awaited_once_with("subagent_stalled", info, {"stalled": False})

    # The resumed prompt then goes silent: that stall is flagged and told on its own reading.
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_DEAD, "child exited again")
    )
    clock.advance(200)
    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall(info.id, info, clock.time())

    assert info.stalled is True
    callback.assert_awaited_once()
    assert (
        f"Liveness check at {hn._clock(clock.time())}: {VERDICT_DEAD}"
        in callback.await_args.args[1].splitlines()
    )


@pytest.mark.asyncio
async def test_output_during_an_owed_notice_keeps_stall_suspicion_clear(monkeypatch) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, subagent_module)
    clock.install(monkeypatch, hn)
    info = _info(
        turns=1,
        stalled=True,
        _exec_started_mono=clock.monotonic() - 3600,
        _last_activity_mono=clock.monotonic() - 200,
        _stall_suspect_at=clock.time() - 60,
        _stall_notice_owed=(VERDICT_DEAD, clock.time() - 60),
    )

    async def resume_during_delivery(run, text, *, reason):
        await manager._touch_activity(run)
        return False

    callback = AsyncMock(side_effect=resume_during_delivery)
    manager = _manager(callback, stall_idle_secs=120)
    manager._stall_verdict = AsyncMock(return_value=(subagent_module.VERDICT_UNKNOWN, ""))

    await manager._maybe_flag_stall(info.id, info, clock.time())

    callback.assert_awaited_once()
    assert info.stalled is False
    assert info._stall_suspect_at == 0.0
    manager._stall_verdict.assert_not_awaited()


@pytest.mark.asyncio
async def test_output_while_the_stalled_badge_goes_out_tells_the_parent_nothing(clock) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _info(turns=1, last_activity=clock.time() - 200)
    info._exec_started_mono = clock.monotonic() - 300
    info._last_activity_mono = clock.monotonic() - 200
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_DEAD, "child exited")
    )

    async def resume_while_the_badge_goes_out(etype: str, run: SubagentInfo, extra: dict) -> None:
        if extra.get("stalled") is True:
            await manager._touch_activity(run)

    manager._fire_event = AsyncMock(  # type: ignore[method-assign]
        side_effect=resume_while_the_badge_goes_out
    )
    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall("a1b2c3d4", info, clock.time())

    assert info.stalled is False
    assert info._stall_notice_owed is None
    callback.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_that_is_only_a_suspect_yet_tells_its_parent_nothing() -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    now = 1_000.0
    info = _info(turns=1, last_activity=now - 200)

    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall("a1b2c3d4", info, now)  # sweep 1: suspect only

    assert info.stalled is False
    callback.assert_not_awaited()


async def _one_reaper_sweep(manager: SubagentManager) -> None:
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch(
            "asyncio.sleep",  # flake-ok: the loop's one exit; nothing here waits on a clock
            AsyncMock(side_effect=[None, asyncio.CancelledError]),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await manager._reaper_loop()


def _running(clock: ManualClock, elapsed_secs: float) -> SubagentInfo:
    return _info(
        turns=1,
        last_activity=clock.time(),
        _last_activity_mono=clock.monotonic(),
        _exec_started_mono=clock.monotonic() - elapsed_secs,
    )


@pytest.mark.asyncio
async def test_a_reaper_sweep_tells_the_parent_when_a_run_passes_its_first_hour(clock) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, default_timeout=0)
    info = _running(clock, 3700)
    manager._agents[info.id] = info
    manager._force_reap = AsyncMock()  # type: ignore[method-assign]

    await _one_reaper_sweep(manager)

    callback.assert_awaited_once()
    assert "has been running for 1h 01m" in callback.await_args.args[1]
    manager._force_reap.assert_not_awaited()


@pytest.mark.asyncio
async def test_milestone_counts_only_execution_before_and_after_a_quota_wait(monkeypatch) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    for module in (hn, subagent_module, usage_limit_park):
        clock.install(monkeypatch, module)
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, default_timeout=0)
    info = _info(turns=1, _exec_started_mono=clock.monotonic())
    manager._agents[info.id] = info
    clock.advance(600)
    info._usage_limit_wait = True
    with usage_limit_park._execution_budget_paused(info):
        clock.advance(3300)
        await _one_reaper_sweep(manager)
        callback.assert_not_awaited()
    info._usage_limit_wait = False
    clock.advance(2999)
    info._last_activity_mono = clock.monotonic()
    await _one_reaper_sweep(manager)
    callback.assert_not_awaited()
    clock.advance(61)
    await _one_reaper_sweep(manager)
    callback.assert_awaited_once()
    assert "has been running for 1h 01m" in callback.await_args.args[1]
    assert "Running 1h 01m, idle" in callback.await_args.args[1]


def test_the_health_prompt_is_a_gateway_prompt_that_draws_as_its_own_inject_row() -> None:
    from kiro_crew.dashboard.chat_utils import (
        _SYSTEM_INJECTION_KINDS,
        GATEWAY_PROMPT_INJECT_KINDS,
        SUBAGENT_HEALTH_PROMPT_KIND,
    )

    assert GATEWAY_PROMPT_INJECT_KINDS[SUBAGENT_HEALTH_PROMPT_KIND] == "subagent_health"
    assert SUBAGENT_HEALTH_PROMPT_KIND in _SYSTEM_INJECTION_KINDS


def test_regenerate_refuses_a_health_notice_it_would_send_without_the_freshness_check() -> None:
    from kiro_crew.dashboard.chat_regenerate import _RERUN_INJECT_KINDS, _turn_opening_inject_kind

    row = {"role": "inject", "meta": {"injectKind": "subagent_health"}}

    assert _turn_opening_inject_kind(row) == "subagent_health", "it still opens a turn"
    assert "subagent_health" not in _RERUN_INJECT_KINDS
    assert {"workflow", "heartbeat", "synthesis"} <= _RERUN_INJECT_KINDS


def test_the_manager_keeps_no_notice_callback_unless_the_gateway_installs_one() -> None:
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())

    assert manager._on_health_notice is None
