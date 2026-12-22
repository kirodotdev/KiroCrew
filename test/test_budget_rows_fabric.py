"""What the agent budget charges, whom it serves first and how long a start may wait.

* a sub-agent whose parent holds a slot goes ahead of background work that aged up, and its
  queue-wait bound counts only the time it could have started (row 17);
* an engine has one price, and a person's turn on an engine of its own is charged it without
  waiting for it (row 34);
* a server a worker was given adds that server's cost, never a whole slot (row 57);
* a task's steps run on the gateway's harness whichever harness its Bot pins, so the lifted
  step cap is right for them (row 65 does not reproduce).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import agent_budget, execution_context, limits_off, session_environment
from kiro_crew import start_waits_fabric as waits_fabric
from kiro_crew import turn_class
from kiro_crew.agent_budget import (
    BACKGROUND_PROMOTE_SECS,
    LEAN_WEIGHT,
    OWN_ENGINE_WEIGHT,
    PERSON_OVERDRAFT,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_PERSON,
    PRIORITY_RUNNING_CHILD,
    AgentBudget,
)
from kiro_crew.agent_budget_price import ENGINE_COST_MB, SERVER_COST_MB, lean_weight
from kiro_crew.subagent_wait_reasons import QUEUED_WAIT_EXPIRED_TEXT
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

PARENT = "dashboard:chat-1-1"
#: The bound under test and the pace of its looks, so small that three looks pass it.
TICK = 0.001


def _budget(slots: int = 10_000, machine: int = 2) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: slots,
        read_machine=lambda: machine,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )


async def _settle() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


def _queue(budget: AgentBudget, key: str, **kw) -> asyncio.Task[None]:
    return asyncio.ensure_future(budget.acquire(key, **kw))


async def _drop(*tasks: asyncio.Task) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# -- row 17: the sub-agent of a running parent --


@pytest.mark.asyncio
async def test_rf_row_17_a_running_parents_child_goes_ahead_of_aged_background():
    budget = _budget()
    now = [0.0]
    budget._clock = lambda: now[0]
    await finished(budget.acquire(PARENT, lean=True), "the parent, a lean worker")
    for n in range(11):
        await finished(budget.acquire(f"w{n}", lean=True), "a lean worker")
    # 1.875 of 2 held: neither a whole slot nor one more lean slot fits.
    aged = [_queue(budget, f"q{n}", lean=True) for n in range(3)]
    await _settle()
    now[0] = BACKGROUND_PROMOTE_SECS + 1
    budget.note_parent("subagent:a", PARENT)
    child = _queue(budget, "subagent:a", priority=PRIORITY_RUNNING_CHILD, lean=True)
    budget.note_parent("subagent:b", "dashboard:chat-2-1")  # its parent's turn has ended
    orphan = _queue(budget, "subagent:b", priority=PRIORITY_RUNNING_CHILD, lean=True)
    await _settle()
    assert not child.done() and not any(t.done() for t in aged)
    budget.release("w0")
    await _settle()
    assert child.done(), "the running parent's child waits behind aged background work"
    assert not any(t.done() for t in aged)
    # With no parent that holds a slot, it is any other child: behind work queued before it.
    budget.release("w1")
    await _settle()
    assert aged[0].done() and not orphan.done()
    await _drop(orphan, *aged)


@pytest.mark.asyncio
async def test_rf_row_17_the_class_of_a_child_follows_its_parents_slot():
    budget = _budget(machine=1)
    await finished(budget.acquire("other"), "the only slot")
    budget.note_parent("subagent:gone", PARENT)  # a parent that holds nothing
    gone = _queue(budget, "subagent:gone", priority=PRIORITY_RUNNING_CHILD)
    budget.note_parent("subagent:one", "other")
    await finished(budget.acquire("subagent:one"), "borrows the only slot")
    budget.note_parent("subagent:two", "other")
    two = _queue(budget, "subagent:two", priority=PRIORITY_RUNNING_CHILD)
    await _settle()
    got = {waiter.key: waiter.priority for waiter in budget._waiters}
    assert got == {"subagent:gone": PRIORITY_CHILD, "subagent:two": PRIORITY_RUNNING_CHILD}
    assert PRIORITY_RUNNING_CHILD < PRIORITY_CHILD < PRIORITY_BACKGROUND
    await _drop(gone, two)


@pytest.mark.asyncio
async def test_rf_row_17_a_child_that_takes_its_own_engine_waits_in_its_own_class():
    budget = _budget(machine=4)
    now = [0.0]
    budget._clock = lambda: now[0]
    await finished(budget.acquire(PARENT, lean=True), "the parent, a lean worker")
    budget.note_parent("subagent:a", PARENT)
    child = budget.acquire("subagent:a", priority=PRIORITY_RUNNING_CHILD, lean=True)
    await finished(child, "its child, lean at first")
    for n in range(3):
        await finished(budget.acquire(f"w{n}"), "a worker")
    aged = [_queue(budget, f"q{n}") for n in range(4)]
    await _settle()
    now[0] = BACKGROUND_PROMOTE_SECS + 1
    topup = asyncio.ensure_future(
        budget.weigh_whole("subagent:a", lambda _paused: None, 1e6, own_engine=True)
    )
    await _settle()
    for n in range(3):
        budget.release(f"w{n}")
        await _settle()
    assert topup.done() and not any(t.done() for t in aged)
    assert budget.in_use == LEAN_WEIGHT + OWN_ENGINE_WEIGHT
    await _drop(*aged)


class _Waits(waits_fabric.StartWaits):
    """A wait whose kind the test sets; ``looks`` counts the bound's reads of it."""

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind, self.looks, self.third = kind, 0, asyncio.Event()

    def on(self, key: str) -> str:
        self.looks += 1
        if self.looks >= 3:
            self.third.set()
        return self.kind


