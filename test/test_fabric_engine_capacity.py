"""The background floor and the throttles (``kiro_crew.fabric_engine_capacity``).

At or below main's danger line background work gets no floor: no claim past the slots
held, no engine founded for it, and a sub-agent meets main's memory floor again. Each
sign-in's throttles are its own: one account's never hold or clear another's, a throttle
that names no account holds every one, and an unknown account groups with every other.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
from contextlib import nullcontext
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import (
    agent_budget,
    claims_fabric,
    cpu_lane,
    platform_compat,
    resource_status,
    worker_mcp_selection,
    workflow_memory_fabric,
)
from kiro_crew.adaptive.policy import DEFAULT_DECREASE_COOLDOWN_SECS
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.fabric_engine_capacity import (
    ANYONE,
    LOW_HOLD_SECS,
    MIN_SLOTS,
    THROTTLE_HOLD_SECS,
    EngineCapacity,
    ThrottleKey,
)
from kiro_crew.kiro_prerequisite import _combine_identity_fingerprints
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager.admission import fairness_fabric, start_backend
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

GB = 1024
#: Event-loop passes a burst of immediate spawns needs to settle; a yield count, not time.
_SETTLE_PASSES = 200
A = ThrottleKey("account-a", ACP_BACKEND_KAS)
B = ThrottleKey("account-b", ACP_BACKEND_KAS)


def _config(critical_gb: float) -> SimpleNamespace:
    """A config whose danger line is *critical_gb*; main's shipped default is 2.0."""
    return SimpleNamespace(agent=SimpleNamespace(resource_critical_gb=critical_gb))


# -- the floor --


@pytest.mark.parametrize(
    ("avail_mb", "critical_mb", "slots"),
    [
        (2047.0, 2048.0, 0),
        (2048.0, 2048.0, 0),  # main's own classifier calls the line itself critical
        (2049.0, 2048.0, MIN_SLOTS),
        (None, 2048.0, MIN_SLOTS),  # an unread host is not a low one
        (10.0, 0.0, MIN_SLOTS),  # the line is turned off
    ],
)
def test_the_floor_is_zero_at_or_below_the_danger_line(avail_mb, critical_mb, slots) -> None:
    assert EngineCapacity.floor(avail_mb, critical_mb) == slots


@pytest.mark.parametrize(
    ("hand_set_gb", "avail_gb", "low"),
    [
        (2.0, 3, True),  # main's default on 64 GiB is 5%: 3.2 GiB
        (2.0, 4, False),
        (1.0, 3, False),
        (1.0, 4, False),
        (3.0, 3, True),
        (3.0, 4, False),
    ],
)
def test_the_line_is_mains_own_on_a_64_gib_host(monkeypatch, hand_set_gb, avail_gb, low) -> None:
    """X14: a figure set by hand is used as it is, the shipped default follows the host."""
    from kiro_crew import subagent
    from kiro_crew.config import live

    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 64.0)
    monkeypatch.setattr(live, "adopted", lambda: _config(hand_set_gb))
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda **_kw: float(avail_gb))
    assert EngineCapacity().below_line() is low


def test_a_mac_takes_no_reading_and_keeps_its_floor(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)

    def _never() -> float:
        raise AssertionError("a Mac's available reading is not trusted here")

    capacity = EngineCapacity(read_available_mb=_never, read_critical_mb=_never)
    assert not capacity.below_line()


class _Host:
    """A real budget over one injected host: its clock, its free memory, its danger line."""

    def __init__(self, monkeypatch, avail_mb: float, critical_mb: float = 3.2 * GB) -> None:
        self.now = 1000.0
        self.avail_mb = avail_mb
        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        self.capacity = EngineCapacity(
            read_available_mb=lambda: self.avail_mb, read_critical_mb=lambda: critical_mb
        )
        self.budget = AgentBudget(
            read_free=lambda: agent_budget.free_slots_for(self.avail_mb / GB),
            read_machine=lambda: 500,
            clock=lambda: self.now,
            memory_lifted=lambda: True,
            cap_enabled=lambda: True,
            capacity=self.capacity,
        )
        monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(agent_budget, "AGENT_BUDGET", self.budget)
        self.budget.limit()  # every session start's claim reads it before its founding

    def read(self, avail_mb: float) -> None:
        self.avail_mb = avail_mb
        self.now += agent_budget.LIMIT_TTL_SECS + 1
        self.budget.limit()
        self.budget._wake()


