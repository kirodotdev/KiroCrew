"""A background claim heavier than one slot leaves the person burst free in the reading.

``AgentBudget._fits`` sizes a claim that weighs more than one slot (an engine of its
own, three slots; a sharing session that mounts every server, two) against the line
the budget keeps for lean claims, ``min(machine, slots held + free - PERSON_BURST_SLOTS)``,
floored at ``MIN_SLOTS`` and never above the limit, while a free reading stands. Every
claim of one slot or less decides against the limit exactly as before. A person's claim
and a conductor's own claim never carry a heavy weight (``reserve`` and
``_budget_claim`` drop it), so they decide as before too.

The 32 GB numbers come from the Runtime Fabric host: the agents slice's ``memory.max``
25,245 MiB and ``memory.high`` 23,667 MiB (read on the box), 380 MB per own engine,
198 MB per sharing Bot worker at its first turn, a 1,545 MiB slice base.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest

from kiro_crew.agent_budget import (
    EVERY_SERVER_WEIGHT,
    LEAN_WEIGHT,
    MIN_SLOTS,
    OWN_ENGINE_WEIGHT,
    PERSON_BURST_SLOTS,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    SESSION_COST_MB,
    AgentBudget,
    free_slots_for,
)
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


HEAVY = (EVERY_SERVER_WEIGHT, OWN_ENGINE_WEIGHT)
PRIORITIES = (PRIORITY_PERSON, PRIORITY_CONDUCTOR, PRIORITY_CHILD, PRIORITY_BACKGROUND)
SLICE_MAX_MIB = 25_245
SLICE_HIGH_MIB = 23_667
SLICE_BASE_MIB = 1_545
OWN_ENGINE_MB = 380
EVERY_SERVER_PEAK_MB = 198
MACHINE_32_GB = 230


class _Before(AgentBudget):
    """The decision before the heavy line: every claim fits the limit."""

    def _line(self, weight: float, limit: float) -> float:
        return limit


def _budget(free, machine=0, cls=AgentBudget, lifted=False, floor=0) -> AgentBudget:
    return cls(
        read_free=free if callable(free) else (lambda: free),
        read_machine=lambda: machine,
        floor=floor,
        cap_enabled=lambda: False,
        memory_lifted=lambda: lifted,
        engine_shares=lambda: True,
    )


def _exact(budget: AgentBudget) -> None:
    held = sum(h.slots * h.weight for h in budget._held.values() if not h.overdraft)
    assert budget.in_use == pytest.approx(held)


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def _heavy(weight: float) -> Any:
    """A fixed price that gives *weight*: an engine of its own, or an every-server floor."""
    if weight == OWN_ENGINE_WEIGHT:
        return True

    class _Floor:
        floor = weight

        def __call__(self) -> bool:
            return False

    return _Floor()


# -- invariant 1: the line never falls as the width rises, never above the limit ------


@pytest.mark.parametrize("machine", [0, 40, MACHINE_32_GB, 2032])
@pytest.mark.parametrize("weight", HEAVY)
def test_the_heavy_line_never_falls_as_the_width_rises_and_never_passes_the_limit(machine, weight):
    last = -1.0
    for free in range(0, 400):
        budget = _budget(free, machine)
        limit = budget.limit()
        line = budget._line(weight, limit)
        assert line <= limit
        assert line >= last
        last = line


@pytest.mark.parametrize("weight", HEAVY)
def test_with_no_free_reading_a_heavy_claim_fits_the_limit_as_before(weight):
    """No measured burst to keep (macOS while lifted, an unread host): the limit,
    which is the machine's size there, as before the heavy line."""
    budget = _budget(-1, MACHINE_32_GB, lifted=True)
    limit = budget.limit()
    assert budget._lean_priced is False
    assert budget._line(weight, limit) == limit == MACHINE_32_GB


