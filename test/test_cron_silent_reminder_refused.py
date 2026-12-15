"""A reminder (``notify_only``) cannot also be ``silent``.

``silent`` suppresses a job's automatic delivery and leaves notifying to the
agent's own ``send_message``. A reminder runs no agent, so a silent reminder
reaches nobody, and ``_deliver_cron_reminder`` then records the run as ``ok``.
The spec says a reminder run "is a success only once a leg delivered". A
one-shot silent reminder is consumed by that run without ever being seen.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm

from kiro_crew.cron import CronService


@pytest.fixture(autouse=True)
def _isolate(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    _floor_monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
    _floor_monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:reminder-slot")


async def _deliveries(job) -> tuple[int, str | None]:
    """Fire *job*'s reminder through the gateway; count every leg that carried it."""
    from kiro_crew.slack import gateway

    gw = _make_gw_for_llm()
    gw.slack = MagicMock()
    gw.slack.post_message = AsyncMock(return_value="111.1")
    gw._deliver_cron_to_channel = AsyncMock(return_value=True)
    await gateway.GatewayOrchestrator._deliver_cron_reminder(gw, job)
    legs = (
        gw.dashboard_state.notify.call_count
        + gw.slack.post_message.call_count
        + gw._deliver_cron_to_channel.call_count
    )
    return legs, job.last_status


@pytest.mark.asyncio
async def test_cron_add_refuses_a_silent_reminder():
    from kiro_crew.mcp_cron import _call_tool_inner

    reply = _call_tool_inner(
        "cron_add",
        {
            "name": "stretch",
            "message": "Stand up and stretch",
            "delay": 600,
            "notify_only": True,
            "silent": True,
        },
    )
    job = next((j for j in CronService().list_jobs() if j.name == "stretch"), None)
    if job is not None:
        legs, status = await _deliveries(job)
        pytest.fail(
            f"cron_add answered {reply[:60]!r} for a silent one-shot reminder; its fire "
            f"delivered it on {legs} legs (bell, channel, Slack) and recorded the run "
            f"as {status!r}"
        )
    assert reply.startswith("Error")
    assert "notify_only" in reply and "silent" in reply


@pytest.mark.asyncio
async def test_an_update_cannot_make_a_reminder_silent():
    svc = CronService()
    job = svc.add_job(name="r", message="Water the plants", every_secs=86400, notify_only=True)
    legs, status = await _deliveries(job)
    assert (legs, status) == (2, "ok")  # the bell and the channel leg

    try:
        svc.update_job(job.id, silent=True)
    except ValueError as exc:
        assert "notify_only" in str(exc) and "silent" in str(exc)
    stored = CronService().get_job(job.id)
    legs, status = await _deliveries(stored)
    assert stored.silent is False, (
        f"update stored silent=True on a reminder; its next fire delivered it on "
        f"{legs} legs and recorded the run as {status!r}"
    )
    assert legs == 2


def test_a_silent_message_job_and_a_plain_reminder_still_save():
    svc = CronService()
    assert svc.add_job(name="s", message="check", every_secs=3600, silent=True).silent
    assert svc.add_job(name="n", message="hi", every_secs=3600, notify_only=True).notify_only
