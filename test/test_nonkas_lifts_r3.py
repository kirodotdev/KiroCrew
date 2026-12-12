"""Main's sub-agent cap and main's price for a claude or codex start on a sharing KAS gateway.

A nested start meets main's cap as a root one does, with the child reserve kept as main
keeps it; a child main prices weighs that price whole, never a borrowed slot; Kiro CLI's
empty id is an override. A KAS start keeps the answer it had before.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from kiro_crew import limits_off
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "close_subagent_managers")


@pytest.fixture(autouse=True)
def _a_linux_memory_reading(_floor_monkeypatch):
    """These pins size the agent budget by its free-memory reading, which a Mac never
    takes (``agent_budget`` module doc: there the width is the machine's), so they read as
    Linux does on every host; a pin of the Mac's own width sets ``IS_MACOS`` itself."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_MACOS", False)


NON_KAS = (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX)


@pytest.fixture
def kas_sharing(monkeypatch):
    """A gateway on KAS whose chats share, with nothing stored and no guard switch."""
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: backend == ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: False)


@pytest.fixture
def kas_gateway(kas_sharing, monkeypatch):
    """:func:`kas_sharing` whose config runs on KAS; every named backend resolves to itself."""
    from kiro_crew import acp_backends
    from kiro_crew.config import live

    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS, admission_gate=True))
    monkeypatch.setattr(live, "adopted", lambda: cfg)
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    monkeypatch.setattr(acp_backends, "resolve_selected_backend", lambda backend: backend)
    return cfg


# -- B: main's sub-agent cap holds a nested claude or codex start too -------------------


@pytest.mark.parametrize("backend, queued", [(None, False), *((b, True) for b in NON_KAS)])
def test_a_nested_claude_or_codex_start_waits_for_mains_cap(kas_sharing, backend, queued):
    """40 sub-agents run under a cap of 64: a running sub-agent's claude or codex child
    waits in the window for main's 32; its KAS child starts, as before."""
    from unittest.mock import AsyncMock, patch

    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = 40
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), backend=backend, parent_session_key="subagent:parent-1"
        )
    assert info is not None and bool(info.queued) is queued, info


@pytest.mark.parametrize("running", [31, 40])
@pytest.mark.parametrize("backend", [None, *NON_KAS])
def test_the_pick_holds_a_queued_claude_or_codex_child_at_mains_cap(kas_sharing, backend, running):
    """The pump's pick keeps a nested claude or codex row while main's cap is full (40)
    and gives it the reserve's slot at 31, as main's pick does; a KAS child is picked as
    before."""
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    mgr = _TestSpawnAdmissionGateHarness()._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = running
    mgr._queue.append({"parent_session_key": "subagent:parent-1", "backend": backend})
    picked = 0 if backend is None or running < 32 else None
    assert mgr._admission.pick_window_index() == picked


def _queued(running, *, parent, backend, pending_child=None):
    """Whether a spawn on a cap-64 KAS gateway with *running* sub-agents is held."""
    from unittest.mock import AsyncMock, patch

    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = running
    # The pump held, as the gateway holds it before its memory barrier: the planted row
    # stands for a pending child only, so no drain may try to start it, whenever the
    # spawn's own slot-release drain gets past the stagger.
    mgr._queue_dispatch_held = True
    if pending_child is not None:
        mgr._queue.append({"parent_session_key": "subagent:p0", "backend": pending_child})
    kw = {} if backend is None else {"backend": backend}
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), parent_session_key=parent, **kw
        )
    return bool(info.queued)


#: The check's table (r3, bar 2): held per shape, main's column at its own cap 32. A KAS
#: root meets only the gateway's 64, as on the base, so its S1 starts.
SHAPES = {
    "S1 root at 31, a child pending": (31, "sess-1", True, True),
    "S1b root at 30, a child pending": (30, "sess-1", True, False),
    "S2 child at 31": (31, "subagent:p1", False, False),
    "S2b child at 31, a child pending": (31, "subagent:p1", True, False),  # takes the reserve
    "S3 child at 32": (32, "subagent:p1", False, True),
    "S4 child at 40": (40, "subagent:p1", False, True),
}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("cell", [*NON_KAS, "kas-parent-claude-child"])
def test_main_caps_reserve_and_child_slots_as_main_does(kas_sharing, cell, shape):
    running, parent, pending_row, held = SHAPES[shape]
    kas_root = cell.startswith("kas") and parent == "sess-1"
    child = ACP_BACKEND_CLAUDE if cell.startswith("kas") else cell
    backend = None if kas_root else (child if parent != "sess-1" else cell)
    pending = child if pending_row else None
    expect = False if kas_root else held
    assert _queued(running, parent=parent, backend=backend, pending_child=pending) is expect


def _gateway_with_runs(kas: int, capped: list[str]):
    """A cap-64 KAS gateway's manager with *kas* KAS runs and one run per *capped*
    backend live (``_running_count`` their sum)."""
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentInfo

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    for i, backend in enumerate([ACP_BACKEND_KAS] * kas + capped):
        mgr._agents[f"run-{i}"] = SubagentInfo(
            id=f"run-{i}", task="t", parent_session_key="sess-9", backend=backend
        )
    mgr._running_count = kas + len(capped)
    return harness, mgr


def _spawn_held(harness, mgr, backend, parent="chat-1-1"):
    from unittest.mock import AsyncMock, patch

    from kiro_crew.subagent import SubagentManager

    kw = {} if backend is None else {"backend": backend}
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), parent_session_key=parent, **kw
        )
    return info


@pytest.mark.parametrize("backend", NON_KAS)
def test_kas_runs_past_32_never_hold_a_claude_or_codex_start(kas_sharing, backend):
    """40 KAS sub-agents running (and refilled): a person's claude or codex start goes
    at once. Only main-capped runs count against main's 32."""
    harness, mgr = _gateway_with_runs(40, [])
    assert not _spawn_held(harness, mgr, backend).queued


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_33rd_main_capped_start_waits_and_goes_at_31(kas_sharing, backend):
    """32 main-capped runs live (and KAS rows still queued, which run nothing): the 33rd
    waits, and starts once one of them ends."""
    from kiro_crew.subagent import SubagentInfo

    harness, mgr = _gateway_with_runs(8, [backend] * 32)
    for i in range(10):
        row = SubagentInfo(id=f"q-{i}", task="t", parent_session_key="sess-9", backend="kas")
        row.queued = True
        mgr._agents[row.id] = row
    info = _spawn_held(harness, mgr, backend)
    assert info.queued
    mgr._agents.pop("run-8")
    mgr._running_count -= 1
    with patch_memory():
        mgr._drain_queue()
    assert info.id not in [q.get("_preassigned_id") for q in mgr._queue]


