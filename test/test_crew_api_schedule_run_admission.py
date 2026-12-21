"""Fair admission charges a person's Run of a Crew API schedule to them, not to automation.

The harness is ``test_crew_api_schedules``'s, with fair admission's two entry points
replaced by recorders, so the budget each run is admitted under can be read.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    AS_OWNER,
    ASK,
    OWNER_MODEL,
    _call,
    _create,
    _item,
    _settled,
    client,
    grants,
)

from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.shared_crew import admission_gate
from kiro_crew.shared_crew.contracts import Principal
from kiro_crew.shared_crew.turn_gate import mark_admitted


@pytest.mark.asyncio
async def test_a_run_now_is_admitted_under_its_caller_and_a_timer_run_under_automation(
    client, monkeypatch  # noqa: F811
) -> None:
    admitted: list[str] = []
    bound: list[str] = []

    async def admit(coro: Any, **kwargs: Any) -> Any:
        admitted.append(kwargs["budget_key"])
        with mark_admitted("work-1"):
            task = asyncio.ensure_future(coro)
        return await task

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    gate.installed_service = lambda: SimpleNamespace(
        bind_session=lambda _key, budget, _root: bound.append(budget)
    )
    monkeypatch.setattr(runs, "admission_gate", gate)

    _, asked = await _create(client, {**ASK, "model": OWNER_MODEL}, headers=AS_OWNER)
    response, started = await _call(client, "POST", _item(asked["id"], run=True), headers=AS_OWNER)
    assert response.status == 202, started
    await _settled(client, asked["id"], headers=AS_OWNER)
    # An app's own credential starts none of a person's work: its Run stays on automation.
    _, apps = await _create(client)
    response, started = await _call(client, "POST", _item(apps["id"], run=True))
    assert response.status == 202, started
    await _settled(client, apps["id"])
    # A one-shot: a recurring schedule's timer claim waits out a random delay first.
    _, timed = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = timed["id"].removeprefix("sch_")
    await client.state.crons._run_claimed_manual(
        job_id, client.state.crons._claim_run(job_id, "scheduled")
    )
    # The harness's stand-in for token auth publishes no actor, so the owner's budget
    # is the Unknown one, which a POST /v1/responses of theirs is charged to as well.
    automation = admission_gate.AUTOMATION_PRINCIPAL.id
    expected = [Principal.unknown().id, automation, automation]
    assert admitted == expected
    assert bound == expected
