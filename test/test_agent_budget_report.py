"""The agent budget's one central report (``AgentBudget.report``) and who reads it.

The gateway reads memory once, in the budget (``limit``). The report, the
``[RESOURCES]`` line on every context build and the ``resource_status`` tool all
take that one reading with its age, and none of them reads the host again.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import agent_budget, budget_report
from kiro_crew import context_turn_fabric as turn_fabric
from kiro_crew import limits_off, mcp_core
from kiro_crew.agent_budget import LEAN_WEIGHT, PERSON_BURST_SLOTS, SESSION_COST_MB, AgentBudget
from kiro_crew.context_assembly import turn as turn_parts
from kiro_crew.fabric_engine_capacity import ANYONE

#: Each case plants the budget's free-memory reading (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("budget_reads_planted_memory")


class _Readers:
    """Host readers that count their calls and can be told to raise."""

    def __init__(self, free: int, machine: int = 0) -> None:
        self.free, self.machine, self.calls, self.broken = free, machine, 0, False

    def read_free(self) -> int:
        return self._read(self.free)

    def read_machine(self) -> int:
        return self._read(self.machine)

    def _read(self, value: int) -> int:
        self.calls += 1
        if self.broken:
            raise AssertionError("the report read the host")
        return value


def _budget(readers: _Readers, **kw: Any) -> AgentBudget:
    return AgentBudget(
        read_free=readers.read_free,
        read_machine=readers.read_machine,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
        **kw,
    )


@pytest.fixture(autouse=True)
def _budget_on(_floor_monkeypatch):
    _floor_monkeypatch.setattr(agent_budget.AgentBudget, "enabled", property(lambda self: True))


async def _shares(budget: AgentBudget) -> None:
    """One lean claim and its release: the budget learns that its engine shares chats."""
    await budget.acquire("lean-probe", lean=True)
    budget.release("lean-probe")


@pytest.mark.asyncio
async def test_the_report_is_built_from_the_last_reading_and_reads_nothing():
    readers = _Readers(free=100)
    budget = _budget(readers)
    assert budget.limit() == 100
    await _shares(budget)
    taken = readers.calls
    readers.broken = True
    report = budget.report(now=budget._limit_at + 12.34)
    assert readers.calls == taken
    assert report["read_age_s"] == 12.3
    assert report["limit"] == 100 and report["in_use"] == 0 and report["waiting"] == 0
    assert report["free_mb"] == 100 * SESSION_COST_MB
    assert report["lean_line"] == 100 - PERSON_BURST_SLOTS
    # (66 - 0) / (20 / 128) = 422.4 lean claims under the lean line, then the 34 whole
    # slots between the lean line and the limit, which a lean claim takes at one slot.
    lean = int((100 - PERSON_BURST_SLOTS) / LEAN_WEIGHT)
    assert report["lean_room"] == lean + PERSON_BURST_SLOTS == 456
    # With room left nothing holds yet: held_by names no hold.
    assert report["lean_priced"] is True and report["held_by"] is None
    # Counts and ages only: nothing a reader could use to name a session.
    held_by = report.pop("held_by")
    assert all(isinstance(v, (int, float, bool, type(None))) for v in report.values())
    assert held_by in ("throttle", "width", "learned_cap", None)


def test_a_budget_with_no_reading_yet_reports_no_figures():
    readers = _Readers(free=100)
    report = _budget(readers).report(now=5.0)
    assert readers.calls == 0
    assert report["limit"] is None
    assert report["read_age_s"] is None and report["lean_room"] is None
    assert report["free_mb"] is None and report["lean_line"] is None
    assert not budget_report.answered(report)


@pytest.mark.asyncio
async def test_the_room_counts_the_whole_slots_above_the_lean_line_and_never_falls_below_zero():
    readers = _Readers(free=100)
    budget = _budget(readers)
    budget.limit()
    await _shares(budget)
    for n in range(70):  # 70 whole slots, past the lean line of 66
        budget.take_now(f"chat-{n}")
    assert budget.report()["lean_room"] == 30  # a lean claim there takes a whole slot
    for n in range(70, 110):
        budget.take_now(f"chat-{n}")
    report = budget.report()
    assert report["lean_room"] == 0 and report["held_by"] == "width"


@pytest.mark.asyncio
async def test_the_room_is_zero_while_anyone_waits():
    budget, waiter = await _full_budget_with_waiter()
    try:
        budget._limit = 10.0  # room by width alone, yet the waiter goes first
        report = budget.report()
        forecast = budget.forecast(3)
    finally:
        await _drop(budget, waiter)
    assert report["lean_room"] == 0 and report["held_by"] == "width"
    assert forecast is not None and (forecast["fit"], forecast["wait"]) == (0, 3)


@pytest.mark.asyncio
async def test_held_by_names_the_real_hold(monkeypatch):
    clock = [1000.0]
    budget = _budget(_Readers(free=100), clock=lambda: clock[0], cap_enabled=lambda: True)
    budget.limit()
    assert budget.report()["held_by"] is None and budget.report()["lean_room"] > 0
    await budget.acquire("worker-0")  # one agent turn in flight
    learned = budget._learn(budget.capacity.throttle(ANYONE))
    learned.cap, learned._throttle_at = 2, clock[0]  # agent work runs one below the cap
    assert budget.report()["held_by"] == "learned_cap" and budget.report()["lean_room"] is None
    budget.capacity.throttle(ANYONE).learned = None
    budget.note_throttle(retry_after=60)
    try:
        assert budget.report()["held_by"] == "throttle" and budget.report()["lean_room"] == 0
    finally:
        budget._reset_for_tests()


def test_where_a_lean_claim_weighs_a_slot_the_room_is_whole_slots():
    readers = _Readers(free=agent_budget.NOT_READ, machine=40)
    budget = _budget(readers, floor=4)
    budget.limit()  # no free reading: the floor holds the width, a lean claim weighs one
    budget.take_now("chat-0")
    report = budget.report()
    assert report["free_mb"] is None and report["lean_line"] is None
    assert report["lean_room"] == 3 and report["lean_priced"] is False


async def _full_budget_with_waiter() -> tuple[AgentBudget, "asyncio.Task[None]"]:
    """One slot, held, and one start waiting for it."""
    budget = _budget(_Readers(free=0), floor=1)
    await budget.acquire("held")
    waiter = asyncio.create_task(budget.acquire("waiting"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert budget.state()["waiting"] == 1
    return budget, waiter


async def _drop(budget: AgentBudget, waiter: "asyncio.Task[None]") -> None:
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    budget._reset_for_tests()


def _rail(**over: Any) -> str:
    kwargs: dict[str, Any] = {
        "project": None,
        "context_groups": None,
        "board_tags": None,
        "minimal_context": False,
        "folder_path": None,
        "session_key": None,
        "agent": None,
        "request_prefix_context": None,
    }
    kwargs.update(over)
    return "".join(turn_parts.rail_parts(**kwargs))


def _probe(posture: str, line: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        posture=posture,
        available_gb=1.0,
        pressure_gb=0.0,
        context_line=lambda **_kw: line,
    )


def _no_reads(monkeypatch, budget: AgentBudget) -> None:
    """The budget is the gateway's, and any reading from the line raises."""

    def _refuse() -> float:
        raise AssertionError("the [RESOURCES] line read the budget's limit")

    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(budget, "limit", _refuse)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("minimal", [False, True])
