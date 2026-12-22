"""A heavy waiter held only by its own line never holds back a claim behind it.

A claim heavier than one slot fits its line (``AgentBudget._line``), which keeps the
person burst free; it can wait while the limit still has room. ``_wake`` lets a later
waiter of one slot or less that fits pass such a waiter, as it lets one pass a waiter
held back by a throttle or the learned cap. Claims heavier than a slot keep their order
among themselves, and waiters that are full at the limit keep theirs. So a person's claim, a conductor's turn, a child, a one-slot background claim
and a lean claim start where they started before the line existed, before and after
``BACKGROUND_PROMOTE_SECS``.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.agent_budget import (
    BACKGROUND_PROMOTE_SECS,
    EVERY_SERVER_WEIGHT,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


@pytest.fixture(autouse=True)
def _budget_clock_still(_floor_monkeypatch):
    """The budget's reading age and warm charges read ``time.monotonic``
    (``LIMIT_TTL_SECS``, ``WARM_SECS``): held still, so a slow runner never re-reads the
    limit part-way through a scene and moves the line a case pins."""
    from kiro_crew import agent_budget
    from kiro_crew.testing.clock import ManualClock

    ManualClock().install(_floor_monkeypatch, agent_budget)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _EveryServer:
    """A sharing every-server price: weighs ``EVERY_SERVER_WEIGHT``."""

    floor = EVERY_SERVER_WEIGHT

    def __call__(self) -> bool:
        return False


class _FourSlots(_EveryServer):
    """A price of four slots: main's price of a process outside the sharing backend."""

    floor = 4.0


class _NoLine(AgentBudget):
    """Before the heavy line: every claim fits the limit."""

    def _line(self, weight: float, limit: float) -> float:
        return limit


#: The 32 GB sharing row's width: 208 slots, lean line 174 (the reading held so).
WIDTH = 208


def _budget(cls=AgentBudget, clock=None, width=WIDTH, lifted=False) -> AgentBudget:
    ref: list = []

    def read() -> int:
        if width < 0:
            return -1
        return max(0, int(width - ref[0].in_use))

    budget = cls(
        read_free=read,
        read_machine=lambda: 230,
        floor=0,
        clock=clock or _Clock(),
        cap_enabled=lambda: False,
        memory_lifted=lambda: lifted,
        engine_shares=lambda: True,
    )
    ref.append(budget)
    return budget


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


#: The light claims of the scene: key -> acquire's keywords.
LIGHT = {
    **{f"bg-{n}": {"priority": PRIORITY_BACKGROUND} for n in range(5)},
    **{f"dashboard:chat-{n}-1": {"priority": PRIORITY_BACKGROUND, "lean": True} for n in range(5)},
    "child": {"priority": PRIORITY_CHILD},
    "conductor": {"priority": PRIORITY_CONDUCTOR},
    "person": {"priority": PRIORITY_PERSON},
}


def _scene(cls) -> tuple[set, set, int]:
    """90 every-server claims, then the light claims; then 121 s later a new child.
    Returns (light keys started at once, started after 121 s incl. the new child,
    heavy claims held)."""
    clock = _Clock()
    budget = _budget(cls, clock)

    async def run() -> tuple[set, set, int]:
        tasks = [
            asyncio.create_task(budget.acquire(f"es-{n}", own_engine=_EveryServer()))
            for n in range(90)
        ]
        await _settle()
        for key, kw in LIGHT.items():
            tasks.append(asyncio.create_task(budget.acquire(key, **kw)))
        await _settle()
        first = {k for k in LIGHT if k in budget._held}
        clock.now += BACKGROUND_PROMOTE_SECS + 1
        tasks.append(asyncio.create_task(budget.acquire("child-2", priority=PRIORITY_CHILD)))
        await _settle()
        later = {k for k in [*LIGHT, "child-2"] if k in budget._held}
        heavy = sum(1 for k in budget._held if k.startswith("es-"))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return first, later, heavy

    return asyncio.run(run())


def test_the_mixed_scene_starts_every_light_claim_at_once_as_before_the_line():
    everyone = set(LIGHT)
    before_first, before_later, before_heavy = _scene(_NoLine)
    assert before_first == everyone and before_later == everyone | {"child-2"}
    assert before_heavy == 90
    first, later, heavy = _scene(AgentBudget)
    assert (first, later) == (before_first, before_later)
    assert heavy == 87  # the line, 174 slots, holds the other 3


