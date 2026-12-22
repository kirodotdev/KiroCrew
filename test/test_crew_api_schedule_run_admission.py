"""A Crew API schedule run and fair admission: whose budget it takes, and what a wait does.

A person's Run of a schedule is charged to them, not to automation, and a run that
waits for admission is judged again when it gets in. The harness is
``test_crew_api_schedules``'s, with fair admission's entry points replaced by stand-ins.
"""

from __future__ import annotations

import asyncio
import gc
import time
import warnings
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    AS_OWNER,
    ASK,
    BOT,
    OWNER_MODEL,
    _call,
    _create,
    _item,
    _settled,
    client,
    grants,
)

from kiro_crew.cron_service.execution import run_parks_one_shot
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


@pytest.mark.asyncio
async def test_a_fair_admission_refusal_leaves_a_one_shot_queued(
    client, monkeypatch  # noqa: F811
) -> None:
    # A full or expired admission queue started nothing: the one-shot stays enabled
    # and due, counts no failure, and its turn is never entered.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew.admission import ReasonCode

    async def refuse(coro: Any, **_kwargs: Any) -> Any:
        coro.close()
        raise admission_gate.AdmissionRefused(SimpleNamespace(reason=ReasonCode.CREW_ACTIVE_LIMIT))

    monkeypatch.setattr(admission_gate, "admit_and_run", refuse)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        gc.collect()
    # The refused run built no turn, so no coroutine was left unawaited.
    assert not [w for w in caught if "never awaited" in str(w.message)]
    job = crons.get_job(job_id)
    assert job.enabled and not run_parks_one_shot(job)
    assert job.consecutive_failures == 0
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_an_admitted_run_binds_its_turns_session_to_the_admitted_root(
    client, monkeypatch  # noqa: F811
) -> None:
    # Admitted under the cron key, the turn runs on a session of its own: that
    # session is bound to the same root and budget, so a subagent the turn starts is
    # charged to the root and holds it.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew.turn_gate import mark_admitted

    bound: list[tuple[str, str, str]] = []
    service = SimpleNamespace(bind_session=lambda *args: bound.append(args))

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        with mark_admitted("work-1"):
            task = asyncio.ensure_future(coro)
        return await task

    # Only the schedule run path sees the fake service; every other reader keeps
    # the real one (fair admission off).
    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    gate.installed_service = lambda: service
    monkeypatch.setattr(runs, "admission_gate", gate)
    # A one-shot: a recurring schedule's timer claim waits out a random delay first.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    await client.state.crons._run_claimed_manual(
        job_id, client.state.crons._claim_run(job_id, "scheduled")
    )
    assert [(key.startswith("cron:"), root) for key, _budget, root in bound] == [(False, "work-1")]
    assert bound[0][1] == admission_gate.AUTOMATION_PRINCIPAL.id


