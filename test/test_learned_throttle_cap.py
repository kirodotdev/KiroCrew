"""The learned throttle cap: agent turns wait at a count learned from throttles.

No throttle, no change; a person and a conductor are never held; a per-account
rate throttle lowers the cap, a clean wave raises it, a quiet stretch lifts it; a
retry-after throttle is a wait, a quota error moves nothing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from runtime_fabric_fakes import Clock

from kiro_crew import agent_budget, learned_throttle_cap
from kiro_crew.adaptive.policy import (
    DEFAULT_DECREASE_COOLDOWN_SECS,
    DEFAULT_IDLE_RECOVERY_SECS,
    DEFAULT_INCREASE_CLEAN_SECS,
)
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.fabric_engine_capacity import ANYONE
from kiro_crew.learned_throttle_cap import LearnedCap, throttle_teaches_cap
from kiro_crew.taskq import dependency
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_BOUND_SECS = 10.0


def _budget(clock: Clock, on: bool = True) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: 200,
        read_machine=lambda: 4000,  # a machine of 4,000 slots, whatever this host has
        floor=0,
        clock=clock,
        cap_enabled=lambda: on,
    )


async def _run(budget: AgentBudget, n: int, prefix: str, priority: int) -> None:
    for i in range(n):
        await finished(
            budget.acquire(f"{prefix}-{i}", priority=priority),
            'budget.acquire(f"{prefix}-{i}", priority=priority)',
        )


@pytest.mark.asyncio
async def test_with_no_throttle_admission_is_unchanged():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 150, "w", PRIORITY_BACKGROUND)
    assert budget.learned_cap is None and budget.state()["waiting"] == 0
    assert budget.agent_in_flight == 150


@pytest.mark.asyncio
async def test_a_rate_throttle_caps_agent_turns_and_never_a_person_or_conductor():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 10, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    cap = budget.learned_cap
    assert cap is not None and cap < 10 and not budget.throttle_held()
    worker = asyncio.create_task(budget.acquire("w-new", priority=PRIORITY_BACKGROUND))
    child = asyncio.create_task(budget.acquire("c-new", priority=PRIORITY_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 2)
    await finished(
        budget.acquire("person", priority=PRIORITY_PERSON),
        'budget.acquire("person", priority=PRIORITY_PERSON)',
    )
    await finished(
        budget.acquire("cond", priority=PRIORITY_CONDUCTOR),
        'budget.acquire("cond", priority=PRIORITY_CONDUCTOR)',
    )
    assert budget.agent_in_flight == 10  # the person and the conductor are not counted
    budget.release("person")
    budget.release("cond")
    # Queued, in order, never refused: agent work runs one below the cap, a place
    # kept free for a person; each running agent turn that ends lets one in.
    for i in range(10 - cap + 2):
        budget.release(f"w-{i}")
    await finished(child, "child")
    assert not worker.done()
    budget.release(f"w-{10 - cap + 2}")
    await finished(worker, "worker")


def test_a_throttle_halves_below_the_turns_running_and_waits_for_the_cut():
    """The account limits how fast requests arrive: a turn past it waits inside the
    engine, so the cap halves even below the turns running, and the next cut waits
    until this one took effect (the cooldown passed AND the turns running drained)."""
    cap = LearnedCap()
    cap.note_throttle(others=63, own=True, account="", now=0.0)
    assert cap.cap == 32  # half the 64 running, not the 63 others
    for others, t in ((60, 1.0), (40, 2.0), (9, 3.0)):
        cap.note_throttle(others=others, own=True, account="", now=t)
    assert cap.cap == 32  # one cut per burst, inside the cooldown
    later = DEFAULT_DECREASE_COOLDOWN_SECS + 5
    cap.note_throttle(others=40, own=True, account="", now=later)
    assert cap.cap == 32  # 41 still run: the cut has not taken effect
    cap.note_throttle(others=20, own=True, account="", now=later + 1)
    assert (cap.cap, cap.level) == (16, 16)  # drained to 21 <= 32: halved again
    cap.note_throttle(others=0, own=True, account="", now=later + 2)
    assert cap.cap == 16  # inside the new cooldown


def test_plus_one_climbs_back_to_the_level_only_and_a_quiet_stretch_lifts_it():
    cap = LearnedCap()
    cap.note_throttle(others=5, own=True, account="", now=0.0)
    assert (cap.cap, cap.level) == (3, 3)
    cap.note_person_throttle(agents=3, account="", now=1.0)
    assert (cap.cap, cap.level) == (2, 3)  # a person's throttle leaves the level
    cap.note_pressed(2.0)
    for i in range(2):
        cap.note_ended(DEFAULT_INCREASE_CLEAN_SECS - 1 + i * 0.1)
    assert cap.cap == 2  # inside the clean window
    cap.maybe_increase(DEFAULT_INCREASE_CLEAN_SECS + 2)
    assert cap.cap == 3
    cap.note_pressed(DEFAULT_INCREASE_CLEAN_SECS + 3)
    for i in range(5):
        cap.note_ended(2 * DEFAULT_INCREASE_CLEAN_SECS + 5 + i)
    assert cap.cap == 3  # never past the level on +1
    assert not cap.maybe_lift(DEFAULT_INCREASE_CLEAN_SECS + 4)
    assert cap.maybe_lift(DEFAULT_INCREASE_CLEAN_SECS + 3 + DEFAULT_IDLE_RECOVERY_SECS + 1)
    assert cap.cap is None and cap.level is None


def test_a_quiet_level_is_probed_past_by_agents_one_step_at_a_time():
    """Crew hears only the throttles the engine gave up on, so a quiet stretch is no
    proof of room: every probe is one :data:`PROBE_STEP`, never a growing one."""
    from kiro_crew.learned_throttle_cap import PROBE_SECS, PROBE_STEP

    cap = LearnedCap()
    cap.note_throttle(others=15, own=True, account="", now=0.0)
    assert (cap.cap, cap.level) == (8, 8)
    t = 0.0
    for probe in (1, 2, 3):
        t += PROBE_SECS + 1
        cap.note_pressed(t)
        cap.maybe_increase(t)
        assert (cap.cap, cap.level) == (8 + probe * PROBE_STEP, 8 + probe * PROBE_STEP)
    cap.note_throttle(others=9, own=True, account="", now=t + 1 + DEFAULT_DECREASE_COOLDOWN_SECS)
    assert cap.level == cap.cap == 7


@pytest.mark.asyncio
async def test_a_turn_asleep_before_its_retry_is_off_the_cap_and_waits_on_waking():
    clock = Clock()
    budget = _budget(clock)
    assert budget.learned_cap is None
    await _run(budget, 4, "w", PRIORITY_BACKGROUND)
    async with budget.off_cap("w-0"):
        assert budget.agent_in_flight == 4  # no cap: nothing changes
    budget.note_throttle(key="w-0", per_account=True)
    assert budget.learned_cap == 2  # agent work runs at 1
    slots, keys = budget.in_use, len(budget._held)
    entered = asyncio.Event()
    woke = asyncio.Event()

    async def sleeper():
        async with budget.off_cap("w-0"):
            entered.set()
            await woke.wait()

    task = asyncio.create_task(sleeper())
    await finished(entered.wait(), "entered.wait()")
    assert budget.agent_in_flight == 3 and budget.in_use == slots and len(budget._held) == keys
    late = asyncio.create_task(budget.acquire("w-late", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    woke.set()
    await async_wait_until(
        lambda: len(budget.capacity.throttle(ANYONE).resumers) == 1
    )  # back, waiting for the cap
    for i in (1, 2, 3):
        budget.release(f"w-{i}")
    await finished(task, "task")
    assert not late.done()  # the waking turn went ahead of new work
    budget.release("w-0")
    await finished(late, "late")


def test_another_account_starts_over_and_no_agent_turn_means_no_cap():
    cap = LearnedCap()
    cap.note_throttle(others=0, own=False, account="a", now=0.0)
    assert cap.cap is None  # a person's own throttle with no agent running
    cap.note_throttle(others=7, own=True, account="a", now=1.0)
    assert cap.cap == 4
    cap.note_throttle(others=1, own=True, account="b", now=2.0)
    assert cap.cap == 1  # learned afresh for b, not from a's cap


@pytest.mark.asyncio
async def test_the_setting_off_keeps_todays_hold():
    clock = Clock()
    budget = _budget(clock, on=False)
    await _run(budget, 4, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    assert budget.learned_cap is None and budget.throttle_held()


@pytest.mark.asyncio
async def test_a_retry_after_holds_for_that_long():
    clock = Clock()
    budget = _budget(clock)
    budget.note_throttle(retry_after=5.0)
    assert budget.throttle_held()
    clock.now += 6.0
    assert not budget.throttle_held()


def _signal(kind: str, retry_at: float | None = None):
    return SimpleNamespace(kind=kind, retry_at=retry_at, terminal=False, dependency_scope="s")


def test_only_a_per_account_rate_throttle_teaches_the_cap():
    rate = SimpleNamespace(user_rate_limit=True)
    other = SimpleNamespace(user_rate_limit=False)
    assert throttle_teaches_cap(rate, _signal(dependency.KIND_RATE_LIMITED))
    # A shared-capacity throttle (no per-account tag, or a retry-after): a wait.
    assert not throttle_teaches_cap(other, _signal(dependency.KIND_RATE_LIMITED))
    assert not throttle_teaches_cap(rate, _signal(dependency.KIND_RATE_LIMITED, 1e10))
    assert not throttle_teaches_cap(rate, _signal(dependency.KIND_CONCURRENCY_EXCEEDED))
    assert not throttle_teaches_cap(rate, _signal(dependency.KIND_QUOTA_EXHAUSTED))


def test_a_throttle_the_request_limit_gate_paces_teaches_no_second_cap(monkeypatch):
    """The gate and this cap both learn from Kiro's per-user limit: only one of them may."""
    from kiro_crew.acp import request_limit_gate

    on = True
    request_limit_gate.install(request_limit_gate.RequestLimitGate(enabled=lambda: on))
    monkeypatch.setattr(request_limit_gate, "gate_enabled", lambda: on)
    kiro = SimpleNamespace(user_rate_limit=True, user_rate_limit_gated=True)
    other_harness = SimpleNamespace(user_rate_limit=True, user_rate_limit_gated=False)
    # With no cool-down open the throttle carries no retry-after either.
    signal = _signal(dependency.KIND_RATE_LIMITED)
    assert not throttle_teaches_cap(kiro, signal)
    assert throttle_teaches_cap(other_harness, signal)
    on = False
    assert throttle_teaches_cap(kiro, signal)


