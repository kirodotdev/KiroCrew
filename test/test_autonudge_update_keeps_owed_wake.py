"""A settings update or a typed message keeps the wake a running loop still owes.

A gated loop whose fire met a busy chat keeps its wake claim and the kernel's wake
text (``_pending_monitor_wake``) for the retry, because the kernel has already
deduped that observation and the retry never re-reads the probe. ``update()`` on
that loop -- a new interval, banner or cycle cap from the goal popover, or the
Bot's own ``monitor_update`` -- re-arms its timer with the new settings, and a
message typed into the chat defers the timer to that turn's end. Replacing or
deferring a timer is not cancelling a cycle (``_arm_timer`` keeps the claims for
that reason), so the loop must still deliver the wake it owed, text included. A
pause is a cancelled cycle and drops it (the control below).
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import irq
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.monitoring.models import MONITOR_STATE_VERSION, MonitorState

CONDUCTOR = "chat-conductor"
_WAKE = "[work-ledger wake] item=it_1 status=done"


def _patrol(next_due_ts: float) -> NudgeLoop:
    return NudgeLoop(
        id="loop-wl",
        slot_key=CONDUCTOR,
        message="patrol the work ledger",
        idle_secs=1200,
        next_due_ts=next_due_ts,
        monitor=MonitorState(
            kind="work-ledger",
            target=CONDUCTOR,
            objective="review_ready",
            created_ts=1_000.0,
            version=MONITOR_STATE_VERSION,
        ),
        gate=True,
    )


async def _owing_patrol(tmp_path, *, own_turn: bool = False) -> tuple[AutoNudgeService, NudgeLoop]:
    """A patrol whose tick saw a worker's report and whose fire met a busy chat.

    By default the deadline that just came due is the tick that met the busy chat.
    With *own_turn* the busy turn is the patrol's own delivered turn, whose
    deadline stays cleared until that turn ends.
    """
    service = AutoNudgeService(base_dir=tmp_path / "svc")
    loop = _patrol(0.0 if own_turn else time.time() - 1)
    service._loops[loop.id] = loop
    with patch.object(irq, "poll", return_value=irq.Verdict(irq.Outcome.WAKE, _WAKE)):
        assert await service._monitor_tick_is_quiet(loop) is False
    # The tick's own timer, so the refusal's backoff re-arm replaces a live task.
    service._arm_timer(loop, delay=3600)
    service._on_fire = AsyncMock(return_value=False)
    await service._run_fire_cycle(loop)
    assert service.pending_wake_briefs(loop.id) == _WAKE, "precondition: the wake is owed"
    assert loop.id in service._timers, "precondition: the loop is armed for the retry"
    return service, loop


async def _text_of_next_delivery(service: AutoNudgeService, loop: NudgeLoop) -> str:
    """What the fire path reads for the next delivered turn (``pending_wake_briefs``)."""
    seen: list[str] = []

    async def deliver(fired):
        seen.append(service.pending_wake_briefs(fired.id))
        return True

    service._on_fire = deliver
    await service._run_fire_cycle(loop)
    assert len(seen) == 1, "exactly one turn was delivered"
    return seen[0]


def _record_turn_end_arms(service: AutoNudgeService) -> list[float | None]:
    """The delay of every arm ``notify_turn_complete`` makes from here on."""
    delays: list[float | None] = []
    real_arm = service._arm_timer

    def _recording_arm(armed, delay=None):
        delays.append(delay)
        return real_arm(armed, delay=delay)

    service._arm_timer = _recording_arm
    return delays


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"idle_secs": 1800},
        {"banner": "quiet patrol"},
        {"max_cycles": 40},
        {"max_runtime_secs": 86_400},
        {"message": "patrol the work ledger, and say which item moved"},
        # The idempotent resume an API or app caller may send a running loop.
        {"active": True},
    ],
    ids=["interval", "banner", "cycle-cap", "runtime-budget", "reworded", "already-running"],
)
async def test_a_settings_update_keeps_the_owed_wake(tmp_path, change):
    service, loop = await _owing_patrol(tmp_path)
    try:
        updated = await service.update(loop.id, **change)
        assert updated is loop and loop.active, "the update committed and the loop runs on"
        assert loop.id in service._timers, "and is re-armed with its new settings"
        assert (
            service.pending_wake_briefs(loop.id) == _WAKE
        ), "the update re-armed the loop; it did not cancel the cycle that owes this wake"
        text = await _text_of_next_delivery(service, loop)
        assert text == _WAKE, "the retried wake must name the item that moved"
        assert loop.monitor is not None and loop.monitor.wakes == 1, "and count as a wake"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_pause_drops_the_owed_wake(tmp_path):
    """Control: a pause cancels the cycle, and a cancelled cycle drops its claim."""
    service, loop = await _owing_patrol(tmp_path)
    try:
        await service.update(loop.id, active=False)
        assert not loop.active
        assert service.pending_wake_briefs(loop.id) == ""
        assert loop.id not in service._pending_floor_tick
    finally:
        service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("deferral", ["typed-message", "own-turn-update"])
@pytest.mark.parametrize("end", ["pause", "remove"])
async def test_a_cycle_that_ends_after_a_deferral_drops_the_owed_wake(tmp_path, deferral, end):
    """A deferral keeps the owed wake with no timer armed; a pause or removal still drops it.

    A typed message, or an update while the patrol's own turn runs, leaves the wake
    owed with nothing armed. A cycle that then ends must not hand that wake to a
    later resume, or to a loop that reuses the id.
    """
    service, loop = await _owing_patrol(tmp_path, own_turn=deferral == "own-turn-update")
    try:
        if deferral == "typed-message":
            service.notify_user_input(CONDUCTOR, human=True)
        else:
            await service.update(loop.id, idle_secs=1800)
        assert loop.id not in service._timers, "precondition: nothing is armed"
        assert service.pending_wake_briefs(loop.id) == _WAKE, "precondition: the wake is kept"
        if end == "pause":
            await service.update(loop.id, active=False)
        else:
            assert await service.remove(loop.id)
        assert service.pending_wake_briefs(loop.id) == "", "the ended cycle drops the owed wake"
        assert loop.id not in service._pending_floor_tick
    finally:
        service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("own_turn", [False, True], ids=["deadline-set", "own-turn"])
async def test_the_turn_end_retries_the_owed_wake_at_once(tmp_path, own_turn):
    """The busy chat's turn ends after a new interval was saved: the owed wake goes now.

    ``notify_turn_complete`` retries an owed wake at delay zero. Without the claim it
    arms toward the deadline, which the interval change moved a whole new interval
    out, or, while the patrol's own turn runs, starts a whole new interval (30
    minutes here). That own-turn case arms nothing at the update, so the turn end is
    the only retry the wake gets.
    """
    service, loop = await _owing_patrol(tmp_path, own_turn=own_turn)
    try:
        await service.update(loop.id, idle_secs=1800)
        assert service.pending_wake_briefs(loop.id) == _WAKE, "the update kept the owed wake"
        delays = _record_turn_end_arms(service)
        service.notify_turn_complete(CONDUCTOR)
        assert len(delays) == 1, "the turn end armed the loop once"
        assert (
            delays[0] == 0.0
        ), f"the owed wake must be retried as the turn ends, not {delays[0]!r} s later"
    finally:
        service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("human", [False, True], ids=["app", "person"])
async def test_a_typed_message_defers_the_owed_wake_to_its_turn_end(tmp_path, human):
    """A message sent into the busy chat defers the loop's timer; the wake still goes.

    ``notify_user_input`` cancels the timer so a nudge never races the user's turn,
    and that turn's end retries the owed wake at once with its text still owed.
    """
    service, loop = await _owing_patrol(tmp_path)
    try:
        service.notify_user_input(CONDUCTOR, human=human)
        assert loop.id not in service._timers, "the timer waits for the user's turn"
        assert service.pending_wake_briefs(loop.id) == _WAKE, "deferring kept the owed wake"
        delays = _record_turn_end_arms(service)
        service.notify_turn_complete(CONDUCTOR)
        assert delays == [0.0], "the user turn's end retries the owed wake at once"
        assert service.pending_wake_briefs(loop.id) == _WAKE, "and that retry carries its text"
    finally:
        service.stop()