async def test_while_starts_wait_every_build_carries_the_line(monkeypatch, minimal):
    # One fixed clock for the reading and the report, so the age reads 0 s exactly.
    monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    budget, waiter = await _full_budget_with_waiter()
    try:
        _no_reads(monkeypatch, budget)
        monkeypatch.setattr(turn_fabric, "_turn_probe", lambda: _probe("ample"))
        rail = _rail(minimal_context=minimal)
    finally:
        await _drop(budget, waiter)
    assert (
        "[RESOURCES] Agent starts waiting: 1; 1 of 1 slots in use (reading 0 s old). "
        "Waiting starts run in turn; do not start them again (one that cannot start reports it). "
        "Do not add a wave now; nothing else is asked of your own work."
    ) in rail
    assert rail.count("[RESOURCES]") == 1


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("provider_type", ["kas", "claude_code", "codex"])
def test_a_persons_own_turn_gets_no_waiting_line_and_a_workers_does(
    monkeypatch, tmp_path, provider_type
):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    report = {"enabled": True, "waiting": 209, "read_age_s": 2.0, "limit": 1639, "in_use": 172}
    monkeypatch.setattr(turn_fabric, "_budget_report", lambda: report)
    monkeypatch.setattr(turn_fabric, "_turn_probe", lambda: _probe("ample"))
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )

    def build(person: bool, channel_person: bool = False) -> str:
        return builder.build_message(
            "start two sub-agents",
            is_new_session=False,
            session_key="dashboard:chat-1",
            provider_type=provider_type,
            directive_user_origin=person,
            person_turn=channel_person,
        )[0]

    assert "Agent starts waiting" not in build(True)
    assert budget_report.queued_line(report) + "\n\n" in build(False)
    # A person on a channel: no line either, and nothing the dashboard flag grants.
    channel = build(False, channel_person=True)
    assert "Agent starts waiting" not in channel
    assert ("suggest_followup" in channel) is ("suggest_followup" in build(False))


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("posture, free_gb", [("tight", 3.0), ("critical", 0.8)])
def test_a_persons_tight_turn_gets_the_memory_line_with_the_budget_clause_only(
    monkeypatch, posture, free_gb
):
    from kiro_crew.resource_status import ResourceStatus

    status = ResourceStatus(
        available_gb=free_gb,
        cpu_count=8,
        load_per_cpu=0.1,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=1.0,
    )
    report = {"enabled": True, "waiting": 209, "read_age_s": 2.0, "limit": 1639, "in_use": 172}
    monkeypatch.setattr(turn_fabric, "_budget_report", lambda: report)
    monkeypatch.setattr(turn_fabric, "_turn_probe", lambda: status)
    memory = status.context_line(remote=False, workspace_memory=None)
    rail = _rail(producer_is_user_facing=True)
    assert f"{memory} Agent budget: 172 of 1,639 in use, 209 waiting.\n\n" in rail
    assert rail.count("[RESOURCES]") == 1
    # No wave wording past the memory line's own (main's text, before the clause).
    assert "add a wave" not in rail.lower() and "agent starts waiting" not in rail.lower()


