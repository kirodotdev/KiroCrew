"""``POST /v1/crew/schedules/{schedule_id}/run`` with an ``Idempotency-Key``: one key starts
at most one run, when a save fails and when the gateway stops included.

The key and the id of the run's Response are on disk before the run is claimed. The
harness is ``test_crew_api_schedules``'s; a restart is a new key store over the same
directory, with nothing this process remembered of its manual runs.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    AS_OWNER,
    ASK,
    GRANT,
    OWNER_MODEL,
    _as_grant,
    _call,
    _create,
    _error,
    _item,
    _settled,
    client,
    grants,
)

from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import crew_api_schedules as schedules
from kiro_crew.testing.wait import async_wait_until, await_until

KEY = {idempotency.HEADER: "run-1"}


async def _run(client: Any, schedule_id: str, headers: Any = None) -> Any:  # noqa: F811
    sent = _as_grant() if headers is None else headers
    return await _call(client, "POST", _item(schedule_id, run=True), {}, {**sent, **KEY})


async def _ended(client: Any, schedule_id: str, headers: Any = None) -> Any:  # noqa: F811
    """The schedule once its run is over and its id has left memory: the
    claim is released before the run's task ends, and a retry in between is answered 202
    from that id."""
    row = await _settled(client, schedule_id, headers)
    await async_wait_until(lambda: not runs.runs_of(client.state).accepted)
    return row


async def _run_unanswered(client: Any, schedule_id: str, headers: Any = None) -> int:  # noqa: F811
    """The status of a keyed run whose 500 is the web server's own, with no JSON body."""
    sent = {**(_as_grant() if headers is None else headers), **KEY}
    response = await client.post(_item(schedule_id, run=True), json={}, headers=sent)
    return response.status


def _keys(client: Any) -> idempotency.IdempotencyStore:  # noqa: F811
    return client.app[idempotency.STORE_KEY]


def _restart(client: Any) -> None:  # noqa: F811
    client.app._state[idempotency.STORE_KEY] = idempotency.IdempotencyStore(
        directory=_keys(client)._dir()
    )
    schedule_runs = runs.runs_of(client.state)
    client.app["state"]._crew_api_schedule_runs = runs.ScheduleRuns(
        schedule_runs.store, schedule_runs.conversations
    )


def _no_answer(monkeypatch: Any) -> None:
    """The next run is claimed, and then its request ends with no answer."""
    real, cut = schedules._audit, []

    async def audit(request: Any, op: str, resources: str, error: str = "") -> None:
        if "response=" in resources and not cut:
            cut.append(resources)
            raise RuntimeError("no answer")
        await real(request, op, resources, error)

    monkeypatch.setattr(schedules, "_audit", audit)


def _during_the_key_write(client: Any, monkeypatch: Any, act: Any) -> None:  # noqa: F811
    """*act* runs on the loop once, while the key is being written."""
    real, done = idempotency.keep_first, []

    async def keep_first(request: Any, result_id: str | None = None) -> None:
        await real(request, result_id)
        if not done:
            done.append(True)
            await act()

    monkeypatch.setattr(idempotency, "keep_first", keep_first)


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("by_app", [True, False])
async def test_a_key_whose_run_got_no_answer_names_that_run(
    client, monkeypatch, by_app, restarted  # noqa: F811
) -> None:
    headers = _as_grant() if by_app else AS_OWNER
    _, created = await _create(
        client, {**ASK, **({} if by_app else {"model": OWNER_MODEL})}, headers
    )
    _no_answer(monkeypatch)
    assert await _run_unanswered(client, created["id"], headers) == 500
    row = await _ended(client, created["id"], headers)
    if restarted:
        _restart(client)
    again, body = await _run(client, created["id"], headers)
    await _ended(client, created["id"], headers)
    assert len(client.fired) == 1, "the key ran the schedule a second time"
    assert (again.status, body) == (
        202,
        {"schedule": created["id"], "response": row["last_run"]["response"]},
    )


