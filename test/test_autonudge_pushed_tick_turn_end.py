"""A worker's pushed tick survives the conductor's turn ending, and a cancel owes it.

A worker's waking report arms the conductor's work-ledger loop one batch window ahead
(``conductor_wake``, ``fire_now(defer_if_firing=True, delay=window)``) and marks the tick
in ``_pushed_ticks`` until it runs. A conductor turn ending inside the window must keep
that tick, and a person's message or a settings update that cancels it must leave it
owed, so the next arm runs it at once rather than at the patrol deadline (the shipped
``conductor_patrol.PATROL_INTERVAL_SECS``, 300 s). Counts arms and their requested delays.
"""

from __future__ import annotations

import asyncio

import pytest
from conductor_wake_helpers import _isolated_home  # noqa: F401
from conductor_wake_helpers import CONDUCTOR, WORKER, WORKER_B, _bind, _fire, _service

from kiro_crew import conductor_wake, work_ledger
from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
from kiro_crew.testing.wait import async_wait_until

_WINDOW = 7.0


def _drive(tmp_path, monkeypatch, *hooks: str, window: float = _WINDOW, probe=None, owed=None):
    """Push one report, run *hooks* (``typed``, ``ended``, ``updated``); return the arms.

    *owed*, a list, gets whether the loop owes a replay before each hook but the first,
    and once the hooks ran.
    """
    import kiro_crew.autonudge as autonudge

    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    monkeypatch.setenv(conductor_wake.WAKE_BATCH_ENV, str(window))
    first = _bind(WORKER)
    _bind(WORKER_B)  # a second open item, so the report waits the window, not 0 s

    async def _run():
        async def _on_fire(_loop) -> bool:
            return True

        fire = {"on_fire": _on_fire} if probe is not None else {}
        svc = _service(tmp_path / "an", worker_closed=lambda _key: False, **fire)
        monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
        loop = await svc.add(
            CONDUCTOR, "patrol", idle_secs=PATROL_INTERVAL_SECS, watch="work-ledger"
        )
        arms: list[float | None] = []
        real_arm = svc._arm_timer

        def _spy(armed, delay=None) -> None:
            if armed.id == loop.id:
                arms.append(delay)
            real_arm(armed, delay)

        svc._arm_timer = _spy  # type: ignore[method-assign]
        try:
            work_ledger.apply_worker_report(CONDUCTOR, first, status="done", summary="s")
            assert await _fire(svc, WORKER) == loop.id, "precondition: the report pushed"
            if probe is not None:
                await probe(svc, loop)
            for index, hook in enumerate(hooks):
                if owed is not None and index:
                    owed.append(loop.id in svc._boot_replays)
                if hook == "typed":
                    svc.notify_user_input(CONDUCTOR, human=True)
                elif hook == "updated":
                    await svc.update(loop.id, banner="patrolling the fleet")
                elif hook == "paused":
                    await svc.update(loop.id, active=False)
                elif hook == "revived":
                    await svc.update(loop.id, active=True)
                elif hook == "deactivated":
                    assert await svc.deactivate_and_wait(loop.id)
                elif hook == "stopped":
                    svc.stop()
                elif hook == "fired":
                    await svc.fire_now(loop.id)
                elif hook == "removed":
                    svc.remove_sync(loop.id, persist=False)
                else:
                    svc.notify_turn_complete(CONDUCTOR)
            if owed is not None:
                owed.append(loop.id in svc._boot_replays)
            timer = svc._timers.get(loop.id)
            live = timer is not None and not timer.done()
            return list(arms), loop.id in svc._pushed_ticks, live
        finally:
            svc.stop()

    return asyncio.run(_run())


def test_a_report_between_turns_keeps_its_window(tmp_path, monkeypatch):
    assert _drive(tmp_path, monkeypatch) == ([_WINDOW], True, True)


def test_a_turn_ending_inside_the_window_keeps_the_pushed_tick(tmp_path, monkeypatch):
    """The report landed during the turn's last tool call; the turn then ends."""
    assert _drive(tmp_path, monkeypatch, "ended") == ([_WINDOW], True, True)


def test_a_person_turn_inside_the_window_re_arms_the_push_when_it_ends(tmp_path, monkeypatch):
    assert _drive(tmp_path, monkeypatch, "typed", "ended") == ([_WINDOW, 0.0], True, True)


