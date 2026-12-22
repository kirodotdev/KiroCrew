"""A Crew API schedule run that Cancel run stops is the schedule's last run.

The harness is ``test_crew_api_schedules``'s: a real ``CronService`` whose callback hands
the job to ``crew_api_schedule_runs.fire``, and a stand-in turn held until the test stops
it. Cancel run files the run's terminal record itself, so the stopped run writes its own
outcome (``CronService.record_crew_api_stop_async``), never over a later run's.
"""

from __future__ import annotations

import asyncio
import copy
import time

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import _call, _create, _item, _settled, client, grants  # noqa: F401

from kiro_crew.cron_service.execution import apply_run_record
from kiro_crew.dashboard.crew_api_schedules import served
from kiro_crew.testing.wait import default_timeout


@pytest.mark.asyncio
async def test_a_stopped_first_run_is_the_last_run(client) -> None:  # noqa: F811
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    client.turn.release = asyncio.Event()  # never set: only the cancel ends the turn
    response, started = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, started
    await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
    running = crons._claims[job_id].task
    assert running is not None
    assert await crons.cancel(job_id)
    await asyncio.wait({running}, timeout=default_timeout())
    assert running.done()
    last_run = (await _settled(client, created["id"]))["last_run"]
    assert (last_run["status"], last_run["response"]) == ("error", started["response"])


@pytest.mark.asyncio
async def test_a_stopped_run_never_replaces_a_later_runs_outcome(client) -> None:  # noqa: F811
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    response, first = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, first
    later = (await _settled(client, created["id"]))["last_run"]
    assert (later["status"], later["response"]) == ("ok", first["response"])
    job = crons.get_job(job_id)
    # A run claimed before that outcome was written, and stopped after it.
    claimed_at = job.crew_api_run_at - 1
    assert not await crons.record_crew_api_stop_async(job_id, "resp_stop", time.time(), claimed_at)
    assert (await _settled(client, created["id"]))["last_run"] == later
    # A record Cancel run froze before an outcome was written carries the run before it.
    frozen = copy.copy(job)
    frozen.crew_api_response, frozen.crew_api_run_at = "resp_before", claimed_at
    apply_run_record(job, frozen)
    assert served(job)["last_run"] == later


@pytest.mark.asyncio
async def test_a_stop_in_the_last_outcomes_tick_is_the_last_run(client) -> None:  # noqa: F811
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    response, first = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202, first
    await _settled(client, created["id"])
    # A clock that steps coarsely gives the next run's claim this outcome's stamp.
    claimed_at = crons.get_job(job_id).crew_api_run_at
    assert await crons.record_crew_api_stop_async(job_id, "resp_stop", claimed_at + 1, claimed_at)
    last_run = (await _settled(client, created["id"]))["last_run"]
    assert (last_run["status"], last_run["response"]) == ("error", "resp_stop")
