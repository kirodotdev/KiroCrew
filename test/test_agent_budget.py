"""The gateway's one agent budget (``kiro_crew.agent_budget``).

Pins the limit arithmetic, the line (full means wait, a person before background
work), the parent lend that keeps nested work from deadlocking, the off switch,
and the two wiring promises: ``SessionManager.get_or_create`` waits in line before
it creates anything, and a won-race retry inside one claim counts nothing extra.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from kiro_crew import agent_budget
from kiro_crew.agent_budget import (
    AGENT_BUDGET,
    MIN_SLOTS,
    PRIORITY_BACKGROUND,
    PRIORITY_PERSON,
    RESERVE_MB,
    SESSION_COST_MB,
    AgentBudget,
    free_slots_for,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

_WAIT = 5.0


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def test_free_memory_buys_slots_less_the_reserve():
    assert free_slots_for(16) == (16 * 1024 - RESERVE_MB) // SESSION_COST_MB
    assert free_slots_for(0) == 0
    assert free_slots_for(1) == 0


@pytest.mark.asyncio
async def test_the_limit_adds_back_the_slots_held_and_keeps_its_floor_and_the_machine(monkeypatch):
    """Free memory already excludes what the running sessions use: each session that
    starts lowers it, so a limit of free memory alone counted them twice (8 running
    on 10 GB left a limit of 4, and every new turn queued)."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    free = [10]
    budget = AgentBudget(read_free=lambda: free[0], read_machine=lambda: 0, floor=0)
    monkeypatch.setattr(agent_budget, "LIMIT_TTL_SECS", -1.0)  # flake-ok: a cache age, not a wait
    for n in range(8):
        await finished(
            asyncio.create_task(budget.acquire(f"chat-{n}")),
            'asyncio.create_task(budget.acquire(f"chat-{n}"))',
        )
        free[0] -= 1  # the session that just started uses its share
    assert budget.limit() == 10
    assert AgentBudget(read_free=lambda: 0).limit() == MIN_SLOTS
    # No fixed ceiling: the machine's own size is (with 1 conductor and 1000 workers the
    # budget held at 256 of 256).
    assert AgentBudget(read_free=lambda: 10_000, read_machine=lambda: 2032).limit() == 2032


@pytest.mark.asyncio
async def test_a_full_budget_queues_and_a_release_admits_the_next():
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("a")
    waiting = asyncio.create_task(budget.acquire("b"))
    await _settle()
    assert not waiting.done()
    assert budget.state()["waiting"] == 1
    budget.release("a")
    await finished(waiting, "waiting")
    assert budget.holds("b") and not budget.holds("a")


@pytest.mark.asyncio
async def test_a_key_holds_one_slot_however_often_it_is_claimed():
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("a")
    await finished(budget.acquire("a"), 'budget.acquire("a")')
    assert budget.in_use == 1
    budget.release("a")
    assert budget.holds("a")
    budget.release("a")
    assert not budget.holds("a")


@pytest.mark.asyncio
async def test_a_person_is_admitted_before_background_work_that_queued_first(monkeypatch):
    # With no overdraft a person waits in line too, ahead of background work.
    monkeypatch.setattr(agent_budget, "PERSON_OVERDRAFT", 0)
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("busy")
    background = asyncio.create_task(budget.acquire("cron", priority=PRIORITY_BACKGROUND))
    await _settle()
    person = asyncio.create_task(budget.acquire("chat", priority=PRIORITY_PERSON))
    await _settle()
    budget.release("busy")
    await finished(person, "person")
    assert not background.done()
    budget.release("chat")
    await finished(background, "background")


@pytest.mark.asyncio
async def test_a_parent_lends_its_slot_to_one_child_at_a_time():
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("chat")
    budget.note_parent("subagent:1", "chat")
    budget.note_parent("subagent:2", "chat")
    # The parent's own slot fills the budget; its first child still runs.
    await finished(budget.acquire("subagent:1"), 'budget.acquire("subagent:1")')
    assert budget.in_use == 1
    second = asyncio.create_task(budget.acquire("subagent:2"))
    await _settle()
    assert not second.done()
    budget.release("subagent:1")
    await finished(second, "second")
    assert budget.in_use == 1


