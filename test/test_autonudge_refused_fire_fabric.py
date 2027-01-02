"""A wake the conductor's busy chat refused comes back when that chat's turn ends.

A report that lands while a tick reads the board cuts that reading, after the probe has
counted the reports it read as told. The next tick knows only that a reading was cut: it
fires with no text, and a chat in the middle of a turn takes no such fire. When that was
the board's last report, no push follows. With the switch off the turn's end then leaves
the patrol to its deadline (``conductor_patrol.PATROL_INTERVAL_SECS``), with finished
items open and nothing running; with it on that end brings the refused fire back. Here the
real service, probe, ledger and dashboard fire run over a chat whose turns the test starts
and ends, and the reading is held where the cut has to fall.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from conductor_wake_helpers import _isolated_home  # noqa: F401
from conductor_wake_helpers import CONDUCTOR, WORKER, WORKER_B, _bind, _fire, _service
from test_work_ledger_wake_delivery import _orchestrator, _slot

from kiro_crew import conductor_wake, irq, work_ledger
from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
from kiro_crew.monitoring.gated_rules import _MAX_QUIET_STREAK
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import async_wait_until, default_timeout

WORKER_C = "chat-worker-c"


class _Desk:
    """One conductor: its board, its patrol and its chat.

    ``answers`` is what the chat said to each fire, ``turns`` the prompt of each wake turn
    that started, ``arms`` the delay of each timer the patrol armed, ``reads`` how often
    its gate read the board. A session in ``busy`` has work of its own, a sub-agent say,
    whether or not its chat runs a turn.
    """

    def __init__(self, folder, monkeypatch) -> None:
        self.folder = folder
        self.slot = _slot(running=True)
        self.answers: list[bool] = []
        self.turns: list[str] = []
        self.steers: list[str] = []
        self.arms: list[float] = []
        self.reads = 0
        self.busy: set[str] = set()
        self.steer_says = lambda: "steered"
        self._started: list[asyncio.Future] = []
        self._hold, self._read, self._go = False, threading.Event(), threading.Event()
        self.orch = _orchestrator()
        self.orch.dashboard_state.get_slot = MagicMock(return_value=self.slot)
        monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
        monkeypatch.setenv(conductor_wake.WAKE_BATCH_ENV, "0")
        monkeypatch.setattr(irq, "poll", self._poll(irq.poll))
        monkeypatch.setattr(gw, "spawn_guarded_turn", self._spawn)
        monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", self._run_chat)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_delivery.steer_into_running_turn", self._steer
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.session_control.containment_meta", lambda *_a, **_k: {}
        )

    # The chat's side.

    async def _steer(self, _state, _slot, text, **_kw) -> str:
        self.steers.append(text)
        return self.steer_says()

    async def _run_chat(self, _state, _slot, prompt, **_kw) -> None:
        self.turns.append(prompt)

    def _spawn(self, _state, _slot, coro, **_kw) -> asyncio.Future:
        self.slot.running = True
        self._started.append(asyncio.ensure_future(coro))
        return self._started[-1]

    def end_turn(self) -> None:
        self.svc.notify_turn_complete(CONDUCTOR)  # told first, as the chat runner does
        self.slot.running = False

    def person_sends(self) -> None:
        self.svc.notify_user_input(CONDUCTOR, human=True)
        self.slot.running = True

    # The patrol's side.

    def _poll(self, real):
        def poll(*args, **kwargs):
            self.reads += 1
            verdict = real(*args, **kwargs)
            if self._hold:
                self._hold = False
                self._read.set()
                self._go.wait(default_timeout())
            return verdict

        return poll

    def _in_a_turn(self, key) -> bool:
        return key == CONDUCTOR and self.slot.running

    async def _on_fire(self, loop) -> bool:
        taken = await self.orch._fire_dashboard_nudge(loop)
        self.answers.append(taken)
        return taken

    def service(self, folder):
        """A nudge service over *folder*, with its arms noted."""
        svc = _service(
            folder,
            on_fire=self._on_fire,
            worker_closed=lambda _key: False,
            worker_running=lambda key: key in self.busy or self._in_a_turn(key),
            slot_running=self._in_a_turn,
        )
        arm = svc._arm_timer

        def noted(loop, delay=None) -> None:
            self.arms.append(float(loop.idle_secs) if delay is None else delay)
            arm(loop, delay)

        svc._arm_timer = noted  # type: ignore[method-assign]
        self.svc = self.orch.autonudge_svc = svc
        return svc

    def hold_the_next_reading(self) -> None:
        """Keep the next reading's thread once it has counted what it read as told."""
        self._hold = True
        self._read.clear()
        self._go.clear()

    async def being_read(self) -> None:
        await async_wait_until(self._read.is_set, describe=lambda: f"no reading; {self.arms}")

    def let_it_go(self) -> None:
        self._hold = False
        self._go.set()

    async def report(self, worker, status="done") -> None:
        """*worker* reports *status*, and its report pushes the patrol."""
        _say(worker, status)
        assert await _fire(self.svc, worker) == self.loop.id

    async def at_rest(self) -> None:
        """Until the patrol does nothing: no tick runs, and a timer, if any, is a long one."""

        def rests() -> bool:
            timer = self.svc._timers.get(self.loop.id)
            idle = timer is None or timer.done() or self.arms[-1] > 1
            return idle and not self.svc._running_callbacks

        await async_wait_until(rests, describe=lambda: f"{self.arms} {self.answers}")
        await asyncio.gather(*self._started)

    async def cut_a_reading(self, *, by_the_last_report: bool = True) -> None:
        """Two reports, a cut reading, and the fire with no text the running turn refuses."""
        if not by_the_last_report:
            _say(WORKER_B, "done")
        self.hold_the_next_reading()
        await self.report(WORKER)
        await self.being_read()
        if by_the_last_report:
            await self.report(WORKER_B)
        else:
            await self.svc.fire_now(self.loop.id, defer_if_firing=True)
        self.let_it_go()
        await self.at_rest()
        assert self.answers == [False] and self.arms[-1] == 15, "the running turn refused it"
        assert self.steers == [], "it had nothing to steer"