@pytest.mark.parametrize("backend", NON_KAS)
@pytest.mark.parametrize("start", [None, *NON_KAS])
def test_the_gateways_cap_still_bounds_every_kind(kas_sharing, backend, start):
    """31 main-capped runs and KAS ones up to the gateway's 64: the next start of either
    kind waits at the gateway's cap."""
    harness, mgr = _gateway_with_runs(33, [backend] * 31)
    assert _spawn_held(harness, mgr, start).queued


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_persons_queued_start_keeps_its_place(kas_sharing, backend, monkeypatch):
    """32 main-capped runs live: a person's start and then automation's both wait; when
    one run ends, the person's start takes the seat."""
    from kiro_crew import subagent
    from kiro_crew.testing.clock import ManualClock

    # The later start stays behind the stagger the person's start stamps: the clock the
    # stamp and the pump's check read stands still, so no runner's speed moves it past.
    ManualClock().install(monkeypatch, subagent)
    harness, mgr = _gateway_with_runs(10, [backend] * 32)
    mgr._spawn_stagger_secs = 0.25
    person = _spawn_held(harness, mgr, backend, parent="chat-1-1")
    later = _spawn_held(harness, mgr, backend, parent="sess-7")
    assert person.queued and later.queued
    mgr._agents.pop("run-10")
    mgr._running_count -= 1
    with patch_memory():
        mgr._drain_queue()
    queued = [q.get("_preassigned_id") for q in mgr._queue]
    assert person.id not in queued and later.id in queued


def patch_memory():
    from unittest.mock import patch

    return patch("kiro_crew.subagent.check_memory_available", return_value=(True, 64.0))


# -- C: a claude or codex price is neither lost nor misread ------------------------------


def _budget(free: int = 100, machine: int = 200):
    from kiro_crew import agent_budget

    return agent_budget.AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: machine,
        memory_lifted=lambda: False,
        cap_enabled=lambda: False,
        engine_shares=lambda: True,
    )


def _paused(_waiting: bool) -> None:
    return None


def _total(budget) -> float:
    return sum(h.slots * h.weight for h in budget._held.values() if not h.overdraft)


@pytest.mark.parametrize("parent", [ACP_BACKEND_KAS, *NON_KAS])
@pytest.mark.parametrize("backend, charge", [(ACP_BACKEND_KAS, 0.0), *((b, 3.0) for b in NON_KAS)])
def test_a_main_priced_loan_is_charged_its_whole_price_at_the_lend(
    kas_sharing, parent, backend, charge
):
    """C1: a claude or codex child borrows its parent's slot (a full budget of parents
    cannot deadlock) and is charged its price at the lend: the lent seat plus 3 more, 4 in
    all. Nothing tops it up later, so a caller that never weighs it whole (a workflow step)
    pays the same. A KAS child still weighs nothing until its top-up, which adds one."""
    from kiro_crew import agent_budget

    budget = _budget()

    async def _run() -> tuple[float, float]:
        await budget.acquire("parent-1", own_engine=agent_budget.main_price(parent))
        budget.note_parent("child-1", "parent-1")
        before = budget.in_use
        price = agent_budget.main_price(backend)
        await budget.acquire("child-1", priority=agent_budget.PRIORITY_CHILD, own_engine=price)
        assert budget._held["child-1"].lender == "parent-1"
        lent = budget.in_use - before
        await budget.weigh_whole("child-1", _paused, 0.0)
        assert budget.in_use == _total(budget)
        return lent, budget.in_use - before

    whole = 1.0 if backend == ACP_BACKEND_KAS else charge  # KAS: weigh_whole's one slot
    assert asyncio.run(_run()) == (charge, whole)


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, *NON_KAS])
def test_a_queued_child_main_prices_takes_its_parents_slot_and_its_whole_price(
    kas_sharing, backend
):
    """C1, ``_wake``: a claude or codex child that waited in a full line takes its parent's
    slot when one is lent free and is charged its price there (3 over the lent seat), so
    its parent and it weigh 4, not 1; a KAS child takes the seat at no charge, as before."""
    from kiro_crew import agent_budget

    budget = _budget(free=0, machine=0)

    async def _run() -> tuple[bool, float]:
        await budget.acquire("parent-1")
        for i in range(agent_budget.MIN_SLOTS - 1):
            await budget.acquire(f"filler-{i}")
        budget.note_parent("child-a", "parent-1")
        await budget.acquire("child-a", priority=agent_budget.PRIORITY_CHILD)  # the one lend
        budget.note_parent("child-b", "parent-1")
        price = agent_budget.main_price(backend)
        waiting = asyncio.ensure_future(
            budget.acquire("child-b", priority=agent_budget.PRIORITY_CHILD, own_engine=price)
        )
        for _ in range(3):
            await asyncio.sleep(0)
        queued = not waiting.done()
        before = budget.in_use
        budget.release("child-a")  # _wake lends the parent's slot to child-b
        await await_until(waiting, what="child-b granted")
        assert budget.in_use == _total(budget)
        return queued, budget.in_use - before

    expected = 0.0 if backend == ACP_BACKEND_KAS else 3.0
    assert asyncio.run(_run()) == (True, expected)


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, *NON_KAS])
@pytest.mark.parametrize("when", ["before the child's grant", "while it lends"])
def test_a_lender_that_ends_leaves_the_count_equal_to_the_holds(kas_sharing, backend, when):
    """C1: a parent released while its child waits leaves the child to be priced as its own
    claim; one released while it lends hands the borrower the seat, and the count moves by
    the borrower's own weight: a claude or codex orphan weighs 4, a KAS one 1."""
    from kiro_crew import agent_budget

    budget = _budget(free=0, machine=0)

    async def _run() -> float:
        await budget.acquire("parent-1")
        for i in range(agent_budget.MIN_SLOTS - 1):
            await budget.acquire(f"filler-{i}")
        budget.note_parent("child-a", "parent-1")
        await budget.acquire("child-a", priority=agent_budget.PRIORITY_CHILD)
        budget.note_parent("child-b", "parent-1")
        price = agent_budget.main_price(backend)
        waiting = asyncio.ensure_future(
            budget.acquire("child-b", priority=agent_budget.PRIORITY_CHILD, own_engine=price)
        )
        if when == "while it lends":
            budget.release("child-a")
            await await_until(waiting, what="child-b granted")
        budget.release("parent-1")
        assert budget.in_use == _total(budget)
        if when == "before the child's grant":
            budget.release("child-a")
            for i in range(agent_budget.MIN_SLOTS - 1):
                budget.release(f"filler-{i}")  # room for its own whole price
            await await_until(waiting, what="child-b granted")
            assert budget.in_use == _total(budget)
        held = budget._held["child-b"]
        return held.slots * held.weight

    own = 1.0 if backend == ACP_BACKEND_KAS else 4.0
    assert asyncio.run(_run()) == own


