"""What a Crew API schedule does once its app's grant is paused, revoked or ended.

The harness is ``test_crew_api_schedules``'s.
"""

from __future__ import annotations

import asyncio
import errno
import time
from typing import Any, Literal

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    ASK,
    BOT,
    GRANT,
    OTHER_GRANT,
    _as_grant,
    _call,
    _create,
    _error,
    _item,
    _settled,
    client,
    grants,
)

from kiro_crew.cron_service.execution import run_parks_one_shot
from kiro_crew.dashboard import crew_api_auth, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import crew_api_schedules as schedules
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.testing.wait import async_wait_until, default_timeout


@pytest.mark.asyncio
async def test_a_grant_ended_another_way_loses_its_schedule_at_its_next_run(
    client,  # noqa: F811
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    del client.grants.rows[GRANT]  # expired, or the app revoked its own token
    assert await client.state.crons.run_job(job_id)
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_schedule_whose_grant_was_revoked_does_not_run_at_its_first_fire(
    client,  # noqa: F811
) -> None:
    # The revoke's cleanup ran before the create reached disk, so it removed nothing.
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    del client.grants.rows[GRANT]
    job = client.state.crons.get_job(job_id)
    assert await runs.fire(client.state, job, client.state.crons) is None
    assert client.turn.entered == []
    assert (job.last_status, job.fire_time_denied) == ("error", True)
    await async_wait_until(lambda: client.state.crons.get_job(job_id) is None)


@pytest.mark.asyncio
async def test_a_damaged_grant_fails_the_run_and_keeps_its_schedule(
    client,  # noqa: F811
    monkeypatch,
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")

    def unreadable(_grant_id: str) -> None:
        raise ValueError("damaged")

    monkeypatch.setattr(client.grants, "grant", unreadable)
    assert await client.state.crons.run_job(job_id)
    assert client.turn.entered == []
    await asyncio.gather(*runs.runs_of(client.state)._tasks)  # a removal is one of these
    job = client.state.crons.get_job(job_id)
    assert job is not None and job.last_error == "the app's access could not be read"


@pytest.mark.asyncio
async def test_a_paused_grant_skips_the_run_and_an_ended_one_fails_it(client) -> None:  # noqa: F811
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    assert await client.state.crons.run_job(job_id)
    assert client.turn.entered == []
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert client.state.crons.get_job(job_id).last_status is None
    client.grants.rows[GRANT]["status"] = la.ACTIVE
    client.grants.rows[GRANT]["bots"] = []
    assert await client.state.crons.run_job(job_id)
    assert client.turn.entered == []
    job = client.state.crons.get_job(job_id)
    assert (job.last_status, job.last_error) == ("error", "the app may no longer run this Bot")
    # The run is kept as failed, so its id reads why.
    response, kept = await _call(client, "GET", f"/v1/responses/{job.crew_api_response}")
    assert response.status == 200, kept
    assert kept["status"] == "failed"
    # Nor may the app run it now.
    response, body = await _call(client, "POST", _item(created["id"], run=True))
    _error(response, body, 404, "model_not_found")


@pytest.mark.asyncio
async def test_a_paused_grant_does_not_park_a_one_shot(client) -> None:  # noqa: F811
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job = client.state.crons.get_job(created["id"].removeprefix("sch_"))
    client.grants.rows[GRANT]["status"] = la.PAUSED
    assert await runs.fire(client.state, job, client.state.crons) == runs.GRANT_PAUSED_SKIP
    assert not run_parks_one_shot(job)
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_paused_one_shot_writes_one_history_row_while_it_waits(
    client,  # noqa: F811
) -> None:
    # A one-shot is retried on every timer pass while its grant is paused; only the
    # first skip writes a row to the history index that every job shares.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    crons = client.state.crons
    for _ in range(3):
        assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    rows, _total = await crons.get_history().get_job_history(job_id)
    assert len(rows) == 1
    # A person's own Run during the wait still writes its row.
    assert await crons.run_job(job_id)
    rows, _total = await crons.get_history().get_job_history(job_id)
    assert len(rows) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["scheduled", "manual"])
async def test_a_paused_one_shot_whose_history_row_was_lost_writes_it_on_the_next_skip(
    client, monkeypatch, first  # noqa: F811
) -> None:
    # The wait stays quiet only behind a row that was written: when the first skip's
    # append fails, a person's own Run included, the next skip writes the row instead.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    crons = client.state.crons
    history = crons.get_history()
    write = history._append_sync
    full = [OSError(errno.ENOSPC, "No space left on device")]

    def append_once_full(record: Any) -> None:
        if full:
            raise full.pop()
        write(record)

    monkeypatch.setattr(history, "_append_sync", append_once_full)
    if first == "manual":
        assert await crons.run_job(job_id)
    for _ in range(3):
        assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    rows, _total = await history.get_job_history(job_id)
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_a_removed_schedules_paused_wait_is_not_kept(client) -> None:  # noqa: F811
    # The paused-wait memory holds only live schedules: one removed while it waited
    # never fires again to clear its own entry, so the next write drops it.
    schedule_runs = runs.runs_of(client.state)
    schedule_runs.paused["gone0000"] = None
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    client.grants.rows[GRANT]["status"] = la.PAUSED
    crons = client.state.crons
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert set(schedule_runs.paused) == {job_id}


@pytest.mark.asyncio
async def test_a_revoke_deletes_the_grants_schedules(client) -> None:  # noqa: F811
    _, mine = await _create(client)
    _, others = await _create(client, headers=_as_grant(OTHER_GRANT))
    assert await schedules.remove_grant_schedules(client.state, GRANT) == 1
    assert client.state.crons.get_job(mine["id"].removeprefix("sch_")) is None
    assert client.state.crons.get_job(others["id"].removeprefix("sch_")) is not None


class _CountedLock(asyncio.Lock):
    """``create_lock``, counting each ask for it."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    async def acquire(self) -> Literal[True]:
        self.asked += 1
        return await super().acquire()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["waiting for the lock", "writing"])
async def test_a_create_racing_a_revoke_leaves_no_schedule_of_the_grant(
    client, monkeypatch, when  # noqa: F811
) -> None:
    crons = client.state.crons
    lock = _CountedLock()
    monkeypatch.setattr(runs.runs_of(client.state), "create_lock", lock)
    entered, go = asyncio.Event(), asyncio.Event()
    add = crons.add_job_async

    async def held_add(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await go.wait()
        return await add(*args, **kwargs)

    if when == "writing":
        monkeypatch.setattr(crons, "add_job_async", held_add)
        create = asyncio.ensure_future(_create(client))
        await asyncio.wait_for(entered.wait(), timeout=default_timeout())
    else:
        await lock.acquire()
        create = asyncio.ensure_future(_create(client))
        # Past every check that reads the grant: it asked for the lock.
        await async_wait_until(lambda: lock.asked == 2)
    del client.grants.rows[GRANT]  # the owner revoked it
    asked = lock.asked
    cleanup = asyncio.ensure_future(schedules.remove_grant_schedules(client.state, GRANT))
    # Done, or waiting for the lock.
    await async_wait_until(lambda: cleanup.done() or lock.asked > asked)
    if when == "writing":
        go.set()
    else:
        lock.release()
    response, body = await asyncio.wait_for(create, timeout=default_timeout())
    await asyncio.wait_for(cleanup, timeout=default_timeout())
    if when == "writing":
        # Judged before the revoke: made, then deleted by the cleanup.
        assert response.status == 201, body
    else:
        _error(response, body, 401, "token_revoked")
    assert crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["delete", "revoke"])
async def test_a_removed_schedule_ends_its_run_in_flight(client, how) -> None:  # noqa: F811
    client.turn.release = asyncio.Event()  # never set: only a cancel ends the turn
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    response, _ = await _call(client, "POST", _item(created["id"], run=True))
    assert response.status == 202
    await asyncio.wait_for(client.turn.started.wait(), timeout=default_timeout())
    assert client.state.crons.is_running(job_id)
    if how == "delete":
        response, deleted = await _call(client, "DELETE", _item(created["id"]))
        assert response.status == 200, deleted
    else:
        assert await schedules.remove_grant_schedules(client.state, GRANT) == 1
    assert client.state.crons.get_job(job_id) is None
    await async_wait_until(lambda: not client.state.crons.is_running(job_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("promised", [False, True])
async def test_a_paused_grant_preserves_the_last_completed_run(
    client, promised  # noqa: F811
) -> None:
    _, created = await _create(client)
    job_id = created["id"].removeprefix("sch_")
    assert await client.state.crons.run_job(job_id)
    completed = (await _settled(client, created["id"]))["last_run"]
    assert completed["status"] == "ok"
    assert completed["response"].startswith("resp_")
    assert completed["at"] > 0
    client.grants.rows[GRANT]["status"] = la.PAUSED
    response_id = client.state._crew_api_schedule_runs.expect(job_id) if promised else None
    assert await client.state.crons.run_job(job_id)
    assert len(client.turn.entered) == 1
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert (await _settled(client, created["id"]))["last_run"] == completed
    if response_id is not None:
        response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
        assert response.status == 200, kept
        assert kept["error"]["message"] == runs.GRANT_PAUSED_SKIP


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "taken, status, code",
    [
        ("scopes", 403, "insufficient_scope"),
        ("entitlements", 403, "entitlement_required"),
        ("bots", 404, "model_not_found"),
    ],
)
async def test_a_create_that_waited_for_the_lock_is_judged_by_what_its_grant_holds_then(
    client, monkeypatch, taken, status, code  # noqa: F811
) -> None:
    lock = _CountedLock()
    monkeypatch.setattr(runs.runs_of(client.state), "create_lock", lock)
    await lock.acquire()
    create = asyncio.ensure_future(_create(client))
    await async_wait_until(lambda: lock.asked == 2)
    row = client.grants.rows[GRANT]
    row[taken] = [held for held in row[taken] if held == "bots:chat"]
    lock.release()
    response, body = await asyncio.wait_for(create, timeout=default_timeout())
    _error(response, body, status, code)
    assert client.state.crons.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("asked", ["create", "run"])
async def test_a_refusal_for_a_bot_taken_away_meanwhile_is_that_the_bot_is_not_there(
    client, monkeypatch, asked, taken  # noqa: F811
) -> None:
    """The create finds no place left, the run finds one running: by then the Bot the
    schedule runs is not in the grant."""
    _, created = await _create(client)
    row, held = client.grants.rows[GRANT], runs.runs_of(client.state)

    def _take() -> None:
        if taken:
            row["bots"] = []

    if asked == "create":
        monkeypatch.setattr(schedules, "GRANT_SCHEDULES_MAX", 1)
        listed = client.state.crons.list_jobs_async

        async def _listed(**kwargs: Any) -> Any:
            _take()
            return await listed(**kwargs)

        monkeypatch.setattr(client.state.crons, "list_jobs_async", _listed)
        response, body = await _create(client)
        kept = (403, "schedule_limit_reached")
    else:

        def _running(_job_id: str, _response_id: str) -> None:
            _take()

        monkeypatch.setattr(held, "expect", _running)
        response, body = await _call(client, "POST", _item(created["id"], run=True))
        kept = (409, "schedule_running")
    _error(response, body, *((404, "model_not_found") if taken else kept))


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["create", "run"])
async def test_a_grant_paused_as_its_bot_is_asked_for_is_one_refusal(
    client, monkeypatch, asked  # noqa: F811
) -> None:
    """A paused grant holds no Bot. The answer is the pause, whose judgement writes the
    ``denied`` row, and no second row names a missing Bot."""
    _, created = await _create(client)
    paused = []

    async def _judged(request: Any, *_args: Any, **_kwargs: Any) -> Any:
        if not paused:
            return None
        return contract_error(403, "grant_paused", "paused", request_id_for(request))

    def _paused_then_asked(*_args: Any) -> Any:
        paused.append(True)
        raise crew_api_grant_turn.TurnRefused(404, "model_not_found", "no such Bot")

    monkeypatch.setattr(crew_api_auth, "credential_refusal", _judged)
    monkeypatch.setattr(crew_api_grant_turn, "admit", _paused_then_asked)
    client.sel.reset_mock()
    if asked == "create":
        response, body = await _create(client)
    else:
        response, body = await _call(client, "POST", _item(created["id"], run=True))
    _error(response, body, 403, "grant_paused")
    seen = [call.kwargs for call in client.sel.log_api_access.call_args_list]
    assert [row["error"] for row in seen if row["outcome"] == "denied"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("found", ["served", "missing", "unreadable", "not_a_run"])
async def test_a_run_read_is_judged_by_its_entitlement_whatever_was_found(
    client, monkeypatch, found, taken  # noqa: F811
) -> None:
    """The owner takes ``schedules.manage`` away, and leaves the scope, during the read."""
    row = client.grants.rows[GRANT]
    only = _as_grant(scopes="schedules:manage bots:chat")
    if found == "not_a_run":
        _, turn = await _call(client, "POST", "/v1/responses", {"model": BOT, "input": "Hi"})
        response_id = turn["id"]
    else:
        _, created = await _create(client, headers=only)
        _, started = await _call(client, "POST", _item(created["id"], run=True), {}, only)
        await _settled(client, created["id"], headers=only)
        response_id = started["response"]
    row["scopes"] = ["schedules:manage", "bots:chat"]
    conversations = client.app[CONVERSATIONS_KEY]
    kept_turn = conversations.kept_turn

    def _taken_meanwhile(*args: Any) -> Any:
        if taken:
            row["entitlements"] = []
        if found == "unreadable":
            raise OSError("private detail")
        return None if found == "missing" else kept_turn(*args)

    monkeypatch.setattr(conversations, "kept_turn", _taken_meanwhile)
    response, body = await _call(client, "GET", f"/v1/responses/{response_id}", headers=only)
    if taken:
        _error(response, body, 403, "entitlement_required")
        assert body["error"]["entitlement"] == "schedules.manage"
    elif found == "served":
        assert (response.status, body["id"]) == (200, response_id)
    else:
        status, code = {
            "missing": (404, "not_found"),
            "unreadable": (503, "instance_unavailable"),
            "not_a_run": (403, "insufficient_scope"),
        }[found]
        _error(response, body, status, code)
