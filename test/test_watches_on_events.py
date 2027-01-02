"""``channel_servers.watches_on_events``: the switch, the rows it holds back, the way back.

Off (the default) nothing changes. On with every start fact, an eligible arm goes to the
Event service and its row says so; an old-engine arm in that chat then meets it as one
automation per chat. Off again at a later start, or with a start fact false, each such row
is held before the source resumes it and moves back to the service's own store with its
counts, in three steps a kill between cannot double or lose (``event_way_back``), and with
no Event source at all. An opt-in ``deliver: "events"`` row is never touched.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_quiet_loops as quiet
from test_events_watch_turn_limits import SLOT, _gated_defaults, _World  # noqa: F401

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import event_bridge, event_way_back
from kiro_crew.dashboard import resource_event_sink, watches_on_events
from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

key, home = quiet.key, quiet.home


def _facts(monkeypatch: pytest.MonkeyPatch, *, switch: bool, events_path: bool = True) -> None:
    monkeypatch.setattr(
        watches_on_events,
        "_facts",
        watches_on_events._Facts(switch=switch, events_path=events_path),
    )


def _under_switch(world: _World, row_id: str, *, chat_mode: bool = True) -> None:
    row = world.row(row_id)
    state = {**row["state"], "under_switch": True, "chat_mode": chat_mode}
    world.source._events.set_state(row_id, state)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The way back reads the world's ``events.db`` as a gateway reads its own."""
    path = tmp_path / "events.db"
    monkeypatch.setattr(resource_event_sink, "store_path", lambda _home: path)
    return path


# -- the switch and its start facts -----------------------------------------------------


def test_outside_a_gateway_nothing_routes_and_nothing_moves() -> None:
    assert watches_on_events._facts is None
    assert watches_on_events.routes() is False
    assert watches_on_events.way_back_due() is False


@pytest.mark.parametrize(
    ("switch", "path", "routes", "due"),
    [(False, False, False, True), (True, False, False, True), (True, True, True, False)],
)
def test_each_state_routes_or_moves_back(
    monkeypatch: pytest.MonkeyPatch, switch: bool, path: bool, routes: bool, due: bool
) -> None:
    _facts(monkeypatch, switch=switch, events_path=path)
    assert watches_on_events.routes() is routes
    assert watches_on_events.way_back_due() is due


