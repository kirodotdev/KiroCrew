"""The refusal memory of a queued Crew API one-shot (``ScheduleRuns.refused``).

A one-shot whose conversation is busy is retried on every timer pass, and a retry
ending on the same refusal writes no history row. The harness is
``test_crew_api_schedules``'s: each test holds the schedule's conversation so every
run ends on that refusal.
"""

from __future__ import annotations

import errno
import time
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    ASK,
    GRANT,
    _call,
    _create,
    _item,
    _settled,
    client,
    grants,
)

from kiro_crew import bot_pause
from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import crew_api_schedules as schedules
from kiro_crew.dashboard import local_authorization as la


async def _busy_one_shot(client) -> tuple[str, str]:  # noqa: F811 -- the fixture's value
    """A queued one-shot made to continue a conversation; its id and that conversation's."""
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    return created["id"].removeprefix("sch_"), conversation["id"]


@pytest.mark.asyncio
async def test_a_refusal_whose_history_row_was_lost_writes_it_on_the_next_retry(
    client, monkeypatch  # noqa: F811
) -> None:
    # The streak stays quiet only behind a row that was written: when the first
    # refusal's append fails, the next identical refusal writes the row instead, and
    # the streak still keeps its first Response.
    job_id, conversation_id = await _busy_one_shot(client)
    crons = client.state.crons
    history = crons.get_history()
    write = history._append_sync
    full = [OSError(errno.ENOSPC, "No space left on device")]

    def append_once_full(record: Any) -> None:
        if full:
            raise full.pop()
        write(record)

    monkeypatch.setattr(history, "_append_sync", append_once_full)
    conversations = runs.runs_of(client.state).conversations
    assert conversations.claim(conversation_id)  # another turn runs in it
    try:
        responses = []
        for _ in range(3):
            await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
            responses.append(crons.get_job(job_id).crew_api_response)
    finally:
        conversations.release(conversation_id)
    rows, _total = await history.get_job_history(job_id)
    assert len(rows) == 1
    assert responses[0] and responses == [responses[0]] * 3
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.parametrize("between", ["paused grant", "skipped before the run path"])
async def test_a_refusal_after_another_outcome_writes_its_own_row(
    client, between  # noqa: F811
) -> None:
    # Any other run between two identical refusals ends the streak, so the second one
    # writes its row: a skip while the grant is paused, or a run the gateway's callback
    # ended before this API's run path (a paused Bot, a fire-time denial).
    job_id, conversation_id = await _busy_one_shot(client)
    crons = client.state.crons
    on_job = crons._on_job

    async def skipped(job: Any) -> str:
        # What the gateway's callback does for a paused Bot's schedule: no fire().
        job.fire_time_denied = job.run_skipped = True
        job.set_run_result(bot_pause.PAUSED_SKIP)
        return bot_pause.PAUSED_SKIP

    conversations = runs.runs_of(client.state).conversations
    assert conversations.claim(conversation_id)
    try:
        for step in ("refused", "between", "refused"):
            if step == "between" and between == "paused grant":
                client.grants.rows[GRANT]["status"] = la.PAUSED
            elif step == "between":
                crons._on_job = skipped
            await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
            client.grants.rows[GRANT]["status"] = la.ACTIVE
            crons._on_job = on_job
    finally:
        crons._on_job = on_job
        conversations.release(conversation_id)
    rows, _total = await crons.get_history().get_job_history(job_id)
    assert len(rows) == 3
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.parametrize("removal", ["delete", "revoke"])
async def test_a_removed_schedule_drops_its_refusal_at_once(client, removal) -> None:  # noqa: F811
    # Removing the schedule through this API drops its refusal memory there and then,
    # not at the next refusal another schedule stores.
    job_id, conversation_id = await _busy_one_shot(client)
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    assert schedule_runs.conversations.claim(conversation_id)
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    finally:
        schedule_runs.conversations.release(conversation_id)
    assert job_id in schedule_runs.refused
    if removal == "delete":
        response, body = await _call(client, "DELETE", _item("sch_" + job_id))
        assert response.status == 200, body
    else:
        assert await schedules.remove_grant_schedules(client.state, GRANT) == 1
    assert job_id not in schedule_runs.refused


@pytest.mark.asyncio
async def test_a_removed_schedules_refusal_is_not_kept(client) -> None:  # noqa: F811
    # The refusal memory holds only live schedules: one deleted while it waited never
    # fires again to clear its own entry, so the next write drops it.
    schedule_runs = runs.runs_of(client.state)
    schedule_runs.refused["gone0000"] = ("failed: busy", True, None, None)
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    finally:
        schedule_runs.conversations.release(conversation["id"])
    assert set(schedule_runs.refused) == {job_id}


@pytest.mark.asyncio
async def test_a_quiet_one_shot_retry_preserves_the_first_response(
    client, monkeypatch  # noqa: F811
) -> None:
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    save = Mock(wraps=schedule_runs.store.save)
    monkeypatch.setattr(schedule_runs.store, "save", save)
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        first = crons.get_job(job_id).crew_api_response
        assert first and schedule_runs.store.load(first)["response"]["status"] == "failed"
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        assert (save.call_count, crons.get_job(job_id).crew_api_response) == (1, first)

        response, started = await _call(client, "POST", _item(created["id"], run=True))
        assert response.status == 202, started
        await _settled(client, created["id"])
        promised = started["response"]
        assert promised != first and crons.get_job(job_id).crew_api_response == promised
        assert schedule_runs.store.load(promised)["response"]["status"] == "failed"
    finally:
        schedule_runs.conversations.release(conversation["id"])


@pytest.mark.asyncio
async def test_a_refusal_whose_response_was_not_saved_is_saved_on_the_next_retry(
    client, monkeypatch  # noqa: F811
) -> None:
    # After a failed Response write (a full disk), the next identical retry writes the
    # Response again, and the streak still writes one history row.
    _, conversation = await _call(client, "POST", "/v1/conversations", {})
    at = {"at": int(time.time()) + 3600}
    _, created = await _create(client, {**ASK, "schedule": at, "conversation": conversation["id"]})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    schedule_runs = runs.runs_of(client.state)
    real_save = schedule_runs.store.save
    failing = [True]

    def save(record: Any) -> None:
        if failing[0]:
            raise OSError("no space left on device")
        real_save(record)

    monkeypatch.setattr(schedule_runs.store, "save", save)
    assert schedule_runs.conversations.claim(conversation["id"])
    try:
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        assert not crons.get_job(job_id).crew_api_response
        failing[0] = False
        await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
        kept = crons.get_job(job_id).crew_api_response
        assert kept and schedule_runs.store.load(kept)["response"]["status"] == "failed"
        # The failed write did not reopen the streak: still one history row.
        rows, _total = await crons.get_history().get_job_history(job_id)
        assert len(rows) == 1
    finally:
        schedule_runs.conversations.release(conversation["id"])
