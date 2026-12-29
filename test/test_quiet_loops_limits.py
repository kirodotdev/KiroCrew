"""Loop jobs keep a person's change, a stop record and a wake when two writers meet, a
caller is cancelled, a write fails or the gateway shuts down.

A loop job is a plain nudge loop on the quiet-time schedule (``scheduling/loops.py``), read
and changed through ``AutoNudgeService`` (``autonudge_service/schedule_bridge.py``). Each
test is one such case. The schedule, its store, the Receiver and the service are real, as
in ``test_quiet_loops.py``, whose fixtures these share.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
import test_quiet_loops as quiet
from test_quiet_loops import CHAT, HOUR, Chat, Host, _job, _started, _stops, _wake

from kiro_crew import autonudge
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop, join_loop_jobs
from kiro_crew.autonudge_service.model import AutoNudgeStaleBaseline
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.scheduling import loops
from kiro_crew.scheduling.chat_wakes import ChatWakes
from kiro_crew.testing.wait import async_wait_until, default_timeout

# The loop jobs' own fixtures: a signing key, the data home, the host reads, the chat.
key, home, host, chat = quiet.key, quiet.home, quiet.host, quiet.chat


class Seen:
    def __init__(self) -> None:
        self.events: list[tuple[str, NudgeLoop | None]] = []

    def __call__(self, event: str, loop: NudgeLoop | None) -> None:
        self.events.append((event, loop))


def _service(home: Path, wakes: ChatWakes) -> tuple[AutoNudgeService, Seen]:
    svc = AutoNudgeService(base_dir=home / "nudges")
    join_loop_jobs(svc, lambda: wakes)
    seen = Seen()
    svc.subscribe(seen)
    return svc, seen


async def _loop_id(wakes: ChatWakes, **kw: Any) -> tuple[str, str]:
    made = await wakes.loops.add(CHAT, "check the build", HOUR, follows=True, **kw)
    return str(made["id"]), str(made["loop_id"])


class Gate:
    """Holds a blocking write in its thread until :meth:`open`."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self._gate = threading.Event()

    def wrap(self, real: Any) -> Any:
        def held(*args: Any, **kw: Any) -> Any:
            self.entered.set()
            assert self._gate.wait(default_timeout()), "the held write was never let go"
            return real(*args, **kw)

        return held

    def open(self) -> None:
        self._gate.set()


def _full_persist(*_a: Any, **_k: Any) -> asyncio.Future[None]:
    failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    failed.set_exception(OSError(28, "the service's store is full"))
    return failed


def _full_rows(_self: Any, _text: str) -> None:
    raise OSError(28, "the loop store is full")


