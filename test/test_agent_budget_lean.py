"""A lean claim's slot weighs its measured price (``agent_budget.LEAN_WEIGHT``).

The readers are faked in slots, as in ``test_agent_budget_width``: ``read_free`` is the
slots the free reading buys, ``read_machine`` the machine ceiling. Every case here
fails on a budget that counts each held slot as one.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from kiro_crew.agent_budget import (
    LEAN_WEIGHT,
    NOT_READ,
    PERSON_BURST_SLOTS,
    PERSON_OVERDRAFT,
    PRIORITY_BACKGROUND,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


def _budget(free: int, machine: int, *, lifted: bool = True) -> tuple[AgentBudget, list[int]]:
    reading = [free]
    budget = AgentBudget(
        read_free=lambda: reading[0],
        read_machine=lambda: machine,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: lifted,
        engine_shares=lambda: True,
    )
    return budget, reading


async def _hold(budget: AgentBudget, keys: list[str], **kw) -> None:
    for key in keys:
        await finished(budget.acquire(key, **kw), f"acquire {key}")


async def _pending(budget: AgentBudget, key: str, **kw) -> asyncio.Task[None]:
    task = asyncio.ensure_future(budget.acquire(key, **kw))
    for _ in range(3):
        await asyncio.sleep(0)
    return task


def _reread(budget: AgentBudget) -> None:
    budget._limit = None  # the next read is a new reading
    budget.limit()


@pytest.mark.asyncio
async def test_lean_claims_fit_the_machine_at_their_own_price():
    budget, _ = _budget(free=100_000, machine=230)
    await _hold(budget, [f"w{n}" for n in range(1472)], lean=True)
    assert budget.in_use == 1472 * LEAN_WEIGHT == 230
    assert budget.lean_held == 1472
    late = await _pending(budget, "w-late", lean=True)
    assert not late.done()
    late.cancel()


@pytest.mark.asyncio
async def test_a_held_lean_slot_read_again_as_free_never_passes_the_machine():
    budget, reading = _budget(free=100_000, machine=230)
    await _hold(budget, [f"w{n}" for n in range(1472)], lean=True)
    reading[0] = 2000  # their memory not taken yet: read again as free
    _reread(budget)
    lean = await _pending(budget, "w-next", lean=True)
    other = await _pending(budget, "step")
    assert not lean.done() and not other.done()
    lean.cancel()
    other.cancel()


@pytest.mark.asyncio
async def test_a_person_overdraws_when_a_person_slot_does_not_fit():
    budget, _ = _budget(free=100_000, machine=230)
    await _hold(budget, [f"w{n}" for n in range(1471)], lean=True)
    assert budget.in_use == pytest.approx(229.84375)
    await finished(budget.acquire("chat", priority=PRIORITY_PERSON), "person")
    assert budget.overdrawn == 1 and budget.state()["waiting"] == 0


@pytest.mark.asyncio
async def test_a_non_lean_head_is_not_passed_by_a_lean_waiter():
    budget, _ = _budget(free=100_000, machine=10)
    await _hold(budget, [f"s{n}" for n in range(9)])
    await _hold(budget, [f"w{n}" for n in range(3)], lean=True)
    assert 10 - budget.in_use < 1
    head = await _pending(budget, "conductor", priority=PRIORITY_CONDUCTOR)
    lean = await _pending(budget, "w-next", lean=True)
    assert not head.done() and not lean.done()
    budget.release("s0")
    await finished(head, "head")
    head.cancel()
    lean.cancel()


@pytest.mark.asyncio
async def test_with_no_free_reading_behind_the_ceiling_a_lean_claim_weighs_one_slot():
    """The macOS branch and an unread, lifted host take the machine alone."""
    budget, _ = _budget(free=NOT_READ, machine=10)
    await _hold(budget, [f"w{n}" for n in range(10)], lean=True)
    assert budget.in_use == 10 and budget.lean_held == 0
    late = await _pending(budget, "w-late", lean=True)
    assert not late.done()
    late.cancel()


@pytest.mark.asyncio
async def test_lean_claims_stop_at_free_less_the_burst_and_then_weigh_one_slot():
    budget, _ = _budget(free=50, machine=1000)
    line = 50 - PERSON_BURST_SLOTS
    at_price = int(line / LEAN_WEIGHT)
    await _hold(budget, [f"w{n}" for n in range(at_price)], lean=True)
    assert budget.lean_held == at_price
    before = budget.in_use
    await _hold(budget, ["w-past"], lean=True)
    # Past the line the same claim is weighed one slot and still granted.
    assert budget.lean_held == at_price and budget.in_use == before + 1
    await _hold(budget, ["step"])
    assert budget.in_use == before + 2


@pytest.mark.asyncio
async def test_below_the_burst_a_lean_claim_is_decided_as_a_whole_slot():
    """A free reading under the burst: lean claims take exactly a whole slot's grants."""
    rng = random.Random(7)
    plan = [(rng.random() < 0.6, rng.randrange(0, 40)) for _ in range(300)]
    outcomes = []
    for lean in (True, False):
        budget, _ = _budget(free=PERSON_BURST_SLOTS - 4, machine=200)
        held: list[str] = []
        seen = []
        tasks = []
        for n, (take, pick) in enumerate(plan):
            if take or not held:
                task = await _pending(budget, f"k{n}", lean=lean)
                tasks.append(task)
                if task.done():
                    held.append(f"k{n}")
            else:
                budget.release(held.pop(pick % len(held)))
                for _ in range(3):
                    await asyncio.sleep(0)
            seen.append((budget.in_use, budget.lean_held, budget.state()["waiting"]))
        for task in tasks:
            task.cancel()
        outcomes.append(seen)
    assert outcomes[0] == outcomes[1]


