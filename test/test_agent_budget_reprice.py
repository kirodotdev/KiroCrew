"""A held claim granted an engine's weight is weighed at one slot once its price says
the engine shares, and the budget stays exact.

A claim's own-engine price is asked when it is granted
(``agent_budget._engine``). A claim granted while the engine was not yet known
to share weighs :data:`~kiro_crew.agent_budget.OWN_ENGINE_WEIGHT`; once the first
KAS start notes that the engine shares, the next pass of the line
(``AgentBudget._reprice``, at the head of ``_wake``) weighs it at one slot, never
lean, and drops its price so it is not asked again. A price that still says an
engine (not sharing, a pin no start has read, a price that raises) is never
re-weighed.
"""

from __future__ import annotations

import asyncio
import random

import pytest
from runtime_fabric_fakes import Clock

from kiro_crew import agent_budget
from kiro_crew.agent_budget import (
    OWN_ENGINE_WEIGHT,
    PARK_SECS,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished


@pytest.fixture
def held_reading(monkeypatch) -> None:
    """The budget's own clock, held: no reading ages and no grant warms up in a case."""
    ManualClock().install(monkeypatch, agent_budget)


# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures(
    "runtime_fabric_on", "budget_reads_planted_memory", "held_reading"
)


class _Engine:
    """What the last KAS start noted: None before any, then True or False."""

    def __init__(self) -> None:
        self.shares: bool | None = None
        self.asked = 0

    def price(self) -> bool:
        self.asked += 1
        return self.shares is not True


def _budget(free: int = 240, clock: Clock | None = None, cap: bool = False) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: 0,
        floor=0,
        clock=clock or Clock(),
        cap_enabled=lambda: cap,
        memory_lifted=lambda: False,
        engine_shares=lambda: False,
    )


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def _exact(budget: AgentBudget) -> None:
    """``in_use`` is the sum of what each claim holds now, and never negative."""
    held = sum(h.slots * h.weight for h in budget._held.values() if not h.overdraft)
    assert budget.in_use == pytest.approx(held)
    assert budget.in_use >= -1e-9
    assert budget._lean_held == sum(1 for h in budget._held.values() if h.weight < 1.0)


def test_the_first_wave_is_weighed_at_one_slot_on_the_recheck_with_no_release():
    """No claim ends: the recheck timer's pass after the note weighs the first wave at
    one slot each, and the waiters behind it are granted."""
    engine = _Engine()

    async def run() -> None:
        budget = _budget(free=240)
        tasks = [
            asyncio.create_task(budget.acquire(f"w-{n}", own_engine=engine.price))
            for n in range(300)
        ]
        await _settle()
        first = list(budget._held)
        # An engine's weight fits the line that keeps PERSON_BURST_SLOTS free: 240 - 34.
        assert len(first) == 68 and budget.in_use == 68 * OWN_ENGINE_WEIGHT
        engine.shares = True
        budget._recheck(asyncio.get_running_loop())  # the timer's callback, no release
        await _settle()
        assert {budget._held[key].weight for key in first} == {1.0}
        assert len(budget._held) == 240 and budget.in_use == 240.0
        _exact(budget)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for key in list(budget._held):
            budget.release(key)
        assert budget.in_use == 0.0

    asyncio.run(run())


def _raises() -> bool:
    raise RuntimeError("unreadable price")


@pytest.mark.parametrize("case", ["noted not sharing", "pin no start has read", "price raises"])
def test_a_price_that_still_says_an_engine_is_never_reweighed(case):
    engine = _Engine()
    engine.shares = None if case == "pin no start has read" else False
    price = _raises if case == "price raises" else engine.price

    async def run() -> None:
        budget = _budget(free=10)
        await finished(budget.acquire("w-0", own_engine=price), "a claim")
        for _ in range(3):
            budget._wake()
            budget._recheck(asyncio.get_running_loop())
        assert budget._held["w-0"].weight == OWN_ENGINE_WEIGHT
        assert budget.in_use == OWN_ENGINE_WEIGHT
        budget.release("w-0")
        assert budget.in_use == 0.0

    asyncio.run(run())


def test_a_claim_is_reweighed_once_and_its_price_is_not_asked_again():
    engine = _Engine()

    async def run() -> None:
        budget = _budget(free=10)
        await finished(budget.acquire("w-0", own_engine=engine.price), "a claim")
        engine.shares = True
        budget._wake()
        asked = engine.asked
        assert budget._held["w-0"].weight == 1.0 and budget._held["w-0"].price is False
        engine.shares = False  # whatever it would say now, it is not asked
        for _ in range(3):
            budget._wake()
        assert engine.asked == asked
        assert budget._held["w-0"].weight == 1.0 and budget.in_use == 1.0

    asyncio.run(run())