@pytest.mark.asyncio
async def test_a_full_budget_of_waiting_parents_cannot_deadlock_their_grandchildren():
    """Two chats fill the budget, each lends its slot to a sub-agent, and each
    sub-agent waits on one of its own: the grandchildren must run, or nothing ends."""
    budget = AgentBudget(read_free=lambda: 2, floor=0)
    for chat in ("chat-A", "chat-B"):
        await asyncio.create_task(budget.acquire(chat))
        budget.note_parent(f"sub-{chat}", chat)
        await finished(budget.acquire(f"sub-{chat}"), 'budget.acquire(f"sub-{chat}")')
        budget.note_parent(f"grand-{chat}", f"sub-{chat}")
    assert budget.in_use == 2
    await finished(budget.acquire("grand-chat-A"), 'budget.acquire("grand-chat-A")')
    await finished(budget.acquire("grand-chat-B"), 'budget.acquire("grand-chat-B")')
    # A sub-agent lends its one borrowed slot once at a time.
    budget.note_parent("grand2-chat-A", "sub-chat-A")
    second = asyncio.create_task(budget.acquire("grand2-chat-A"))
    await _settle()
    assert not second.done()
    budget.release("grand-chat-A")
    await finished(second, "second")


@pytest.mark.asyncio
async def test_a_borrower_outliving_its_parent_turn_takes_the_slot_as_its_own():
    """A turn that spawns one sub-agent and ends, over and over, would otherwise run
    any number of sub-agents on no slot at all."""
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    for n in range(4):
        await finished(budget.acquire("chat"), 'budget.acquire("chat")')
        budget.note_parent(f"sub-{n}", "chat")
        await finished(
            asyncio.create_task(budget.acquire(f"sub-{n}")),
            'asyncio.create_task(budget.acquire(f"sub-{n}"))',
        )
        budget.release("chat")
    assert budget.in_use == 4
    # The four running sub-agents fill the budget: the next turn waits for one.
    turn = asyncio.create_task(budget.acquire("chat"))
    await _settle()
    assert not turn.done()
    budget.release("sub-0")
    await finished(turn, "turn")


@pytest.mark.asyncio
async def test_a_lifecycle_holder_gives_back_only_its_own_claim():
    """A turn claiming the key after the holder went idle keeps its slot when the
    holder's own release finally comes."""
    budget = AgentBudget(read_free=lambda: 2, floor=0)
    await budget.acquire("voice")
    budget.give_back("voice")
    assert not budget.holds("voice")
    await budget.acquire("voice")  # a turn on the same key
    budget.release("voice")  # the lifecycle holder's own release, much later
    assert budget.holds("voice")
    budget.release("voice")  # the turn ends
    assert not budget.holds("voice")


@pytest.mark.asyncio
async def test_a_waiter_cancelled_as_the_line_moves_leaves_no_trace(monkeypatch):
    """A release walks the line between the cancel and the cancelled task's next step,
    and drops the waiter first."""
    monkeypatch.setattr(agent_budget, "PERSON_OVERDRAFT", 0)
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("a")
    keys = {"person": PRIORITY_PERSON, "child": agent_budget.PRIORITY_PERSON_CHILD}
    waiting = [
        asyncio.create_task(budget.acquire(key, priority=priority, share="lead"))
        for key, priority in keys.items()
    ]
    await _settle()
    for task in waiting:
        task.cancel()
    budget.release("a")
    await asyncio.gather(*waiting, return_exceptions=True)
    assert budget.state()["waiting"] == 0 and budget.in_use == 0
    assert (budget._person_keys, budget._person_children, budget._share_of) == (set(), set(), {})


@pytest.mark.asyncio
async def test_a_channel_member_cleared_and_reset_leaks_no_slot():
    """A channel member claims and gives back, re-claims and gives back after each
    clear or reset, and releases once when its life ends: nothing stays held."""
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    await budget.acquire("channel:member")
    budget.give_back("channel:member")
    for _ in range(3):  # a clear, a reset, another clear
        await budget.acquire("channel:member")
        budget.give_back("channel:member")
    budget.release("channel:member")  # the life's one release
    assert budget.in_use == 0 and not budget.holds("channel:member")
    # The key is clean: a later turn's claim and release balance.
    await budget.acquire("channel:member")
    budget.release("channel:member")
    assert budget.in_use == 0 and not budget.holds("channel:member")


@pytest.mark.asyncio
async def test_a_second_key_the_same_task_takes_is_no_child_of_the_first():
    """A long-lived task (a dispatch loop) that holds one chat's slot and takes
    another chat's takes a slot of its own: only ``note_parent`` makes a child."""
    budget = AgentBudget(read_free=lambda: 2, floor=0)
    await budget.acquire("chat-alice")
    await finished(budget.acquire("chat-bob"), 'budget.acquire("chat-bob")')
    assert budget.in_use == 2
    third = asyncio.create_task(budget.acquire("chat-carol"))
    await _settle()
    assert not third.done()
    third.cancel()
    with pytest.raises(asyncio.CancelledError):
        await third


@pytest.mark.asyncio
async def test_a_cancelled_waiter_leaves_the_line(monkeypatch):
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await budget.acquire("a")
    waiting = asyncio.create_task(budget.acquire("b"))
    await _settle()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert budget.state()["waiting"] == 0
    budget.release("a")
    assert budget.in_use == 0


