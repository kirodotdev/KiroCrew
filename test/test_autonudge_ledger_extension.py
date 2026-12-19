"""A work-ledger watch with open items is not ended by its cycle cap or runtime budget.

The conductor's patrol ends when its ledger does (every item closed is the probe's
own terminal settlement) or when a user or agent stops it. A spent bound on a ledger
that still has open work is raised server-side instead, bounded by the runaway
backstop (the configured monitoring runtime ceiling).
"""

from __future__ import annotations

import asyncio
import logging
import time as time_module
from types import SimpleNamespace

import pytest
from local_asyncio_helpers import asyncio_with_sleep

from kiro_crew import autonudge as _an
from kiro_crew import platform_compat
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing, model, subject_reads
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture(autouse=True)
def _unpublish():
    """Same teardown as the approval-stall suite: no service outlives its test."""
    yield
    svc = _an.get_instance()
    if svc is None:
        return
    try:
        for task in list(getattr(svc, "_inflight_adds", ())):
            task.cancel()
        svc.stop()
    finally:
        _an._INSTANCE = None


@pytest.fixture
def svc(tmp_path_factory):
    return AutoNudgeService(base_dir=tmp_path_factory.mktemp("autonudge-ledger"))


@pytest.fixture
def _nosleep(monkeypatch):
    """Every loop timer fires at once; the stdlib ``asyncio.sleep`` is untouched.

    The timer's cycle wait is ``subject_reads._nap``, the module's one sleep seam.
    """

    async def _noop(_secs, _due=0.0):
        return None

    monkeypatch.setattr(firing, "asyncio", asyncio_with_sleep(_noop))
    monkeypatch.setattr(subject_reads, "_nap", _noop)


@pytest.fixture
def ledger(monkeypatch):
    """Make every loop a work-ledger watch whose ledger answers ``state["open"]``."""
    state = {"open": True, "backstop": 7 * 24 * 3600, "asked": [], "last_activity": None}

    def _open(key: str) -> bool:
        state["asked"].append(key)
        return state["open"]

    monkeypatch.setattr(firing, "_ledger_has_open_items", _open)
    monkeypatch.setattr(firing, "_ledger_last_activity", lambda key: state["last_activity"])
    monkeypatch.setattr(firing, "_ledger_backstop_secs", lambda: state["backstop"])
    monkeypatch.setattr(AutoNudgeService, "_observes_work_ledger", lambda self, loop: True)
    return state


def _freeze_clock(monkeypatch, now: float) -> None:
    """Pin the timer's and the budget's own clock, not the shared ``time`` module.

    Each module gets a namespace whose ``time()`` answers *now* and whose other
    names are the real module's, so nothing else in the worker sees the pin.
    """
    real = firing.time
    frozen = SimpleNamespace(**{n: getattr(real, n) for n in dir(real) if not n.startswith("__")})
    frozen.time = lambda: now
    monkeypatch.setattr(firing, "time", frozen)
    monkeypatch.setattr(model, "time", frozen)


async def _armed(svc, **kwargs) -> NudgeLoop:
    await svc.start()
    loop = await svc.add(slot_key="chat-7-777", message="patrol", idle_secs=300, **kwargs)
    await svc._timers[loop.id]
    return loop


async def _drain(svc: AutoNudgeService) -> None:
    timers = list(svc._timers.values())
    svc.stop()
    if timers:
        await asyncio.gather(*timers, return_exceptions=True)
    inflight = list(svc._inflight_adds)
    if inflight:
        await asyncio.gather(*inflight, return_exceptions=True)


@pytest.mark.asyncio
async def test_spent_cycle_cap_with_open_items_is_extended(svc, _nosleep, ledger, caplog):
    loop = await _armed(svc, max_cycles=200)
    loop.cycle_count = 200
    svc._cancel_timer(loop.id)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, "a ledger with open work must not end the patrol"
    assert refreshed.stopped_reason == ""
    assert refreshed.max_cycles == 250, "extended by a quarter of the cap"
    assert ledger["asked"] == ["chat-7-777"], "the ledger read must name the conductor"
    assert any("extended it to 250" in r.getMessage() for r in caplog.records)
    assert refreshed.id in svc._timers and not svc._timers[refreshed.id].done()
    await _drain(svc)


@pytest.mark.asyncio
async def test_small_cap_is_extended_by_at_least_the_floor(svc, _nosleep, ledger):
    loop = await _armed(svc, max_cycles=4)
    loop.cycle_count = 4
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].max_cycles == 4 + firing._LEDGER_EXTEND_MIN_CYCLES
    await _drain(svc)


