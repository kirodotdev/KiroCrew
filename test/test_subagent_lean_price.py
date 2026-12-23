"""A sub-agent on its KAS parent's engine, keeping no server, weighs lean in the agent budget.

``worker_mcp_selection.subagent_can_be_lean`` decides it from the parent's runtime, the
run's admission plan and its record; every other run, and any answer that cannot be
read, weighs one slot. A run granted lean that takes a dedicated process after all gives
its lean slot back and waits in line for a whole one before that process launches
(``AgentBudget.weigh_whole``, from ``run_start._ensure_dedicated_start_priced_impl``), for at
most the top-up's bound, then over the line. A parent whose slot weighs lean lends nothing.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import agent_budget
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_budget import (
    LEAN_WEIGHT,
    OWN_ENGINE_WEIGHT,
    PERSON_BURST_SLOTS,
    PRIORITY_CHILD,
    PRIORITY_RUNNING_CHILD,
    AgentBudget,
)
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.fabric_engine_capacity import ANYONE, ThrottleKey
from kiro_crew.subagent_manager.admission.start_backend import spawn_backend
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished

#: The runtime fabric is on for these: they price claims on its budget (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures(
    "close_subagent_managers", "runtime_fabric_on", "budget_reads_planted_memory"
)

PARENT = "dashboard:chat-1-1"
WAIT = 3600.0
KAS_HOST = SimpleNamespace(acp_backend=ACP_BACKEND_KAS)


def _info(
    selection: object = (), granted: tuple[str, ...] = (), admitted: object = True
) -> SimpleNamespace:
    execution = SimpleNamespace(mcp_selection=selection, mcp_granted=granted)
    return SimpleNamespace(
        parent_session_key=PARENT, execution_context=execution, _admitted_shared=admitted
    )


@pytest.fixture
def crew_shared(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Kiro Crew's servers on the gateway, a live snapshot, and no config file load."""
    answer = [True]
    monkeypatch.setattr(sel, "crew_servers_shared", lambda cfg, backend: answer[0])
    monkeypatch.setattr(live, "snapshot", lambda: object())

    def no_load() -> KiroCrewConfig:
        raise AssertionError("a sub-agent's price loads no config file")

    monkeypatch.setattr(KiroCrewConfig, "load", no_load)
    return answer


def test_a_bare_run_on_its_kas_parents_engine_may_weigh_lean(crew_shared):
    assert sel.subagent_can_be_lean(KAS_HOST, _info()) is True


@pytest.mark.parametrize(
    "host, info",
    [
        (SimpleNamespace(acp_backend="claude"), _info()),
        (SimpleNamespace(acp_backend="codex"), _info()),
        (SimpleNamespace(acp_backend="pi"), _info()),
        (None, _info()),
        (KAS_HOST, _info(selection=("time",))),
        (KAS_HOST, _info(selection=None)),
        (KAS_HOST, _info(granted=("time",))),
        (KAS_HOST, _info(admitted=False)),
        (KAS_HOST, _info(admitted=None)),
        (KAS_HOST, SimpleNamespace(parent_session_key=PARENT, execution_context=None)),
    ],
    ids=[
        "claude",
        "codex",
        "pi",
        "no-parent-runtime",
        "names-a-server",
        "every-server",
        "granted-a-server",
        "planned-dedicated",
        "plan-unknown",
        "no-record",
    ],
)
def test_every_other_run_weighs_a_whole_slot(crew_shared, host, info):
    assert sel.subagent_can_be_lean(host, info) is False


def test_kiro_crews_servers_in_a_confined_engine_weigh_a_whole_slot(crew_shared):
    crew_shared[0] = False
    assert sel.subagent_can_be_lean(KAS_HOST, _info()) is False


def test_no_live_config_weighs_a_whole_slot(crew_shared, monkeypatch):
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert sel.subagent_can_be_lean(KAS_HOST, _info()) is False


def test_an_unreadable_answer_weighs_a_whole_slot(crew_shared, monkeypatch):
    def boom(cfg: object, backend: str) -> bool:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(sel, "crew_servers_shared", boom)
    assert sel.subagent_can_be_lean(KAS_HOST, _info()) is False


