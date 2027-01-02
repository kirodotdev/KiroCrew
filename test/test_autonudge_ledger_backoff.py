"""A work-ledger patrol whose own cycles keep failing backs off while its board is open.

``test_autonudge_cycle_failures.py`` pins main's rule: five failed cycles in a row stand a
loop down. With the runtime fabric on, a loop that watches a work ledger with open items
backs off instead of standing down (``fabric_autonudge_firing.ledger_backoff``). These
tests pin the back-off, what still ends it, and that with the fabric off the patrol stands
down as on main. They use that file's service fixtures.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from test_autonudge_cycle_failures import (  # noqa: F401 -- the autouse fixtures register by import
    SLOT,
    _armed,
    _enable,
    _fail,
    _no_published_service_outlives_the_test,
    _stop_and_drain,
)

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import (
    CONSECUTIVE_FAILURE_REASON,
    AutoNudgeService,
    NudgeLoop,
)
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.testing.wait import default_timeout


@pytest.fixture
def store_dir(tmp_path_factory):
    """A store directory owned by the session, as ``test_autonudge_cycle_failures`` keeps
    one: a write a thread lands late must not re-create a removed per-test folder."""
    return tmp_path_factory.mktemp("autonudge-ledger-backoff")


@pytest.fixture
def svc(store_dir):
    return AutoNudgeService(base_dir=store_dir)


@pytest.fixture
def _nosleep(monkeypatch):
    """Collapse the timer's idle wait so ``_timer`` runs synchronously."""

    async def _noop(_secs):
        return None

    monkeypatch.setattr(_an.asyncio, "sleep", _noop)  # flake-ok: no wall clock is read


# -- A work-ledger patrol whose board has open items backs off instead -------------


@pytest.fixture
def _watched_board(monkeypatch):
    """Every loop reads as a work-ledger watch; the board's open state is the test's."""
    from kiro_crew.autonudge_service import tick_bounds

    board = {"open": True}
    monkeypatch.setattr(AutoNudgeService, "_observes_work_ledger", lambda self, loop: True)
    monkeypatch.setattr(tick_bounds, "_ledger_has_open_items", lambda _key: board["open"])
    return board


@pytest.fixture
def ledger_patrol(_watched_board, runtime_fabric_on):
    """:func:`_watched_board` with the runtime fabric on, the only place the patrol backs off."""
    return _watched_board


def _recorded(svc: AutoNudgeService) -> tuple[list[float], list[tuple[str, str]], list[NudgeLoop]]:
    """Record each re-arm's delay, each emitted event, and each fire, without running them."""
    delays: list[float] = []
    events: list[tuple[str, str]] = []
    fired: list[NudgeLoop] = []

    def arm(loop, delay=None, **_kwargs):
        delays.append(delay)

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    svc._arm_timer = arm  # type: ignore[method-assign]
    svc._on_fire = on_fire
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    return delays, events, fired