@contextlib.asynccontextmanager
async def _desk(tmp_path, monkeypatch):
    """A desk with two items at work, its patrol armed, in the middle of a turn."""
    desk = _Desk(tmp_path / "an", monkeypatch)
    desk.items = [_bind(WORKER), _bind(WORKER_B)]
    svc = desk.service(desk.folder)
    desk.loop = await svc.add(
        CONDUCTOR, "patrol", idle_secs=PATROL_INTERVAL_SECS, watch="work-ledger"
    )
    try:
        yield desk
    finally:
        desk.let_it_go()
        desk.svc.stop()


def _say(worker, status) -> None:
    binding = work_ledger.read_binding(worker)
    assert binding is not None
    work_ledger.apply_worker_report(CONDUCTOR, binding[1], status=status, summary="s")


def _accept(*items) -> None:
    for item in items:
        work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=item, verdict="pass")
        work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=item, state="accepted")


def _told_once(desk) -> None:
    """One more fire, taken, and its turn names every item that is still open."""
    assert desk.answers == [False, True]
    assert len(desk.turns) == 1
    assert all(item in desk.turns[0] for item in desk.items), desk.turns


@pytest.mark.parametrize("by_the_last_report", [True, False], ids=["unread", "counted-as-told"])
@pytest.mark.asyncio
async def test_finished_items_are_told_when_the_turn_that_refused_the_wake_ends(
    tmp_path, monkeypatch, fabric_off_and_on, by_the_last_report
):
    """Nobody reports after this: the turn's end is the last thing that can call it."""
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=by_the_last_report)
        desk.end_turn()
        await desk.at_rest()
        if fabric_off_and_on:
            _told_once(desk)
            _accept(*desk.items)
            desk.end_turn()
            await desk.at_rest()
            assert desk.answers == [False, True], "the board is done"
        else:
            assert desk.answers == [False] and desk.arms[-1] > PATROL_INTERVAL_SECS / 2