@pytest.mark.parametrize("backend", NON_KAS)
def test_off_no_claim_is_main_priced(monkeypatch, backend):
    """With the runtime fabric off no claim carries main's price, so a claude or codex
    child borrows and is weighed exactly as on main."""
    from kiro_crew import agent_budget

    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    assert agent_budget.main_price(backend) is False


# The fuzz the check ran (r4), made deterministic: a fixed clock, a fixed 6-slot limit,
# fixed seeds. BASE_* were measured by the same driver before this change, and
# KAS_ONLY_TRACE is the digest of every step's count and holds on KAS-only sequences there.
FUZZ_SEEDS, FUZZ_STEPS = 50, 300
BASE_WORST_OVER, BASE_LONGEST_KAS_ROOT_WAIT = 5.0, 208
KAS_ONLY_TRACE = "be411cd86ffda7e9"


async def _fuzz(seed: int, kinds: list[str]) -> tuple[int, float, int, str]:
    import hashlib
    import random

    from kiro_crew import agent_budget as ab

    rnd, now = random.Random(seed), [0.0]
    b = ab.AgentBudget(
        read_free=lambda: 6,
        read_machine=lambda: 8,
        clock=lambda: now[0],
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    tasks: dict[str, asyncio.Task] = {}
    kinds_of, started, flags = {}, {}, {}
    workflow, main_keys, loaned, trace = set(), set(), set(), []
    drift, underpriced, worst_excess, kas_wait, n = 0, 0, float("-inf"), 0, 0
    for step in range(FUZZ_STEPS):
        now[0] += 1.0
        op, held = rnd.random(), list(b._held)
        if op < 0.40 or not held:
            n += 1
            kind = rnd.choice(kinds)
            key = f"{kind}-{n}"
            parent = rnd.choice(held) if held and rnd.random() < 0.6 else None
            if parent is not None:
                b.note_parent(key, parent)
            lean = kind == "kas" and rnd.random() < 0.3
            own: object
            if kind == "kas" and rnd.random() < 0.2:
                flags[key] = True
                own = lambda k=key: flags[k]  # noqa: E731 - an engine price, asked each weigh
            else:
                own = ab.main_price(kind) if kind != "kas" else False
            if kind != "kas":
                main_keys.add(key)
                if rnd.random() < 0.3:
                    workflow.add(key)  # a workflow step: never weighed whole
            kinds_of[key] = kind + ("-root" if parent is None else "-child")
            started[key] = step
            priority = rnd.choice([ab.PRIORITY_CHILD, ab.PRIORITY_BACKGROUND])
            claim = b.acquire(key, priority=priority, lean=lean, own_engine=own)  # type: ignore[arg-type]
            tasks[key] = asyncio.ensure_future(claim)
        elif op < 0.65:
            b.release(rnd.choice(held))
        elif op < 0.75:
            lenders = [k for k in b._lent if k in b._held]
            b.release(rnd.choice(lenders) if lenders else rnd.choice(held))  # a lending parent
        elif op < 0.90:
            choices = [k for k in held if k not in workflow]
            if choices:
                await b.weigh_whole(rnd.choice(choices), _paused, 0.0)
        else:
            for k in list(flags):
                if rnd.random() < 0.5:
                    flags[k] = False  # the engine shares now: re-priced at the next wake
            b._wake()
        for _ in range(3):
            await asyncio.sleep(0)
        for k, task in list(tasks.items()):
            if task.done():
                if kinds_of[k] == "kas-root":
                    kas_wait = max(kas_wait, step - started[k])
                tasks.pop(k)
        drift += abs(b._in_use - _total(b)) > 1e-9
        # Every priced claim weighs its price: 1 x 3 on its lender's seat while that
        # lives, 4 whole on its own (granted so, or the orphan of an ended lender).
        for k in main_keys & b._held.keys():
            h = b._held[k]
            priced = (h.slots, h.weight) == (1, 3.0) if h.lender else h.slots * h.weight == 4.0
            underpriced += not priced
        loaned |= {k for k in main_keys if k in b._held and b._held[k].lender is not None}
        live_loans = sum(1 for k in loaned if k in b._held)  # a loan, or its orphan: 4 each
        worst_excess = max(worst_excess, b._in_use - b.limit() - 4 * live_loans)
        holds = sorted((k, h.slots, h.weight) for k, h in b._held.items())
        trace.append((round(b._in_use, 6), tuple(holds)))
    for task in tasks.values():
        task.cancel()
    await asyncio.gather(*tasks.values(), return_exceptions=True)
    digest = hashlib.sha256(repr(trace).encode()).hexdigest()[:12]
    return drift + underpriced, worst_excess, kas_wait, digest


def test_the_budget_count_stays_honest_under_a_random_line(kas_sharing, monkeypatch):
    """After every step of a random line (claims of KAS, claude and codex, roots and
    children, lean and engine-priced, releases, a lending parent's release, top-ups, a
    re-price, workflow claims never weighed whole) the count equals the holds and every
    priced claim weighs its price; the line stands over the limit by no more than the
    base's worst plus 4 a main-priced loan still held (the loan or its orphan);
    no KAS root waits longer than on the base; and a KAS-only line is the base's, step for
    step."""
    import hashlib

    from kiro_crew import agent_budget
    from kiro_crew.testing.clock import ManualClock

    # The line runs on its own clock; the budget's reading age and its warm charges
    # read ``time.monotonic`` (LIMIT_TTL_SECS, WARM_SECS), held still so no runner's
    # speed re-reads the limit or ends a charge part-way through a line.
    ManualClock().install(monkeypatch, agent_budget)
    mixed = [
        asyncio.run(_fuzz(seed, ["kas", "kas", "claude", "codex"])) for seed in range(FUZZ_SEEDS)
    ]
    assert [seed for seed, row in enumerate(mixed) if row[0]] == []
    assert max(row[1] for row in mixed) <= BASE_WORST_OVER
    assert max(row[2] for row in mixed) <= BASE_LONGEST_KAS_ROOT_WAIT
    kas_only = [asyncio.run(_fuzz(seed, ["kas"]))[3] for seed in range(FUZZ_SEEDS)]
    assert hashlib.sha256(repr(kas_only).encode()).hexdigest()[:16] == KAS_ONLY_TRACE


def test_kiro_clis_empty_override_is_an_override_not_unset(kas_sharing, monkeypatch):
    """C2: ``backend_override=""`` is Kiro CLI, priced as main prices it, never the
    chat's own backend (here KAS)."""
    from kiro_crew import turn_class, worker_mcp_selection
    from kiro_crew.acp_backends import ACP_BACKEND_KIRO
    from kiro_crew.config import live

    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(agent=None))
    monkeypatch.setattr(worker_mcp_selection, "runs_on", lambda cfg, key: ACP_BACKEND_KAS)
    assert getattr(turn_class.engine_price("chat-9-9", ACP_BACKEND_KIRO, False), "floor") == 4.0
    assert getattr(turn_class.engine_price("chat-9-9", None, False), "floor", 1.0) == 1.0