@pytest.mark.parametrize("fault", ["service store", "both stores", "before the save"])
@pytest.mark.asyncio
async def test_a_replacing_arm_that_fails_leaves_the_loop_job_running(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The service's store full, both stores full, or a fault before the save: the loop job
    is untouched and running, and the arm raises its own error."""
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        if fault in ("service store", "both stores"):
            monkeypatch.setattr(svc, "_start_persistence", _full_persist)
        if fault == "both stores":
            monkeypatch.setattr(loops.LoopRows, "write", _full_rows)
        if fault == "before the save":

            def taken(_requested: Any) -> str:
                raise RuntimeError("no id")

            monkeypatch.setattr(svc, "_mint_loop_id", taken)
        expected = RuntimeError if fault == "before the save" else OSError
        with pytest.raises(expected) as raised:
            await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        if fault != "before the save":
            assert "service's store is full" in str(raised.value)
        assert _job(wakes, job_id).enabled and wakes.loops.row(job_id).stopped_reason == ""
        view = svc.get_by_slot(CHAT.tab)
        assert view is not None and view.id == loop_id and view.active
        assert _stops(home) == []
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_replacing_arm_that_lands_answers_success_and_its_leftover_goes_at_start(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop job goes once the new loop is on disk, before the new loop is announced. A
    removal that fails does not turn the stored arm into an error; the next start removes
    the leftover, with a stop record, so one chat never keeps two loops."""
    wakes = await _started()
    try:
        svc, seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        assert wakes.cron is not None
        real = wakes.cron.remove_job_async

        async def busy(*_a: Any, **_k: Any) -> bool:
            raise CronStoreBusy("busy")

        monkeypatch.setattr(wakes.cron, "remove_job_async", busy)
        own = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        assert svc.get_by_slot(CHAT.tab) is own
        assert ("added", own.id) in [(e, lp.id if lp else "") for e, lp in seen.events]
        assert _job(wakes, job_id).enabled  # The leftover, until the next start.
        monkeypatch.setattr(wakes.cron, "remove_job_async", real)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not wakes.loops.jobs_of(CHAT) and not svc._inflight_adds)
        assert [stop["reason"] for stop in _stops(home)] == ["replaced"]
        assert [v.id for v in svc.list_all()] == [own.id]
        names = [(event, lp.id if lp else "") for event, lp in seen.events]
        assert ("removed", loop_id) in names
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_landed_replacing_arm_removes_the_loop_job_before_it_is_announced(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    wakes = await _started()
    try:
        svc, seen = _service(home, wakes)
        _job_id, loop_id = await _loop_id(wakes)
        own = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        assert wakes.loops.jobs_of(CHAT) == [] and svc.get_by_slot(CHAT.tab) is own
        names = [(event, lp.id if lp else "") for event, lp in seen.events]
        assert names.index(("removed", loop_id)) < names.index(("added", own.id))
        assert [stop["reason"] for stop in _stops(home)] == ["replaced"]
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_combined_edit_the_job_refuses_keeps_an_edit_that_came_meanwhile(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Edits of one loop run one at a time, and a new text is written before the caps, so
    a refused text-and-cap edit never shows its cap to a fire and never undoes another."""
    wakes = await _started()
    letgo = asyncio.Event()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes, max_cycles=5)
        assert wakes.cron is not None
        real = wakes.cron.update_job_async
        entered = asyncio.Event()

        async def busy(*_a: Any, **_k: Any) -> Any:
            entered.set()
            await letgo.wait()
            raise CronStoreBusy("busy")

        monkeypatch.setattr(wakes.cron, "update_job_async", busy)
        combined = asyncio.ensure_future(svc.update(loop_id, message="new text", max_cycles=7))
        await asyncio.wait_for(entered.wait(), default_timeout())
        caps = asyncio.ensure_future(svc.update(loop_id, max_cycles=3))
        await asyncio.sleep(0)
        # The job's write is under way: the row still has the cap a fire reads.
        assert wakes.loops.row(job_id).max_cycles == 5
        letgo.set()
        with pytest.raises(CronStoreBusy):
            await combined
        monkeypatch.setattr(wakes.cron, "update_job_async", real)
        await caps
        assert wakes.loops.row(job_id).max_cycles == 3
        assert _job(wakes, job_id).message == "check the build"
    finally:
        letgo.set()
        await wakes.stop()


@pytest.mark.parametrize("act", ["pause", "clear"])
@pytest.mark.asyncio
async def test_a_cancelled_pause_or_clear_still_writes_its_stop_record(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    wakes = await _started()
    try:
        _job_id, loop_id = await _loop_id(wakes)
        svc, _seen = _service(home, wakes)
        assert wakes.cron is not None
        name = "enable_job_async" if act == "pause" else "remove_job_async"
        real = getattr(wakes.cron, name)
        entered, letgo = asyncio.Event(), asyncio.Event()

        async def slow(*args: Any, **kw: Any) -> Any:
            entered.set()
            await letgo.wait()
            return await real(*args, **kw)

        monkeypatch.setattr(wakes.cron, name, slow)
        work = (
            svc.update(loop_id, active=False)
            if act == "pause"
            else svc.remove(loop_id, stop_reason="dashboard_delete")
        )
        caller = asyncio.ensure_future(work)
        await asyncio.wait_for(entered.wait(), default_timeout())
        caller.cancel()
        letgo.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        await async_wait_until(lambda: len(_stops(home)) == 1)
        assert _stops(home)[0]["reason"] == ("manual" if act == "pause" else "dashboard_delete")
        if act == "clear":
            await async_wait_until(lambda: not wakes.loops.jobs_of(CHAT))
            assert wakes.loops.store is not None and wakes.loops.store.rows == {}
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_answer_while_the_hold_is_written_releases_it(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer's release is decided by the loop's own writer, after the hold it races."""
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        monkeypatch.setattr(autonudge, "_INSTANCE", svc)
        job_id, _loop = await _loop_id(wakes)
        gate = Gate()
        monkeypatch.setattr(loops.LoopRows, "write", gate.wrap(loops.LoopRows.write))
        svc.notify_approval_stalled(CHAT.tab)
        await async_wait_until(gate.entered.is_set)
        autonudge.release_approval_hold_for(CHAT.tab, why="answered")
        gate.open()
        await async_wait_until(lambda: not wakes._ends and not svc._inflight_adds)
        assert not wakes.loops.row(job_id).held
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_loop_job_write_it_admitted(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        gate = Gate()
        monkeypatch.setattr(loops.LoopRows, "write", gate.wrap(loops.LoopRows.write))
        paused = asyncio.ensure_future(svc.update(loop_id, active=False))
        await async_wait_until(gate.entered.is_set)
        down = asyncio.ensure_future(svc.shutdown())
        for _ in range(5):
            await asyncio.sleep(0)
        assert not down.done()
        gate.open()
        await asyncio.wait_for(down, default_timeout())
        assert paused.done() and wakes.loops.row(job_id).stopped_reason == "manual"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_last_fire_is_the_start_of_the_wake_turn(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read while the first wake's turn runs, the loop says it fired."""
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        during: list[float] = []
        real = chat.receive

        async def receive(*args: Any, **kw: Any) -> Any:
            view = svc.get_by_id(loop_id)
            during.append(view.last_fire_ts if view is not None else -1.0)
            return await real(*args, **kw)

        monkeypatch.setattr(quiet.inbox_worker, "_receive", receive)
        await _wake(wakes, job_id, chat)
        assert during and during[0] > 0
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_two_editors_of_one_read_cannot_both_write_and_an_old_token_stays_old(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import wake_rights

    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        view = svc.get_by_id(loop_id)
        assert view is not None
        token = view.goal_token
        gate = Gate()
        monkeypatch.setattr(wake_rights, "sign_grant", gate.wrap(wake_rights.sign_grant))
        first = asyncio.ensure_future(
            svc.update(loop_id, message="from window A", expect_fingerprint=token)
        )
        await async_wait_until(gate.entered.is_set)
        second = asyncio.ensure_future(
            svc.update(loop_id, message="from window B", expect_fingerprint=token)
        )
        gate.open()
        await first
        with pytest.raises(AutoNudgeStaleBaseline):
            await second
        assert _job(wakes, job_id).message == "from window A"
        back = await svc.update(loop_id, message="check the build")
        assert back is not None and back.goal_token != token
        with pytest.raises(AutoNudgeStaleBaseline):
            await svc.update(loop_id, message="stale window", expect_fingerprint=token)
    finally:
        await wakes.stop()


@pytest.mark.parametrize("act", ["pause", "resume"])
@pytest.mark.asyncio
async def test_a_pause_or_resume_that_is_not_saved_is_not_acknowledged(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch, act: str
) -> None:
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        if act == "resume":
            await svc.update(loop_id, active=False)

        def full(_self: Any, _text: str) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(loops.LoopRows, "write", full)
        with pytest.raises(OSError):
            await svc.update(loop_id, active=act == "resume", fresh_run=True)
        # A pause not saved turns nothing off, so it can be pressed again; a resume not
        # saved leaves the loop paused, with its reason.
        assert _job(wakes, job_id).enabled is (act == "pause")
        assert wakes.loops.row(job_id).stopped_reason == ("" if act == "pause" else "manual")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_failed_turn_is_charged_to_the_text_it_ran_and_a_spent_limit_to_the_streak(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        await _wake(wakes, job_id, chat)
        await svc.update(loop_id, message="a new goal")
        await svc.notify_cycle_failed(CHAT.tab, loop_id=loop_id, expected_generation=0)
        assert wakes.loops.row(job_id).failures == 0
        await _wake(wakes, job_id, chat)
        await svc.notify_cycle_failed(
            CHAT.tab, loop_id=loop_id, expected_generation=0, spent_limit=True
        )
        assert wakes.loops.stop_reason(job_id) == "consecutive_failures"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_waiting_wake_sent_before_an_edit_is_replaced_by_one_with_the_new_text(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _started()
    try:
        svc, _seen = _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        owed: list[str] = []

        async def wake_owed(_self: Any, job: str) -> None:
            owed.append(job)

        monkeypatch.setattr(loops.Loops, "_wake_owed", wake_owed)
        event = f"schq_{job_id}_1"
        wakes.loops.sent(job_id, event)
        await svc.update(loop_id, message="a new goal")
        assert wakes.loops.wake(CHAT, event) is not None
        assert await wakes.loops.at_delivery(CHAT, job_id) is False
        await async_wait_until(lambda: owed == [job_id])
        fresh = f"schq_{job_id}_2"
        wakes.loops.sent(job_id, fresh)
        assert wakes.loops.wake(CHAT, fresh) is not None
        assert await wakes.loops.at_delivery(CHAT, job_id) is True
    finally:
        await wakes.stop()
