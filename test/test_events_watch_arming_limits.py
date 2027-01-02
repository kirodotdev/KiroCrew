"""Pull request watches on the Event service: the runtime clock from arming, a queued
wake asked about while no source is bound, and a bound on a gated wake's snapshot.

Each test pins one case of a watch armed with ``deliver: "events"``: a host suspend
between arming and the first poll, a queued wake after boot while the source is away,
and a session-ledger snapshot that does not come back.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_events_pr_watch import PR as TYPED_PR
from test_events_pr_watch import _monitor
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    SESSION,
    SLOT,
    _gated_defaults,
    _World,
)
from test_monitor_start_events import DAY, _loop, _state

from kiro_crew.autonudge_service import model
from kiro_crew.dashboard import dev_switches_at_start, mcp_watch_turns
from kiro_crew.dashboard.mcp_wake_held import watch_wake_held
from kiro_crew.events import pr_watch, pr_watch_gated
from kiro_crew.events.api import SOURCE_WATCH
from kiro_crew.events.mcp_source import Refused
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


def _clocks(monkeypatch: pytest.MonkeyPatch, wall: float) -> tuple[ManualClock, list[float]]:
    """The budget's two clocks: the wall it anchors on and awake time, both frozen."""
    clock = ManualClock(wall)
    clock.install(monkeypatch, model)
    awake = [100.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    return clock, awake


def _typed(created_ts: float, **budgets: int) -> dict[str, Any]:
    monitor = _monitor(**budgets)
    monitor.created_ts = created_ts
    return pr_watch.new_state(monitor)


def test_a_suspend_before_a_typed_watchs_first_poll_spends_no_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pr_watch, "_ANCHORS", {})
    clock, awake = _clocks(monkeypatch, DAY)
    state = _typed(DAY, max_runtime_secs=600)
    clock.advance(3600)  # The host sleeps an hour before the first poll: awake time stands.
    step = pr_watch.on_page(state, [], target=TYPED_PR, now=DAY + 3600)
    assert step.stopped is None, "an hour asleep is not an hour of the budget"
    awake[0] += 600  # Awake time still spends it.
    assert pr_watch.on_page(step.state, [], target=TYPED_PR, now=DAY + 4200).stopped is not None


def test_after_a_restart_the_first_poll_reads_the_wall_clock_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pr_watch, "_ANCHORS", {})
    clock, _ = _clocks(monkeypatch, DAY)
    state = _typed(DAY, max_runtime_secs=600)
    monkeypatch.setattr(pr_watch, "PROCESS", "a-later-gateway")
    clock.advance(3600)
    step = pr_watch.on_page(state, [], target=TYPED_PR, now=DAY + 3600)
    assert step.stopped is not None, "the stamp of a gone process anchors nothing"


def test_a_suspend_before_a_gated_watchs_first_poll_spends_no_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, awake = _clocks(monkeypatch, DAY)
    state = _state(max_runtime_secs=600)
    clock.advance(3600)
    assert pr_watch_gated.runtime_spent(state) is None
    assert pr_watch_gated._elapsed(_loop(state)) == pytest.approx(0.0)
    awake[0] += 600  # Awake time still spends it.
    assert pr_watch_gated.runtime_spent(state) is not None


@pytest.mark.asyncio
async def test_arming_a_live_watch_again_keeps_its_clock_and_a_refusal_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pr_watch, "_ANCHORS", {})
    world = _World(tmp_path)
    clock, awake = _clocks(monkeypatch, world.wall[0])
    args = {"url": TYPED_PR, "interval_secs": 60}

    async def arm(state: dict[str, Any]) -> str:
        held = await world.source.subscribe(
            SESSION,
            "inbox:chat",
            "kirocrew-watch",
            "pull_request.changed",
            args,
            "",
            kind=SOURCE_WATCH,
            state={**state, "slot": SLOT},
        )
        return str(held["id"])

    row_id = await arm(_typed(world.wall[0]))
    first = world.row(row_id)["state"][pr_watch.ARMED]
    clock.advance(120)
    awake[0] += 120
    assert await arm(_typed(world.wall[0] + 120)) == row_id
    assert world.row(row_id)["state"][pr_watch.ARMED] == first, "the live row's clock runs on"
    kept = dict(pr_watch._ANCHORS)
    with pytest.raises(Refused):
        await arm(_typed(world.wall[0] + 120, max_runtime_secs=999))
    assert pr_watch._ANCHORS == kept, "a refused arming leaves no anchor behind"
    assert world.row(row_id)["state"][pr_watch.ARMED] == first


