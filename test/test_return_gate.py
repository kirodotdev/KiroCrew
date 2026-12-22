"""A parked agent turn coming back is held at its KAS engine's ``postToolUse`` list.

The engine asks its client for the ``postToolUse`` hooks list after every tool
call and sends no model request until it has the answer. Kiro Crew announces hooks
only on a local KAS engine no person waits on, while the learned throttle cap is on,
answers every list empty, and holds that answer for an agent turn back from a park
while there is no room for it: the learned cap, or with none the start width.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import agent_budget as budget_mod
from kiro_crew.acp import kas_wire
from kiro_crew.acp import runtime_spawn_launch as launch_mod
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    KAS_CLIENT_CAPABILITIES,
    JsonRpcMessage,
)
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.fabric_engine_capacity import ANYONE, ThrottleKey
from kiro_crew.learned_throttle_cap import START_WIDTH_CEILING, LearnedCap, StartWidth
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.testing.wait import async_wait_until, finished

#: The return gate is the runtime fabric's: these run as a gateway started with it on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _budget(clock: _Clock, on: bool = True) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: 4000,
        read_machine=lambda: 4000,  # a machine of 4,000 slots, whatever this host has
        floor=0,
        clock=clock,
        cap_enabled=lambda: on,
    )


async def _hold(budget: AgentBudget, keys: list[str], priority: int = PRIORITY_BACKGROUND) -> None:
    for key in keys:
        await finished(budget.acquire(key, priority=priority), "acquire")


def _park(budget: AgentBudget, clock: _Clock, keys: list[str]) -> None:
    for key in keys:
        budget.note_in_tool(key, True)
    clock.now += 31  # nothing reads the counts: the park is swept by whoever decides


def _come_back(budget: AgentBudget, keys: list[str]) -> list[Any]:
    """Each turn's terminal frame, then its engine's ``postToolUse`` list."""
    out = []
    for key in keys:
        budget.note_in_tool(key, False, restart=True)
        out.append(budget.takes_return(key))
    return out


def _as_held_kind(budget: AgentBudget, keys: list[str]) -> None:
    """*keys* came back once through the hold point with room: a kind it holds, counted."""
    for key in keys:
        held = budget._held.get(key)
        if held is None:  # the fabric off: the budget holds nothing
            continue
        budget._recount(held, retrying=True)
        held.held_kind = True
        budget._recount(held, retrying=False)


async def _width_six(budget: AgentBudget, clock: _Clock, last: str = "r-5") -> list[str]:
    """Three agent turns of a held kind running and six parked, with a start width of 6
    (a clean window that peaked at 3, the window now open just started)."""
    await _hold(budget, ["a-0", "a-1", "a-2"])
    _as_held_kind(budget, ["a-0", "a-1", "a-2"])
    keys = [f"r-{i}" for i in range(5)] + [last]
    await _hold(budget, keys)
    _park(budget, clock, keys)
    width = StartWidth()
    width.note(3, 0.0)
    width.note(3, clock.now)
    budget.capacity.throttle(ANYONE).start_width = width
    assert width.width(3, clock.now) == 6
    return keys


class _NoRoom(StartWidth):
    def width(self, in_flight: int, now: float) -> int | None:
        return 1


# ── The start width ──


def test_the_start_width_is_twice_the_peak_of_a_clean_window():
    width = StartWidth()
    width.note(36, 0.0)
    assert width.width(36, 10.0) is None  # the window has not closed yet
    assert width.width(5, 31.0) == 72


def test_a_window_full_at_the_width_doubles_it_up_to_the_ceiling():
    width = StartWidth()
    width.note(36, 0.0)
    assert width.width(72, 31.0) == 72
    assert width.width(72, 62.0) == 144
    width.note(144, 70.0)
    assert width.width(144, 93.0) == 288
    width.note(288, 100.0)
    assert width.width(288, 124.0) == START_WIDTH_CEILING  # not 576


def test_with_no_throttle_windows_full_at_the_ceiling_keep_it_there():
    width = StartWidth()
    width.note(START_WIDTH_CEILING, 0.0)
    assert width.width(START_WIDTH_CEILING, 31.0) == START_WIDTH_CEILING
    assert width.width(START_WIDTH_CEILING, 62.0) == START_WIDTH_CEILING
    assert width.width(START_WIDTH_CEILING, 93.0) == START_WIDTH_CEILING


def test_a_learned_cap_past_the_start_width_ceiling_is_the_bound():
    clock = _Clock()
    budget = _budget(clock)
    width = StartWidth()
    width.note(START_WIDTH_CEILING, 0.0)
    budget.capacity.throttle(ANYONE).start_width = width
    budget.capacity.throttle(ANYONE).agents = START_WIDTH_CEILING + 10
    budget.capacity.throttle(ANYONE).held_kind_agents = START_WIDTH_CEILING + 10
    assert budget._agents_full()  # no cap: the ceiling holds
    budget.capacity.throttle(ANYONE).learned = LearnedCap()
    budget.capacity.throttle(ANYONE).learned.cap = START_WIDTH_CEILING + 100
    assert not budget._agents_full()  # a learned cap is not bound by the ceiling


def test_a_throttled_window_is_dropped_and_an_idle_one_keeps_the_last_width():
    width = StartWidth()
    width.note(30, 0.0)
    width.note(900, 31.0)
    width.note_throttle(40.0)
    assert width.width(0, 62.0) == 60
    assert width.width(0, 5000.0) == 60


def test_with_no_sample_ever_there_is_no_width():
    assert StartWidth().width(0, 99.0) is None


# ── The hold ──


@pytest.mark.asyncio
async def test_with_no_cap_returns_past_the_start_width_wait_first_in_first_out():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    futures = _come_back(budget, keys)
    assert [f is None for f in futures] == [True, True, True, False, False, False]
    assert budget.agent_in_flight == 6
    budget.release("a-0")
    assert futures[3].done() and not futures[4].done()
    budget.release("a-1")
    assert futures[4].done() and not futures[5].done()
    assert budget.agent_in_flight == 6


@pytest.mark.asyncio
async def test_under_a_learned_cap_a_return_waits_for_room():
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"w-{i}" for i in range(10)]
    await _hold(budget, keys)
    _park(budget, clock, keys[:8])
    budget.note_throttle(key="w-9", per_account=True)
    cap = budget.learned_cap
    assert cap == 1  # the two counted turns, halved
    futures = _come_back(budget, keys[:2])
    assert all(f is not None for f in futures)
    budget.release("w-8")
    budget.release("w-9")
    assert futures[0].done() and not futures[1].done()


@pytest.mark.asyncio
async def test_a_person_s_and_a_conductor_s_turn_are_never_held():
    clock = _Clock()
    budget = _budget(clock)
    await _width_six(budget, clock)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    await _hold(budget, ["c"], priority=PRIORITY_CONDUCTOR)
    for key in ("p", "c"):
        budget.note_in_tool(key, True)
    clock.now += 31
    assert _come_back(budget, ["p", "c"]) == [None, None]


@pytest.mark.asyncio
async def test_a_turn_not_back_from_a_park_is_never_held():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    for key in keys:
        budget.note_in_tool(key, False, restart=True)
    budget.note_in_tool("r-5", False)  # a later report, not the return
    assert budget.takes_return("r-5") is None


@pytest.mark.asyncio
async def test_with_the_cap_switched_off_nothing_is_held():
    clock = _Clock()
    budget = _budget(clock, on=True)
    keys = await _width_six(budget, clock)
    budget._cap_enabled = lambda: False
    budget._cap_on_at = float("-inf")
    assert _come_back(budget, keys) == [None] * 6


@pytest.mark.asyncio
async def test_a_person_s_throttle_pauses_releases_until_that_person_s_retry_ran():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    futures = _come_back(budget, keys)
    budget.note_throttle(key="p", per_account=True)
    for key in ("a-0", "a-1", "a-2"):
        budget.release(key)
    assert not futures[3].done()  # paused
    budget.release("p")  # the turn ends for its re-queue: the retry has not run
    assert not futures[3].done()
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    budget.release("p")  # the retry ran
    assert futures[3].done()


@pytest.mark.asyncio
async def test_a_person_s_pause_ends_at_its_upper_time():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    futures = _come_back(budget, keys)
    budget.note_throttle(key="p", per_account=True)
    clock.now += budget_mod.PERSON_PAUSE_SECS
    for key in ("a-0", "a-1", "a-2"):
        budget.release(key)
    assert futures[3].done()


@pytest.mark.asyncio
async def test_a_stuck_line_lets_its_front_hold_go_and_it_counts_again():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    futures = _come_back(budget, keys)
    budget.capacity.throttle(ANYONE).start_width = _NoRoom()
    before = budget.agent_in_flight
    clock.now += budget_mod.RETURN_HOLD_MAX_SECS
    budget._wake()  # r-5's timer fires: the line counts as stuck
    assert futures[3].done() and not futures[4].done() and not futures[5].done()
    assert budget.agent_in_flight == before + 1
    assert budget.agent_in_flight == sum(1 for h in budget._held.values() if h.counts)


@pytest.mark.asyncio
async def test_a_line_with_no_room_lets_exactly_one_hold_go_per_bound():
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"h{i:03d}" for i in range(500)]
    await _hold(budget, ["a"] + keys)
    _as_held_kind(budget, ["a"])
    _park(budget, clock, keys)
    budget.capacity.throttle(ANYONE).start_width = _NoRoom()
    futures = _come_back(budget, keys)
    assert all(f is not None for f in futures)
    for k in range(1, 6):
        clock.now += budget_mod.RETURN_HOLD_MAX_SECS - 1
        budget._wake()
        assert sum(f.done() for f in futures) == k - 1  # not yet one bound
        clock.now += 1
        for _ in range(500):  # every hold's timer fires in the same loop step
            budget._wake()
        assert [f.done() for f in futures[: k + 1]] == [True] * k + [False]
        assert sum(f.done() for f in futures) == k
        assert budget.agent_in_flight == sum(1 for h in budget._held.values() if h.counts)


@pytest.mark.asyncio
async def test_a_hold_that_waits_again_waits_only_until_the_line_counts_as_stuck(monkeypatch):
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    futures = _come_back(budget, keys)
    clock.now += 400
    waits: list[float] = []

    async def _wait(aw, timeout):
        aw.cancel()
        waits.append(timeout)
        clock.now += timeout
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", _wait)
    monkeypatch.setattr(
        budget_mod, "RETURN_HOLD_MAX_SECS", 1000.0
    )  # flake-ok: virtual clock, no real wait
    budget.capacity.throttle(ANYONE).start_width = _NoRoom()
    await finished(budget.await_return("r-3", futures[3]), "await_return")
    assert waits == [600.0] and futures[3].done()  # the front, let go by _wake at 1000 s


@pytest.mark.asyncio
async def test_the_turn_ending_drops_its_hold_at_once():
    """An engine that exits ends the turn, and the turn's release ends the hold."""
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    futures = _come_back(budget, keys)
    budget.release("r-5")
    assert futures[5].done()
    assert all(key != "r-5" for key, _ in budget.capacity.throttle(ANYONE).resumers)


