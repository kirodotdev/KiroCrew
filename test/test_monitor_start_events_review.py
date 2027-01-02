"""``monitor_start(deliver: "events")``: the gated row against the loop, round two.

Each test pins one rule the loop keeps and the row first missed: a refused or failing
holder, the header's clock, the wake's composed body, the blockers of a short reading,
the cycle cap's grace after a turn, and the critical-memory hold.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import _Holder, _Holders, _Inbox, _sent, _source
from test_monitor_start_events import (
    DAY,
    MESSAGE,
    PR,
    PROBE,
    RED,
    SUBJECT,
    _change,
    _delivered,
    _Forge,
    _initial,
    _loop,
    _page,
    _reading,
    _state,
)
from test_monitor_watch_events import wired  # noqa: F401 - the applier's fixture

from kiro_crew.dashboard.mcp_watch_turns import wake_body
from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE, SOURCE_WATCH
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.mcp_gateway.event_holder import REFUSED, TEMPORARY
from kiro_crew.monitoring import gated_rules
from kiro_crew.monitoring.models import MonitorActionDisposition
from kiro_crew.probes import GH_PR, gh_pr

SESSION = "dashboard:s1"
ADDRESS = "inbox:chat"
SERVER = "kirocrew-watch"
LISTED = [{"name": "pull_request.changed", "delivery": ["poll"], "inputSchema": {}}]
TWO_RED = (*RED, gh_pr.CheckRow("CI / Test", "Test", "failing", "2026-09-25T01:00:00Z"))


@pytest.fixture(autouse=True)
def _row_defaults(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No judge lane, no anchor or re-read count from another test, memory admits."""

    async def none(_host: Any, _loop: Any) -> bool | None:
        return None

    async def admitted() -> bool:
        return True

    _floor_monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", none)
    _floor_monkeypatch.setattr(pr_watch_gated, "_ANCHORS", {})
    _floor_monkeypatch.setattr(pr_watch_gated, "_REREADS", {}, raising=False)
    _floor_monkeypatch.setattr(pr_watch_gated, "read_admission", admitted, raising=False)


class _World:
    """A real ``events.db`` and the holder double, with a gated row and a stub forge."""

    def __init__(self, tmp_path: Path, forge: _Forge) -> None:
        self.wall = [DAY + 60.0]
        self.inbox = _Inbox()
        self.holder = _Holder(LISTED)
        self.stopped: list[Any] = []

        async def told(row: dict[str, Any], monitor: Any) -> None:
            self.stopped.append(monitor)

        async def sleep(secs: float) -> None:
            self.wall[0] += secs

        self.source = _source(
            tmp_path,
            self.inbox,
            _Holders({SERVER: self.holder}),
            wall=self.wall,
            sleep=sleep,
            on_watch_stop=told,
            fetch_reading=forge,
        )

    async def arm(self, **loop: Any) -> str:
        state = {**_state(**loop), "slot": "chat-1"}
        held = await self.source.subscribe(
            SESSION,
            ADDRESS,
            SERVER,
            "pull_request.changed",
            {"url": PR, "start": "current", "interval_secs": 60},
            "",
            kind=SOURCE_WATCH,
            state=state,
        )
        return str(held["id"])

    def row(self, row_id: str) -> dict[str, Any]:
        found = self.source._events.get(row_id)
        assert found is not None
        return found


@pytest.mark.asyncio
async def test_a_refused_first_poll_ends_the_row_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    ManualClock(DAY + 60).install(monkeypatch, model)
    world = _World(tmp_path, _Forge())
    row_id = await world.arm(max_runtime_secs=600)
    assert await world.source.on_error(row_id, "rate limited", TEMPORARY) is False
    loop_id = _loop(world.row(row_id)["state"]).id
    assert loop_id in pr_watch_gated._ANCHORS, "the budget's anchor was taken"
    ended = await world.source.on_error(row_id, "the pull request already ended", REFUSED)
    assert ended is True
    assert world.row(row_id)["health"] == HEALTH_GONE
    assert loop_id not in pr_watch_gated._ANCHORS, "the ended row lets go of its anchor"


