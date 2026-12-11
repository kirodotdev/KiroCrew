"""A one-shot's dashboard note says the job is not run again, so the dashboard offers Done.

A ``delete_after_run`` job is removed after a run that did not fail, so the note's
Acknowledge (which tells the job not to repeat an item in later runs) has nothing
to apply to. A failed one-shot is kept, and its note keeps Acknowledge, except a
reminder's: that note is the reminder itself.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from test_cron_dedup import _make_gateway, _make_job, _run_callback

from kiro_crew.cron import CronSchedule
from kiro_crew.slack import gateway

ONE_SHOT = {"schedule": CronSchedule(kind="at", at_ts=4102444800.0), "delete_after_run": True}
RECURRING = {"schedule": CronSchedule(kind="every", every_secs=3600)}


def _cron_metas(gw) -> list[dict]:
    calls = gw.dashboard_state.notify.call_args_list
    return [c.kwargs["meta"] for c in calls if c.args[0] == "cron"]


def _agent_run_metas(gw, **fields) -> list[dict]:
    _run_callback(gw, _make_job(**fields), stream_result="Time to call the vet")
    return _cron_metas(gw)


@pytest.mark.parametrize("fields, marked", [(ONE_SHOT, True), (RECURRING, False)])
def test_an_agent_result_note_is_marked_only_for_a_one_shot(fields, marked) -> None:
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    metas = _agent_run_metas(gw, **fields)
    assert len(metas) == 1
    assert metas[0].get("one_shot", False) is marked


def test_a_one_shot_slack_failure_warning_is_marked_too() -> None:
    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(side_effect=RuntimeError("slack down"))
    metas = _agent_run_metas(gw, **ONE_SHOT)
    assert len(metas) == 2
    assert all(m["one_shot"] is True for m in metas)


def test_a_failed_one_shot_note_keeps_acknowledge() -> None:
    def _refused(job, _tally):
        job.last_status = "error"
        return True

    gw = _make_gateway()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    with patch("kiro_crew.slack.gateway._apply_gate_verdict", _refused):
        metas = _agent_run_metas(gw, **ONE_SHOT)
    assert metas
    assert not any("one_shot" in m for m in metas)


@pytest.mark.asyncio
@pytest.mark.parametrize("fields, marked", [(ONE_SHOT, True), (RECURRING, False)])
async def test_a_reminder_note_is_marked_only_for_a_one_shot(fields, marked) -> None:
    gw = _make_gw_for_llm()
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(message="call the vet", notify_only=True, **fields)
    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
    assert _cron_metas(gw) == [{"job_id": job.id, **({"one_shot": True} if marked else {})}]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields, marked", [(ONE_SHOT, True), (RECURRING, False)])
async def test_a_script_result_note_is_marked_only_for_a_one_shot(fields, marked) -> None:
    gw = _make_gw_for_llm()
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(command="df -h", **fields)
    await gateway.GatewayOrchestrator._deliver_script_result(
        gw, job, "disk at 91%", to_session=False
    )
    (meta,) = _cron_metas(gw)
    assert meta.get("one_shot", False) is marked


@pytest.mark.asyncio
async def test_a_one_time_reminder_keeps_done_when_its_slack_send_fails_the_run() -> None:
    gw = _make_gw_for_llm()
    gw.slack = MagicMock()
    gw.slack.post_message = AsyncMock(side_effect=RuntimeError("slack down"))
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(message="call the vet", notify_only=True, channel="C1", **ONE_SHOT)
    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
    assert job.last_status == "error"
    assert _cron_metas(gw) == [{"job_id": job.id, "one_shot": True}]