def test_a_run_spawned_naming_no_server_is_priced_lean(monkeypatch):
    """The record ``/api/spawn`` builds (``spawn_mcp_scope``) for a default-agent run that
    names nothing keeps ``()``, and that record prices lean; one naming a server does not."""
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.dashboard import spawn_mcp_scope as route
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
    from kiro_crew.subagent import SubagentInfo

    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron", "time")}
    spec = {"name": "kirocrew", "tools": [f"@{n}" for n in servers], "mcpServers": servers}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS)
    monkeypatch.setattr(worker_session_spec, "worker_session_spec", lambda a, b, cwd=None: spec)
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    monkeypatch.setattr(sel, "crew_servers_shared", lambda cfg, backend: True)
    monkeypatch.setattr(live, "snapshot", lambda: object())
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")

    def priced(raw: object) -> bool:
        execution, _receipt, refusal = asyncio.run(
            route.spawn_mcp_scope(raw, record, agent="", backend=None, cwd="")
        )
        assert refusal is None
        info = SubagentInfo(id="e5f6a7b8", task="t", agent="", parent_session_key=PARENT)
        info.execution_context = execution
        info._admitted_shared = True
        return sel.subagent_can_be_lean(KAS_HOST, info)

    assert priced(None) is True
    assert priced(["time"]) is False


def _budget(free: int = 100) -> tuple[AgentBudget, list[int]]:
    reading = [free]
    budget = AgentBudget(
        read_free=lambda: reading[0],
        read_machine=lambda: 230,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: True,
        engine_shares=lambda: True,
    )
    return budget, reading


def _no_pause(waiting: bool) -> None:
    return None


@pytest.mark.asyncio
async def test_a_lean_child_takes_a_whole_slot_before_its_dedicated_launch():
    budget, _ = _budget()
    await finished(budget.acquire("subagent:a", priority=PRIORITY_CHILD, lean=True), "lean")
    await finished(budget.acquire("subagent:a"), "a second claim on the key")
    assert budget.in_use == LEAN_WEIGHT and budget.lean_held == 1
    await finished(budget.weigh_whole("subagent:a", _no_pause, WAIT), "whole")
    assert budget.in_use == 1.0 and budget.lean_held == 0
    await finished(budget.weigh_whole("subagent:a", _no_pause, WAIT), "again")  # changes nothing
    budget.release("subagent:a")
    assert budget.in_use == 1.0  # both claims kept: the second still holds it
    budget.release("subagent:a")
    assert budget.in_use == 0 and budget.lean_held == 0


