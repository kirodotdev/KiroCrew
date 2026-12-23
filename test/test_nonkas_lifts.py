"""A session on a backend whose chats do not share keeps main's limits on a KAS gateway.

The default lifts (``limits_off.OFF_BY_DEFAULT``) and the raised defaults follow the
gateway's backend; a session arriving on Claude, Codex or any other backend outside
``chat_runtime_sharing_fabric.SHARING_ON_BY_DEFAULT`` names its own (``limits_off.arriving``),
which can only take a lift away. A limit sized for the whole gateway reads the
gateway's answer (``limits_off.gateway_lifted``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew import limits_off
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "close_subagent_managers")

NON_KAS = (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX)
_ALL_DEFAULT_LIFTS = tuple(limits_off.OFF_BY_DEFAULT)


@pytest.fixture
def kas_gateway(monkeypatch):
    """A gateway on KAS whose chats share, with nothing stored and no guard switch, on a
    host of its own: a pod keeps its memory policy whatever is lifted."""
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: backend == ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: False)


def _lifts() -> dict[str, bool]:
    return {name: limits_off.lifted(name) for name in _ALL_DEFAULT_LIFTS}


@pytest.mark.parametrize(
    "backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO, "goose", "", None]
)
def test_a_non_kas_arrival_keeps_every_main_limit(kas_gateway, backend):
    assert all(_lifts().values())
    with limits_off.arriving(backend):
        assert not any(_lifts().values()), _lifts()
    assert all(_lifts().values())


def test_a_kas_arrival_keeps_every_lift(kas_gateway):
    with limits_off.arriving(ACP_BACKEND_KAS):
        assert all(_lifts().values())


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_kas_arrival_right_after_a_claude_one_in_the_same_task_keeps_every_lift(
    kas_gateway, backend
):
    async def _run() -> tuple[bool, bool]:
        with limits_off.arriving(backend):
            claude = any(_lifts().values())
        with limits_off.arriving(ACP_BACKEND_KAS):
            kas = all(_lifts().values())
        return claude, kas

    assert asyncio.run(_run()) == (False, True)


@pytest.mark.parametrize("backend", NON_KAS)
def test_an_arrival_never_adds_a_lift_the_gateway_does_not_make(monkeypatch, backend):
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    with limits_off.arriving(ACP_BACKEND_KAS):
        assert not any(_lifts().values())


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_raised_defaults_read_mains_numbers_for_a_claude_arrival(kas_gateway, backend):
    from kiro_crew.acp.chat_runtime_sharing_fabric import chat_runtime_cap
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.state_parts import slot_directory
    from kiro_crew.subagent_parts.host_memory import _auto_ceiling

    cfg = KiroCrewConfig()
    raised = (
        slot_directory.max_slots_per_creator(),
        chat_runtime_cap(sharing_enabled=True, configured=10),
        _auto_ceiling(cfg),
    )
    assert raised == (256, 64, 64)
    with limits_off.arriving(backend):
        assert (
            slot_directory.max_slots_per_creator(),
            chat_runtime_cap(sharing_enabled=True, configured=10),
            _auto_ceiling(cfg),
        ) == (50, 10, 32)


@pytest.mark.parametrize("backend", NON_KAS)
def test_what_an_arrival_starts_reads_the_gateways_answer_once_it_closes(kas_gateway, backend):
    """Every arrival block is synchronous or awaits only a thread hop (the launch's).
    A task, a timer or a later thread hop it started runs after the block closed and
    judges nothing for it: each reads the gateway's answer."""
    seen: dict[str, bool] = {}

    async def _child() -> None:
        seen["child task"] = limits_off.lifted(limits_off.LIVE_SLOTS)
        seen["child thread"] = await asyncio.to_thread(limits_off.lifted, limits_off.LIVE_SLOTS)

    def _timer() -> None:
        seen["timer"] = limits_off.lifted(limits_off.LIVE_SLOTS)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        with limits_off.arriving(backend):
            seen["own thread hop"] = await asyncio.to_thread(
                limits_off.lifted, limits_off.LIVE_SLOTS
            )
        with limits_off.arriving(backend):
            task = asyncio.create_task(_child())
            loop.call_soon(_timer)
            seen["own block"] = limits_off.lifted(limits_off.LIVE_SLOTS)
        await await_until(task)
        await asyncio.sleep(0)

    asyncio.run(_run())
    assert seen == {
        "own thread hop": False,
        "own block": False,
        "child task": True,
        "child thread": True,
        "timer": True,
    }


@pytest.mark.skipif(sys.platform == "win32", reason="os.sysconf is POSIX")
@pytest.mark.parametrize("backend", NON_KAS)
def test_a_thread_started_inside_reads_the_gateways_answer(kas_gateway, backend):
    from kiro_crew import sandbox_slice

    seen: list[object] = []
    with limits_off.arriving(backend):
        worker = threading.Thread(
            target=lambda: seen.append(sandbox_slice._desired_slice_memory_high())
        )
        worker.start()
        worker.join(FALLBACK_TIMEOUT_SECS)
    assert seen == ["infinity"]


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_gateway_wide_readers_ignore_the_arrival(kas_gateway, backend):
    from kiro_crew import agent_budget

    with limits_off.arriving(backend):
        assert agent_budget._memory_lifted() is True
        assert limits_off.gateway_lifted(limits_off.HOST_MEMORY) is True
        assert not limits_off.lifted(limits_off.HOST_MEMORY)


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_claude_scope_keeps_mains_soft_memory_ceiling(kas_gateway, backend):
    from kiro_crew import sandbox_cgroup

    assert sandbox_cgroup._scope_memory_high_mb(4096, None) is None
    with limits_off.arriving(backend):
        assert sandbox_cgroup._scope_memory_high_mb(4096, None) is not None


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_claude_spawn_keeps_the_memory_floor(kas_gateway, backend):
    from types import SimpleNamespace

    from kiro_crew.constants import DEFAULT_SPAWN_MIN_MEMORY_GB
    from kiro_crew.subagent_manager.admission import gate_execution, start_backend
    from kiro_crew.subagent_manager.admission.fairness import _FairnessMixin

    assert start_backend.spawn_backend(None, backend) == backend
    gate = SimpleNamespace(floor_lifted=lambda floor_gb: gate_execution.floor_lifted(None, floor_gb))  # type: ignore[arg-type]
    floor = DEFAULT_SPAWN_MIN_MEMORY_GB
    for start, lifted in ((backend, False), (ACP_BACKEND_KAS, True), (None, True)):
        assert _FairnessMixin.floor_lifted_for(gate, None, start, None, floor) is lifted  # type: ignore[arg-type]


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_pressure_hold_reads_each_rows_backend(kas_gateway, backend):
    from types import SimpleNamespace

    from kiro_crew.subagent_manager.admission.fairness import _FairnessMixin

    def _hold(floor_gb: float | None = None) -> int | None:
        return None if limits_off.lifted(limits_off.MEMORY_GATE) else 2

    pump = SimpleNamespace(_manager=SimpleNamespace(_memory_pressure_hold=_hold))
    memo: dict[str | None, int | None] = {}
    claude = _FairnessMixin.pressure_for(pump, memo, None, backend)  # type: ignore[arg-type]
    kas = _FairnessMixin.pressure_for(pump, memo, None, ACP_BACKEND_KAS)  # type: ignore[arg-type]
    assert (claude, kas) == (2, None)
    assert memo.pop("lifts") is True  # the pass's one up-front test: the gateway lifts a floor
    assert set(memo) == {backend, ACP_BACKEND_KAS}


def test_off_sets_no_context_and_reads_main(monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    for backend in (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS):
        with limits_off.arriving(backend):
            assert limits_off._ARRIVING.get() is None
            assert not any(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)


def _creator_with_held_slots(tmp_path, held: int):
    from chat_test_helpers import _make_state
    from session_control_helpers import _slot

    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-conductor")
    conductor.agent = "researcher"
    for i in range(held):
        _slot(state, f"held-{i}")._created_by = conductor.key
    return state, conductor


def _held_run_on(monkeypatch, backend: str | None) -> None:
    """The ``held-`` and ``live-`` slots run on *backend* (their own pick); ``None``
    leaves them on the gateway's KAS."""
    from kiro_crew import members

    real = members.session_backend_pick
    monkeypatch.setattr(
        members,
        "session_backend_pick",
        lambda key: backend if key and ("held-" in key or "live-" in key) else real(key),
    )


@pytest.mark.parametrize("held", [None, *NON_KAS])
@pytest.mark.parametrize("backend", [*NON_KAS, None])
def test_a_claude_worker_meets_mains_per_creator_cap(
    kas_gateway, tmp_path, monkeypatch, backend, held
):
    """60 sessions held by the creator: a claude or codex worker is refused at main's 50
    when they are main-capped (claude or codex) themselves, and passes when they are KAS
    (only main-capped sessions count against main's cap); a worker on the gateway's KAS
    passes either way."""
    from session_control_helpers import _agent_resolves, _key

    from kiro_crew.dashboard import session_control as sc

    refused = backend is not None and held is not None
    _held_run_on(monkeypatch, held)
    state, conductor = _creator_with_held_slots(tmp_path, 60)
    _agent_resolves(monkeypatch, "default")
    try:
        asyncio.run(sc.create_session(state, caller_session_key=_key(conductor), backend=backend))
        code = ""
    except sc.SessionControlError as exc:
        code = exc.code
    assert (code == "creator_slot_cap_reached") is refused, code
    assert refused or code == "", code


@pytest.mark.parametrize("live", [None, *NON_KAS])
@pytest.mark.parametrize("backend", [*NON_KAS, None])
def test_a_claude_worker_meets_mains_live_slot_ceiling(
    kas_gateway, tmp_path, monkeypatch, backend, live
):
    """Live slots past main's ceiling (lowered to 3: minting 500 slots costs seconds): a
    claude or codex create is refused as on main when they are main-capped themselves
    and passes when they are KAS (600 KAS beside a claude create); a KAS create passes
    either way."""
    from session_control_helpers import _agent_resolves, _key, _slot

    from kiro_crew.dashboard import session_control as sc

    refused = backend is not None and live is not None
    _held_run_on(monkeypatch, live)
    state, conductor = _creator_with_held_slots(tmp_path, 0)
    for i in range(4):
        _slot(state, f"live-{i}")
    monkeypatch.setattr(sc, "MAX_LIVE_SLOTS", 3)
    _agent_resolves(monkeypatch, "default")
    try:
        asyncio.run(sc.create_session(state, caller_session_key=_key(conductor), backend=backend))
        code = ""
    except sc.SessionControlError as exc:
        code = exc.code
    assert (code == "slot_cap_reached") is refused, code
    assert refused or code == "", code


@pytest.mark.parametrize(
    "backend, running, waits",
    [(ACP_BACKEND_CLAUDE, 40, True), (ACP_BACKEND_CODEX, 40, True), (ACP_BACKEND_KAS, 40, False)]
    + [(ACP_BACKEND_CLAUDE, 31, False)],
)
def test_a_claude_spawn_waits_for_mains_sub_agent_cap(kas_gateway, backend, running, waits):
    """The count is every running sub-agent, KAS ones too; main's cap is 32, the
    gateway's raised one 64."""
    from kiro_crew.subagent_manager.admission import start_backend

    cap = start_backend.main_cap(backend)
    assert (cap is not None and running >= cap) is waits
    # An unknown backend keeps main's cap.
    assert start_backend.main_cap(None) == 32


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_claude_cold_start_holds_a_permit_at_mains_width(kas_gateway, backend):
    import contextlib

    from kiro_crew import cold_start_sizing
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_allocation import new_cold_start_semaphore
    from kiro_crew.start_priority import StartPriority

    agent = KiroCrewConfig().agent
    assert cold_start_sizing.cached_cold_start_concurrency(agent) == limits_off.UNLIMITED
    with limits_off.arriving(backend):
        main_width = cold_start_sizing.cached_cold_start_concurrency(agent)
    assert 0 < main_width < limits_off.UNLIMITED
    gateway_sem = new_cold_start_semaphore(limits_off.UNLIMITED)
    kas = cold_start_sizing.unshared_permit(gateway_sem, ACP_BACKEND_KAS, StartPriority.BACKGROUND)
    assert isinstance(kas, contextlib.nullcontext)

    async def _run() -> tuple[int, int]:
        full = asyncio.Event()
        release = asyncio.Event()
        inside = 0

        async def _start() -> None:
            nonlocal inside
            permit = cold_start_sizing.unshared_permit(
                gateway_sem, backend, StartPriority.BACKGROUND
            )
            async with permit:
                inside += 1
                if inside == main_width:
                    full.set()
                await release.wait()

        tasks = [asyncio.create_task(_start()) for _ in range(main_width + 3)]
        await await_until(full)
        for _ in range(5):
            await asyncio.sleep(0)
        held = inside
        release.set()
        await await_until(asyncio.gather(*tasks))
        return held, inside

    assert asyncio.run(_run()) == (main_width, main_width + 3)


def test_a_start_keeps_mains_width_after_sharing_is_turned_off_live(kas_gateway, monkeypatch):
    """The start gate built while chats shared stays lifted, so a KAS start that opens its
    own process takes the main-width permit once the setting is off."""
    from kiro_crew import cold_start_sizing
    from kiro_crew.session_allocation import new_cold_start_semaphore
    from kiro_crew.start_priority import StartPriority

    def permit(sem):
        return cold_start_sizing.unshared_permit(sem, ACP_BACKEND_KAS, StartPriority.BACKGROUND)

    lifted = new_cold_start_semaphore(limits_off.UNLIMITED)
    assert isinstance(permit(lifted), contextlib.nullcontext)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    assert not isinstance(permit(lifted), contextlib.nullcontext)
    assert cold_start_sizing._UNSHARED[lifted].limit < limits_off.UNLIMITED
    # A gate built at main's width bounds every start by itself.
    assert isinstance(permit(new_cold_start_semaphore(4)), contextlib.nullcontext)


def test_a_start_queued_at_mains_width_does_not_hold_the_identity_sweep(kas_gateway):
    """Only a start in flight holds ``_start_sem``: one still queued at main's width holds
    nothing the sweep's ``drain`` waits for, so the sweep runs before it starts."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_allocation import SessionAllocationService, new_cold_start_semaphore
    from kiro_crew.start_priority import StartPriority

    with limits_off.arriving(ACP_BACKEND_CLAUDE):
        from kiro_crew import cold_start_sizing

        width = cold_start_sizing.cached_cold_start_concurrency(KiroCrewConfig().agent)
    sem = new_cold_start_semaphore(limits_off.UNLIMITED)
    service = SimpleNamespace(
        _start_sem=sem, _deps=SimpleNamespace(logger=logging.getLogger(__name__))
    )
    order: list[str] = []

    async def _run() -> None:
        full, release = asyncio.Event(), asyncio.Event()

        async def _start(n: int) -> None:
            async with SessionAllocationService._held_start_permit(
                service,
                f"k{n}",
                StartPriority.BACKGROUND,
                on_queued=None,
                on_acquired=None,
                backend=ACP_BACKEND_CLAUDE,
            ):
                order.append("start")
                if len(order) == width:
                    full.set()
                await release.wait()

        async def _sweep() -> None:
            async with sem.drain():
                order.append("sweep")

        starts = [asyncio.create_task(_start(n)) for n in range(width + 2)]
        await await_until(full)
        assert sem.held_count == width
        sweep = asyncio.create_task(_sweep())
        while sem._drain_held is None:
            await asyncio.sleep(0)
        release.set()
        await await_until(asyncio.gather(sweep, *starts))

    asyncio.run(_run())
    assert order == ["start"] * width + ["sweep"] + ["start"] * 2


def test_a_claude_claim_weighs_mains_cost_on_a_kas_gateway(kas_gateway, monkeypatch):
    from kiro_crew import agent_budget, subagent, turn_class

    claude = agent_budget.main_price(ACP_BACKEND_CLAUDE)
    assert callable(claude) and claude() is False and claude.floor == 4.0
    assert agent_budget.main_price(ACP_BACKEND_KAS) is False
    assert getattr(turn_class.engine_price("chat-9-9", ACP_BACKEND_CODEX, False), "floor") == 4.0
    assert getattr(turn_class.engine_price("chat-9-9", ACP_BACKEND_KAS, False), "floor", 1.0) == 1.0
    monkeypatch.setattr(subagent, "_spawn_memory_floor_and_cost", lambda *a: (2.0, 1.0))
    assert getattr(agent_budget.main_price(ACP_BACKEND_CLAUDE), "floor") == 8.0

    budget = agent_budget.AgentBudget(
        read_free=lambda: 100, read_machine=lambda: 200, memory_lifted=lambda: False
    )

    async def _run() -> tuple[float, float]:
        await budget.acquire(
            "worker-claude", own_engine=agent_budget.main_price(ACP_BACKEND_CLAUDE)
        )
        claude_weight = budget.in_use
        await budget.acquire("worker-kas", own_engine=agent_budget.main_price(ACP_BACKEND_KAS))
        return claude_weight, budget.in_use - claude_weight

    assert asyncio.run(_run()) == (8.0, 1.0)


def test_a_claude_or_codex_gateway_prices_a_claim_at_one_slot(monkeypatch):
    from kiro_crew import agent_budget

    for gateway in (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX):
        monkeypatch.setattr(limits_off, "_default_backend", lambda gateway=gateway: gateway)
        assert agent_budget.main_price(gateway) is False
        assert agent_budget.main_price(ACP_BACKEND_CLAUDE) is False


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_persons_claude_chat_keeps_one_slot_and_its_overdraft(kas_gateway, backend):
    from kiro_crew import agent_budget

    budget = agent_budget.AgentBudget(
        read_free=lambda: 0, read_machine=lambda: 4, memory_lifted=lambda: False
    )
    price = agent_budget.main_price(backend)

    async def _run() -> tuple[float, int]:
        for i in range(4):
            await budget.acquire(f"bg-{i}")
        await await_until(
            asyncio.ensure_future(
                budget.acquire(
                    "person-claude", priority=agent_budget.PRIORITY_PERSON, own_engine=price
                )
            )
        )
        return budget.in_use, len(budget._held)

    assert asyncio.run(_run()) == (4.0, 5)


@pytest.mark.parametrize("lifted", [False, True], ids=["claude-gateway", "kas-gateway"])
def test_a_mac_never_sizes_the_budget_by_its_available_reading(monkeypatch, lifted):
    """F3: free 0 slots on a 16 GiB machine (112 slots): the width is the machine's
    on macOS whatever the gateway's backend; elsewhere a measured reading sizes it."""
    from kiro_crew import agent_budget, platform_compat

    def _limit() -> float:
        budget = agent_budget.AgentBudget(
            read_free=lambda: 0, read_machine=lambda: 112, memory_lifted=lambda: lifted
        )
        return budget.limit()

    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    assert _limit() == 112
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    assert _limit() == agent_budget.MIN_SLOTS


@pytest.mark.parametrize(
    "backend, queued", [(ACP_BACKEND_CLAUDE, True), (ACP_BACKEND_CODEX, True), (None, False)]
)
def test_the_spawn_gate_holds_a_claude_root_start_at_mains_cap(kas_gateway, backend, queued):
    """40 sub-agents run under a cap of 64: a ``spawn_run backend=claude`` root start
    waits in the window for main's 32; one on the gateway's KAS starts."""
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = 40
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), backend=backend
        )
    assert info is not None and bool(info.queued) is queued, info