@pytest.mark.parametrize("backend", NON_KAS)
def test_main_price_reads_the_adopted_config_and_loads_none(kas_sharing, monkeypatch, backend):
    """C3: the price reads ``agent.subagent_cost_gb`` from the adopted config, never a
    config load on the loop."""
    from kiro_crew import agent_budget
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    adopted = SimpleNamespace(agent=SimpleNamespace(spawn_min_memory_gb=4.0, subagent_cost_gb=2.0))
    monkeypatch.setattr(live, "adopted", lambda: adopted)

    def _load(*_a, **_k):
        raise AssertionError("main_price loaded the config")

    monkeypatch.setattr(KiroCrewConfig, "load", _load)
    assert getattr(agent_budget.main_price(backend), "floor") == 16.0


# -- the r2 survivors: each mutation the check left alive now fails a pin ---------------


def test_the_cold_start_widening_widens_the_main_width_permit(kas_gateway, monkeypatch):
    """C5: ``widen_cold_start_queues`` widens the claude and codex main-width permit
    beside ``_start_sem``."""
    from kiro_crew import cold_start_sizing
    from kiro_crew.config import live
    from kiro_crew.session_allocation import new_cold_start_semaphore
    from kiro_crew.session_parts import config_apply
    from kiro_crew.start_priority import StartPriority

    narrow = SimpleNamespace(cold_start_concurrency=2)
    monkeypatch.setattr(live, "adopted", lambda: SimpleNamespace(agent=narrow))
    sem = new_cold_start_semaphore(limits_off.UNLIMITED)
    cold_start_sizing.unshared_permit(sem, ACP_BACKEND_CLAUDE, StartPriority.BACKGROUND)
    kept = cold_start_sizing._UNSHARED[sem]
    manager = SimpleNamespace(
        _cold_start_agent=SimpleNamespace(cold_start_concurrency=6, runtime_spawn_concurrency=4),
        _start_sem=sem,
    )
    config_apply.widen_cold_start_queues(manager)  # type: ignore[arg-type]
    assert kept.limit == 7  # 6 background permits, plus the reserve


# -- A person's KAS chat starts 16 claude or codex sub-agents at once (the mixed case) ---
#
# No machine run covers this case, so these pins are its evidence. The numbers in them
# are main's, measured by the same drive on main 7be16d2b480 (its own cap 32, no budget):
# with the spawn stagger held long, 1 starts and 15 queue, the floor is read at each of
# the 16 spawns and again at each of the 15 releases, and the pump releases one a pass.


def _burst_through_the_gate(backend: str) -> tuple[int, int, int, object, object]:
    """16 spawns from a person's chat through the real gate, one after another, on a
    KAS gateway (cap 64): started, queued, floor reads, the harness and its manager."""
    from unittest.mock import AsyncMock, patch

    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._spawn_stagger_secs = 3600.0  # one start a stagger window, on any clock
    # The window has just passed, on a host up less than an hour too.
    mgr._last_spawn_ts = time.monotonic() - mgr._spawn_stagger_secs
    reads = [0]

    def _memory(*_a, **_k):
        reads[0] += 1
        return (True, 64.0)

    started = queued = 0
    with (
        patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)),
        patch("kiro_crew.subagent.check_memory_available", side_effect=_memory),
    ):
        for _ in range(16):
            info, _events, _sel = harness._spawn_capturing_queued(
                mgr, memory=None, parent_session_key="chat-1-1", backend=backend
            )
            if info.queued:
                queued += 1
            else:
                started += 1
                mgr._running_count += 1  # the fake engine keeps running
    return started, queued, reads, harness, mgr


@pytest.mark.parametrize("backend", NON_KAS)
def test_g1_a_burst_of_16_meets_mains_split_and_reads_the_floor_16_times(kas_sharing, backend):
    """The gate starts and queues the burst as main does (1 and 15 behind the stagger),
    and reads the spawn memory floor once a spawn, 16 in all."""
    started, queued, reads, _harness, _mgr = _burst_through_the_gate(backend)
    assert (started, queued, reads[0]) == (1, 15, 16)