# ── The wire ──


class _Runtime:
    def __init__(self) -> None:
        self.responses: list[tuple[Any, dict]] = []
        self.notifications: list[str] = []
        self.acp_backend = ACP_BACKEND_KAS

    async def send_response(self, request_id: Any, result: dict) -> None:
        self.responses.append((request_id, result))

    async def send_notification(self, method: str, params: dict) -> None:
        self.notifications.append(method)


def _list(trigger: str, request_id: int = 5) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=request_id, method="_kiro/hooks/list", params={"trigger": trigger, "sessionId": "x"}
    )


@pytest.fixture
def held_budget(monkeypatch):
    clock = _Clock()
    budget = _budget(clock)
    monkeypatch.setattr(budget_mod, "AGENT_BUDGET", budget)
    return budget, clock


async def _returned_handle(
    held_budget, key: str = "r-5", agent: str = MATE_WORKER_AGENT
) -> AcpSessionHandle:
    """*key*'s turn back from a park with the line full, on a handle running *agent*;
    its ``postToolUse`` list is answered (or held) before this returns."""
    budget, clock = held_budget
    keys = await _width_six(budget, clock, last=key)
    _come_back(budget, keys[:5])
    budget.note_in_tool(key, False, restart=True)
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = key
    handle.kas_projected_agent = agent
    handle._stale_eligible = True  # as main's last frame of the call leaves it
    await handle._answer_kas_hooks_request(_list("postToolUse"))
    return handle