def test_a_message_queued_behind_the_turn_re_arms_the_push_when_it_ends(tmp_path, monkeypatch):
    """The person's message waited for the conductor's turn, then ran as its own turn."""
    arms = _drive(tmp_path, monkeypatch, "ended", "typed", "ended")
    assert arms == ([_WINDOW, 0.0], True, True)


def test_a_settings_update_inside_the_window_re_arms_the_push(tmp_path, monkeypatch):
    arms, _pushed, live = _drive(tmp_path, monkeypatch, "updated")
    assert live and arms == [_WINDOW, 0.0], f"requested delays: {arms}"


def test_a_pause_owes_no_push_so_a_revive_starts_a_full_countdown(tmp_path, monkeypatch):
    arms, still_pushed, live = _drive(tmp_path, monkeypatch, "paused", "revived")
    assert live and not still_pushed
    assert len(arms) == 2 and arms[-1] is not None and arms[-1] > _WINDOW, f"delays: {arms}"


def test_a_pause_after_a_person_typed_drops_the_owed_push(tmp_path, monkeypatch):
    """The person's message owed the push; a pause then owes nothing, so a revive waits."""
    arms, _pushed, live = _drive(tmp_path, monkeypatch, "typed", "paused", "revived")
    assert live and arms[-1] is not None and arms[-1] > _WINDOW, f"delays: {arms}"


@pytest.mark.parametrize("deactivation", ["paused", "deactivated", "stopped", "removed"])
def test_every_deactivation_drops_a_push_a_person_typed_over(tmp_path, monkeypatch, deactivation):
    owed: list[bool] = []
    _drive(tmp_path, monkeypatch, "typed", deactivation, owed=owed)
    assert owed == [True, False], f"typed, then {deactivation}: owed {owed}"


def test_a_replacing_arm_owes_no_replay(tmp_path, monkeypatch):
    """A Fire-now press replaces the pushed timer: the new tick runs, nothing is owed."""
    owed: list[bool] = []
    arms, _pushed, live = _drive(tmp_path, monkeypatch, "fired", owed=owed)
    assert live and arms[-1] == 0.0 and owed == [False], f"delays {arms}, owed {owed}"


async def _hold_in_the_probe(svc, loop) -> None:
    """Park the pushed tick in its ledger read until the test ends."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def _blocked(_loop) -> bool:
        entered.set()
        await release.wait()
        return True

    svc._monitor_tick_is_quiet = _blocked  # type: ignore[method-assign]
    await async_wait_until(entered.is_set, describe=lambda: "the tick never probed")
    assert loop.id in svc._pushed_running, "precondition: the pushed tick is running"


def test_a_person_typing_while_the_pushed_tick_probes_owes_it(tmp_path, monkeypatch):
    """The pushed tick started and is reading the ledger when the person types."""
    arms, still_pushed, live = _drive(
        tmp_path, monkeypatch, "typed", "ended", window=0.0, probe=_hold_in_the_probe
    )
    assert live and still_pushed and arms[-1] == 0.0, f"requested delays: {arms}"


def test_a_turn_ending_while_the_pushed_tick_probes_keeps_it(tmp_path, monkeypatch):
    """The pushed tick started and is reading the ledger when the conductor's turn ends."""
    arms, _pushed, live = _drive(
        tmp_path, monkeypatch, "ended", window=0.0, probe=_hold_in_the_probe
    )
    assert live and arms == [0.0], f"requested delays: {arms}"


def test_a_person_typing_into_a_loop_its_probing_tick_stopped_owes_nothing(tmp_path, monkeypatch):
    """The pushed tick stopped its own loop mid-probe; a message then owes no replay."""

    async def _stopped_in_the_probe(svc, loop) -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def _blocked(_loop) -> bool:
            entered.set()
            await release.wait()
            return True

        svc._monitor_tick_is_quiet = _blocked  # type: ignore[method-assign]
        await async_wait_until(entered.is_set, describe=lambda: "the tick never probed")
        loop.active = False  # what a stop from inside the tick leaves behind

    owed: list[bool] = []
    _drive(tmp_path, monkeypatch, "typed", window=0.0, probe=_stopped_in_the_probe, owed=owed)
    assert owed == [False], f"owed {owed}"
