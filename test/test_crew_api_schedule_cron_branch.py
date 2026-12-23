"""The gateway's cron callback hands a Crew API schedule to its own run path.

The callback is the real one ``_init_cron`` builds, through the harness of
``test_cron_host_sign_in_hold``: only the fire-time gate's pool and the generic turn
(session acquire, stream) are stand-ins. ``crew_api_schedule_runs.fire`` is replaced, so
these tests show which jobs reach it and which gates run first; what a run does is
``test_crew_api_schedules``'s.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import _call, _create, _item, _settled, client, grants  # noqa: F401
from test_cron_host_sign_in_hold import (  # noqa: F401
    _EXPIRED,
    _fire,
    _gateway_callback,
    _Identity,
    install_identity,
)

from kiro_crew.cron import CronService
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard.crew_api_schedules import served
from kiro_crew.slack import gateway


async def _execute(gw, job, tmp_path) -> None:
    service = CronService(base_dir=tmp_path)
    async with _gateway_callback(gw) as (on_job, _stream, _command):
        service._on_job = on_job
        await service._execute(job)


@pytest.mark.asyncio
async def test_a_schedule_of_the_crew_api_runs_as_its_own_turn() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag("grt_0123456789abcdef")
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        result, stream, _ = await _fire(gw, job)
    assert result == "Done."
    fire.assert_awaited_once_with(gw.dashboard_state, job, gw.cron_svc)
    # The generic cron turn did not run.
    gw.sessions.get_or_create.assert_not_awaited()
    stream.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_schedule_turn_tells_the_owner_and_a_skip_does_not() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)

    async def failed(_state, job, _svc):
        job.last_status, job.last_error = "error", "the engine failed"
        job.record_failure()

    with patch.object(runs, "fire", failed):
        result, _, _ = await _fire(gw, job)
    assert result is None
    gw._alert_cron_failure.assert_awaited_once_with(job, "the engine failed", uncounted=False)

    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)
    with patch.object(runs, "fire", AsyncMock(return_value=runs.GRANT_PAUSED_SKIP)):
        await _fire(gw, job)
    gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cannot_clear", [True, False])
async def test_an_uncounted_refusal_tells_the_owner_only_with_refusal_cannot_clear_set(
    cannot_clear: bool,
) -> None:
    # A refusal before dispatch that counted no failure and was not busy (a 500 or 503,
    # or a one-shot's deleted conversation) sets ``refusal_cannot_clear`` and tells its
    # owner; a busy conversation clears on a retry and tells nothing. The callback counts
    # no failure.
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    gw._alert_cron_failure = AsyncMock(return_value=True)

    async def refused(_state, job, _svc):
        job.last_status, job.last_error = "error", "no such conversation"
        job.run_never_started, job.refusal_cannot_clear = True, cannot_clear

    with patch.object(runs, "fire", refused):
        result, _, _ = await _fire(gw, job)
    assert (result, job.consecutive_failures) == (None, 0)
    if cannot_clear:
        gw._alert_cron_failure.assert_awaited_once_with(job, "no such conversation", uncounted=True)
    else:
        gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_any_other_job_keeps_the_generic_turn() -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = "app:notely"
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        await _fire(gw, job)
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_expired_host_sign_in_holds_a_schedule_too(
    install_identity, tmp_path  # noqa: F811
) -> None:
    install_identity(_Identity(_EXPIRED))
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with patch.object(runs, "fire", fire):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert served(job)["last_run"] == previous
    # A run that never started, not a skip: its history row reads why.
    assert job.run_never_started and not job.run_skipped


@pytest.mark.asyncio
async def test_a_fire_time_refusal_clears_the_previous_response(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert job.crew_api_response == ""
    assert job.crew_api_run_at > previous["at"]
    assert served(job)["last_run"] == {"at": int(job.crew_api_run_at), "status": "error"}


@pytest.mark.asyncio
async def test_a_fire_time_refusal_of_a_manual_run_names_no_response(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    schedule_runs = runs.ScheduleRuns(store=MagicMock(), conversations=MagicMock())
    setattr(gw.dashboard_state, runs.RUNS_ATTR, schedule_runs)
    promised = schedule_runs.expect(job.id)
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    # No Response exists under the promised id yet, so last_run names none.
    assert served(job)["last_run"] == {"at": int(job.crew_api_run_at), "status": "error"}
    # Left for the route's settle, which keeps the failed Response under it.
    assert schedule_runs.promised == {job.id: promised}


@pytest.mark.asyncio
async def test_a_fire_time_refusal_writes_a_denied_audit_row(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    service = CronService(base_dir=tmp_path)
    with (
        patch.object(runs, "fire", AsyncMock(return_value="Done.")),
        patch(
            "kiro_crew.slack.gateway._await_cron_fire_time_gate",
            AsyncMock(return_value=("refused", False)),
        ),
    ):
        async with _gateway_callback(gw) as (on_job, _stream, _command):
            # The harness stands in the gateway's SEL; this test reads what it got.
            audit = gateway.sel.return_value
            service._on_job = on_job
            await service._execute(job)
    denied = [
        c.kwargs
        for c in audit.log_tool_invocation.call_args_list
        if c.kwargs.get("tool_name") == "cron_message_dispatch"
    ]
    assert denied == [
        {
            "session_key": f"cron:{job.id}",
            "tool_name": "cron_message_dispatch",
            "tool_kind": "cron_message",
            "outcome": "denied",
        }
    ]


@pytest.mark.asyncio
async def test_a_paused_bot_preserves_the_last_completed_run(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}
    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch(
            "kiro_crew.slack.gateway._skips_for_paused_bot",
            AsyncMock(return_value=True),
        ),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert job.run_skipped
    assert served(job)["last_run"] == previous


@pytest.mark.asyncio
async def test_a_starved_gate_preserves_the_last_completed_run(tmp_path) -> None:
    gw, job = _make_gw_for_llm(), _make_llm_job()
    job.created_by = runs.owner_tag(None)
    job.crew_api_response = "resp_old"
    job.crew_api_run_at = 1234.0
    job.crew_api_status = job.last_status = "ok"
    previous = served(job)["last_run"]
    assert previous == {"at": 1234, "status": "ok", "response": "resp_old"}

    async def starved(job, **_kwargs):
        job.last_status = "error"
        job.run_never_started = True
        return None, True

    fire = AsyncMock(return_value="Done.")
    with (
        patch.object(runs, "fire", fire),
        patch("kiro_crew.slack.gateway._await_cron_fire_time_gate", starved),
    ):
        await _execute(gw, job, tmp_path)
    fire.assert_not_awaited()
    assert served(job)["last_run"] == previous
    # A run that never started, not a skip: its history row reads why.
    assert job.run_never_started and not job.run_skipped


@pytest.mark.asyncio
async def test_a_run_that_raises_keeps_a_failed_response_under_its_id(
    client, monkeypatch  # noqa: F811
) -> None:
    async def broken_judge(job):
        raise RuntimeError("boom")

    monkeypatch.setattr(runs, "_judge", broken_judge)
    _, created = await _create(client)
    response, started = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, started
    schedule = await _settled(client, created["id"])
    assert schedule["last_run"]["response"] == started["response"]
    assert schedule["last_run"]["status"] == "error"
    response, kept = await _call(client, "GET", f"/v1/responses/{started['response']}")
    assert response.status == 200, kept
    assert (kept["status"], kept["error"]["message"]) == ("failed", runs.RUN_FAILED)