@pytest.mark.parametrize("backend", NON_KAS)
@pytest.mark.parametrize("limit, admitted, in_use", [(24, 3, 12.0), (128, 16, 64.0)])
def test_g2_the_budget_prices_a_persons_16_sub_agents_at_mains_cost(
    kas_sharing, backend, limit, admitted, in_use
):
    """A person's turn holds its slot and its 16 sub-agents claim as run_lifecycle claims
    them (the person as parent, PRIORITY_PERSON_CHILD, main's price, 4 slots): a 24-slot
    budget admits 3 (the first on the person's seat), a 128-slot one all 16; the person's
    next turn and a KAS worker are admitted beside them either way."""
    from kiro_crew import agent_budget as ab

    now = [0.0]
    budget = ab.AgentBudget(
        read_free=lambda: limit,
        read_machine=lambda: limit + 8,
        clock=lambda: now[0],
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    price = ab.main_price(backend)

    async def _run() -> tuple[int, float, bool, bool, float]:
        await budget.acquire("chat-1-1", priority=ab.PRIORITY_PERSON)
        tasks = []
        for i in range(16):
            key = f"subagent:{backend}-{i}"
            budget.note_parent(key, "chat-1-1")
            claim = budget.acquire(key, priority=ab.PRIORITY_PERSON_CHILD, own_engine=price)
            tasks.append(asyncio.ensure_future(claim))
        for _ in range(5):
            await asyncio.sleep(0)
        granted, first = sum(t.done() for t in tasks), budget.in_use
        kas = asyncio.ensure_future(budget.acquire("worker-kas", priority=ab.PRIORITY_BACKGROUND))
        turn = asyncio.ensure_future(budget.acquire("chat-1-1-next", priority=ab.PRIORITY_PERSON))
        for _ in range(5):
            await asyncio.sleep(0)
        result = (granted, first, kas.done(), turn.done(), budget.in_use)
        for task in [*tasks, kas, turn]:
            task.cancel()
        await asyncio.gather(*tasks, kas, turn, return_exceptions=True)
        return result

    assert asyncio.run(_run()) == (admitted, in_use, True, True, in_use + 2.0)


@pytest.mark.parametrize("backend", NON_KAS)
def test_g3_the_pump_releases_the_queued_burst_under_mains_cap_and_width(kas_sharing, backend):
    """The queued 15 start through the pump one a pass behind the stagger, each re-reading
    the spawn floor, as on main; each start meets main's cold-start width (4) under its
    arrival, where the gateway's own is unlimited."""
    from unittest.mock import patch

    from kiro_crew import cold_start_sizing
    from kiro_crew.config.loader import KiroCrewConfig

    _started, _queued, reads, _harness, mgr = _burst_through_the_gate(backend)
    released: list[int] = []

    def _memory(*_a, **_k):
        reads[0] += 1
        return (True, 64.0)

    with patch("kiro_crew.subagent.check_memory_available", side_effect=_memory):
        while mgr._queue and len(released) < 64:
            mgr._last_spawn_ts = time.monotonic() - mgr._spawn_stagger_secs  # it has passed
            before = len(mgr._queue)
            mgr._drain_queue()
            released.append(before - len(mgr._queue))
            mgr._running_count += released[-1]  # each release runs on
    assert (released, mgr._running_count, reads[0]) == ([1] * 15, 16, 31)
    agent = KiroCrewConfig().agent
    with limits_off.arriving(backend):
        width = cold_start_sizing.cached_cold_start_concurrency(agent)
    assert (cold_start_sizing.cached_cold_start_concurrency(agent), width) == (
        limits_off.UNLIMITED,
        4,
    )


@pytest.mark.parametrize("backend", NON_KAS)
def test_g4_the_burst_is_not_priced_at_the_trunks_one_slot(kas_sharing, monkeypatch, backend):
    """The trunk priced each of these sub-agents at 1 slot, so a 24-slot budget took all 16
    at once; at main's price it takes 3. This cell goes red if the price falls back."""
    from kiro_crew import agent_budget as ab

    assert getattr(ab.main_price(backend), "floor", 1.0) == 4.0
    budget = ab.AgentBudget(
        read_free=lambda: 24,
        read_machine=lambda: 32,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )

    async def _admitted() -> int:
        await budget.acquire("chat-1-1", priority=ab.PRIORITY_PERSON)
        tasks = []
        for i in range(16):
            budget.note_parent(f"sub-{i}", "chat-1-1")
            price = ab.main_price(backend)
            claim = budget.acquire(f"sub-{i}", priority=ab.PRIORITY_PERSON_CHILD, own_engine=price)
            tasks.append(asyncio.ensure_future(claim))
        for _ in range(5):
            await asyncio.sleep(0)
        granted = sum(t.done() for t in tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return granted

    assert asyncio.run(_admitted()) == 3


# -- Step 9: a pick never pays live x queued lookups -----------------------------------

GATEWAY_CELLS = ["off-kas", "off-claude", "off-codex", "on-claude", "on-codex"]


def _lookups(monkeypatch) -> dict[str, int]:
    """Count fairness's main_cap and spawn_backend calls from here on."""
    from kiro_crew.subagent_manager.admission import fairness

    calls = {"main_cap": 0, "spawn_backend": 0}
    real_cap, real_backend = fairness.main_cap, fairness.spawn_backend

    def cap(start):
        calls["main_cap"] += 1
        return real_cap(start)

    def backend(execution, named):
        calls["spawn_backend"] += 1
        return real_backend(execution, named)

    monkeypatch.setattr(fairness, "main_cap", cap)
    monkeypatch.setattr(fairness, "spawn_backend", backend)
    return calls


def _gateway(monkeypatch, cell: str) -> None:
    """A gateway on *cell*'s backend; "off-" turns the runtime fabric off."""
    from kiro_crew import edition_locks

    mode, backend = cell.split("-")
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda b: b == ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: False)
    if mode == "off":
        monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda *_args: False)


def _full_gateway(kas: int, capped: list[str], queued: list[str]):
    """*kas* KAS runs and *capped* runs fill the gateway's cap, *queued* rows wait, and
    then one run ends so one slot is free for the pick."""
    harness, mgr = _gateway_with_runs(kas, capped)
    mgr._user_max_concurrent = mgr._max_concurrent = kas + len(capped)
    for backend in queued:
        assert _spawn_held(harness, mgr, backend).queued
    mgr._agents.pop("run-0")
    mgr._running_count -= 1
    return mgr


ROWS = [*NON_KAS, ACP_BACKEND_KAS] * 4


@pytest.mark.parametrize("cell", GATEWAY_CELLS)
def test_where_the_gateways_cap_is_mains_a_pick_makes_no_cap_lookup(monkeypatch, cell):
    """The fabric off, or a claude or codex gateway: its own cap is main's, so one pick
    and one root_start_ok call neither main_cap nor spawn_backend."""
    _gateway(monkeypatch, cell)
    mgr = _full_gateway(20, [ACP_BACKEND_CLAUDE] * 5, ROWS)
    calls = _lookups(monkeypatch)
    assert mgr._admission.pick_window_index() == 0
    assert mgr._admission.root_start_ok({"backend": ACP_BACKEND_CLAUDE}) is True
    assert calls == {"main_cap": 0, "spawn_backend": 0}