@pytest.mark.parametrize("backend", NON_KAS)
def test_the_pump_keeps_a_claude_root_row_until_mains_cap_has_room(kas_gateway, backend):
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = 40
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), backend=backend
        )
        assert info is not None and info.queued
        gate = mgr.spawn
        entries: list[str] = []

        def _counting(*args, **kwargs):
            entries.append(str(kwargs.get("_preassigned_id") or ""))
            return gate(*args, **kwargs)

        mgr.spawn = _counting
        ids = lambda: [q.get("_preassigned_id") for q in mgr._queue]  # noqa: E731

        async def _drain(running: int) -> list[str]:
            mgr._running_count = running
            with patch("kiro_crew.subagent.check_memory_available", return_value=(True, 64.0)):
                mgr._drain_queue()
                for _ in range(20):
                    await asyncio.sleep(0)
            return ids()

        # Kept out of the pick, not popped and put back by the gate on every pass.
        assert asyncio.run(_drain(40)) == [info.id] and entries == []
        assert info.id not in asyncio.run(_drain(10))


# -- Step 11: what counts is judged where the create runs it ---------------------------


@pytest.fixture
def legacy_member_gateway(kas_gateway, monkeypatch):
    """A KAS gateway whose Bot ``pixel`` has no pin and runs on the legacy
    ``agent.member_acp_backend``."""
    from kiro_crew import acp_backends, crewmate_harness
    from kiro_crew.agent_sdk import backends
    from kiro_crew.config import live

    monkeypatch.setattr(acp_backends, "resolve_selected_backend", lambda b: b)
    monkeypatch.setattr(backends, "resolve_selected_backend", lambda b: b, raising=False)
    monkeypatch.setattr(crewmate_harness, "inherited_falls_back", lambda c, crew: False)
    cfg = SimpleNamespace(
        agent=SimpleNamespace(acp_backend="kas", member_acp_backend="", kas_bundle=False),
        agents={"pixel": SimpleNamespace(acp_backend="", member_id="m-pixel")},
    )
    monkeypatch.setattr(live, "adopted", lambda: cfg)
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    return cfg


