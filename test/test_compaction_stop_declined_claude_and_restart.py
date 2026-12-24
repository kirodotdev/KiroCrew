"""The Claude compaction arm and the uncompactable restart honour a Stop like ``/compact``.

A Stop from an earlier turn leaves a genuine failure as failed, a Stop on the arm's
own turn settles cancelled, a cooperative Stop is declined once the restart holds
the permit, and a force Stop hands that permit to the parked claimant exactly once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from compaction_stop_declined_helpers import KEY, _setup

from kiro_crew import session_compaction_mark
from kiro_crew.acp_backends import ACP_BACKEND_DEEPSEEK
from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.session_compaction import (
    COMPACT_OUTCOME_CANCELLED,
    COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE,
    COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS,
)
from kiro_crew.session_lifecycle import compaction_in_flight
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked


class _ArrivalSemaphore(asyncio.BoundedSemaphore):
    """The turn permit, reporting the moment a task has to queue behind its holder."""

    def __init__(self) -> None:
        super().__init__(1)
        self.queued = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.queued.set()
        return await super().acquire()


@pytest.mark.asyncio
async def test_the_claude_arm_ignores_a_stop_that_ended_the_previous_turn():
    """The Claude compaction waits for the semaphore; a Stop recorded BEFORE it is
    held ended that earlier turn and must settle a genuine failure as failed, not
    cancelled."""
    mgr, key, compact, order, notices = await _setup()
    session = mgr._sessions[key]
    session.provider.compact = AsyncMock(side_effect=RuntimeError("provider failed"))
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    # A turn holds the session; the compaction queues behind it. The Stop lands
    # on THAT turn, after the compaction task started but before it holds the
    # permit -- the window a counter read before the wait mistakes for its own.
    await finished(session.semaphore.acquire(), "the live turn taking the permit")
    task = asyncio.ensure_future(mgr._compaction._compact_session(key, 90.0))
    await until_parked(session.semaphore)  # the compaction is queued behind that turn
    assert mgr.note_stop(KEY) is True
    session.semaphore.release()
    result = await await_until(task, what="the compaction settling")
    assert result == "failed"
    assert notices == [(False, "compacted")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_claude_arm_waits_out_a_live_turn_and_then_compacts(monkeypatch):
    """A compaction queued behind a turn longer than the built-in budget is late, not
    failed: it runs when that turn ends. The old Stop in the session's history (the
    counter is never popped) is not its cancel either."""
    mgr, key, compact, order, notices = await _setup()
    session = mgr._sessions[key]
    live_turn = _ArrivalSemaphore()
    monkeypatch.setattr(session, "semaphore", live_turn)
    session.provider.compact = AsyncMock()
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    budget = 0.01
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps, compact_wait_timeout_secs=lambda: budget
    )
    assert mgr.note_stop(KEY) is True  # an earlier Stop, long settled
    await finished(live_turn.acquire(), "the live turn taking the permit")
    task = asyncio.ensure_future(mgr._compaction._compact_session(key, 90.0))
    await await_until(live_turn.queued, what="the compaction queueing behind the live turn")
    queued_at = time.monotonic()
    await async_wait_until(lambda: time.monotonic() - queued_at > 10 * budget)
    assert not task.done(), "gave up on the live turn"
    session.provider.compact.assert_not_awaited()

    live_turn.release()
    assert await await_until(task, what="the compaction settling") == "ok"
    session.provider.compact.assert_awaited_once()
    assert notices == [(True, "compacted")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_claude_arm_hands_the_permit_to_the_waiter_on_a_force_stop():
    """Same contract as the in-place arm: a hard Stop pops the session and hands
    the permit to a woken claimant; the compaction must not release it again."""
    mgr, key, compact, order, notices = await _setup()
    session = mgr._sessions[key]
    started = asyncio.Event()
    release = asyncio.Event()

    async def _compact():
        started.set()
        await await_until(release, what="the test releasing the stubbed compaction")
        raise RuntimeError("cancelled by the harness")

    session.provider.compact = AsyncMock(side_effect=_compact)
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    task = asyncio.ensure_future(mgr._compaction._compact_session(key, 90.0))
    await await_until(started, what="the compaction starting")

    async def _claimant():
        await finished(session.semaphore.acquire(), "the claimant taking the permit")
        # Hold the permit until the compaction has settled, so whatever the compaction does
        # with the permit has run before this release.
        await await_until(task, what="the compaction settling")
        session.semaphore.release()  # must not raise
        return "released-cleanly"

    claimant = asyncio.ensure_future(_claimant())
    await until_parked(session.semaphore)  # the claimant is queued behind the compaction
    assert not claimant.done()
    mgr._compacting.add(key)
    try:
        assert await mgr.stop_turn(KEY, force=True) == "hard"
    finally:
        mgr._compacting.discard(key)
        release.set()
    assert await await_until(task, what="the compaction settling") == "cancelled"
    assert (
        await await_until(claimant, what="the claimant releasing the permit") == "released-cleanly"
    )
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_force_stop_while_the_claude_arm_writes_its_mark_settles_cancelled(monkeypatch):
    """A ``/compact`` that timed out after it was sent writes the reinjection mark
    before its failure verdict. A force Stop that lands during that write ended the
    compaction, so it settles cancelled, not failed."""
    mgr, key, compact, order, notices = await _setup()
    session = mgr._sessions[key]
    session.provider.compact = AsyncMock(side_effect=asyncio.TimeoutError())
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    writing, written = asyncio.Event(), asyncio.Event()
    write_mark = session_compaction_mark.aflush

    async def _held_write(session_map, mark_key):
        writing.set()
        await await_until(written, what="the test releasing the mark write")
        await write_mark(session_map, mark_key)

    monkeypatch.setattr(session_compaction_mark, "aflush", _held_write)
    task = asyncio.ensure_future(mgr._compaction._compact_session(key, 90.0))
    await await_until(writing, what="the timed-out compaction writing its reinjection mark")

    assert await mgr.stop_turn(KEY, force=True) == "hard"
    written.set()
    assert await await_until(task, what="the compaction settling") == "cancelled"
    assert notices == [(False, COMPACT_OUTCOME_CANCELLED)]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_claude_arm_settles_cancelled_when_the_stop_lands_on_its_turn():
    mgr, key, compact, order, notices = await _setup()
    session = mgr._sessions[key]

    async def _compact_then_stopped():
        mgr.note_stop(KEY)
        raise RuntimeError("cancelled by the harness")

    session.provider.compact = AsyncMock(side_effect=_compact_then_stopped)
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    result = await mgr._compaction._compact_session(key, 90.0)
    assert result == "cancelled"
    assert notices == [(False, COMPACT_OUTCOME_CANCELLED)]
    await mgr.close_all()


# -- the uncompactable restart (no /compact to run) honours a Stop the same way --


class _SharedSubagent:
    """One sub-agent live on the parent's process until ``gate`` is set: the slice
    of ``SubagentManager`` the restart's cotenant wait reads and ends."""

    def __init__(self, key: str, gate: asyncio.Event) -> None:
        self.gate = gate
        self.child = SimpleNamespace(
            id="a1",
            parent_session_key=key,
            conversation_key="",
            _stop_origin="",
            _reap_reason="",
            _reap_started=False,
            done=False,
        )
        # The stop origin the run carried when it was cancelled: which caller ended it.
        self.stopped_by: str | None = None

    @property
    def running(self):
        return [] if self.gate.is_set() else [self.child]

    def has_live_shared_session(self, _k):
        return not self.gate.is_set()

    def snapshot_teardown_children(self, _p):
        return ()

    async def cancel(self, _i):
        self.stopped_by = self.child._stop_origin
        self.child.done = True
        self.gate.set()
        return True

    async def cancel_for_teardown(self, ids, *, parent_session_key, verb=""):
        return len(ids)