async def _held_handle(held_budget, key: str = "r-5") -> AcpSessionHandle:
    budget, clock = held_budget
    keys = await _width_six(budget, clock)
    _come_back(budget, keys[:5])
    budget.note_in_tool(key, False, restart=True)
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = key
    handle.kas_projected_agent = MATE_WORKER_AGENT
    handle._stale_eligible = True  # as main's last frame of the call leaves it
    await handle._answer_kas_hooks_request(_list("postToolUse"))
    assert handle._hook_tasks and handle._runtime.responses == []
    return handle


@pytest.mark.asyncio
async def test_a_held_list_is_answered_once_the_turn_has_room(held_budget):
    budget, _clock = held_budget
    handle = await _held_handle(held_budget)
    released_at = time.monotonic()
    budget.release("a-0")
    budget.release("a-1")
    budget.release("a-2")
    await async_wait_until(lambda: handle._runtime.responses == [(5, {"hooks": []})])
    # Armed as main arms them at a call's last frame, idle counted from the release.
    assert handle._stale_eligible and handle._no_tool_in_flight()
    assert handle._keepalive_ts >= released_at


@pytest.mark.asyncio
async def test_while_a_list_is_held_the_stale_probe_stays_off(held_budget):
    handle = await _held_handle(held_budget)
    assert handle._stale_eligible is False
    assert handle._no_tool_in_flight() is False  # a frame in the hold cannot re-arm it