@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.parametrize("minimal", [False, True])
def test_no_line_when_nothing_waits(monkeypatch, minimal):
    budget = _budget(_Readers(free=100))
    budget.limit()
    _no_reads(monkeypatch, budget)
    monkeypatch.setattr(turn_fabric, "_turn_probe", lambda: _probe("ample"))
    assert "[RESOURCES]" not in _rail(minimal_context=minimal)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("posture", ["tight", "critical"])
def test_a_tight_line_gains_the_budget_counts(monkeypatch, posture):
    budget = _budget(_Readers(free=100))
    budget.limit()
    budget.take_now("chat-0")
    _no_reads(monkeypatch, budget)
    line = "[RESOURCES] Host memory is tight (3.0 GB free)."
    monkeypatch.setattr(turn_fabric, "_turn_probe", lambda: _probe(posture, line))
    assert f"{line} Agent budget: 1 of 100 in use, 0 waiting.\n\n" in _rail()
    # A minimal build carries no posture line at all.
    assert "[RESOURCES]" not in _rail(minimal_context=True)


def test_a_budget_off_or_unread_words_nothing():
    off = {"enabled": False, "waiting": 3, "read_age_s": 1.0, "limit": 4, "in_use": 4}
    assert budget_report.queued_line(off) == "" and budget_report.posture_clause(off) == ""
    unread = dict(off, enabled=True, read_age_s=None)
    assert budget_report.queued_line(unread) == ""
    assert budget_report.queued_line(None) == ""


