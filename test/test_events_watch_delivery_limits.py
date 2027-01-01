"""Pull request watches on the Event service: a wake the inbox refuses, or one left behind.

A watch row sends one wake at a time, and an inbox cannot take a sent event back. Each test
pins one case where a watch on Event could wait two hours, stop late or wake twice: a wake
the inbox refuses for good, and a wake still queued in the chat when its row ended, its
budget stopped it, or a newer wake replaced it. A real ``events.db`` holds the rows.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import _sent
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    SESSION,
    _gated_defaults,
    _World,
)
from test_monitor_start_events import _change

from kiro_crew.channel_host.wake_batch import Row, resource_held, watch_wake
from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.dashboard.mcp_wake_held import watch_wake_held
from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.monitoring.models import (
    MONITOR_STOP_SESSION_UNAVAILABLE,
    MonitorActionDisposition,
    MonitorOutcome,
)
from kiro_crew.portable_events.api import Fault


class _Refusing:
    """The chat's inbox, refusing every watch wake for good with *code*."""

    def __init__(self, inner: Any, code: str = "invalid") -> None:
        self.inner, self.code, self.refused = inner, code, 0

    def send(self, *, address: str, event: dict) -> dict:
        if "watch" in ((event.get("data") or {}).get("payload") or {}):
            self.refused += 1
            raise Fault(self.code)
        return self.inner.send(address=address, event=event)


def _refusing(world: _World, code: str = "invalid") -> _Refusing:
    refusing = _Refusing(world.source._events._sender, code)
    world.source._events._sender = refusing
    return refusing


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["invalid", "too_large"])
async def test_a_typed_wake_refused_for_good_stops_the_watch_now(tmp_path: Path, code: str) -> None:
    world = _World(tmp_path)
    refusing = _refusing(world, code)
    typed = await world.arm_typed()
    from test_events_pr_watch import _event
    from test_kirocrew_watch_observation import facts

    await world.source.on_page(typed, [_event(1, facts(failed=("test",)))], "c1", False)
    await _sent(world.source)
    assert refusing.refused == 1
    assert world.row(typed)["health"] == HEALTH_GONE, "not two hours later"
    [stopped] = world.stopped
    assert stopped.outcome is MonitorOutcome.TARGET_UNAVAILABLE
    assert stopped.stopped_reason == MONITOR_STOP_SESSION_UNAVAILABLE


@pytest.mark.asyncio
async def test_a_gated_wake_refused_for_good_retries_and_stands_down(tmp_path: Path) -> None:
    world = _World(tmp_path)
    refusing = _refusing(world)
    gated = await world.arm_gated()
    for n in range(1, pr_watch_gated.FAILED_TURNS_STANDDOWN + 1):
        world.wall[0] += 60
        await world.source.on_page(gated, [], f"c{n}", False)
        await _sent(world.source)
        assert refusing.refused == n, "each tick retries the refused wake at once"
        if n < pr_watch_gated.FAILED_TURNS_STANDDOWN:
            assert FLIGHT not in world.row(gated)["state"], "no two-hour wait"
            assert world.loop(gated).cycle_count == 0, "a refused wake charges nothing"
    assert world.row(gated)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.SESSION_START_FAILURE_REASON


async def _started(world: _World) -> None:
    """Bind the world's source and start it, so it has read every row."""
    await world.bind()
    await world.source.start()


def _row_of(world: _World, row_id: str, occurrence: str) -> Row:
    [event] = [e for e in world.inbox.events if e["id"] == f"evt_{row_id}_{occurrence}"]
    return Row(f"d-{event['id']}", "crew", event, True)