def test_the_switch_off_reads_no_start_fact(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway with the switch off reads nothing more (no spec or ``mcp.json`` read)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import dev_switches_at_start

    def never(*_a: Any, **_k: Any) -> bool:
        raise AssertionError("read with the switch off")

    monkeypatch.setattr(watches_on_events, "_events_path", never)
    cfg = KiroCrewConfig()
    dev_switches_at_start.record(cfg)
    watches_on_events.record(cfg)
    assert watches_on_events.routes() is False and watches_on_events.way_back_due() is True


def test_a_second_start_in_one_process_reads_its_own_facts() -> None:
    """Each start records its own facts and its way back has not run yet: a second start
    in the same process neither keeps the first start's answer nor its release."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import dev_switches_at_start

    cfg = KiroCrewConfig()
    dev_switches_at_start.record(cfg)
    watches_on_events.record(cfg)
    watches_on_events.way_back_ran()
    assert watches_on_events._ran.get("done") is True
    watches_on_events.record(cfg)
    assert "done" not in watches_on_events._ran, "the second start waits for its own"
    assert watches_on_events._facts is not None and watches_on_events._facts.switch is False


def test_a_start_fact_comes_from_the_config_never_from_a_wait() -> None:
    """With no stub server there is no broker and no source: the fact is false at once."""
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.mcp_gateway.event_subscriptions.enabled = True
    cfg.mcp_gateway.stub_servers = []
    assert watches_on_events._events_path(cfg, no_crons=False) is False


def _switch_on_start(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A start config with the switch on, recorded as the gateway's start."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import dev_switches_at_start

    cfg = KiroCrewConfig()
    cfg.channel_servers.watches_on_events = True
    dev_switches_at_start.record(cfg)
    return cfg


@pytest.mark.parametrize("unreadable", [False, True])
def test_the_switch_on_without_the_event_path_routes_nothing(
    monkeypatch: pytest.MonkeyPatch, unreadable: bool
) -> None:
    """On, a start with no Event path (or a config it cannot read) runs today's engine and
    moves back what the switch armed, with no offer left to read."""
    cfg = _switch_on_start(monkeypatch)
    if unreadable:

        def broken(*_a: Any, **_k: Any) -> bool:
            raise RuntimeError("unreadable")

        monkeypatch.setattr(watches_on_events, "_events_path", broken)
    else:
        cfg.mcp_gateway.stub_servers = []
    watches_on_events.record(cfg)
    assert watches_on_events._facts == watches_on_events._Facts(
        switch=True, events_path=False, offer=False
    )
    assert watches_on_events.routes() is False and watches_on_events.way_back_due() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("offered", "routes"), [(True, True), (False, False), (None, False)])
async def test_the_offer_is_read_once_and_an_unreadable_one_is_not_there(
    monkeypatch: pytest.MonkeyPatch, offered: bool | None, routes: bool
) -> None:
    """The last start fact: offered routes, not offered or unreadable (None) moves back."""

    def offer(_gateway: Any) -> bool:
        if offered is None:
            raise RuntimeError("unreadable")
        return offered

    monkeypatch.setattr(
        watches_on_events,
        "_facts",
        watches_on_events._Facts(switch=True, events_path=True, offer=None),
    )
    monkeypatch.setattr(watches_on_events, "_offered", offer)
    assert watches_on_events.way_back_due() is False, "nothing moves before the offer is read"
    await watches_on_events.read_offer()
    assert watches_on_events.routes() is routes
    assert watches_on_events.way_back_due() is not routes


def test_the_offer_is_the_gateways_own_kirocrew_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_gateway import owned_targets

    offered: list[Any] = []
    monkeypatch.setattr(
        owned_targets,
        "names_to_offer",
        lambda _gw, stubs: offered.append(stubs) or {"kirocrew-watch"},
    )
    assert watches_on_events._offered(SimpleNamespace(stub_servers=["s"])) is True
    monkeypatch.setattr(owned_targets, "names_to_offer", lambda _gw, _stubs: set())
    assert watches_on_events._offered(SimpleNamespace(stub_servers=None)) is False
    assert offered == [("s",)]


@pytest.mark.asyncio
async def test_the_way_back_hook_moves_this_homes_rows_for_this_gateway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[Any, ...]] = []

    async def before_arm(svc: Any, home: Any, orch: Any = None) -> int:
        calls.append((svc, home, orch))
        return 0

    monkeypatch.setattr(event_way_back, "before_arm", before_arm)
    orch, svc = object(), object()
    hook = watches_on_events.way_back_hook(tmp_path, orch)
    assert await hook(svc) == 0
    assert calls == [(svc, tmp_path, orch)]


# -- held before the source resumes it --------------------------------------------------


@pytest.mark.asyncio
async def test_a_due_row_is_held_at_start_and_an_opt_in_row_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    switch_row = await world.arm_typed(60)
    opt_in = await world.arm_typed(120)
    _under_switch(world, switch_row)
    _facts(monkeypatch, switch=False)
    # A restart with the switch off; the gateway hands the switch's check in.
    again = world.start(held_back=watches_on_events.held_back)
    world.holder.polls.clear()
    await again.start()
    await async_wait_until(lambda: opt_in in world.holder.polls)
    assert switch_row not in world.holder.polls, "held: it polls nothing"
    assert again.wake_live(switch_row, "any") is False, "no wake of it is in flight here"
    assert again.wake_in_chat_mode(switch_row, "any", SLOT) is False


def _bindings_on() -> Any:
    """The owner's pins switched on, with a launch read that must never be asked for."""
    from kiro_crew.events.bot_bindings import BotBindings

    async def launch_of(*_a: Any) -> Any:
        raise AssertionError("a switch watch row is never pinned")

    return BotBindings(launch_of, lambda: True)


@pytest.mark.asyncio
@pytest.mark.parametrize("due", [True, False])
async def test_the_bot_pins_neither_hold_nor_free_a_switch_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: bool
) -> None:
    """With the owner's pins on, a switch watch row is not pinned, checked or refused: one
    the way back holds stays held, and one it does not hold polls."""
    world = _World(tmp_path)
    switch_row = await world.arm_typed(60)
    _under_switch(world, switch_row)
    _facts(monkeypatch, switch=not due)
    again = world.start(held_back=watches_on_events.held_back, bindings=_bindings_on())
    world.holder.polls.clear()
    await again.start()
    if due:
        opt_in = await world.arm_typed(120)
        await async_wait_until(lambda: opt_in in world.holder.polls)
        assert switch_row not in world.holder.polls, "held: it polls nothing"
    else:
        await async_wait_until(lambda: switch_row in world.holder.polls)


