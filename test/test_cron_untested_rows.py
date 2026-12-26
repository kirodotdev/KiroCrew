"""Cron rules that no other test pins on its own.

Each test pins the current behaviour, so a change that moves cron onto the
inbox path goes red if it changes one of these rules. Rows are named by their
id in the trigger design's behaviour table:

* CR-R5: a silent or empty reminder records success and delivers nothing.
* CR-A16: a cron run asks for its session without ``wait_if_busy=False``, so a
  busy session makes the run wait for that turn.
* CR-C5: a command's non-zero exit is the error ``command failed (exit_code=N)``
  and counts toward auto-pause.
* CR-A47: the result goes to the origin channel first, and to Slack only when
  that delivery was not confirmed.
* CR-A38: a chat's own Trust or YOLO does not reach a job the chat creates.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job, _run_llm_callback
from slack_gateway_cron_exec_coverage_helpers import _blind_sel, _cron_cb, _job, _make_orchestrator
from test_cron_channel_delivery import DISCORD_CONVERSATION, _discord_orch
from test_cron_channel_delivery import _job as _origin_job
from test_cron_channel_delivery import _run_result_leg, _sent, _slack_double, _transport

from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.slack import gateway


@pytest.fixture
def _cron_home(_floor_monkeypatch, tmp_path):
    """The cron store and the cron tools write under this test's own directory."""
    _floor_monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    _floor_monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    return tmp_path


# ── CR-R5: a silent or empty reminder ──


@pytest.mark.parametrize(
    "fields",
    [{"message": "   "}, {"message": "stand up", "silent": True}],
    ids=["empty", "silent"],
)
@pytest.mark.asyncio
async def test_a_silent_or_empty_reminder_succeeds_and_delivers_nothing(fields):
    gw = _make_gw_for_llm()
    gw.slack = MagicMock(post_message=AsyncMock(return_value="1.1"), open_dm=AsyncMock())
    gw._deliver_cron_to_channel = AsyncMock(return_value=True)
    job = _make_llm_job(name="standup", notify_only=True, **fields)

    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)

    gw.dashboard_state.notify.assert_not_called()
    gw._deliver_cron_to_channel.assert_not_awaited()
    gw.slack.post_message.assert_not_awaited()
    gw.slack.open_dm.assert_not_awaited()
    assert (job.last_status, job.last_error, job.consecutive_failures) == ("ok", "", 0)


# ── CR-A16: a busy session makes the run wait ──


@pytest.mark.usefixtures("_cron_home")
@pytest.mark.asyncio
async def test_a_cron_run_waits_for_a_busy_session_instead_of_failing():
    """The waiting itself is the allocator's default (``wait_if_busy=True``, pinned in
    test_session_get_or_create.py); this pins that the cron run keeps that default,
    so its wait counts against the run's own time limit instead of failing at once."""
    gw = _make_gw_for_llm()
    job = _make_llm_job()

    result, _stream = await _run_llm_callback(gw, job)

    assert result == "Agent response here"
    calls = gw.sessions.get_or_create.await_args_list
    assert calls, "the run never asked for its session"
    for call in calls:
        assert call.args[0] == f"cron:{job.id}"
        assert call.kwargs.get("wait_if_busy", True) is True


# ── CR-C5: a command's non-zero exit ──


@pytest.mark.asyncio
async def test_a_commands_non_zero_exit_is_named_and_counts_toward_auto_pause():
    orch = _make_orchestrator()
    job = _job(command="false", auto_pause_after_failures=1)
    result = {"status": "error", "output": "partial output", "exit_code": 3}

    async with _cron_cb(orch, sel_obj=_blind_sel(), command_result=result) as cb:
        assert await cb(job) == "partial output"

    assert job.last_status == "error"
    assert job.last_error == "command failed (exit_code=3)"
    assert job.consecutive_failures == 1
    assert (job.auto_paused, job.enabled) == (True, False)


@pytest.mark.asyncio
async def test_a_commands_non_zero_exit_with_no_output_has_its_own_error():
    """Main differs from the row's wording here: with no output the error names the
    status, not the exit code. It still counts."""
    orch = _make_orchestrator()
    job = _job(command="false")
    result = {"status": "error", "output": "  ", "exit_code": 3}

    async with _cron_cb(orch, sel_obj=_blind_sel(), command_result=result) as cb:
        assert await cb(job) is None

    assert job.last_error == "non-ok status with no output (status=error)"
    assert job.consecutive_failures == 1


@pytest.mark.asyncio
async def test_a_cached_shell_refusal_is_not_counted_again():
    orch = _make_orchestrator()
    job = _job(command="false")
    result = {
        "status": "error",
        "output": "shell refused",
        "exit_code": 126,
        "shell_refusal_cached": True,
    }

    async with _cron_cb(orch, sel_obj=_blind_sel(), command_result=result) as cb:
        await cb(job)

    assert job.last_error == "command failed (exit_code=126)"
    assert job.consecutive_failures == 0