@pytest.mark.asyncio
async def test_stop_answers_a_held_list_at_once(held_budget):
    budget, _clock = held_budget
    handle = await _held_handle(held_budget)
    before = budget.agent_in_flight
    await handle.cancel()
    await async_wait_until(lambda: handle._runtime.responses == [(5, {"hooks": []})])
    assert budget.agent_in_flight == before + 1


@pytest.mark.asyncio
async def test_a_session_close_answers_a_held_list_at_once(held_budget):
    """``destroy`` and both shutdown paths end hook work through ``_cancel_hook_tasks``
    (pinned in ``test_acp_session_provider`` and ``test_session_provider_shared``)."""
    handle = await _held_handle(held_budget)
    handle._cancel_hook_tasks()
    await async_wait_until(lambda: handle._runtime.responses == [(5, {"hooks": []})])
    assert not handle._hook_tasks


@pytest.mark.asyncio
async def test_a_held_list_answer_to_a_gone_engine_raises_nothing(held_budget):
    budget, _clock = held_budget
    handle = await _held_handle(held_budget)

    async def _gone(*_a):
        raise ConnectionResetError

    handle._runtime.send_response = _gone
    budget.release("r-5")
    await finished(asyncio.gather(*handle._hook_tasks), "the held list's task")


# ── The handshake ──


def _host(**over: Any) -> Any:
    fields: dict[str, Any] = dict(acp_backend=ACP_BACKEND_KAS, _background_qos=True)
    fields.update(over)
    return SimpleNamespace(**fields)