@pytest.mark.asyncio
async def test_a_watch_wake_is_held_only_while_it_is_its_rows_wake_in_flight(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    await _started(world)
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    row = _row_of(world, gated, occurrence)
    assert watch_wake(row) == (gated, occurrence)
    assert resource_held(row, SESSION) is True
    # The row ends while the wake still waits in a busy chat: dropped, with no turn.
    assert await world.source.cancel(SESSION, ADDRESS, gated)
    assert resource_held(row, SESSION) is False


@pytest.mark.asyncio
async def test_a_wake_queued_when_the_budget_stops_the_row_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    world = _World(tmp_path)
    clock = ManualClock(world.wall[0])  # The budget's first anchor reads this wall.
    clock.install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    await _started(world)
    gated = await world.arm_gated(max_runtime_secs=600)
    occurrence = await world.wake_gated(gated)
    row = _row_of(world, gated, occurrence)
    clock.advance(900)
    awake[0] += 900
    world.wall[0] += 900
    await world.source.on_page(gated, [], "c-late", False)
    assert world.stopped[-1].stopped_reason == pr_watch_gated.RUNTIME_BUDGET_REASON
    assert resource_held(row, SESSION) is False, "the stop notice is the last word"


@pytest.mark.asyncio
async def test_a_wake_a_newer_wake_replaced_is_dropped(tmp_path: Path) -> None:
    from kiro_crew.monitoring.models import MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS

    world = _World(tmp_path)
    await _started(world)
    gated = await world.arm_gated()
    first = await world.wake_gated(gated)
    # No turn takes it before the completion deadline: the next tick sends a new wake.
    second = await world.wake_gated(gated, after=MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS + 60)
    assert second != first
    assert resource_held(_row_of(world, gated, first), SESSION) is False, "not twice"
    assert resource_held(_row_of(world, gated, second), SESSION) is True


@pytest.mark.asyncio
async def test_a_wake_after_a_restart_is_held_and_unknown_with_no_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_events_watch_turn_limits import _restart

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    _restart(monkeypatch, "second")
    from kiro_crew.dashboard import mcp_wake_held

    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    assert watch_wake_held(gated, occurrence) is None, "no source yet: the wake waits"
    world.source = world.start()
    await world.bind()
    assert watch_wake_held(gated, occurrence) is None, "rows not read yet: it waits"
    await world.source.start()
    assert watch_wake_held(gated, occurrence) is True, "seeded from the stored rows"
    assert watch_wake_held("evs_ffffffffffff", "g1") is False, "a row not stored is gone"


def test_with_no_source_the_config_in_force_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [])
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    assert watch_wake_held("evs_0123456789ab", "g1") is True, "no config loaded: Event is off"
    cfg = KiroCrewConfig()
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
    assert watch_wake_held("evs_0123456789ab", "g1") is True, "off by default: runs as on main"
    cfg.mcp_gateway.event_subscriptions.enabled = True
    assert watch_wake_held("evs_0123456789ab", "g1") is None, "on with no source: it waits"


def test_a_source_that_cannot_answer_leaves_the_wake_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    def broken(row_id: str, occurrence: str) -> bool:
        raise OSError("store unreadable")

    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [SimpleNamespace(wake_live=broken)])
    assert watch_wake_held("evs_0123456789ab", "g1") is None, "an error never drops it"
    monkeypatch.setattr(
        mcp_watch_turns, "_SOURCE", [SimpleNamespace(wake_live=lambda row, occ: None)]
    )
    assert watch_wake_held("evs_0123456789ab", "g1") is None, "not seeded: it waits"


def test_only_a_signed_watch_wake_is_a_watch_wake() -> None:
    from kiro_crew.events.api import TYPE_MATCH

    event = {
        "id": "evt_evs_0123456789ab_g1_2_3",
        "type": TYPE_MATCH,
        "data": {"payload": {"watch": "evs_0123456789ab"}},
    }
    assert watch_wake(Row("d", "crew", event, True)) == ("evs_0123456789ab", "g1_2_3")
    assert watch_wake(Row("d", "crew", event, None)) is None, "unsigned"
    notice = {**event, "id": "evt_evs_0123456789ab_gone_4", "data": {"payload": {"notice": "gone"}}}
    assert watch_wake(Row("d", "crew", notice, True)) is None, "a row's notice is delivered"
    other = {**event, "data": {"payload": {"watch": "evs_ffffffffffff"}}}
    assert watch_wake(Row("d", "crew", other, True)) is None, "the id names another row"


# -- what counts as a failed wake turn ------------------------------------------------


async def _wake_turn_ends(
    world: _World, row_id: str, *, stop: str, cause: str = "", landed: bool = False
) -> None:
    """One wake of *row_id* runs as a turn that ends with *stop*, its cause told by the
    chat turn's exception arm (``slot._last_turn_cause``; ``error`` is a death, cause
    ``failed``). With *landed*, the turn then reaches the runner's landed branch, which
    tells ``mcp_watch_turns.landed`` after the turn marker is retired."""
    from test_events_watch_turn_limits import _settled, _slot, _took

    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    slot._last_stop_reason = stop
    slot._last_turn_cause = cause or ("failed" if stop == "error" else "")
    mcp_watch_turns.retired(slot)
    if landed:
        await mcp_watch_turns.landed(slot)
    await _settled()


async def _person_lands(slot: Any) -> None:
    """A person's own turn lands in *slot*'s chat."""
    await mcp_watch_turns.admitted(slot, {"meta": {}})
    mcp_watch_turns.retired(slot)
    await mcp_watch_turns.landed(slot)


_REDS = [0]


def _red_again(world: _World) -> None:
    """The next reading names a check failing that no wake has shown yet."""
    from test_monitor_start_events import _reading

    from kiro_crew.probes import gh_pr

    _REDS[0] += 1
    check = gh_pr.CheckRow(f"CI / T{_REDS[0]}", "T", "failing", "2026-09-25T01:00:00Z")
    world.forge.readings[:] = [_reading(checks=(check,))] * 4