@pytest.mark.parametrize("by_the_last_report", [True, False], ids=["unread", "counted-as-told"])
@pytest.mark.asyncio
async def test_one_refused_fire_is_owed_one_turn(
    tmp_path, monkeypatch, runtime_fabric_on, by_the_last_report
):
    """What that turn leaves waiting is the patrol's again, at its own pace."""
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=by_the_last_report)
        for _ in range(3):
            desk.end_turn()
            await desk.at_rest()
        _told_once(desk)
        assert desk.loop.active and desk.arms[-1] > PATROL_INTERVAL_SECS / 2


@pytest.mark.parametrize("broken", ["board", "gate"])
@pytest.mark.asyncio
async def test_a_tick_that_reads_nothing_pays_with_one_turn_too(
    tmp_path, monkeypatch, runtime_fabric_on, broken
):
    """Every tick fires while the board cannot be read, or the gate has a defect. That the
    conductor's own sub-agent is at work meanwhile changes nothing: its chat is free."""
    async with _desk(tmp_path, monkeypatch) as desk:
        desk.busy.add(CONDUCTOR)
        await desk.cut_a_reading()
        if broken == "board":
            (work_ledger.conductor_dir(CONDUCTOR) / "conductor.json").write_text("{")
        else:
            defect = AsyncMock(side_effect=RuntimeError("defect"))
            monkeypatch.setattr(desk.svc, "_monitor_tick_is_quiet", defect)
        for _ in range(3):
            desk.end_turn()
            await desk.at_rest()
        assert desk.answers == [False, True] and len(desk.turns) == 1
        assert desk.loop.active and desk.arms[-1] > PATROL_INTERVAL_SECS / 2


@pytest.mark.parametrize("by_the_last_report", [True, False], ids=["unread", "counted-as-told"])
@pytest.mark.asyncio
async def test_a_chat_freed_between_the_look_and_the_fire_pays_once_too(
    tmp_path, monkeypatch, runtime_fabric_on, by_the_last_report
):
    """The look still met the turn that ends; its fire meets a free chat and starts a turn."""
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=by_the_last_report)
        fire = desk.orch._fire_dashboard_nudge

        async def freed_first(loop):
            desk.slot.running = False
            return await fire(loop)

        desk.orch._fire_dashboard_nudge = freed_first
        for _ in range(3):
            desk.slot.running = True
            desk.svc.notify_turn_complete(CONDUCTOR)
            await desk.at_rest()
        _told_once(desk)


@pytest.mark.asyncio
async def test_a_person_who_talks_on_is_left_alone(tmp_path, monkeypatch, runtime_fabric_on):
    """The refusing turn took the finished items, and a third worker goes on. The end of
    that turn looks at the board; the ends of the person's later turns do not."""
    async with _desk(tmp_path, monkeypatch) as desk:
        _bind(WORKER_C)
        await desk.cut_a_reading(by_the_last_report=False)
        _accept(*desk.items)
        before = desk.reads
        for _ in range(_MAX_QUIET_STREAK + 2):  # so many quiet looks would earn a floor turn
            desk.end_turn()
            await desk.at_rest()
            desk.person_sends()
        assert desk.reads == before + 1
        assert desk.answers == [False] and desk.turns == []


@pytest.mark.parametrize("refusals", [1, 4])
@pytest.mark.asyncio
async def test_a_chat_freed_after_the_look_is_tried_again_soon(
    tmp_path, monkeypatch, runtime_fabric_on, refusals
):
    """The patrol hears of a turn's end before the chat is free, so its look can be refused.
    The next try is the shortest one, however often that turn had refused before."""
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=False)
        for _ in range(refusals - 1):
            desk.svc._arm_timer(desk.loop, delay=0.0)  # the back-off's own try
            await desk.at_rest()
        desk.svc.notify_turn_complete(CONDUCTOR)
        await desk.at_rest()
        assert desk.answers == [False] * (refusals + 1) and desk.arms[-1] == 15
        desk.slot.running = False
        desk.svc._arm_timer(desk.loop, delay=0.0)  # that try comes
        await desk.at_rest()
        assert desk.answers[-1] is True and len(desk.turns) == 1
        assert all(item in desk.turns[0] for item in desk.items)