@pytest.fixture
def cap_on(monkeypatch):
    state = {"on": True}
    monkeypatch.setattr("kiro_crew.learned_throttle_cap.enabled_now", lambda: state["on"])
    return state


def test_an_engine_no_person_waits_on_announces_hooks_and_execute_stays_refused(cap_on):
    caps = launch_mod._with_return_gate(_host(), KAS_CLIENT_CAPABILITIES)
    assert caps["_meta"]["kiro"]["hooks"] == {"enabled": True}
    assert "hooks" not in KAS_CLIENT_CAPABILITIES["_meta"]["kiro"]
    assert kas_wire.hooks_announced() is False
    execute = JsonRpcMessage(id=1, method=kas_wire.METHOD_HOOKS_EXECUTE, params={})
    handle = SimpleNamespace(_runtime=SimpleNamespace(acp_backend=ACP_BACKEND_KAS))
    assert AcpSessionHandle._is_kas_hooks_request(handle, execute) is False


@pytest.mark.parametrize(
    "over",
    [
        {"_background_qos": False},  # a person's engine: no round trip for their tools
        {"acp_backend": ACP_BACKEND_KIRO},
    ],
)
def test_any_other_engine_gets_main_s_handshake(cap_on, over):
    from kiro_crew import cpu_lane
    from kiro_crew.start_priority import StartPriority

    previous = cpu_lane.PRIORITY.get()
    cpu_lane.PRIORITY.set(StartPriority.FOREGROUND)  # a person's start
    try:
        caps = launch_mod._with_return_gate(_host(**over), KAS_CLIENT_CAPABILITIES)
    finally:
        cpu_lane.PRIORITY.set(previous)
    assert caps is KAS_CLIENT_CAPABILITIES


def test_with_the_cap_off_the_handshake_is_main_s(cap_on):
    cap_on["on"] = False
    assert launch_mod._with_return_gate(_host(), KAS_CLIENT_CAPABILITIES) is (
        KAS_CLIENT_CAPABILITIES
    )


# ── Counts nobody read, races, the second gate, off_cap ──


@pytest.mark.asyncio
async def test_the_width_samples_a_count_with_its_parks_swept():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, ["a-0", "a-1", "a-2"] + [f"r-{i}" for i in range(6)])
    _park(budget, clock, [f"r-{i}" for i in range(6)])
    await _hold(budget, ["x"])  # a new window opens at this grant
    assert (
        budget._width_of(budget.capacity.throttle(ANYONE))._peak == 4
    )  # 3 running and x, not the 6 parked


@pytest.mark.asyncio
async def test_a_cancelled_hold_popped_by_another_release_counts_again():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    futures = _come_back(budget, keys)
    futures[5].cancel()  # a Stop, a close or the bound, before its own task runs
    for key in ("a-0", "a-1", "a-2"):
        budget.release(key)  # the same loop step: the line pops it
    held = budget._held["r-5"]
    assert held.counts and not held.retrying
    assert budget.agent_in_flight == sum(1 for h in budget._held.values() if h.counts)


@pytest.mark.asyncio
async def test_a_turn_that_is_no_agent_turn_is_never_held_even_marked_returned():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    assert _come_back(budget, keys)[-1] is not None  # the line is full
    budget._held["p"].returned = True
    assert budget.takes_return("p") is None


def test_the_width_keeps_the_last_sixty_windows():
    width = StartWidth()
    width.note(100, 0.0)
    for i in range(1, 61):
        width.note(5, 31.0 * i)
    assert width.width(5, 31.0 * 60) == 200  # the 100 window is the sixtieth back
    assert width.width(5, 31.0 * 61) == 10  # one more and it is gone