async def _settle() -> None:
    for _ in range(_SETTLE_PASSES):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_below_the_line_only_agent_work_waits_and_it_goes_when_memory_is_back(
    monkeypatch,
) -> None:
    host = _Host(monkeypatch, 3 * GB)
    budget = host.budget
    agents = [
        asyncio.ensure_future(budget.acquire(f"w{i}", priority=p))
        for i, p in enumerate((PRIORITY_BACKGROUND, PRIORITY_CHILD))
    ]
    await finished(budget.acquire("chat", priority=PRIORITY_PERSON), "a person")
    await finished(budget.acquire("lead", priority=PRIORITY_CONDUCTOR), "a conductor")
    await _settle()
    assert not any(task.done() for task in agents)
    assert budget.report()["lean_room"] == 0
    host.read(6 * GB)
    await finished(asyncio.gather(*agents), "agent work once memory is back")


@pytest.mark.asyncio
async def test_a_claim_the_line_held_for_its_bound_meets_the_ordinary_limit(monkeypatch) -> None:
    """A host that lives below the line is slow, never stuck, and only floor-wide."""
    host = _Host(monkeypatch, 1 * GB)
    waiting = [asyncio.ensure_future(host.budget.acquire(f"w{i}")) for i in range(6)]
    await _settle()
    host.now += LOW_HOLD_SECS
    host.read(1 * GB)
    await async_wait_until(lambda: sum(task.done() for task in waiting) == MIN_SLOTS)
    await _settle()
    assert sum(task.done() for task in waiting) == MIN_SLOTS
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_fairest_pick_is_not_granted_on_the_limit_of_an_older_head(monkeypatch) -> None:
    """A head that waited its bound does not lend its limit to a claim the line still holds."""
    host = _Host(monkeypatch, 6 * GB)
    budget = host.budget
    await finished(budget.acquire("x1", share="x"), "work above the line")
    host.read(1 * GB)
    old = asyncio.ensure_future(budget.acquire("x2", priority=PRIORITY_CHILD, share="x"))
    await _settle()
    assert not old.done()
    host.now += LOW_HOLD_SECS
    fresh = asyncio.ensure_future(budget.acquire("y1", priority=PRIORITY_CHILD, share="y"))
    await finished(old, "the claim that waited its bound")
    await _settle()
    assert not fresh.done()
    fresh.cancel()
    await asyncio.gather(fresh, return_exceptions=True)


def test_the_lines_bound_is_the_lease_tables_own() -> None:
    readings = rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS
    assert LOW_HOLD_SECS == readings * agent_budget.LIMIT_TTL_SECS


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 9)
    monkeypatch.setattr(rof, "burst_processes", lambda: 1000)
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _start(made: list, key: str, session: str, priority=StartPriority.BACKGROUND) -> asyncio.Task:
    counter = itertools.count(len(made) + 1)

    async def spawn():
        runtime = _Runtime(next(counter) * 10 + len(made))
        made.append(key)
        return runtime

    async def run():
        cpu_lane.set_priority(priority)
        return await ro.table().acquire(key, session, spawn, cap=64)

    return asyncio.get_running_loop().create_task(run(), context=contextvars.copy_context())


@pytest.mark.asyncio
@pytest.mark.parametrize("critical_gb", [3.0, 3.2])
async def test_no_background_engine_is_founded_below_the_line(
    monkeypatch, table, critical_gb
) -> None:
    """X14: a pre-warm, a resume and a normal start at once, 3 GiB free. The reserve alone
    (2 GiB) leaves room for one engine there; main's line does not."""
    host = _Host(monkeypatch, 3 * GB, critical_gb * GB)
    made: list[str] = []
    held = [_start(made, key, key) for key in ("prewarm", "resume", "normal")]
    await _settle()
    assert made == []
    person = _start(made, "chat", "chat", StartPriority.FOREGROUND)
    await finished(person, "a person's start is never held")
    assert made == ["chat"]

    # Memory is back: room for one engine more (4,608 - 2,048 - the person's 384 = 2,176 MB
    # is five of them). Each founding is charged once, and still once after the next reading.
    host.read(4.5 * GB)
    assert host.budget.founding_room_mb() == 2560 - rof.ENGINE_COST_MB == 2176
    ro.table()._wake_place_waiters()
    await finished(asyncio.gather(*held), "the held starts")
    assert sorted(made) == ["chat", "normal", "prewarm", "resume"]
    assert host.budget.founding_room_mb() == 2176 - 3 * rof.ENGINE_COST_MB
    host.read(4.5 * GB)  # none of the four is resident yet: still charged, once each
    assert host.budget.founding_room_mb() == 2560 - 4 * rof.ENGINE_COST_MB
    host.now += agent_budget.WARM_SECS  # resident now, so the reading holds them
    host.read(4.5 * GB - 4 * rof.ENGINE_COST_MB)
    assert host.budget.in_use == 0
    assert host.budget.floor_lost  # 3,072 MB left: below the line again


