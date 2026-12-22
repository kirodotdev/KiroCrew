"""A held KAS return never waits on agent turns the return gate cannot hold.

With no learned cap the start width bounds only the turns of a kind the gate holds
(``_Held.held_kind``): a Claude Code or Codex worker on a KAS gateway, and a KAS turn
of a kind the hold point lets go, count for the learned cap but not for the width.
Driven on the real budget with a fake clock, as the B1r probes drive it.
"""

from __future__ import annotations

import asyncio

import pytest
from test_return_gate import _list, _Runtime

from kiro_crew import agent_budget as budget_mod
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.agent_budget import PRIORITY_BACKGROUND, AgentBudget
from kiro_crew.fabric_engine_capacity import ANYONE
from kiro_crew.learned_throttle_cap import START_WIDTH_CEILING, StartWidth
from kiro_crew.testing.wait import finished

#: The return gate is the runtime fabric's: these run as a gateway started with it on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: Each held return's model work after its release, and the spread of the returns.
_WORK_SECS, _SPREAD_SECS, _TICK = 60.0, 120.0, 0.5
#: The trunk's finish for 200 returns over 120 s with 60 s of work: the last return's
#: arrival plus its work, nothing held.
_TRUNK_FINISH = _SPREAD_SECS + _WORK_SECS


class _Clock:
    def __init__(self) -> None:
        self.now = 10_000.0

    def __call__(self) -> float:
        return self.now


def _budget(clock: _Clock) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: 10_000_000,
        read_machine=lambda: 10_000_000,
        memory_lifted=lambda: False,
        floor=0,
        clock=clock,
        cap_enabled=lambda: True,
    )


async def _grant(budget: AgentBudget, key: str) -> None:
    await finished(budget.acquire(key, priority=PRIORITY_BACKGROUND), "acquire")


async def _kas_lets_go(budget: AgentBudget, keys: list[str]) -> None:
    """*keys* are KAS turns of a kind the hold point does not hold, back from a park:
    their lists go through the real hold point, which answers them at once."""
    for key in keys:
        budget.note_in_tool(key, False, restart=True)
        handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
        handle._session_key = key
        handle.kas_projected_agent = ""  # no Bot worker, no batch, no binding
        await handle._answer_kas_hooks_request(_list("postToolUse"))
        assert handle._runtime.responses == [(5, {"hooks": []})]


async def _mixed(monkeypatch, unheld: int, kind: str, steady: bool, n_kas: int = 200) -> dict:
    """*unheld* agent turns the gate cannot hold run beside *n_kas* parked KAS workers
    whose returns come over 120 s. *kind*: ``claude_code`` or ``codex`` (granted, never
    parked, no hooks list: how such a worker counts on a KAS gateway), or ``kas`` (a KAS
    turn of no held kind, back from a park through the hook point). *steady*: each
    unheld turn ending after 300 s is replaced at once."""
    clock = _Clock()
    budget = _budget(clock)
    monkeypatch.setattr(budget_mod, "AGENT_BUDGET", budget)  # the hold point's budget
    kas = [f"k-{i}" for i in range(n_kas)]
    for key in kas:
        await _grant(budget, key)
        budget.note_in_tool(key, True)
    others = [f"u-{i}" for i in range(unheld)]
    for key in others:
        await _grant(budget, key)
        if kind == "kas":
            budget.note_in_tool(key, True)
    clock.now += 31
    if kind == "kas":
        await _kas_lets_go(budget, others)
        assert (
            budget.capacity.throttle(ANYONE).held_kind_agents == 0
            and budget.agent_in_flight == unheld
        )
    budget._width_of(budget.capacity.throttle(ANYONE)).note(budget.agent_in_flight, clock.now)
    t0 = clock.now
    ends = {k: clock.now + 300.0 * (i + 1) / unheld for i, k in enumerate(others)}
    arrive = {k: t0 + _SPREAD_SECS * i / (n_kas - 1) for i, k in enumerate(kas)}
    pending, held, running = list(kas), {}, {}
    done, seq, most = 0, unheld, 0
    while clock.now < t0 + 3600 and done < n_kas:
        while pending and arrive[pending[0]] <= clock.now:
            key = pending.pop(0)
            budget.note_in_tool(key, False, restart=True)
            future = budget.takes_return(key)  # a held kind: the hold point asks
            if future is None:
                running[key] = clock.now + _WORK_SECS
            else:
                held[key] = future
        for key, end in list(ends.items()):
            if end <= clock.now:
                budget.release(key)
                del ends[key]
                if steady:
                    await _grant(budget, f"u-{seq}")
                    ends[f"u-{seq}"] = clock.now + 300.0
                    seq += 1
        budget._wake()
        for key, future in list(held.items()):
            if future.done():
                budget.drop_return(key, future)
                del held[key]
                running[key] = clock.now + _WORK_SECS
        for key, end in list(running.items()):
            if end <= clock.now:
                budget.release(key)
                del running[key]
                done += 1
        most = max(most, budget.capacity.throttle(ANYONE).held_kind_agents)
        clock.now += _TICK
        await asyncio.sleep(0)
    return {"done": done, "finish": clock.now - t0, "most_held_kind": most}