def test_on_a_lifting_gateway_a_pick_walks_once_and_reads_each_backends_cap_once(
    kas_sharing, monkeypatch
):
    """KAS, fabric on: one pick reads spawn_backend once per run and once per row asked
    about, and main_cap once per distinct start backend; a second pick reads no run."""
    from kiro_crew.subagent import SubagentInfo

    mgr = _full_gateway(20, [ACP_BACKEND_CLAUDE] * 5, ROWS)
    calls = _lookups(monkeypatch)
    real = SubagentInfo.start_backend

    def read(run, resolve):
        calls["run_reads"] = calls.get("run_reads", 0) + 1
        return real(run, resolve)

    monkeypatch.setattr(SubagentInfo, "start_backend", read)
    runs, rows = len(mgr._agents), len(mgr._queue)
    mgr._admission.pick_window_index()
    assert calls["main_cap"] <= 3 and calls["spawn_backend"] <= runs + rows, calls
    assert calls["run_reads"] <= runs, calls
    calls.update(main_cap=0, spawn_backend=0, run_reads=0)
    mgr._admission.pick_window_index()
    assert calls["main_cap"] <= 3 and calls["spawn_backend"] <= rows, calls
    assert calls["run_reads"] <= runs, calls
    calls.update(main_cap=0, spawn_backend=0, run_reads=0)
    mgr._admission.root_start_ok({"backend": ACP_BACKEND_CLAUDE})
    assert calls == {"main_cap": 2, "spawn_backend": 1, "run_reads": runs}, calls


@pytest.mark.parametrize("backend", NON_KAS)
def test_under_the_memory_guards_switch_a_claude_start_still_meets_mains_32(
    kas_sharing, monkeypatch, backend
):
    """KIROCREW_MEMORY_GUARDS turns the count lifts off (LIVE_SLOTS reads unlifted) while
    the gateway's auto cap stays raised: main's 32 must still hold a claude or codex start."""
    monkeypatch.setenv(limits_off.MEMORY_GUARDS_ENV, "1")
    assert not limits_off.gateway_lifted(limits_off.LIVE_SLOTS)
    harness, mgr = _gateway_with_runs(8, [backend] * 32)
    assert _spawn_held(harness, mgr, backend).queued


def test_a_counted_run_with_no_start_backend_is_read_once_and_kept(kas_sharing, monkeypatch):
    """A run counted before its start read its backend (or restored without it) is
    resolved by the first walk, kept on the run, and never read again."""
    mgr = _full_gateway(3, [ACP_BACKEND_CLAUDE], [ACP_BACKEND_CLAUDE])
    calls = _lookups(monkeypatch)
    run = mgr._agents["run-1"]
    assert "_start_backend" not in run.__dict__
    mgr._admission.pick_window_index()
    first = calls["spawn_backend"]
    assert run.__dict__["_start_backend"] == ACP_BACKEND_KAS
    calls.update(spawn_backend=0)
    mgr._admission.pick_window_index()
    assert first == len(mgr._agents) + len(mgr._queue), first
    assert calls["spawn_backend"] == 0, calls  # runs and rows both kept


def test_runs_whose_start_read_their_backend_cost_the_walk_nothing(kas_sharing, monkeypatch):
    """Every path a run takes to running reaches ``_run``'s start (run_lifecycle), which
    reads the backend through ``start_backend``; the walk then reads no run."""
    from kiro_crew.subagent_manager.admission.start_backend import spawn_backend

    mgr = _full_gateway(20, [ACP_BACKEND_CLAUDE] * 5, [ACP_BACKEND_CLAUDE] * 3)
    for run in mgr._agents.values():
        run.start_backend(spawn_backend)
    calls = _lookups(monkeypatch)
    mgr._admission.root_start_ok({"backend": ACP_BACKEND_CLAUDE})
    assert calls == {"main_cap": 2, "spawn_backend": 1}, calls


def test_the_start_backend_is_in_memory_only(kas_sharing):
    """No dataclass field, so no record, repr or comparison carries it."""
    import copy
    import dataclasses

    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.admission.start_backend import spawn_backend

    a = SubagentInfo(id="r", task="t", parent_session_key="s", backend=ACP_BACKEND_CLAUDE)
    b, before = copy.copy(a), repr(a)
    assert a.start_backend(spawn_backend) == ACP_BACKEND_CLAUDE
    assert "_start_backend" not in {f.name for f in dataclasses.fields(SubagentInfo)}
    assert repr(a) == before and a == b


@pytest.mark.parametrize("cell", GATEWAY_CELLS)
def test_where_no_floor_is_lifted_a_pass_reads_the_hold_once_and_no_backend(monkeypatch, cell):
    """The fabric off, or a claude or codex gateway: every row's pressure answer is the
    one hold, read once per pass, with no spawn_backend call."""
    _gateway(monkeypatch, cell)
    harness, mgr = _gateway_with_runs(1, [])
    calls = _lookups(monkeypatch)
    reads: list[float | None] = []
    monkeypatch.setattr(mgr, "_memory_pressure_hold", lambda floor_gb=None: reads.append(1) or 2)
    memo: dict = {}
    answers = [mgr._admission.pressure_for(memo, None, b) for b in ROWS]
    assert answers == [2] * len(ROWS)
    assert reads == [1] and calls["spawn_backend"] == 0, calls


def test_on_a_kas_gateway_the_hold_is_still_read_per_start_backend(kas_gateway, monkeypatch):
    """KAS, fabric on: a claude or codex row reads the hold, a KAS row does not."""
    harness, mgr = _gateway_with_runs(1, [])
    calls = _lookups(monkeypatch)
    monkeypatch.setattr(mgr, "_memory_pressure_hold", lambda floor_gb=None: 2)
    memo: dict = {}
    answers = [mgr._admission.pressure_for(memo, None, b) for b in ROWS]
    assert answers == [2, 2, None] * 4
    assert calls["spawn_backend"] == len(ROWS), calls


# -- Step 10: a queued row keeps its start backend ---------------------------------------


def _held_row(harness, mgr, backend):
    """A spawn queued at main's 32 (32 main-capped runs live) and its in-memory row."""
    info = _spawn_held(harness, mgr, backend)
    assert info.queued
    (row,) = [r for r in mgr._queue if r.get("_preassigned_id") == info.id]
    return info, row


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_kept_start_backend_never_reaches_the_store_row(kas_sharing, backend):
    """The gate keeps the backend on the in-memory row; the stored row, and a row built
    again from the same dict, carry no such key."""
    harness, mgr = _gateway_with_runs(8, [backend] * 32)
    info, row = _held_row(harness, mgr, backend)
    assert row["_start_backend"] == backend
    store = mgr._admission.taskq_store()
    stored = store.get(info.id)
    assert stored is not None and "_start_backend" not in stored.params
    rebuilt = mgr._admission.taskq_build_record(
        info.id,
        row,
        parent_session_key="chat-1-1",
        memory_store="",
        app="",
        model=None,
        allowed_tools=None,
        approval_mode=None,
    )
    assert "_start_backend" not in rebuilt.params


