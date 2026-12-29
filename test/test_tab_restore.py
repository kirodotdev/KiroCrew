"""The startup restore as one task: when the screen is back, when it is over, how it ended."""

from __future__ import annotations

import asyncio
import gc
import weakref

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import tab_restore
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    until_parked,
)


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return _make_state(tmp_path / "sessions")


class _Restore:
    """A restore the test drives step by step."""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self._go = asyncio.Event()
        self.began = asyncio.Event()

    async def __call__(self, on_screen) -> None:
        self._on_screen = on_screen
        self.began.set()
        await self._go.wait()
        if self._error is not None:
            raise self._error

    def screen_is_back(self) -> None:
        self._on_screen()

    def end(self) -> None:
        self._go.set()


def _barrier(state) -> asyncio.Task[tab_restore.Ended]:
    return asyncio.create_task(tab_restore.wait_until_over(state, asyncio.Event()))


@pytest.mark.asyncio
async def test_the_start_waits_for_the_screen_and_no_longer(state):
    restore = _Restore()
    task = tab_restore.start(state, restore)
    waiting = asyncio.create_task(tab_restore.wait_for_screen(state))
    await await_until(restore.began, what="the restore")
    assert not waiting.done()
    restore.screen_is_back()
    await await_until(waiting, what="the screen")
    assert not task.done()
    restore.end()
    await await_until(task, what="the restore")


@pytest.mark.asyncio
async def test_a_screen_that_does_not_come_back_does_not_hold_the_start(state, monkeypatch):
    monkeypatch.setattr(tab_restore, "SCREEN_WAIT_S", 0)
    restore = _Restore()
    task = tab_restore.start(state, restore)
    await await_until(asyncio.create_task(tab_restore.wait_for_screen(state)), what="the start")
    restore.end()
    await await_until(task, what="the restore")


@pytest.mark.asyncio
@pytest.mark.parametrize("ready_first", [True, False])
async def test_the_barrier_opens_once_the_chats_are_back_and_what_follows_has_started(
    state, ready_first
):
    restore, steps = _Restore(), []
    task = tab_restore.start(state, restore)
    barrier = _barrier(state)

    def _serving() -> None:
        tab_restore.serving(state, lambda: steps.append("after"))

    if ready_first:
        _serving()
        assert steps == []
        restore.end()
        await await_until(task, what="the restore")
    else:
        restore.end()
        await await_until(task, what="the restore")
        # Every chat is back, but the server is not ready: nothing may start.
        assert (steps, barrier.done()) == ([], False)
        _serving()
    assert await await_until(barrier, what="the barrier") == tab_restore.DONE
    assert steps == ["after"]
    assert tab_restore.failed_exit_code(state) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ready_first", [True, False])
async def test_a_failed_restore_starts_nothing_and_has_the_gateway_started_again(
    state, ready_first
):
    restore, steps = _Restore(OSError("the disk")), []
    task = tab_restore.start(state, restore)
    if ready_first:
        tab_restore.serving(state, lambda: steps.append("after"))
    barrier = _barrier(state)
    # A start that waits for the screen goes on, so that it can end the right way.
    screen = asyncio.create_task(tab_restore.wait_for_screen(state))
    restore.end()
    with pytest.raises(OSError, match="the disk"):
        await await_until(task, what="the restore")
    await await_until(screen, what="the start")
    if not ready_first:
        tab_restore.serving(state, lambda: steps.append("after"))
    assert await await_until(barrier, what="the barrier") == tab_restore.FAILED
    assert steps == []
    assert tab_restore.failed_exit_code(state) == tab_restore.RESTORE_FAILED_EXIT_CODE != 0


@pytest.mark.asyncio
async def test_what_follows_the_last_chat_failing_does_not_leave_the_gateway_waiting(state):
    restore = _Restore()
    task = tab_restore.start(state, restore)

    def _broken() -> None:
        raise RuntimeError("the first job")

    tab_restore.serving(state, _broken)
    barrier = _barrier(state)
    restore.end()
    with pytest.raises(RuntimeError, match="the first job"):
        await await_until(task, what="the restore")
    assert await await_until(barrier, what="the barrier") == tab_restore.FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("ready_first", [True, False])