@pytest.mark.parametrize("weight", HEAVY)
def test_on_a_small_host_a_heavy_claim_fits_half_the_limit_not_nothing(weight):
    """A reading that never holds the burst: the line is half the limit, at least
    MIN_SLOTS (never above the limit), so heavy claims still run beside other work."""
    for free, line in ((2, 4), (10, 5), (30, 15), (40, 20)):
        budget = _budget(free, MACHINE_32_GB)
        limit = budget.limit()
        assert budget._lean_limit < limit // 2
        assert budget._line(weight, limit) == min(limit, line)


# -- invariant 2: no starvation ------------------------------------------------------


@pytest.mark.parametrize("weight", HEAVY)
@pytest.mark.parametrize("lifted", [False, True])
def test_with_nothing_held_a_heavy_claim_is_granted_wherever_it_was(weight, lifted):
    for free, machine, floor in itertools.product(
        [-1, 0, 1, 2, 3, 5, 10, 34, 36, 37, 38, 60, 200], [0, 3, 8, 40, 230], [0, MIN_SLOTS]
    ):
        outcomes = []
        for cls in (AgentBudget, _Before):
            budget = _budget(free, machine, cls, lifted, floor)

            async def run(budget=budget) -> bool:
                task = asyncio.create_task(budget.acquire("solo", own_engine=_heavy(weight)))
                await _settle()
                granted = "solo" in budget._held
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return granted

            outcomes.append(asyncio.run(run()))
        assert outcomes[0] == outcomes[1], (free, machine, floor)


@pytest.mark.parametrize("weight", [25, 32, 48])
def test_with_nothing_held_a_claim_above_the_heavy_line_is_granted_up_to_the_limit(weight):
    """A claim the line cannot hold fits an empty budget while it is no heavier than
    the limit (48 here, a line of 24): the line keeps the burst only beside holders."""
    budget = _budget(48, 48)
    limit = budget.limit()
    assert budget._line(1.5, limit) < weight <= limit
    assert budget._fits(weight, limit)

    async def run() -> bool:
        task = asyncio.create_task(budget.acquire("solo", own_engine=_heavy(weight)))
        await _settle()
        granted = "solo" in budget._held
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return granted

    assert asyncio.run(run())


async def _behind(budget, head_weight, *claims):
    """Beside one held slot, queue an own-engine head of *head_weight*, then each of
    *claims* (name, kwargs); the names granted, the head's grant and the waiters left."""
    await budget.acquire("held")
    tasks = [asyncio.create_task(budget.acquire("head", own_engine=_heavy(head_weight)))]
    await _settle()
    for name, kwargs in claims:
        tasks.append(asyncio.create_task(budget.acquire(name, **kwargs)))
        await _settle()
    seen = ("head" in budget._held, sorted(budget._held.keys() - {"head", "held"}))
    waiting = len(budget._waiters)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return (*seen, waiting)


@pytest.mark.parametrize("weight", [49, 60])
def test_a_claim_above_the_machine_ceiling_holds_nobody_behind_it(weight):
    budget = _budget(48, 48)
    assert weight > budget.limit() == 48
    lean = ("lean", {"lean": True})
    heavy = ("heavy", {"own_engine": _heavy(8)})
    assert asyncio.run(_behind(budget, weight, lean, heavy)) == (False, ["heavy", "lean"], 1)


@pytest.mark.parametrize("weight", [49, 60])
@pytest.mark.parametrize("free", [1, 30, 48])
def test_a_claim_above_the_limit_runs_alone(weight, free):
    """No reading ever holds it, so it goes once nothing else is held, and work after it
    waits for it to end."""
    budget = _budget(free, 48)

    async def run() -> None:
        await budget.acquire("held")
        head = asyncio.create_task(budget.acquire("head", own_engine=_heavy(weight)))
        await _settle()
        assert not head.done()
        budget.release("held")
        await finished(head, "the claim no limit holds")
        late = asyncio.create_task(budget.acquire("late"))
        await _settle()
        assert not late.done()
        budget.release("head")
        await finished(late, "the work behind it")

    asyncio.run(run())


