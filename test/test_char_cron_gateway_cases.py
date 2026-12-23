"""Characterization: the gateway's cron callback cases the event-routing matrix found unpinned.

Event-routing plan, matrix ``cron.md`` (rows CR-91, CR-96, CR-112). The callback is
the real one ``_init_cron`` builds (the ``test_cron_host_sign_in_hold`` harness), run
under the real ``CronService._execute`` where the outcome the service records is the
point. Only the fire-time gate's pool and the agent turn itself are stand-ins.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from test_cron_host_sign_in_hold import _gateway_callback

from kiro_crew import bot_pause
from kiro_crew.cron import CronJob, CronService
from kiro_crew.slack import gateway

_DENIAL = "Error: cron scheduling blocked by governance policy: disabled"


async def _execute(gw, job: CronJob, tmp_path) -> AsyncMock:
    """Run *job* once through ``CronService._execute`` on the gateway's callback."""
    service = CronService(base_dir=tmp_path)
    async with _gateway_callback(gw) as (on_job, stream, _command):
        service._on_job = on_job
        await service._execute(job)
    return stream


@pytest.mark.asyncio
async def test_a_message_jobs_fire_time_denial_neither_counts_nor_resets(tmp_path) -> None:
    """CR-91: a message job the fire-time gate denies keeps its failure streak as it was.

    The message arm records the denial (``fire_time_denied``, ``last_status="error"``)
    and calls no ``record_failure`` (``cron_fire.py:393``); ``_execute`` then sees an
    error and calls no ``record_success`` either, so a streak of 2 stays 2.
    """
    gw, job = _make_gw_for_llm(), _make_llm_job()
    gw._alert_cron_failure = AsyncMock(return_value=True)
    job.consecutive_failures = 2
    with patch("kiro_crew.mcp_cron._vet_cron_capability_governance", return_value=_DENIAL):
        stream = await _execute(gw, job, tmp_path)
    gw.sessions.get_or_create.assert_not_awaited()
    stream.assert_not_awaited()
    assert (job.last_status, job.fire_time_denied) == ("error", True)
    assert "governance" in (job.last_error or "")
    assert job.consecutive_failures == 2
    assert job.enabled is True
    gw._alert_cron_failure.assert_awaited_once()
    assert gw._alert_cron_failure.await_args.kwargs.get("denied") is True


@pytest.mark.asyncio
async def test_a_paused_bot_skips_a_message_job_and_keeps_its_previous_outcome(
    tmp_path,
) -> None:
    """CR-96: a paused Bot's message job is skipped: no turn, no count, no reset.

    ``_skips_for_paused_bot`` marks the run skipped before any dispatch
    (``cron_fire.py:248``); ``_execute`` restores the previous outcome and calls no
    ``record_success``, so a streak of 3 and the last ``ok`` both stand.
    """
    gw, job = _make_gw_for_llm(), _make_llm_job(persistent_session=False)
    gw._alert_cron_failure = AsyncMock(return_value=True)
    job.last_status, job.last_error, job.consecutive_failures = "ok", None, 3
    with patch("kiro_crew.slack.gateway._skips_for_paused_bot", AsyncMock(return_value=True)):
        stream = await _execute(gw, job, tmp_path)
    gw.sessions.get_or_create.assert_not_awaited()
    stream.assert_not_awaited()
    gw._alert_cron_failure.assert_not_awaited()
    assert job.run_skipped is True
    assert (job.last_status, job.last_error) == ("ok", None)
    assert job.consecutive_failures == 3
    assert job.last_result == bot_pause.PAUSED_SKIP


@pytest.mark.asyncio
async def test_a_slack_delivery_goes_through_the_gateways_own_client_and_names_no_account() -> None:
    """CR-112: a job's Slack post uses whichever Slack client the delivering gateway holds.

    Finding: the owner design's compatibility table says "Keep the same account,
    channel and thread". A ``CronJob`` stores the channel and thread but no account or
    workspace (``cron_service/model.py:185``), and delivery posts through the
    gateway's one ``self.slack`` (``cron_delivery.py:343``, ``cron_delivery.py:563``),
    so the account is whatever the gateway running the job signed in as.
    """
    stored = {f.name for f in dataclasses.fields(CronJob)}
    assert {"channel", "thread_ts"} <= stored
    # The Kiro account whose usage limit held the job, as a digest: no delivery reads it.
    stored -= {"usage_hold_account"}
    assert not {n for n in stored if any(k in n for k in ("account", "team", "workspace"))}

    job = _make_llm_job(name="sim", message="post the status", notify_only=True)
    job.channel, job.thread_ts = "C1", "1700000000.000100"
    clients = []
    for _ in range(2):  # two gateways signed in as different accounts
        gw = _make_gw_for_llm()
        gw.slack = MagicMock()
        gw.slack.post_message = AsyncMock(return_value="1700000001.000200")
        gw._deliver_cron_to_channel = AsyncMock(return_value=False)
        await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
        clients.append(gw.slack)
    for client in clients:
        channel, text, thread = client.post_message.await_args.args
        assert (channel, thread) == ("C1", "1700000000.000100")
        assert "post the status" in text
