"""Pull request watches on MCP events seen and changed through the auto-nudge service.

``autonudge_service.event_bridge`` shows each watch row as the loop every reader knows,
and ``events.watch_controls`` makes each change a step stored by the row's own writer. A
real ``events.db`` holds the rows (the world of ``test_events_watch_turn_limits``); the
service is a stand-in that holds the bridge table and counts what it is told.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_events_mcp_source import _sent
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    GATED_PR,
    SESSION,
    SLOT,
    TYPED_PR,
    _gated_defaults,
    _World,
)

from kiro_crew.autonudge_service import event_bridge
from kiro_crew.autonudge_service.model import NudgeLoop, is_structured_monitor_loop
from kiro_crew.channel_host.wake_batch import Row, resource_held
from kiro_crew.events import pr_watch_gated, watch_controls
from kiro_crew.events.api import HEALTH_GONE, SOURCE_WATCH
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.monitoring.models import MONITOR_STOP_AGENT, MONITOR_STOP_USER, MonitorOutcome
from kiro_crew.testing.wait import async_wait_until


class _Service:
    """What the bridge reads of ``AutoNudgeService``: its table, its own loops by slot,
    and its observers."""

    def __init__(self) -> None:
        self._bridges: list[Any] = []
        self.own: dict[str, NudgeLoop] = {}
        self.told: list[tuple[str, NudgeLoop | None]] = []
        self._observers: list[Any] = []

    def _find_by_slot(self, slot_key: str) -> NudgeLoop | None:
        return self.own.get(slot_key)

    def get_by_slot(self, slot_key: str, *, events: bool = False) -> NudgeLoop | None:
        own = self.own.get(slot_key)
        if own is not None or not events:
            return own
        return next((b.by_slot(slot_key) for b in self._bridges if b.by_slot(slot_key)), None)

    _inflight_adds: set = set()

    def _emit(self, event: str, loop: NudgeLoop | None) -> None:
        self.told.append((event, loop))
        for cb in self._observers:
            cb(event, loop)

    def subscribe(self, cb: Any) -> None:
        self._observers.append(cb)


async def _bound(world: _World, svc: _Service | None = None) -> tuple[_Service, Any]:
    svc = svc or _Service()
    bridge = await event_bridge.bind(svc, world.source)  # type: ignore[arg-type]
    assert bridge is not None
    bridge._find = lambda: world.source
    return svc, bridge


def _reread(world: _World, bridge: Any) -> None:
    """What the source's write hooks tell the bridge: every row as stored now."""
    bridge.seed(world.source._events.rows_of_kind(SOURCE_WATCH))


def _row_of(world: _World, row_id: str, occurrence: str) -> Row:
    [event] = [e for e in world.inbox.events if e["id"] == f"evt_{row_id}_{occurrence}"]
    return Row(f"d-{event['id']}", "crew", event, True)


# -- the view -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_typed_row_reads_as_a_structured_monitor(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    _, bridge = await _bound(world)
    view = bridge.by_id(typed)
    assert view is not None and is_structured_monitor_loop(view)
    cadence = world.watch(typed).cadence_secs
    assert (view.id, view.slot_key, view.idle_secs, view.active) == (typed, SLOT, cadence, True)
    assert bridge.target(typed) == TYPED_PR
    assert bridge.by_slot(SLOT) == view
    assert bridge.views() == [view]