@pytest.mark.asyncio
async def test_a_slot_gives_back_the_weight_it_was_granted():
    budget, reading = _budget(free=100, machine=1000)
    await _hold(budget, ["lean-a"], lean=True)
    assert budget.in_use == LEAN_WEIGHT
    reading[0] = PERSON_BURST_SLOTS  # the line drops under the next claim
    _reread(budget)
    await _hold(budget, ["lean-b"], lean=True)
    assert budget.in_use == LEAN_WEIGHT + 1
    budget.release("lean-a")
    assert budget.in_use == 1 and budget.lean_held == 0
    budget.release("lean-b")
    assert budget.in_use == 0


def _reference_today(plan, free: int, machine: int, overdraft: int):
    """Today's whole-slot rule for person and background claims, no parents: the
    line is (priority, arrival); the head is granted while ``in_use < limit``; a
    person head past a full limit takes the overdraft while fewer than
    ``overdraft`` do; the limit is ``min(machine, held at the reading + free)``,
    re-read where the plan says."""
    held: dict[str, bool] = {}  # key -> overdraft
    line: list[tuple[int, int, str]] = []
    limit = min(machine, free)
    seen = []

    def in_use() -> int:
        return sum(1 for o in held.values() if not o)

    def wake() -> None:
        line.sort()
        while line:
            prio, _seq, key = line[0]
            if in_use() < limit:
                line.pop(0)
                held[key] = False
            elif prio == PRIORITY_PERSON and sum(held.values()) < overdraft:
                line.pop(0)
                held[key] = True
            else:
                return

    for n, (op, prio, pick) in enumerate(plan):
        if op == "read":
            limit = min(machine, in_use() + free)
            wake()
        elif op == "take":
            line.append((prio, n, f"k{n}"))
            wake()
        elif held:
            key = sorted(held)[pick % len(held)]
            del held[key]
            wake()
        seen.append((in_use(), len(line), sum(held.values())))
    return seen


@pytest.mark.asyncio
async def test_with_no_lean_holder_every_decision_is_todays(monkeypatch):
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    rng = random.Random(11)
    plan = []
    for _ in range(2000):
        r = rng.random()
        op = "read" if r < 0.05 else ("take" if r < 0.6 else "release")
        prio = PRIORITY_PERSON if rng.random() < 0.1 else PRIORITY_BACKGROUND
        plan.append((op, prio, rng.randrange(0, 1000)))
    free, machine = 40, 60
    budget, _ = _budget(free=free, machine=machine)
    tasks: dict[str, asyncio.Task[None]] = {}
    seen = []
    for n, (op, prio, pick) in enumerate(plan):
        if op == "read":
            _reread(budget)
            budget._wake()
        elif op == "take":
            tasks[f"k{n}"] = asyncio.ensure_future(budget.acquire(f"k{n}", priority=prio))
        else:
            held = sorted(k for k, t in tasks.items() if t.done() and not t.cancelled())
            if held:
                key = held[pick % len(held)]
                budget.release(key)
                del tasks[key]
        for _ in range(3):
            await asyncio.sleep(0)
        seen.append((budget.in_use, budget.state()["waiting"], budget.overdrawn))
    for task in tasks.values():
        task.cancel()
    assert seen == _reference_today(plan, free, machine, PERSON_OVERDRAFT)


@pytest.mark.asyncio
async def test_the_queued_line_keeps_whole_numbers_and_appends_the_weights(caplog):
    """Harnesses grep ``queued \\(in use (\\d+) of (\\d+), (\\d+) waiting\\)``."""
    import logging
    import re

    budget, _ = _budget(free=100_000, machine=10)
    await _hold(budget, [f"s{n}" for n in range(9)])
    await _hold(budget, [f"w{n}" for n in range(3)], lean=True)
    with caplog.at_level(logging.INFO, logger="kiro_crew.agent_budget"):
        late = await _pending(budget, "step")
    text = "\n".join(r.getMessage() for r in caplog.records)
    found = re.findall(r"agent budget: queued \(in use (\d+) of (\d+), (\d+) waiting\)", text)
    assert found == [("10", "10", "1")]
    assert "weight 9.47, lean 3" in text
    late.cancel()


@pytest.mark.asyncio
async def test_a_reserve_of_more_than_one_slot_weighs_whole_slots():
    """The lean line is checked for one slot, so lean prices a one-slot claim only."""
    budget, _ = _budget(free=100_000, machine=230)
    await finished(budget.reserve("run", 2, lean=True), "reserve 2")
    assert budget.in_use == 2 and budget.lean_held == 0


@pytest.mark.asyncio
async def test_a_persons_claim_is_never_lean_even_when_told_so():
    """A person's claim weighs a whole slot at the budget, whatever its caller passes."""
    budget, _ = _budget(free=100_000, machine=230)
    await finished(budget.acquire("chat", priority=PRIORITY_PERSON, lean=True), "person")
    assert budget.in_use == 1 and budget.lean_held == 0