@pytest.mark.asyncio
async def test_an_unmarked_counted_turn_that_ends_leaves_the_held_kind_count_at_zero():
    budget = _budget(_Clock())
    await _grant(budget, "u-0")  # counted by the learned cap, never through the hold point
    assert budget.agent_in_flight == 1 and budget.capacity.throttle(ANYONE).held_kind_agents == 0
    budget.release("u-0")
    assert budget.agent_in_flight == 0 and budget.capacity.throttle(ANYONE).held_kind_agents == 0


@pytest.mark.parametrize("kind", ["claude_code", "codex", "kas"])
@pytest.mark.parametrize("unheld, steady", [(400, True), (400, False), (300, True)])
@pytest.mark.asyncio
async def test_held_returns_finish_as_on_the_trunk_beside_unheld_turns(
    monkeypatch, kind, unheld, steady
):
    out = await _mixed(monkeypatch, unheld, kind, steady)
    assert out["done"] == 200
    # 200 held-kind turns never reach the ceiling: it costs nothing here.
    assert out["finish"] <= _TRUNK_FINISH + 5.0, out


@pytest.mark.asyncio
async def test_a_burst_of_returns_keeps_the_held_kind_in_flight_at_the_ceiling():
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"w-{i}" for i in range(1000)]
    for key in keys:
        await _grant(budget, key)
        budget.note_in_tool(key, True)
    width = StartWidth()
    width.note(37, clock.now - 200)  # the ramp before the burst
    budget.capacity.throttle(ANYONE).start_width = width
    clock.now += 31
    t0 = clock.now
    arrive = {k: t0 + _SPREAD_SECS * i / 999 for i, k in enumerate(keys)}
    pending, held, running, done, most = list(keys), {}, {}, 0, 0
    while clock.now < t0 + 3600 and done < 1000:
        while pending and arrive[pending[0]] <= clock.now:
            key = pending.pop(0)
            budget.note_in_tool(key, False, restart=True)
            future = budget.takes_return(key)
            if future is None:
                running[key] = clock.now + 30.0
            else:
                held[key] = future
        budget._wake()
        for key, future in list(held.items()):
            if future.done():
                budget.drop_return(key, future)
                del held[key]
                running[key] = clock.now + 30.0
        for key, end in list(running.items()):
            if end <= clock.now:
                budget.release(key)
                del running[key]
                done += 1
        most = max(most, budget.agent_in_flight)
        clock.now += _TICK
        await asyncio.sleep(0)
    assert done == 1000
    assert most <= START_WIDTH_CEILING
    assert budget.capacity.throttle(ANYONE).held_kind_agents == budget.agent_in_flight == 0