@pytest.mark.parametrize("backend", NON_KAS)
@pytest.mark.parametrize("pump", ["sync", "async", "requeued"])
def test_a_row_with_a_kept_backend_starts_through_the_real_pump(kas_sharing, backend, pump):
    """A held row carrying its kept backend starts once a seat frees, through the
    synchronous drain, the coroutine pump, and after a failed dispatch put it back."""
    from unittest.mock import AsyncMock, patch

    from kiro_crew.subagent import SubagentManager

    harness, mgr = _gateway_with_runs(8, [backend] * 32)
    info, row = _held_row(harness, mgr, backend)
    if pump == "requeued":
        mgr._queue.remove(row)
        mgr._admission._requeue_undispatched(row)
        row["_memory_wait_until"] = 0.0
        assert row in mgr._queue
    mgr._agents.pop("run-8")
    mgr._running_count -= 1
    with patch_memory(), patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        if pump == "async":

            async def drain():
                await mgr._drain_queue_async()

            asyncio.run(drain())
        else:
            mgr._drain_queue()
    assert info.id not in [q.get("_preassigned_id") for q in mgr._queue]
    assert not mgr._agents[info.id].queued


def test_a_refilled_row_is_resolved_once_and_kept(kas_sharing, monkeypatch):
    """A row with no kept value (a refill from the store) is resolved at its first
    pick, kept, and never read again."""
    mgr = _full_gateway(20, [ACP_BACKEND_CLAUDE] * 5, [ACP_BACKEND_CLAUDE] * 3)
    for row in mgr._queue:
        row.pop("_start_backend", None)
    calls = _lookups(monkeypatch)
    mgr._admission.pick_window_index()
    assert all(row["_start_backend"] == ACP_BACKEND_CLAUDE for row in mgr._queue)
    calls.update(spawn_backend=0)
    mgr._admission.pick_window_index()
    assert calls["spawn_backend"] == 0, calls


@pytest.mark.parametrize("claude_rows", [0, 16])
def test_a_pick_over_64_kept_rows_reads_no_backend(kas_sharing, monkeypatch, claude_rows):
    """KAS gateway, fabric on: 64 queued rows whose backends are kept, a pick (with the
    pump's pressure hold asked) makes no spawn_backend call."""
    rows = [ACP_BACKEND_KAS] * 64
    for i in range(claude_rows):
        rows[i * 4] = ACP_BACKEND_CLAUDE
    harness, mgr = _gateway_with_runs(64, [])
    for backend in rows:
        assert _spawn_held(harness, mgr, backend).queued
    mgr._agents.pop("run-0")
    mgr._running_count -= 1
    adm = mgr._admission
    pressure: dict = {}

    def held(params):
        adm.pressure_for(pressure, None, None, row=params)
        return False

    adm.pick_window_index(root_held=held)
    calls = _lookups(monkeypatch)
    pressure.clear()
    adm.pick_window_index(root_held=held)
    assert calls["spawn_backend"] == 0, calls


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_stale_kept_backend_is_read_again_at_the_start(kas_sharing, backend):
    """A row kept as KAS whose start is now a claude or codex one: the pick may offer it,
    but the gate's re-entry reads the backend fresh, so it still waits at main's 32."""
    from unittest.mock import AsyncMock, patch

    from kiro_crew.subagent import SubagentManager

    harness, mgr = _gateway_with_runs(8, [backend] * 32)
    info, row = _held_row(harness, mgr, backend)
    row["_start_backend"] = ACP_BACKEND_KAS
    mgr._agents.pop("run-0")
    mgr._running_count -= 1
    with patch_memory(), patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        mgr._drain_queue()
    requeued = [q for q in mgr._queue if q.get("_preassigned_id") == info.id]
    assert requeued and requeued[0]["_start_backend"] == backend


# -- Step 11: a hop re-reads the start backend; a resume asks main's cap -----------------


@pytest.mark.parametrize("hop", NON_KAS)
def test_a_failover_hop_drops_the_kept_start_backend(kas_gateway, monkeypatch, hop):
    """A run kept as KAS that a failover moves to claude or codex reads its new backend:
    priced and counted against main's 32 where it now runs."""
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew import acp_failover_chain
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.admission.start_backend import spawn_backend

    info = SubagentInfo(id="r", task="t", parent_session_key="s", backend=ACP_BACKEND_KAS)
    assert info.start_backend(spawn_backend) == ACP_BACKEND_KAS
    info._failover_verdict = "unavailable"
    monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: [hop])
    monkeypatch.setattr(acp_failover_chain, "failover_successor", AsyncMock(return_value=(hop, [])))
    manager = MagicMock(_write_state_off_loop=AsyncMock(return_value=True))
    asyncio.run(acp_failover_chain.take_runtime_hop(info, manager))
    assert info.backend == hop and info.start_backend(spawn_backend) == hop


def _park(mgr, backend, run_id="parent"):
    """A resident *backend* run that yielded its slot to wait, asking for it back."""
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id=run_id, task="t", parent_session_key="chat-1-1", backend=backend)
    info._slot_released = info._resume_pending = True
    mgr._agents[info.id] = info
    row = {  # the entry request_resume queues, before its own drain
        "_resume_id": info.id,
        "_preassigned_id": info.id,
        "parent_session_key": info.parent_session_key,
        "batch_id": info.batch_id,
        "reason": "",
    }
    mgr._queue.append(row)
    return info, row


