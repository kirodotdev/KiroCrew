"""The agent budget as the gateway's one model-turn queue: a person first, always.

A person's turn runs next even behind 100 queued background turns, and runs at
once past a full budget up to ``PERSON_OVERDRAFT`` without stopping anything
running. Background work that waited ``BACKGROUND_PROMOTE_SECS`` is served as a
child's. A queued turn holds nothing: the wait comes before any session exists.
"""

from __future__ import annotations

import asyncio

import pytest
from runtime_fabric_fakes import Clock

from kiro_crew import agent_budget
from kiro_crew.agent_budget import (
    PERSON_OVERDRAFT,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.wait import async_wait_until, finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

_BOUND_SECS = 10.0


async def _fill(budget: AgentBudget, n: int, prefix: str) -> None:
    for i in range(n):
        await finished(budget.acquire(f"{prefix}-{i}"), 'budget.acquire(f"{prefix}-{i}")')


@pytest.mark.asyncio
async def test_a_person_runs_next_behind_a_hundred_queued_workers():
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    await _fill(budget, budget.limit(), "running")
    workers = [
        asyncio.create_task(budget.acquire(f"worker-{i}", priority=PRIORITY_BACKGROUND))
        for i in range(100)
    ]
    await async_wait_until(lambda: budget.state()["waiting"] == 100)
    person = asyncio.create_task(budget.acquire("chat-person", priority=PRIORITY_PERSON))
    # Admitted at once, past the full budget, and nothing running was stopped.
    await finished(person, "person")
    assert budget.holds("chat-person") and budget.overdrawn == 1
    assert all(budget.holds(f"running-{i}") for i in range(budget.limit()))
    assert not any(w.done() for w in workers)
    for w in workers:
        w.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


@pytest.mark.asyncio
async def test_past_the_overdraft_a_person_still_goes_first():
    budget = AgentBudget(read_free=lambda: 2, floor=0)
    await _fill(budget, budget.limit(), "running")
    for i in range(PERSON_OVERDRAFT):
        await finished(
            budget.acquire(f"p-{i}", priority=PRIORITY_PERSON),
            'budget.acquire(f"p-{i}", priority=PRIORITY_PERSON)',
        )
    worker = asyncio.create_task(budget.acquire("worker", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    late = asyncio.create_task(budget.acquire("p-late", priority=PRIORITY_PERSON))
    await async_wait_until(lambda: budget.state()["waiting"] == 2)
    budget.release("p-0")  # an overdraft ends: the next person takes it
    await finished(late, "late")
    assert not worker.done()
    budget.release("running-0")
    await finished(worker, "worker")


@pytest.mark.asyncio
async def test_an_overdraft_slot_is_not_counted_as_a_free_one_when_it_ends():
    budget = AgentBudget(read_free=lambda: 1, floor=0)
    await _fill(budget, 1, "running")
    await finished(
        budget.acquire("p", priority=PRIORITY_PERSON),
        'budget.acquire("p", priority=PRIORITY_PERSON)',
    )
    worker = asyncio.create_task(budget.acquire("worker", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    budget.release("p")
    for _ in range(5):
        await asyncio.sleep(0)
    assert not worker.done(), "the budget is still full"
    budget.release("running-0")
    await finished(worker, "worker")


@pytest.mark.asyncio
async def test_background_work_that_waited_long_is_served_before_newer_children(monkeypatch):
    clock = Clock()
    budget = AgentBudget(read_free=lambda: 1, floor=0, clock=clock)
    await _fill(budget, 1, "running")
    old = asyncio.create_task(budget.acquire("cron", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    clock.now += agent_budget.BACKGROUND_PROMOTE_SECS
    child = asyncio.create_task(budget.acquire("step", priority=PRIORITY_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 2)
    budget.release("running-0")
    await finished(old, "old")
    assert not child.done()
    budget.release("cron")
    await finished(child, "child")


@pytest.mark.asyncio
async def test_a_throttled_account_holds_new_agent_turns_and_lets_a_person_through():
    """With sub-agents running, the model account throttled and the
    person's first reply took 20-63 s. While a throttle is fresh, no new agent turn
    starts, so the account's rate falls; a person's turn still starts at once."""
    clock = Clock()
    budget = AgentBudget(read_free=lambda: 64, read_machine=lambda: 0, floor=0, clock=clock)
    await _fill(budget, 4, "running")
    budget.note_throttle()
    worker = asyncio.create_task(budget.acquire("worker-new", priority=PRIORITY_BACKGROUND))
    child = asyncio.create_task(budget.acquire("sub-new", priority=PRIORITY_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 2)
    await finished(
        budget.acquire("chat-person", priority=PRIORITY_PERSON),
        'budget.acquire("chat-person", priority=PRIORITY_PERSON)',
    )
    assert budget.is_person("chat-person") and not budget.is_person("running-0")
    assert not worker.done() and not child.done()
    # The hold ends on its own once no throttle is fresh.
    clock.now += agent_budget.THROTTLE_HOLD_SECS + 1
    budget._wake()
    await finished(asyncio.gather(worker, child), "asyncio.gather(worker, child)")


def test_a_persons_throttled_retry_skips_the_cooldown_agents_share(monkeypatch):
    """A person's re-send is not floored by the scope's shared cooldown that agent
    turns set, and it never waits longer than one engine attempt."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_recovery_fabric
    from kiro_crew.taskq import dependency
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, chat_recovery_fabric)
    signal = SimpleNamespace(
        terminal=False,
        kind=dependency.KIND_RATE_LIMITED,
        retry_at=None,
        dependency_scope="model:acct",
    )
    due = chat_recovery_fabric.time.time() + 60
    monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
    monkeypatch.setattr(dependency, "shared_retry_at", lambda scope: due)
    budget = AgentBudget(read_free=lambda: 64, read_machine=lambda: 0, floor=0)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    budget._person_keys.add("dashboard:chat-1-1")  # the key a chat claim is recorded under
    person = chat_recovery_fabric.shared_dependency_delay(
        RuntimeError("429"), 24.0, slot_key="dashboard:chat-1-1"
    )
    assert person <= agent_budget.PERSON_THROTTLE_DELAY_SECS
    assert (
        chat_recovery_fabric.shared_dependency_delay(RuntimeError("429"), 6.0, slot_key="worker")
        >= 59
    )
    assert budget.throttle_held()


def test_a_persons_retry_waits_out_the_providers_own_retry_after(monkeypatch):
    """Sent earlier it is refused again, and the ladder's few tries are spent on it."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_recovery_fabric
    from kiro_crew.taskq import dependency
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, chat_recovery_fabric)
    signal = SimpleNamespace(
        terminal=False,
        kind=dependency.KIND_RATE_LIMITED,
        retry_at=chat_recovery_fabric.time.time() + 45,
        dependency_scope="model:acct",
    )
    monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
    budget = AgentBudget(read_free=lambda: 64, read_machine=lambda: 0, floor=0)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    budget._person_keys.add("dashboard:chat-1-1")
    delay = chat_recovery_fabric.shared_dependency_delay(
        RuntimeError("429"), 24.0, slot_key="dashboard:chat-1-1"
    )
    assert delay == pytest.approx(45)


def test_a_persons_retry_arm_asks_the_budget_under_the_session_key(monkeypatch):
    """The retry arm itself: the slot key is bare (``chat-1-1``), the budget knows the
    person by the session key, and the agents' shared cooldown is 60 s out."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_recovery_fabric, chat_runner
    from kiro_crew.taskq import dependency
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, chat_recovery_fabric)
    signal = SimpleNamespace(
        terminal=False,
        kind=dependency.KIND_RATE_LIMITED,
        retry_at=None,
        dependency_scope="model:acct",
    )
    due = chat_recovery_fabric.time.time() + 60
    monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
    monkeypatch.setattr(dependency, "shared_retry_at", lambda scope: due)
    budget = AgentBudget(read_free=lambda: 64, read_machine=lambda: 0, floor=0)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    budget._person_keys.add("dashboard:chat-1-1")
    delays: list[float] = []

    real = chat_recovery_fabric.shared_dependency_delay

    def delay(*args, **kwargs):
        delays.append(real(*args, **kwargs))
        return delays[-1]

    monkeypatch.setattr(chat_recovery_fabric, "shared_dependency_delay", delay)
    monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda slot: True)
    slot = SimpleNamespace(
        key="chat-1-1",
        _transient_5xx_retries=0,
        _transient_ladder_started=0.0,
        _turn_retries={},
        purge_chunks=lambda: None,
    )
    turn = SimpleNamespace(
        _is_synthetic=False,
        _message_without_merge_cards="go",
        _msg="go",
        _prompt_depth=0,
        client=None,
        slot=slot,
        session_key="dashboard:chat-1-1",
        state=None,
    )
    asyncio.run(chat_runner._on_acp_transient_retry(turn, RuntimeError("429")))
    assert len(delays) == 1 and delays[0] <= agent_budget.PERSON_THROTTLE_DELAY_SECS


@pytest.mark.asyncio
async def test_a_persons_claim_on_a_key_background_work_holds_is_a_persons():
    """A person's turn on a key a background prewarm already holds counts as a
    person's: its throttle retry is a person's (``is_person``), until the key ends."""
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    await finished(budget.acquire("chat-1", priority=PRIORITY_BACKGROUND), "prewarm")
    assert not budget.is_person("chat-1")
    await finished(budget.acquire("chat-1", priority=PRIORITY_PERSON), "person")
    assert budget.is_person("chat-1")
    budget.release("chat-1")
    budget.release("chat-1")
    assert not budget.holds("chat-1") and not budget.is_person("chat-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("person_first", [True, False], ids=["person-first", "background-first"])
async def test_a_persons_mark_lasts_until_the_keys_last_claim_ends(person_first):
    """The mark is the key's, not the claim's: background work that holds the key on after
    the person's claim ended keeps the person's throttle handling until its own claim ends.
    A change to this is a choice, not a side effect."""
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    order = [PRIORITY_PERSON, PRIORITY_BACKGROUND]
    for priority in order if person_first else reversed(order):
        await finished(budget.acquire("chat-1", priority=priority), "claim")
    budget.release("chat-1")  # the person's claim ends; the background one runs on
    assert budget.holds("chat-1") and budget.is_person("chat-1")
    budget.release("chat-1")  # the key's last claim ends
    assert not budget.holds("chat-1") and not budget.is_person("chat-1")