@pytest.mark.parametrize("seed", range(40))
def test_the_budget_stays_exact_over_random_interleavings(seed):
    """Claims priced at grant, released before and after the re-weigh, parked and
    retrying while re-weighed, a person over a full budget, a borrower whose lender
    ends, readiness cleared (a restart) and noted again, given back: after each step
    ``in_use`` is what the claims hold, and once every claim ends everything is 0."""
    rng = random.Random(seed)
    clock = Clock()
    engine = _Engine()

    async def run() -> None:
        budget = _budget(free=12, clock=clock, cap=True)
        tasks: list[asyncio.Task[None]] = []
        claims: list[str] = []
        reweighed = 0
        reprice = budget._reprice

        def counted() -> None:
            nonlocal reweighed
            before = {key: held.weight for key, held in budget._held.items()}
            reprice()
            reweighed += sum(
                1
                for key, held in budget._held.items()
                if before.get(key) == OWN_ENGINE_WEIGHT and held.weight == 1.0
            )

        budget._reprice = counted  # type: ignore[method-assign]
        # One claim granted before any note stays to the end: the re-weigh always has one.
        await finished(budget.acquire("pinned", own_engine=engine.price), "a claim")

        def others() -> list[str]:
            return [key for key in budget._held if key != "pinned"]

        def own(n: int):
            return rng.choice([engine.price, engine.price, _raises, True, False])

        for step in range(160):
            op = rng.randrange(10)
            key = f"k-{rng.randrange(30)}"
            if op <= 2:
                priority = rng.choice(
                    [PRIORITY_BACKGROUND, PRIORITY_CHILD, PRIORITY_PERSON, PRIORITY_BACKGROUND]
                )
                tasks.append(
                    asyncio.create_task(
                        budget.acquire(key, priority=priority, own_engine=own(step))
                    )
                )
                claims.append(key)
            elif op == 3 and others():
                budget.release(rng.choice(others()))
            elif op == 4:
                engine.shares = rng.choice([True, True, False, None])
            elif op == 5 and budget._held:
                held_key = rng.choice(list(budget._held))  # the pinned claim may park
                budget.note_in_tool(held_key, True)
                clock.now += PARK_SECS + 1
                budget._sweep_parked()
            elif op == 6 and budget._held:
                held = budget._held[rng.choice(list(budget._held))]
                if held.agent:
                    budget._recount(held, retrying=not held.retrying)
            elif op == 7:
                parent = f"k-{rng.randrange(30)}"
                budget.note_parent(key, parent)
            elif op == 8 and others():
                budget.give_back(rng.choice(others()))
            else:
                budget._recheck(asyncio.get_running_loop())
            await _settle()
            _exact(budget)
        engine.shares = True
        budget._wake()
        _exact(budget)
        assert budget._held["pinned"].weight == 1.0
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        while budget._held:
            budget._given_back.clear()
            budget.release(next(iter(budget._held)))
            _exact(budget)
        assert budget.in_use == 0.0
        assert budget._held == {}
        assert budget._lean_held == 0
        assert budget.agent_in_flight == 0 and budget._parked == 0
        assert reweighed > 0  # the interleaving reached the re-weigh
        budget._reset_for_tests()

    asyncio.run(run())


def test_a_parked_and_a_retrying_claim_are_reweighed_and_their_counts_stay():
    clock = Clock()
    engine = _Engine()

    async def run() -> None:
        budget = _budget(free=40, clock=clock, cap=True)  # room for two engines past the burst
        await finished(budget.acquire("parked", own_engine=engine.price), "a claim")
        await finished(budget.acquire("retrying", own_engine=engine.price), "a claim")
        budget.note_in_tool("parked", True)
        clock.now += PARK_SECS + 1
        budget._sweep_parked()
        budget._recount(budget._held["retrying"], retrying=True)
        counts = (budget.agent_in_flight, budget._parked)
        engine.shares = True
        budget._wake()
        assert [budget._held[k].weight for k in ("parked", "retrying")] == [1.0, 1.0]
        assert (budget.agent_in_flight, budget._parked) == counts and budget.in_use == 2.0
        budget._count_again("retrying")
        budget.note_in_tool("parked", False)
        budget.release("parked")
        budget.release("retrying")
        assert budget.in_use == 0.0 and budget.agent_in_flight == 0 and budget._parked == 0

    asyncio.run(run())


def test_a_claim_granted_from_the_line_at_an_engine_is_reweighed_after_the_note():
    """It waited in a full line, was granted from ``_wake`` while readiness was still
    unknown (an engine's weight), then the note said shares: one slot."""
    engine = _Engine()

    async def run() -> None:
        budget = _budget(free=4)
        for n in range(4):
            await finished(budget.acquire(f"plain-{n}"), "a claim")
        waiter = asyncio.create_task(budget.acquire("waiter", own_engine=engine.price))
        await _settle()
        assert "waiter" not in budget._held
        for n in range(3):
            budget.release(f"plain-{n}")  # room for an engine: granted from _wake
        await _settle()
        assert budget._held["waiter"].weight == OWN_ENGINE_WEIGHT
        engine.shares = True
        budget._wake()
        assert budget._held["waiter"].weight == 1.0 and budget.in_use == 2.0
        await waiter
        budget.release("waiter")
        budget.release("plain-3")
        assert budget.in_use == 0.0

    asyncio.run(run())