# ── CR-A47: origin channel first, Slack only if that was not confirmed ──


@pytest.mark.asyncio
async def test_a_confirmed_channel_delivery_stands_slack_down():
    slack = _slack_double()
    orch, tr = _discord_orch(slack=slack)
    job = _origin_job()

    assert await _run_result_leg(orch, job, result="3 new issues") == "3 new issues"

    assert tr.send_message.await_args.args[0] == DISCORD_CONVERSATION
    assert "3 new issues" in _sent(tr)
    slack.post_blocks.assert_not_awaited()
    slack.post_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unconfirmed_channel_delivery_falls_back_to_the_creators_slack_dm():
    slack = _slack_double()
    orch, tr = _discord_orch(slack=slack, transport=_transport(proactive=False))
    job = _origin_job()

    await _run_result_leg(orch, job, result="3 new issues")

    tr.send_message.assert_not_awaited()
    slack.post_blocks.assert_awaited_once()
    assert slack.post_blocks.await_args.args[0] == "D_OWNER"


@pytest.mark.asyncio
async def test_a_job_with_its_own_slack_channel_skips_the_origin_channel():
    """Main differs from the row's wording here: a channel the job names wins over the
    origin, so the origin leg is not tried at all."""
    slack = _slack_double()
    orch, tr = _discord_orch(slack=slack)
    job = _origin_job(channel="C_PINNED")

    await _run_result_leg(orch, job, result="3 new issues")

    tr.send_message.assert_not_awaited()
    slack.post_blocks.assert_awaited_once()
    assert slack.post_blocks.await_args.args[0] == "C_PINNED"


# ── CR-A38: a chat's own Trust or YOLO is not the job's ──


class _ChatOn:
    """A dashboard state whose one person's chat is on *mode* for itself only."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.slot = SimpleNamespace(key="chat-1")

    def is_yolo_active(self) -> bool:
        return self.mode == "yolo"

    def yolo_reaches(self, slot: Any, **_kw: Any) -> bool:
        # A chat's own YOLO reaches its chat, never work no chat is behind.
        return slot is self.slot


@pytest.mark.parametrize("mode", ["yolo", "trust"])
def test_a_chats_own_trust_or_yolo_does_not_reach_a_job_it_creates(_cron_home, monkeypatch, mode):
    from kiro_crew import mcp_cron
    from kiro_crew.cron_service import owner_grant, run_mode
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.mcp_caller import CallerContext, set_current_caller

    state = _ChatOn(mode)
    monkeypatch.setattr(
        answering_mode,
        "owners_chat",
        lambda key, _state=None: (state, state.slot) if key == "dashboard:chat-1" else (None, None),
    )
    monkeypatch.setattr(
        answering_mode, "chat_trusts", lambda slot, granted=False: state.mode == "trust"
    )
    # The chat is a person's, not a Bot's: the test home holds no Bot's record for it.
    assert answering_mode.of_session(state, "dashboard:chat-1").mode == mode

    set_current_caller(CallerContext(session_key="dashboard:chat-1", session_type="dashboard"))
    try:
        added = mcp_cron._call_tool_inner("cron_add", {"name": "r", "message": "go", "every": 120})
    finally:
        set_current_caller(None)
    assert "Added job" in added, added
    svc = CronService(base_dir=_cron_home)
    job = svc.get_job(added.split()[2])
    assert job is not None
    assert (job.approval_mode, job.owner_member_id, job.owner_approval_mode) == ("", "", "")

    key = f"cron:{job.id}"
    job_mode = run_mode.JobMode(svc, job, lambda of: owner_grant.fire_approval_mode(of, None, None))
    run_mode.begin(key, job_mode)
    try:
        assert answering_mode.of_session(state, key).mode == ""
    finally:
        run_mode.end(key, job_mode)


def test_a_job_on_its_own_trust_still_reads_trust_on_its_own_turn():
    """The inverse of CR-A38, so the test above cannot pass by reading nothing."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard import answering_mode

    job = CronJob(
        id="ab12cd34",
        name="j",
        message="m",
        schedule=CronSchedule(kind="every", every_secs=600),
        approval_mode="auto",
    )
    key = f"cron:{job.id}"
    scheduler = SimpleNamespace(get_job=lambda job_id: job if job_id == job.id else None)
    job_mode = run_mode.JobMode(scheduler, job, lambda of: getattr(of, "approval_mode", ""))
    run_mode.begin(key, job_mode)
    try:
        assert answering_mode.of_session(_ChatOn(""), key).mode == "trust"
    finally:
        run_mode.end(key, job_mode)