async def _uncompactable_restart(wait_secs: float):
    """Start ``_recycle_unmanaged`` with one live shared sub-agent; return once it
    holds the permit and waits in ``_await_cotenants``."""
    mgr, key, _compact, order, notices = await _setup()
    session = mgr._sessions[key]
    gate = asyncio.Event()
    mgr.set_child_teardown_handler(_SharedSubagent(key, gate))
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps, cotenant_wait_secs=wait_secs, cotenant_poll_secs=0.01
    )
    task = asyncio.ensure_future(mgr._compaction._recycle_unmanaged(key, session, 95.0))
    # The wait announces itself before its first poll, with the permit held.
    await async_wait_until(
        lambda: (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS) in notices,
        describe=lambda: f"notices={notices!r}",
    )
    return mgr, key, session, gate, task, order, notices


async def _parked_on(session) -> None:
    """Return once a claimant is parked on *session*'s turn permit."""
    await until_parked(session.semaphore)


@pytest.mark.asyncio
async def test_a_hard_stop_during_the_uncompactable_restart_wait_settles_cancelled():
    """The restart for a backend with no ``/compact`` holds the permit while it
    waits for sub-agents. A force Stop there resets the session and hands the
    permit to a parked claimant; the restart must settle cancelled, leave the
    sub-agent to the Stop, and not release the claimant's permit a second time."""
    mgr, key, session, gate, task, order, notices = await _uncompactable_restart(30.0)
    runs = mgr._lifecycle_boundary()._child_teardown
    assert not task.done()
    holds = asyncio.Event()
    let_go = asyncio.Event()

    async def _claimant() -> str:
        await finished(session.semaphore.acquire(), "the claimant taking the permit")
        holds.set()
        # holds the permit while the restart's finally runs
        await await_until(let_go, what="the test letting the permit go")
        try:
            session.semaphore.release()
        except ValueError as exc:
            return f"ValueError: {exc}"
        return "released-cleanly"

    claimant = asyncio.ensure_future(_claimant())
    await _parked_on(session)
    assert not claimant.done()

    assert await mgr.stop_turn(KEY, force=True) == "hard"
    assert mgr._sessions.get(key) is not session
    await await_until(holds, what="the claimant holding the permit")
    await await_until(task, what="the restart finishing after the Stop")
    let_go.set()

    assert task.result() == "cancelled"
    # The hard Stop stopped the sub-agent sharing the process it reset; the
    # stale restart did not stop it a second time under its own name.
    assert runs.stopped_by == "stopped by a hard Stop of the parent"
    assert (
        await await_until(claimant, what="the claimant releasing the permit") == "released-cleanly"
    )
    assert notices[-1] == (False, COMPACT_OUTCOME_CANCELLED)
    gate.set()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_stop_recorded_during_the_uncompactable_restart_wait_releases_the_permit():
    """A Stop recorded with no reset taken ends the wait as cancelled. The permit is
    still this task's, so the restart releases it and a parked claimant wakes."""
    mgr, key, session, gate, task, order, notices = await _uncompactable_restart(30.0)
    assert not task.done()
    woke = asyncio.Event()

    async def _claimant():
        await finished(session.semaphore.acquire(), "the claimant taking the permit")
        woke.set()
        session.semaphore.release()

    claimant = asyncio.ensure_future(_claimant())
    await _parked_on(session)
    assert mgr.note_stop(KEY) is True
    await await_until(task, what="the restart finishing after the Stop")

    assert task.result() == "cancelled"
    assert not gate.is_set(), "the sub-agent was cancelled"
    assert order == [], "the session was shut down"
    await await_until(woke, what="the parked claimant waking")
    await await_until(claimant, what="the claimant releasing the permit")
    gate.set()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_unstopped_uncompactable_restart_still_stops_the_subagent_and_recycles():
    """Control: with no Stop the wait runs out, stops the sub-agent and recycles."""
    # A wait of zero is already out on the restart's first look at the clock, so the deadline
    # path runs with no duration for the test to wait through.
    mgr, key, session, gate, task, order, notices = await _uncompactable_restart(0.0)
    assert await await_until(task, what="the compaction settling") == "recycled"
    assert gate.is_set(), "the sub-agent was not stopped at the deadline"
    assert order == ["shutdown"]
    assert notices[-1] == (True, COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE)
    assert not session.semaphore.locked(), "the permit was not released"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_cooperative_stop_during_the_triggered_uncompactable_restart_is_declined():
    """The threshold trigger on a backend with no ``/compact`` starts the restart,
    which waits for the permit of the turn that triggered it. That turn releases
    the permit and its task keeps running its end-of-turn work. Once the restart
    holds the permit it owns the session, so a cooperative Stop is declined as
    ``compacting`` and not recorded, the probe every channel runs first agrees,
    and the restart goes on to its recycle."""
    mgr, key, _compact, order, notices = await _setup()
    await mgr.get_or_create(KEY)  # the user's turn takes the permit
    session = mgr._sessions[key]
    provider = session.provider
    provider.context_usage_pct = lambda: 95.0
    provider.manual_compact_unsupported_backend = ACP_BACKEND_DEEPSEEK
    provider.compaction_unmanaged_backend = ACP_BACKEND_DEEPSEEK
    gate = asyncio.Event()
    mgr.set_child_teardown_handler(_SharedSubagent(key, gate))
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps, cotenant_wait_secs=30.0, cotenant_poll_secs=0.01
    )
    before = mgr.stop_generation(key)

    mgr.check_context_usage(key, provider)
    task = mgr._compaction.state.compaction_tasks[key]
    await _parked_on(session)  # the restart waits behind this turn
    # The turn's prompt is over and it releases, but its task (this one) runs on.
    mgr.release(key)
    async with asyncio.timeout(30):
        while (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS) not in notices:
            await asyncio.sleep(0)
    assert session.semaphore.locked(), "premise: the restart holds the permit"

    try:
        probe = compaction_in_flight(mgr, KEY)
        outcome = await mgr.stop_turn(KEY, force=False)
        observed = (probe, outcome, provider.cancel.await_count)
        assert observed == (True, "compacting", 0), (
            "a cooperative Stop during the uncompactable restart was not declined: "
            f"(compaction_in_flight, stop_turn, cancels) = {observed}"
        )
        assert mgr.stop_generation(key) == before
        assert not task.done()
    finally:
        gate.set()
        result = await asyncio.wait_for(task, timeout=30)
    # The declined Stop did not end the restart: it ran on to its recycle.
    assert result == "recycled"
    assert order == ["shutdown"]
    await mgr.close_all()
