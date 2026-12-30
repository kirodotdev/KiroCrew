"""A Crew API one-shot whose grant is paused after its judgement is skipped, not denied.

The harness is ``test_crew_api_schedules``'s, with fair admission's entry point
replaced by a recorder of the admitted runs it would settle as failed.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import (  # noqa: F401 -- client and grants are fixtures
    ASK,
    GRANT,
    _call,
    _create,
    client,
    grants,
)

from kiro_crew.dashboard import crew_api_schedule_runs as runs
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.shared_crew import admission_gate
from kiro_crew.testing.wait import default_timeout


def _settled_as_failed(monkeypatch) -> list[BaseException]:
    """The admitted runs that raised: the admission service settles each as failed."""
    failed: list[BaseException] = []

    async def admit(coro: Any, **_kwargs: Any) -> Any:
        try:
            return await coro
        except BaseException as exc:
            failed.append(exc)
            raise

    gate = SimpleNamespace(**{name: getattr(admission_gate, name) for name in dir(admission_gate)})
    gate.admit_and_run = admit
    monkeypatch.setattr(runs, "admission_gate", gate)
    return failed


@pytest.mark.asyncio
@pytest.mark.parametrize(("check", "after"), [(1, False), (2, False), (2, True)])
async def test_a_grant_paused_after_its_judgement_keeps_a_one_shot_queued(
    client, monkeypatch, check, after  # noqa: F811
) -> None:
    # Paused before the check that precedes any write (1), or before or *after* the one
    # just before dispatch (2): the run is skipped, as a pause the judgement sees is.
    failed = _settled_as_failed(monkeypatch)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons = client.state.crons
    real_check = runs._refusal_now
    checks = 0
    sessions: list[str] = []

    async def paused_at(slot: Any, *args: Any) -> Any:
        nonlocal checks
        checks += 1
        sessions.append(slot.key)
        pause = checks == check
        if pause and not after:
            client.grants.rows[GRANT]["status"] = la.PAUSED
        refused = await real_check(slot, *args)
        if pause and after:
            client.grants.rows[GRANT]["status"] = la.PAUSED
        return refused

    monkeypatch.setattr(runs, "_refusal_now", paused_at)
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert failed == []
    job = crons.get_job(job_id)
    assert job.enabled
    assert job.last_result == runs.GRANT_PAUSED_SKIP
    assert client.turn.entered == []
    # The run's own id, which its conversation may have announced, reads the skip.
    response_id = "resp_" + sessions[0].removeprefix(runs.GRANT_SLOT_PREFIX)
    response, kept = await _call(client, "GET", f"/v1/responses/{response_id}")
    assert response.status == 200, kept
    assert kept["error"]["message"] == runs.GRANT_PAUSED_SKIP
    # Resumed, the next pass runs it.
    client.grants.rows[GRANT]["status"] = la.ACTIVE
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [1, 2, 3])
@pytest.mark.parametrize("resumed", [False, True])
async def test_a_grant_paused_between_its_two_reads_keeps_a_one_shot_queued(
    client, monkeypatch, read, resumed  # noqa: F811
) -> None:
    # Paused after a judgement read the grant active and before it read the Bots, at
    # the first judgement (1), the check before any write (2) or the one just before
    # dispatch (3): the run is skipped, not denied, also when a resume lands right after.
    failed = _settled_as_failed(monkeypatch)
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons, store = client.state.crons, client.grants
    real_bots = store.bots_unless_paused
    reads = 0

    def paused_first(grant_id: str, now_is: Any) -> list[str] | None:
        nonlocal reads
        reads += 1
        if reads != read:
            return real_bots(grant_id, now_is)
        store.rows[GRANT]["status"] = la.PAUSED
        bots = real_bots(grant_id, now_is)
        if resumed:
            store.rows[GRANT]["status"] = la.ACTIVE
        return bots

    monkeypatch.setattr(store, "bots_unless_paused", paused_first)
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.fired[-1] == runs.GRANT_PAUSED_SKIP
    assert failed == []
    job = crons.get_job(job_id)
    assert job.enabled
    assert job.last_result == runs.GRANT_PAUSED_SKIP
    assert client.turn.entered == []
    store.rows[GRANT]["status"] = la.ACTIVE
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_pause_still_being_written_at_dispatch_neither_runs_nor_skips_a_one_shot(
    client, monkeypatch  # noqa: F811
) -> None:
    # The last check read the grant active while the owner's pause was still replacing
    # the record, and that write then failed: the run does not start and records no
    # skip, and the next pass runs it.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons, store = client.state.crons, client.grants
    # The first read answers the check before any write, the second the last check.
    stops = iter(["", la.STOP_PENDING])
    monkeypatch.setattr(store, "in_memory_stop", lambda _grant_id: next(stops, ""))
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.turn.entered == []
    assert client.fired[-1] != runs.GRANT_PAUSED_SKIP
    job = crons.get_job(job_id)
    assert job.enabled
    assert job.last_result != runs.GRANT_PAUSED_SKIP
    assert job.consecutive_failures == 0
    assert "the app's access is changing" in job.last_error
    # Refused after it made its conversation: neither that nor its event stream stays.
    conversations = client.state._crew_api_schedule_runs.conversations
    assert conversations._dir().exists()
    assert list(conversations._dir().glob("conv_*")) == []
    assert list(conversations.events._dir().glob("conv_*")) == []
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_stop_the_record_does_not_show_refuses_a_one_shot_before_it_writes(
    client, monkeypatch  # noqa: F811
) -> None:
    # This process wrote a stop and another resumed the grant in the record: the check
    # before any write refuses the run, so a pass leaves no conversation behind.
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    job_id = created["id"].removeprefix("sch_")
    crons, store = client.state.crons, client.grants
    monkeypatch.setattr(store, "in_memory_stop", lambda _grant_id: la.STOP_WRITTEN)
    assert await crons._run_claimed_manual(job_id, crons._claim_run(job_id, "scheduled"))
    assert client.turn.entered == []
    kept = client.state._crew_api_schedule_runs.conversations._dir()
    assert not kept.exists() or list(kept.glob("conv_*")) == []
    assert client.fired[-1] != runs.GRANT_PAUSED_SKIP
    job = crons.get_job(job_id)
    assert job.enabled
    assert job.last_result != runs.GRANT_PAUSED_SKIP
    assert job.consecutive_failures == 0
    assert "the app's access is changing" in job.last_error


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["written", "not written"])
@pytest.mark.parametrize("cancels", [0, 1, 2])
@pytest.mark.parametrize("step", ["create", "start event", "delete"])
async def test_a_run_refused_or_cancelled_before_its_turn_leaves_no_conversation(
    client, monkeypatch, caplog, step, cancels, fails  # noqa: F811
) -> None:
    """Cancelled while its conversation is made, announced or removed, or never: each step
    is finished before the next, and a cancelled run ends as cancelled. A pause still being
    written refuses the run that no cancel ends."""
    _, created = await _create(client, {**ASK, "schedule": {"at": int(time.time()) + 3600}})
    state = client.state
    job = state.crons.get_job(created["id"].removeprefix("sch_"))
    conversations = state._crew_api_schedule_runs.conversations
    events = conversations.events
    owner, name = {
        "create": (conversations, "create"),
        "start event": (events, "append"),
        "delete": (conversations, "delete"),
    }[step]
    real = getattr(owner, name)
    loop = asyncio.get_running_loop()
    unhandled: list[str] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context["message"]))
    entered: asyncio.Future[None] = loop.create_future()
    go_on = threading.Event()

    def held(*args: Any, **kwargs: Any) -> Any:
        if not entered.done():
            loop.call_soon_threadsafe(entered.set_result, None)
        assert go_on.wait(default_timeout())
        if fails and step != "start event":
            raise OSError("the disk is full")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)
    if fails and step == "start event":
        # The stream takes its own failed write: it is left broken, and nothing is raised.
        monkeypatch.setattr(events, "_append", Mock(side_effect=OSError("the disk is full")))
    discard = conversations.discard_unused
    discarding: list[str] = []

    async def discard_unused(conversation_id: str, *args: Any) -> Any:
        discarding.append(conversation_id)
        return await discard(conversation_id, *args)

    monkeypatch.setattr(conversations, "discard_unused", discard_unused)
    # The first read answers the check before any write, the second the last check.
    stops = iter(["", la.STOP_PENDING])
    monkeypatch.setattr(client.grants, "in_memory_stop", lambda _grant_id: next(stops, ""))

    async def run() -> bool:
        """Run the schedule; whether it ended as cancelled."""
        running = asyncio.create_task(runs.fire(state, job))
        try:
            await asyncio.wait_for(entered, timeout=default_timeout())
            for _ in range(cancels):
                running.cancel()
                for _turn_of_the_loop in range(3):
                    await asyncio.sleep(0)
            assert not running.done()
            assert len(discarding) == int(step == "delete")
        finally:
            go_on.set()
        await asyncio.wait({running}, timeout=default_timeout())
        if not running.cancelled():
            running.result()  # a run that failed is not one that was cancelled
        return running.cancelled()

    assert await run() is bool(cancels)
    gc.collect()  # asyncio reports an exception nobody read when its task is freed
    assert unhandled == []
    assert client.turn.entered == []
    if not cancels:
        assert "the app's access is changing" in job.last_error
    # A run whose conversation could not be made goes on in none, and has none to remove.
    assert len(discarding) == int(bool(cancels) or not (step == "create" and fails))
    unread = step == "create" and fails and bool(cancels)
    assert ("failed after its caller was cancelled: OSError" in caplog.text) is unread
    left = [path.stem for path in conversations._dir().glob("conv_*")]
    if step == "delete" and fails:
        assert left == discarding  # it stays listed, and the owner can delete it
        assert "was not confirmed removed: OSError" in caplog.text
    else:
        assert left == []
        assert list(events._dir().glob("conv_*")) == []
    assert not any(conversations.is_busy(made) for made in discarding)
