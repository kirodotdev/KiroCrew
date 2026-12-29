"""A Crew API schedule run refused before its turn is dispatched: a refusal a retry can
clear (a 503 while the conversation records cannot be read) counts no failure, one a
retry cannot clear (a 404 for a deleted conversation) counts one failure on a recurring
schedule, so its auto-pause limit still stops it, and parks a one-shot with none counted.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    ASK,
    _call,
    _create,
    client,
    grants,
)

from kiro_crew.cron_service.model import _AUTO_PAUSE_THRESHOLD
from kiro_crew.dashboard.crew_api_schedule_runs import runs_of


async def _schedule_in_a_deleted_conversation(
    client, schedule: dict[str, Any]  # noqa: F811 -- the fixture's value
) -> str:
    """The job id of a schedule whose named conversation was then deleted."""
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    named = {**ASK, "schedule": schedule, "conversation": conversation["id"]}
    _, created = await _create(client, named)
    response, body = await _call(client, "DELETE", f"/v1/conversations/{conversation['id']}")
    assert response.status == 200, body
    return created["id"].removeprefix("sch_")


@pytest.mark.asyncio
async def test_five_timer_runs_refused_by_an_outage_before_dispatch_count_no_failure(
    client,  # noqa: F811
) -> None:
    # The conversation's record cannot be read, as in a short disk outage: each run is
    # refused (503) before its turn is dispatched, and a retry can clear that, so no run
    # counts a failure and the schedule is not paused. Sub-hourly, so a timer run waits
    # out no jitter.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    named = {**ASK, "schedule": {"every_secs": 60}, "conversation": conversation["id"]}
    _, created = await _create(client, named)
    job_id = created["id"].removeprefix("sch_")
    runs = runs_of(client.state)
    assert runs is not None
    record = runs.conversations._path(conversation["id"])
    saved = record.read_bytes()
    record.unlink()
    record.mkdir()  # reading it raises IsADirectoryError, an OSError
    crons = client.state.crons
    for _ in range(5):
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        job = crons.get_job(job_id)
        assert job.last_status == "error"
        assert "the records cannot be read" in job.last_error
        assert (job.consecutive_failures, job.enabled, job.auto_paused) == (0, True, False)
    assert client.turn.entered == []
    # The outage ends: the next run's turn is dispatched and completes.
    record.rmdir()
    record.write_bytes(saved)
    await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    job = crons.get_job(job_id)
    assert len(client.turn.entered) == 1
    assert job.last_status == "ok"
    assert (job.consecutive_failures, job.enabled) == (0, True)


@pytest.mark.asyncio
async def test_timer_runs_refused_for_a_deleted_conversation_still_pause_it_at_its_limit(
    client,  # noqa: F811
) -> None:
    # Kept on purpose: a retry meets the same refusal (404: no conversation), so each
    # refused run counts one failure and the schedule still pauses itself at its limit,
    # with the usual notice. Sub-hourly, so a timer run waits out no jitter.
    job_id = await _schedule_in_a_deleted_conversation(client, {"every_secs": 60})
    crons = client.state.crons
    notice = Mock()
    crons.set_auto_pause_alert(notice)
    for run in range(1, _AUTO_PAUSE_THRESHOLD + 1):
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        job = crons.get_job(job_id)
        assert job.last_status == "error"
        paused = run == _AUTO_PAUSE_THRESHOLD
        assert (job.consecutive_failures, job.enabled, job.auto_paused) == (
            run,
            not paused,
            paused,
        )
    notice.assert_called_once()
    _, streak, reason = notice.call_args.args
    assert (streak, reason) == (_AUTO_PAUSE_THRESHOLD, job.last_error)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_one_shot_refused_for_a_deleted_conversation_is_parked_with_no_failure(
    client,  # noqa: F811
) -> None:
    # A retry meets the same refusal, so the one-shot is not left due on every timer pass.
    job_id = await _schedule_in_a_deleted_conversation(client, {"at": int(time.time()) + 3600})
    crons = client.state.crons
    await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    job = crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures, job.enabled) == ("error", 0, False)
    assert client.turn.entered == []
