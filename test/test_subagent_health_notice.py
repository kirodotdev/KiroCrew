"""A running sub-agent tells its parent when it stalls outside its own tool calls.

With no tool-call or wall-clock limit by default the parent model decides what a quiet
child needs, so the reaper sends it the facts (``subagent_manager/health_notice``) when it
flags a run stalled, unless it has a stored tool call or the liveness check read it as
working. A long run that is not stalled sends nothing. A notice is bounded per run and
never stops anything. The manager's ``on_health_notice`` callback is the gateway's delivery;
here it is a recorder.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, patch

import pytest
from subagent_helpers import _mock_ctx_builder, _mock_sessions

from kiro_crew import subagent as subagent_module
from kiro_crew.acp.liveness import ToolCallState
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_SUBAGENT_LIST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
)
from kiro_crew.agent_sdk.kas_subagent_runs import liveness_key
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import ToolHookResult
from kiro_crew.platform.context import PlatformCompositionError, current_context, scoped_context
from kiro_crew.providers.base import LLMProvider
from kiro_crew.subagent import (
    VERDICT_DEAD,
    VERDICT_STUCK_INPUT,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    SubagentInfo,
    SubagentManager,
)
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
#: A reason other than a stall: only the run's own state is read for it.
_OTHER = ""
#: The wait record of a park the dependency adapter reported, and of an in-place stop recovery.
_ADAPTER_PARK = {"state": WAITING_DEPENDENCY, "evidence_source": EVIDENCE_DEPENDENCY_ADAPTER}
_RECOVERY_PARK = {"state": WAITING_DEPENDENCY, "evidence_source": EVIDENCE_LIVENESS_ORACLE}


def _tool(is_shell: bool) -> ToolCallState:
    return ToolCallState(title="t", command="sleep 840" if is_shell else "{}", is_shell=is_shell)


_CALL_ID = "call-1"
_SHELL_TOOL = _tool(is_shell=True)
_MCP_TOOL = _tool(is_shell=False)
_READ_WORKING = (VERDICT_WORKING, 40.0)
_READ_DEAD = (VERDICT_DEAD, 40.0)
_READ_UNKNOWN = (VERDICT_UNKNOWN, 40.0)


def _store_tool(info: SubagentInfo, state: ToolCallState) -> None:
    info._tool_tracker.dispatch(_CALL_ID, state)


def _info(*, active_tool: ToolCallState | None = None, **overrides: object) -> SubagentInfo:
    info = SubagentInfo(id="a1b2c3d4", task="build the thing", agent="worker")
    for key, value in overrides.items():
        setattr(info, key, value)
    if active_tool is not None:
        _store_tool(info, active_tool)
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
    ("verdict", "liveness_lines"),
    [(VERDICT_DEAD, ["Liveness check at 00:00:40 UTC: dead"]), ("", [])],
    ids=["with-reading", "no-reading"],
)
def test_notice_contains_only_measured_facts_and_fixed_text(verdict, liveness_lines) -> None:
    markers = ("AGENT_MARKER", "TASK_MARKER", "TOOL_MARKER")
    info = _info(
        agent=markers[0], task=markers[1], last_tool=markers[2], tool_count=12, credits=3.25
    )

    text = hn.build_notice(
        info,
        idle_secs=125,
        elapsed_secs=3725,
        verdict=verdict,
        verdict_at=40.0 if verdict else None,
        now=45.0,
    )

    assert not any(marker in text for marker in markers)
    assert text.splitlines() == [
        "[Subagent health notice]",
        "Sub-agent `a1b2c3d4` has had no output for 2m 05s and may be stuck.",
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
    text = hn.build_notice(_info(), idle_secs=125, elapsed_secs=900, now=45.0)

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
        ({"done": True}, _OTHER, False),
        ({"_ending_claimed": True}, _OTHER, False),
        ({"_ending_claimed": True, "stalled": True}, hn.REASON_STALLED, False),
        ({"user_stopped": True}, _OTHER, False),
        ({"_reap_started": True}, _OTHER, False),
        ({"reaped": True}, _OTHER, False),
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
        ({"_slot_released": True, "_wait_record": _ADAPTER_PARK}, _OTHER, True),
        # A dependency record another source wrote (an in-place stop recovery) is not one.
        ({"stalled": True, "_slot_released": True, "_wait_record": _RECOVERY_PARK}, _STALL, True),
        # The record alone, with the slot still held, is not a park.
        ({"stalled": True, "_wait_record": _ADAPTER_PARK}, _STALL, True),
        (
            {"stalled": True, "_slot_released": True, "_wait_record": {"state": WAITING_CHILDREN}},
            hn.REASON_STALLED,
            True,
        ),
        ({"_usage_limit_wait": True}, _OTHER, True),
        ({"stalled": False}, hn.REASON_STALLED, False),
        # Waiting on its own tool call is not idle, whatever the tool or its reading.
        ({"stalled": True, "active_tool": _SHELL_TOOL}, _STALL, False),
        ({"stalled": True, "active_tool": _MCP_TOOL}, _STALL, False),
        (
            {"stalled": True, "active_tool": _SHELL_TOOL, "_stall_notice_owed": _READ_DEAD},
            _STALL,
            False,
        ),
        # The reading the flag was set on: `working` says the child is progressing.
        ({"stalled": True, "_stall_notice_owed": _READ_WORKING}, _STALL, False),
        ({"stalled": True, "_stall_notice_owed": _READ_DEAD}, _STALL, True),
        ({"stalled": True, "_stall_notice_owed": _READ_UNKNOWN}, _STALL, True),
        # A tool in flight or a working reading is about a stall; nothing else reads it.
        ({"active_tool": _SHELL_TOOL}, _OTHER, True),
        ({}, _OTHER, True),
        ({}, None, True),
    ],
)
def test_notice_fact_holds(fields, reason, expected) -> None:
    assert hn.notice_fact_holds(_info(**fields), reason) is expected


@pytest.mark.asyncio
async def test_a_stopping_run_sends_nothing(clock) -> None:
    callback = AsyncMock(return_value=True)
    info = _info(user_stopped=True, done=False, stalled=True)

    sent = await hn.notify_parent(
        _manager_double(callback), info, hn.REASON_STALLED, idle_secs=1, elapsed_secs=3600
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

    assert [call.kwargs for call in callback.await_args_list] == [{"reason": "stalled"}]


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
            id="stopping",
            parent_session_key="dashboard:main",
            user_stopped=True,
            done=False,
            stalled=True,
        ),
        "in_tool": _info(
            id="in_tool",
            parent_session_key="dashboard:main",
            stalled=True,
            active_tool=_SHELL_TOOL,
        ),
        "working": _info(
            id="working",
            parent_session_key="dashboard:main",
            stalled=True,
            _stall_notice_owed=_READ_WORKING,
        ),
        "other": _info(id="other", parent_session_key="dashboard:elsewhere", stalled=True),
    }
    state = MagicMock()
    state.subagents.get = runs.get
    slot = MagicMock(key="main", linked_session_key="")
    slot._queue = [
        _queued_notice("still", "stalled", "q1"),
        _queued_notice("resumed", "stalled", "q2"),
        _queued_notice("ended", "stalled", "q3"),
        _queued_notice("in_tool", "stalled", "q4"),
        _queued_notice("working", "stalled", "q9"),
        _queued_notice("other", "stalled", "q5"),
        _queued_notice("gone", "stalled", "q6"),
        _queued_notice("stopping", "stalled", "q8"),
        {"id": "q7", "content": "a person's message", "kind": ""},
    ]
    slot.queue_remove_by_id = MagicMock(
        side_effect=lambda qid: slot._queue.remove(next(i for i in slot._queue if i["id"] == qid))
    )
    slot.messages = []

    _drop_stale_health_notices(state, slot)

    # Kept: a run still stalled outside any tool call, and what is not a notice. Dropped
    # with the rest: a run that started a tool call, and one whose reading said working.
    assert [item["id"] for item in slot._queue] == ["q1", "q7"]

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


# ── the reaper's sender ──────────────────────────────────────────────────────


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


def _silent(
    clock: ManualClock, idle_secs: float, *, active_tool: ToolCallState | None = None
) -> SubagentInfo:
    """A run with no output for *idle_secs*, executing for an hour."""
    return _info(
        turns=1,
        last_activity=clock.time() - idle_secs,
        _last_activity_mono=clock.monotonic() - idle_secs,
        _exec_started_mono=clock.monotonic() - 3600,
        active_tool=active_tool,
    )


async def _two_sweeps(manager: SubagentManager, info: SubagentInfo, clock: ManualClock) -> None:
    """The reaper's stall check twice, a sweep apart: a non-wedged reading flags on the second."""
    with patch("kiro_crew.subagent.record_slow_command"):
        await manager._maybe_flag_stall(info.id, info, clock.time())
        clock.advance(60)
        await manager._maybe_flag_stall(info.id, info, clock.time())