def _engine_behind_every_server_stream(rounds: int) -> tuple[bool, int]:
    """33 every-server holders fill the line (free 100: limit 100, line 66); a 3-slot
    claim waits at its line; then each round a 2-slot holder ends and a new 2-slot
    claim arrives. Returns (the 3-slot claim granted, rounds it took)."""
    budget = AgentBudget(
        read_free=lambda: 100,
        read_machine=lambda: 230,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )

    async def run() -> tuple[bool, int]:
        tasks = []
        for n in range(33):
            await finished(budget.acquire(f"e-{n}", own_engine=_EveryServer()), "a holder")
        engine = asyncio.create_task(budget.acquire("engine", own_engine=True))
        await _settle()
        taken = 0
        for r in range(rounds):
            tasks.append(asyncio.create_task(budget.acquire(f"n-{r}", own_engine=_EveryServer())))
            await _settle()
            holders = [k for k in budget._held if k != "engine" and not k.startswith(f"n-{r}")]
            budget.release(holders[0])
            await _settle()
            taken = r + 1
            if engine.done():
                break
        granted = engine.done()
        for task in [engine, *tasks]:
            task.cancel()
        await asyncio.gather(engine, *tasks, return_exceptions=True)
        return granted, taken

    return asyncio.run(run())


def test_a_two_slot_claim_never_passes_a_three_slot_claim_held_at_its_line():
    granted, rounds = _engine_behind_every_server_stream(200)
    assert granted and rounds == 2  # 64 + 3 > 66 after one release, 62 + 3 after two


def _fairest_scene(head_kw: dict, pick_kw: dict) -> AgentBudget:
    """A full limit of 40 (share ``a`` holds it), then in line: a 3-slot claim (share
    ``x``), the head of share ``a`` and a pick of share ``b``, which holds nothing and so
    is the fairest. The reading then reads 36 free: limit 76, line 42 with 40 held, so
    the 3-slot claim is held by its line while the head and the pick fit."""
    free = {"slots": 40}
    budget = AgentBudget(
        read_free=lambda: free["slots"],
        read_machine=lambda: 230,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )

    async def run() -> None:
        for n in range(40):
            await finished(budget.acquire(f"a-{n}", share="a"), "a holder")
        engine = asyncio.create_task(budget.acquire("engine", own_engine=True, share="x"))
        head = asyncio.create_task(budget.acquire("a-head", share="a", **head_kw))
        pick = asyncio.create_task(budget.acquire("b-pick", share="b", **pick_kw))
        await _settle()
        assert not budget._held.keys() & {"engine", "a-head", "b-pick"}
        free["slots"] = 36
        budget._limit = None
        budget._wake()
        await _settle()
        for task in (engine, head, pick):
            task.cancel()
        await asyncio.gather(engine, head, pick, return_exceptions=True)

    asyncio.run(run())
    return budget


def test_the_fairest_pick_never_lets_a_heavier_claim_pass_a_line_held_one(monkeypatch):
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    budget = _fairest_scene({}, {"own_engine": _EveryServer()})
    assert "engine" not in budget._held and "b-pick" not in budget._held
    assert "a-head" in budget._held


def test_the_fairest_pick_is_granted_at_its_own_weight(monkeypatch):
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    budget = _fairest_scene({"lean": True}, {})
    assert budget._held["b-pick"].weight == 1.0
    held = sum(h.slots * h.weight for h in budget._held.values() if not h.overdraft)
    assert budget.in_use == pytest.approx(held)


def test_a_heavy_waiter_waits_while_lighter_claims_hold_in_use_above_its_line():
    """No bound: it is granted as soon as in_use + its weight fits its line again,
    and not before, however long it waited."""
    clock = _Clock()
    budget = _budget(AgentBudget, clock)

    async def run() -> None:
        for n in range(174):
            await finished(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD), "a claim")
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
        await _settle()
        assert "heavy" not in budget._held
        clock.now += 10 * BACKGROUND_PROMOTE_SECS
        late = budget.acquire("late", priority=PRIORITY_BACKGROUND)
        await finished(late, "a claim past the heavy waiter")
        budget.release("one-0")
        budget.release("one-1")
        await _settle()
        assert "heavy" not in budget._held  # 173 + 2 > 174
        budget.release("one-2")
        await _settle()
        assert "heavy" in budget._held
        await heavy

    asyncio.run(run())


# -- nearby inputs ------------------------------------------------------------------


def _fill_with_a_heavy_waiter(budget) -> list:
    """174 one-slot claims and one every-server waiter held by its line."""

    async def fill() -> None:
        for n in range(174):
            await finished(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD), "a claim")

    return [fill()]