@pytest.mark.asyncio
async def test_finished_ledger_keeps_the_cycle_cap_stop(svc, _nosleep, ledger):
    ledger["open"] = False
    loop = await _armed(svc, max_cycles=3)
    loop.cycle_count = 3
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == "cycle_cap"
    assert refreshed.max_cycles == 3
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_loop_that_is_not_a_ledger_watch_stops_as_before(
    svc, _nosleep, ledger, monkeypatch
):
    monkeypatch.setattr(AutoNudgeService, "_observes_work_ledger", lambda self, loop: False)
    loop = await _armed(svc, max_cycles=3)
    loop.cycle_count = 3
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].stopped_reason == "cycle_cap"
    assert ledger["asked"] == [], "a non-ledger loop must not read any ledger"
    await _drain(svc)


@pytest.mark.asyncio
async def test_past_the_runaway_backstop_nothing_is_extended(svc, _nosleep, ledger, caplog):
    ledger["backstop"] = 3600
    loop = await _armed(svc, max_cycles=3)
    loop.cycle_count = 3
    loop.created_ts -= 3601
    svc._cancel_timer(loop.id)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == "cycle_cap"
    assert any("runaway backstop" in r.getMessage() for r in caplog.records)
    await _drain(svc)


@pytest.mark.asyncio
async def test_spent_runtime_budget_with_open_items_is_extended(svc, _nosleep, ledger, monkeypatch):
    loop = await _armed(svc, max_runtime_secs=7200)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 7300
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True
    assert refreshed.stopped_reason == ""
    # The loop's age plus a quarter of the budget, never less than an hour.
    assert refreshed.max_runtime_secs == 7300 + 3600
    assert not _an.runtime_budget_exceeded(refreshed, now=now)
    await _drain(svc)


@pytest.mark.asyncio
async def test_runtime_extension_is_clamped_to_the_backstop(svc, _nosleep, ledger, monkeypatch):
    ledger["backstop"] = 8000
    loop = await _armed(svc, max_runtime_secs=7200)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 7300
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].max_runtime_secs == 8000
    await _drain(svc)