@pytest.mark.parametrize("member", NON_KAS)
def test_a_legacy_member_backend_bots_sessions_count_as_main(legacy_member_gateway, member):
    """60 workers of a Bot on ``agent.member_acp_backend`` = claude or codex, and its DM
    chat, run there and count against main's 500 and 50 (60 held: refused at 50)."""
    from kiro_crew import members
    from kiro_crew import worker_mcp_selection as w
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    legacy_member_gateway.agent.member_acp_backend = member
    keys = [f"chat-{i}-0" for i in range(60)]
    for key in keys:
        members.note_crewmate_worker_session(key, "m-pixel")
    try:
        assert {w.runs_on(legacy_member_gateway, key) for key in keys} == {member}
        owner = SimpleNamespace(
            _slots={key: SimpleNamespace(_created_by="me") for key in keys},
            _slots_under_construction=set(),
        )
        with limits_off.arriving(member):
            assert SlotRegistry.live_slot_count(owner) == 60
            assert SlotRegistry.creator_slot_count(owner, "me") == 60
            assert w.counts_against_main("dashboard_member-m-pixel", limits_off.LIVE_SLOTS)
    finally:
        for key in keys:
            members.forget_crewmate_worker_session(key)


def _create_code(state, conductor, backend) -> str:
    from session_control_helpers import _key

    from kiro_crew.dashboard import session_control as sc

    try:
        asyncio.run(sc.create_session(state, caller_session_key=_key(conductor), backend=backend))
    except sc.SessionControlError as exc:
        return exc.code
    return ""