def test_a_reserve_of_several_slots_passes_a_line_held_waiter():
    budget = _budget()

    async def run() -> None:
        await _fill_with_a_heavy_waiter(budget)[0]
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
        await _settle()
        await finished(budget.reserve("run", 5), "a claim")
        assert budget._held["run"].slots == 5 and "heavy" not in budget._held
        heavy.cancel()
        await asyncio.gather(heavy, return_exceptions=True)

    asyncio.run(run())


def test_a_lent_child_is_served_past_a_line_held_waiter():
    budget = _budget()

    async def run() -> None:
        await _fill_with_a_heavy_waiter(budget)[0]
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
        await _settle()
        budget.note_parent("sub", "one-0")
        await finished(budget.acquire("sub", priority=PRIORITY_CHILD), "a claim")
        assert budget._held["sub"].lender == "one-0" and "heavy" not in budget._held
        heavy.cancel()
        await asyncio.gather(heavy, return_exceptions=True)

    asyncio.run(run())


def test_the_fairest_pick_of_a_heavier_share_that_misses_its_line_serves_the_head():
    budget = _budget()

    async def run() -> None:
        for n in range(WIDTH):
            await finished(
                budget.acquire(f"a-{n}", priority=PRIORITY_BACKGROUND, share="a"), "a claim"
            )
        head = asyncio.create_task(
            budget.acquire("a-head", priority=PRIORITY_BACKGROUND, share="a")
        )
        heavy = asyncio.create_task(budget.acquire("b-heavy", own_engine=_EveryServer(), share="b"))
        await _settle()
        budget.release("a-0")  # room for one slot; share b holds none, so it is fairest
        await _settle()
        assert "a-head" in budget._held and "b-heavy" not in budget._held
        heavy.cancel()
        await asyncio.gather(head, heavy, return_exceptions=True)

    asyncio.run(run())


def test_own_engine_waiters_at_the_line_keep_their_order_among_themselves():
    """Hold-and-wait between two heavy claims: the earlier is granted first."""
    budget = _budget()

    async def run() -> None:
        for n in range(172):
            await finished(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD), "a claim")
        first = asyncio.create_task(budget.acquire("own-1", own_engine=True))
        second = asyncio.create_task(budget.acquire("own-2", own_engine=True))
        await _settle()
        assert "own-1" not in budget._held and "own-2" not in budget._held  # 172 + 3 > 174
        await finished(budget.acquire("light", priority=PRIORITY_BACKGROUND), "a claim")
        for n in range(4):  # 173 held -> 169: room for one engine under the line
            budget.release(f"one-{n}")
        await _settle()
        assert "own-1" in budget._held and "own-2" not in budget._held
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)

    asyncio.run(run())


def test_a_person_overdraws_as_before_when_the_limit_is_full():
    budget = _budget()

    async def run() -> None:
        for n in range(WIDTH):
            await finished(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD), "a claim")
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
        await _settle()
        await finished(budget.acquire("person", priority=PRIORITY_PERSON), "a claim")
        assert budget._held["person"].overdraft
        heavy.cancel()
        await asyncio.gather(heavy, return_exceptions=True)

    asyncio.run(run())


def test_with_no_free_reading_the_order_stays_as_before():
    """No reading: the line is the limit, no waiter is line-held, a claim behind a
    heavy one that is full at the limit waits behind it as before."""
    budget = _budget(width=-1, lifted=True)

    async def run() -> None:
        assert budget.limit() == 230 and budget._lean_priced is False
        for n in range(229):
            await finished(budget.acquire(f"one-{n}", priority=PRIORITY_CHILD), "a claim")
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
        await _settle()
        light = asyncio.create_task(budget.acquire("light", priority=PRIORITY_BACKGROUND))
        await _settle()
        assert "heavy" not in budget._held and "light" not in budget._held
        for task in (heavy, light):
            task.cancel()
        await asyncio.gather(heavy, light, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize(
    "priority", [PRIORITY_PERSON, PRIORITY_CONDUCTOR, PRIORITY_CHILD, PRIORITY_BACKGROUND]
)
@pytest.mark.parametrize("lean", [False, True])
def test_a_heavy_waiter_at_the_head_changes_no_lighter_claims_decision(priority, lean):
    """With a heavy waiter held by its line at the head of the line, a claim of one slot
    or less is granted exactly when it is granted with no such waiter."""
    # Held so the heavy claim fits the limit (208): granted, or held only by its line.
    for held in (0, 100, 170, 174, 200, 206):
        outcomes = []
        for with_heavy in (True, False):
            budget = _budget()

            async def run(budget=budget, with_heavy=with_heavy) -> bool:
                for n in range(held):
                    budget._grant(f"one-{n}", _held_one())
                tasks = []
                if with_heavy:
                    tasks.append(
                        asyncio.create_task(budget.acquire("heavy", own_engine=_EveryServer()))
                    )
                    await _settle()
                tasks.append(asyncio.create_task(budget.acquire("c", priority=priority, lean=lean)))
                await _settle()
                granted = "c" in budget._held
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                return granted

            outcomes.append(asyncio.run(run()))
        assert outcomes[0] == outcomes[1], (held, priority, lean)


def _held_one():
    from kiro_crew.agent_budget import _Held

    return _Held(1)


def _small_budget(free: int) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: 230,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )


class _CountedEveryServer(_EveryServer):
    calls = 0

    def __call__(self) -> bool:
        _CountedEveryServer.calls += 1
        return False


def test_one_wake_asks_each_waiters_price_at_most_once():
    """100 line-held every-server waiters and 100 one-slot claims behind them: one
    pass of the line asks each heavy waiter's price once."""
    budget = _small_budget(100)

    async def run() -> int:
        for n in range(33):
            await finished(budget.acquire(f"h-{n}", own_engine=_EveryServer()), "a holder")
        tasks = [
            asyncio.create_task(budget.acquire(f"w-{n}", own_engine=_CountedEveryServer()))
            for n in range(100)
        ]
        tasks += [asyncio.create_task(budget.acquire(f"one-{n}")) for n in range(100)]
        await _settle()
        _CountedEveryServer.calls = 0
        budget._limit = None  # the reading is taken again, as the re-check timer does
        budget._wake()
        calls = _CountedEveryServer.calls
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return calls

    assert asyncio.run(run()) == 100


def test_a_light_claim_passes_a_heavy_one_held_by_order_behind_a_line_held_one():
    """Limit 10, line 5 (half the limit), 3 slots held: a 3-slot waiter is held by its line,
    a 2-slot waiter that fits its line keeps its place behind it, and a one-slot claim
    behind both starts, as it did before the line existed."""
    budget = _small_budget(10)

    async def run() -> None:
        for n in range(3):
            await finished(budget.acquire(f"held-{n}"), "a one-slot holder")
        engine = asyncio.create_task(budget.acquire("engine", own_engine=True))
        two = asyncio.create_task(budget.acquire("two", own_engine=_EveryServer()))
        await _settle()
        await finished(budget.acquire("one"), "a one-slot claim past both")
        assert "engine" not in budget._held and "two" not in budget._held
        for task in (engine, two):
            task.cancel()
        await asyncio.gather(engine, two, return_exceptions=True)

    asyncio.run(run())


def test_a_child_whose_parent_can_lend_again_passes_a_held_light_waiter():
    """Three parents hold every slot but one; a heavy and a light waiter are in line, then
    the first parent's next child. When that parent's running child ends, its slot can be
    lent again: the light waiter, held behind the heavy one, does not end the walk."""
    budget = _budget(width=4)

    async def run() -> None:
        for n in range(3):
            await finished(budget.acquire(f"parent-{n}"), "a parent")
        budget.note_parent("sub-0", "parent-0")
        await finished(budget.acquire("sub-0", priority=PRIORITY_CHILD), "the first child")
        heavy = asyncio.create_task(
            budget.acquire("heavy", priority=PRIORITY_CHILD, own_engine=_FourSlots())
        )
        await _settle()
        light = asyncio.create_task(budget.acquire("light", priority=PRIORITY_CHILD))
        budget.note_parent("sub-1", "parent-0")
        child = asyncio.create_task(budget.acquire("sub-1"))
        await _settle()
        assert not (heavy.done() or light.done() or child.done())
        budget.release("sub-0")
        await finished(child, "the child its parent can carry")
        assert budget._held["sub-1"].lender == "parent-0"
        assert not heavy.done() and not light.done()  # the line keeps its order
        for task in (heavy, light):
            task.cancel()
        await asyncio.gather(heavy, light, return_exceptions=True)

    asyncio.run(run())


def test_a_cancelled_waiter_lets_the_ones_it_held_back_go():
    """No slot ends, so only the cancel itself can move the line before the recheck."""
    budget = _budget(width=4)

    async def run() -> None:
        for n in range(3):
            await finished(budget.acquire(f"one-{n}"), "a claim")
        heavy = asyncio.create_task(budget.acquire("heavy", own_engine=_FourSlots()))
        await _settle()
        light = asyncio.create_task(budget.acquire("light"))
        await _settle()
        assert not light.done()
        heavy.cancel()
        await finished(light, "the waiter behind the cancelled one")
        await asyncio.gather(heavy, return_exceptions=True)

    asyncio.run(run())