@pytest.mark.asyncio
async def test_a_full_budget_holds_the_dedicated_launch_in_line():
    """``_lean_held`` counts keys holding a lean slot; after a flip the person reserve
    (the gap between the width and the lean line) and the heavy line read as before."""
    budget, reading = _budget(free=PERSON_BURST_SLOTS + 1)
    await finished(budget.acquire("subagent:b", priority=PRIORITY_CHILD, lean=True), "lean")
    limit = budget.limit()
    assert limit - budget._lean_limit == PERSON_BURST_SLOTS
    heavy = budget._line(2.0, limit)
    reading[0] = 0  # nothing free now: the whole slot must wait
    budget._limit = None
    budget.limit()
    seen: list[bool] = []
    flip = asyncio.ensure_future(budget.weigh_whole("subagent:b", seen.append, WAIT))
    for _ in range(3):
        await asyncio.sleep(0)
    assert not flip.done() and seen == [True] and budget.lean_held == 1  # keeps its lean slot
    reading[0] = PERSON_BURST_SLOTS + 1
    budget._limit = None
    budget._wake()
    await finished(flip, "whole once it fits")
    assert seen == [True, False] and budget.in_use == 1.0
    budget._limit = None
    after = budget.limit()
    assert after - budget._lean_limit == PERSON_BURST_SLOTS
    assert budget._line(2.0, after) == min(after, max(budget._lean_limit, after // 2, 4))
    assert heavy == min(limit, max(limit - PERSON_BURST_SLOTS, limit // 2, 4))


@pytest.mark.asyncio
async def test_weigh_whole_leaves_a_whole_slot_and_turns_a_borrower_into_its_own_slot():
    budget, _ = _budget()
    await finished(budget.acquire("parent", priority=PRIORITY_CHILD), "parent")
    budget.note_parent("subagent:c", "parent")
    await finished(budget.acquire("subagent:c", priority=PRIORITY_CHILD, lean=True), "borrow")
    assert budget.in_use == 1.0  # the borrower adds nothing to its parent's slot
    for key in ("parent", "nobody"):
        await finished(budget.weigh_whole(key, _no_pause, WAIT), key)
    assert budget.in_use == 1.0 and budget._lent == {"parent": {"subagent:c"}}
    await finished(budget.weigh_whole("subagent:c", _no_pause, WAIT), "own slot")
    assert budget.in_use == 2.0 and not budget._lent
    assert budget._held["subagent:c"].slots == 1 and budget._held["subagent:c"].lender is None
    budget.note_parent("subagent:c2", "parent")  # the parent's slot is its own to lend again
    await finished(budget.acquire("subagent:c2", priority=PRIORITY_CHILD), "lent again")
    assert budget._held["subagent:c2"].slots == 0 and budget.in_use == 2.0
    budget.release("subagent:c")
    assert budget.in_use == 1.0


@pytest.mark.parametrize(
    "cap, others",
    [(None, 0), (2, 0), (3, 0), (5, 3)],
    ids=["no-cap", "cap-2", "cap-3", "cap-5-three-others"],
)
@pytest.mark.asyncio
async def test_a_borrowers_top_up_is_not_held_by_the_learned_cap(cap, others):
    """The top-up's placeholder is no model turn: the learned cap, which already counts the
    borrowing child itself, does not hold it however close to the cap that count sits."""
    from kiro_crew.agent_budget import PRIORITY_PERSON
    from kiro_crew.learned_throttle_cap import LearnedCap

    budget = AgentBudget(
        read_free=lambda: 100,
        read_machine=lambda: 230,
        floor=0,
        cap_enabled=lambda: True,
        memory_lifted=lambda: True,
        engine_shares=lambda: True,
    )
    await finished(budget.acquire("parent", priority=PRIORITY_PERSON), "parent")
    budget.note_parent("subagent:g", "parent")
    await finished(budget.acquire("subagent:g", priority=PRIORITY_CHILD), "borrow")
    for at in range(others):
        await finished(budget.acquire(f"subagent:o{at}", priority=PRIORITY_CHILD), "other")
    assert budget._held["subagent:g"].lender == "parent"
    learned = LearnedCap()
    learned.cap, learned._throttle_at = cap, budget._clock()  # a fresh throttle set it
    budget.capacity.throttle(ANYONE).learned = learned
    flip = asyncio.ensure_future(budget.weigh_whole("subagent:g", _no_pause, WAIT))
    for _ in range(3):
        await asyncio.sleep(0)
    try:
        assert flip.done(), f"the top-up waited on learned cap {cap}"
    finally:
        flip.cancel()
    held = budget._held["subagent:g"]
    assert (held.slots, held.weight, held.lender) == (1, 1.0, None)
    assert "subagent:g#whole" not in budget._held


@pytest.mark.parametrize(
    "backend, whole",
    [(ACP_BACKEND_KAS, OWN_ENGINE_WEIGHT), ("claude", 1.0), ("codex", 1.0), (None, 1.0)],
    ids=["kas-engine-of-its-own", "claude", "codex", "unreadable"],
)
@pytest.mark.asyncio
async def test_the_dedicated_arm_waits_for_its_whole_price_with_the_clock_paused(
    monkeypatch, backend, whole
):
    """A dedicated start on KAS (positive identity) takes a KAS engine of its own: a
    sub-agent's origin is never pooled, so it weighs an engine's three slots, as a chat
    on an engine of its own does. Any other backend keeps the whole slot its own price
    tops (``main_price`` prices a non-sharing one at its claim)."""
    from kiro_crew.subagent_manager.run_start import _ensure_dedicated_start_priced_impl

    budget, _ = _budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(
        "kiro_crew.subagent_manager.run_start._DEDICATED_TOPUP_WAIT_SECS", WAIT, raising=False
    )
    await finished(budget.acquire("subagent:d", priority=PRIORITY_CHILD, lean=True), "lean")
    calls: list[str] = []
    manager = SimpleNamespace(
        _gate_wait_mark=lambda info: lambda: calls.append("mark"),
        _gate_exit_reset=lambda info: lambda ms: calls.append("resume"),
    )
    info = SimpleNamespace(
        conversation_key=None,
        id="d",
        _start_priced_shared=False,
        start_backend=lambda resolve: backend,
    )
    await _ensure_dedicated_start_priced_impl(SimpleNamespace(_manager=manager), info)
    assert budget.in_use == whole and budget.lean_held == 0
    assert budget._held["subagent:d"].weight == whole
    assert calls == ["mark", "resume"]
    budget.release("subagent:d")
    assert budget.in_use == 0


@pytest.mark.asyncio
async def test_an_engine_of_its_own_raises_every_held_shape_to_three_slots():
    """``weigh_whole(own_engine=True)``: a lean slot, a whole one and a borrower each end
    holding one slot of :data:`OWN_ENGINE_WEIGHT`; a claim already there, or past it, is
    left as it is; a release gives all of it back."""
    budget, _ = _budget()
    await finished(budget.acquire("parent", priority=PRIORITY_CHILD), "parent")
    await finished(budget.acquire("subagent:l", priority=PRIORITY_CHILD, lean=True), "lean")
    await finished(budget.acquire("subagent:w", priority=PRIORITY_CHILD), "whole")
    budget.note_parent("subagent:b", "parent")
    await finished(budget.acquire("subagent:b", priority=PRIORITY_CHILD), "borrow")
    assert budget.in_use == 2.0 + LEAN_WEIGHT and budget._held["subagent:b"].slots == 0
    for key in ("subagent:l", "subagent:w", "subagent:b"):
        await finished(budget.weigh_whole(key, _no_pause, WAIT, own_engine=True), key)
        held = budget._held[key]
        assert (held.slots, held.weight, held.lender) == (1, OWN_ENGINE_WEIGHT, None), key
    assert budget.in_use == 1.0 + 3 * OWN_ENGINE_WEIGHT
    assert budget.lean_held == 0 and not budget._lent and not budget._waiters
    await finished(budget.weigh_whole("subagent:w", _no_pause, WAIT, own_engine=True), "again")
    await finished(budget.weigh_whole("subagent:w", _no_pause, WAIT), "a whole slot's ask")
    assert budget.in_use == 1.0 + 3 * OWN_ENGINE_WEIGHT
    for key in ("subagent:l", "subagent:w", "subagent:b", "parent"):
        budget.release(key)
    assert budget.in_use == 0 and not budget._held


@pytest.mark.asyncio
@pytest.mark.parametrize("own_engine", [True, False])
async def test_a_top_up_that_fits_does_not_wait_for_the_slot_it_already_holds(own_engine):
    """The budget has room for exactly the final weight beside the other holder."""
    whole = OWN_ENGINE_WEIGHT if own_engine else 1.0
    budget, _ = _budget()
    lean = not own_engine
    await finished(budget.acquire("subagent:t", priority=PRIORITY_CHILD, lean=lean), "its claim")
    await finished(budget.acquire("other", priority=PRIORITY_CHILD), "the other holder")
    budget._limit = budget._lean_limit = 1.0 + whole
    # A bound no wait of this test outlasts: a top-up that joins the line never ends.
    await finished(budget.weigh_whole("subagent:t", _no_pause, 3600.0, own_engine), "the top-up")
    assert budget._held["subagent:t"].weight == whole and budget.in_use == 1.0 + whole
    assert not budget._waiters


@pytest.mark.asyncio
async def test_an_engine_of_its_own_waits_in_line_for_its_three_slots():
    """The top-up waits for room for the engine's weight, not one slot's: a budget with
    room for one more whole slot but not three keeps the claim at its old weight until
    room frees (the bound then takes it over the limit, as for a whole slot)."""
    budget, reading = _budget(free=2)
    await finished(budget.acquire("subagent:q", priority=PRIORITY_CHILD), "whole")
    budget._limit = None  # read again: the held slot, and one free past its warm charge
    limit = budget.limit()
    assert budget.in_use + 1.0 <= limit < budget.in_use + OWN_ENGINE_WEIGHT
    seen: list[bool] = []
    flip = asyncio.ensure_future(budget.weigh_whole("subagent:q", seen.append, WAIT, True))
    for _ in range(3):
        await asyncio.sleep(0)
    assert not flip.done() and seen == [True] and budget._held["subagent:q"].weight == 1.0
    reading[0] = 100
    budget._limit = None
    budget._wake()
    await finished(flip, "three slots once they fit")
    assert seen == [True, False] and budget.in_use == OWN_ENGINE_WEIGHT


@pytest.mark.asyncio
async def test_a_run_asks_its_lean_answer_off_the_loop_and_claims_with_it(monkeypatch):
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    fake = MagicMock()
    fake.acquire = AsyncMock(side_effect=RuntimeError("stop after the claim"))
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", fake)
    asked: list[object] = []

    def lean(host: object, info: object) -> bool:
        asked.append((host, threading.get_ident()))
        return True

    monkeypatch.setattr(sel, "subagent_can_be_lean", lean)
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    monkeypatch.setattr(manager, "_get_parent_runtime", lambda key: KAS_HOST)
    info = SubagentInfo(id="f1e2d3c4", task="t", agent="", parent_session_key=PARENT)
    try:
        await asyncio.wait_for(manager._run_events._run_impl(info), timeout=30)
    except Exception:  # noqa: BLE001 - the run ends at the claim; only the claim is read
        pass
    assert asked == [(KAS_HOST, asked[0][1])] and asked[0][1] != threading.get_ident()
    assert fake.acquire.await_args.kwargs == {
        "priority": PRIORITY_RUNNING_CHILD,
        "lean": True,
        "own_engine": False,
        "throttle": ThrottleKey(backend=info.start_backend(spawn_backend) or ""),
    }


@pytest.mark.asyncio
async def test_a_lean_child_weighs_whole_while_chats_do_not_share():
    """The operator's sharing switch off (or no KAS start read as sharing): the budget's
    own half (``engine_shares_now``) prices a lean-asked sub-agent at one slot."""
    budget = AgentBudget(
        read_free=lambda: 100,
        read_machine=lambda: 230,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: True,
        engine_shares=lambda: False,
    )
    await finished(budget.acquire("subagent:g", priority=PRIORITY_CHILD, lean=True), "whole")
    assert budget.in_use == 1.0 and budget.lean_held == 0


@pytest.mark.asyncio
async def test_a_full_budget_never_ends_an_admitted_run_whose_start_turns_dedicated(monkeypatch):
    """The real path: ``_run_impl`` claims lean, its deadline wraps ``_run_inner``, whose
    dedicated arm calls ``_ensure_dedicated_start_priced``; the budget stays full past the
    run's timeout. The engine's whole price (three slots: the run starts on KAS, the
    default harness) is taken over the limit once the top-up's bound is spent (here 0 s),
    and the run's start goes on."""
    import kiro_crew.subagent as subagent_module
    from kiro_crew.subagent import SubagentInfo, SubagentManager
    from kiro_crew.subagent_manager import run_start

    budget, reading = _budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(sel, "subagent_can_be_lean", lambda host, info: True)
    for module in (subagent_module, run_start):
        monkeypatch.setattr(module, "_DEDICATED_TOPUP_WAIT_SECS", 0.0, raising=False)
    # The run's 1 s timeout reads the sub-agent module's clock: held still, so a slow
    # runner cannot end the run before its start is priced.
    ManualClock().install(monkeypatch, subagent_module)
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    monkeypatch.setattr(manager, "_get_parent_runtime", lambda key: KAS_HOST)
    started: list[float] = []

    async def dedicated_arm(info: object, session_key: str) -> None:
        assert budget.lean_held == 1  # granted lean
        reading[0] = 0  # full from here on, longer than the run's timeout
        budget._limit = None
        await manager._ensure_dedicated_start_priced(info)
        started.append(budget.in_use)

    monkeypatch.setattr(manager, "_run_inner", dedicated_arm)
    info = SubagentInfo(id="a9b8c7d6", task="t", agent="", parent_session_key=PARENT)
    info.timeout_secs = 1
    try:
        await asyncio.wait_for(manager._run_events._run_impl(info), timeout=30)
    except Exception:  # noqa: BLE001 - the run's tail runs on mocks; only its start is read
        pass
    assert started == [OWN_ENGINE_WEIGHT] and budget.lean_held == 0


@pytest.mark.asyncio
async def test_a_flip_counts_no_ended_turn_on_the_learned_cap():
    budget, _ = _budget()
    learned = MagicMock()
    learned.cap = None
    budget.capacity.throttle(ANYONE).learned = learned
    await finished(budget.acquire("subagent:h", priority=PRIORITY_CHILD, lean=True), "lean")
    agents = budget.agent_in_flight
    await finished(budget.weigh_whole("subagent:h", _no_pause, WAIT), "whole")
    learned.note_ended.assert_not_called()
    assert budget.agent_in_flight == agents and budget.in_use == 1.0


@pytest.mark.asyncio
async def test_a_flip_borrows_nothing_even_where_its_parent_could_lend():
    budget, _ = _budget()
    await finished(budget.acquire("parent", priority=PRIORITY_CHILD), "parent")
    await finished(budget.acquire("subagent:i", priority=PRIORITY_CHILD, lean=True), "lean")
    budget.note_parent("subagent:i", "parent")  # a link the claim did not borrow on
    await finished(budget.weigh_whole("subagent:i", _no_pause, WAIT), "whole")
    assert budget.in_use == 2.0 and not budget._lent


@pytest.mark.asyncio
async def test_a_lean_parent_lends_nothing_to_one_or_two_children():
    budget, _ = _budget()
    await finished(budget.acquire("worker", lean=True), "lean worker")
    for child in ("subagent:j1", "subagent:j2"):
        budget.note_parent(child, "worker")
        await finished(budget.acquire(child, priority=PRIORITY_CHILD, lean=True), child)
        assert budget._held[child].slots == 1
    assert budget.in_use == 3 * LEAN_WEIGHT and budget.lean_held == 3 and not budget._lent
    budget.release("worker")  # the parent ends first: each child keeps its own claim
    assert budget.in_use == 2 * LEAN_WEIGHT and budget.lean_held == 2


@pytest.mark.asyncio
async def test_a_whole_parent_still_lends_its_first_child_and_orphans_it_whole():
    budget, _ = _budget()
    await finished(budget.acquire("chat", priority=PRIORITY_CHILD), "whole parent")
    budget.note_parent("subagent:k", "chat")
    await finished(budget.acquire("subagent:k", priority=PRIORITY_CHILD, lean=True), "borrow")
    assert budget._held["subagent:k"].slots == 0 and budget.in_use == 1.0
    budget.release("chat")  # the lender ends first: the borrower takes a whole slot
    assert budget._held["subagent:k"].slots == 1 and budget.in_use == 1.0


@pytest.mark.asyncio
async def test_a_borrowing_run_whose_start_turns_dedicated_takes_a_slot_of_its_own(monkeypatch):
    """The real path again, for a run that borrowed its whole parent's slot (a person's
    chat): its dedicated start gives the parent its slot back and takes one of its own at
    a KAS engine's three slots, over the limit once the bound is spent, and the run's
    start goes on."""
    import kiro_crew.subagent as subagent_module
    from kiro_crew.subagent import SubagentInfo, SubagentManager
    from kiro_crew.subagent_manager import run_start

    budget, reading = _budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(sel, "subagent_can_be_lean", lambda host, info: False)
    for module in (subagent_module, run_start):
        monkeypatch.setattr(module, "_DEDICATED_TOPUP_WAIT_SECS", 0.0, raising=False)
    # The run's 1 s timeout reads the sub-agent module's clock: held still, so a slow
    # runner cannot end the run before its start is priced.
    ManualClock().install(monkeypatch, subagent_module)
    await finished(budget.acquire(PARENT, priority=agent_budget.PRIORITY_PERSON), "person")
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    monkeypatch.setattr(manager, "_get_parent_runtime", lambda key: KAS_HOST)
    started: list[tuple[float, bool]] = []

    async def dedicated_arm(info: object, session_key: str) -> None:
        assert budget._held[session_key].slots == 0  # borrowed the person's slot
        reading[0] = 0
        budget._limit = None
        await manager._ensure_dedicated_start_priced(info)
        started.append((budget.in_use, bool(budget._lent)))

    monkeypatch.setattr(manager, "_run_inner", dedicated_arm)
    info = SubagentInfo(id="b1c2d3e4", task="t", agent="", parent_session_key=PARENT)
    info.timeout_secs = 1
    try:
        await asyncio.wait_for(manager._run_events._run_impl(info), timeout=30)
    except Exception:  # noqa: BLE001 - the run's tail runs on mocks; only its start is read
        pass
    assert started == [(1.0 + OWN_ENGINE_WEIGHT, False)]
