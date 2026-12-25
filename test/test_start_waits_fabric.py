"""What a start waits for, on its chat's row (row 33), and the seat wait's wake (row 55).

The three waits a start can stand in with the Runtime Fabric on: the agent budget's line, a
place on a shared engine, and a ledger dispatch's free session. Each names itself on the
chat's row in the slot list while it lasts; with the fabric off no row has the field.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from kiro_crew import agent_budget
from kiro_crew import runtime_ownership_leases_fabric as leases
from kiro_crew.agent_budget import PRIORITY_CHILD, PRIORITY_CONDUCTOR, AgentBudget
from kiro_crew.dashboard import start_waits_push_fabric, work_dispatch_batch
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.start_waits_fabric import ENGINE, SEAT, SLOT
from kiro_crew.testing.wait import async_wait_until, finished

SLOT_KEY = "chat-1"
#: A wait's own look again, far past any test: only the wake under test ends it.
NEVER_SECS = 1e6


@pytest.fixture
def budget(monkeypatch, runtime_fabric_on, budget_reads_planted_memory) -> AgentBudget:
    """The gateway's budget, one slot wide and full."""
    planted = AgentBudget(
        read_free=lambda: 1000,
        read_machine=lambda: 1,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    planted.take_now("other")
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", planted)
    return planted


@pytest.fixture
def state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    made = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    with made.suspend_slots_push():
        made.get_or_create_slot(SLOT_KEY)
    return made


def _row(state: DashboardState) -> dict:
    (row,) = [row for row in state.serialize_slots() if row["key"] == SLOT_KEY]
    return row


async def _drop(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_rf_row_33_each_wait_names_itself_on_the_chats_row(budget, state, monkeypatch):
    pushed: list[int] = []
    monkeypatch.setattr(state, "push_slots_update", lambda *a, **k: pushed.append(1))
    start_waits_push_fabric.bind(state)
    monkeypatch.setattr(work_dispatch_batch, "STARTS", work_dispatch_batch._Starts())
    monkeypatch.setattr(work_dispatch_batch, "_seat_refusal", lambda state, key: "its cap")
    table = leases.FabricRuntimeOwnership()
    key = effective_session_key(state._slots[SLOT_KEY])
    waits = {
        SLOT: lambda: budget.acquire(key, priority=PRIORITY_CONDUCTOR),
        ENGINE: lambda: table._park(NEVER_SECS, None, None, key),
        SEAT: lambda: work_dispatch_batch._wait_for_a_seat(state, SLOT_KEY),
    }
    for kind, wait in waits.items():
        assert "start_wait" not in _row(state)
        before = len(pushed)
        task = asyncio.ensure_future(wait())
        await async_wait_until(lambda: _row(state).get("start_wait") == kind)
        await _drop(task)
        assert "start_wait" not in _row(state)
        assert len(pushed) >= before + 2  # the row is sent as the wait opens and as it ends


@pytest.mark.asyncio
@pytest.mark.parametrize("seat_first", [True, False])
async def test_rf_row_33_a_conductors_own_start_is_said_before_its_dispatched_ones(
    budget, state, monkeypatch, seat_first
):
    """Its dispatched starts wait on a task of their own, whatever its own turn does."""
    monkeypatch.setattr(work_dispatch_batch, "STARTS", work_dispatch_batch._Starts())
    monkeypatch.setattr(work_dispatch_batch, "_seat_refusal", lambda state, key: "its cap")
    key = effective_session_key(state._slots[SLOT_KEY])

    async def begin(wait) -> asyncio.Task:
        held = len(budget.waits._notes.get(SLOT_KEY, ()))
        task = asyncio.ensure_future(wait)
        await async_wait_until(lambda: len(budget.waits._notes.get(SLOT_KEY, ())) == held + 1)
        return task

    def seat():
        return work_dispatch_batch._wait_for_a_seat(state, SLOT_KEY)

    def own():
        return budget.acquire(key, priority=PRIORITY_CONDUCTOR)

    if seat_first:
        parked, started = await begin(seat()), await begin(own())
    else:
        started, parked = await begin(own()), await begin(seat())
    assert _row(state)["start_wait"] == SLOT
    await _drop(started)
    assert _row(state)["start_wait"] == SEAT
    await _drop(parked)
    assert "start_wait" not in _row(state)


@pytest.mark.asyncio
async def test_rf_row_33_a_waiting_sub_agent_counts_on_its_parents_row(budget, state):
    key = effective_session_key(state._slots[SLOT_KEY])
    budget.note_parent("subagent:a", key)
    task = asyncio.ensure_future(budget.acquire("subagent:a", priority=PRIORITY_CHILD))
    await async_wait_until(lambda: _row(state)["subagents_queued"] == 1)
    row = _row(state)
    assert row["subagents_queued"] == 1  # read twice, counted once
    assert row["subagents_queued_reason"] == {"reason": "concurrency_limit"}
    assert "start_wait" not in row
    budget._low_line = 1.0  # what a reading at main's danger line leaves
    assert _row(state)["subagents_queued_reason"] == {"reason": "low_memory"}
    await _drop(task)
    assert _row(state)["subagents_queued"] == 0


def test_rf_row_33_off_no_row_has_the_field(state, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    with agent_budget.AGENT_BUDGET.waits.note(effective_session_key(state._slots[SLOT_KEY]), SLOT):
        row = _row(state)
    assert "start_wait" not in row and row["subagents_queued"] == 0


@pytest.mark.asyncio
async def test_rf_row_55_a_closed_session_wakes_the_parked_start(budget, state, monkeypatch):
    """No poll: the look again is minutes away, and the close alone brings the start back."""
    full = [True]
    asked: list[str] = []

    def refusal(_state, key):
        asked.append(key)
        return "its cap" if full[0] else None

    starts = work_dispatch_batch._Starts()
    monkeypatch.setattr(work_dispatch_batch, "STARTS", starts)
    monkeypatch.setattr(work_dispatch_batch, "_seat_refusal", refusal)
    recheck = "SEAT_RECHECK_SECS"
    monkeypatch.setattr(work_dispatch_batch, recheck, NEVER_SECS)
    parked = asyncio.ensure_future(work_dispatch_batch._wait_for_a_seat(state, SLOT_KEY))
    await async_wait_until(lambda: len(starts._seat_waiters) == 1)
    assert len(asked) == 1
    starts.seat_changed()  # another conductor's seat: this one looks and parks again
    await async_wait_until(lambda: len(asked) == 2 and len(starts._seat_waiters) == 1)
    full[0] = False
    start_waits_push_fabric.slot_closing()
    assert await finished(parked, "the parked start") is True
    assert len(asked) == 3


@pytest.mark.asyncio
async def test_rf_row_55_a_slot_that_left_by_any_path_wakes_the_parked_start(state, monkeypatch):
    starts = work_dispatch_batch._Starts()
    monkeypatch.setattr(work_dispatch_batch, "STARTS", starts)
    start_waits_push_fabric.slots_listed(state)  # nothing parked: nothing read
    assert starts._slots_seen == frozenset()
    parked = asyncio.ensure_future(starts.next_seat_change(NEVER_SECS))
    await async_wait_until(lambda: len(starts._seat_waiters) == 1)
    start_waits_push_fabric.slots_listed(state)  # the first list a parked start sees
    await finished(parked, "a first look")
    parked = asyncio.ensure_future(starts.next_seat_change(NEVER_SECS))
    await async_wait_until(lambda: len(starts._seat_waiters) == 1)
    start_waits_push_fabric.slots_listed(state)
    assert not parked.done() and len(starts._seat_waiters) == 1  # the same slots
    del state._slots[SLOT_KEY]
    start_waits_push_fabric.slots_listed(state)
    await finished(parked, "a slot left")


@pytest.mark.asyncio
async def test_rf_row_55_a_returned_seat_wakes_the_parked_start(monkeypatch):
    starts = work_dispatch_batch._Starts()
    give_back = starts.hold_seat("chat-1")
    parked = asyncio.ensure_future(starts.next_seat_change(NEVER_SECS))
    await async_wait_until(lambda: len(starts._seat_waiters) == 1)
    give_back()
    await finished(parked, "the seat's return")
    assert starts._seat_waiters == []