def test_a_line_held_by_the_rate_limit_does_not_blame_memory():
    report = {
        "enabled": True,
        "waiting": 2,
        "read_age_s": 3.0,
        "limit": limits_off.UNLIMITED,
        "in_use": 5.2,
        "held_by": "learned_cap",
    }
    assert budget_report.queued_line(report) == (
        "[RESOURCES] Agent starts waiting: 2; 6 slots in use (no width limit) "
        "(reading 3 s old). Waiting starts run in turn; do not "
        "start them again (one that cannot start reports it). Do not add a wave now; nothing else is asked of your own work."
    )


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_the_adaptive_route_returns_the_report_beside_what_it_returned(monkeypatch):
    from kiro_crew.dashboard.handlers import spawn_resume

    budget = _budget(_Readers(free=100))
    budget.limit()
    await _shares(budget)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    resp = await spawn_resume.api_spawn_adaptive(make_mocked_request("GET", "/api/spawn/adaptive"))
    body = json.loads(resp.body)
    assert {"adaptive", "throttle", "budget"} <= set(body)
    assert body["budget"]["limit"] == 100
    assert body["budget"]["lean_room"] == 456
    assert isinstance(body["budget"]["read_age_s"], float)


@pytest.mark.usefixtures("runtime_fabric_on")  # the budget lines are the fabric's
class TestResourceStatusTool:
    """The tool prints every line it printed before, and the budget's lines beside them."""

    _HOST = ["Available memory: 76.3 GB (tight <= 4 GB)", "CPU cores: 32", "Posture: TIGHT"]

    def _call(self, monkeypatch, payload: Any) -> tuple[list[str], list[int]]:
        from kiro_crew import resource_status as host_status
        from kiro_crew.mcp_tools import spawn as spawn_tool
        from kiro_crew.resource_status import SpawnFloorReading

        probes: list[int] = []

        def _probe_host(*_a: Any, **_kw: Any) -> Any:
            probes.append(1)
            return SimpleNamespace(
                posture="tight",
                available_gb=3.0,
                critical_gb=2.0,
                under_pressure=True,
                memory_pressure_level=None,
                memory_pressure_held=False,
                summary_lines=lambda: list(self._HOST),
            )

        def _get(*_a: Any, **_kw: Any) -> Any:
            if payload is None:
                raise OSError("refused")
            return payload

        monkeypatch.setattr(host_status, "probe", _probe_host)
        monkeypatch.setattr(mcp_core, "_get", _get)
        monkeypatch.setattr(spawn_tool, "session_memory_lines", lambda: [])
        monkeypatch.setattr(spawn_tool, "_caller_runs_remotely", lambda: False)
        monkeypatch.setattr(host_status, "temp_headroom_lines", lambda: [])
        monkeypatch.setattr(
            host_status,
            "spawn_floor_reading",
            lambda **_kw: SpawnFloorReading(floor_gb=0.0, available_gb=-1.0, min_start_gb=0.0),
        )
        monkeypatch.setattr(spawn_tool, "resolve_max_subagents", lambda _c: 32)
        return spawn_tool.resource_status("resource_status", {}).splitlines(), probes

    def _report(self, **over: Any) -> dict[str, Any]:
        report = {
            "enabled": True,
            "limit": 1409.0,
            "in_use": 812.0,
            "waiting": 0,
            "read_age_s": 12.4,
            "free_mb": 76416,
            "lean_line": 1375.0,
            "lean_room": 3603,
            "lean_priced": True,
            "held_by": None,
        }
        report.update(over)
        return report

    @pytest.mark.parametrize("waiting", [0, 37])
    def test_an_answered_fetch_keeps_every_line_and_adds_the_budget(self, monkeypatch, waiting):
        before, _ = self._call(monkeypatch, None)
        report = self._report(waiting=waiting, lean_room=0 if waiting else 3603)
        after, probes = self._call(monkeypatch, {"adaptive": {}, "budget": report})
        assert probes == [1]
        budget_line = (
            f"Agent budget (the gateway's one reading, 12 s old): 812 of 1,409 slots in use, "
            f"{waiting} starts waiting; 76,416 MB left for agent starts above the reserve; "
            f"room for about {'0' if waiting else '3,603'} more lean starts now"
        )
        full = (
            "Guidance: 37 agent starts wait and run in turn; "
            "do not start them again (one that cannot start reports it). "
            "Do not add a wave now; the memory guidance below still applies."
        )
        # The budget line follows the host block; while starts wait the budget-full
        # guidance comes first, before the host guidance, whose words stay as they were.
        host = next(i for i, line in enumerate(before) if line.startswith("Guidance: memory"))
        expected = before[: host - 1] + (["", full] if waiting else []) + before[host - 1 :]
        ceiling = next(i for i, line in enumerate(expected) if "Sub-agent ceiling" in line)
        expected.insert(ceiling + 1, budget_line)
        assert after == expected
        assert any(line.startswith("Guidance: memory is tight") for line in before)

    @pytest.mark.parametrize(
        "payload",
        [None, {"error": "refused"}, {"adaptive": {}}, {"budget": {"enabled": False}}],
    )
    def test_a_fetch_that_does_not_answer_prints_as_before(self, monkeypatch, payload):
        out, probes = self._call(monkeypatch, payload)
        assert probes == [1]
        assert out[:3] == self._HOST and not any(line.startswith("Agent budget") for line in out)