@pytest.mark.asyncio
async def test_a_stall_the_liveness_check_read_as_working_wakes_no_parent(clock) -> None:
    """Past the suppression ceiling a `working` reading still flags the run, for the card's
    badge; the parent is not woken, then or on a later sweep."""
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _silent(clock, 9 * 60)
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_WORKING, "matched child alive")
    )

    await _two_sweeps(manager, info, clock)

    assert info.stalled is True
    manager._fire_event.assert_awaited_with(
        "subagent_stalled", info, {"stalled": True, "idle_secs": ANY}
    )
    callback.assert_not_awaited()
    clock.advance(hn.NOTICE_MIN_GAP_SECS + 1)
    await manager._maybe_flag_stall(info.id, info, clock.time())
    callback.assert_not_awaited()
    assert info._health_notices == 0


@pytest.mark.parametrize("verdict", [VERDICT_UNKNOWN, VERDICT_DEAD, VERDICT_STUCK_INPUT])
@pytest.mark.asyncio
async def test_a_run_inside_a_tool_call_is_not_idle_and_wakes_no_parent(clock, verdict) -> None:
    """A child in a long foreground command is waiting on it. Whatever the reading, the
    stall badge is the reaper's and a hung call is the tool-stall watchdog's: no notice."""
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _silent(clock, 9 * 60, active_tool=_tool(is_shell=True))
    manager._stall_verdict = AsyncMock(return_value=(verdict, "evidence"))  # type: ignore[method-assign]

    await _two_sweeps(manager, info, clock)

    assert info.stalled is True
    callback.assert_not_awaited()