@pytest.mark.parametrize("backend", [*NON_KAS, None])
def test_an_owners_stored_per_creator_cap_refuses_every_create_as_main(
    kas_gateway, tmp_path, monkeypatch, backend
):
    """The owner stored ``session.max_per_creator`` = 20 and the creator holds 20 KAS
    sessions: a claude, a codex and a KAS create are all refused, as on main."""
    from session_control_helpers import _agent_resolves

    from kiro_crew.dashboard import state

    setting = state.MAX_PER_CREATOR_SETTING
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: dotted_key == setting)
    monkeypatch.setattr(state, "max_slots_per_creator", lambda: 20)
    state, conductor = _creator_with_held_slots(tmp_path, 20)
    _agent_resolves(monkeypatch, "default")
    assert _create_code(state, conductor, backend) == "creator_slot_cap_reached"


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_live_slot_lift_does_not_tighten_the_per_creator_count(
    kas_gateway, tmp_path, monkeypatch, backend
):
    """With live slots lifted (the default on a sharing KAS gateway): 60 KAS sessions
    of the creator still do not count against a claude or codex create's per-creator cap."""
    from session_control_helpers import _agent_resolves

    state, conductor = _creator_with_held_slots(tmp_path, 60)
    _agent_resolves(monkeypatch, "default")
    assert _create_code(state, conductor, backend) == ""