@pytest.mark.asyncio
async def test_a_result_that_was_not_saved_starts_no_second_run_after_a_restart(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    store = _keys(client)
    real = store.save

    def save(caller: str, key: str, record: dict[str, Any]) -> None:
        if record["kind"] == idempotency.BODY:
            raise OSError("disk full")
        real(caller, key, record)

    monkeypatch.setattr(store, "save", save)
    first, one = await _run(client, created["id"])
    assert first.status == 202, one
    await _ended(client, created["id"])
    _restart(client)
    again, two = await _run(client, created["id"])
    await _ended(client, created["id"])
    assert len(client.fired) == 1, "the key ran the schedule a second time"
    assert (again.status, two) == (202, one)


@pytest.mark.asyncio
async def test_a_key_that_cannot_be_saved_starts_no_run_and_stays_free(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    with monkeypatch.context() as broken:
        broken.setattr(_keys(client), "save", Mock(side_effect=OSError("disk full")))
        response, body = await _run(client, created["id"])
        _error(response, body, 503, "instance_unavailable")
    assert not client.state.crons.is_running(created["id"].removeprefix("sch_"))
    assert client.fired == [] and runs.runs_of(client.state).promised == {}
    again, two = await _run(client, created["id"])
    assert again.status == 202, two
    row = await _ended(client, created["id"])
    assert (len(client.fired), row["last_run"]["response"]) == (1, two["response"])


@pytest.mark.asyncio
async def test_a_retry_names_a_run_that_has_not_reached_its_turn(
    client, monkeypatch  # noqa: F811
) -> None:
    """Taken by its run and not yet running a turn, the id is in no other record."""
    gate, judging, real = asyncio.Event(), asyncio.Event(), runs._judge

    async def judge(job: Any) -> Any:
        judging.set()
        await gate.wait()
        return await real(job)

    monkeypatch.setattr(runs, "_judge", judge)
    _, created = await _create(client)
    _no_answer(monkeypatch)
    assert await _run_unanswered(client, created["id"]) == 500
    await await_until(judging, what="the judgement of the first run")
    again, body = await _run(client, created["id"])
    assert again.status == 202, body
    gate.set()
    row = await _ended(client, created["id"])
    assert (len(client.fired), row["last_run"]["response"]) == (1, body["response"])
    assert runs.runs_of(client.state).accepted == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["deleted", "unreadable"])
async def test_a_retry_whose_first_run_cannot_be_read_says_so_and_runs_nothing(
    client, monkeypatch, lost  # noqa: F811
) -> None:
    _, created = await _create(client)
    _no_answer(monkeypatch)
    assert await _run_unanswered(client, created["id"]) == 500
    row = await _ended(client, created["id"])
    store = runs.runs_of(client.state).store
    if lost == "deleted":
        store.discard(row["last_run"]["response"])
        response, body = await _run(client, created["id"])
        _error(response, body, 404, "idempotency_result_gone")
    else:
        with monkeypatch.context() as broken:
            broken.setattr(store, "load", Mock(side_effect=OSError("disk")))
            response, body = await _run(client, created["id"])
            _error(response, body, 503, "instance_unavailable")
        response, body = await _run(client, created["id"])
        assert (response.status, body["response"]) == (202, row["last_run"]["response"])
    assert len(client.fired) == 1


@pytest.mark.asyncio
async def test_a_gateway_that_stops_between_the_key_and_the_run_runs_nothing_later(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    _during_the_key_write(client, monkeypatch, AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(Exception):  # noqa: B017, PT011 -- the connection closes, unanswered
        await _run(client, created["id"])
    assert runs.runs_of(client.state).promised == {}
    _restart(client)
    response, body = await _run(client, created["id"])
    _error(response, body, 404, "idempotency_result_gone")
    assert client.fired == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ("scope", 403, "insufficient_scope"),
        ("bot", 404, "model_not_found"),
        ("schedule", 404, "not_found"),
        ("restart hold", 503, "instance_unavailable"),
        ("another run", 409, "schedule_running"),
    ],
)
async def test_what_changed_while_the_key_was_written_refuses_the_run(
    client, monkeypatch, change, status, code  # noqa: F811
) -> None:
    _, created = await _create(client)
    crons, job_id = client.state.crons, created["id"].removeprefix("sch_")
    row = client.grants.rows[GRANT]
    before = {name: list(row[name]) for name in ("scopes", "bots")}

    async def act() -> None:
        if change == "scope":
            row["scopes"] = ["bots:chat"]
        elif change == "bot":
            row["bots"] = []
        elif change == "schedule":
            await crons.remove_job_async(job_id, actor="owner", source="test")
        elif change == "restart hold":
            crons.hold_claims(True)
        else:
            # The dashboard's Run now, held in its turn until the refusal is read: a
            # run that has already ended is over, and a new one may start.
            client.turn.release = asyncio.Event()
            assert crons.trigger_run(job_id)

    _during_the_key_write(client, monkeypatch, act)
    response, body = await _run(client, created["id"])
    _error(response, body, status, code)
    assert runs.runs_of(client.state).promised == {}
    row.update(before)
    crons.hold_claims(False)
    if change == "another run":
        client.turn.release.set()
        await _ended(client, created["id"])
    fired = len(client.fired)
    assert fired == (1 if change == "another run" else 0)
    # The refusal let the key go.
    response, body = await _run(client, created["id"])
    if change == "schedule":
        _error(response, body, 404, "not_found")
        return
    assert response.status == 202, body
    await _ended(client, created["id"])
    assert len(client.fired) == fired + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["running", "held", "no key"])