@pytest.mark.asyncio
async def test_a_person_s_pause_does_not_hold_an_off_cap_waiter():
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"w{i}" for i in range(6)]
    await _hold(budget, keys)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    budget.note_throttle(key="w0", per_account=True)
    for key in keys[:5]:
        budget.release(key)
    released: list[bool] = []

    async def _sleeper() -> None:
        async with budget.off_cap("w5"):
            budget.note_throttle(key="p", per_account=True)
        released.append(True)

    await finished(_sleeper(), "off_cap")
    assert released == [True]


# ── Which turns are ever held ──


def _held(handle: AcpSessionHandle) -> bool:
    return bool(handle._hook_tasks) and handle._runtime.responses == []


@pytest.mark.asyncio
async def test_a_bot_worker_is_held(held_budget):
    assert _held(await _returned_handle(held_budget, agent=MATE_WORKER_AGENT))


@pytest.mark.asyncio
async def test_a_sub_agent_key_is_held(held_budget):
    assert _held(await _returned_handle(held_budget, key="subagent:r-5", agent=""))


@pytest.mark.asyncio
async def test_a_work_item_bound_worker_is_held(held_budget, monkeypatch, tmp_path):
    bound = tmp_path / "binding.json"
    bound.write_text("{}")
    monkeypatch.setattr("kiro_crew.work_ledger.binding_path", lambda _key: bound)
    assert _held(await _returned_handle(held_budget, agent="kirocrew-worker"))


@pytest.mark.parametrize(
    "agent",
    [
        "kirocrew",  # a person's own chat woken by cron, on an engine that announced hooks
        MATE_CONDUCTOR_AGENT,  # a Bot's own chat with its person
        "",  # no batch registered and no binding
    ],
)
@pytest.mark.asyncio
async def test_any_other_returned_turn_is_answered_at_once(held_budget, agent):
    budget, _clock = held_budget
    handle = await _returned_handle(held_budget, agent=agent)
    assert handle._runtime.responses == [(5, {"hooks": []})] and not handle._hook_tasks
    held = budget._held["r-5"]
    assert (
        held.counts
        and not held.retrying
        and all(k != "r-5" for k, _ in budget.capacity.throttle(ANYONE).resumers)
    )


@pytest.mark.asyncio
async def test_a_binding_stat_that_raises_is_answered_at_once(held_budget, monkeypatch):
    def _raise(_key):
        raise OSError("unreadable store")

    monkeypatch.setattr("kiro_crew.work_ledger.binding_path", _raise)
    handle = await _returned_handle(held_budget, agent="kirocrew-worker")
    assert handle._runtime.responses == [(5, {"hooks": []})]


@pytest.mark.asyncio
async def test_a_turn_a_person_typed_in_a_bot_worker_session_is_not_held(held_budget):
    budget, clock = held_budget
    await _width_six(budget, clock)
    await _hold(budget, ["typed"], priority=PRIORITY_PERSON)
    budget._held["typed"].returned = True
    assert budget.takes_return("typed") is None  # a person's turn is no agent turn


def test_the_projection_writer_records_the_bot_worker_agent_it_registered():
    """Create (runtime_session_create.py:1305) and load (runtime_session_load.py:830)
    both record through this one writer (acp/harness/kas.py:976)."""
    from kiro_crew.acp.harness.kas import KasHarness

    harness = KasHarness.__new__(KasHarness)
    handle = SimpleNamespace(_bound_cwd="/tmp")
    harness.record_session_projection(handle, [{"name": MATE_WORKER_AGENT}], MATE_WORKER_AGENT)
    assert handle.kas_projected_agent == MATE_WORKER_AGENT
    harness.record_session_projection(handle, [], MATE_WORKER_AGENT)
    assert handle.kas_projected_agent == ""  # no batch: not held by this signal