def test_below_the_danger_line_a_claim_above_the_limit_waits_out_the_hold():
    from kiro_crew.fabric_engine_capacity import LOW_HOLD_SECS, EngineCapacity

    now = [0.0]
    low = EngineCapacity(read_available_mb=lambda: 1.0, read_critical_mb=lambda: 2.0)
    budget = AgentBudget(
        read_free=lambda: 0, read_machine=lambda: 16, clock=lambda: now[0], capacity=low
    )

    async def run() -> None:
        head = asyncio.create_task(budget.acquire("head", own_engine=_heavy(24)))
        await _settle()
        assert not head.done()
        now[0] = LOW_HOLD_SECS
        budget._wake()
        await finished(head, "the claim past the hold")

    asyncio.run(run())


def test_a_claim_above_the_current_limit_but_under_the_machine_still_holds_the_line():
    budget = _budget(30, 48)
    assert 30 == budget.limit() < 40 <= 48
    assert asyncio.run(_behind(budget, 40, ("lean", {"lean": True}))) == (False, [], 2)


def test_with_the_machine_unknown_a_heavy_head_still_holds_the_line():
    budget = _budget(48, 0)
    assert asyncio.run(_behind(budget, 60, ("lean", {"lean": True}))) == (False, [], 2)


def test_a_persons_claim_behind_an_over_ceiling_head_is_granted():
    budget = _budget(48, 48)
    person = ("person", {"priority": PRIORITY_PERSON})
    assert asyncio.run(_behind(budget, 60, person)) == (False, ["person"], 1)


def test_a_head_of_exactly_the_machine_ceiling_holds_the_line_and_is_granted_when_empty():
    budget = _budget(48, 48)
    assert budget.limit() == 48

    async def run() -> tuple[Any, ...]:
        await budget.acquire("held")
        head = asyncio.create_task(budget.acquire("head", own_engine=_heavy(48)))
        await _settle()
        lean = asyncio.create_task(budget.acquire("lean", lean=True))
        await _settle()
        before = ("head" in budget._held, "lean" in budget._held)
        budget.release("held")
        await _settle()
        after = ("head" in budget._held, "lean" in budget._held)
        for task in (head, lean):
            task.cancel()
        await asyncio.gather(head, lean, return_exceptions=True)
        return before, after

    assert asyncio.run(run()) == ((False, False), (True, False))


@pytest.mark.parametrize("machine", [2, 3])
def test_a_four_slot_head_on_a_host_below_the_floor_holds_the_line_and_is_granted(machine):
    """The limit is floored at MIN_SLOTS, so a claim above the machine reading but not
    above the floor fits once the budget empties: it holds the lean claims behind it."""
    budget = _budget(100, machine, floor=MIN_SLOTS)
    assert budget.limit() == MIN_SLOTS

    async def run() -> tuple[Any, ...]:
        await budget.acquire("held")
        head = asyncio.create_task(budget.acquire("head", own_engine=_heavy(MIN_SLOTS)))
        await _settle()
        lean = [asyncio.create_task(budget.acquire(f"lean{i}", lean=True)) for i in range(5)]
        await _settle()
        before = ("head" in budget._held, sum(f"lean{i}" in budget._held for i in range(5)))
        budget.release("held")
        await _settle()
        after = ("head" in budget._held, sum(f"lean{i}" in budget._held for i in range(5)))
        for task in (head, *lean):
            task.cancel()
        await asyncio.gather(head, *lean, return_exceptions=True)
        return before, after

    assert asyncio.run(run()) == ((False, 0), (True, 0))


def test_a_claim_above_the_floor_and_the_machine_holds_nobody_on_a_tiny_host():
    budget = _budget(100, 2, floor=MIN_SLOTS)
    assert budget.limit() == MIN_SLOTS < 5
    assert asyncio.run(_behind(budget, 5, ("lean", {"lean": True}))) == (False, ["lean"], 1)