@pytest.mark.asyncio
async def test_above_the_line_a_full_host_still_founds_a_floor_engine_a_reading(
    monkeypatch, table
) -> None:
    host = _Host(monkeypatch, 1.5 * GB, 1 * GB)  # 1 GiB set by hand, under the reserve
    made: list[str] = []
    tasks = [_start(made, key, key) for key in ("one", "two", "three")]
    await _settle()
    # The floor's four slots hold one engine; the next is the reading's one floor
    # founding, and the third key looks again at the next reading.
    assert made == ["one", "two"]
    host.read(8 * GB)
    ro.table()._wake_place_waiters()
    await finished(asyncio.gather(*tasks), "the third key")


@pytest.mark.parametrize("low", [True, False])
def test_a_sub_agents_floor_is_lifted_only_above_the_line(monkeypatch, low) -> None:
    host = _Host(monkeypatch, 1 * GB if low else 8 * GB)
    fair = SimpleNamespace(floor_lifted=lambda _floor: True)
    lifted = fairness_fabric.floor_lifted_for(fair, None, ACP_BACKEND_KAS, None, 4.0)  # type: ignore[arg-type]
    assert lifted is (not low)
    assert host.capacity.below_line() is low


# -- the throttles --


def _budget(clock: list[float]) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: 200,
        read_machine=lambda: 4000,
        floor=0,
        clock=lambda: clock[0],
        cap_enabled=lambda: True,
    )


async def _running(budget: AgentBudget, who: ThrottleKey, *keys: str) -> None:
    for key in keys:
        await finished(budget.acquire(key, throttle=who), f"{key} starts")


async def _waits(budget: AgentBudget, key: str, who: ThrottleKey) -> bool:
    task = asyncio.ensure_future(budget.acquire(key, throttle=who))
    await _settle()
    if task.done():
        budget.release(key)
        return False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return True


@pytest.mark.asyncio
async def test_one_accounts_learned_cap_neither_holds_nor_is_cleared_by_another() -> None:
    clock = [1000.0]
    budget = _budget(clock)
    await _running(budget, A, "a1", "a2", "a3", "a4")
    budget.note_throttle(key="a1", per_account=True, account=A.account)
    assert budget.capacity.throttle(A).cap == 2
    assert await _waits(budget, "a5", A)
    await _running(budget, B, "b1", "b2", "b3", "b4")
    clock[0] += DEFAULT_DECREASE_COOLDOWN_SECS + 1
    budget.note_throttle(key="b1", per_account=True, account=B.account)
    # Its own four turns taught B's cap, and A's is what it was.
    assert budget.capacity.throttle(B).cap == 2
    assert budget.capacity.throttle(A).cap == 2
    assert await _waits(budget, "a5", A) and await _waits(budget, "b5", B)
    assert budget.learned_cap == 2


@pytest.mark.asyncio
async def test_a_backed_off_account_holds_no_retry_and_no_tool_return_of_another() -> None:
    clock = [1000.0]
    budget = _budget(clock)
    await _running(budget, A, "a1", "a2", "a3", "a4")
    await _running(budget, B, "b1", "b2")
    budget.note_throttle(key="a1", per_account=True, account=A.account)

    async def _retry(key: str) -> None:
        async with budget.off_cap(key):
            pass

    await finished(_retry("b1"), "B's retry passes")
    for key in ("a2", "b2"):
        budget.note_in_tool(key, True)
    clock[0] += agent_budget.PARK_SECS
    assert budget.parked == 2
    for key in ("a2", "b2"):
        budget.note_in_tool(key, False)
    assert budget.takes_return("b2") is None  # B's tool result goes back at once
    held = budget.takes_return("a2")
    assert held is not None  # A's waits for A's room
    for key in ("a1", "a3", "a4"):
        budget.release(key)
    await finished(held, "A's return once A has room")


