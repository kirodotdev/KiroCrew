"""A sharing claim whose KAS record keeps every server weighs two slots, never one.

A record with no selection (a worker off the selection set, a non-default template no list
narrows; a Bot's own worker recorded so before it took the default) has its engine start a
per-session launcher for each server of its spec. On a 32 GB host with
default settings (row 3a of the Runtime Fabric final head) a Bot's 300 workers took up to
198 MB each of the agents slice while their first turns ran, 94 MB of it 11 launchers;
priced one slot (128 MB) the budget admitted 194 and the slice's ``memory.max`` killed an
engine. ``record_price`` reads such a record as ``PRICE_EVERY_SERVER`` and
``turn_class.engine_price`` hands the budget a price whose ``floor`` is
:data:`~kiro_crew.agent_budget.EVERY_SERVER_WEIGHT`.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import turn_class
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_budget import (
    EVERY_SERVER_WEIGHT,
    OWN_ENGINE_WEIGHT,
    SESSION_COST_MB,
    AgentBudget,
    machine_slots,
)
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "dashboard:chat-5-1"

#: Row 3a's host: the agents slice's ``memory.max`` read on the box, 80% of RAM.
SLICE_MAX_MIB = 26_471_301_120 // (1024 * 1024)
HOST_MIB = SLICE_MAX_MIB * 10 // 8
#: The host memory each Bot worker took from 100 to 156 live (12.61 -> 3.27 GB free).
BOT_WORKER_MB = 167
#: A KAS engine's own base (agent_budget's own-engine figure), ten engines at the kill.
ENGINE_BASE_MB = 317
ENGINES = 10


def _budget(free: int, machine: int) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: machine,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: False,
    )


def _admitted(budget: AgentBudget, price, n: int) -> int:
    """How many of *n* claims priced *price* the budget grants before one would wait."""

    async def run() -> int:
        held = 0
        while held < n and budget._fits(budget._weight(False, price), budget.limit()):
            await finished(budget.acquire(f"dashboard:chat-{held}-1", own_engine=price), "a claim")
            held += 1
        return held

    return asyncio.run(run())


def test_the_most_bot_workers_32_gb_admits_stay_under_the_slices_memory_max():
    """Where chats share, MemoryHigh is lifted: memory.max is the kill line."""
    machine = machine_slots(HOST_MIB)
    assert machine == 230  # the box read `machine_slots 230`
    price = turn_class.engine_price(KEY, None, False, sel.PRICE_EVERY_SERVER)
    most = _admitted(_budget(free=100_000, machine=machine), price, 300)
    assert most == machine // EVERY_SERVER_WEIGHT == 115
    assert most * BOT_WORKER_MB + ENGINES * ENGINE_BASE_MB < SLICE_MAX_MIB
    # One slot each, as on the final head, held 230 against the same slice.
    one = _admitted(_budget(free=100_000, machine=machine), lambda: False, 300)
    assert one * BOT_WORKER_MB + ENGINES * ENGINE_BASE_MB > SLICE_MAX_MIB


def test_a_sharing_every_server_claim_is_never_priced_below_what_it_took():
    assert EVERY_SERVER_WEIGHT * SESSION_COST_MB >= 198  # the slice peak of one worker
    budget = _budget(free=100, machine=0)
    price = turn_class.engine_price(KEY, None, False, sel.PRICE_EVERY_SERVER)
    asyncio.run(finished(budget.acquire(KEY, own_engine=price), "a claim"))
    assert budget.in_use == EVERY_SERVER_WEIGHT


def test_a_held_engine_claim_that_keeps_every_server_drops_to_two_slots_not_one():
    shares = {"now": False}
    budget = _budget(free=100, machine=0)
    price = turn_class._EveryServer(lambda: not shares["now"])
    asyncio.run(finished(budget.acquire(KEY, own_engine=price), "a claim"))
    assert budget.in_use == OWN_ENGINE_WEIGHT
    shares["now"] = True
    budget._wake()
    assert budget.in_use == EVERY_SERVER_WEIGHT
    budget.release(KEY)
    assert budget.in_use == 0


def test_the_budget_claim_hands_the_every_server_price_to_the_budget(monkeypatch):
    from kiro_crew.agent_budget import AGENT_BUDGET, _engine
    from kiro_crew.session_parts import claims_fabric
    from kiro_crew.start_priority import StartPriority

    seen = []

    async def acquire(key, **kw):
        seen.append(kw["own_engine"])

    async def classify_claim(key, backend_override=None):
        return None, "c1", sel.PRICE_EVERY_SERVER

    monkeypatch.setattr(AGENT_BUDGET, "acquire", acquire)
    monkeypatch.setattr(AGENT_BUDGET, "release", lambda key: None)
    monkeypatch.setattr(turn_class, "classify_claim", classify_claim)
    monkeypatch.setattr(turn_class, "own_scope", lambda key, override=None: False)

    async def run():
        async with claims_fabric._budget_claim(KEY, StartPriority.BACKGROUND, "kas"):
            pass

    asyncio.run(run())
    (price,) = seen
    assert getattr(price, "floor", 1.0) == EVERY_SERVER_WEIGHT
    assert _engine(price) is False


#: Row 3a's ramp: the slice's working set a worker, (20,977 - 1,545) / 96 MiB.
RAMP_WORKER_MIB = 202.4


@pytest.mark.parametrize("held", [87, 107])  # steady, and after a reading 5 GB too low
def test_the_ramps_worker_and_ten_engines_at_the_heavy_lines_counts_fit_memory_max(held):
    """The counts ``test_agent_budget_heavy_line`` models on 32 GB."""
    assert held * RAMP_WORKER_MIB + ENGINES * ENGINE_BASE_MB < SLICE_MAX_MIB