def test_the_recovery_path_classifies_each_kind(monkeypatch):
    from kiro_crew.dashboard import chat_recovery_fabric

    budget = AgentBudget(
        read_free=lambda: 64, read_machine=lambda: 0, floor=0, cap_enabled=lambda: True
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(dependency, "shared_retry_at", lambda scope: None)
    budget._grant("w", agent_budget._Held(1, agent=True))
    budget._grant("w2", agent_budget._Held(1, agent=True))
    rate = RuntimeError("429")
    rate.user_rate_limit = True  # type: ignore[attr-defined]

    monkeypatch.setattr(dependency, "classify_exception", lambda e: _signal("rate_limited"))
    chat_recovery_fabric.shared_dependency_delay(rate, 6.0, slot_key="w")
    assert budget.learned_cap == 1 and not budget.throttle_held()

    # A quota exhaustion is terminal: it never reaches the budget.
    budget2 = AgentBudget(
        read_free=lambda: 64,
        read_machine=lambda: 0,
        floor=0,
        cap_enabled=lambda: True,
        clock=Clock(),
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget2)
    quota = SimpleNamespace(kind=dependency.KIND_QUOTA_EXHAUSTED, retry_at=None, terminal=True)
    monkeypatch.setattr(dependency, "classify_exception", lambda e: quota)
    chat_recovery_fabric.shared_dependency_delay(rate, 6.0, slot_key="w")
    assert budget2.learned_cap is None and not budget2.throttle_held()

    # A shared-capacity throttle with a retry-after: a wait, not a cap.
    wall = ManualClock()
    wall.install(monkeypatch, chat_recovery_fabric)
    capacity = _signal("rate_limited", wall.time() + 20)
    monkeypatch.setattr(dependency, "classify_exception", lambda e: capacity)
    chat_recovery_fabric.shared_dependency_delay(RuntimeError("high traffic"), 6.0, slot_key="w")
    assert budget2.learned_cap is None and budget2.throttle_held()


def test_the_cap_covers_the_kiro_harnesses_by_name():
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO

    covered = learned_throttle_cap.ACP_BACKENDS_LEARNED_THROTTLE_CAP
    assert {ACP_BACKEND_KIRO, ACP_BACKEND_KAS} <= covered
    assert ACP_BACKEND_CLAUDE not in covered


@pytest.mark.parametrize(("name", "on"), [("CLAUDE", False), ("KIRO", True), ("KAS", True)])
def test_the_cap_follows_the_harness_the_gateway_runs(name, on, monkeypatch):
    from kiro_crew import acp_backends
    from kiro_crew.config import live

    config = SimpleNamespace(
        agent=SimpleNamespace(acp_backend=getattr(acp_backends, f"ACP_BACKEND_{name}"))
    )
    monkeypatch.setattr(live, "snapshot", lambda: config)
    assert learned_throttle_cap.enabled_now() is on


@pytest.mark.asyncio
async def test_a_place_stays_free_for_a_person_and_a_persons_throttle_makes_more():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 8, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    assert budget.learned_cap == 4
    for i in range(5):
        budget.release(f"w-{i}")
    late = asyncio.create_task(budget.acquire("w-late", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    assert budget.agent_in_flight == 3  # one place below the cap stays free
    await finished(
        budget.acquire("person", priority=PRIORITY_PERSON),
        'budget.acquire("person", priority=PRIORITY_PERSON)',
    )
    budget.note_throttle(key="person", per_account=True)  # inside the cooldown
    assert budget.learned_cap == 2  # one below the agent turns running, at once
    for i in (5, 6):
        budget.release(f"w-{i}")
    assert not late.done()
    budget.release("w-7")
    await finished(late, "late")
    assert budget.agent_in_flight == 1  # the cap of 2 less the free place


def test_resource_status_shows_the_learned_cap():
    from kiro_crew.resource_status import adaptive_summary_lines

    state = {"enabled": True, "learned_throttle_cap": {"cap": 7, "agent_in_flight": 7}}
    assert any(
        "Learned throttle cap: 7 agent turns" in line for line in adaptive_summary_lines(state)
    )
    state["learned_throttle_cap"] = {"cap": None, "agent_in_flight": 0}
    assert any("none (no rate throttle seen)" in line for line in adaptive_summary_lines(state))
    state["learned_throttle_cap"]["last_throttle_age_secs"] = 900.4  # lifted since
    assert any("none (last rate throttle 900s ago)" in ln for ln in adaptive_summary_lines(state))


def _rate_error():
    from kiro_crew.acp.transport_errors import AcpError

    err = AcpError("ThrottlingException: too many requests", transient=True)
    err.throttle = True
    err.user_rate_limit = True
    return err


@pytest.fixture
def taught(monkeypatch):
    calls: list[dict] = []

    def _spy(exc, *, key="", account="", signal=None):
        calls.append({"key": key, "account": account})
        return True

    monkeypatch.setattr(learned_throttle_cap, "teach_from_throttle", _spy)
    return calls


def test_the_shared_call_teaches_only_a_per_account_throttle(monkeypatch):
    budget = AgentBudget(
        read_free=lambda: 64, read_machine=lambda: 0, floor=0, cap_enabled=lambda: True
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    budget._grant("w", agent_budget._Held(1, agent=True))
    budget._grant("w2", agent_budget._Held(1, agent=True))
    rate = SimpleNamespace(user_rate_limit=True)
    sig = _signal(dependency.KIND_RATE_LIMITED)
    assert learned_throttle_cap.teach_from_throttle(rate, key="w", signal=sig)
    assert budget.learned_cap == 1
    assert not learned_throttle_cap.teach_from_throttle(
        SimpleNamespace(user_rate_limit=False), key="w", signal=sig
    )
    off = AgentBudget(
        read_free=lambda: 64, read_machine=lambda: 0, floor=0, cap_enabled=lambda: False
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", off)
    assert not learned_throttle_cap.teach_from_throttle(rate, key="w", signal=sig)


@pytest.mark.asyncio
async def test_a_workflow_or_cron_step_teaches_from_stream_and_collect(taught):
    """``stream_and_collect`` carries workflow steps, cron, background and task turns."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.llm_helpers import stream_and_collect
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def _stream(msg, *a, **kw):
        sent.append(msg)
        if len(sent) == 1:
            raise _rate_error()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider = AsyncMock()
    provider.stream = _stream
    provider.spawn_identity = "acct-a"
    provider.available_models = MagicMock(return_value=[])
    with patch("kiro_crew.llm_helpers.transient_retry_delay", return_value=0.0):
        result = await stream_and_collect(provider, "go", session_key="wf-step-1")
    assert result == "ok"
    assert taught == [{"key": "wf-step-1", "account": "acct-a"}]


@pytest.mark.asyncio
async def test_a_turn_waiting_on_the_cap_after_its_retry_wakes_when_the_cap_lifts():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 3, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    assert budget.learned_cap == 2  # agent work runs at 1
    entered = asyncio.Event()

    async def sleeper():
        async with budget.off_cap("w-0"):
            entered.set()

    task = asyncio.create_task(sleeper())
    await finished(entered.wait(), "entered.wait()")
    await async_wait_until(lambda: len(budget.capacity.throttle(ANYONE).resumers) == 1)
    clock.now += DEFAULT_IDLE_RECOVERY_SECS + 1
    budget.capacity.throttle(ANYONE).learned._pressed_at = (
        clock.now - DEFAULT_IDLE_RECOVERY_SECS - 1
    )
    await finished(
        budget.acquire("other", priority=PRIORITY_BACKGROUND),
        'budget.acquire("other", priority=PRIORITY_BACKGROUND)',
    )
    assert budget.learned_cap is None
    await finished(task, "task")


@pytest.mark.asyncio
async def test_a_throttle_after_output_teaches_the_cap(monkeypatch):
    """Most agent turns meet a throttle after they streamed something; the continue
    arm reports it like the retry arm does."""
    budget = AgentBudget(
        read_free=lambda: 64, read_machine=lambda: 0, floor=0, cap_enabled=lambda: True
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    for key in ("w", "w2", "w3", "w4"):
        budget._grant(key, agent_budget._Held(1, agent=True))

    async def _nothing(*a, **kw):
        return None

    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_persist_partial_reply", _nothing)
    monkeypatch.setattr(chat_runner, "_recover_posttoken_transient", _nothing)
    slot = SimpleNamespace(key="w", _posttoken_retry_used=True, _transient_ladder_paced=False)
    turn = SimpleNamespace(
        _first_turn_history_assembled=False,
        _msg="go",
        _prompt_depth=0,
        session_key="w",
        slot=slot,
        state=None,
        provider=None,
    )
    await chat_runner._on_acp_posttoken_transient(turn, _rate_error())
    assert budget.learned_cap == 2  # half the 4 agent turns running


@pytest.mark.asyncio
async def test_a_chat_throttle_reaches_the_budget_under_its_session_key(monkeypatch, taught):
    """The budget records a chat's claim under its session key (``dashboard:<slot>``),
    so a throttle reported under the bare slot key is never read as a person's."""
    from kiro_crew.dashboard import chat_runner

    async def _nothing(*a, **kw):
        return None

    monkeypatch.setattr(chat_runner, "_persist_partial_reply", _nothing)
    monkeypatch.setattr(chat_runner, "_recover_posttoken_transient", _nothing)
    slot = SimpleNamespace(
        key="chat-1-1", _posttoken_retry_used=True, _transient_ladder_paced=False
    )
    turn = SimpleNamespace(
        _first_turn_history_assembled=False,
        _msg="go",
        _prompt_depth=0,
        session_key="dashboard:chat-1-1",
        slot=slot,
        state=None,
        provider=None,
    )
    await chat_runner._on_acp_posttoken_transient(turn, _rate_error())
    assert [call["key"] for call in taught] == ["dashboard:chat-1-1"]


async def _parked(budget: AgentBudget, clock: Clock) -> asyncio.Task:
    """Four agent turns, a throttle (cap 2, agents run at 1), and ``w-0`` back from its
    retry sleep, parked on the cap. The returned task ends when it is let through."""
    await _run(budget, 4, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    assert budget.learned_cap == 2

    async def sleeper():
        async with budget.off_cap("w-0"):
            pass

    task = asyncio.create_task(sleeper())
    await async_wait_until(lambda: len(budget.capacity.throttle(ANYONE).resumers) == 1)
    return task


@pytest.mark.asyncio
async def test_an_admitted_turn_parked_on_the_cap_does_not_hold_off_the_lift():
    clock = Clock()
    budget = _budget(clock)
    task = await _parked(budget, clock)
    clock.now += DEFAULT_IDLE_RECOVERY_SECS + 1
    budget._wake()  # walks the parked turn: still full, so it waits
    assert len(budget.capacity.throttle(ANYONE).resumers) == 1
    assert budget.capacity.throttle(ANYONE).learned.maybe_lift(clock.now)
    budget._wake()
    await finished(task, "task")


@pytest.mark.asyncio
async def test_a_new_turn_waiting_on_the_cap_still_holds_off_the_lift():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 4, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    late = asyncio.create_task(budget.acquire("w-new", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    clock.now += DEFAULT_IDLE_RECOVERY_SECS + 1
    budget._wake()
    assert not budget.capacity.throttle(ANYONE).learned.maybe_lift(clock.now)
    assert budget.learned_cap == 2 and not late.done()
    late.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(late, "late")


@pytest.mark.asyncio
async def test_the_recheck_lets_a_parked_turn_through_once_the_lift_is_due():
    """Nobody else asks for a place: the line's own recheck lifts the cap on time."""
    clock = Clock()
    budget = _budget(clock)
    task = await _parked(budget, clock)
    loop = asyncio.get_running_loop()
    budget._recheck(loop)  # not due yet: the turn stays parked
    assert len(budget.capacity.throttle(ANYONE).resumers) == 1 and budget.learned_cap == 2
    clock.now += DEFAULT_IDLE_RECOVERY_SECS + 1
    budget._recheck(loop)
    assert budget.learned_cap is None
    await finished(task, "task")
    assert budget._recheck_handle is None


@pytest.mark.asyncio
async def test_the_recheck_runs_only_while_a_turn_is_parked():
    clock = Clock()
    budget = _budget(clock)
    await _run(budget, 4, "w", PRIORITY_BACKGROUND)
    budget.note_throttle(key="w-0", per_account=True)
    assert budget._recheck_handle is None  # a cap with nothing parked arms nothing

    async def sleeper():
        async with budget.off_cap("w-0"):
            pass

    task = asyncio.create_task(sleeper())
    await async_wait_until(lambda: len(budget.capacity.throttle(ANYONE).resumers) == 1)
    handle = budget._recheck_handle
    assert handle is not None
    for i in (1, 2, 3):
        budget.release(f"w-{i}")  # the parked turn's turn comes: it leaves the line
    await finished(task, "task")
    assert handle.cancelled() and budget._recheck_handle is None


def test_a_chat_turns_account_is_read_off_its_session_keys_provider() -> None:
    """Providers are keyed by the effective session key, never the bare slot key."""
    from kiro_crew.dashboard import chat_recovery_fabric

    providers = {"dashboard:chat-1": SimpleNamespace(spawn_identity="acct-a")}
    turn = SimpleNamespace(
        slot=SimpleNamespace(key="chat-1"),
        session_key="dashboard:chat-1",
        state=SimpleNamespace(sessions=SimpleNamespace(get_provider=providers.get)),
    )
    assert chat_recovery_fabric.turn_account(turn) == "acct-a"