@pytest.mark.asyncio
async def test_an_accounts_own_hold_is_its_own_and_the_services_is_everyones() -> None:
    clock = [1000.0]
    budget = _budget(clock)
    await _running(budget, A, "a1")
    budget.note_throttle(key="a1", account=A.account)
    assert await _waits(budget, "a2", A)
    assert not await _waits(budget, "b1", B)
    # A shared-capacity throttle names no account: another sign-in does not pass it.
    budget.note_throttle(key="a1", retry_after=40)
    assert await _waits(budget, "b1", B)
    assert await _waits(budget, "c1", ThrottleKey("account-c", ACP_BACKEND_KAS))
    # Another harness is another service.
    assert not await _waits(budget, "x1", ThrottleKey("", ACP_BACKEND_CODEX))
    clock[0] += 41
    assert not await _waits(budget, "b1", B)


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [True, False], ids=["learned-cap", "timed-hold"])
@pytest.mark.parametrize(
    "held", [A, ThrottleKey(B.account, ACP_BACKEND_CODEX)], ids=["account", "harness"]
)
async def test_the_fair_share_never_starts_a_throttled_claim_in_anothers_place(cap, held) -> None:
    """The share holding the fewest slots goes first only among claims that may start."""
    slots = 7
    budget = AgentBudget(
        read_free=lambda: slots,
        read_machine=lambda: slots,
        floor=0,
        clock=lambda: 1000.0,
        cap_enabled=lambda: True,
        memory_lifted=lambda: True,
    )
    for i in range(4):
        await finished(budget.acquire(f"a{i}", share="lead-a", throttle=held), "a holder")
    for key, share in (("b0", "lead-b"), ("b1", "lead-b"), ("c0", "lead-c")):
        await finished(budget.acquire(key, share=share, throttle=B), "a holder")
    budget.note_throttle(key="a0", per_account=cap, account=held.account)
    waiting = {
        key: asyncio.ensure_future(budget.acquire(key, share=share, throttle=who))
        for key, share, who in (
            ("b2", "lead-b", B),
            ("a4", "lead-d", held),  # its share holds nothing: the fairest by count
            ("c1", "lead-c", B),
        )
    }
    await _settle()
    assert not any(task.done() for task in waiting.values())
    budget.release("b0")
    budget.release("b1")
    await finished(waiting["b2"], "B's head")
    await finished(waiting["c1"], "B's next claim")
    await _settle()
    assert not waiting["a4"].done()
    waiting["a4"].cancel()
    await asyncio.gather(waiting["a4"], return_exceptions=True)


@pytest.mark.asyncio
async def test_the_fair_share_passes_over_a_throttled_claim_to_the_next_fairest() -> None:
    budget = AgentBudget(
        read_free=lambda: 4,
        read_machine=lambda: 4,
        floor=0,
        clock=lambda: 1000.0,
        cap_enabled=lambda: True,
        memory_lifted=lambda: True,
    )
    await finished(budget.acquire("a0", share="lead-a", throttle=A), "a holder")
    for i in range(3):
        await finished(budget.acquire(f"b{i}", share="lead-b", throttle=B), "a holder")
    budget.note_throttle(key="a0", account=A.account)
    waiting = [
        asyncio.ensure_future(budget.acquire(key, share=share, throttle=who))
        for key, share, who in (("b3", "lead-b", B), ("a1", "lead-d", A), ("c0", "lead-c", B))
    ]
    await _settle()
    budget.release("b0")
    await finished(waiting[2], "the fairest claim that may start")
    await _settle()
    assert not waiting[0].done() and not waiting[1].done()
    for task in waiting[:2]:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_unknown_account_is_held_by_every_accounts_throttle() -> None:
    clock = [1000.0]
    budget = _budget(clock)
    await _running(budget, A, "a1", "a2")
    await _running(budget, ANYONE, "n1", "n2")
    budget.note_throttle(key="a1", per_account=True, account=A.account)
    # Its turns may be A's, so they count under A's cap and wait for it.
    assert budget.capacity.throttle(A).cap == 2
    assert await _waits(budget, "n3", ANYONE)
    # Bound to B once their sessions exist, they leave A's count.
    budget.bind_throttle("n1", B)
    budget.bind_throttle("n2", B)
    assert budget.capacity.in_flight(A) == 2 and budget.capacity.in_flight(B) == 2
    budget.release("a1")
    budget.release("a2")
    assert not await _waits(budget, "a3", A)