@pytest.mark.asyncio
async def test_through_an_outage_a_due_tick_still_wakes_and_the_budget_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    # The loop's clock is frozen at the test's day: its first anchor reads time.time().
    ManualClock(DAY + 60).install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    unread = _reading(status=gh_pr.STATUS_UNAVAILABLE)
    world = _World(tmp_path, _Forge(_reading(), unread))
    row_id = await world.arm(max_runtime_secs=3600)
    await world.source.on_page(row_id, _change(), "c1", False)
    state = _delivered(_RowStep(world.row(row_id)["state"]), DAY + 61)
    world.source._events.take(row_id, state=state)
    # The holder's polls fail; a tick comes due on the loop's cadence all the same.
    world.wall[0] += 120
    assert await world.source.on_error(row_id, "HTTP 502", TEMPORARY) is False
    assert _loop(world.row(row_id)["state"]).monitor.gate_fallbacks == 1
    world.wall[0] += 7200
    awake[0] += 7200
    assert await world.source.on_error(row_id, "HTTP 502", TEMPORARY) is True
    assert world.stopped[-1].stopped_reason == pr_watch_gated.RUNTIME_BUDGET_REASON


class _RowStep:
    """A stored row state as the step ``_delivered`` reads."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state


@pytest.mark.asyncio
async def test_the_header_reads_awake_time_as_the_stop_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock(DAY + 60)
    clock.install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    forge = _Forge(_reading(), _reading(checks=RED))
    step = await _page(_state(max_runtime_secs=7200), forge, at=DAY + 60)
    state = _delivered(step, DAY + 61)
    # The host sleeps two hours: the wall clock steps, awake time moves one minute.
    clock.advance(7200)
    awake[0] += 60
    woken = await _page(state, forge, at=DAY + 7320)
    assert woken.stopped is None and woken.wake is not None
    assert "s/7200s runtime left" in woken.wake["text"]
    assert "[patrol budget: 0s/7200s" not in woken.wake["text"]


@pytest.mark.asyncio
async def test_a_last_tick_stored_ahead_of_the_clock_is_due_now() -> None:
    state = _state()
    state[pr_watch_gated.LAST_TICK] = DAY + 86_400
    forge = _Forge(_reading())
    step = await _page(state, forge, at=DAY + 60, change=False)
    assert forge.asked, "the tick reads instead of waiting for the wall clock"
    assert step.wake is not None


@pytest.mark.asyncio
async def test_the_wake_is_the_loop_s_composed_body_with_the_ledger_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import autonudge as handlers

    monkeypatch.setattr(handlers, "render_snapshot", lambda _key: "[ledger] goal: ship it")
    step = await _page(_state(), _Forge(_reading()), at=DAY + 60, compose=wake_body)
    text = step.wake["text"]
    assert text.startswith("[auto-nudge cycle 1]")
    assert "[ledger] goal: ship it" in text and text.endswith(MESSAGE)


@pytest.mark.asyncio
async def test_a_long_message_keeps_its_end_and_a_longer_one_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import autonudge as handlers
    from kiro_crew.dashboard.session_directive_apply_monitor import _DirectiveDenied

    monkeypatch.setattr(handlers, "render_snapshot", lambda _key: "[ledger] " + "x" * 600)
    limit = pr_watch_gated.MESSAGE_CHARS_MAX
    message = f"Watch {PR}. " + "y" * (limit - len(PR) - 16) + " THE END"
    assert len(message) <= limit
    initial, _url, _interval = await asyncio.to_thread(_initial, monkeypatch, message=message)
    step = await pr_watch_gated.on_page(
        initial, _change(), target=PR, now=DAY, fetch=_Forge(), compose=wake_body
    )
    text = step.wake["text"]
    assert len(text) <= pr_watch_gated.WAKE_CHARS_MAX and text.endswith(" THE END")
    with pytest.raises(_DirectiveDenied, match="too long"):
        await asyncio.to_thread(_initial, monkeypatch, message=message + "z" * 40)


@pytest.mark.asyncio
async def test_a_short_reading_adds_the_blockers_it_saw_to_the_delivered_ones() -> None:
    whole = _delivered(await _page(_state(), _Forge(_reading(checks=TWO_RED)), at=DAY + 60), 1)
    both = list(_loop(whole).monitor.delivered_failed_checks)
    assert len(both) == 2
    state = _delivered(await _page(_state(), _Forge(_reading(checks=RED)), at=DAY + 60), 1)
    short = _reading(checks=TWO_RED, status=gh_pr.STATUS_PARTIAL)
    step = await _page(state, _Forge(short), at=DAY + 120)
    assert step.wake is not None
    after = _delivered(step, DAY + 121)
    assert sorted(_loop(after).monitor.delivered_failed_checks) == sorted(both)
    # The next whole reading carries no blocker the owner was not shown.
    monitor = _loop(after).monitor
    monitor.last_observation = _reading(checks=TWO_RED).as_facts()
    assert gated_rules._newly_blocked(monitor) == []


@pytest.mark.asyncio
async def test_a_spent_cap_settles_within_the_grace_after_the_turn() -> None:
    forge = _Forge(_reading(checks=RED))
    state = _delivered(await _page(_state(max_cycles=1, cadence=3600), forge, at=DAY), DAY + 1)
    early = await _page(state, _Forge(), at=DAY + 30, change=False)
    assert early.stopped is None, "not at once: an app may end its own watch first"
    late = await _page(state, _Forge(), at=DAY + 1 + pr_watch_gated.CAP_STOP_GRACE_SECS)
    assert late.stopped is not None
    assert late.stopped.stopped_reason == pr_watch_gated.CYCLE_CAP_REASON


@pytest.mark.asyncio
async def test_the_last_turn_s_end_schedules_its_cap_settlement(tmp_path: Path) -> None:
    world = _World(tmp_path, _Forge(_reading(checks=RED)))
    row_id = await world.arm(max_cycles=1, cadence=3600)
    await world.source.on_page(row_id, _change(), "c1", False)
    await _sent(world.source)
    occurrence = world.row(row_id)["state"][FLIGHT]["occurrence"]
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS)
    ended = (MonitorActionDisposition.SUCCESS, None, None)
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS, ended=ended)
    await asyncio.wait_for(asyncio.gather(*list(world.source._tasks)), 60)
    assert world.row(row_id)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CYCLE_CAP_REASON


@pytest.mark.asyncio
async def test_critical_memory_does_not_hold_a_page_that_names_a_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def critical() -> bool:
        return False

    monkeypatch.setattr(pr_watch_gated, "read_admission", critical)
    state = _delivered(await _page(_state(), _Forge(_reading()), at=DAY + 60), DAY + 61)
    forge = _Forge(_reading(checks=RED))
    news = await _page(state, forge, at=DAY + 90)
    assert forge.asked, "the page's news is read now, not at the next cadence tick"
    assert news.wake is not None


@pytest.mark.asyncio
async def test_a_credential_in_the_ledger_snapshot_is_not_stored_with_the_wake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import autonudge as handlers

    monkeypatch.setattr(handlers, "render_snapshot", lambda _key: "[ledger] password=hunter2secret")
    step = await _page(_state(), _Forge(_reading()), at=DAY + 60, compose=wake_body)
    assert "hunter2secret" not in step.wake["text"]
    assert "[ledger] password=" in step.wake["text"] and step.wake["text"].endswith(MESSAGE)


def test_the_armed_notice_names_the_pull_request_the_row_watches(
    wired: None, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - the imported fixture
) -> None:
    from test_monitor_watch_events import KEY, _slot
    from test_monitor_watch_events import _state as _gateway

    from kiro_crew import autonudge
    from kiro_crew.dashboard import session_directive_apply as apply

    told: list[str] = []
    monkeypatch.setattr(autonudge, "read_session_texts", lambda *_a, **_k: [f"opened {PR}"])
    # Through the facade: the name is bound by more than one owner.
    monkeypatch.setattr(apply, "_surface_arm_success", lambda _s, _slot, text: told.append(text))
    state = _gateway(_slot())
    said = asyncio.run(
        apply._monitor_watch_events(
            state,
            KEY,
            {"message": "Watch PR 42 and fix what breaks.", "idle_secs": 60, "gate": True},
            slot=None,
            self_arm_ok=False,
            gated=True,
        )
    )
    assert PR in said and told and PR in told[0]
    row_state = state._mcp_events.source.kw[0]["state"]
    assert json.loads(row_state[pr_watch_gated.PROBE])["host"] == "github.com"


@pytest.mark.asyncio
async def test_critical_memory_holds_an_ordinary_tick_and_keeps_it_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def critical() -> bool:
        return False

    monkeypatch.setattr(pr_watch_gated, "read_admission", critical)
    forge = _Forge(_reading())
    held = await _page(_state(), forge, at=DAY + 60, change=False)
    assert held.wake is None and forge.asked == []
    assert pr_watch_gated.LAST_TICK not in held.state, "the tick stays due"
    owed = _state()
    loop = _loop(owed)
    loop.judge_wake_pending = True
    owed[pr_watch_gated.LOOP] = loop.dumped()
    woken = await _page(owed, _Forge(_reading()), at=DAY + 60, change=False)
    assert woken.wake is not None, "a wake already owed is not held"


def test_the_tool_refuses_a_message_the_wake_cannot_carry_whole() -> None:
    from types import SimpleNamespace

    from kiro_crew.mcp_tools.control_parts import monitor

    gated = SimpleNamespace(kind=GH_PR, target=SUBJECT)
    message = MESSAGE + " " + "y" * pr_watch_gated.MESSAGE_CHARS_MAX
    payload = {"message": message, "idle_secs": 300, "gate": True}
    said = monitor._events_start(payload, gated, watch=None)
    assert said.startswith("Error:") and "too long" in said


@pytest.mark.asyncio
async def test_a_settlement_timer_reads_nothing_once_the_policy_says_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The final turn of a merge on the last cycle: its settlement would read the PR again.
    forge = _Forge(_reading(state="MERGED"), _reading(state="MERGED"))
    world = _World(tmp_path, forge)
    row_id = await world.arm(max_cycles=1, cadence=3600)
    await world.source.on_page(row_id, _change(), "c1", False)
    await _sent(world.source)
    occurrence = world.row(row_id)["state"][FLIGHT]["occurrence"]
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS)

    async def denied(*_a: Any, **_k: Any) -> bool:
        return False

    monkeypatch.setattr(world.source, "_permitted", denied)
    ended = (MonitorActionDisposition.SUCCESS, None, None)
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS, ended=ended)
    asked = len(forge.asked)
    await asyncio.wait_for(asyncio.gather(*list(world.source._tasks)), 60)
    assert len(forge.asked) == asked, "no read after the policy said no"


@pytest.mark.asyncio
async def test_a_row_whose_first_poll_keeps_failing_still_stops_at_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    # The loop's clock is frozen at the test's day: its first anchor reads time.time().
    ManualClock(DAY + 60).install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    world = _World(tmp_path, _Forge())
    row_id = await world.arm(max_runtime_secs=600)
    assert await world.source.on_error(row_id, "rate limited", TEMPORARY) is False
    awake[0] += 900
    assert await world.source.on_error(row_id, "rate limited", TEMPORARY) is True
    assert world.stopped[-1].stopped_reason == pr_watch_gated.RUNTIME_BUDGET_REASON


@pytest.mark.asyncio
async def test_an_uncapped_final_turn_settles_when_it_ends_not_a_cadence_later(
    tmp_path: Path,
) -> None:
    forge = _Forge(_reading(state="MERGED"), _reading(state="MERGED"))
    world = _World(tmp_path, forge)
    row_id = await world.arm(cadence=86_400)
    await world.source.on_page(row_id, _change(), "c1", False)
    await _sent(world.source)
    occurrence = world.row(row_id)["state"][FLIGHT]["occurrence"]
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS)
    ended = (MonitorActionDisposition.SUCCESS, None, None)
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS, ended=ended)
    await asyncio.wait_for(asyncio.gather(*list(world.source._tasks)), 60)
    assert world.row(row_id)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON


def test_a_provider_stop_keeps_the_monitor_s_words() -> None:
    from types import SimpleNamespace

    from kiro_crew.autonudge_service.model import is_structured_monitor_loop
    from kiro_crew.dashboard import mcp_watch_turns

    told: list[Any] = []
    state = _state()
    monitor = _loop(state).monitor
    monitor.stopped_reason = "provider_authorization"
    row = {"id": "evs_1", "state": {**state, "slot": "chat-1"}}
    callback = mcp_watch_turns.stop_notice(SimpleNamespace(_notify_nudge_expired=told.append))
    asyncio.run(callback(row, monitor))
    (notified,) = told
    assert is_structured_monitor_loop(notified), "the access-lost notice, not a cap's"


@pytest.mark.asyncio
async def test_a_short_reading_keeps_at_most_one_reading_of_blockers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    many = tuple(
        gh_pr.CheckRow(f"CI / Lane {n}", f"Lane {n}", "failing", "2026-09-25T01:00:00Z")
        for n in range(5)
    )
    state = _delivered(await _page(_state(), _Forge(_reading(checks=many)), at=DAY + 60), DAY + 61)
    old = list(_loop(state).monitor.delivered_failed_checks)
    short = _reading(checks=RED, status=gh_pr.STATUS_PARTIAL)
    monkeypatch.setattr(pr_watch_gated, "DELIVERED_FAILED_MAX", 3)
    step = await _page(state, _Forge(short), at=DAY + 120)
    kept = _delivered(step, DAY + 121)
    delivered = _loop(kept).monitor.delivered_failed_checks
    assert len(delivered) == 3 and len(old) == 5
    assert any("Lint" in name for name in delivered), "the reading's own blocker is kept first"


@pytest.mark.asyncio
async def test_after_the_settlement_rereads_stay_unread_the_cadence_holds_again() -> None:
    forge = _Forge(_reading(), _reading(state="MERGED"))
    state = _delivered(await _page(_state(cadence=3600), forge, at=DAY), DAY + 1)
    final = await _page(state, forge, at=DAY + 10)
    state = _delivered(final, DAY + 11)
    assert pr_watch_gated.settles_after(state) == 0.0, "the final turn is read again at once"
    unread = _reading(status=gh_pr.STATUS_UNAVAILABLE)
    at = DAY + 12
    for _ in range(gated_rules._DELIVERED_REPROBE_UNKNOWN_LIMIT):
        step = await _page(state, _Forge(unread), at=at, change=False)
        state, at = step.state, at + 5
    assert pr_watch_gated.settles_after(state) is None
    forge = _Forge(unread)
    held = await _page(state, forge, at=at, change=False)
    assert forge.asked == [] and held.wake is None, "the next read waits for the cadence"


@pytest.mark.asyncio
async def test_a_merge_after_an_unconfirmed_close_gets_its_own_rereads() -> None:
    forge = _Forge(_reading(), _reading(state="CLOSED"))
    state = _delivered(await _page(_state(cadence=3600), forge, at=DAY), DAY + 1)
    state = _delivered(await _page(state, forge, at=DAY + 10), DAY + 11)
    unread = _reading(status=gh_pr.STATUS_UNAVAILABLE)
    at = DAY + 12
    for _ in range(gated_rules._DELIVERED_REPROBE_UNKNOWN_LIMIT):
        state, at = (await _page(state, _Forge(unread), at=at, change=False)).state, at + 5
    # Reopened and merged with no read in between: the merge is the final turn now.
    merged = await _page(state, _Forge(_reading(state="MERGED")), at=at)
    assert merged.wake is not None and "merged at" in merged.wake["text"]
    state = _delivered(merged, at + 1)
    assert pr_watch_gated.settles_after(state) == 0.0, "the merge is read again at once"


@pytest.mark.asyncio
async def test_a_start_told_again_after_its_write_is_the_same_start(tmp_path: Path) -> None:
    """Stop pressed while the start was written: the turn observer asks again."""
    world = _World(tmp_path, _Forge(_reading(checks=RED)))
    row_id = await world.arm()
    await world.source.on_page(row_id, _change(), "c1", False)
    await _sent(world.source)
    occurrence = world.row(row_id)["state"][FLIGHT]["occurrence"]
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS)
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS), "taken, not refused"
    assert _loop(world.row(row_id)["state"]).cycle_count == 1, "charged once"
    ended = (MonitorActionDisposition.SUCCESS, None, None)
    assert await world.source.watch_turn(row_id, occurrence, ADDRESS, ended=ended)
    assert FLIGHT not in world.row(row_id)["state"], "its end reached the row"


@pytest.mark.asyncio
async def test_a_turn_this_process_no_longer_knows_lets_the_watch_carry_on() -> None:
    forge = _Forge(_reading(), _reading(checks=RED))
    step = await _page(_state(), forge, at=DAY + 60)
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=DAY + 61)
    lost = await pr_watch_gated.on_page(
        started.state,
        _change(),
        target=PR,
        now=DAY + 120,
        fetch=forge,
        turn_running=lambda _occurrence: False,
    )
    assert lost.wake is not None, "the watch reads and wakes again"
    assert _loop(lost.state).cycle_count == 1, "the lost turn was charged once"


@pytest.mark.asyncio
async def test_a_long_turn_that_still_runs_is_held_however_long() -> None:
    forge = _Forge(_reading(), _reading(checks=RED))
    step = await _page(_state(), forge, at=DAY + 60)
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, "inbox:chat", now=DAY + 61)
    asked: list[str] = []

    def running(seen: str) -> bool:
        asked.append(seen)
        return True

    held = await pr_watch_gated.on_page(
        started.state,
        _change(),
        target=PR,
        now=DAY + 10 * 86_400,
        fetch=forge,
        turn_running=running,
    )
    assert held.wake is None and held.stopped is None and asked == [occurrence]
    assert forge.asked == [PROBE], "no read while the turn runs"


def test_a_running_record_whose_slot_moved_on_no_longer_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_watch_turns

    slot = SimpleNamespace(key="chat-1", _turn_in_flight_generation=7)
    turn = mcp_watch_turns._turn([("evs_1", "g1")], "inbox:chat", (0, 0), slot)
    monkeypatch.setattr(mcp_watch_turns, "_RUNNING", {("chat-1", id(slot)): turn})
    monkeypatch.setattr(mcp_watch_turns, "_KEPT", [])
    assert mcp_watch_turns.holds("evs_1", "g1")
    slot._turn_in_flight_generation = 8  # Another turn took the slot; this one is gone.
    assert not mcp_watch_turns.holds("evs_1", "g1")
    assert not mcp_watch_turns.holds("evs_1", "g2")
