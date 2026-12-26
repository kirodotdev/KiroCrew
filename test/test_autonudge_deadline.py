"""Deadline-preserving countdown tests for AutoNudgeService.

The loop's schedule anchors on ``NudgeLoop.next_due_ts``: user turns cancel
the pending timer task but never push the deadline back, delivered fires clear
it so the next cycle starts fresh from the nudge turn's end, and restarts
resume the persisted countdown instead of resetting it.
"""

from __future__ import annotations

import json
import time

import pytest

from kiro_crew.autonudge import _OVERDUE_REARM_SECS, AutoNudgeService, NudgeLoop


@pytest.fixture(autouse=True)
def _enable(monkeypatch):
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture
def svc(tmp_path):
    return AutoNudgeService(base_dir=tmp_path)


def _capture_arm_delays(svc: AutoNudgeService) -> list[float | None]:
    """Spy on ``_arm_timer`` (the raw arming mechanism) recording each delay."""
    delays: list[float | None] = []
    orig = svc._arm_timer

    def spy(loop: NudgeLoop, delay: float | None = None) -> None:
        delays.append(delay)
        orig(loop, delay)

    svc._arm_timer = spy  # type: ignore[method-assign]
    return delays


@pytest.mark.asyncio
async def test_add_sets_and_persists_deadline(svc, tmp_path):
    """add() anchors the first deadline at arm time and writes it to the store."""
    await svc.start()
    before = time.time()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    after = time.time()
    assert before + 100 <= loop.next_due_ts <= after + 100
    raw = json.loads((tmp_path / "autonudge.json").read_text(encoding="utf-8"))
    assert raw["loops"][0]["next_due_ts"] == loop.next_due_ts
    svc.stop()


@pytest.mark.asyncio
async def test_user_turn_resumes_remaining_time_not_full_interval(svc):
    """The core fix: chatting defers the fire but does not restart the countdown."""
    await svc.start()
    delays = _capture_arm_delays(svc)
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    loop.next_due_ts = time.time() + 37  # mid-countdown
    svc.notify_user_input("chat-1-123")
    assert loop.id not in svc._timers  # pending fire cancelled — never mid-turn
    svc.notify_turn_complete("chat-1-123")
    assert loop.id in svc._timers
    resumed = delays[-1]
    assert resumed is not None and 35 <= resumed <= 38  # remaining, NOT 100
    assert time.time() + 30 < loop.next_due_ts  # deadline itself untouched
    svc.stop()


@pytest.mark.asyncio
async def test_deadline_passed_mid_turn_fires_after_overdue_beat(svc):
    """A deadline that lapsed during a user turn fires shortly after it ends."""
    await svc.start()
    delays = _capture_arm_delays(svc)
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    loop.next_due_ts = time.time() - 50  # went due while the user was chatting
    svc.notify_turn_complete("chat-1-123")
    assert delays[-1] == float(_OVERDUE_REARM_SECS)
    svc.stop()


