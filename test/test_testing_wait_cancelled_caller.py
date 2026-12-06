"""A caller cancelled mid-wait leaves no task of ``kiro_crew.testing.wait`` running.

Cancelling a coroutine that is inside ``asyncio.wait`` cancels that wait, never
the task it waits on, so a helper that starts a task must cancel it itself and
wait for its cleanup before the caller finishes.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import inspect

import pytest

from kiro_crew.testing import wait


async def _cancel_and_check_nothing_left(caller: asyncio.Task, started: list[asyncio.Task]) -> None:
    """Cancel ``caller`` and fail if a task it started had not finished when the caller did."""
    assert started, "the caller started no task to check"
    left: list[asyncio.Task] = []
    caller.add_done_callback(lambda _: left.extend(task for task in started if not task.done()))
    caller.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await wait.await_until(
                caller, what="the cancelled caller", timeout=wait.default_timeout()
            )
        assert not left, f"the cancelled caller left {len(left)} task(s) pending"
        assert all(task.cancelled() for task in started)
    finally:
        for task in started:
            task.cancel()
        await wait.await_until(
            asyncio.gather(*started, return_exceptions=True),
            what="the started tasks' cancellation",
            timeout=wait.default_timeout(),
        )


@pytest.mark.asyncio
async def test_await_until_cancels_its_event_waiter_with_the_caller():
    event = asyncio.Event()
    before = asyncio.all_tasks()
    caller = asyncio.create_task(wait.await_until(event, timeout=wait.default_timeout()))
    await wait.until_parked(event, timeout=wait.default_timeout())
    started = list(asyncio.all_tasks() - before - {caller})
    await _cancel_and_check_nothing_left(caller, started)


def _blocked_until_cancelled(entered: asyncio.Event, started: list[asyncio.Task]):
    """A coroutine function that parks forever and, once cancelled, cleans up across a loop turn."""

    async def blocked():
        started.append(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
        return True

    return blocked


@pytest.mark.asyncio
async def test_async_wait_until_cancels_the_evaluation_with_the_caller():
    entered = asyncio.Event()
    evaluations: list[asyncio.Task] = []

    async def blocked():
        evaluations.append(asyncio.current_task())
        entered.set()
        await asyncio.Event().wait()
        return True

    caller = asyncio.create_task(wait.async_wait_until(blocked, timeout=wait.default_timeout()))
    await wait.await_until(entered, what="the evaluation's start", timeout=wait.default_timeout())
    await _cancel_and_check_nothing_left(caller, evaluations)


@pytest.mark.asyncio
async def test_async_wait_until_waits_for_the_evaluation_cleanup_with_the_caller():
    entered = asyncio.Event()
    evaluations: list[asyncio.Task] = []
    blocked = _blocked_until_cancelled(entered, evaluations)
    caller = asyncio.create_task(wait.async_wait_until(blocked, timeout=wait.default_timeout()))
    await wait.await_until(entered, what="the evaluation's start", timeout=wait.default_timeout())
    await _cancel_and_check_nothing_left(caller, evaluations)


@pytest.mark.asyncio
async def test_finished_waits_for_its_task_cleanup_with_the_caller():
    entered = asyncio.Event()
    started: list[asyncio.Task] = []
    blocked = _blocked_until_cancelled(entered, started)
    caller = asyncio.create_task(
        wait.finished(blocked(), "the blocked work", timeout=wait.default_timeout())
    )
    await wait.await_until(entered, what="the work's start", timeout=wait.default_timeout())
    await _cancel_and_check_nothing_left(caller, started)


@contextlib.contextmanager
def _loop_error_reports():
    """Collect the messages the running loop's exception handler receives meanwhile."""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    reports: list[str] = []
    loop.set_exception_handler(lambda _loop, context: reports.append(context.get("message", "")))
    try:
        yield reports
    finally:
        loop.set_exception_handler(previous)