@pytest.mark.asyncio
async def test_rf_row_17_waiting_for_a_slot_never_expires(monkeypatch):
    monkeypatch.setattr(waits_fabric, "LIMIT_TTL_SECS", TICK)  # flake-ok: a pace, waits on looks
    waits = _Waits(waits_fabric.SLOT)

    async def wait() -> None:
        # Three looks are three times the bound: a wait that counted would have ended.
        async with waits_fabric.bounded(waits, "subagent:a", TICK):
            await waits.third.wait()

    await finished(wait(), "a wait for a slot")
    assert waits.looks >= 3


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        (waits_fabric.MEMORY, QUEUED_WAIT_EXPIRED_TEXT),
        (waits_fabric.RATE_LIMIT, waits_fabric.RATE_LIMIT_WAIT_EXPIRED_TEXT),
    ],
)
@pytest.mark.asyncio
async def test_rf_row_17_an_expired_wait_names_its_own_cause(monkeypatch, kind, text):
    monkeypatch.setattr(waits_fabric, "LIMIT_TTL_SECS", TICK)  # flake-ok: a pace, waits on looks

    async def wait() -> None:
        async with waits_fabric.bounded(_Waits(kind), "subagent:a", 2 * TICK):
            await asyncio.Event().wait()

    with pytest.raises(RuntimeError) as exc:
        await finished(wait(), "a bounded wait")
    assert str(exc.value) == text


@pytest.mark.asyncio
async def test_rf_row_17_a_full_budget_reads_as_a_slot_wait():
    budget = _budget(machine=1)
    await finished(budget.acquire("other"), "the only slot")
    waiter = _queue(budget, "subagent:a", priority=PRIORITY_CHILD)
    await _settle()
    assert budget.waits.on("subagent:a") == waits_fabric.SLOT
    budget._low_line = 1.0  # what a reading at main's danger line leaves
    assert budget.floor_lost and budget.waits.on("subagent:a") == waits_fabric.MEMORY
    await _drop(waiter)
    assert budget.waits.on("subagent:a") == ""


# -- row 34: one price of an engine --


def test_rf_row_34_an_engine_has_one_price():
    from kiro_crew import runtime_ownership_leases_fabric as leases

    assert leases.ENGINE_COST_MB is ENGINE_COST_MB
    assert OWN_ENGINE_WEIGHT * agent_budget.SESSION_COST_MB == ENGINE_COST_MB
    for name in ("ENGINE_MIB", "ENGINE_FOUND_MB"):
        assert not hasattr(leases, name)


@pytest.mark.parametrize(("gib", "engines"), [(8, 10), (32, 40), (247, 316)])
def test_rf_row_34_the_ceiling_keeps_its_count_at_the_one_price(monkeypatch, gib, engines):
    from kiro_crew import runtime_ownership_leases_fabric as leases

    monkeypatch.setattr("kiro_crew.platform_compat.host_total_mib", lambda: gib * 1024)
    monkeypatch.setattr(limits_off, "lifted", lambda name: False)
    assert leases.engine_ceiling() == engines