def _provider_factory(created: list[str]):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        created.append(session_key)
        provider = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.context_usage_pct = lambda: 0.0
        provider.context_usage_unknown = lambda: False
        provider.context_window_tokens = lambda: 0
        provider.runtime_info = lambda: (None, None)
        provider.client._pid = None
        return provider

    return factory


@pytest.mark.asyncio
async def test_get_or_create_waits_in_line_before_it_creates_a_session(monkeypatch):
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 1)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    created: list[str] = []
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=_provider_factory(created))
    try:
        await AGENT_BUDGET.acquire("dashboard:other")
        claim = asyncio.create_task(
            mgr.get_or_create("dashboard:mine", start_priority=StartPriority.FOREGROUND)
        )
        await _settle()
        assert not claim.done()
        assert created == []
        AGENT_BUDGET.release("dashboard:other")
        await finished(claim, "claim")
        assert created == ["dashboard:mine"]
        assert AGENT_BUDGET.holds("dashboard:mine")
        mgr.release("dashboard:mine")
        assert not AGENT_BUDGET.holds("dashboard:mine")
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_retry_inside_one_claim_counts_nothing_extra(monkeypatch):
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 4)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=_provider_factory([]))
    boundary = mgr._allocation_boundary()
    real = boundary.get_or_create
    retried = []

    async def once_retrying(key, **kwargs):
        if not retried:
            retried.append(key)
            return await mgr.get_or_create(key, _won_race_retries=1)
        return await real(key, **kwargs)

    monkeypatch.setattr(boundary, "get_or_create", once_retrying)
    try:
        await mgr.get_or_create("dashboard:retry")
        assert retried == ["dashboard:retry"]
        mgr.release("dashboard:retry")
        assert not AGENT_BUDGET.holds("dashboard:retry")
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_full_line_moves_when_the_limit_grows_and_nobody_releases(monkeypatch):
    """Every holder waits on its own queued work, so nobody
    releases. Memory then frees (8 -> 13 on a test host); the line must still move,
    both when a new claim reads the larger limit and when nothing more arrives."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    capacity = [2]  # slots the host's memory buys in all; each holder uses one
    budget = AgentBudget(
        read_free=lambda: capacity[0] - budget.in_use, read_machine=lambda: 0, floor=0
    )
    monkeypatch.setattr(agent_budget, "LIMIT_TTL_SECS", -1.0)  # flake-ok: a cache age, not a wait
    monkeypatch.setattr(
        agent_budget, "_RECHECK_MIN_SECS", 0.0, raising=False
    )  # flake-ok: re-read at once
    await budget.acquire("holder-a")
    await budget.acquire("holder-b")
    queued = [asyncio.create_task(budget.acquire(f"worker-{n}")) for n in range(3)]
    await _settle()
    assert not any(t.done() for t in queued) and budget.in_use == 2

    capacity[0] = 3  # one slot frees and a new claim arrives: it reads the larger limit
    late = asyncio.create_task(budget.acquire("late"))
    await finished(queued[0], "queued[0]")
    await _settle()
    assert not late.done() and budget.in_use == 3

    capacity[0] = 6  # more frees and nothing else arrives: the line re-reads on its own
    await finished(asyncio.gather(*queued[1:], late), "asyncio.gather(*queued[1:], late)")
    assert budget.in_use == 6
    budget._reset_for_tests()


@pytest.mark.asyncio
async def test_a_claim_reset_and_claimed_again_is_released_by_one_release(monkeypatch):
    """D1 (final review): ``reset`` popped the held session without its budget claim,
    so a holder that reset and claimed again held two claims and its one release
    left the key holding a slot for the gateway's life (256 of them pinned it)."""
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 4)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=_provider_factory([]))
    key = "wf-pool:run1:0"
    try:
        await mgr.get_or_create(key)
        await mgr.reset(key)
        await mgr.get_or_create(key)
        mgr.release(key)
        assert not AGENT_BUDGET.holds(key)
        # The holder's late release of the permit the reset popped ends nothing more.
        await mgr.get_or_create(key)
        await mgr.reset(key)
        mgr.release(key)
        assert not AGENT_BUDGET.holds(key)
        assert AGENT_BUDGET.in_use == 0
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_off_a_claim_reset_and_claimed_again_takes_no_budget_count(monkeypatch):
    """With the Runtime Fabric off a session claim takes no agent-budget count, as on
    main, and a reset of a held session ends none."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 4)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=_provider_factory([]))
    key = "wf-pool:run1:0"
    try:
        await mgr.get_or_create(key)
        assert not AGENT_BUDGET.holds(key)
        await mgr.reset(key)
        await mgr.get_or_create(key)
        mgr.release(key)
        assert not AGENT_BUDGET.holds(key)
        assert AGENT_BUDGET.in_use == 0
    finally:
        await mgr.close_all()