@pytest.mark.asyncio
async def test_a_child_runs_under_its_parents_account() -> None:
    budget = _budget([1000.0])
    await _running(budget, B, "chat")
    for child in ("one", "two"):  # the first borrows the parent's slot
        budget.note_parent(child, "chat")
        await finished(budget.acquire(child, throttle=ThrottleKey(backend=ACP_BACKEND_KAS)), child)
        assert budget._held[child].throttle == B
    budget.note_parent("other", "chat")
    await finished(budget.acquire("other", throttle=ThrottleKey(backend=ACP_BACKEND_CODEX)), "x")
    assert budget._held["other"].throttle == ThrottleKey("", ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_the_line_moves_when_each_accounts_hold_ends(monkeypatch) -> None:
    clock = [1000.0]
    budget = _budget(clock)
    timers: list[tuple[float, object]] = []
    loop = asyncio.get_running_loop()

    def _later(delay, call, *_args):
        timers.append((delay, call))
        return SimpleNamespace(cancel=lambda: None)

    with monkeypatch.context() as patched:
        patched.setattr(loop, "call_later", _later)
        budget.note_throttle(account=A.account)
        clock[0] += 10
        budget.note_throttle(account=B.account)
        assert timers[-1][0] == THROTTLE_HOLD_SECS - 10  # A's end, the first
        clock[0] += timers[-1][0]
        timers[-1][1]()  # type: ignore[operator]
        assert timers[-1][0] == 10  # then B's


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        (("store", "", "vault"), ("store", "", ""), True),  # a read that lost the vault
        (("store", "", ""), ("other", "", ""), False),
        (("", "", "vault"), ("", "", "other"), False),
        (("store", "key", ""), ("store", "new", ""), True),  # KAS never reads the key here
        (("", "key", ""), ("", "new", ""), False),  # the key is the whole sign-in
    ],
)
def test_a_stamp_not_proven_different_is_the_same_account(one, other, same) -> None:
    def stamp(parts: tuple[str, str, str]) -> str:
        store, key, vault = parts
        return _combine_identity_fingerprints(store, vault, key)

    left, right = ThrottleKey(stamp(one)), ThrottleKey(stamp(other))
    assert left.meets(right) is same and right.meets(left) is same


@pytest.mark.asyncio
async def test_a_claim_reads_the_live_sign_in_only_while_something_is_throttled(
    monkeypatch,
) -> None:
    """After a switch from A to B the session's process still says A: its next turn runs
    under B, so that is whose throttle it waits for."""
    clock = [1000.0]
    budget = _budget(clock)
    monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", budget)
    reads = []

    async def _live() -> str:
        reads.append(1)
        return B.account

    provider = SimpleNamespace(backend=ACP_BACKEND_KAS, spawn_identity=A.account)
    manager = SimpleNamespace(get_provider=lambda _key: provider, spawn_identity_reader=_live)
    assert await claims_fabric.claim_throttle(manager, "worker") == A and reads == []
    budget.note_throttle(account=A.account)
    assert await claims_fabric.claim_throttle(manager, "worker") == B and reads == [1]