def _queue_index(mgr, row) -> int:
    return next(i for i, r in enumerate(mgr._queue) if r is row)


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_resume_waits_at_mains_32_and_goes_first_when_one_ends(kas_sharing, backend):
    """32 claude or codex runs live on a cap-64 KAS gateway: a parked claude or codex
    parent's resume waits (main, at its 32, does not take it either); a fresh claude row
    behind it waits too; when one run ends, the resume is taken first."""
    harness, mgr = _gateway_with_runs(0, [backend] * 32)
    info, row = _park(mgr, backend)
    fresh = _spawn_held(harness, mgr, backend)
    assert fresh.queued
    adm = mgr._admission
    assert not adm.resume_ready(row) and adm.pick_window_index() is None
    mgr._agents.pop("run-0")
    mgr._running_count -= 1
    assert adm.resume_ready(row) and adm.pick_window_index() == _queue_index(mgr, row)


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_held_resume_lets_a_kas_row_start(kas_sharing, backend):
    """A resume held at main's 32 stays in its place; the pick takes the KAS row behind it."""
    harness, mgr = _gateway_with_runs(0, [backend] * 32)
    mgr._user_max_concurrent = mgr._max_concurrent = 33
    _info, row = _park(mgr, backend)
    mgr._max_concurrent = mgr._user_max_concurrent = 32
    kas_row = _spawn_held(harness, mgr, ACP_BACKEND_KAS)
    assert kas_row.queued
    mgr._max_concurrent = mgr._user_max_concurrent = 64
    index = mgr._admission.pick_window_index()
    assert index is not None and mgr._queue[index].get("_preassigned_id") == kas_row.id
    assert row in mgr._queue


@pytest.mark.parametrize("backend", NON_KAS)
def test_one_pump_pass_grants_one_of_two_resumes_at_31(kas_sharing, backend):
    """31 main-capped runs live and two parked parents ask back: one pass grants one,
    the reservation it takes holds the other at 32."""
    _harness, mgr = _gateway_with_runs(0, [backend] * 31)
    _park(mgr, backend, "p-1")
    _park(mgr, backend, "p-2")
    with patch_memory():
        mgr._drain_queue()
    assert mgr._running_count == 32
    assert [r.get("_resume_id") for r in mgr._queue] == ["p-2"]


@pytest.mark.parametrize("backend", NON_KAS)
@pytest.mark.parametrize("how", ["ends", "yields"])
def test_a_held_resume_is_granted_when_a_run_ends_or_yields(kas_sharing, backend, how):
    """No parked parent is left behind: the pump after a claude or codex run ends, or
    yields its own slot to wait, grants the held resume."""
    _harness, mgr = _gateway_with_runs(0, [backend] * 32)
    _info, row = _park(mgr, backend)
    with patch_memory():
        mgr._drain_queue()
    assert row in mgr._queue
    if how == "ends":
        mgr._agents.pop("run-0")
    else:
        mgr._agents["run-0"]._slot_released = True
    mgr._running_count -= 1
    with patch_memory():
        mgr._drain_queue()
    assert row not in mgr._queue and mgr._running_count == 32


@pytest.mark.parametrize("cell", ["off-kas", "off-claude", "off-codex", "on-claude", "on-codex"])
def test_a_resume_where_the_gateways_cap_is_mains_reads_nothing_more(monkeypatch, cell):
    """The fabric off, or a claude or codex gateway: resume_ready reads no backend and no
    cap, and answers as entry_is_resident_resume does."""
    _gateway(monkeypatch, cell)
    _harness, mgr = _gateway_with_runs(0, [ACP_BACKEND_CLAUDE] * 3)
    _info, row = _park(mgr, ACP_BACKEND_CLAUDE)
    calls = _lookups(monkeypatch)
    assert mgr._admission.resume_ready(row) is True
    assert calls == {"main_cap": 0, "spawn_backend": 0}


def test_a_kas_resume_on_a_kas_gateway_is_never_held(kas_sharing, monkeypatch):
    """A KAS run's resume beside 32 claude runs: taken at once (main_cap says KAS is not
    main-capped); its kept start backend means no spawn_backend call."""
    from kiro_crew.subagent_manager.admission.start_backend import spawn_backend

    _harness, mgr = _gateway_with_runs(0, [ACP_BACKEND_CLAUDE] * 32)
    info, row = _park(mgr, ACP_BACKEND_KAS)
    info.start_backend(spawn_backend)
    calls = _lookups(monkeypatch)
    assert mgr._admission.resume_ready(row) is True
    assert calls["spawn_backend"] == 0, calls


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_held_resume_leaves_the_reserve_the_lanes_and_the_queued_count_as_they_were(
    kas_sharing, backend
):
    """A resume held at main's 32 is still a resident run's resume everywhere else: it
    arms the child reserve, no lane counts it as queued, and its parent's queued count
    leaves it out, as for a resume that is not held."""
    _harness, mgr = _gateway_with_runs(0, [backend] * 32)
    adm = mgr._admission
    _info, row = _park(mgr, backend)
    assert not adm.resume_ready(row) and adm.entry_is_resident_resume(row)
    assert adm.capacity_view().reserve_active == (adm.fairness_settings().child_reserve > 0)
    assert sum(lane["queued"] for lane in adm.lane_snapshot()["lanes"].values()) == 0
    assert mgr._queued_depth("chat-1-1") == 0


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_slot_released_kas_run_beside_32_claude_runs_holds_the_33rd(kas_sharing, backend):
    """A KAS run that yielded its slot counts on neither side: 32 main-capped runs still
    hold the 33rd claude or codex start."""
    harness, mgr = _gateway_with_runs(1, [backend] * 32)
    mgr._agents["run-0"]._slot_released = True
    mgr._running_count -= 1
    assert _spawn_held(harness, mgr, backend).queued


@pytest.mark.parametrize("backend", NON_KAS)
def test_waiting_priced_children_are_released_as_earlier_ones_end(kas_sharing, backend):
    """24 slots, a person's turn and 16 priced children: 3 admitted; each one that ends
    lets the next waiting one in, until all 16 have run."""
    from kiro_crew import agent_budget as ab

    budget = ab.AgentBudget(
        read_free=lambda: 24,
        read_machine=lambda: 32,
        clock=lambda: 0.0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    price = ab.main_price(backend)

    async def _run() -> list[int]:
        await budget.acquire("chat-1-1", priority=ab.PRIORITY_PERSON)
        keys = [f"subagent:{backend}-{i}" for i in range(16)]
        tasks = {}
        for key in keys:
            budget.note_parent(key, "chat-1-1")
            tasks[key] = asyncio.ensure_future(
                budget.acquire(key, priority=ab.PRIORITY_PERSON_CHILD, own_engine=price)
            )
        seen, ended = [], set()
        for _ in range(16):
            for _ in range(5):
                await asyncio.sleep(0)
            done = [k for k in keys if tasks[k].done() and k not in ended]
            seen.append(sum(t.done() for t in tasks.values()))
            if not done:
                break
            budget.release(done[0])
            ended.add(done[0])
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        return seen

    seen = asyncio.run(_run())
    assert seen[0] == 3 and seen[-1] == 16 and seen == sorted(seen), seen