@pytest.mark.asyncio
async def test_a_gated_row_reads_as_a_gated_loop(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated(max_cycles=4)
    _, bridge = await _bound(world)
    view = bridge.by_id(gated)
    assert view is not None and view.gate and not is_structured_monitor_loop(view)
    assert (view.max_cycles, view.cycle_count, view.active) == (4, 0, True)
    assert view.message == world.loop(gated).message
    assert bridge.target(gated) == GATED_PR


@pytest.mark.asyncio
async def test_a_row_with_no_chat_is_skipped(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    row = world.row(typed)
    state = {k: v for k, v in row["state"].items() if k != "slot"}
    world.source._events.set_state(typed, state)
    _, bridge = await _bound(world)
    assert bridge.by_id(typed) is None and bridge.views() == [] and bridge.by_slot(SLOT) is None


# -- typed: stop, update, clear -------------------------------------------------------


@pytest.mark.asyncio
async def test_a_typed_stop_is_kept_and_its_queued_wake_gets_no_turn(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    typed = await world.arm_typed()
    occurrence = await world.wake_typed(typed)
    queued = _row_of(world, typed, occurrence)
    assert resource_held(queued, SESSION) is True
    _, bridge = await _bound(world)
    stopped = await bridge.stop_monitor(typed, by_agent=True, reason="done")
    assert stopped is not None and not stopped.active
    assert stopped.monitor.outcome is MonitorOutcome.USER_STOP
    assert stopped.monitor.stopped_reason == MONITOR_STOP_AGENT
    assert world.row(typed)["health"] == HEALTH_GONE, "kept for inspection, not deleted"
    assert resource_held(queued, SESSION) is False, "the queued wake is dropped"
    # A late page of the stopped row wakes nothing and does not bring it back.
    sent = len(world.inbox.events)
    await world.source.on_page(typed, [], "c-late", False)
    await _sent(world.source)
    assert len(world.inbox.events) == sent and world.row(typed)["health"] == HEALTH_GONE
    assert await bridge.stop_monitor(typed, by_agent=True) is not None
    assert world.watch(typed).stopped_reason == MONITOR_STOP_AGENT, "a stopped row stays as it was"


@pytest.mark.asyncio
async def test_a_typed_update_takes_the_interval_and_the_row_stays_one(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed(interval=60)
    digest = world.row(typed)["source"]["digest"]
    _, bridge = await _bound(world)
    view = await bridge.update_monitor(
        typed, cadence_secs=300, budget_patch={"max_agent_turns": 3}, wake_instructions=" go "
    )
    assert view is not None and view.idle_secs == 300
    row = world.row(typed)
    assert row["source"]["arguments"]["interval_secs"] == 300, "the server reads the new one"
    assert row["source"]["digest"] == digest, "same row: its wake count stays"
    assert world.watch(typed).budgets.max_agent_turns == 3
    assert world.watch(typed).wake_instructions == "go"
    assert world.holder.polls[typed][1]["interval_secs"] == 300
    with pytest.raises(ValueError, match="unknown structured monitor budget"):
        await bridge.update_monitor(typed, budget_patch={"max_wakes": 1})


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["wake_instructions", "message", "judge brief"])
async def test_a_watch_edit_never_stores_a_credential(tmp_path: Path, field: str) -> None:
    """Each text a person edits on a watch is redacted before the row stores it, as the
    arm redacts it: a typed watch's wake instructions, a gated watch's message and its
    judge brief."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic(seed=23)
    world = _World(tmp_path)
    if field == "wake_instructions":
        row_id = await world.arm_typed()
        _, bridge = await _bound(world)
        await bridge.update_monitor(row_id, wake_instructions=f"push with {secret} now")
        stored = world.watch(row_id).wake_instructions
    else:
        row_id = await world.arm_gated()
        _, bridge = await _bound(world)
        if field == "message":
            await bridge.update(row_id, {"message": f"deploy with {secret} now"})
            stored = world.loop(row_id).message
        else:
            await bridge.update(row_id, {"judge": {"wake_when": f"when {secret} leaks"}})
            stored = str(world.loop(row_id).judge.get("wake_when"))
    assert secret not in stored and secret not in str(world.row(row_id)["state"])
    assert "[REDACTED" in stored, "the redaction ran"


@pytest.mark.asyncio
async def test_clear_deletes_only_a_stopped_typed_row(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    _, bridge = await _bound(world)
    assert await bridge.clear(typed) is False, "a running watch is stopped first"
    await bridge.stop_monitor(typed, by_agent=False)
    _reread(world, bridge)
    assert bridge.by_id(typed).monitor.stopped_reason == MONITOR_STOP_USER
    assert await bridge.clear(typed) is True
    assert world.source._events.get(typed) is None


# -- gated: pause, resume, edit, run now, delete ---------------------------------------


@pytest.mark.asyncio
async def test_pause_sends_no_wake_and_resume_ticks_at_the_next_page(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated()
    _, bridge = await _bound(world)
    paused = await bridge.update(gated, {"active": False})
    assert paused is not None and not paused.active
    assert paused.stopped_reason == watch_controls.MANUAL_STOP_REASON
    resumed = await bridge.update(gated, {"active": True})
    assert resumed is not None and resumed.active and resumed.stopped_reason == ""
    assert not pr_watch_gated.is_paused(world.row(gated)["state"])
    assert world.row(gated)["state"][pr_watch_gated.LAST_TICK] == 0, "the next page ticks"


def test_resume_with_a_fresh_run_resets_only_a_spent_cap() -> None:
    from test_monitor_start_events import _state

    state = _state(max_cycles=2)
    state["loop"]["cycle_count"] = 2
    paused = watch_controls.gated_paused(state, now=100.0)
    assert paused is not None
    kept = watch_controls.gated_resumed(paused.state, fresh_run=False, now=200.0)
    assert kept is not None and kept.state["loop"]["cycle_count"] == 2
    import time

    # A fresh run re-anchors at the wall clock, as ``mutations.update`` stamps it.
    fresh = watch_controls.gated_resumed(paused.state, fresh_run=True, now=time.time())
    assert fresh is not None and fresh.state["loop"]["cycle_count"] == 0


@pytest.mark.asyncio
async def test_a_gated_edit_refuses_a_cap_already_spent(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated(max_cycles=5)
    occurrence = await world.wake_gated(gated)
    pr_step = pr_watch_gated.turn_started(world.row(gated)["state"], occurrence, ADDRESS, now=1.0)
    world.source._events.set_state(gated, pr_step.state)
    _, bridge = await _bound(world)
    with pytest.raises(ValueError, match="at or below the 1 cycles"):
        await bridge.update(gated, {"max_cycles": 1})
    with pytest.raises(ValueError, match="banner"):
        await bridge.update(gated, {"banner": "hi"})
    view = await bridge.update(gated, {"max_cycles": 9, "idle_secs": 120, "message": "look"})
    assert (view.max_cycles, view.idle_secs, view.message) == (9, 120, "look")


@pytest.mark.asyncio
async def test_run_now_sends_one_wake_and_refuses_a_second(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated()
    _, bridge = await _bound(world)
    view, why, status = await bridge.fire_now(gated)
    assert (why, status) == ("", 200) and view is not None
    await _sent(world.source)
    assert FLIGHT in world.row(gated)["state"]
    assert len([e for e in world.inbox.events if gated in e["id"]]) == 1
    assert (await bridge.fire_now(gated))[1:] == ("loop is already firing", 409)
    await bridge.update(gated, {"active": False})
    assert (await bridge.fire_now(gated))[2] == 409


@pytest.mark.asyncio
async def test_a_gated_stop_deletes_the_row_and_its_queued_wake_gets_no_turn(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    queued = _row_of(world, gated, occurrence)
    _, bridge = await _bound(world)
    assert await bridge.stop_monitor(gated, by_agent=True) is not None
    assert world.source._events.get(gated) is None
    assert resource_held(queued, SESSION) is False


@pytest.mark.asyncio
async def test_a_poll_and_a_stop_on_one_row_never_bring_it_back(tmp_path: Path) -> None:
    import asyncio

    world = _World(tmp_path)
    gated = await world.arm_typed()
    _, bridge = await _bound(world)
    page = world.source.on_page(gated, [], "c-x", False)
    await asyncio.gather(page, bridge.stop_monitor(gated, by_agent=False))
    await _sent(world.source)
    assert world.row(gated)["health"] == HEALTH_GONE
    assert world.watch(gated).outcome is MonitorOutcome.USER_STOP


# -- the copy and what is told --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_write_leaves_the_row_and_the_copy_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated()
    _, bridge = await _bound(world)
    before = bridge.by_id(gated)

    def broken(*_args: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(world.source._events, "take", broken)
    with pytest.raises(OSError):
        await bridge.update(gated, {"active": False})
    assert bridge.by_id(gated) == before
    assert not pr_watch_gated.is_paused(world.row(gated)["state"])


@pytest.mark.asyncio
async def test_changes_are_told_unless_the_chat_has_its_own_loop(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated()
    svc, bridge = await _bound(world)
    assert [e for e, _ in svc.told] == ["updated"]
    svc.told.clear()
    bridge.changed(world.row(gated))
    assert [e for e, _ in svc.told] == ["updated"]
    svc.told.clear()
    svc.own[SLOT] = NudgeLoop(id="own1", slot_key=SLOT, message="m")
    bridge.changed(world.row(gated))
    assert svc.told == [], "the chat's own loop is what its popover shows"
    # Once the own loop is removed, the Event watch is shown without a reload.
    del svc.own[SLOT]
    svc._emit("removed", NudgeLoop(id="own1", slot_key=SLOT, message="m"))
    assert [(e, v.id) for e, v in svc.told if v is not None][-1] == ("updated", gated)
    svc.told.clear()
    bridge.gone(gated)
    assert [(e, v.id) for e, v in svc.told if v is not None] == [("removed", gated)]
    assert bridge.by_id(gated) is None


@pytest.mark.asyncio
async def test_both_engines_in_one_chat(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated()
    svc, bridge = await _bound(world)
    svc.own[SLOT] = NudgeLoop(id="own1", slot_key=SLOT, message="m")
    line = event_bridge.other_line(svc, SLOT)  # type: ignore[arg-type]
    assert gated in line and GATED_PR in line and f'cancel(id: "{gated}")' in line
    assert event_bridge.other_line(svc, SLOT, acted_on=gated) == ""  # type: ignore[arg-type]
    assert event_bridge.other_summary(svc, SLOT) == {  # type: ignore[arg-type]
        "id": gated,
        "target": GATED_PR,
        "watch": "gated",
        "active": True,
    }
    del svc.own[SLOT]
    assert event_bridge.other_summary(svc, SLOT) is None  # type: ignore[arg-type]


def test_a_retire_never_replaces_an_event_watch() -> None:
    assert event_bridge.EventBridge.holds_slot is False


def test_unread_watches_are_never_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import mcp_wake_held

    """Loading only while a source is bound and its rows unread, which ends; with none
    bound the answer says they are not running, never "try again" without end, and never
    "none"."""
    svc = _Service()
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: False)
    assert event_bridge.loading_note(svc) == "", "off: no watch on MCP events runs"  # type: ignore[arg-type]
    assert not event_bridge.unread(svc)
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    not_running = event_bridge.NOT_RUNNING_NOTE
    assert event_bridge.loading_note(svc) == not_running  # type: ignore[arg-type]
    assert event_bridge.unread(svc), "what a person stopped is not known either"
    bridge = event_bridge.EventBridge(svc)  # type: ignore[arg-type]
    svc._bridges.append(bridge)
    assert event_bridge.loading_note(svc) == not_running  # type: ignore[arg-type]
    bridge.binding = object()  # A source bound, its rows being read.
    assert event_bridge.loading_note(svc) == event_bridge.LOADING_NOTE  # type: ignore[arg-type]
    bridge.seed([])
    assert event_bridge.loading_note(svc) == ""  # type: ignore[arg-type]
    assert not event_bridge.unread(svc)
    bridge.unbound()
    assert event_bridge.loading_note(svc) == not_running  # type: ignore[arg-type]
    assert event_bridge.unread(svc)


# -- monitor_inspect beside the chat's own loop -----------------------------------------


class _ReadService(_Service):
    def get_by_slot(self, slot_key: str, *, events: bool = False) -> NudgeLoop | None:
        own = self._find_by_slot(slot_key)
        if own is not None or not events:
            return own
        return next((b.by_slot(slot_key) for b in self._bridges if b.by_slot(slot_key)), None)


async def _inspect(monkeypatch: pytest.MonkeyPatch, svc: _ReadService) -> dict[str, Any]:
    from test_autonudge_handlers_cov80 import _body, _mk

    from kiro_crew.dashboard.handlers import autonudge as h

    monkeypatch.setattr(h, "_autonudge_get", lambda: svc)
    monkeypatch.setattr(h, "sel", lambda: MagicMock())
    request = _mk(
        "GET",
        "/api/autonudge/session-monitor",
        headers={"X-Session-Key": f"dashboard:{SLOT}"},
        internal_auth=True,
    )
    return dict(_body(await h.api_session_monitor_get(request)))


@pytest.mark.asyncio
async def test_inspect_reads_the_own_loop_as_before_and_names_the_event_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import mcp_wake_held

    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    own = NudgeLoop(id="own1", slot_key=SLOT, message="m", idle_secs=60)
    alone = _ReadService()
    alone.own[SLOT] = own
    before = await _inspect(monkeypatch, alone)
    world = _World(tmp_path)
    gated = await world.arm_gated()
    both, _ = await _bound(world, _ReadService())
    both.own[SLOT] = own
    after = await _inspect(monkeypatch, both)  # type: ignore[arg-type]
    beside = after.pop("event_watch")
    assert after == before, "the own loop's reading is unchanged"
    assert beside == {"id": gated, "target": GATED_PR, "watch": "gated", "active": True}
    del both.own[SLOT]
    only = await _inspect(monkeypatch, both)  # type: ignore[arg-type]
    assert only["autonudge_loop"]["id"] == gated and "event_watch" not in only


@pytest.mark.asyncio
async def test_inspect_says_loading_rather_than_nothing_armed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import mcp_wake_held

    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: False)
    off = await _inspect(monkeypatch, _ReadService())
    assert off == {"enabled": True, "monitor": None, "autonudge_loop": None}
    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    never = await _inspect(monkeypatch, _ReadService())
    assert never == {**off, "event_watches_unavailable": True}, "no source: not running"
    reading = _ReadService()
    bridge = event_bridge.EventBridge(reading)  # type: ignore[arg-type]
    reading._bridges.append(bridge)
    bridge.binding = object()
    starting = await _inspect(monkeypatch, reading)
    assert starting == {**off, "event_watches_loading": True}


@pytest.mark.asyncio
async def test_another_chats_session_reads_nothing_of_this_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_autonudge_handlers_cov80 import _body, _mk

    from kiro_crew.dashboard import mcp_wake_held
    from kiro_crew.dashboard.handlers import autonudge as h

    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    world = _World(tmp_path)
    await world.arm_gated()
    svc, _ = await _bound(world, _ReadService())
    monkeypatch.setattr(h, "_autonudge_get", lambda: svc)
    monkeypatch.setattr(h, "sel", lambda: MagicMock())
    request = _mk(
        "GET",
        "/api/autonudge/session-monitor",
        headers={"X-Session-Key": "dashboard:chat-9-999"},
        internal_auth=True,
    )
    payload = _body(await h.api_session_monitor_get(request))
    assert payload == {"enabled": True, "monitor": None, "autonudge_loop": None}


# -- a change, a merge while paused (points 1 and 2) -------------------------------------
#
# Main: a paused loop has no timer, so nothing is read while it is paused. Resume revives it
# (``mutations.update``) with its judge state kept, and its next tick reads the pull request
# against the reading last delivered: a change that came while paused is told once, at that
# tick; a merge or close gives the final ``[monitor finished]`` turn there. A row does the
# same: paused, its pages tick nothing; resumed, its next page ticks and reads.


@pytest.mark.asyncio
async def test_a_change_while_paused_is_told_once_on_resume() -> None:
    from test_monitor_start_events import RED, _Forge, _page, _reading, _state

    forge = _Forge(_reading(checks=RED))
    paused = watch_controls.gated_paused(_state(), now=100.0)
    assert paused is not None
    quiet = await _page(paused.state, forge, at=200.0)
    assert quiet.wake is None and forge.asked == [], "paused: nothing is read"
    resumed = watch_controls.gated_resumed(paused.state, fresh_run=False, now=300.0)
    assert resumed is not None
    first = await _page(resumed.state, forge, at=400.0, change=False)
    assert first.wake is not None and len(forge.asked) == 1, "told once, at the next tick"


@pytest.mark.asyncio
async def test_a_merge_while_paused_gives_the_final_turn_on_resume() -> None:
    from test_monitor_start_events import _Forge, _page, _reading, _state

    forge = _Forge(_reading(state="MERGED"))
    paused = watch_controls.gated_paused(_state(), now=100.0)
    assert paused is not None
    assert (await _page(paused.state, forge, at=200.0)).wake is None
    resumed = watch_controls.gated_resumed(paused.state, fresh_run=False, now=300.0)
    assert resumed is not None
    final = await _page(resumed.state, forge, at=400.0, change=False)
    assert final.wake is not None and "[monitor finished]" in final.wake["text"]


def test_a_paused_row_is_not_ended_by_its_budget_but_the_paused_time_counts() -> None:
    from test_monitor_start_events import _state

    state = _state(max_runtime_secs=60)
    state["loop"]["created_ts"] = 0.0
    paused = watch_controls.gated_paused(state, now=100.0)
    assert paused is not None
    assert pr_watch_gated.runtime_spent(paused.state) is None, "not ended while paused"
    resumed = watch_controls.gated_resumed(paused.state, fresh_run=False, now=200.0)
    assert resumed is not None
    spent = pr_watch_gated.runtime_spent(resumed.state)
    assert spent is not None, "the paused time counted: the budget is spent on Resume"
    assert spent.stopped.stopped_reason == pr_watch_gated.RUNTIME_BUDGET_REASON
    import time

    # A fresh run re-anchors at the wall clock, as ``mutations.update`` stamps it.
    fresh = watch_controls.gated_resumed(paused.state, fresh_run=True, now=time.time())
    assert fresh is not None and pr_watch_gated.runtime_spent(fresh.state) is None


# -- the source keeps the view (bind, each write, each end) -------------------------------


@pytest.mark.asyncio
async def test_the_source_keeps_the_view_as_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import mcp_watch_turns

    svc = _Service()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    world = _World(tmp_path)
    gated = await world.arm_gated()
    await world.bind()
    bridge = event_bridge.bridge_of(svc)  # type: ignore[arg-type]
    assert bridge is not None and bridge.known and bridge.by_id(gated) is not None
    svc.told.clear()
    await world.wake_gated(gated)
    assert FLIGHT in bridge._rows[gated]["state"], "a write is in the view at once"
    assert [e for e, _ in svc.told][-1] == "updated"
    assert await world.source.cancel(SESSION, ADDRESS, gated)
    assert bridge.by_id(gated) is None, "a deleted row leaves the view"
    assert svc.told[-1][0] == "removed"
    mcp_watch_turns.unbind(world.source)
    assert not bridge.known and bridge.views() == []


@pytest.mark.asyncio
async def test_a_persons_stop_is_not_told_as_an_expiry(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import mcp_watch_turns

    told: list[Any] = []
    orch = SimpleNamespace(_notify_nudge_expired=told.append)
    world = _World(tmp_path)
    typed = await world.arm_typed()
    step = watch_controls.typed_stopped(world.row(typed)["state"], by_agent=False, now=1.0)
    assert step is not None
    await mcp_watch_turns.stop_notice(orch)(world.row(typed), step.stopped)
    assert told == []


# -- review findings on 6f0954303888 ------------------------------------------------------


@pytest.mark.asyncio
async def test_an_ended_watch_refuses_an_edit_and_a_resume(tmp_path: Path) -> None:
    """A refusal is not a commit: an edit or Resume of an ended gated watch raises, never
    answers with the cached view as if it landed."""
    world = _World(tmp_path)
    gated = await world.arm_gated(max_cycles=1)
    _, bridge = await _bound(world)
    row = world.row(gated)
    world.source._events.set_state(gated, {**row["state"], "ended": HEALTH_GONE})
    world.source._events.set_health(gated, HEALTH_GONE, "stopped")
    _reread(world, bridge)
    with pytest.raises(ValueError, match="has ended"):
        await bridge.update(gated, {"max_cycles": 5})
    with pytest.raises(ValueError, match="has ended"):
        await bridge.update(gated, {"active": True})


@pytest.mark.asyncio
async def test_a_persons_stop_over_the_agents_stop_is_recorded(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    _, bridge = await _bound(world)
    await bridge.stop_monitor(typed, by_agent=True)
    _reread(world, bridge)
    assert world.watch(typed).stopped_reason == MONITOR_STOP_AGENT
    await bridge.stop_monitor(typed, by_agent=False)
    assert world.watch(typed).stopped_reason == MONITOR_STOP_USER


@pytest.mark.asyncio
async def test_a_stop_reads_the_row_as_stored_not_the_copy(tmp_path: Path) -> None:
    """The copy still says the agent stopped it, but a Restart armed the row again: the
    person's stop stops the live row, and never answers with a running one."""
    world = _World(tmp_path)
    typed = await world.arm_typed()
    _, bridge = await _bound(world)
    live = world.row(typed)
    await bridge.stop_monitor(typed, by_agent=True)
    _reread(world, bridge)
    assert bridge._ended(typed)
    # Armed again, not yet told.
    world.source._events.set_state(typed, live["state"])
    world.source._events.set_health(typed, live["health"], live.get("reason") or "")
    assert not world.watch(typed).outcome
    view = await bridge.stop_monitor(typed, by_agent=False)
    assert view is not None and not view.active
    assert world.watch(typed).stopped_reason == MONITOR_STOP_USER


@pytest.mark.asyncio
async def test_clear_keeps_a_row_armed_again_meanwhile(tmp_path: Path) -> None:
    """Clear deletes only while the row is still ended, checked under the delete's lock."""
    world = _World(tmp_path)
    typed = await world.arm_typed()
    _, bridge = await _bound(world)
    assert await watch_controls.cleared_if_ended(world.source, typed) is False
    assert world.source._events.get(typed) is not None
    await bridge.stop_monitor(typed, by_agent=False)
    assert await watch_controls.cleared_if_ended(world.source, typed) is True
    assert world.source._events.get(typed) is None


@pytest.mark.asyncio
async def test_run_now_buys_no_turn_past_the_cycle_cap(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated(max_cycles=1)
    state = world.row(gated)["state"]
    state["loop"]["cycle_count"] = 1
    world.source._events.set_state(gated, state)
    _, bridge = await _bound(world)
    view, _why, status = await bridge.fire_now(gated)
    assert view is None and status == 409
    assert FLIGHT not in world.row(gated)["state"]


@pytest.mark.asyncio
async def test_run_now_releases_an_approval_hold_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import mcp_watch_turns

    released: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        mcp_watch_turns,
        "released_by_hand",
        lambda key, *, complete: released.append((key, complete)),
    )
    world = _World(tmp_path)
    gated = await world.arm_gated()
    held = pr_watch_gated.hold(world.row(gated)["state"], now=world.wall[0])
    assert held is not None
    world.source._events.set_state(gated, held.state)
    _, bridge = await _bound(world)
    assert bridge.by_id(gated).approval_stalled
    view, why, status = await bridge.fire_now(gated)
    assert (why, status) == ("", 200) and view is not None
    assert not pr_watch_gated.is_held(world.row(gated)["state"])
    assert released == [(view.slot_key, True)], "the chat's waiting note is read again"


@pytest.mark.asyncio
async def test_run_now_whose_release_is_not_stored_leaves_it_wanted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release Run now could not store in full stays wanted and is tried again, so a
    person's later answer still releases the row; only a complete one drops the chat."""
    from kiro_crew.dashboard import mcp_watch_turns

    tried: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        mcp_watch_turns, "_hold_soon", lambda key, hold, attempt=0: tried.append((key, hold))
    )
    monkeypatch.setattr(mcp_watch_turns, "_withdraw_soon", lambda key, attempt=0: None)
    world = _World(tmp_path)
    gated = await world.arm_gated()
    held = pr_watch_gated.hold(world.row(gated)["state"], now=world.wall[0])
    assert held is not None
    world.source._events.set_state(gated, held.state)
    _, bridge = await _bound(world)
    slot = bridge.by_id(gated).slot_key
    mcp_watch_turns._HELD.add(slot)
    mcp_watch_turns._WANTED[slot] = True

    async def not_stored(_slot: str, *, hold: bool) -> tuple[list[Any], bool]:
        return [], False

    monkeypatch.setattr(world.source, "hold_watches", not_stored)
    _view, _why, status = await bridge.fire_now(gated)
    assert status == 409, "the row is still held: no turn"
    assert slot in mcp_watch_turns._HELD and mcp_watch_turns._WANTED[slot] is False
    assert tried == [(slot, False)], "the release is tried again"
    mcp_watch_turns.released_by_hand(slot, complete=True)
    assert slot not in mcp_watch_turns._HELD and slot not in mcp_watch_turns._WANTED


@pytest.mark.asyncio
async def test_a_watch_the_policy_ended_can_be_cleared(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    row = world.row(typed)
    world.source._events.set_state(typed, {**row["state"], "ended": "denied", "reason": "no"})
    world.source._events.set_health(typed, "denied", "the policy does not let it use it")
    _, bridge = await _bound(world)
    view = bridge.by_id(typed)
    assert view is not None and not view.active and view.monitor.outcome is MonitorOutcome.BLOCKED
    assert await bridge.clear(typed) is True


@pytest.mark.asyncio
async def test_a_stop_is_not_told_as_an_expiry_by_the_view(tmp_path: Path) -> None:
    """The Event source's stop notice is the one producer: the view sends no ``expired``."""
    world = _World(tmp_path)
    gated = await world.arm_gated()
    svc, bridge = await _bound(world)
    row = world.row(gated)
    stopped = pr_watch_gated.ended(row["state"], pr_watch_gated.CYCLE_CAP_REASON)
    bridge.changed({**row, "state": stopped.state, "health": HEALTH_GONE})
    assert "expired" not in [event for event, _ in svc.told]


def test_a_new_message_or_brief_asks_the_judge_again() -> None:
    from test_monitor_start_events import _state

    state = _state()
    state["loop"]["judge_pr_seen"] = {"x": 1}
    state["loop"]["judge_recent_verdicts"] = [{"outcome": "quiet"}]
    state["loop"]["judge_quiet_streak"] = 3
    for patch in ({"message": "something else"}, {"judge": {"wake_when": "a person asks"}}):
        step = watch_controls.gated_edited(state, **patch)
        loop = step.state["loop"]
        assert loop["judge_pr_seen"] == {} and loop["judge_recent_verdicts"] == []
        assert loop["judge_quiet_streak"] == 0
    same = watch_controls.gated_edited(state, max_cycles=9)
    assert same.state["loop"]["judge_pr_seen"] == {"x": 1}, "a bound edit keeps the baseline"


@pytest.mark.asyncio
async def test_a_failed_first_read_is_read_again_at_the_next_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import mcp_watch_turns

    svc = _Service()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    world = _World(tmp_path)
    gated = await world.arm_gated()
    real = world.source._events.rows_of_kind

    def broken(_kind: str) -> list:
        raise OSError("busy")

    monkeypatch.setattr(world.source._events, "rows_of_kind", broken)
    await world.bind()
    bridge = event_bridge.bridge_of(svc)  # type: ignore[arg-type]
    assert bridge is not None and not bridge.known
    monkeypatch.setattr(world.source._events, "rows_of_kind", real)
    await world.wake_gated(gated)
    await async_wait_until(lambda: bridge.known)
    assert bridge.by_id(gated) is not None
    mcp_watch_turns.unbind(world.source)