@pytest.mark.asyncio
async def test_rf_row_34_a_person_pays_for_an_engine_and_never_waits_for_it():
    budget = _budget(machine=5)
    await finished(budget.acquire("step"), "one slot of five")
    for n in range(2):  # 3 of the 4 left, then an engine that leaves the line over the limit
        claim = budget.acquire(f"chat-{n}", priority=PRIORITY_PERSON, own_engine=True)
        await finished(claim, "a person's turn")
    assert budget.in_use == 1 + 2 * OWN_ENGINE_WEIGHT and budget.overdrawn == 0
    for n in range(PERSON_OVERDRAFT):
        claim = budget.acquire(f"over-{n}", priority=PRIORITY_PERSON, own_engine=True)
        await finished(claim, "a person's turn past a full budget")
    assert budget.overdrawn == PERSON_OVERDRAFT
    # What each took is charged to the next readings at its own price until it is resident.
    charged = [mb for key, (_at, mb) in budget._warm.items() if key.startswith("over-")]
    assert charged == [ENGINE_COST_MB] * PERSON_OVERDRAFT


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["remote workspace", "incognito"])
async def test_rf_row_34_a_chat_the_placement_keeps_apart_weighs_an_engine(monkeypatch, why):
    """No work item bound: the claim's record is not read, the placement's fact is."""
    key = "dashboard:chat-7-1"
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, None))
    monkeypatch.setattr(limits_off, "refused_by_structure", lambda *a, **k: False)
    monkeypatch.setattr("kiro_crew.worker_mcp_selection.runs_on", lambda cfg, k: "kas")
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: SimpleNamespace())
    monkeypatch.setattr("kiro_crew.crewmate_harness.route_pin", lambda *a: "")
    turn_class.forget()

    async def weight() -> float:
        budget = _budget(machine=50)
        _own, _share, price = await turn_class.classify_claim(key)
        own = turn_class.engine_price(key, None, False, price)
        await finished(budget.acquire(key, own_engine=own), "the automated turn")
        return budget.in_use

    assert await weight() == 1.0
    if why == "remote workspace":
        monkeypatch.setattr(session_environment, "remote_workspace_for", lambda k: ("box", "/w"))
    else:
        live = SimpleNamespace(memory_mode="incognito")
        monkeypatch.setattr(execution_context, "read_live_session_execution", lambda k: live)
    assert await weight() == OWN_ENGINE_WEIGHT
    turn_class.forget()


# -- row 57: a server a worker was given --


@pytest.mark.asyncio
async def test_rf_row_57_a_granted_server_adds_its_own_cost():
    one = LEAN_WEIGHT + SERVER_COST_MB / agent_budget.SESSION_COST_MB
    assert lean_weight("lean") == LEAN_WEIGHT and lean_weight("lean+1") == one < 0.3
    assert lean_weight("lean+16") == agent_budget.EVERY_SERVER_WEIGHT  # never dearer than all
    assert lean_weight("") == lean_weight("own_engine") == 0.0
    budget = _budget(machine=32)
    held = 0
    while budget.in_use + one <= 32:
        await finished(budget.acquire(f"w{held}", lean=lean_weight("lean+1")), "a worker")
        held += 1
    assert held == 113 and budget.lean_held == held  # one slot each, 32 of them ran
    for n in range(held):
        budget.release(f"w{n}")
    assert budget.in_use == 0 and budget.lean_held == 0


# -- row 65: a task's steps, by where the task runs --


@pytest.mark.asyncio
async def test_rf_row_65_a_bots_task_runs_on_the_gateways_harness(monkeypatch):
    """A Bot pinned to claude on a KAS gateway: only its own chats and workers leave KAS."""
    from kiro_crew import mate_worker
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.context import inherit_session_memory
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend
    from kiro_crew.taskrunner_parts import run_inputs, run_scope
    from kiro_crew.worker_mcp_selection import arriving_as, runs_on

    member = "atlas-0123456789ab"
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.backends.selectable_backends", lambda: frozenset({"kas", "claude"})
    )
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = cfg.agent.member_acp_backend = "kas"
    cfg.agents["atlas"] = KiroCrewAgentConfig(
        member_id=member, kiro_agent="atlas", acp_backend="claude"
    )
    monkeypatch.setattr(live, "adopted", lambda: cfg)
    worker = execution_context.ExecutionContext(
        member,
        execution_context.MemoryStoreRef("memory-atlas", member),
        "template",
        mate_worker.MATE_WORKER_AGENT,
    )
    assert mate_worker.is_own_worker_execution(worker)

    def starts_on(key: str) -> str:
        """The provider factory's own selection call for a session with no override."""
        return select_provider_backend(
            key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            crew_backend=crewmate_backend_pin(cfg, key),
        )

    # The pin is live: the Bot's own worker session does leave the gateway's harness.
    worker_key = "dashboard:rf-row-65-worker"
    mate_worker.note_worker_session(worker_key, worker)
    assert starts_on(worker_key) == runs_on(cfg, worker_key) == "claude"
    with arriving_as(worker_key):
        assert not limits_off.lifted(limits_off.TASK_STEPS)

    ctx = SimpleNamespace(_session_memory_modes={})
    run = SimpleNamespace(task_id="rf-row-65", execution_context=worker)
    keys = [f"taskrunner:{run.task_id}:{part}" for part in ("runtime", "task1", "review")]
    await run_scope._bind_run_execution(SimpleNamespace(_ctx=ctx), run, keys[0])
    for key in keys[1:]:
        await inherit_session_memory(ctx, keys[0], key)
    for key in keys:
        record = await asyncio.to_thread(execution_context.read_session_execution, key)
        assert mate_worker.is_own_worker_execution(record)  # the Bot's record reached the key
        assert starts_on(key) == runs_on(cfg, key) == "kas"
        with arriving_as(key):
            assert run_inputs._clamp_parallel_steps(0, cfg) == limits_off.UNLIMITED