async def _start_event_wait(started: list[asyncio.Task]) -> asyncio.Task:
    event = asyncio.Event()
    before = asyncio.all_tasks()
    caller = asyncio.create_task(wait.await_until(event, timeout=wait.default_timeout()))
    await wait.until_parked(event, timeout=wait.default_timeout())
    started.extend(asyncio.all_tasks() - before - {caller})
    return caller


async def _start_awaitable_wait(started: list[asyncio.Task]) -> asyncio.Task:
    entered = asyncio.Event()
    blocked = _blocked_until_cancelled(entered, started)
    caller = asyncio.create_task(wait.async_wait_until(blocked, timeout=wait.default_timeout()))
    await wait.await_until(entered, what="the evaluation's start", timeout=wait.default_timeout())
    return caller


async def _start_finished(started: list[asyncio.Task]) -> asyncio.Task:
    entered = asyncio.Event()
    blocked = _blocked_until_cancelled(entered, started)
    caller = asyncio.create_task(
        wait.finished(blocked(), "the blocked work", timeout=wait.default_timeout())
    )
    await wait.await_until(entered, what="the work's start", timeout=wait.default_timeout())
    return caller


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_start_event_wait, _start_awaitable_wait, _start_finished])
async def test_settling_a_cancelled_callers_task_takes_a_slice_of_the_budget(monkeypatch, start):
    """The wait plus its task's cleanup stays inside the runner's timeout, twice the budget."""
    slices: list[float] = []
    real_settle = wait._settle

    async def recording_settle(task, settle):
        slices.append(settle)
        await real_settle(task, settle)

    monkeypatch.setattr(wait, "_settle", recording_settle)
    started: list[asyncio.Task] = []
    caller = await start(started)
    await _cancel_and_check_nothing_left(caller, started)
    assert slices and max(slices) <= wait.default_timeout() / 8, slices


@pytest.mark.asyncio
async def test_a_task_that_outlives_its_settling_has_its_exception_retrieved():
    entered = asyncio.Event()
    release = asyncio.Event()
    started: list[asyncio.Task] = []

    async def ignores_cancel():
        started.append(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise RuntimeError("cleanup failed after the helper returned") from None

    with _loop_error_reports() as reports:
        with pytest.raises(AssertionError, match="still pending"):
            await wait.finished(ignores_cancel(), "the stubborn work", timeout=0)
        assert entered.is_set() and not started[0].done()
        release.set()
        await wait.async_wait_until(lambda: started[0].done(), timeout=wait.default_timeout())
        await asyncio.sleep(0)  # the done callbacks run one loop turn after the task ends
        started.clear()
        gc.collect()
    assert not [report for report in reports if "never retrieved" in report], reports


@pytest.mark.asyncio
async def test_a_cleanup_error_under_a_cancelled_caller_is_retrieved():
    entered = asyncio.Event()
    started: list[asyncio.Task] = []

    async def fails_in_cleanup():
        started.append(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            raise RuntimeError("cleanup failed")  # noqa: B012

    with _loop_error_reports() as reports:
        caller = asyncio.create_task(
            wait.finished(fails_in_cleanup(), "the failing work", timeout=wait.default_timeout())
        )
        await wait.await_until(entered, what="the work's start", timeout=wait.default_timeout())
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await wait.await_until(
                caller, what="the cancelled caller", timeout=wait.default_timeout()
            )
        assert started[0].done()
        started.clear()
        gc.collect()
    assert not [report for report in reports if "never retrieved" in report], reports


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad_timeout", "error"), [(-1, ValueError), (float("nan"), ValueError), ("soon", TypeError)]
)
async def test_finished_with_an_invalid_timeout_starts_no_task(bad_timeout, error):
    async def work():
        return True

    before = asyncio.all_tasks()
    coro = work()
    with pytest.raises(error):
        await wait.finished(coro, "the work", timeout=bad_timeout)
    assert asyncio.all_tasks() - before == set()
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