class _ScriptedClock:
    """Stands in for ``time`` in the timer and the budget: seconds pass only when told.

    ``monotonic()`` follows the time the test says really passed; ``time()``
    follows it too, plus any wall-clock step. Every other name is the real module's.
    """

    def __init__(self) -> None:
        self._wall = 1_900_000_000.0
        self._mono = 5_000.0

    def time(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def advance(self, passed: float, *, step: float = 0.0) -> None:
        self._mono += passed
        self._wall += passed + step

    def __getattr__(self, name: str):
        return getattr(time_module, name)


@pytest.mark.asyncio
async def test_a_backward_clock_step_still_extends_a_spent_ledger_watch(
    svc, _nosleep, ledger, monkeypatch
):
    """The extension reads the loop's age from the same clock as the budget.

    The loop has really run 5 h against a 4 h budget, and the wall clock then
    stepped back 2 h. The budget is spent, so the extension runs. Read from the
    wall clock the age was 3 h, so the budget was raised to 3 h + 1 h -- no higher
    than the 4 h it already had -- and the loop stopped with its ledger still open.
    """
    loop = await _armed(svc, max_runtime_secs=4 * 3600)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    loop.created_ts = clock.time()
    assert not _an.runtime_budget_exceeded(loop)
    clock.advance(5 * 3600, step=-2 * 3600)
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, f"stopped as {refreshed.stopped_reason!r}"
    assert refreshed.max_runtime_secs == 5 * 3600 + 3600
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_user_stop_is_not_overridden(svc, _nosleep, ledger):
    """The extension runs only where the timer applies a bound, never on a stop."""
    loop = await _armed(svc, max_cycles=3)
    await svc.update(loop.id, active=False)

    loop.cycle_count = 3
    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == "manual"
    assert refreshed.max_cycles == 3
    await _drain(svc)


def test_open_items_reads_positive_evidence_only(monkeypatch):
    from kiro_crew.probes import work_ledger as probe

    work_ledger = probe.work_ledger

    items = [SimpleNamespace(is_terminal=True), SimpleNamespace(is_terminal=False)]
    monkeypatch.setattr(work_ledger, "list_work_items", lambda key: items)
    assert firing._ledger_has_open_items("chat-7-777") is True

    monkeypatch.setattr(
        work_ledger, "list_work_items", lambda key: [SimpleNamespace(is_terminal=True)]
    )
    assert firing._ledger_has_open_items("chat-7-777") is False

    monkeypatch.setattr(work_ledger, "list_work_items", lambda key: [])
    assert firing._ledger_has_open_items("chat-7-777") is False

    def _boom(key):
        raise OSError("torn")

    monkeypatch.setattr(work_ledger, "list_work_items", _boom)
    assert firing._ledger_has_open_items("chat-7-777") is False


def test_backstop_falls_back_to_the_idle_backstop_when_config_fails(monkeypatch):
    from kiro_crew.monitoring import limits

    def _boom():
        raise RuntimeError("no config")

    monkeypatch.setattr(limits, "runtime_ceiling_secs", _boom)
    assert firing._ledger_backstop_secs() == 12 * 3600


def test_backstop_is_twelve_hours_under_the_shipped_ceiling(monkeypatch):
    from kiro_crew.monitoring import limits

    monkeypatch.setattr(limits, "runtime_ceiling_secs", lambda: limits.DEFAULT_RUNTIME_CEILING_SECS)
    assert firing._ledger_backstop_secs() == 12 * 3600


def test_a_lower_operator_ceiling_still_wins(monkeypatch):
    from kiro_crew.monitoring import limits

    monkeypatch.setattr(limits, "runtime_ceiling_secs", lambda: 3600)
    assert firing._ledger_backstop_secs() == 3600


@pytest.mark.asyncio
async def test_an_armed_tick_survives_its_own_update_and_logs(svc, _nosleep, ledger, caplog):
    """The real path: the tick runs as the loop's registered timer task.

    ``update`` cancels the registered timer from its shielded task, so a tick that
    stayed registered was cancelled mid-await and its WARNING never ran.
    """
    loop = await _armed(svc, max_cycles=8)
    loop.cycle_count = 8
    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        svc._arm_timer(loop, delay=0)
        tick = svc._timers[loop.id]
        await asyncio.gather(tick, return_exceptions=True)

    assert not tick.cancelled(), "the update cancelled the tick that called it"
    assert svc._loops[loop.id].max_cycles == 18
    assert any("extended it to 18" in r.getMessage() for r in caplog.records)
    await _drain(svc)


@pytest.mark.asyncio
async def test_an_armed_tick_survives_its_own_runtime_extension(
    svc, _nosleep, ledger, monkeypatch, caplog
):
    """The runtime-budget sibling of the case above, on the same real path."""
    loop = await _armed(svc, max_runtime_secs=7200)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 7300
    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        svc._arm_timer(loop, delay=0)
        tick = svc._timers[loop.id]
        await await_until(
            asyncio.gather(tick, return_exceptions=True), what="the tick's runtime extension"
        )

    assert not tick.cancelled(), "the update cancelled the tick that called it"
    assert svc._loops[loop.id].max_runtime_secs == 7300 + 3600
    assert any("extended it to 10900" in r.getMessage() for r in caplog.records)
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_budget_spent_during_the_turn_is_extended_not_stopped(
    svc, _nosleep, ledger, monkeypatch
):
    """The post-delivery budget check extends an open ledger watch like the pre-fire one."""
    loop = await _armed(svc, max_runtime_secs=7200)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 7300
    svc._cancel_timer(loop.id)

    await firing._finish_fire_cycle(svc, loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, "a turn that overran the budget must not end the patrol"
    assert refreshed.stopped_reason == ""
    assert refreshed.max_runtime_secs == 7300 + 3600
    await _drain(svc)


# The runaway backstop is measured from the ledger's last activity, not the loop's age.
# A patrol is armed with its budget AT the ceiling (``patrol_max_runtime_secs``), so
# these arm one the same way: a raise is impossible and only the clock can move.

_DAY = 24 * 3600
_WEEK = 7 * _DAY


def _expired_spy(svc, monkeypatch) -> list[str]:
    seen: list[str] = []
    real = svc._emit

    def _spy(event, loop):
        if event == "expired" and loop is not None:
            seen.append(loop.id)
        return real(event, loop)

    monkeypatch.setattr(svc, "_emit", _spy)
    return seen


@pytest.mark.asyncio
async def test_an_active_ledger_keeps_its_patrol_past_the_ceiling(
    svc, _nosleep, ledger, monkeypatch
):
    """Eight days old, a worker reported an hour ago: the patrol keeps running."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    now = clock.time()
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = now - 3600
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, f"stopped as {refreshed.stopped_reason!r}"
    assert refreshed.stopped_reason == ""
    assert refreshed.max_runtime_secs == _WEEK, "the budget itself is never raised past the ceiling"
    assert refreshed.created_ts == now - 3600, "the budget clock moves to the last activity"
    assert not _an.runtime_budget_exceeded(refreshed)
    assert refreshed.id in svc._timers and not svc._timers[refreshed.id].done()
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_renewed_patrol_budget_is_capped_at_the_lowered_ceiling(
    svc, _nosleep, ledger, monkeypatch
):
    """Renewal caps an existing seven-day budget at the current one-day ceiling."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    now = clock.time()
    loop.created_ts = now - 8 * _DAY
    ledger["backstop"] = _DAY
    ledger["last_activity"] = now - 3600
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, f"stopped as {refreshed.stopped_reason!r}"
    assert refreshed.max_runtime_secs == _DAY
    assert refreshed.created_ts == now - 3600
    assert not _an.runtime_budget_exceeded(refreshed)
    await _drain(svc)


@pytest.mark.asyncio
async def test_an_active_ledger_keeps_a_spent_cycle_cap_past_the_ceiling(
    svc, _nosleep, ledger, monkeypatch
):
    """The cycle-cap bound reads the same backstop: an old loop on a live ledger is extended."""
    loop = await _armed(svc, max_cycles=40)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    loop.cycle_count = 40
    loop.created_ts = clock.time() - 8 * _DAY
    ledger["last_activity"] = clock.time() - 60
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True, f"stopped as {refreshed.stopped_reason!r}"
    assert refreshed.max_cycles == 40 + firing._LEDGER_EXTEND_MIN_CYCLES
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_patrol_ends_one_ceiling_after_its_ledger_last_moved(
    svc, _nosleep, ledger, monkeypatch
):
    """The backstop end to end: kept while the ledger moves, ended once it goes quiet.

    Day 7: the budget is spent, the ledger moved a day ago, so the clock moves and the
    loop runs on. Six days later nothing has moved since: the ledger has been quiet
    for the whole ceiling, so the spent budget ends the loop and ``expired`` fires.
    """
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    loop.created_ts = clock.time()
    assert not _an.runtime_budget_exceeded(loop)
    expired = _expired_spy(svc, monkeypatch)
    clock.advance(_WEEK)
    ledger["last_activity"] = clock.time() - _DAY
    svc._cancel_timer(loop.id)

    await svc._timer(loop)
    assert svc._loops[loop.id].active is True
    assert expired == []

    clock.advance(6 * _DAY)
    live = svc._loops[loop.id]
    assert _an.runtime_budget_exceeded(live)
    svc._cancel_timer(loop.id)

    await svc._timer(live)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == "runtime_budget"
    assert expired == [loop.id], "the user is told the patrol ended, as before"
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_quiet_ledger_still_ends_at_the_ceiling(svc, _nosleep, ledger, monkeypatch, caplog):
    """No ledger activity for the whole ceiling: the runaway backstop ends the patrol."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = now - _WEEK - 1
    expired = _expired_spy(svc, monkeypatch)
    svc._cancel_timer(loop.id)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == "runtime_budget"
    assert refreshed.created_ts == now - 8 * _DAY, "a refused extension moves nothing"
    assert expired == [loop.id]
    assert any("runaway backstop" in r.getMessage() for r in caplog.records)
    await _drain(svc)


@pytest.mark.asyncio
async def test_an_unreadable_ledger_activity_falls_back_to_the_age(
    svc, _nosleep, ledger, monkeypatch
):
    """No readable event stamp: the loop's age is the measure, as before the change."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = None
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].stopped_reason == "runtime_budget"
    await _drain(svc)


@pytest.mark.asyncio
async def test_activity_older_than_the_loop_never_ends_it_sooner(
    svc, _nosleep, ledger, monkeypatch
):
    """A forward wall-clock step, or a ledger last written before the loop, is capped at
    the loop's age: a cycle cap spent on day 2 is still extended."""
    loop = await _armed(svc, max_cycles=3)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    loop.cycle_count = 3
    loop.created_ts = clock.time() - 2 * _DAY
    ledger["last_activity"] = clock.time() - 30 * _DAY
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].active is True
    await _drain(svc)