# -- invariant 3: in_use stays the sum of the held weights ---------------------------


def test_in_use_is_exact_through_grant_reprice_overdraft_release_and_a_cancelled_waiter():
    engine = {"own": True}

    class _Price:
        floor = EVERY_SERVER_WEIGHT

        def __call__(self) -> bool:
            return engine["own"]

    async def run() -> None:
        budget = _budget(60)  # limit 60, line 30 (half the limit; the lean line is 26)
        tasks = [
            asyncio.create_task(budget.acquire(f"w-{n}", own_engine=_Price())) for n in range(12)
        ]
        await _settle()
        assert len(budget._held) == 10 and budget.in_use == 10 * OWN_ENGINE_WEIGHT
        _exact(budget)
        engine["own"] = False
        budget._wake()  # re-price 3 -> 2, then the line admits more at 2
        await _settle()
        assert {h.weight for h in budget._held.values()} == {EVERY_SERVER_WEIGHT}
        _exact(budget)
        fill = [
            asyncio.create_task(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD))
            for n in range(60)
        ]
        await _settle()
        person = asyncio.create_task(budget.acquire("person", priority=PRIORITY_PERSON))
        await _settle()
        assert budget._held["person"].overdraft
        _exact(budget)
        tasks[-1].cancel()
        await asyncio.gather(tasks[-1], return_exceptions=True)
        _exact(budget)
        for key in list(budget._held):
            budget.release(key)
            _exact(budget)
        await _settle()
        for key in list(budget._held):
            budget.release(key)
        for task in [*tasks, *fill, person]:
            task.cancel()
        await asyncio.gather(*tasks, *fill, person, return_exceptions=True)
        assert budget.in_use == 0

    asyncio.run(run())


# -- invariant 4: a claim of one slot or less decides as before the heavy line ------


@pytest.mark.parametrize("priority", PRIORITIES)
@pytest.mark.parametrize("lean", [False, True])
def test_a_claim_of_one_slot_or_less_decides_as_before(priority, lean):
    for free, machine, held, heavy_held in itertools.product(
        [-1, 0, 2, 5, 34, 37, 38, 60, 120], [0, 8, 40, 230], [0, 1, 3, 20, 36, 50], [0, 1]
    ):
        outcomes = []
        for cls in (AgentBudget, _Before):
            budget = _budget(free, machine, cls)
            budget.limit()
            for n in range(held):
                budget._grant(f"h-{n}", _held_one())
            if heavy_held:
                budget._grant("heavy", _held_one(OWN_ENGINE_WEIGHT))

            async def run(budget=budget) -> tuple:
                task = asyncio.create_task(budget.acquire("c", priority=priority, lean=lean))
                await _settle()
                result = ("c" in budget._held, budget.in_use)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return result

            outcomes.append(asyncio.run(run()))
        assert outcomes[0] == outcomes[1], (free, machine, held, heavy_held)


def _held_one(weight: float = 1.0):
    from kiro_crew.agent_budget import _Held

    return _Held(1, weight=weight)


# -- invariant 5: the 32 GB rows -----------------------------------------------------


def _slice_free(ceiling_mib: int, per_claim_mb: int, budget_ref: list, trough_mib: int = 0):
    """The free reading of the agents slice: its ceiling less the base, the held claims'
    memory, and (at a trough) a share that has not shown yet, in slots."""

    def read() -> int:
        budget = budget_ref[0]
        held = sum(1 for h in budget._held.values() if not h.overdraft)
        working = SLICE_BASE_MIB + held * per_claim_mb - trough_mib
        return free_slots_for((ceiling_mib - working) / 1024)

    return read