@pytest.mark.asyncio
async def test_a_refused_floor_turn_comes_back_with_the_last_reports(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """An owed floor turn fires before anything is read, so reports that land meanwhile
    steer nothing in. The turn's end brings that one turn, and it names them."""
    async with _desk(tmp_path, monkeypatch) as desk:
        desk.loop.monitor.floor_fire_pending = True
        for worker in (WORKER, WORKER_B):
            await desk.report(worker)
            await desk.at_rest()
        assert desk.answers == [False, False] and desk.steers == []
        for _ in range(2):
            desk.end_turn()
            await desk.at_rest()
        assert desk.answers == [False, False, True] and len(desk.turns) == 1
        assert all(item in desk.turns[0] for item in desk.items)


@pytest.mark.asyncio
async def test_a_steer_refused_as_the_turn_ends_is_told_by_that_end(
    tmp_path, monkeypatch, fabric_off_and_on
):
    """The engine has answered but the turn is not over: the steer fails, and the turn's
    end falls inside the fire."""
    async with _desk(tmp_path, monkeypatch) as desk:

        def too_late() -> str:
            desk.end_turn()
            return "unavailable"

        desk.steer_says = too_late
        desk.items = desk.items[:1]
        await desk.report(WORKER)
        await desk.at_rest()
        assert len(desk.steers) == 1
        if fabric_off_and_on:
            _told_once(desk)
        else:
            assert desk.answers == [False] and desk.arms[-1] > PATROL_INTERVAL_SECS / 2


@pytest.mark.parametrize("text", [False, True], ids=["cut-reading", "refused-steer"])
@pytest.mark.asyncio
async def test_a_board_that_turn_closed_gets_no_turn(
    tmp_path, monkeypatch, runtime_fabric_on, text
):
    async with _desk(tmp_path, monkeypatch) as desk:
        if text:
            desk.steer_says = lambda: "unavailable"
            await desk.report(WORKER)
            await desk.at_rest()
            assert desk.answers == [False]
        else:
            await desk.cut_a_reading()
        _accept(*desk.items)
        desk.end_turn()
        await desk.at_rest()
        assert desk.answers == [False] and desk.turns == []
        assert not desk.loop.active, "every item is closed, so the patrol is over"


@pytest.mark.asyncio
async def test_open_items_that_wait_on_nobody_here_wait_for_the_deadline(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """The turn took every finished item; a third worker is still at work. What the cut
    reading took may be news the list does not carry, so the deadline brings its turn."""
    async with _desk(tmp_path, monkeypatch) as desk:
        _bind(WORKER_C)
        await desk.cut_a_reading(by_the_last_report=False)
        _accept(*desk.items)
        desk.end_turn()
        await desk.at_rest()
        assert desk.answers == [False] and desk.turns == []
        assert desk.loop.active and desk.arms[-1] > PATROL_INTERVAL_SECS / 2
        desk.svc._arm_timer(desk.loop, delay=0.0)  # that deadline comes
        await desk.at_rest()
        assert desk.answers == [False, True] and len(desk.turns) == 1


@pytest.mark.asyncio
async def test_a_refused_text_is_told_though_its_item_no_longer_waits(
    tmp_path, monkeypatch, fabric_off_and_on
):
    """The worker asked and then went on by itself: nothing but that text says so. With
    the switch off the text goes out unread; with it on the board is read first."""
    async with _desk(tmp_path, monkeypatch) as desk:
        desk.steer_says = lambda: "unavailable"
        await desk.report(WORKER, "question")
        await desk.at_rest()
        assert desk.answers == [False]
        _say(WORKER, "progress")
        before = desk.reads
        desk.end_turn()
        await desk.at_rest()
        assert desk.answers == [False, True]
        assert desk.items[0] in desk.turns[0] and desk.items[1] not in desk.turns[0]
        assert desk.reads - before == (1 if fabric_off_and_on else 0)


@pytest.mark.asyncio
async def test_a_refused_text_is_told_once_when_the_turn_ends_while_its_retry_reads(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """The retry reads the board before it sends the text; the turn's end cuts that."""
    async with _desk(tmp_path, monkeypatch) as desk:
        desk.items = desk.items[:1]
        desk.steer_says = lambda: "unavailable"
        await desk.report(WORKER)
        await desk.at_rest()
        desk.hold_the_next_reading()
        desk.svc._arm_timer(desk.loop, delay=0.0)  # the retry comes
        await desk.being_read()
        desk.end_turn()
        desk.let_it_go()
        await desk.at_rest()
        _told_once(desk)
        _accept(*desk.items)
        desk.end_turn()
        await desk.at_rest()
        assert desk.answers == [False, True], "nothing else waits on the conductor"


@pytest.mark.asyncio
async def test_a_later_report_steered_in_does_not_pay_for_the_lost_ones(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """That steer names its own item alone, so the two before it are still owed."""
    async with _desk(tmp_path, monkeypatch) as desk:
        third = _bind(WORKER_C)
        await desk.cut_a_reading(by_the_last_report=False)
        await desk.report(WORKER_C)
        await desk.at_rest()
        assert desk.answers == [False, True] and len(desk.steers) == 1
        assert third in desk.steers[0]
        assert not any(item in desk.steers[0] for item in desk.items)
        _accept(third)
        desk.end_turn()
        await desk.at_rest()
        assert desk.answers == [False, True, True] and len(desk.turns) == 1
        assert all(item in desk.turns[0] for item in desk.items)


@pytest.mark.asyncio
async def test_a_gateway_that_died_after_the_refusal_owes_it_too(
    tmp_path, monkeypatch, runtime_fabric_on
):
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=False)
        await asyncio.gather(*desk.svc._inflight_adds)  # no write runs under the copy
        shutil.copytree(desk.folder, tmp_path / "after")  # what a kill leaves behind
        desk.svc.stop()
        desk.slot.running = False
        svc = desk.service(tmp_path / "after")
        await svc.start()
        desk.loop = svc.get_by_slot(CONDUCTOR)
        await desk.at_rest()
        _told_once(desk)


@pytest.mark.parametrize("reading", [False, True], ids=["before-it-reads", "while-it-reads"])
@pytest.mark.asyncio
async def test_a_person_who_sends_first_is_not_interrupted(
    tmp_path, monkeypatch, runtime_fabric_on, reading
):
    """Their turn runs to its end untouched, and the owed turn comes once, after it."""
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading(by_the_last_report=False)
        if reading:
            desk.hold_the_next_reading()
        desk.end_turn()
        assert desk.arms[-1] == 0.0, "the turn's end brought the tick forward"
        if reading:
            await desk.being_read()
        desk.person_sends()
        desk.let_it_go()
        await async_wait_until(lambda: desk.svc._timers.get(desk.loop.id) is None)
        assert desk.answers == [False] and desk.turns == [] and desk.steers == []
        desk.end_turn()
        await desk.at_rest()
        _told_once(desk)


@pytest.mark.asyncio
async def test_a_push_already_armed_keeps_its_window(tmp_path, monkeypatch, runtime_fabric_on):
    """Its tick reads the board a moment later and pays, so reports still share a turn."""
    async with _desk(tmp_path, monkeypatch) as desk:
        _bind(WORKER_C)
        await desk.cut_a_reading()
        monkeypatch.setenv(conductor_wake.WAKE_BATCH_ENV, "7")
        desk.svc.fire_now = _bound_delay(desk.svc.fire_now, 7.0)
        await desk.report(WORKER_C)
        desk.end_turn()
        assert desk.arms[-1] == 7.0


def _bound_delay(real, delay):
    async def fire_now(loop_id, **kwargs):
        return await real(loop_id, **{**kwargs, "delay": delay})

    return fire_now


@pytest.mark.asyncio
async def test_another_watchs_follow_up_keeps_its_own_pace(
    tmp_path, monkeypatch, runtime_fabric_on
):
    async with _desk(tmp_path, monkeypatch) as desk:
        await desk.cut_a_reading()
        desk.loop.monitor.kind = "gh-pr"
        desk.end_turn()
        assert desk.arms[-1] > PATROL_INTERVAL_SECS / 2