@pytest.mark.parametrize("how", [tab_restore.DONE, tab_restore.FAILED, tab_restore.STOPPED])
async def test_a_restore_that_is_over_keeps_nothing_that_holds_its_state(
    state, how, ready_first, monkeypatch
):
    """What follows holds the state, and so do the frames of an error the restore ended with."""

    # pytest keeps every logged line, and with it the error that a failed restore logs.
    monkeypatch.setattr(tab_restore.logger, "error", lambda *_args, **_kwargs: None)

    class _After:
        def __call__(self) -> None:
            pass

    def _serving() -> weakref.ref[_After]:
        after = _After()
        tab_restore.serving(state, after)
        return weakref.ref(after)

    restore = _Restore(OSError("the disk") if how == tab_restore.FAILED else None)
    task = tab_restore.start(state, restore)
    await await_until(restore.began, what="the restore")
    kept = _serving() if ready_first else None
    if how == tab_restore.STOPPED:
        task.cancel()
    restore.end()
    await asyncio.wait([task], timeout=FALLBACK_TIMEOUT_SECS)
    assert task.done()
    if kept is None:
        kept = _serving()
    restored = weakref.ref(restore)
    del restore, task
    await asyncio.sleep(0)
    gc.collect()
    assert (kept(), restored()) == (None, None)


@pytest.mark.asyncio
async def test_a_stop_ends_the_wait_and_then_the_restore(state):
    restore, steps, stop = _Restore(), [], asyncio.Event()
    task = tab_restore.start(state, restore)
    tab_restore.serving(state, lambda: steps.append("after"))
    waiting = asyncio.create_task(tab_restore.wait_until_over(state, stop))
    await until_parked(stop, describe=lambda: waiting)
    stop.set()
    assert await await_until(waiting, what="the wait") == tab_restore.STOPPED
    assert not task.done()
    await await_until(asyncio.create_task(tab_restore.stop(state)), what="the stop")
    assert task.cancelled()
    assert steps == []
    assert tab_restore.failed_exit_code(state) == 0


@pytest.mark.asyncio
async def test_a_restart_that_stops_the_restore_does_not_open_the_barrier(state):
    """The restart ends the process. A gateway that shut down beside it would end it first."""
    restore, stop = _Restore(), asyncio.Event()
    tab_restore.start(state, restore)
    await await_until(restore.began, what="the restore")
    waiting = asyncio.create_task(tab_restore.wait_until_over(state, stop))
    await until_parked(stop, describe=lambda: waiting)
    await tab_restore.stop(state)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiting.done()
    stop.set()
    assert await await_until(waiting, what="the wait") == tab_restore.STOPPED


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_for_a_restore_that_will_not_end(state, monkeypatch):
    monkeypatch.setattr(tab_restore, "STOP_WAIT_S", 0)
    go, began = asyncio.Event(), asyncio.Event()

    async def _stubborn(_on_screen) -> None:
        began.set()
        while not go.is_set():
            try:
                await go.wait()
            except asyncio.CancelledError:
                continue

    task = tab_restore.start(state, _stubborn)
    await await_until(began, what="the restore")
    await await_until(asyncio.create_task(tab_restore.stop(state)), what="the stop")
    assert not task.done()
    go.set()
    await await_until(task, what="the restore")


# ── A job of the start that no person waits for ──


@pytest.mark.asyncio
async def test_a_job_waits_until_the_jobs_may_start(state, monkeypatch):
    # flake-ok: the wait does not end on its own clock
    monkeypatch.setattr(tab_restore, "JOBS_HOLD_S", FALLBACK_TIMEOUT_SECS)
    state.begin_slot_list_rebuild()
    job = asyncio.create_task(tab_restore.until_jobs_may_start(state))
    await async_wait_until(lambda: state in tab_restore._JOBS)
    await until_parked(tab_restore._JOBS[state], describe=lambda: job)
    assert tab_restore.let_jobs_start(state) is True
    await await_until(job, what="the job")
    assert tab_restore.let_jobs_start(state) is False
    # One that asks later does not wait, though the chats are still coming back.
    late = asyncio.create_task(tab_restore.until_jobs_may_start(state))
    await await_until(late, what="the late job")


@pytest.mark.asyncio
async def test_a_job_is_not_held_for_good(state, monkeypatch):
    monkeypatch.setattr(tab_restore, "JOBS_HOLD_S", 0)
    state.begin_slot_list_rebuild()
    job = asyncio.create_task(tab_restore.until_jobs_may_start(state))
    await await_until(job, what="the job")


@pytest.mark.asyncio
async def test_a_job_of_a_gateway_that_restores_nothing_is_not_held(state):
    await tab_restore.until_jobs_may_start(state)
    assert state not in tab_restore._JOBS


@pytest.mark.asyncio
async def test_a_gateway_that_restores_nothing_has_no_barrier(state):
    stop = asyncio.Event()
    stop.set()
    assert await tab_restore.wait_until_over(state, stop) == tab_restore.DONE
    assert await tab_restore.wait_until_over(None, stop) == tab_restore.DONE
    await tab_restore.stop(state)
    await tab_restore.stop(None)
    assert tab_restore.failed_exit_code(None) == 0