@pytest.mark.parametrize(
    "turn, stats",
    [
        ("person", 0),  # a person's chat turn: no agent turn
        ("conductor", 0),  # a conductor's turn: no agent turn
        ("not_parked", 0),  # an agent turn whose call never parked
        ("retrying", 0),  # an agent turn asleep before its own retry
        ("parked_no_room", 1),  # back from a park, the width full
        ("parked_room", 1),  # back from a park, room for everyone
    ],
)
@pytest.mark.asyncio
async def test_the_binding_stat_runs_only_for_a_turn_the_budget_could_take(
    held_budget, monkeypatch, tmp_path, turn, stats
):
    calls: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.work_ledger.binding_path", lambda key: calls.append(key) or tmp_path / "none"
    )
    budget, clock = held_budget
    keys = await _width_six(budget, clock)
    _come_back(budget, keys[:5])
    key = "r-5"
    if turn in ("person", "conductor", "not_parked"):
        key = f"t-{turn}"
        priority = {"person": PRIORITY_PERSON, "conductor": PRIORITY_CONDUCTOR}
        await _hold(budget, [key], priority=priority.get(turn, PRIORITY_BACKGROUND))
    if turn == "parked_room":
        budget.capacity.throttle(ANYONE).start_width = None
    budget.note_in_tool(key, False, restart=True)
    if turn in ("person", "conductor"):
        budget._held[key].returned = True  # even marked back from a park
    if turn == "retrying":
        budget._recount(budget._held[key], retrying=True)
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = key
    handle.kas_projected_agent = ""  # neither a busy key nor a Bot worker: the stat decides
    await handle._answer_kas_hooks_request(_list("postToolUse"))
    assert len(calls) == stats


@pytest.mark.parametrize("agent, joins", [("", False), (MATE_WORKER_AGENT, True)])
@pytest.mark.asyncio
async def test_only_a_held_kind_reaches_the_budget_and_counts_for_the_width(
    held_budget, monkeypatch, agent, joins
):
    budget, clock = held_budget
    await _width_six(budget, clock)
    budget.capacity.throttle(ANYONE).start_width = (
        None  # a fresh width with no window yet: room for everyone
    )
    taken: list[str] = []
    takes = budget.takes_return
    monkeypatch.setattr(budget, "takes_return", lambda key: taken.append(key) or takes(key))
    before = budget.capacity.throttle(ANYONE).held_kind_agents
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = "r-5"
    handle.kas_projected_agent = agent
    budget.note_in_tool("r-5", False, restart=True)
    await handle._answer_kas_hooks_request(_list("postToolUse"))
    assert handle._runtime.responses == [(5, {"hooks": []})]  # room: answered at once
    assert taken == (["r-5"] if joins else [])
    assert (
        budget.capacity.throttle(ANYONE).held_kind_agents == before + joins
    )  # r-5 was counted, not parked


@pytest.mark.asyncio
async def test_a_full_line_that_is_not_stuck_ends_the_walk_at_its_front(monkeypatch):
    clock = _Clock()
    budget = AgentBudget(
        read_free=lambda: 100000,
        read_machine=lambda: 100000,
        floor=0,
        clock=clock,
        cap_enabled=lambda: True,
    )
    keys = [f"h{i:04d}" for i in range(1000)]
    await _hold(budget, ["a"] + keys)
    _as_held_kind(budget, ["a"])
    _park(budget, clock, keys)
    budget.capacity.throttle(ANYONE).start_width = _NoRoom()
    futures = _come_back(budget, keys)
    calls = [0]
    full = budget._agents_full

    def _counted(who: ThrottleKey) -> bool:
        calls[0] += 1
        return full(who)

    monkeypatch.setattr(budget, "_agents_full", _counted)
    budget._wake()
    assert calls[0] == 1  # the front is full and the line not stuck: the walk ends there
    clock.now += budget_mod.RETURN_HOLD_MAX_SECS
    calls[0] = 0
    for _ in range(1000):  # every hold's timer is due in the same instant
        budget._wake()
    assert sum(f.done() for f in futures) == 1
    assert calls[0] <= 1001  # the release, then one stop per call: no walk of the line


