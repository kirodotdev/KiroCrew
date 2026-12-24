"""A workflow step's fresh conversation is made ahead, while other steps run.

``WorkerPool(prepare_ahead=True)`` resets a worker in the background right after
its step ends (``prepare_reuse``) while tasks wait for a turn, and may start up to
``spare`` extra workers so a task does not wait for a reset; turns stay at most
``max_workers``. What must see the moment the next step starts still runs in
``reset()``: the Kiro account check, the sandbox tier and the delete delay. A
change to any of them made after the conversation was prepared reaches that step.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.acp.worker_pool import WorkerPool
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished
from kiro_crew.workflows import agent_pool
from kiro_crew.workflows.agent_pool import _WorkflowSessionWorker


class _Worker:
    def __init__(self, log: list, n: int) -> None:
        self.n = n
        self.log = log
        self.prepared = False

    async def start(self) -> None:
        self.log.append(("start", self.n))

    async def send_message(self, prompt: str, timeout: float = 0) -> str:
        self.log.append(("turn", self.n, self.prepared))
        self.prepared = False
        await asyncio.sleep(0)
        return prompt

    async def prepare_reuse(self) -> bool:
        await asyncio.sleep(0)
        self.prepared = True
        self.log.append(("prepare", self.n))
        return True

    async def reset(self) -> None:
        self.log.append(("reset", self.n, self.prepared))

    async def shutdown(self) -> None:
        pass

    def is_alive(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_a_backlog_reuses_workers_prepared_ahead_within_the_bounds():
    log: list = []
    made = iter(range(100))
    peak = [0, 0]
    pool = WorkerPool(lambda: _Worker(log, next(made)), max_workers=2, prepare_ahead=True, spare=1)

    async def task(i: int) -> str:
        worker, reused = await pool.acquire()
        peak[0] += 1
        peak[1] = max(peak[1], peak[0])
        try:
            if reused:
                await worker.reset()
            return await worker.send_message(f"t{i}")
        finally:
            peak[0] -= 1
            await pool.release(worker)

    out = await finished(
        asyncio.gather(*(task(i) for i in range(10))),
        "asyncio.gather(*(task(i) for i in range(10)))",
    )
    await pool.shutdown()
    assert out == [f"t{i}" for i in range(10)]
    assert peak[1] <= 2
    starts = [e for e in log if e[0] == "start"]
    assert 2 <= len(starts) <= 3
    reused_resets = [e for e in log if e[0] == "reset"]
    assert reused_resets and all(prepared for _r, _n, prepared in reused_resets)


@pytest.mark.asyncio
async def test_a_lone_caller_prepares_nothing_ahead():
    log: list = []
    pool = WorkerPool(lambda: _Worker(log, 0), max_workers=4, prepare_ahead=True, spare=2)
    for i in range(3):
        assert await pool.send(f"t{i}") == f"t{i}"
    await pool.shutdown()
    assert [e for e in log if e[0] == "prepare"] == []
    assert len([e for e in log if e[0] == "start"]) == 1


class _Provider:
    def __init__(self, order: list) -> None:
        self.order = order
        self.conversations = 0
        self.delays: list = []

    async def new_conversation(self) -> None:
        self.conversations += 1
        self.order.append("new_conversation")

    def is_process_alive(self) -> bool:
        return True

    def set_delete_delay(self, seconds: float) -> None:
        self.delays.append(seconds)


class _Sessions:
    def __init__(self) -> None:
        self.order: list = []
        self.cold_starts = 0
        self.hard_resets = 0
        self.retiring: set = set()
        self.tightened = False
        self.identity_checks = 0

    async def get_or_create(self, key, **kwargs):
        self.cold_starts += 1
        self.provider = _Provider(self.order)
        return self.provider, True, False

    async def end_children_for(self, key):
        self.order.append("end_children")

    async def run_identity_check(self):
        self.identity_checks += 1

    def is_retiring(self, key):
        return key in self.retiring

    async def recycle_if_sandbox_tightened(self, key):
        tightened, self.tightened = self.tightened, False
        return tightened

    async def reset(self, key, *, ends_conversation=False):
        self.hard_resets += 1

    def release(self, key, *, cleanup=False):
        pass

    async def destroy(self, key):
        pass


@pytest.fixture
def delay(monkeypatch):
    # The clock is held, so a prepared conversation has no age unless the case gives it one.
    clock = ManualClock(monotonic_start=100.0)
    clock.install(monkeypatch, agent_pool)
    value = {"secs": 0, "clock": clock}

    async def configured(self):
        return value["secs"]

    monkeypatch.setattr(_WorkflowSessionWorker, "_configured_delete_delay", configured)
    return value


async def _prepared_worker(sessions: _Sessions) -> _WorkflowSessionWorker:
    worker = _WorkflowSessionWorker(sessions, key="wf-pool:r:0", agent=None, model=None, cwd=None)
    await worker.start()
    assert await worker.prepare_reuse()
    return worker


@pytest.mark.asyncio
async def test_a_prepared_reuse_ends_children_first_and_makes_one_conversation(delay):
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    await worker.reset()
    assert sessions.order == ["end_children", "new_conversation"]
    assert sessions.provider.conversations == 1
    assert sessions.cold_starts == 1 and sessions.hard_resets == 0
    assert sessions.identity_checks == 1
    assert worker._is_new is True


@pytest.mark.asyncio
async def test_an_account_switch_after_preparing_reaches_the_next_step(delay):
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    sessions.retiring.add("wf-pool:r:0")
    await worker.reset()
    # The prepared conversation is not used: a hard reset and a new session.
    assert sessions.hard_resets == 1
    assert sessions.cold_starts == 2


@pytest.mark.asyncio
async def test_a_sandbox_tightened_after_preparing_reaches_the_next_step(delay):
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    sessions.tightened = True
    await worker.reset()
    assert sessions.cold_starts == 2
    assert worker._provider is sessions.provider


@pytest.mark.asyncio
async def test_a_delete_delay_changed_after_preparing_reaches_the_next_step(delay):
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    delay["secs"] = 300
    await worker.reset()
    assert sessions.provider.delays[-1] == 300


@pytest.mark.asyncio
async def test_a_prepared_reset_answers_as_the_full_reset_does(delay):
    """The same end state as the unprepared path: one fresh conversation after the
    previous one's children ended, the same checks, no extra session."""
    full, ahead = _Sessions(), _Sessions()
    plain = _WorkflowSessionWorker(full, key="wf-pool:r:0", agent=None, model=None, cwd=None)
    await plain.start()
    await plain.reset()
    worker = await _prepared_worker(ahead)
    await worker.reset()
    assert ahead.order == full.order
    assert (ahead.cold_starts, ahead.hard_resets) == (full.cold_starts, full.hard_resets)
    assert ahead.provider.conversations == full.provider.conversations == 1
    assert ahead.identity_checks == full.identity_checks
    assert (worker._is_new, worker._resumed) == (plain._is_new, plain._resumed)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_workflow_pool_prepares_ahead_with_half_the_width_spare():
    _fn, pool = agent_pool.build_pooled_agent_fn(object(), run_id="r", max_workers=16)
    assert pool._default._prepare_ahead is True and pool._default._spare == 8