async def _tick(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    await svc._timer(svc._loops[loop.id])


@pytest.mark.asyncio
async def test_a_ledger_patrol_with_open_items_backs_off_instead_of_standing_down(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await _tick(svc, loop)  # the bound: deferred by one interval, one notice
    assert svc._loops[loop.id].active is True
    assert delays == [600] and fired == []
    await _tick(svc, loop)  # that count paid its deferral: the cycle fires
    assert len(fired) == 1
    await _fail(svc, loop)  # it failed again: six in a row
    await _tick(svc, loop)
    assert delays == [600, 1200] and len(fired) == 1
    svc._loops[loop.id].consecutive_failed_cycles = 12
    await _tick(svc, loop)
    assert delays == [600, 1200, 3600]

    assert [ev for ev, _id in events if ev == "backing_off"] == ["backing_off"]
    assert svc._loops[loop.id].stopped_reason == ""
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_landed_cycle_clears_the_streak_and_the_next_streak_tells_again(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)
    assert delays == [600]

    svc.notify_cycle_landed(SLOT)  # a cycle completed
    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _tick(svc, loop)  # back on its interval: fires at once, no deferral
    assert len(fired) == 1 and delays == [600]

    svc._loops[loop.id].consecutive_failed_cycles = 5  # a new streak reaches the bound
    await _tick(svc, loop)
    assert delays == [600, 600]
    assert [ev for ev, _id in events if ev == "backing_off"] == ["backing_off", "backing_off"]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_ledger_patrol_with_no_open_item_still_stands_down(svc, _nosleep, ledger_patrol):
    ledger_patrol["open"] = False
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await _tick(svc, loop)

    assert svc._loops[loop.id].active is False
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert ("expired", loop.id) in events and fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_board_that_closes_during_the_back_off_stands_the_patrol_down(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off with an open item

    ledger_patrol["open"] = False  # its last item closes meanwhile
    await _tick(svc, loop)

    assert fired == [] and svc._loops[loop.id].active is False
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_backing_off_patrol_gives_way_to_a_person_stop(svc, _nosleep, ledger_patrol):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)

    await svc.update(loop.id, active=False)
    await _tick(svc, loop)

    assert svc._loops[loop.id].active is False and fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_worker_reports_in_one_back_off_do_not_become_a_hundred_turns(
    svc, _nosleep, ledger_patrol
):
    """A worker's report pulls the patrol forward (``fire_now`` with a batching window).
    While the patrol backs off, that push is refused, so the back-off's own tick is
    the next try and reads every report at once."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    assert delays == [600]

    refusals = []
    for _report in range(100):  # each worker report is the crew-log wake's push
        armed, _why, status = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
        refusals.append((armed, status))
    assert refusals == [(None, 409)] * 100 and fired == [] and delays == [600]

    await _tick(svc, loop)  # the back-off's own tick: one try, reading every report
    assert len(fired) == 1
    manual, _why, status = await svc.fire_now(loop.id)  # a person's Fire now still works
    assert manual is not None and status == 200
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_after_a_restart_a_streak_over_the_bound_waits_one_more_back_off(
    svc, _nosleep, ledger_patrol
):
    """The paid record is in memory only; the streak is persisted. A fresh service
    with seven failures in a row waits the back-off for that count, and stays on."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7
    assert svc._ledger_backoff_paid == {}

    await _tick(svc, loop)

    assert svc._loops[loop.id].active is True and fired == []
    assert delays == [2400]  # 600 s doubled twice past the bound
    assert [ev for ev, _id in events if ev == "backing_off"] == []  # not the streak's first
    await _stop_and_drain(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize("count, paid", [(5, None), (6, 0)], ids=["fresh-streak", "new-failure"])
async def test_a_persons_fire_now_right_after_a_failure_runs_one_cycle(
    svc, _nosleep, ledger_patrol, count, paid
):
    """A person's press at a failure count whose deferral is not paid yet fires a cycle;
    it pays that count's deferral, so the next scheduled tick does not fire again. It
    defers nothing, so it sends no notice: the next deferral sends the one still owed."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = count
    if paid is not None:
        svc._ledger_backoff_paid[loop.id] = paid

    armed, _why, status = await svc.fire_now(loop.id)
    assert armed is not None and status == 200
    await _tick(svc, loop)  # the tick the press armed

    assert len(fired) == 1
    assert svc._loops[loop.id].active is True
    assert [ev for ev, _id in events if ev == "backing_off"] == []
    await _tick(svc, loop)  # the press paid this count: it fires, nothing is deferred
    assert len(fired) == 2

    await _fail(svc, loop)
    delays.clear()
    await _tick(svc, loop)
    assert delays == [min(600 * 2 ** (count - 4), 3600)] and len(fired) == 2
    notices = [ev for ev, _id in events if ev == "backing_off"]
    assert notices == (["backing_off"] if count == 5 else [])
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_turn_that_lands_while_the_board_is_read_ends_the_back_off(
    svc, _nosleep, ledger_patrol, monkeypatch
):
    """The streak is read again after the board: a turn that landed meanwhile cleared it,
    so the wake is not deferred and no record is left to refuse a worker's push."""
    from kiro_crew.autonudge_service import tick_bounds

    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    aio = asyncio.get_running_loop()

    async def landed() -> None:
        svc.notify_cycle_landed(SLOT)

    def board(_key):  # off the loop: the turn lands on it before this read answers
        asyncio.run_coroutine_threadsafe(landed(), aio).result(default_timeout())
        return True

    monkeypatch.setattr(tick_bounds, "_ledger_has_open_items", board)
    await _tick(svc, loop)

    assert len(fired) == 1 and loop.id not in svc._ledger_backoff_paid
    assert svc._loops[loop.id].active is True
    assert [ev for ev, _id in events if ev == "backing_off"] == []
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
    assert push[1:] == ("", 200)
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_report_during_the_paid_cycle_is_pulled_forward_as_before(
    svc, _nosleep, ledger_patrol
):
    """A worker's report that lands while the paid cycle runs meets the "already firing"
    refusal, which remembers it, so a cycle that lands re-arms at once; a report during
    the deferral itself still gets the back-off refusal and buys no cycle."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    seen: dict[str, object] = {}

    async def on_fire(lp, *_args, **_kwargs):
        fired.append(lp)
        seen["push"] = (await svc.fire_now(lp.id, defer_if_firing=True, delay=5.0))[1:]
        seen["pulled_forward"] = lp.id in svc._pulled_forward
        svc.notify_cycle_landed(lp.slot_key)  # this cycle completes
        return True

    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # deferred
    during_deferral = (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:]
    await _tick(svc, loop)  # paid: the cycle fires, and a report lands meanwhile

    assert during_deferral == ("loop is backing off after failed cycles", 409)
    assert seen["push"] == ("loop is already firing", 409)
    assert seen["pulled_forward"] is True
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_revived_after_a_stop_during_a_back_off_takes_worker_pushes(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, _events, _fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    await svc.update(loop.id, active=False)  # a person stops it
    await svc.update(loop.id, active=True)  # and revives it: a fresh run

    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert push[1:] == ("", 200)
    assert loop.id not in svc._ledger_backoff_paid
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_removed_loop_leaves_no_back_off_record(svc, _nosleep, ledger_patrol):
    """The record never holds more keys than the registered loops."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)
    assert loop.id in svc._ledger_backoff_paid

    await svc.remove(loop.id)

    assert loop.id not in svc._loops
    assert svc._ledger_backoff_paid == {}
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_worker_push_after_a_persons_press_leaves_the_press_to_fire(
    svc, _nosleep, ledger_patrol
):
    """A person presses Fire now at a failure count with no deferral paid, and a worker's
    report lands before that press's tick runs: the press's tick stays armed and keeps
    its exemptions, so it fires one cycle."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    press = await svc.fire_now(loop.id)
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert press[2] == 200 and push[1:] == ("", 200)
    assert loop.id in svc._manual_ticks and loop.id not in svc._pushed_ticks
    assert delays == [0.0]  # the push armed nothing over the press
    await _tick(svc, loop)  # the press's tick
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_worker_pushes_after_a_persons_press_buy_no_more_cycles(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await svc.fire_now(loop.id)
    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]
    assert pushes == [("", 200)] * 100 and delays == [0.0]
    await _tick(svc, loop)  # the press's tick: its one cycle

    after = [(await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)]
    assert after == [("loop is backing off after failed cycles", 409)] * 100
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_reports_refused_during_a_back_off_reach_the_next_turn(
    svc, _nosleep, runtime_fabric_on, tmp_path, monkeypatch
):
    """The refusal loses nothing: the back-off's own tick reads the real board through
    the real probe, and the turn it fires names every report made meanwhile."""
    from kiro_crew import work_ledger

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    work_ledger.ensure_conductor(SLOT, goal="ship it")
    items = []
    for n in range(2):
        created = work_ledger.apply_conductor_action(
            SLOT, "create", title=f"item {n}", acceptance={"kind": "human_approval"}
        )
        item_id = str(created["item"].item_id)
        work_ledger.apply_conductor_action(
            SLOT, "bind", item_id=item_id, worker_session_key=f"chat-worker-{n}"
        )
        items.append(item_id)
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    live = svc._loops[loop.id]
    live.monitor = MonitorState(
        kind="work-ledger", target=SLOT, objective="review_ready", created_ts=1_000.0
    )
    live.gate = True
    briefs: list[str] = []

    async def on_fire(lp, *_args, **_kwargs):
        fired.append(lp)
        briefs.append(svc.pending_wake_briefs(lp.id))
        return True

    svc._on_fire = on_fire
    assert await svc._monitor_tick_is_quiet(live) is True  # no report yet
    live.consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    for item_id, status in zip(items, ("done", "blocked")):
        work_ledger.apply_worker_report(SLOT, item_id, status=status, summary="reported")
        push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
        assert push[1:] == ("loop is backing off after failed cycles", 409)
    assert fired == [] and delays == [600]

    await _tick(svc, loop)  # the back-off's own tick

    assert len(fired) == 1
    assert f"item={items[0]} status=done" in briefs[0]
    assert f"item={items[1]} status=blocked" in briefs[0]
    await _stop_and_drain(svc)


# -- With the runtime fabric off the patrol stands down and takes pushes as main -----


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", [False, True], ids=["tick", "fire-now"])
async def test_off_a_watched_patrol_with_open_items_stands_down_as_main(
    svc, _nosleep, _watched_board, caplog, pressed, monkeypatch
):
    """No back-off, no notice, no paid record; a press buys no turn past the bound; and a
    worker's push meets main's refusal, not the back-off's."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    if pressed:
        assert (await svc.fire_now(loop.id))[2] == 200

    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        await _tick(svc, loop)

    assert svc._loops[loop.id].active is False
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert fired == [] and delays == ([0.0] if pressed else [])
    assert [ev for ev, _id in events if ev in ("expired", "backing_off")] == ["expired"]
    assert svc._ledger_backoff_paid == {}
    stood_down = f"AutoNudge: loop {loop.id} stood down — 5 consecutive cycles failed"
    said = [r for r in caplog.records if r.name == "kiro_crew.autonudge"]
    assert [r.levelname for r in said if r.getMessage().startswith(stood_down)] == ["WARNING"]
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
    assert push[1:] == ("loop is not active", 409)
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_off_a_worker_push_after_a_persons_press_re_arms_as_main(
    svc, _nosleep, _watched_board, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, _fired = _recorded(svc)

    await svc.fire_now(loop.id)
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert push[1:] == ("", 200)
    assert loop.id in svc._pushed_ticks and len(delays) == 2
    await _stop_and_drain(svc)


# -- A back-off deferral moves the loop's deadline with it ---------------------------


class _FrozenTime:
    """``firing``'s ``time`` module with its wall clock held at one instant."""

    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        import time as real_time

        return getattr(real_time, name)


@pytest.fixture
def frozen_clock(monkeypatch) -> _FrozenTime:
    import time as real_time

    from kiro_crew import fabric_autonudge_firing as firing_fabric
    from kiro_crew.autonudge_service import firing

    clock = _FrozenTime(real_time.time())
    monkeypatch.setattr(firing, "time", clock)
    # The back-off's deadline is set by the fabric's part (``firing_fabric``).
    monkeypatch.setattr(firing_fabric, "time", clock)
    return clock


@pytest.mark.asyncio
async def test_a_deferral_stores_announces_and_persists_the_deadline_it_arms(
    svc, _nosleep, ledger_patrol, frozen_clock, monkeypatch
):
    """The dashboard reads the countdown off ``next_due_ts``: a deferral that left the
    passed deadline in place read as "due" and disabled the person's Fire now."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, _fired = _recorded(svc)
    persists: list[str] = []
    monkeypatch.setattr(svc, "_persist_soon", lambda: persists.append("soon"))
    svc._loops[loop.id].consecutive_failed_cycles = 7  # 600 s doubled twice: 2400 s
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it

    await _tick(svc, loop)

    assert delays == [2400]
    assert svc._loops[loop.id].next_due_ts == frozen_clock.now + 2400
    assert persists and ("updated", loop.id) in events
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_persons_turn_during_a_back_off_arms_one_interval_and_keeps_the_deadline(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    """A person's turn in the conductor's chat cancels the deferral's timer; its end
    re-arms toward the stored deadline, capped at one interval, and leaves the deadline
    as stored. So the cycle fires up to one interval after that turn, earlier than the
    countdown the popover reads off ``next_due_ts``, and nothing re-announces it."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7  # 600 s doubled twice: 2400 s
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    assert delays == [2400]
    stored = svc._loops[loop.id].next_due_ts
    assert stored == frozen_clock.now + 2400
    announced = len(events)

    svc.notify_user_input(SLOT, human=True)
    svc.notify_turn_complete(SLOT)

    assert delays == [2400, pytest.approx(600, abs=1)]  # min(remaining, idle_secs)
    assert svc._loops[loop.id].next_due_ts == stored
    assert ("updated", loop.id) not in events[announced:]
    assert fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_restart_during_a_back_off_resumes_on_the_deferred_deadline(
    svc, store_dir, _nosleep, ledger_patrol, frozen_clock
):
    """The stored deadline survives a restart; the boot replay's tick then pays the
    count's deferral again (the paid record is in memory only) and stores that one."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, _fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    deferred_to = frozen_clock.now + 2400
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    re_delays, _re_events, re_fired = _recorded(reloaded)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].next_due_ts == deferred_to
        assert re_delays == [0.0]  # a work-ledger patrol replays at boot
        frozen_clock.now += 60
        await _tick(reloaded, loop)  # the replay's tick
        assert re_delays == [0.0, 2400] and re_fired == []
        assert reloaded._loops[loop.id].next_due_ts == frozen_clock.now + 2400
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.asyncio
async def test_a_persons_fire_now_during_a_back_off_runs_one_cycle_at_once(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)  # backing off
    assert svc._loops[loop.id].next_due_ts > frozen_clock.now  # the popover shows a countdown

    armed, _why, status = await svc.fire_now(loop.id)
    assert armed is not None and status == 200 and delays == [600, 0.0]
    await _tick(svc, loop)  # the press's tick

    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_reports_during_a_back_off_with_its_deadline_buy_no_cycle(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    assert svc._loops[loop.id].next_due_ts == frozen_clock.now + 600

    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]

    assert pushes == [("loop is backing off after failed cycles", 409)] * 100
    assert fired == [] and delays == [600]
    await _stop_and_drain(svc)


# -- The paid recovery turn: a worker's report waits for the next tick ---------------


async def _paid_cycle_delivered(svc: AutoNudgeService, loop: NudgeLoop) -> list[NudgeLoop]:
    """Defer at the bound, then run the paid tick: its cycle is delivered and its turn runs."""
    _delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # deferred
    await _tick(svc, loop)  # paid: the recovery cycle goes out
    assert len(fired) == 1 and svc._loops[loop.id].next_due_ts == 0.0
    return fired


@pytest.mark.asyncio
async def test_a_report_during_the_paid_recovery_turn_is_refused_and_arms_nothing(
    svc, _nosleep, ledger_patrol
):
    """While a failing patrol's paid recovery turn runs, a worker's push answers 409 and
    arms no tick, records no pull-forward and marks nothing."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    await _paid_cycle_delivered(svc, loop)
    delays: list[float] = []
    svc._arm_timer = lambda lp, delay=None, **_kw: delays.append(delay)  # type: ignore[method-assign]

    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]

    assert pushes == [("loop is backing off after failed cycles", 409)] * 100
    assert delays == []
    assert loop.id not in svc._pushed_ticks and loop.id not in svc._pulled_forward
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_no_report_tick_runs_into_the_paid_recovery_turn_or_after_it_dies(
    svc, ledger_patrol, monkeypatch
):
    """With real timers: a report filed while the paid recovery turn is alive runs no
    tick, so no wake is steered into that turn and none is left to start a turn once it
    dies. The dashboard steers a wake fired at a busy slot into its running turn, and a
    turn that dies re-queues an unconsumed steer as a turn of its own, past the back-off.
    Waits longer than the push window never end here; shorter ones end at once."""
    from kiro_crew.autonudge_service import subject_reads

    never = asyncio.Event()

    async def nap(secs: float, _due: float = 0.0) -> None:
        if secs > 5.0:
            await never.wait()  # cancelled by the service's stop
        await asyncio.sleep(0)

    async def not_quiet(_loop) -> bool:
        return False  # every report moved the board

    monkeypatch.setattr(subject_reads, "_nap", nap)
    monkeypatch.setattr(svc, "_monitor_tick_is_quiet", not_quiet)
    turn = {"alive": False}
    started: list[str] = []
    steered: list[str] = []

    async def on_fire(lp, *_args, **_kwargs):
        if turn["alive"]:
            steered.append(lp.id)  # into the running turn, then re-queued when it dies
        else:
            started.append(lp.id)
            turn["alive"] = True
        return True

    await svc.start()
    loop = await svc.add(slot_key=SLOT, message="go", idle_secs=600)
    svc._cancel_timer(loop.id)
    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await svc._timer(svc._loops[loop.id], 0.0)  # deferred: its timer waits out the back-off
    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id], 0.0)  # paid: the recovery turn starts and stays alive
    assert started == [loop.id] and turn["alive"] is True

    for _report in range(100):
        await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
    armed = svc._timers.get(loop.id)
    if armed is not None:
        await asyncio.wait_for(armed, timeout=30)  # a report tick, if one was armed
    assert steered == []

    await _fail(svc, loop)  # the recovery turn dies: six in a row
    turn["alive"] = False
    svc.notify_turn_complete(SLOT)
    await svc._timer(svc._loops[loop.id], 0.0)  # the next try pays the new count's deferral
    assert started == [loop.id] and steered == []
    assert svc._loops[loop.id].next_due_ts > 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_after_a_landed_recovery_turn_the_next_tick_reads_the_reports(
    svc, _nosleep, ledger_patrol
):
    """Reports refused during the paid recovery turn are not lost: once that turn lands,
    the loop re-arms one interval out and that tick fires a cycle, which reads the
    board. The bound is one interval of delay for those reports."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    fired = await _paid_cycle_delivered(svc, loop)
    delays: list[float] = []
    svc._arm_timer = lambda lp, delay=None, **_kw: delays.append(delay)  # type: ignore[method-assign]
    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]
    assert pushes == [("loop is backing off after failed cycles", 409)] * 100

    svc.notify_cycle_landed(SLOT)  # the recovery turn landed
    svc.notify_turn_complete(SLOT)
    assert delays == [pytest.approx(600, abs=1)]  # one interval
    await _tick(svc, loop)  # that tick

    assert len(fired) == 2 and loop.id not in svc._ledger_backoff_paid
    await _stop_and_drain(svc)