@pytest.mark.asyncio
async def test_a_source_handed_no_check_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    switch_row = await world.arm_typed(60)
    _under_switch(world, switch_row)
    _facts(monkeypatch, switch=False)
    again = world.start()
    world.holder.polls.clear()
    await again.start()
    await async_wait_until(lambda: switch_row in world.holder.polls)


# -- the way back, at the service's start ------------------------------------------------


def _writes(svc: AutoNudgeService) -> list[dict[str, Any]]:
    """Each store write of *svc* from now on, as the loops it wrote."""
    made: list[dict[str, Any]] = []
    persist = svc._persist_locked

    async def counted(**kw: Any) -> None:
        made.append({lp["id"]: lp for lp in svc._serialize_state()["loops"]})
        await persist(**kw)

    svc._persist_locked = counted  # type: ignore[method-assign]
    return made


def _clock(monkeypatch: pytest.MonkeyPatch, at: float) -> ManualClock:
    """The way back reads its moved rows on one frozen clock, at *at* (the rows' own time)."""
    clock = ManualClock(start=at)
    monkeypatch.setattr(event_way_back, "_now", clock.time)
    return clock


@pytest.mark.asyncio
async def test_with_no_store_file_nothing_is_made(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "no" / "events.db"
    monkeypatch.setattr(resource_event_sink, "store_path", lambda _home: path)
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 0
        assert not path.exists() and not path.parent.exists()
        assert watches_on_events._ran.get("done") is True, "the source may start"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_typed_watch_goes_back_whole_in_one_write(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(90)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    watch = dict(state["watch"])
    watch.update(wake_count=3, agent_turns=2)
    world.source._events.set_state(typed, {**state, "watch": watch})
    target, cadence = world.watch(typed).target, world.watch(typed).cadence_secs
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    writes = _writes(svc)
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        moved = svc.get_by_id(typed)
        assert moved is not None and moved.slot_key == SLOT and moved.active
        assert moved.monitor.target == target and moved.monitor.cadence_secs == cadence
        assert (moved.monitor.wake_count, moved.monitor.agent_turns) == (3, 2), "its counts"
        assert len(writes) == 1 and typed in writes[0], "one store write"
        assert world.source._events.get(typed) is None, "the watch row is gone"
        assert await event_way_back.before_arm(svc, home) == 0, "once"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_paused_held_gated_watch_is_written_paused_with_its_counts(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    """Paused, it is never written active first; an approval hold stays a hold, and the
    pull request stays watched when an edited message names none."""
    from kiro_crew.autonudge_service.model import MANUAL_STOP_REASON

    world = _World(store.parent)
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    state = world.row(gated)["state"]
    loop = {**state[pr_watch_gated.LOOP], "cycle_count": 2, "message": "Tell me."}
    world.source._events.set_state(
        gated,
        {
            **state,
            pr_watch_gated.LOOP: loop,
            pr_watch_gated.PAUSED: {"at": 1.0},
            pr_watch_gated.HELD: {"at": 123.0},
        },
    )
    target = world.watch(gated).target
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    writes = _writes(svc)
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        moved = svc._loops[gated]
        assert moved.gate and moved.cycle_count == 2 and moved.max_cycles == 5
        assert not moved.active and moved.stopped_reason == MANUAL_STOP_REASON
        assert (moved.approval_stalled, moved.approval_stalled_at) == (True, 123.0)
        assert moved.monitor is not None and moved.monitor.target == target
        assert [w[gated]["active"] for w in writes] == [False], "never active on disk"
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["outbox", "inbox", "turn", "ended"])
async def test_a_typed_wake_is_sent_once_waited_on_or_settled(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, where: str
) -> None:
    """A wake no turn took (held for the key in the outbox, or taken by the inbox and not
    started) is a busy claim today's engine sends once; one whose turn started is waited
    on; one whose end the turn journal keeps is spent."""
    from kiro_crew.events.pr_watch import FLIGHT
    from kiro_crew.monitoring.models import MonitorDispatchResult

    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    flight = {"occurrence": "o1", **({"chat": SLOT} if where == "turn" else {})}
    world.source._events.take(
        typed,
        state={
            **state,
            "watch": {
                **state["watch"],
                "wake_in_flight": True,
                "wake_delivery": "dispatched" if where == "turn" else None,
            },
            FLIGHT: flight,
        },
        entries=[("w:o1", {"wake": {"occurrence": "o1"}})] if where == "outbox" else [],
    )
    if where == "ended":
        _journal(world, _end(typed, "o1"))
        _clock(monkeypatch, world.wall[0])  # The row's own time, frozen.
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        moved = svc._loops[typed].monitor
        if where == "ended":
            assert not moved.wake_in_flight and moved.wake_delivery is None
        else:
            assert moved.wake_in_flight
            want = (
                MonitorDispatchResult.DISPATCHED if where == "turn" else MonitorDispatchResult.BUSY
            )
            assert moved.wake_delivery is want
        assert world.source._events.get(typed) is None, "the row and its outbox went"
    finally:
        svc.stop()


def _journal(world: _World, *records: dict[str, Any]) -> None:
    """The turn journal keeps *records*, in this order."""
    world.ends.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _end(row_id: str, occurrence: str, disposition: str = "success", **kw: Any) -> dict[str, Any]:
    """A kept turn end of *row_id*'s wake *occurrence*, as ``mcp_watch_turns`` writes it."""
    return {
        "chat": SLOT,
        "wakes": [[row_id, occurrence]],
        "taken": [],
        "end": [disposition, 0, 0],
        "billed": [0, 0],
        **kw,
    }


class _Told:
    """The gateway's two ways of telling a chat: the stop notice and a notice line."""

    def __init__(self, world: _World) -> None:
        self.stopped: list[Any] = []
        self.lines: list[tuple[str, str]] = []
        self.slot = SimpleNamespace(key=SLOT)
        self.dashboard_state = SimpleNamespace(get_slot=lambda key: self.slot)

    def _notify_nudge_expired(self, loop: Any) -> bool:
        self.stopped.append(loop)
        return True


def _told(monkeypatch: pytest.MonkeyPatch, world: _World) -> _Told:
    told = _Told(world)

    def append(_state: Any, slot: Any, role: str, text: str, _css: str) -> None:
        told.lines.append((slot.key, text))

    monkeypatch.setattr("kiro_crew.dashboard.state.append_and_surface", append)
    return told


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["", "success", "approval_stall"])
async def test_a_gated_wake_the_journal_ended_goes_back_paused_and_told_once(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, end: str
) -> None:
    """A decided wake no turn took is owed once. One the journal keeps an end of goes
    back paused ``interrupted_cycle`` with its stored counts and no wake owed; its chat is
    told once in the popover's own words, and Resume runs it again."""
    from kiro_crew.autonudge_service.model import INTERRUPTED_CYCLE_REASON
    from kiro_crew.events.pr_watch import FLIGHT

    world = _World(store.parent)
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    state = world.row(gated)["state"]
    world.source._events.set_state(gated, {**state, FLIGHT: {"occurrence": "g1"}})
    settled = bool(end)
    if settled:
        _journal(world, _end(gated, "g1", end))
    cycles = int(state[pr_watch_gated.LOOP].get("cycle_count") or 0)
    _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    told = _told(monkeypatch, world)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home, told) == 1
        moved = svc._loops[gated]
        assert moved.cycle_count == cycles, "its stored counts, nothing applied"
        assert moved.judge_wake_pending is (not settled), "owed once, or not at all"
        if settled:
            assert (moved.active, moved.stopped_reason) == (False, INTERRUPTED_CYCLE_REASON)
            assert told.lines == [(SLOT, event_way_back.PAUSED_LINE)], "told once"
            resumed = await svc.update(gated, active=True)
            assert resumed is not None and resumed.active, "Resume runs it again"
        else:
            assert moved.active and told.lines == []
        assert told.stopped == []
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("streak", "paused"), [(1, True), (0, False)], ids=["with a streak", "no streak"]
)
async def test_a_landed_mark_pauses_a_gated_watch_only_with_a_failure_streak(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, streak: int, paused: bool
) -> None:
    world = _World(store.parent)
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    row = world.row(gated)
    loop = {**row["state"][pr_watch_gated.LOOP], "consecutive_start_failures": streak}
    world.source._events.set_state(gated, {**row["state"], pr_watch_gated.LOOP: loop})
    _journal(world, {"landed": row["to"]})
    _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        assert svc._loops[gated].active is (not paused)
        assert svc._loops[gated].consecutive_start_failures == streak, "nothing applied"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_landed_mark_never_touches_a_typed_watch(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _journal(world, {"landed": world.row(typed)["to"]})
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        assert svc._loops[typed].active
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends",
    [["success"], ["approval_stall"], ["success", "approval_stall"], ["approval_stall", "success"]],
    ids=["one end", "a stall", "an end then a stall", "a stall then an end"],
)
async def test_a_typed_wake_the_journal_ended_is_spent_or_stopped_by_a_stall(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, ends: list[str]
) -> None:
    """Its turn is over: the claim is spent and never sent again (its tokens uncharged).
    Any kept end of it an unanswered approval ends the watch ``approval_stall``, told
    once; otherwise it reads on, past the old two-hour deadline too."""
    from kiro_crew.autonudge_service.monitor_records import (
        terminal_notification_delivery_matches,
    )
    from kiro_crew.events.pr_watch import FLIGHT
    from kiro_crew.monitoring.models import MonitorOutcome

    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    watch = {
        **state["watch"],
        "wake_in_flight": True,
        "wake_delivery": "dispatched",
        "completion_evidence_deadline": world.wall[0] + 7200,
    }
    world.source._events.take(
        typed, state={**state, "watch": watch, FLIGHT: {"occurrence": "o1", "chat": SLOT}}
    )
    _journal(world, *[_end(typed, "o1", end) for end in ends])
    clock = _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    told = _told(monkeypatch, world)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home, told) == 1
        moved = svc._loops[typed]
        monitor = moved.monitor
        assert monitor is not None and not monitor.wake_in_flight
        assert monitor.wake_delivery is None and monitor.completion_evidence_deadline == 0.0
        assert monitor.agent_turns == 1, "the ended turn counted once"
        if "approval_stall" in ends:
            assert monitor.outcome is MonitorOutcome.BLOCKED and not moved.active
            # Told by the gateway's start, which tells each stopped watch it loads once.
            assert not terminal_notification_delivery_matches(
                moved, monitor.outcome, monitor.stopped_at
            ), "not yet told: the start's one notice tells it"
            assert told.stopped == []
        else:
            assert monitor.outcome is None and moved.active and told.stopped == []
            clock.advance(3 * 3600)  # Past the deadline a dispatched claim had.
            await svc.record_monitor_completion_evidence_unavailable(
                typed, monitor.last_wake_fingerprint, now=clock.time()
            )
            assert svc._loops[typed].active, "it still reads"
        assert told.lines == []
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["success", "failure", "cancellation"])
async def test_a_typed_turn_the_journal_ended_keeps_its_own_disposition(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, end: str
) -> None:
    """Charged with the disposition the journal kept, as ``pr_watch.turn_ended`` is."""
    from kiro_crew.events.pr_watch import FLIGHT
    from kiro_crew.monitoring.models import MonitorActionDisposition

    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    watch = {**state["watch"], "wake_in_flight": True, "wake_delivery": "dispatched"}
    world.source._events.take(
        typed, state={**state, "watch": watch, FLIGHT: {"occurrence": "o1", "chat": SLOT}}
    )
    _journal(world, _end(typed, "o1", end), _end(typed, "o1", "success"))
    _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        monitor = svc._loops[typed].monitor
        assert monitor is not None
        assert monitor.last_completion_disposition is MonitorActionDisposition(
            end
        ), "the first end's"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_typed_turn_the_journal_ended_counts_toward_its_turn_bound(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    """A watch allowed one agent turn whose first turn ended: it goes back stopped on its
    turn bound, never with a second turn left."""
    from kiro_crew.events.pr_watch import FLIGHT
    from kiro_crew.monitoring.models import MonitorOutcome

    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    watch = {**state["watch"], "wake_in_flight": True, "wake_delivery": "dispatched"}
    watch["budgets"] = {**watch["budgets"], "max_agent_turns": 1}
    world.source._events.take(
        typed, state={**state, "watch": watch, FLIGHT: {"occurrence": "o1", "chat": SLOT}}
    )
    _journal(world, _end(typed, "o1"))
    _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        monitor = svc._loops[typed].monitor
        assert monitor is not None and monitor.agent_turns == 1
        assert monitor.outcome is MonitorOutcome.BUDGET and not svc._loops[typed].active
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_moved_watch_is_not_paused_again_after_resume_nor_touched_by_the_journal(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    """Paused at the move and resumed: a second start finds no row, so nothing pauses it
    again, and a source bound on the same journal later finds no row to apply it to."""
    from kiro_crew.events.pr_watch import FLIGHT

    world = _World(store.parent)
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    state = world.row(gated)["state"]
    world.source._events.set_state(gated, {**state, FLIGHT: {"occurrence": "g1"}})
    _journal(world, _end(gated, "g1"))
    _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    first = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(first, home) == 1
        assert await first.update(gated, active=True) is not None
    finally:
        first.stop()
    again = AutoNudgeService(base_dir=home / "nudges")
    again.before_arm = lambda s: event_way_back.before_arm(s, home)
    try:
        await again.start()
        assert again._loops[gated].active, "not paused again"
    finally:
        again.stop()
    assert world.source._events.get(gated) is None
    assert await world.source.watch_turn(gated, "g1", SLOT, ended=_end(gated, "g1")["end"]) is False


@pytest.mark.asyncio
async def test_an_overdue_gated_watch_stays_overdue(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    """Due a cadence after its last read (``LAST_TICK``), kept overdue; now plus a cadence
    only when it never read the pull request."""
    world = _World(store.parent)
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    state = world.row(gated)["state"]
    watch = {**state["watch"], "next_probe_at": 0.0}
    world.source._events.set_state(
        gated, {**state, pr_watch_gated.LAST_TICK: 1000.0, "watch": watch}
    )
    clock = _clock(monkeypatch, world.wall[0])
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        moved = svc._loops[gated]
        assert moved.next_due_ts == 1000.0 + moved.idle_secs, "due a cadence after its last read"
        assert moved.next_due_ts < clock.time(), "so it is overdue now"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_watch_cancelled_before_its_claim_moves_nothing(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    row = world.row(typed)
    world.source._events.delete(id=typed)  # The owner's cancel, after the rows were read.
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        events = event_way_back._open(home)
        assert await event_way_back._move_all(svc, events, [row], {}) == 0
        assert svc._loops.get(typed) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_row_left_moving_back_is_finished_with_the_switch_on(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    world.source._events.set_health(typed, HEALTH_GONE, event_way_back.MOVING_BACK)
    _facts(monkeypatch, switch=True)
    assert watches_on_events.held_back(world.row(typed)), "never resumed meanwhile"
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        assert svc._loops[typed].active and world.source._events.get(typed) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_watch_whose_chat_holds_another_loop_ends_stopped_and_clearable(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        await svc.add(slot_key=SLOT, message="mine", idle_secs=3600)
        assert await event_way_back.before_arm(svc, home) == 0
        row = world.row(typed)
        assert (row["health"], row["reason"]) == (HEALTH_GONE, event_way_back.REFUSED_REASON)
        assert await event_way_back.before_arm(svc, home) == 0, "not tried again"
        assert not watches_on_events.held_back(row), "its outbox drains"
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        bridge._find = lambda: world.source
        shown = bridge.by_id(typed)
        assert shown is not None and not shown.active, "shown as a stopped watch"
        assert await bridge.remove(typed, "cancelled") is not None
        assert world.source._events.get(typed) is None, "and cleared"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_budget_over_a_lowered_ceiling_goes_back_within_it(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    state = world.row(typed)["state"]
    watch = {**state["watch"]}
    watch["budgets"] = {**watch["budgets"], "max_runtime_secs": 7 * 86400}
    world.source._events.set_state(typed, {**state, "watch": watch})
    monkeypatch.setattr("kiro_crew.monitoring.limits.runtime_ceiling_secs", lambda: 3600)
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 1
        assert svc._loops[typed].monitor.budgets.max_runtime_secs == 3600
    finally:
        svc.stop()


def test_an_ended_switch_row_is_not_held_so_its_last_notice_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _facts(monkeypatch, switch=False)
    state = {"under_switch": True}
    assert watches_on_events.held_back({"state": state, "health": "ok", "reason": ""})
    assert not watches_on_events.held_back({"state": state, "health": HEALTH_GONE, "reason": "x"})
    assert not watches_on_events.held_back({"state": {}, "health": "ok", "reason": ""})


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["after-end", "after-write", "after-delete"])
async def test_a_start_killed_between_the_steps_finishes_once(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path, cut: str
) -> None:
    """Killed after step 1 (row ``moving_back``), after the one write (the loop is on disk
    under the row's id) or after the delete: the next start ends with one loop, once."""
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=False)
    first = AutoNudgeService(base_dir=home / "nudges")
    try:
        if cut == "after-end":
            world.source._events.set_health(typed, HEALTH_GONE, event_way_back.MOVING_BACK)
        elif cut == "after-write":

            def killed(**_kw: Any) -> None:
                raise SystemExit("killed")

            events = event_way_back._open(home)
            events.delete = killed  # The kill lands after the write, before the delete.
            with pytest.raises(SystemExit):
                await event_way_back._move_all(first, events, [world.row(typed)], {})
            assert world.row(typed)["reason"] == event_way_back.MOVING_BACK, "still held"
        else:
            assert await event_way_back.before_arm(first, home) == 1
    finally:
        first.stop()
    again = AutoNudgeService(base_dir=home / "nudges")
    again.before_arm = lambda svc: event_way_back.before_arm(svc, home)
    try:
        await again.start()
        assert [lp.id for lp in again.list_all()] == [typed], "one, never two"
        assert typed in again._timers or not again._loops[typed].active
        assert world.source._events.get(typed) is None
    finally:
        again.stop()


@pytest.mark.asyncio
async def test_a_failed_delete_skips_no_other_row_and_never_brings_a_removed_watch_back(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    """The write lands, one row's delete fails: the other row is still deleted, the failed
    one is left ``moved_back`` and held. The person removes that loop; the next start only
    deletes the row and makes no loop again."""
    world = _World(store.parent)
    first, second = await world.arm_typed(60), await world.arm_typed(120)
    _under_switch(world, first)
    _under_switch(world, second)
    other = {**world.row(second)["state"], "slot": "chat-2"}
    world.source._events.set_state(second, other)  # Each in its own chat.
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    events = event_way_back._open(home)
    real = events.delete

    def delete(*, id: str) -> None:
        if id == first:
            raise OSError("disk full")
        real(id=id)

    events.delete = delete
    try:
        rows = [world.row(first), world.row(second)]
        assert await event_way_back._move_all(svc, events, rows, {}) == 2
        assert world.source._events.get(second) is None, "the other row still went"
        left = world.row(first)
        assert left["reason"] == event_way_back.MOVED_BACK and watches_on_events.held_back(left)
        assert {first, second} <= set(svc._loops)
        await svc.remove(first)  # The person removes the moved loop.
        assert svc.get_by_id(first) is None
    finally:
        svc.stop()
    again = AutoNudgeService(base_dir=home / "nudges")
    again.before_arm = lambda s: event_way_back.before_arm(s, home)
    try:
        await again.start()
        assert again.get_by_id(first) is None, "the removed watch did not come back"
        assert world.source._events.get(first) is None, "its row is deleted now"
        assert again.get_by_id(second) is not None
    finally:
        again.stop()


@pytest.mark.asyncio
async def test_a_failed_write_keeps_the_rows_held_and_the_other_loops_start(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=False)
    own = AutoNudgeService(base_dir=home / "nudges")
    mine = await own.add(slot_key="chat-other", message="mine", idle_secs=3600)
    own.stop()
    svc = AutoNudgeService(base_dir=home / "nudges")

    async def fails(**_kw: Any) -> None:
        raise OSError("disk full")

    svc._persist_locked = fails  # type: ignore[method-assign]
    svc.before_arm = lambda s: event_way_back.before_arm(s, home)
    try:
        await svc.start()
        assert svc._loops.get(typed) is None, "not made in memory either"
        assert mine.id in svc._timers, "the service's own loop is armed"
        row = world.row(typed)
        assert row["reason"] == event_way_back.MOVING_BACK and watches_on_events.held_back(row)
        assert watches_on_events._ran.get("done") is True, "the source may start"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_failing_hook_never_stops_the_start(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=False)

    def broken(_home: Path) -> Any:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(event_way_back, "_open", broken)
    own = AutoNudgeService(base_dir=home / "nudges")
    mine = await own.add(slot_key="chat-other", message="mine", idle_secs=3600)
    own.stop()
    svc = AutoNudgeService(base_dir=home / "nudges")
    svc.before_arm = lambda s: event_way_back.before_arm(s, home)
    try:
        await svc.start()
        assert mine.id in svc._timers and svc._loops.get(typed) is None
        assert watches_on_events._ran.get("done") is True
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_an_opt_in_row_and_an_ended_row_stay(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    opt_in = await world.arm_typed(60)
    ended = await world.arm_typed(120)
    _under_switch(world, ended)
    world.source._events.set_health(ended, HEALTH_GONE, "review_ready")
    _facts(monkeypatch, switch=False)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 0
        assert world.source._events.get(opt_in) is not None
        assert world.source._events.get(ended) is not None
        assert svc.list_all() == []
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_with_the_switch_on_nothing_moves(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=True)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        assert await event_way_back.before_arm(svc, home) == 0
        assert world.source._events.get(typed) is not None
    finally:
        svc.stop()


# -- the Event source waits for the way back ----------------------------------------------


@pytest.mark.asyncio
async def test_the_source_starts_at_once_with_no_row_to_move(
    home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    await world.arm_typed(60)  # An opt-in row: nothing to move.
    _facts(monkeypatch, switch=False)
    await asyncio.wait_for(watches_on_events.way_back_done(home), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_the_source_waits_for_the_way_back_when_a_row_is_due(
    home: Path, monkeypatch: pytest.MonkeyPatch, store: Path
) -> None:
    world = _World(store.parent)
    typed = await world.arm_typed(60)
    _under_switch(world, typed)
    _facts(monkeypatch, switch=False)
    waiting = asyncio.create_task(watches_on_events.way_back_done(home))
    try:
        await asyncio.wait_for(asyncio.shield(_not_done(waiting)), FALLBACK_TIMEOUT_SECS)
        watches_on_events.way_back_ran()
        await asyncio.wait_for(waiting, FALLBACK_TIMEOUT_SECS)
    finally:
        waiting.cancel()


async def _not_done(task: asyncio.Task[Any]) -> None:
    """*task* is parked on the way back: it awaits the event, which is not set."""
    await async_wait_until(lambda: watches_on_events._ran.get("event") is not None)
    assert not task.done()


# -- one automation per chat ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("armed_under_switch", [True, False])
async def test_an_old_engine_arm_meets_a_switch_watch_as_one_automation(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch, armed_under_switch: bool
) -> None:
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    world = _World(home / "events")
    typed = await world.arm_typed(60)
    if armed_under_switch:
        _under_switch(world, typed)
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        bridge._find = lambda: world.source
        if armed_under_switch:
            with pytest.raises(MonitorUpdateConflict):
                await svc.add(
                    slot_key=SLOT, message="check", idle_secs=3600, replace_existing=False
                )
            made = await svc.add(slot_key=SLOT, message="check", idle_secs=3600)
            assert made.active
            assert world.source._events.get(typed) is None, "a person's replace retires it"
        else:
            made = await svc.add(
                slot_key=SLOT, message="check", idle_secs=3600, replace_existing=False
            )
            assert made.active and world.source._events.get(typed) is not None, "beside, as on main"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_paused_switch_watch_still_holds_its_chat(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paused is not ended: an old-engine arm that would sit beside it is refused, as for
    a running one, so the chat never ends with two automations."""
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    world = _World(home / "events")
    gated = await world.arm_gated(max_cycles=5)
    _under_switch(world, gated)
    state = world.row(gated)["state"]
    world.source._events.set_state(gated, {**state, pr_watch_gated.PAUSED: {"at": 1.0}})
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        bridge._find = lambda: world.source
        shown = event_bridge.switch_watch(svc, SLOT)
        assert shown is not None and shown.id == gated and not shown.active
        with pytest.raises(MonitorUpdateConflict):
            await svc.add(slot_key=SLOT, message="check", idle_secs=3600, replace_existing=False)
        assert world.source._events.get(gated) is not None
    finally:
        svc.stop()