@pytest.mark.parametrize("waiting", [0, 4])
def test_under_a_learned_cap_the_budget_line_gives_no_number(waiting):
    report = {
        "enabled": True,
        "limit": 100.0,
        "in_use": 12.0,
        "waiting": waiting,
        "read_age_s": 3.0,
        "free_mb": 9984,
        "lean_room": None,
        "lean_priced": True,
        "held_by": "learned_cap",
    }
    (line,) = budget_report.summary_lines(report)
    assert line.endswith(
        "a learned rate limit for the account is on, so how many start at once is not "
        "foreseen; those that wait run in turn; do not start them again (one that cannot start "
        "reports it)"
    )
    assert "None" not in line and " 0 more" not in line
    full = budget_report.guidance(report)
    assert (full != "") == bool(waiting) and "None" not in full


def test_a_full_budget_asks_only_for_no_new_wave():
    """The budget-full wording never asks a session to narrow or lighten its own work.

    While starts wait, every build carries the line, so a lighter-path instruction there
    would reach every running worker; the only behaviour asked is no new wave.
    """
    report = {"enabled": True, "waiting": 3, "read_age_s": 1.0, "limit": 4, "in_use": 4}
    texts = [budget_report.queued_line(report), budget_report.guidance(report)]
    for text in texts:
        assert "do not add a wave" in text.lower(), text
        for asks_less in ("lighter", "narrow", "finish first", "stop", "fewer"):
            assert asks_less not in text.lower(), text


#: Words that name why a start waits or what frees it; no line may carry one.
_CAUSES = ("memory frees", "rate limit lifts", "as memory", "lifts", "throttle")