def test_after_boot_a_queued_wake_with_events_on_and_no_source_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [])
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.event_subscriptions.enabled = True
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
    dev_switches_at_start.record(cfg)  # Boot has run: the start-only switches are kept.
    assert watch_wake_held("evs_0123456789ab", "g1") is None, "events on, no source: it waits"
    cfg.mcp_gateway.event_subscriptions.enabled = False  # Saved off: the source stops.
    assert watch_wake_held("evs_0123456789ab", "g1") is True, "events off: it runs as before"


class _Composer:
    """A snapshot read the test lets finish: one future per call."""

    def __init__(self) -> None:
        self.calls: list[asyncio.Future[str]] = []

    async def __call__(self, message: str, slot_key: str) -> str:
        self.calls.append(asyncio.get_running_loop().create_future())
        return await self.calls[-1]


@pytest.mark.asyncio
async def test_a_slow_snapshot_sends_the_plain_message_and_never_runs_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pr_watch_gated, "_COMPOSING", {}, raising=False)
    # The bound is spent at once.
    monkeypatch.setattr(pr_watch_gated, "COMPOSE_SECS_MAX", 0, raising=False)
    loop, compose = _loop(_state()), _Composer()

    async def composed() -> str:
        return await asyncio.wait_for(
            pr_watch_gated._composed(loop, compose, room=4000), FALLBACK_TIMEOUT_SECS
        )

    assert await composed() == loop.message, "past the bound: the plain message"
    assert await composed() == loop.message
    assert len(compose.calls) == 1, "the first read still runs: no second beside it"
    compose.calls[0].set_result("[session ledger] old\n\nbody")
    await asyncio.wait_for(
        asyncio.gather(*pr_watch_gated._COMPOSING.values()), FALLBACK_TIMEOUT_SECS
    )
    assert pr_watch_gated._COMPOSING == {}
    monkeypatch.setattr(pr_watch_gated, "COMPOSE_SECS_MAX", FALLBACK_TIMEOUT_SECS)
    third = asyncio.ensure_future(composed())
    await async_wait_until(lambda: len(compose.calls) == 2)
    compose.calls[1].set_result("[session ledger] new\n\nbody")
    assert await third == "[session ledger] new\n\nbody", "a read in time is the body"


def test_another_armings_clock_under_the_same_id_is_not_this_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, _ = _clocks(monkeypatch, DAY)
    state = _state(max_runtime_secs=600)
    # A watch armed in the same millisecond took the id "gw1" and cached its own clock.
    monkeypatch.setitem(pr_watch_gated._ANCHORS, "gw1", (DAY - 0.5, 0.0, 100.0))
    clock.advance(3600)
    assert pr_watch_gated._elapsed(_loop(state)) == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_a_plain_fallback_is_redacted_after_its_substitution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pr_watch_gated, "_COMPOSING", {}, raising=False)
    monkeypatch.setattr(pr_watch_gated, "COMPOSE_SECS_MAX", 0, raising=False)
    loop = _loop(_state())
    loop.message = "pass{{STOP_FILE}}word=hunter2hunter2"
    for compose in (None, _Composer()):
        plain = await asyncio.wait_for(
            pr_watch_gated._composed(loop, compose, room=4000), FALLBACK_TIMEOUT_SECS
        )
        assert "hunter2" not in plain, "the joined credential is redacted"
