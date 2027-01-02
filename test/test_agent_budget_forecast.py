"""The agent budget's forecast for a wave (``AgentBudget.forecast``).

A start tool sends ``forecast_n`` (the wave size) on a wave's first request only;
``POST /api/spawn`` and ``POST /api/work-ledger/dispatch`` add the forecast to a
reply only when it was asked for (``budget_report.forecast_reply``), and the tool
prints it once per wave, worded as a forecast and not a grant.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import agent_budget, budget_report, mcp_core
from kiro_crew.agent_budget import AgentBudget
from kiro_crew.fabric_engine_capacity import ANYONE
from kiro_crew.mcp_core import _call_tool_deferrable
from kiro_crew.mcp_shared import drive_deferred

#: Each case plants the budget's free-memory reading (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("budget_reads_planted_memory")


@pytest.fixture(autouse=True)
def _budget_on(_floor_monkeypatch):
    _floor_monkeypatch.setattr(agent_budget.AgentBudget, "enabled", property(lambda self: True))


async def _budget(free: int = 100) -> AgentBudget:
    """A budget read once (100 free slots: a lean room of 422) that knows its engine shares."""
    budget = AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: 0,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    budget.limit()
    await budget.acquire("lean-probe", lean=True)
    budget.release("lean-probe")
    return budget


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "asked,fit,wait",
    [(10, 10, 0), (456, 456, 0), (1000, 456, 544)],
    ids=["below", "at", "above"],
)
async def test_the_forecast_fits_up_to_the_lean_room(asked, fit, wait):
    budget = await _budget()
    forecast = budget.forecast(asked, now=budget._limit_at + 12.0)
    assert forecast == {
        "asked": asked,
        "room": 456,  # 422 lean under the lean line, then 34 whole slots up to the limit
        "fit": fit,
        "wait": wait,
        "read_age_s": 12.0,
        "lean_priced": True,
        "held_by": None if wait == 0 else "width",
    }


@pytest.mark.asyncio
async def test_no_room_means_every_start_waits():
    budget = await _budget()
    for n in range(100):  # the whole limit
        budget.take_now(f"chat-{n}")
    forecast = budget.forecast(5)
    assert forecast is not None
    assert (forecast["room"], forecast["fit"], forecast["wait"]) == (0, 0, 5)


@pytest.mark.asyncio
async def test_nothing_is_forecast_without_a_reading_or_a_wave():
    unread = AgentBudget(read_free=lambda: 100, read_machine=lambda: 0)
    assert unread.forecast(5) is None
    budget = await _budget()
    assert budget.forecast(0) is None


def test_the_line_is_a_forecast_and_not_a_grant():
    forecast = {
        "asked": 1000,
        "room": 597,
        "fit": 597,
        "wait": 403,
        "read_age_s": 12.2,
        "lean_priced": True,
    }
    assert budget_report.forecast_line(forecast) == (
        "Forecast, not a grant (reading 12 s old): the agent budget has room for about 597 more "
        "lean starts now; about 403 will wait and run in turn; do not start them again "
        "(one that cannot start reports it); heavier starts fit fewer; the sub-agent count limit and start pacing are separate and may queue some "
        "starts."
    )
    fits = dict(forecast, asked=40, wait=0)
    assert budget_report.forecast_line(fits) == (
        "Forecast, not a grant (reading 12 s old): the agent budget has room for about 597 more "
        "lean starts now; heavier starts fit fewer; the sub-agent count limit and start pacing "
        "are separate and may queue some starts."
    )
    # Where a lean claim weighs a whole slot, the room is not called lean starts.
    whole = dict(fits, lean_priced=False)
    assert "597 more starts now" in budget_report.forecast_line(whole)
    for line in (budget_report.forecast_line(f) for f in (forecast, fits, whole)):
        assert "should start" not in line
    assert budget_report.forecast_line(None) == ""
    assert budget_report.forecast_line({"asked": 3}) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"forecast_n": True}, {"forecast_n": 0}, {"forecast_n": "5"}])
async def test_a_reply_not_asked_for_a_forecast_carries_none(monkeypatch, body):
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", await _budget())
    assert budget_report.forecast_reply(body) == {}


@pytest.mark.asyncio
async def test_an_asked_reply_carries_the_forecast_and_a_batch_its_own_size(monkeypatch):
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", await _budget())
    assert budget_report.forecast_reply({"forecast_n": 5})["forecast"]["asked"] == 5
    # A batch dispatch forecasts the items it created, not the size it was sent.
    assert budget_report.forecast_reply({"forecast_n": 9}, 7)["forecast"]["asked"] == 7


def _route(bodies: list[dict[str, Any]]):
    """``POST /api/spawn`` as the gateway answers it: a forecast only when asked."""

    def _post(path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if path != "/api/spawn":
            return {}
        bodies.append(dict(body))
        return {"id": f"a{len(bodies)}", **budget_report.forecast_reply(body)}

    return _post


_LINE = (
    "Forecast, not a grant (reading 0 s old): the agent budget has room for about 456 more "
    "lean starts now; heavier starts fit fewer; the sub-agent count limit and start pacing are "
    "separate and may queue some starts."
)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the forecast is the fabric's
async def test_spawn_run_asks_on_its_first_request_and_prints_once(monkeypatch):
    budget = await _budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(budget, "report", _fixed_age(budget))
    bodies: list[dict[str, Any]] = []
    with (
        patch.object(mcp_core, "_post", side_effect=_route(bodies)),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        out = mcp_core._call_tool("spawn_run", {"tasks": ["a", "b", "c"]})
    assert [b.get("forecast_n") for b in bodies] == [3, None, None]
    assert out.count("Forecast, not a grant") == 1
    assert _LINE in out


@pytest.mark.asyncio
async def test_a_wave_of_one_asks_for_no_forecast(monkeypatch):
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", await _budget())
    bodies: list[dict[str, Any]] = []
    with (
        patch.object(mcp_core, "_post", side_effect=_route(bodies)),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        out = mcp_core._call_tool("spawn_run", {"tasks": ["a"]})
    assert "forecast_n" not in bodies[0]
    assert "Forecast" not in out


def _fixed_age(budget: AgentBudget):
    """``report`` with its reading exactly as old as now, so the age prints 0 s."""
    real = budget.report

    def report(now: float | None = None) -> dict[str, Any]:
        return real(now=budget._limit_at)

    return report


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the forecast is the fabric's
async def test_spawn_sub_agents_asks_once_and_its_reply_carries_one_forecast(monkeypatch):
    budget = await _budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(budget, "report", _fixed_age(budget))
    bodies: list[dict[str, Any]] = []
    with (
        patch("kiro_crew.mcp_core._post", side_effect=_route(bodies)),
        patch("kiro_crew.mcp_core._get", return_value={"done": False, "agent": "slow"}),
        patch("kiro_crew.mcp_core.time") as clock,
        patch("kiro_crew.mcp_core.sel"),
        patch.dict("os.environ", {"KIROCREW_SESSION_KEY": "s"}),
    ):
        clock.sleep = lambda _: None
        clock.monotonic.return_value = 0
        agents = [{"prompt": "one"}, {"prompt": "two"}, {"prompt": "three"}]
        deferred = _call_tool_deferrable("spawn_sub_agents", {"agents": agents})
        for _member in agents:
            assert deferred.step() is None
        clock.monotonic.return_value = 999999
        result = drive_deferred(deferred, clock=clock)
    assert [b.get("forecast_n") for b in bodies] == [3, None, None]
    blocks = [json.loads(block) for block in result.split("\n\n") if block.startswith("{")]
    forecasts = [b for b in blocks if b.get("status") == "budget_forecast"]
    assert forecasts == [{"status": "budget_forecast", "note": _LINE}]


def test_a_batch_dispatch_always_asks_for_its_own_forecast():
    from kiro_crew.dispatch_batch_tool_fabric import run_work_dispatch_batch

    sent: list[dict[str, Any]] = []
    forecast = {"asked": 4, "room": 2, "fit": 2, "wait": 2, "read_age_s": 3.0}

    def post(_path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sent.append(body)
        return {"created": 4, "batch_id": "b_1", "starting": 4, "forecast": forecast}

    ctx = MagicMock()
    ctx.client.post.side_effect = post
    out = run_work_dispatch_batch({"title": "t", "items": [{}, {}, {}, {}]}, ctx)
    assert sent[0]["forecast_n"] == 4
    assert out.count("Forecast, not a grant") == 1
    assert (
        "about 2 will wait and run in turn; do not start them again (one that cannot start reports it); heavier"
        in out
    )
    run_work_dispatch_batch({"retry_unbound": True}, ctx)
    assert "forecast_n" not in sent[1]


async def _generated_state(seed: int) -> tuple[AgentBudget, list[Any]]:
    """One budget state built through the real grant path, from *seed* alone."""
    import asyncio
    import random

    rng = random.Random(seed)
    clock = [1000.0]
    shares, cap_on = rng.random() < 0.7, rng.random() < 0.7
    free = agent_budget.NOT_READ if rng.random() < 0.15 else rng.randint(0, 80)
    machine = 0 if rng.random() < 0.5 else rng.randint(4, 120)
    budget = AgentBudget(
        read_free=lambda: free,
        read_machine=lambda: machine,
        memory_lifted=lambda: False,
        engine_shares=lambda: shares,
        cap_enabled=lambda: cap_on,
        # Moved only by the generator, and never 60 s: no cap lifts on time alone.
        clock=lambda: clock[0],
    )
    budget.limit()
    budget._read_shares()  # what the first lean claim learns
    for i in range(rng.randint(0, 60)):
        budget.take_now(f"chat-{i}")
    cap_set = rng.random() < 0.5
    tasks = []
    for i in range(rng.choice([0, rng.randint(0, 8), rng.randint(0, 40)])):
        lean = rng.random() < 0.7
        tasks.append(asyncio.create_task(budget.acquire(f"agent-{i}", lean=lean)))
        await _settled()
    if cap_set:  # a learned cap near the agent turns running, so it may be full
        learned = budget._learn(budget.capacity.throttle(ANYONE))
        learned.cap, learned._throttle_at = rng.randint(1, budget.agent_in_flight + 3), 1000.0
        if cap_on and rng.random() < 0.5:  # the checker's G1: a start the full cap holds
            learned.cap = budget.agent_in_flight + 1
            tasks.append(asyncio.create_task(budget.acquire("agent-held", lean=True)))
            await _settled()
        if cap_on and rng.random() < 0.2:  # a turn back from its retry sleep, as a resumer
            budget.capacity.throttle(ANYONE).resumers.append(
                ("agent:resumer", asyncio.get_running_loop().create_future())
            )
    if rng.random() < 0.2:
        budget.note_throttle(retry_after=60)
    # Turns parked in a tool call (tracked while the cap is on): some noted 10 s before
    # the rest, then the clock moves, so some are past PARK_SECS and some are not.
    granted = [k for k, held in budget._held.items() if held.agent]
    for step in (0.0, 10.0):
        clock[0] += step
        for key in granted:
            if rng.random() < 0.5:
                budget.note_in_tool(key, True)
    clock[0] += rng.choice([0.0, 10.0, 21.0, 31.0, 45.0])
    return budget, tasks


async def _settled() -> None:
    import asyncio

    for _ in range(3):
        await asyncio.sleep(0)


async def _granted_at_once(budget: AgentBudget, n: int, tasks: list[Any]) -> int:
    """How many of *n* new lean claims the real acquire grants at once on *budget*."""
    import asyncio

    granted = 0
    for i in range(n):
        claim = asyncio.create_task(budget.acquire(f"new-{i}", lean=True))
        tasks.append(claim)
        await _settled()
        granted += claim.done() and not claim.cancelled()
    return granted


async def _drop_all(budget: AgentBudget, tasks: list[Any]) -> None:
    import asyncio

    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    budget._reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(400))
async def test_the_forecast_is_the_grant_rule_on_generated_states(seed, monkeypatch):
    """forecast(n).fit is what the real acquire grants at once; lean_room is it for a large n.

    While a learned cap is on, no number is given at all (each wake re-reads the cap).
    """
    import random

    from kiro_crew.testing.clock import ManualClock

    # The state runs on its own clock; the reading's age and the warm charges read
    # ``time.monotonic`` (LIMIT_TTL_SECS, WARM_SECS), held still so no runner's speed
    # re-reads the limit between the forecast and the grants it is compared with.
    ManualClock().install(monkeypatch, agent_budget)

    n = random.Random(seed + 10_000).choice([1, 3, 20, 200])
    budget, tasks = await _generated_state(seed)
    try:
        forecast = budget.forecast(n)
        report = budget.report()
        budget_rule = budget._fit_now(n)
        assert forecast is not None
        capped = budget.learned_cap is not None and budget._cap_on()
        granted = 0 if capped else await _granted_at_once(budget, n, tasks)
    finally:
        await _drop_all(budget, tasks)
    if capped:
        assert (forecast["fit"], forecast["wait"], report["lean_room"]) == (None, None, None)
        assert forecast["held_by"] == report["held_by"] == "learned_cap"
        return
    # With no learned cap on, a reading always comes with a room (both key on one read).
    assert (report["read_age_s"] is None) == (report["lean_room"] is None), report
    # Derived from the one report, the forecast equals the rule asked for n directly.
    assert (forecast["fit"], forecast["held_by"]) == budget_rule, (seed, n, forecast)
    assert forecast["fit"] == granted, (seed, n, report, forecast)
    budget, tasks = await _generated_state(seed)
    try:
        room = budget.report()["lean_room"]
        granted = await _granted_at_once(budget, room + 3, tasks)
    finally:
        await _drop_all(budget, tasks)
    assert room == granted, (seed, room)


@pytest.mark.asyncio
@pytest.mark.parametrize("resumer", [False, True])
async def test_under_a_learned_cap_no_number_is_foreseen(resumer):
    """The checker's G1: cap 5, four agent turns, a start (or a resumer) the full cap holds;
    three turns then park past PARK_SECS and nothing wakes the line. The next claim's own
    wake admits what the cap held and then more, which no read-only forecast can follow."""
    import asyncio

    clock = [1000.0]
    budget = AgentBudget(
        read_free=lambda: 100,
        read_machine=lambda: 0,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
        cap_enabled=lambda: True,
        clock=lambda: clock[0],
    )
    budget.limit()
    budget._read_shares()
    for i in range(4):
        await budget.acquire(f"agent:w{i}")
    learned = budget._learn(budget.capacity.throttle(ANYONE))
    learned.cap, learned._throttle_at = 5, clock[0]  # agent work runs one below: full
    tasks: list[Any] = []
    if resumer:
        budget.capacity.throttle(ANYONE).resumers.append(
            ("agent:resumer", asyncio.get_running_loop().create_future())
        )
    else:
        tasks.append(asyncio.create_task(budget.acquire("agent:waiter", lean=True)))
        await _settled()
    for i in range(3):
        budget.note_in_tool(f"agent:w{i}", True)
    clock[0] += agent_budget.PARK_SECS + 1
    try:
        forecast = budget.forecast(3, now=budget._limit_at)
        report = budget.report()
        line = budget_report.forecast_line(forecast)
        granted = await _granted_at_once(budget, 3, tasks)
    finally:
        budget.capacity.throttle(ANYONE).resumers.clear()
        await _drop_all(budget, tasks)
    assert forecast is not None and granted > 0
    assert (forecast["fit"], forecast["wait"], forecast["room"]) == (None, None, None)
    assert forecast["held_by"] == report["held_by"] == "learned_cap"
    assert report["lean_room"] is None
    assert line == (
        "Forecast, not a grant (reading 0 s old): a learned rate limit for the account is on, "
        "so how many start at once is not foreseen; those that wait run in turn; do "
        "not start them again (one that cannot start reports it); the sub-agent count limit and "
        "start pacing are separate and may queue some starts."
    )


def test_a_forecast_without_a_fit_names_no_rate_limit_unless_the_cap_holds_it():
    forecast = {"asked": 3, "room": None, "fit": None, "wait": None, "read_age_s": 2.0}
    for held_by in (None, "width", "throttle"):
        assert budget_report.forecast_line(dict(forecast, held_by=held_by)) == ""
    assert "rate limit" in budget_report.forecast_line(dict(forecast, held_by="learned_cap"))