def test_a_chat_turns_hold_names_the_account_only_for_its_own_limit(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_recovery_fabric

    heard: list[dict] = []
    fake = SimpleNamespace(learns_cap=lambda: False, note_throttle=lambda **kw: heard.append(kw))
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", fake)
    signal = SimpleNamespace(retry_at=None, dependency_scope="s", kind="rate_limited")
    for own in (True, False):
        error = RuntimeError("429")
        error.user_rate_limit = own  # type: ignore[attr-defined]
        chat_recovery_fabric.report_throttle(error, signal, slot_key="chat", account="account-a")
    assert [call["account"] for call in heard] == ["account-a", ""]
    assert {call["key"] for call in heard} == {"chat"}


# -- the claims whose account their session does not name --


class _Sessions:
    """A session manager over planted providers, signed in to B now."""

    def __init__(self, **providers) -> None:
        self.providers = {key.replace("_", ":"): value for key, value in providers.items()}
        self.retiring: set[str] = set()
        self.reads = 0

    def get_provider(self, key: str):
        return self.providers.get(key)

    def is_retiring(self, key: str) -> bool:
        return key in self.retiring

    async def spawn_identity_reader(self) -> str:
        self.reads += 1
        return B.account


def _chat(account: str) -> SimpleNamespace:
    """A chat's provider: the stamp is its own, never its process's."""
    client = SimpleNamespace(_runtime=SimpleNamespace(), backend=ACP_BACKEND_KAS)
    return SimpleNamespace(backend=ACP_BACKEND_KAS, spawn_identity=account, client=client)


def _child_hold(sessions: _Sessions, key: str, parent: str, *, shares: bool = False):
    """The real sub-agent hold (``start_backend.run_held``) for a run on KAS."""
    manager = SimpleNamespace(
        _sessions=sessions,
        _subagent_queue_max_wait_secs=0,
        _get_parent_runtime=lambda _parent: None,
    )
    info = SimpleNamespace(
        person_child=False,
        start_backend=lambda _backend: ACP_BACKEND_KAS,
        _admitted_shared=shares,
        _start_priced_shared=False,  # as with the spawn memory floor turned off
    )
    return start_backend.run_held(manager, info, key, parent)


@pytest.fixture
def throttled(monkeypatch):
    """The gateway's budget with four turns on A, the clock it reads, and its events."""
    clock = [1000.0]
    budget = _budget(clock)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", budget)
    monkeypatch.setattr(worker_mcp_selection, "subagent_can_be_lean", lambda *_a: False)
    return budget


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [True, False], ids=["learned-cap", "timed-hold"])
@pytest.mark.parametrize("shares", [True, False], ids=["shared", "dedicated"])
async def test_a_child_of_an_ended_turn_waits_for_its_own_account_only(
    throttled, cap, shares
) -> None:
    """X16: B's chat spawned it and its turn has ended, so no held slot names B."""
    await _running(throttled, A, "a1", "a2", "a3", "a4")
    await _running(throttled, B, "chat")
    throttled.release("chat")
    throttled.note_throttle(key="a1", per_account=cap, account=A.account)
    assert await _waits(throttled, "a5", A)

    async def _run() -> ThrottleKey:
        async with _child_hold(
            _Sessions(chat=_chat(B.account)), "subagent:b", "chat", shares=shares
        ):
            return throttled._held["subagent:b"].throttle

    assert await finished(_run(), "B's child") == B


@pytest.mark.asyncio
async def test_a_child_on_its_parents_process_is_not_held_by_a_new_sign_in(throttled) -> None:
    """The parent still runs on A after a switch to a throttled B, and so does its child."""
    await _running(throttled, B, "b1")
    throttled.note_throttle(key="b1", account=B.account)

    async def _run() -> ThrottleKey:
        async with _child_hold(_Sessions(chat=_chat(A.account)), "subagent:a", "chat", shares=True):
            return throttled._held["subagent:a"].throttle

    assert await finished(_run(), "A's child") == A


