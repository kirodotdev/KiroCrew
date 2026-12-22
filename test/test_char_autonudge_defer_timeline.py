"""Characterization: an AutoNudge prompt loop DEFERS a fire a user turn covers.

Event-routing plan, Phase 0 (contract row "AutoNudge DEFERS on user input, keeps
the deadline"). The proposal's worked timeline, pinned end to end on one virtual
clock:

* 09:00 a 30-minute loop is armed, due 09:30;
* 09:25 the user starts a turn: the pending fire is cancelled;
* 09:35 the turn ends: the deadline (09:30) is kept, so the loop fires after the
  overdue beat (``_OVERDUE_REARM_SECS``, 10 s), at 09:35:10;
* the fire is delivered, which clears the deadline;
* 09:38 the nudge turn ends: the next deadline is 30 minutes from THAT end, 10:08.

Contrast ``test_char_goal_checkin_outcomes.py``: a Bot check-in that finds the Bot
busy skips the occurrence instead. The real ``add``, ``notify_user_input``,
``notify_turn_complete``, ``_arm_from_deadline`` and ``_timer`` run; the loop's
sleep is replaced by one that moves the virtual clock by the delay it was asked to
wait, and the fire callback stands for the gateway's delivery.
"""

from __future__ import annotations

import datetime as dt

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew.autonudge import _OVERDUE_REARM_SECS, AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing, mutations, subject_reads, timers
from kiro_crew.testing.clock import ManualClock

_NINE = dt.datetime(2026, 12, 21, 9, 0, tzinfo=dt.timezone.utc).timestamp()
_SLOT = "chat-1-123"
_INTERVAL = 30 * 60


def _at(hh: int, mm: int, ss: int = 0) -> float:
    return _NINE + (hh - 9) * 3600 + mm * 60 + ss


@pytest.mark.asyncio
async def test_a_user_turn_defers_the_fire_and_the_next_cycle_counts_from_the_nudge_turn_end(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    clock = ManualClock(start=_NINE)
    for module in (timers, firing, mutations, subject_reads):
        clock.install(monkeypatch, module)
    slept: list[float] = []

    async def virtual_sleep(_svc, _loop, delay: float) -> None:
        slept.append(delay)
        clock.advance(delay)

    monkeypatch.setattr(firing, "sleep_until_cycle", virtual_sleep)
    fired_at: list[float] = []

    async def on_fire(_loop: NudgeLoop) -> bool:
        fired_at.append(clock.time())
        return True

    svc = AutoNudgeService(base_dir=tmp_path)
    svc._on_fire = on_fire
    arm_delays: list[float | None] = []
    real_arm = svc._arm_timer

    def no_task_arm(loop: NudgeLoop, delay: float | None = None) -> None:
        # Record the arm; the test runs the timer itself, so no real task sleeps.
        arm_delays.append(delay)

    await svc.start()
    try:
        svc._arm_timer = no_task_arm  # type: ignore[method-assign]
        loop = await svc.add(slot_key=_SLOT, message="keep going", idle_secs=_INTERVAL)
        assert loop.next_due_ts == _at(9, 30)

        clock.advance(_at(9, 25) - clock.time())
        svc.notify_user_input(_SLOT)
        assert loop.id not in svc._timers

        clock.advance(_at(9, 35) - clock.time())
        svc.notify_turn_complete(_SLOT)
        assert arm_delays[-1] == float(_OVERDUE_REARM_SECS) == 10.0
        assert loop.next_due_ts == _at(9, 30)  # the deadline is kept, not reset

        svc._arm_timer = real_arm  # type: ignore[method-assign]
        svc._arm_timer(loop, delay=arm_delays[-1])
        await svc._timers[loop.id]
        assert fired_at == [_at(9, 35, 10)]
        assert loop.next_due_ts == 0.0  # a delivered fire clears the deadline

        clock.advance(_at(9, 38) - clock.time())
        svc._arm_timer = no_task_arm  # type: ignore[method-assign]
        svc.notify_turn_complete(_SLOT)
        assert loop.next_due_ts == _at(10, 8)
    finally:
        svc._arm_timer = real_arm  # type: ignore[method-assign]
        svc.stop()