async def test_a_run_refused_at_once_or_sent_without_a_key_saves_none(
    client, monkeypatch, why  # noqa: F811
) -> None:
    _, created = await _create(client)
    crons, job_id = client.state.crons, created["id"].removeprefix("sch_")
    save = Mock(wraps=_keys(client).save)
    monkeypatch.setattr(_keys(client), "save", save)
    if why == "running":
        client.turn.release = asyncio.Event()
        assert crons.trigger_run(job_id)
        response, body = await _run(client, created["id"])
        _error(response, body, 409, "schedule_running")
        client.turn.release.set()
    elif why == "held":
        crons.hold_claims(True)
        response, body = await _run(client, created["id"])
        _error(response, body, 503, "instance_unavailable")
        crons.hold_claims(False)
    else:
        response, body = await _call(client, "POST", _item(created["id"], run=True))
        assert response.status == 202, body
    if why != "held":
        await _ended(client, created["id"])
    save.assert_not_called()


@pytest.mark.asyncio
async def test_the_key_is_on_disk_before_the_run_is_claimed(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    store, job_id = _keys(client), created["id"].removeprefix("sch_")
    real, seen = store.save, []

    def save(caller: str, key: str, record: dict[str, Any]) -> None:
        seen.append((record["kind"], record["result_id"], client.state.crons.is_running(job_id)))
        real(caller, key, record)

    monkeypatch.setattr(store, "save", save)
    response, body = await _run(client, created["id"])
    assert response.status == 202, body
    assert seen[0] == (idempotency.UNFINISHED, body["response"], False)
    assert [kind for kind, _id, _running in seen] == [idempotency.UNFINISHED, idempotency.BODY]
    await _ended(client, created["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["schedule deleted", "access lost"])
async def test_a_retry_with_no_kept_answer_asks_the_access_and_not_the_schedule(
    client, monkeypatch, change  # noqa: F811
) -> None:
    _, created = await _create(client)
    _no_answer(monkeypatch)
    assert await _run_unanswered(client, created["id"]) == 500
    row = await _ended(client, created["id"])
    if change == "schedule deleted":
        response, body = await _call(client, "DELETE", _item(created["id"]))
        assert response.status == 200, body
        again, body = await _run(client, created["id"])
        assert (again.status, body["response"]) == (202, row["last_run"]["response"])
    else:
        conversations = runs.runs_of(client.state).conversations
        real = conversations.kept_turn

        def lost_meanwhile(*args: Any) -> Any:
            client.grants.rows[GRANT]["scopes"] = ["bots:chat"]
            return real(*args)

        monkeypatch.setattr(conversations, "kept_turn", lost_meanwhile)
        response, body = await _run(client, created["id"])
        _error(response, body, 403, "insufficient_scope")
        assert row["last_run"]["response"] not in str(body)
    assert len(client.fired) == 1


@pytest.mark.asyncio
async def test_a_token_that_runs_out_during_that_read_is_answered_the_run(
    client, monkeypatch  # noqa: F811
) -> None:
    _, created = await _create(client)
    _no_answer(monkeypatch)
    assert await _run_unanswered(client, created["id"]) == 500
    row = await _ended(client, created["id"])
    conversations = runs.runs_of(client.state).conversations
    read, verify = conversations.kept_turn, client.grants.verify

    def ran_out_meanwhile(*args: Any) -> Any:
        monkeypatch.setattr(
            client.grants,
            "verify",
            lambda token, expired_ok=False: verify(token) if expired_ok else None,
        )
        return read(*args)

    monkeypatch.setattr(conversations, "kept_turn", ran_out_meanwhile)
    response, body = await _run(client, created["id"])
    assert (response.status, body.get("response")) == (202, row["last_run"]["response"])
    assert len(client.fired) == 1