@pytest.mark.asyncio
async def test_a_child_takes_the_account_its_own_process_loads(throttled) -> None:
    """After a switch from A to B the parent's process still runs on A: a child that shares
    it runs on A, one with a process of its own on B, and so does one whose parent is
    marked to restart. Nothing is read while nothing is throttled."""
    sessions = _Sessions(chat=_chat(A.account))
    ask = partial(claims_fabric.child_throttle, sessions, "subagent:x", "chat", ACP_BACKEND_KAS)
    assert await ask() == A and sessions.reads == 0
    throttled.note_throttle(account=A.account)
    assert await ask(shares=True) == A and sessions.reads == 0
    assert await ask() == B
    sessions.retiring.add("chat")
    assert await ask(shares=True) == B
    # Its own harness is kept, and the other one's sign-in is not its own.
    other = partial(claims_fabric.child_throttle, sessions, "subagent:x", "chat", ACP_BACKEND_CODEX)
    sessions.retiring.clear()
    assert await other(shares=True) == ThrottleKey("", ACP_BACKEND_CODEX)


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True], ids=["answered", "adopted-late"])
async def test_a_shared_childs_slot_moves_to_the_account_of_its_process(
    throttled, monkeypatch, late
) -> None:
    """Its session carries no stamp of its own: the process keeps the one its chat's
    session loaded, also when no held slot and no chat names it any more."""
    monkeypatch.setattr(SessionManager, "is_retiring", lambda *_a: False)
    sessions = SessionManager(KiroCrewConfig())
    manager = SubagentManager(sessions=sessions, ctx_builder=SimpleNamespace())
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS, _throttle_account="", spawn_identity="")
    chat = _chat(B.account)
    chat.client._runtime = runtime
    await _running(throttled, ANYONE, "chat")
    claims_fabric.bind_throttle("chat", chat)  # what every claim of the chat does
    throttled.release("chat")

    key = "subagent:shared"
    handle = MagicMock(session_id="s1", memory_mode="persistent", set_model=AsyncMock())

    async def _open(**kwargs):
        if late:
            assert await kwargs["late_adopter"](handle)
            raise RuntimeError("session/new timed out")
        return handle

    runtime.create_session = _open
    monkeypatch.setattr(sessions, "get_subagent_runtime", AsyncMock(return_value=runtime))
    info = SubagentInfo(id="shared", task="t", parent_session_key="chat", cwd="/work/child")
    await _running(throttled, ThrottleKey(backend=ACP_BACKEND_KAS), key)
    assert throttled._held[key].throttle.account == ""
    try:
        with pytest.raises(RuntimeError) if late else nullcontext():
            await manager._create_shared_session(info, key, "kirocrew")
        assert throttled._held[key].throttle == B
    finally:
        manager.close()
        await sessions.close_all()


@pytest.mark.asyncio
async def test_a_bind_lets_the_next_turn_of_unknown_account_go(throttled) -> None:
    """Turns queued before a sign-in switch have no account yet. Each one that starts and
    turns out to be B's leaves A's count, so the next goes at once, not at A's pace."""
    await _running(throttled, A, "a1", "a2")
    throttled.note_throttle(key="a1", per_account=True, account=A.account)
    throttled.release("a1")
    throttled.release("a2")
    waiting = [asyncio.ensure_future(throttled.acquire(f"n{i}")) for i in range(3)]
    for i, task in enumerate(waiting):
        await finished(task, f"n{i}")
        await _settle()
        assert not any(later.done() for later in waiting[i + 1 :])
        throttled.bind_throttle(f"n{i}", B)


@pytest.mark.asyncio
async def test_a_top_up_waits_for_its_own_account_only(throttled) -> None:
    await _running(throttled, B, "b1")
    throttled.note_throttle(account=A.account)
    topped = throttled.weigh_whole("b1", lambda _waiting: None, 3600, own_engine=True)
    await finished(topped, "B's top-up")
    assert throttled.capacity.in_flight(B) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [True, False], ids=["learned-cap", "timed-hold"])
@pytest.mark.parametrize("session_key", ["chat", ""], ids=["chat-ended", "no-chat"])
async def test_a_workflow_run_and_its_pooled_turn_wait_for_their_own_account_only(
    throttled, monkeypatch, cap, session_key
) -> None:
    await _running(throttled, A, "a1", "a2", "a3", "a4")
    throttled.note_throttle(key="a1", per_account=cap, account=A.account)
    monkeypatch.setattr(worker_mcp_selection, "runs_on", lambda _cfg, _key: ACP_BACKEND_KAS)
    sessions = _Sessions(chat=_chat(B.account))
    run_key = agent_budget.workflow_run_key("r1")
    seen: list[ThrottleKey] = []

    async def _traced(self, _source, **_kwargs):
        seen.append(throttled._held[run_key].throttle)
        # The first borrows the run's slot, the second takes its own, the last has no run.
        for step, above in (("w:0", run_key), ("w:1", run_key), ("w:2", "")):
            await workflow_memory_fabric.claim_turn(sessions, step, above)
            seen.append(throttled._held[step].throttle)

    monkeypatch.setattr(WorkflowRunner, "_run_traced", _traced)
    service = WorkflowService(sessions=sessions, persist=False, pool_agents=False)
    runner = service._runner("r1", session_key=session_key)
    await finished(runner.run("", run_id="r1", session_key=session_key), "B's run")
    assert seen == [B, B, B, B]