@pytest.mark.asyncio
async def test_a_prepared_conversation_left_idle_takes_the_full_reset(delay):
    """A worker prepared at the end of one phase can sit idle until the next; its
    session-start projection (agent spec, steering, MCP mounts) is from then. Past
    ``PREPARED_MAX_AGE_SECS`` the step makes its conversation again."""
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    delay["clock"].advance(agent_pool.PREPARED_MAX_AGE_SECS + 1)
    await worker.reset()
    assert sessions.provider.conversations == 2


@pytest.mark.asyncio
async def test_a_config_change_after_preparing_takes_the_full_reset(delay, monkeypatch):
    from kiro_crew.config import live

    adopted = [object()]
    monkeypatch.setattr(live, "snapshot", lambda: adopted[0])
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    adopted[0] = object()
    await worker.reset()
    assert sessions.provider.conversations == 2
    # Unchanged and fresh: the prepared conversation is used as is.
    again = await _prepared_worker(_Sessions())
    await again.reset()
    assert again._sessions.provider.conversations == 1


@pytest.mark.asyncio
async def test_a_hook_added_after_preparing_takes_the_full_reset(delay, monkeypatch):
    """A PreToolUse hook added since the conversation was made covers a tool its batch
    auto-approves: the step makes its conversation again, as an unprepared one would."""
    from kiro_crew.agent_sdk import spec_hooks

    stale = {"now": False}

    async def projection_stale(provider, agent_id, **_kwargs):
        return stale["now"]

    monkeypatch.setattr(spec_hooks, "hook_projection_stale", projection_stale)
    sessions = _Sessions()
    worker = await _prepared_worker(sessions)
    stale["now"] = True
    await worker.reset()
    assert sessions.provider.conversations == 2
    # Still current: the prepared conversation is used as is.
    stale["now"] = False
    again = await _prepared_worker(_Sessions())
    await again.reset()
    assert again._sessions.provider.conversations == 1


@pytest.mark.asyncio
async def test_a_config_change_while_preparing_takes_the_full_reset(delay, monkeypatch):
    """The conversation being made read the config from before the change."""
    from kiro_crew.config import live

    adopted = [object()]
    monkeypatch.setattr(live, "snapshot", lambda: adopted[0])
    sessions = _Sessions()
    worker = _WorkflowSessionWorker(sessions, key="wf-pool:r:0", agent=None, model=None, cwd=None)
    await worker.start()
    made = sessions.provider.new_conversation

    async def changed_meanwhile() -> None:
        await made()
        adopted[0] = object()

    monkeypatch.setattr(sessions.provider, "new_conversation", changed_meanwhile)
    assert await worker.prepare_reuse()
    monkeypatch.setattr(sessions.provider, "new_conversation", made)
    await worker.reset()
    assert sessions.provider.conversations == 2