@pytest.mark.asyncio
async def test_delivered_fire_clears_deadline_then_turn_end_starts_fresh(svc, monkeypatch):
    """The loop's own cycles keep the historical semantics: full interval from turn end."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop):
        fired.append(loop)
        return True

    svc._on_fire = on_fire
    import kiro_crew.autonudge as _an

    async def _nosleep(_secs):
        return None

    monkeypatch.setattr(_an.asyncio, "sleep", _nosleep)
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    await svc._timers[loop.id]
    assert len(fired) == 1
    assert loop.next_due_ts == 0.0  # cleared on delivery
    # Persisted too — a restart during the nudge turn must not resume a spent
    # countdown.
    raw = json.loads((svc._path).read_text(encoding="utf-8"))
    assert raw["loops"][0]["next_due_ts"] == 0.0
    # The nudge turn's end starts the next full cycle.
    before = time.time()
    svc.notify_turn_complete("chat-1-123")
    assert loop.next_due_ts >= before + 100
    svc.stop()


@pytest.mark.asyncio
async def test_turn_end_after_fire_announces_the_new_deadline(svc):
    """The ``fired`` frame carries a cleared deadline; the re-arm must publish one.

    Without a frame the dashboard keeps the 0 and reads "not yet scheduled" until reload.
    Resuming an unchanged countdown after a user turn publishes nothing.
    """

    async def on_fire(loop):
        return True

    svc._on_fire = on_fire
    events: list[tuple[str, float]] = []
    svc.subscribe(lambda event, loop: events.append((event, loop.next_due_ts if loop else -1)))
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    svc._arm_timer(loop, delay=0)
    await svc._timers[loop.id]
    assert ("fired", 0.0) in events
    events.clear()
    svc.notify_turn_complete("chat-1-123")
    assert events == [("updated", loop.next_due_ts)]
    assert loop.next_due_ts > 0
    events.clear()
    svc.notify_user_input("chat-1-123")
    svc.notify_turn_complete("chat-1-123")
    assert events == []
    svc.stop()


@pytest.mark.asyncio
async def test_quiet_gated_tick_announces_the_new_deadline(svc):
    """A quiet tick spends no turn, so no turn end announces the deadline it sets.

    Without a frame the dashboard keeps the old deadline and reads "due" once it
    passes. A pushed quiet tick that keeps the earlier deadline publishes nothing.
    """

    async def on_fire(loop):  # pragma: no cover - a quiet tick spends no turn
        raise AssertionError("a quiet tick must not fire")

    async def quiet(loop):
        return True

    svc._on_fire = on_fire
    svc._monitor_tick_is_quiet = quiet  # type: ignore[method-assign]
    events: list[tuple[str, float]] = []
    svc.subscribe(lambda event, loop: events.append((event, loop.next_due_ts if loop else -1)))
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    stale = loop.next_due_ts - 50
    loop.next_due_ts = stale
    events.clear()
    await svc._timer(loop, delay=0)
    assert loop.next_due_ts > stale
    assert events == [("updated", loop.next_due_ts)]
    events.clear()
    svc._pushed_ticks.add(loop.id)
    await svc._timer(loop, delay=0)
    assert events == []
    svc.stop()


@pytest.mark.asyncio
async def test_deferred_turn_end_rearm_announces_the_new_deadline(svc):
    """A turn that ends inside the fire window is re-armed when the window closes.

    That deferred re-arm sets the deadline too, so it must publish it as well.
    """
    events: list[tuple[str, float]] = []

    async def on_fire(loop):
        # The nudge turn ends while the fire window is still open.
        svc.notify_turn_complete("chat-1-123")
        return True

    svc._on_fire = on_fire
    svc.subscribe(lambda event, loop: events.append((event, loop.next_due_ts if loop else -1)))
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    events.clear()
    svc._arm_timer(loop, delay=0)
    await svc._timers[loop.id]
    assert loop.next_due_ts > 0
    assert events[-1] == ("updated", loop.next_due_ts)
    svc.stop()


@pytest.mark.asyncio
async def test_restart_resumes_persisted_countdown(tmp_path):
    """Remaining time survives a gateway restart; an overdue loop fires soon."""
    svc1 = AutoNudgeService(base_dir=tmp_path)
    await svc1.start()
    await svc1.add(slot_key="chat-1-123", message="go", idle_secs=200)
    svc1.stop()
    # Simulate elapsed downtime by rewriting the persisted deadlines.
    raw = json.loads((tmp_path / "autonudge.json").read_text(encoding="utf-8"))
    raw["loops"][0]["next_due_ts"] = time.time() + 42
    raw["loops"].append(
        dict(raw["loops"][0], id="deadbeef", slot_key="chat-2-456", next_due_ts=time.time() - 99)
    )
    (tmp_path / "autonudge.json").write_text(json.dumps(raw), encoding="utf-8")
    # No digest record, so the next start adopts the rewritten rows.
    svc1._store.row_digests_path.unlink()

    svc2 = AutoNudgeService(base_dir=tmp_path)
    delays = _capture_arm_delays(svc2)
    await svc2.start()
    assert len(delays) == 2
    in_future, overdue = delays
    assert in_future is not None and 40 <= in_future <= 43
    assert overdue == float(_OVERDUE_REARM_SECS)
    svc2.stop()


@pytest.mark.asyncio
async def test_loops_overdue_at_boot_queue_in_order_for_the_boot_pacer(tmp_path):
    """Overdue loops do not all wake their sessions at once after a restart.

    Each overdue loop is queued, in order, on the boot pacer ahead of its overdue
    beat; a loop whose deadline is still ahead keeps its own countdown and is not
    queued. How fast the queue drains is ``test_autonudge_boot_pacer.py``.
    """
    svc1 = AutoNudgeService(base_dir=tmp_path)
    await svc1.start()
    await svc1.add(slot_key="chat-1-123", message="go", idle_secs=200)
    svc1.stop()
    raw = json.loads((tmp_path / "autonudge.json").read_text(encoding="utf-8"))
    first = raw["loops"][0]
    # Fixed instants, so the test reads no clock: 1.0 is long past, 4102444800 is 2100.
    raw["loops"] = [
        dict(first, id="a1", slot_key="chat-1-1", next_due_ts=1.0),
        dict(first, id="b2", slot_key="chat-2-2", next_due_ts=4102444800.0),
        dict(first, id="c3", slot_key="chat-3-3", next_due_ts=1.0),
        dict(first, id="d4", slot_key="chat-4-4", next_due_ts=1.0),
    ]
    (tmp_path / "autonudge.json").write_text(json.dumps(raw), encoding="utf-8")
    # No digest record, so the next start adopts the rewritten rows.
    svc1._store.row_digests_path.unlink()

    svc2 = AutoNudgeService(base_dir=tmp_path)
    delays = _capture_arm_delays(svc2)
    await svc2.start()
    beat = float(_OVERDUE_REARM_SECS)
    # Every countdown is the loop's own; the pacing is a turn ahead of it, so a
    # countdown that ends early on a subject read cannot undo it.
    assert delays == [beat, 200.0, beat, beat]
    assert svc2._boot_pacer._order == ["a1", "c3", "d4"]
    svc2.stop()


@pytest.mark.asyncio
async def test_a_queued_loop_waits_its_turn_before_the_countdown(svc, monkeypatch):
    """The boot turn comes ahead of the countdown, and is used once.

    The countdown may end early on a subject read; the turn cannot, so a queued
    loop never fires before its place in the boot order.
    """
    import asyncio as _asyncio

    from kiro_crew.autonudge_service import firing

    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    svc._cancel_timer(loop.id)
    calls: list[tuple[str, float]] = []

    async def _turn(loop_id: str) -> None:
        calls.append(("turn", 0.0))

    async def _countdown(_svc, _loop, secs: float) -> None:
        calls.append(("countdown", secs))
        raise _asyncio.CancelledError

    monkeypatch.setattr(svc._boot_pacer, "wait_turn", _turn)
    monkeypatch.setattr(firing, "sleep_until_cycle", _countdown)
    await svc._timer(loop, delay=10.0)
    assert calls == [("turn", 0.0), ("countdown", 10.0)]
    svc.stop()


@pytest.mark.asyncio
async def test_a_cancelled_timer_leaves_the_boot_queue(svc):
    """A user turn that cancels a queued timer takes it out, so the next moves up."""
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    svc._boot_pacer.queue([loop.id])
    svc.notify_user_input("chat-1-123")
    assert not svc._boot_pacer.queued(loop.id)
    svc.stop()


@pytest.mark.asyncio
async def test_legacy_store_entry_without_deadline_starts_fresh(tmp_path):
    """A store written before the field existed loads and arms a full countdown."""
    (tmp_path / "autonudge.json").write_text(
        json.dumps(
            {
                "version": 1,
                "loops": [
                    {
                        "id": "cafe0001",
                        "slot_key": "chat-1-123",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    svc = AutoNudgeService(base_dir=tmp_path)
    delays = _capture_arm_delays(svc)
    await svc.start()
    loop = next(iter(svc._loops.values()))
    assert loop.next_due_ts >= time.time() + 118
    assert delays[-1] is not None and delays[-1] == pytest.approx(120, abs=2)
    svc.stop()


@pytest.mark.asyncio
async def test_update_interval_change_resets_deadline(svc):
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    loop.next_due_ts = time.time() + 5
    before = time.time()
    updated = await svc.update(loop.id, idle_secs=200)
    assert updated is not None
    assert updated.next_due_ts >= before + 200
    svc.stop()


@pytest.mark.asyncio
async def test_update_message_only_preserves_deadline(svc):
    """monitor_update refining the instruction must not delay the next check."""
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    due = time.time() + 50
    loop.next_due_ts = due
    delays = _capture_arm_delays(svc)
    updated = await svc.update(loop.id, message="check harder")
    assert updated is not None and updated.next_due_ts == due
    assert delays[-1] is not None and delays[-1] <= 51  # remaining, NOT 100
    svc.stop()


@pytest.mark.asyncio
async def test_deactivate_clears_deadline_and_revival_starts_fresh(svc):
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    await svc.update(loop.id, active=False)
    assert loop.next_due_ts == 0.0
    assert loop.id not in svc._timers
    before = time.time()
    await svc.update(loop.id, active=True)
    assert loop.next_due_ts >= before + 100
    svc.stop()


@pytest.mark.asyncio
async def test_near_deadline_resumes_with_remaining_not_overdue_beat(svc):
    """A deadline closer than the overdue beat still fires at the deadline —
    the beat applies only to deadlines already in the past."""
    await svc.start()
    delays = _capture_arm_delays(svc)
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    loop.next_due_ts = time.time() + 5  # nearer than _OVERDUE_REARM_SECS
    svc.notify_turn_complete("chat-1-123")
    resumed = delays[-1]
    assert resumed is not None and 3 <= resumed <= 5
    svc.stop()


@pytest.mark.asyncio
async def test_malformed_persisted_deadline_degrades_to_fresh(tmp_path):
    """Non-numeric, negative, or non-finite stored timer fields must not crash
    start() or poison emitted JSON — each degrades to a sane value."""
    (tmp_path / "autonudge.json").write_text(
        json.dumps(
            {
                "version": 1,
                "loops": [
                    {
                        "id": "cafe0001",
                        "slot_key": "chat-1-123",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                        "next_due_ts": None,
                    },
                    {
                        "id": "cafe0002",
                        "slot_key": "chat-2-456",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                        "next_due_ts": "soon",
                    },
                    {
                        "id": "cafe0003",
                        "slot_key": "chat-3-789",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                        "next_due_ts": -7.5,
                    },
                    {
                        "id": "cafe0004",
                        "slot_key": "chat-4-012",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                        "next_due_ts": 1e309,  # parses to inf — invalid JSON on re-emit
                    },
                    {
                        "id": "cafe0005",
                        "slot_key": "chat-5-345",
                        "message": "go",
                        "idle_secs": "soon",  # string interval — arm arithmetic input
                        "active": True,
                    },
                    {
                        "id": "cafe0006",
                        "slot_key": "chat-6-678",
                        "message": "go",
                        "idle_secs": 120,
                        "active": True,
                        # JSON ints are arbitrary-precision: float(10**400) raises
                        # OverflowError instead of returning inf. The repair must
                        # swallow it — a skipped entry would be DELETED by the
                        # next persist, not just mis-timed.
                        "next_due_ts": 10**400,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    svc = AutoNudgeService(base_dir=tmp_path)
    await svc.start()  # must not raise
    assert len(svc._loops) == 6  # no entry skipped — a skip would delete it on next persist
    now = time.time()
    for loop in svc._loops.values():
        if loop.id == "cafe0005":
            assert loop.idle_secs == 15  # repaired to _MIN_IDLE_SECS
            assert loop.next_due_ts >= now + 13
        else:
            assert loop.idle_secs == 120
            assert loop.next_due_ts >= now + 118  # degraded to a fresh countdown
        assert loop.next_due_ts < now + 200  # finite — inf repaired, not kept
        assert loop.id in svc._timers
    # The repaired store must round-trip as strictly valid JSON.
    json.loads(json.dumps(svc._serialize_state(), allow_nan=False))
    svc.stop()


@pytest.mark.asyncio
async def test_update_during_nudge_turn_leaves_arm_to_turn_end(svc, monkeypatch):
    """A monitor_update landing while the nudge turn is still running (deadline
    cleared by the delivered fire) must not anchor the next interval mid-turn:
    the deadline stays unset and unarmed until notify_turn_complete."""
    import asyncio as _aio

    async def on_fire(loop):
        return True

    svc._on_fire = on_fire
    import kiro_crew.autonudge as _an

    real_sleep = _aio.sleep

    async def _nosleep(_secs):
        return None

    monkeypatch.setattr(_an.asyncio, "sleep", _nosleep)
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    await svc._timers[loop.id]  # delivered fire; deadline cleared, turn "running"
    monkeypatch.setattr(_an.asyncio, "sleep", real_sleep)
    updated = await svc.update(loop.id, message="check harder")
    assert updated is not None and updated.next_due_ts == 0.0
    assert loop.id not in svc._timers  # turn end owns the next arm
    # An interval change mid-turn also keeps the deadline unset — the new
    # interval applies when the turn's end starts the next full countdown.
    updated = await svc.update(loop.id, idle_secs=200)
    assert updated is not None and updated.next_due_ts == 0.0
    assert loop.id not in svc._timers
    before = time.time()
    svc.notify_turn_complete("chat-1-123")
    assert loop.next_due_ts >= before + 200  # fresh countdown at the NEW interval
    assert loop.id in svc._timers
    svc.stop()


@pytest.mark.asyncio
async def test_turn_complete_fresh_deadline_is_persisted(svc, monkeypatch):
    """A deadline assigned by the turn-lifecycle hook reaches the store, so a
    restart resumes this countdown instead of restarting the interval."""
    import asyncio as _aio

    async def on_fire(loop):
        return True

    svc._on_fire = on_fire
    import kiro_crew.autonudge as _an

    real_sleep = _aio.sleep

    async def _nosleep(_secs):
        return None

    monkeypatch.setattr(_an.asyncio, "sleep", _nosleep)
    await svc.start()
    loop = await svc.add(slot_key="chat-1-123", message="go", idle_secs=100)
    await svc._timers[loop.id]  # fire once; persists next_due_ts = 0
    monkeypatch.setattr(_an.asyncio, "sleep", real_sleep)  # keep the re-arm parked
    before = time.time()
    svc.notify_turn_complete("chat-1-123")  # assigns fresh deadline + schedules persist
    assert loop.next_due_ts >= before + 100
    for task in list(svc._inflight_adds):
        await task
    raw = json.loads((svc._path).read_text(encoding="utf-8"))
    assert raw["loops"][0]["next_due_ts"] == loop.next_due_ts
    svc.stop()
