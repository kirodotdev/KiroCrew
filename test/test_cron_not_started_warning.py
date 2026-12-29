"""A scheduled run that ends before its turn starts logs one WARNING line.

The gateway's default log level (``agent.log_level``) is WARNING, so a run the
fire-time policy check refuses, a run whose check reached no verdict in time, a fire
deferred while a person's turn holds its session's batch, and a fire deferred while
its session is retained under another agent each say so in the log, with the job's
name, id and reason. A fire deferred while the gateway closes admission for a
restart stays at INFO. The host sign-in hold's rule (one line per held run that
writes a history row) is pinned in ``test_cron_host_sign_in_hold.py``.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from cron_gateway_integration_helpers import (
    _make_command_job,
    _make_gw_for_llm,
    _make_llm_job,
    _run_command_callback,
    _run_llm_callback,
)

from kiro_crew.executors import CronQueueTimeout
from kiro_crew.slack import gateway as gateway_module

_DENIED = "Error: scheduled jobs are turned off"


def _lines(caplog, job_id: str, level: int) -> list[str]:
    """The gateway's own lines at *level* that name ``(<job_id>)``; each test's job is its own."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == gateway_module.logger.name
        and r.levelno == level
        and f"({job_id})" in r.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["message", "command"])
async def test_a_fire_time_denial_logs_one_warning(caplog, kind) -> None:
    caplog.set_level(logging.INFO, logger=gateway_module.logger.name)
    gw = _make_gw_for_llm()
    if kind == "message":
        job = _make_llm_job(id="denied-message", name="denied-message", silent=True)
        with (
            patch("kiro_crew.slack.gateway.vet_job_at_fire_time", return_value=_DENIED),
            inline_cron_gate_pool(),
        ):
            _, stream = await _run_llm_callback(gw, job)
        stream.assert_not_awaited()
    else:
        job = _make_command_job(id="denied-command", name="denied-command")
        _, run = await _run_command_callback(gw, job, vet_reason=_DENIED)
        run.assert_not_called()

    assert job.fire_time_denied
    assert _lines(caplog, job.id, logging.WARNING) == [
        f"Cron '{job.name}' ({job.id}): blocked by policy: {_DENIED}"
    ]


@pytest.mark.asyncio
async def test_a_fire_time_check_that_never_got_a_worker_logs_one_warning(caplog) -> None:
    caplog.set_level(logging.INFO, logger=gateway_module.logger.name)
    job = _make_llm_job(id="starved-check", name="starved-check")
    starved = AsyncMock(side_effect=CronQueueTimeout(1.5))
    with (
        patch("kiro_crew.slack.gateway.run_in_cron_gate_pool", starved),
        patch("kiro_crew.slack.gateway.sel"),
    ):
        verdict = await gateway_module._await_cron_fire_time_gate(
            job, tool_name="cron_message_dispatch", tool_kind="cron_message"
        )

    assert verdict == (None, True) and job.run_never_started
    assert _lines(caplog, job.id, logging.WARNING) == [
        f"Cron '{job.name}' ({job.id}): not started: fire-time gate queued 1.50s, never ran"
    ]


@pytest.mark.asyncio
async def test_a_fire_deferred_for_a_persons_batch_logs_one_warning(caplog) -> None:
    caplog.set_level(logging.INFO, logger=gateway_module.logger.name)
    job = _make_llm_job(id="batch-deferred", name="batch-deferred")
    gw = SimpleNamespace(cron_svc=SimpleNamespace(run_trigger=lambda _id: "scheduled"))
    with patch(
        "kiro_crew.agent_sdk.kas_project_hooks.scheduled_turn_reprojects", return_value=True
    ):
        deferred = await gateway_module.GatewayOrchestrator._cron_batch_kind_defers(
            gw, job, f"cron:{job.id}", object(), reprojected=True
        )

    assert deferred and job.run_never_started
    assert _lines(caplog, job.id, logging.WARNING) == [
        f"Cron '{job.name}' ({job.id}): cron:{job.id} runs a person's batch; deferring this fire"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "again"),
    [(True, "It runs at its next time"), (False, "It is paused: run it again")],
)
async def test_a_fire_deferred_for_a_session_under_another_agent_logs_one_warning(
    caplog, enabled, again
) -> None:
    caplog.set_level(logging.INFO, logger=gateway_module.logger.name)
    gw = _make_gw_for_llm()
    job = _make_llm_job(id="agent-mismatch", name="agent-mismatch", enabled=enabled)
    with patch.object(gw, "_retained_session_agent_mismatch", return_value="other-agent"):
        _, stream = await _run_llm_callback(gw, job)

    stream.assert_not_awaited()
    assert job.run_never_started
    assert f"{again} once that session has ended." in job.last_error
    (line,) = _lines(caplog, job.id, logging.WARNING)
    assert line.startswith(
        f"Cron '{job.name}' ({job.id}): session retained under agent 'other-agent'"
    )


@pytest.mark.asyncio
async def test_a_fire_deferred_while_admission_is_closed_stays_at_info(caplog) -> None:
    caplog.set_level(logging.INFO, logger=gateway_module.logger.name)
    gw = _make_gw_for_llm()
    gw.sessions.admission_closed = True
    job = _make_llm_job(id="admission-closed", name="admission-closed", notify_only=True)

    await _run_llm_callback(gw, job)

    assert (job.last_error, job.run_never_started) == ("gateway admission is closed", True)
    own = [
        (r.levelno, r.getMessage())
        for r in caplog.records
        if r.name == gateway_module.logger.name and r.getMessage().startswith(f"Cron '{job.name}'")
    ]
    assert [text for level, text in own if level >= logging.WARNING] == []
    assert (logging.INFO, f"Cron '{job.name}': gateway admission is closed, deferring") in own