@pytest.mark.parametrize("stored_call", [False, True], ids=["child-only", "with-own-call"])
@pytest.mark.asyncio
async def test_native_child_call_does_not_mask_the_stored_call_gate(clock, stored_call) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    own_tool = _tool(is_shell=False) if stored_call else None
    info = _silent(clock, 9 * 60, active_tool=own_tool)
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_UNKNOWN, "evidence")
    )
    manager._note_tool_dispatch(
        info,
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Child tool",
            tool_call_id="child-call",
            sub_session_id="native-child",
        ),
    )
    assert info._inflight_tool is not None
    assert info._tool_tracker.current_id == ""
    assert dict(info._active_tool_calls) == ({_CALL_ID: own_tool} if stored_call else {})

    await _two_sweeps(manager, info, clock)

    assert info.stalled is True
    if stored_call:
        callback.assert_not_awaited()
    else:
        callback.assert_awaited_once_with(info, ANY, reason=_STALL)


@pytest.mark.asyncio
async def test_a_silence_after_the_tool_call_returns_is_told(clock) -> None:
    """The same run, once its call has returned and it goes quiet with no tool in flight,
    is idle: that stall is told, on its own reading."""
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    info = _silent(clock, 9 * 60, active_tool=_tool(is_shell=True))
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_UNKNOWN, "evidence")
    )
    await _two_sweeps(manager, info, clock)
    callback.assert_not_awaited()

    manager._note_tool_result(
        info, AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=_CALL_ID, tool_status="completed")
    )
    assert not info._tool_tracker.any_active
    await manager._touch_activity(info)
    clock.advance(hn.NOTICE_MIN_GAP_SECS + 200)
    await _two_sweeps(manager, info, clock)

    callback.assert_awaited_once()
    assert "Liveness check at " in callback.await_args.args[1]
    assert callback.await_args.kwargs == {"reason": "stalled"}