async def _held_on_memory(*, cap: bool, throttle: bool) -> tuple[AgentBudget, "asyncio.Task[None]"]:
    """Four slots, all held by agent turns, and one more start waiting for memory."""
    clock = [1000.0]
    budget = _budget(_Readers(free=0), floor=4, clock=lambda: clock[0], cap_enabled=lambda: cap)
    for i in range(4):
        await budget.acquire(f"agent-{i}")
    if cap:  # a cap far from full: it holds nothing here
        learned = budget._learn(budget.capacity.throttle(ANYONE))
        learned.cap, learned._throttle_at = 30, clock[0]
    if throttle:
        budget.note_throttle(retry_after=60)
    waiter = asyncio.create_task(budget.acquire("agent-waits", lean=True))
    for _ in range(5):
        await asyncio.sleep(0)
    assert budget.state()["waiting"] == 1
    return budget, waiter


@pytest.mark.asyncio
@pytest.mark.parametrize("cap,throttle", [(True, False), (False, True)], ids=["H1", "throttle"])
async def test_no_line_names_why_a_start_waits(cap, throttle):
    budget, waiter = await _held_on_memory(cap=cap, throttle=throttle)
    try:
        report = budget.report()
        lines = [
            budget_report.guidance(report),
            budget_report.queued_line(report),
            budget_report.forecast_line(budget.forecast(3)),
        ]
    finally:
        await _drop(budget, waiter)
    for line in lines:
        assert line and budget_report.NOT_AGAIN in line, lines
        assert "none is lost" not in line  # a wait for memory has a bound
        assert not any(cause in line for cause in _CAUSES), line


@pytest.mark.asyncio
async def test_one_rule_read_per_report_and_none_more_per_forecast(monkeypatch):
    budget = _budget(_Readers(free=100))
    budget.limit()
    calls: list[int] = []
    real = budget._fit_now
    monkeypatch.setattr(budget, "_fit_now", lambda n: calls.append(n) or real(n))
    budget.report()
    assert len(calls) == 1
    budget.forecast(5)
    assert len(calls) == 2  # the forecast's own report, nothing more


@pytest.mark.asyncio
async def test_a_start_the_cap_holds_is_not_called_a_full_budget():
    """Cap 5 with four agent turns: one more start waits at 4 of 100 slots in use."""
    clock = [1000.0]
    budget = _budget(_Readers(free=100), clock=lambda: clock[0], cap_enabled=lambda: True)
    budget.limit()
    for i in range(4):
        await budget.acquire(f"agent-{i}")
    learned = budget._learn(budget.capacity.throttle(ANYONE))
    learned.cap, learned._throttle_at = 5, clock[0]
    waiter = asyncio.create_task(budget.acquire("agent-waits", lean=True))
    for _ in range(5):
        await asyncio.sleep(0)
    try:
        report = budget.report()
        lines = [budget_report.queued_line(report), budget_report.guidance(report)]
    finally:
        await _drop(budget, waiter)
    assert "4 of 100 slots in use" in lines[0]
    for line in lines:
        assert line and "full" not in line.lower() and "Do not add a wave now" in line, line


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["cap", "throttle"])
async def test_no_text_says_what_a_waiting_start_waits_for(hold):
    """Cap-held at 4 of 100, or throttled at 0 of 100: every text the budget words."""
    clock = [1000.0]
    budget = _budget(_Readers(free=100), clock=lambda: clock[0], cap_enabled=lambda: True)
    budget.limit()
    if hold == "cap":
        for i in range(4):
            await budget.acquire(f"agent-{i}")
        learned = budget._learn(budget.capacity.throttle(ANYONE))
        learned.cap, learned._throttle_at = 5, clock[0]
    else:
        budget.note_throttle(retry_after=60)
    waiter = asyncio.create_task(budget.acquire("agent-waits", lean=True))
    for _ in range(5):
        await asyncio.sleep(0)
    try:
        report = budget.report()
        texts = [
            budget_report.queued_line(report),
            budget_report.guidance(report),
            budget_report.forecast_line(budget.forecast(3)),
            *budget_report.summary_lines(report),
        ]
    finally:
        await _drop(budget, waiter)
    assert ("4 of 100" if hold == "cap" else "0 of 100") in texts[0]
    for text in texts:
        assert text and "frees" not in text and "for a slot" not in text, text