@pytest.mark.asyncio
async def test_a_policy_turned_off_while_the_run_waits_for_admission_refuses_it(
    client, monkeypatch  # noqa: F811
) -> None:
    # The fire-time gate ran before the wait: the check is made again once admitted,
    # so a cron policy turned off meanwhile starts no turn and counts no failure.
    from cron_gate_pool_stub import run_gate_inline

    from kiro_crew import executors, mcp_cron

    monkeypatch.setattr(executors, "run_in_cron_gate_pool", run_gate_inline)
    monkeypatch.setattr(
        mcp_cron, "vet_job_at_fire_time", lambda job: "Error: cron scheduling blocked"
    )
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    job = client.state.crons.get_job(job_id)
    assert client.turn.entered == []
    assert (job.last_status, job.consecutive_failures) == ("error", 0)
    assert "cron scheduling blocked" in (job.last_error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("promised", [False, True])
async def test_a_bot_paused_while_the_run_waits_for_admission_skips_it(
    client, monkeypatch, promised  # noqa: F811
) -> None:
    # The paused-Bot skip ran before the wait: it is made again once admitted, so a
    # pause made meanwhile starts no turn, counts no failure and keeps the last run.
    from kiro_crew import bot_pause, crew_pause
    from kiro_crew.shared_crew import admission_gate

    pause_in_wait = paused = False
    # As the admission service does, an admitted run that raises is settled as failed.
    failed: list[BaseException] = []

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        nonlocal paused
        paused = pause_in_wait
        try:
            return await coro
        except BaseException as exc:
            failed.append(exc)
            raise

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    monkeypatch.setattr(crew_pause, "paused_roots", lambda: ["member-reviewer"] if paused else [])
    monkeypatch.setattr(bot_pause, "paused_bot_for_job", lambda _job, _cfg: BOT if paused else "")
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    completed = (await _settled(client, created["id"]))["last_run"]
    assert completed["status"] == "ok"
    # Still never started while the skip is saved: a deadline there counts no failure.
    unstarted_in_save: list[bool] = []
    real_keep_refused = runs._keep_refused

    async def keep_refused(*args: Any, **kwargs: Any) -> Any:
        unstarted_in_save.append(client.state.crons.get_job(job_id).run_never_started)
        return await real_keep_refused(*args, **kwargs)

    monkeypatch.setattr(runs, "_keep_refused", keep_refused)
    pause_in_wait = True
    response_id = client.state._crew_api_schedule_runs.expect(job_id) if promised else None
    assert await client.state.crons.run_job(job_id)
    assert unstarted_in_save == ([True] if promised else [])
    assert len(client.turn.entered) == 1
    assert client.fired[-1] == bot_pause.PAUSED_SKIP
    assert failed == []
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("ok", 0)
    assert (await _settled(client, created["id"]))["last_run"] == completed
    if response_id is not None:
        response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
        assert response.status == 200, kept
        assert kept["error"]["message"] == bot_pause.PAUSED_SKIP


@pytest.mark.asyncio
async def test_a_one_shot_waiting_for_admission_reads_as_never_started(
    client, monkeypatch  # noqa: F811
) -> None:
    # A wake deadline that cancels the wait must not consume a one-shot that never
    # dispatched: the marker is set for the wait and cleared once admitted.
    from types import SimpleNamespace

    from kiro_crew.shared_crew import admission_gate

    seen: list[bool] = []

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        seen.append(job.run_never_started)
        return await coro

    gate = SimpleNamespace(
        **{name: getattr(admission_gate, name) for name in dir(admission_gate)},
    )
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    job = client.state.crons.get_job(job_id)
    audited: list[bool] = []
    real_audit = runs._audit

    async def audit(*args: Any, **kwargs: Any) -> Any:
        audited.append(job.run_never_started)
        return await real_audit(*args, **kwargs)

    monkeypatch.setattr(runs, "_audit", audit)
    assert await runs.fire(client.state, job, client.state.crons) is not None
    # Still unstarted through the preparation after admission, cleared at dispatch.
    assert seen == [True] and audited and all(audited)
    assert job.run_never_started is False


@pytest.mark.asyncio
async def test_a_run_with_every_session_place_taken_counts_no_failure(
    client, monkeypatch  # noqa: F811
) -> None:
    """Off, as main: the run is refused at ``MAX_LIVE_SLOTS`` and nothing ran."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    monkeypatch.setattr(runs, "MAX_LIVE_SLOTS", client.state.live_slot_count())

    assert await client.state.crons.run_job(job_id)

    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.consecutive_failures) == ("error", 0)
    assert "too many sessions are live" in job.last_error
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_with_the_fabric_on_a_run_past_the_session_ceiling_still_runs(
    client, monkeypatch  # noqa: F811
) -> None:
    """The live-session ceiling only guards memory, so it is lifted where chats share
    (``live_slot_cap``), as it is for a ``POST /v1/responses`` turn."""
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    monkeypatch.setattr(runs, "MAX_LIVE_SLOTS", client.state.live_slot_count())

    assert await client.state.crons.run_job(job_id)

    assert client.state.crons.get_job(job_id).last_status == "ok"
    assert len(client.turn.entered) == 1