@pytest.mark.parametrize("case", ["completed", "progress", "co-tenant", "unmatched", "handoff"])
@pytest.mark.asyncio
async def test_native_dispatch_roster_retires_only_matching_terminal_calls(clock, case) -> None:
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, stall_idle_secs=120)
    manager._stall_verdict = AsyncMock(return_value=(VERDICT_UNKNOWN, ""))
    manager._ctx_builder.hooks.on_tool_call.return_value = ToolHookResult.auto_approve()
    provider = MagicMock(spec=LLMProvider)
    provider.approve_tool.return_value = True
    provider.client = SimpleNamespace(backend=ACP_BACKEND_KAS)
    provider.context_usage_pct.return_value = 0.0
    provider.context_window_tokens.return_value = 0
    provider.context_used_tokens.return_value = 0
    provider.last_prompt_stats = None
    provider.mcp_session_report.return_value = None
    provider.settings_withheld_reason.return_value = ""
    manager._sessions.get_or_create.return_value = (provider, True, False)
    info = _info(execution_context=execution_for_store(""))
    call_id = "invoke_subagent_" + "x" * 4096
    dispatch_key = liveness_key(call_id)
    assert dispatch_key != call_id

    async def stream(*_args, **_kwargs):
        if case == "handoff":
            yield AcpEvent(kind=EVENT_TOOL_CALL, title="Read", tool_call_id="other-call")
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Sub-agent: worker",
            tool_call_id=call_id,
            request_id=1,
        )
        provider.approve_tool.assert_awaited_once_with(1)
        assert info._active_tool_calls[call_id] is info._inflight_tool
        yield AcpEvent(
            kind=EVENT_SUBAGENT_LIST,
            subagents=[
                {
                    "dispatch_call": "another-dispatch" if case == "unmatched" else dispatch_key,
                    "status": {"type": "in_progress" if case == "progress" else "completed"},
                }
            ],
            runtime_global=case == "co-tenant",
        )
        if case == "completed":
            assert info._inflight_tool is None
        elif case == "handoff":
            assert call_id not in info._active_tool_calls
            assert info._inflight_tool is info._active_tool_calls["other-call"]
        else:
            assert info._active_tool_calls[call_id] is info._inflight_tool

        clock.advance(200)
        await _two_sweeps(manager, info, clock)
        assert info.stalled is True
        if case == "completed":
            callback.assert_awaited_once_with(info, ANY, reason=_STALL)
        else:
            callback.assert_not_awaited()
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    provider.stream.side_effect = stream
    manager._log_spawned(info)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        await manager._run_inner(info, f"subagent:{info.id}")


@pytest.mark.parametrize("elapsed_hours", [1.02, 2.5, 8.1])
@pytest.mark.asyncio
async def test_a_long_run_that_is_not_stalled_wakes_no_parent(clock, elapsed_hours) -> None:
    """No run-time milestone notice: a run past one hour, or any doubling, that keeps
    streaming tells its parent nothing."""
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, default_timeout=0)
    info = _running(clock, elapsed_hours * 3600)
    manager._agents[info.id] = info
    manager._force_reap = AsyncMock()  # type: ignore[method-assign]

    await _one_reaper_sweep(manager)

    callback.assert_not_awaited()
    manager._force_reap.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_long_run_inside_a_tool_call_the_check_reads_as_working_wakes_no_parent(
    clock,
) -> None:
    """The owner's case: an hour-plus child inside one foreground command, read as working."""
    callback = AsyncMock(return_value=True)
    manager = _manager(callback, default_timeout=0, stall_idle_secs=120)
    info = _running(clock, 3700)
    _store_tool(info, _tool(is_shell=True))
    info.last_activity = clock.time() - 900
    info._last_activity_mono = clock.monotonic() - 900
    manager._agents[info.id] = info
    manager._force_reap = AsyncMock()  # type: ignore[method-assign]
    manager._stall_verdict = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_WORKING, "matched child alive")
    )

    with patch("kiro_crew.subagent.record_slow_command"):
        await _one_reaper_sweep(manager)
        clock.advance(60)
        await _one_reaper_sweep(manager)

    assert info.stalled is True
    callback.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_running_time_excludes_a_usage_limit_wait(monkeypatch) -> None:
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    for module in (hn, usage_limit_park):
        clock.install(monkeypatch, module)
    info = _info(turns=1, _exec_started_mono=clock.monotonic())
    clock.advance(600)
    with usage_limit_park._execution_budget_paused(info):
        clock.advance(3300)
        assert hn.active_run_secs(info, clock.monotonic()) == 600
    clock.advance(3060)

    assert hn.active_run_secs(info, clock.monotonic()) == 3660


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