@pytest.mark.asyncio
async def test_an_activity_stamp_ahead_of_the_clock_keeps_the_patrol(
    svc, _nosleep, ledger, monkeypatch
):
    """The wall clock stepped back after the last report: the stamp reads as just now."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    now = clock.time()
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = now + firing._LEDGER_ACTIVITY_SKEW_SECS / 2
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    refreshed = svc._loops[loop.id]
    assert refreshed.active is True
    assert refreshed.created_ts == now
    assert not _an.runtime_budget_exceeded(refreshed)
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_stamp_far_ahead_of_the_clock_is_not_activity(svc, _nosleep, ledger, monkeypatch):
    """A stamp weeks ahead would hold the loop until the clock caught up: the age rules."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    now = 1_900_000_000.0
    _freeze_clock(monkeypatch, now)
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = now + 30 * _DAY
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].stopped_reason == "runtime_budget"
    await _drain(svc)


@pytest.mark.asyncio
async def test_a_clock_another_writer_moved_is_not_moved_again(svc, _nosleep, ledger):
    """The shift was measured against one ``created_ts``; a moved one is left alone."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    created = loop.created_ts

    assert not await firing._reanchor_budget(svc, loop, 3600.0, read_for=created - 5, budget=_WEEK)
    assert loop.created_ts == created
    assert await firing._reanchor_budget(svc, loop, 3600.0, read_for=created, budget=_WEEK)
    assert loop.created_ts == created + 3600.0
    await _drain(svc)


@pytest.mark.asyncio
async def test_the_moved_budget_clock_survives_a_restart(svc, _nosleep, ledger, monkeypatch):
    """The store holds the moved ``created_ts``, so a reload does not find the budget spent."""
    loop = await _armed(svc, max_runtime_secs=_WEEK)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    now = clock.time()
    loop.created_ts = now - 8 * _DAY
    ledger["last_activity"] = now - 3600
    svc._cancel_timer(loop.id)
    await svc._timer(loop)
    await _drain(svc)

    restored = AutoNudgeService(base_dir=svc._base_dir)
    restored._load()
    try:
        row = restored.get_by_id(loop.id)
        assert row is not None
        assert row.active is True
        assert row.created_ts == now - 3600
        assert not _an.runtime_budget_exceeded(row)
    finally:
        restored.stop()


@pytest.mark.asyncio
async def test_a_loop_with_no_created_ts_is_not_extended(svc, _nosleep, ledger, monkeypatch):
    """No anchor to measure from: the spent cycle cap stops it, and no ledger is read."""
    loop = await _armed(svc, max_cycles=3)
    clock = _ScriptedClock()
    for module in (firing, model):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    loop.cycle_count = 3
    loop.created_ts = 0.0
    ledger["last_activity"] = clock.time()
    svc._cancel_timer(loop.id)

    await svc._timer(loop)

    assert svc._loops[loop.id].stopped_reason == "cycle_cap"
    assert ledger["asked"] == []
    await _drain(svc)


def test_last_activity_is_the_newest_event_on_any_item(monkeypatch):
    """A closed item's close counts: a ledger closed and then reopened reads its newest event."""
    from kiro_crew.probes import work_ledger as probe

    _freeze_clock(monkeypatch, _ScriptedClock().time())
    work_ledger = probe.work_ledger
    items = [SimpleNamespace(item_id="it_a"), SimpleNamespace(item_id="it_b")]
    events = {
        "it_a": [SimpleNamespace(ts="2026-12-01T10:00:00+00:00")],
        "it_b": [SimpleNamespace(ts="2026-12-03T10:00:00+00:00")],
    }
    monkeypatch.setattr(work_ledger, "list_work_items", lambda key: items)
    monkeypatch.setattr(
        work_ledger,
        "read_events",
        lambda key, iid, limit=None: events[iid][-limit:] if limit else events[iid],
    )
    newest = firing._ledger_last_activity("chat-7-777")
    from datetime import datetime

    assert newest == datetime.fromisoformat("2026-12-03T10:00:00+00:00").timestamp()

    events["it_b"] = [SimpleNamespace(ts="not a stamp")]
    assert newest > firing._ledger_last_activity("chat-7-777")

    # One stamp far ahead of the clock is skipped, not allowed to hide the others.
    events["it_b"] = [SimpleNamespace(ts="2999-01-01T00:00:00+00:00")]
    older = datetime.fromisoformat("2026-12-01T10:00:00+00:00").timestamp()
    assert firing._ledger_last_activity("chat-7-777") == older

    # An untrusted tail must not hide a trusted event on the same item either.
    events["it_b"].insert(0, SimpleNamespace(ts="2026-12-03T10:00:00+00:00"))
    assert firing._ledger_last_activity("chat-7-777") == newest

    monkeypatch.setattr(work_ledger, "list_work_items", lambda key: [])
    assert firing._ledger_last_activity("chat-7-777") is None

    def _boom(key):
        raise OSError("torn")

    monkeypatch.setattr(work_ledger, "list_work_items", _boom)
    assert firing._ledger_last_activity("chat-7-777") is None