def _run_row(cls, price, ceiling, per_claim, n, trough_mib=0):
    """*n* claims of *price*, the reading taken again before each grant (as a 30 s
    TTL re-read would over a ramp), then, with *trough_mib*, one reading that much too
    low on the held claims' memory (the 3a shape: claims granted on it, the memory back
    after). Returns how many are held at once."""
    ref: list = []
    state = {"trough": 0}
    free = _slice_free(ceiling, per_claim, ref)
    budget = _budget(lambda: free() + state["trough"], MACHINE_32_GB, cls)
    ref.append(budget)

    async def run() -> int:
        tasks = []
        for i in range(n):
            budget._limit = None  # the reading is taken again
            tasks.append(asyncio.create_task(budget.acquire(f"w-{i}", own_engine=price)))
            await _settle()
        if trough_mib:
            state["trough"] = trough_mib // SESSION_COST_MB
            budget._limit = None
            budget._wake()
            await _settle()
            state["trough"] = 0
        held = len(budget._held)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return held

    return asyncio.run(run())


def test_100_own_engine_claims_leave_the_person_burst_and_a_person_fits_without_overdraft(
    monkeypatch,
):
    """Registry mode, 32 GB: memory.high 23,667 MiB binds, 380 MB an own engine."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    ref: list = []
    budget = _budget(_slice_free(SLICE_HIGH_MIB, OWN_ENGINE_MB, ref), MACHINE_32_GB)
    ref.append(budget)

    async def run() -> tuple:
        tasks = []
        for i in range(100):
            budget._limit = None
            tasks.append(asyncio.create_task(budget.acquire(f"w-{i}", own_engine=True)))
            await _settle()
        workers = len(budget._held)
        budget._limit = None
        free_slots = budget.limit() - budget.in_use
        await finished(budget.acquire("person", priority=PRIORITY_PERSON), "a claim")
        overdraft = budget._held["person"].overdraft
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return workers, free_slots, overdraft

    workers, free_slots, overdraft = asyncio.run(run())
    assert free_slots >= PERSON_BURST_SLOTS
    assert overdraft is False
    assert workers == 41
    assert _run_row(_Before, True, SLICE_HIGH_MIB, OWN_ENGINE_MB, 100) == 52


def test_300_every_server_claims_hold_fewer_at_once_and_leave_room_under_memory_max(monkeypatch):
    """Sharing, 32 GB: only memory.max 25,245 MiB stands (MemoryHigh lifted), 198 MB
    each at the first turn; then a reading 5 GB too low (the 3a shape)."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    price = _heavy(EVERY_SERVER_WEIGHT)

    def room(held: int) -> int:
        return SLICE_MAX_MIB - SLICE_BASE_MIB - held * EVERY_SERVER_PEAK_MB

    rows = {
        (cls.__name__, trough): _run_row(
            cls, price, SLICE_MAX_MIB, EVERY_SERVER_PEAK_MB, 300, trough
        )
        for cls in (AgentBudget, _Before)
        for trough in (0, 5120)
    }
    held = {key: (n, room(n)) for key, n in rows.items()}
    assert held == {
        ("AgentBudget", 0): (87, 6_474),
        ("AgentBudget", 5120): (107, 2_514),
        ("_Before", 0): (109, 2_118),
        ("_Before", 5120): (115, 930),
    }


def test_1000_lean_claims_are_all_granted_with_none_waiting_as_before(monkeypatch):
    """Row 2: 11.5 MB a lean worker, MemAvailable 27.3 GB before the dispatch."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    for cls in (AgentBudget, _Before):
        ref: list = []

        def read(ref=ref) -> int:
            held = len(ref[0]._held)
            return free_slots_for((27_300 - held * 11.5) / 1024)

        budget = _budget(read, MACHINE_32_GB, cls)
        ref.append(budget)

        async def run(budget=budget) -> None:
            for i in range(1000):
                budget._limit = None
                await finished(budget.acquire(f"dashboard:chat-{i}-1", lean=True), "a claim")

        asyncio.run(run())
        assert len(budget._held) == 1000 and not budget._waiters
        assert budget.in_use == pytest.approx(1000 * LEAN_WEIGHT)