@pytest.mark.asyncio
async def test_a_refused_wake_turn_stops_the_watch_as_model_refused(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn_ends(world, gated, stop="refusal", cause="model_refused")
    assert world.row(gated)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.MODEL_REFUSED_REASON


@pytest.mark.asyncio
async def test_a_spent_usage_limit_stands_the_watch_down_at_once(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn_ends(world, gated, stop="error", cause="usage_limit")
    assert world.row(gated)["health"] == HEALTH_GONE, "not after five failed turns"
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON


@pytest.mark.asyncio
async def test_start_failures_stand_down_apart_and_a_landed_turn_clears_them(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    await _started(world)  # Its rows read, so a landing reaches them.
    gated = await world.arm_gated()
    for n in range(1, pr_watch_gated.FAILED_TURNS_STANDDOWN):
        _red_again(world)
        await _wake_turn_ends(world, gated, stop="error", cause="start_failure")
        assert world.loop(gated).consecutive_start_failures == n
        assert world.loop(gated).consecutive_failed_cycles == 0, "its own streak"
    _red_again(world)
    await _wake_turn_ends(world, gated, stop="end_turn", landed=True)
    assert world.loop(gated).consecutive_start_failures == 0, "a landed turn clears it"
    for _ in range(pr_watch_gated.FAILED_TURNS_STANDDOWN):
        _red_again(world)
        await _wake_turn_ends(world, gated, stop="error", cause="start_failure")
    assert world.stopped[-1].stopped_reason == pr_watch_gated.SESSION_START_FAILURE_REASON


@pytest.mark.asyncio
async def test_any_landed_turn_in_the_chat_clears_the_failure_streak(tmp_path: Path) -> None:
    from test_events_watch_turn_limits import _slot

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn_ends(world, gated, stop="error")
    assert world.loop(gated).consecutive_failed_cycles == 1
    await _person_lands(_slot(generation=99))  # A person's own turn in that chat lands.
    from kiro_crew.testing.wait import async_wait_until

    await async_wait_until(lambda: world.loop(gated).consecutive_failed_cycles == 0)


def test_a_turn_tells_its_cause_whatever_turn_it_is() -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn.model_fallback import _record_refused_cycle
    from kiro_crew.dashboard.chat_turn.recovery import cycle_failure_kind

    assert cycle_failure_kind(SimpleNamespace(session_start_failed=True)) == "start_failure"
    assert cycle_failure_kind(SimpleNamespace(session_start_died=True)) == "start_failure"
    assert cycle_failure_kind(SimpleNamespace(usage_limit=True)) == "usage_limit"
    assert cycle_failure_kind(RuntimeError("boom")) == "failed", "it reached a session and died"
    from kiro_crew.agent_capabilities import CapabilityError
    from kiro_crew.memory_startup import MemoryStartupUnavailable

    memory = {"code": "memory_unavailable"}  # The row meta the terminal arm resolves.
    assert (
        cycle_failure_kind(MemoryStartupUnavailable("x"), memory) == ""
    ), "a fault before dispatch"
    changed = {"code": "materialization_changed"}
    assert cycle_failure_kind(CapabilityError("materialization_changed"), changed) == ""
    slot = SimpleNamespace(_last_turn_cause="")
    turn = SimpleNamespace(
        slot=slot, _directive_loop_gen=0, _directive_loop_id="", _directive_self_wake=False
    )
    _record_refused_cycle(turn)  # A wake turn is no loop's own cycle.
    assert slot._last_turn_cause == "model_refused"


# -- a live wake is never dropped -----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("noted", ["missing", "old"])
async def test_the_sender_notes_the_stored_flight_before_it_sends_the_wake(
    tmp_path: Path, noted: str
) -> None:
    """The page's write landed and its noting was cut off (a cancelled poll): the sender,
    which reads the stored row before it sends, puts the flight right."""
    world = _World(tmp_path)
    await _started(world)
    gated = await world.arm_gated()
    sends: list[str] = []
    send_soon = world.source._send_soon
    world.source._send_soon = sends.append  # type: ignore[method-assign,assignment]
    world.wall[0] += 120
    await world.source.on_page(gated, _change(), "c-cut", False)
    occurrence = world.occurrence(gated)
    if noted == "missing":
        world.source._flights.pop(gated)
    else:
        world.source._flights[gated] = ("g-old", "chat-1", False)
    assert watch_wake_held(gated, occurrence) is False, "as a cut-off note would leave it"
    world.source._send_soon = send_soon  # type: ignore[method-assign]
    world.source._send_soon(gated)
    await _sent(world.source)
    assert watch_wake_held(gated, occurrence) is True
    assert resource_held(_row_of(world, gated, occurrence), SESSION) is True


@pytest.mark.asyncio
async def test_a_row_taken_back_leaves_no_flight(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await _started(world)
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    world.source._flights[gated] = (occurrence, "chat-1", True)
    async with world.source._lock(gated):
        await world.source._take_back(gated, None)  # A subscribe undone: the row is deleted.
    assert gated not in world.source._flights
    assert watch_wake_held(gated, occurrence) is False
    assert world.source.wakes("chat-1") is False


@pytest.mark.parametrize(
    "disposition", [MonitorActionDisposition.CANCELLATION, MonitorActionDisposition.APPROVAL_STALL]
)
@pytest.mark.parametrize("cause", ["model_refused", "usage_limit", "start_failure"])
def test_a_cause_counts_only_on_a_failed_turn(disposition: Any, cause: str) -> None:
    from test_monitor_start_events import RED, _Forge, _page, _reading, _state

    step = asyncio.run(_page(_state(), _Forge(_reading(checks=RED)), at=1_800_000_060.0))
    occurrence = step.state[FLIGHT]["occurrence"]
    started = pr_watch_gated.turn_started(step.state, occurrence, ADDRESS, now=1_800_000_061.0)
    ended = pr_watch_gated.turn_ended(
        started.state, ADDRESS, disposition, occurrence=occurrence, now=1_800_000_062.0, cause=cause
    )
    assert ended.stopped is None, "a stopped or held turn counts neither way"
    loop = pr_watch_gated._loop_of(ended.state)
    assert loop is not None
    assert (loop.consecutive_failed_cycles, loop.consecutive_start_failures) == (0, 0)


@pytest.mark.asyncio
async def test_a_refused_gated_wake_retries_at_the_cadence_not_at_every_poll(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    refusing = _refusing(world)
    gated = await world.arm_gated()
    await world.source.on_page(gated, [], "c1", False)
    await _sent(world.source)
    assert refusing.refused == 1
    await world.source.on_page(gated, [], "c2", False)  # A quiet poll inside the cadence.
    await _sent(world.source)
    assert refusing.refused == 1, "the quiet poll waits for the cadence"
    world.wall[0] += 60
    await world.source.on_page(gated, [], "c3", False)
    await _sent(world.source)
    assert refusing.refused == 2


@pytest.mark.asyncio
async def test_a_landed_turn_of_another_conversation_in_the_tab_clears_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from test_events_watch_turn_limits import _slot

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn_ends(world, gated, stop="error")
    assert world.loop(gated).consecutive_failed_cycles == 1
    # The tab shows another saved conversation now; a turn lands there.
    monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:other")
    )
    await _person_lands(_slot(generation=77))
    await mcp_watch_turns.flush()
    assert world.loop(gated).consecutive_failed_cycles == 1, "not that conversation's watch"


def test_five_failed_starts_are_told_in_their_own_words() -> None:
    from types import SimpleNamespace

    notes: list[tuple[Any, ...]] = []
    state = SimpleNamespace(notify=lambda *args, **kw: notes.append((args, kw)))
    expired: list[Any] = []
    orch = SimpleNamespace(dashboard_state=state, _notify_nudge_expired=expired.append)
    told = mcp_watch_turns.stop_notice(orch)
    monitor = SimpleNamespace(stopped_reason=pr_watch_gated.SESSION_START_FAILURE_REASON)
    row = {"id": "evs_1", "state": {"slot": "chat-1", "policy": "gated", "loop": {}}}
    asyncio.run(told(row, monitor))
    assert expired == [], "not the loop's cycle-cap words"
    [(args, kw)] = notes
    assert "could not start a turn" in args[1] and kw["channel"] == "system.monitor"
    assert kw["waits_on_person"] is True, "the watch stays stopped until someone arms it"
    assert kw["meta"]["loop_waits"] == "chat-1", "settled as the loop's other stop notices are"


def test_a_kept_end_keeps_its_cause_beside_three_totals(tmp_path: Path) -> None:
    turn = mcp_watch_turns._turn([("evs_1", "w1")], ADDRESS, (0, 0))
    turn["end"] = (MonitorActionDisposition.FAILURE, 5, 6, "usage_limit")
    record = mcp_watch_turns._record(turn)
    assert record is not None and record["end"] == ["failure", 5, 6]
    assert record["cause"] == "usage_limit", "a field an older reader passes over"
    path = tmp_path / "ends.jsonl"
    mcp_watch_turns._write_ends(path, [record])
    [read] = mcp_watch_turns._read_ends(path)
    assert read["end"] == turn["end"]