@pytest.mark.asyncio
async def test_an_old_off_cap_waiter_does_not_make_a_new_return_hold_look_stuck():
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"w{i}" for i in range(6)]
    await _hold(budget, keys)
    budget.note_throttle(key="w0", per_account=True)  # a cap of 3: agent work runs 2
    sleeper = asyncio.ensure_future(_sleep_in_off_cap(budget, "w5"))
    await async_wait_until(
        lambda: any(k == "w5" for k, _ in budget.capacity.throttle(ANYONE).resumers)
    )
    clock.now += 700
    budget.note_in_tool("w4", True)
    clock.now += 31
    budget.note_in_tool("w4", False, restart=True)
    future = budget.takes_return("w4")
    assert future is not None and not future.done()
    budget._wake()
    assert not future.done()  # held: the count started when it joined, not 700 s ago
    sleeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await finished(sleeper, "the cancelled off_cap waiter")


async def _sleep_in_off_cap(budget: AgentBudget, key: str) -> None:
    async with budget.off_cap(key):
        pass


@pytest.mark.asyncio
async def test_a_binding_written_in_the_data_home_is_read_by_the_real_functions(held_budget):
    from kiro_crew import session_ledger, work_ledger

    path = work_ledger.binding_path(session_ledger.ledger_key("r-5"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    try:
        assert _held(await _returned_handle(held_budget, agent="kirocrew-worker"))
    finally:
        path.unlink()


def test_a_wrong_name_in_the_binding_read_is_not_read_as_unbound(monkeypatch):
    from kiro_crew import turn_class

    def _broken(_key):
        raise AttributeError("renamed")

    monkeypatch.setattr("kiro_crew.work_ledger.binding_path", _broken)
    with pytest.raises(AttributeError):
        turn_class.holds_binding("r-5")


@pytest.mark.parametrize(
    "binding, held",
    [("bound", True), ("unbound", False), ("unreadable", False), ("refused", False)],
)
@pytest.mark.asyncio
async def test_the_binding_stat_of_a_returned_turn_runs_off_the_loop(
    held_budget, monkeypatch, tmp_path, binding, held
):
    """The ``postToolUse`` list's binding stat runs in a worker thread, never on the loop,
    and the hold it decides is the one the stat on the loop decided."""
    from kiro_crew import work_ledger

    loop_thread, threads = threading.get_ident(), []
    (tmp_path / "bound").write_text("{}")

    def _path(_key):
        threads.append(threading.get_ident())
        if binding == "unreadable":
            raise OSError("store unreadable")
        if binding == "refused":
            raise work_ledger.WorkLedgerError("refused key", code="invalid_value")
        return tmp_path / binding

    monkeypatch.setattr("kiro_crew.work_ledger.binding_path", _path)
    assert _held(await _returned_handle(held_budget, agent="kirocrew-worker")) is held
    assert threads and loop_thread not in threads


@pytest.mark.asyncio
async def test_the_line_s_width_check_samples_a_count_with_its_parks_swept():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, ["a-0", "a-1", "a-2"] + [f"r-{i}" for i in range(6)])
    _park(budget, clock, [f"r-{i}" for i in range(6)])
    budget._agents_full()  # a new window opens at this read
    assert (
        budget._width_of(budget.capacity.throttle(ANYONE))._peak == 3
    )  # the 6 parked are not in flight


@pytest.mark.asyncio
async def test_a_stuck_line_lets_its_front_hold_go_even_in_a_person_s_pause():
    clock = _Clock()
    budget = _budget(clock)
    keys = await _width_six(budget, clock)
    await _hold(budget, ["p"], priority=PRIORITY_PERSON)
    futures = _come_back(budget, keys)
    budget.capacity.throttle(ANYONE).start_width = _NoRoom()
    clock.now += budget_mod.RETURN_HOLD_MAX_SECS
    budget.note_throttle(key="p", per_account=True)  # a person's pause, renewed now
    budget._wake()
    assert futures[3].done() and not futures[4].done()  # one per bound, pause or not
