"""``run_config_write`` ends, and its write still runs, when the loop's teardown cancels it.

``asyncio.run`` ends by cancelling every task still pending (``_cancel_all_tasks``).
A helper that absorbs every ``CancelledError`` while re-awaiting a worker TASK that
teardown also cancelled re-awaits it forever, because each re-await raises at once
without yielding; the count of re-awaits by the write's own task is what these tests
read. ``run_config_write``'s worker is the executor's future, not a task, so teardown
cannot cancel it: a write still queued behind a busy executor runs anyway.
The order is forced with events, never slept for: the worker is released once the
write's task has absorbed a cancellation (its second shield) or has ended.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading

import pytest

from kiro_crew.testing.wait import async_wait_until

#: Past this many shields the helper is spinning; the guard breaks the loop so the
#: test can report the count instead of hanging.
_SPIN_GUARD = 50


class _Spinning(Exception):
    """Raised by the counting shield once the helper has re-awaited past the guard."""


class _Watch:
    """The write's task, its shield count, and the event that releases its worker."""

    def __init__(self) -> None:
        self.task: asyncio.Future | None = None
        self.calls = 0
        self.release = threading.Event()
        self.seen: dict = {}

    def track(self, task: asyncio.Future) -> None:
        self.task = task

        def _done(t: asyncio.Future) -> None:
            self.seen["cancelled"] = t.cancelled()
            self.seen["error"] = None if t.cancelled() else t.exception()
            self.release.set()

        task.add_done_callback(_done)


def _counting_shield(monkeypatch: pytest.MonkeyPatch, watch: _Watch) -> None:
    """Count ``asyncio.shield`` calls made by the watched task, and only those."""
    real_shield = asyncio.shield

    def _shield(arg):
        if watch.task is None or asyncio.current_task() is not watch.task:
            return real_shield(arg)
        watch.calls += 1
        if watch.calls > _SPIN_GUARD:
            raise _Spinning(watch.calls)
        if watch.calls > 1:
            # A re-shield follows an absorbed cancellation: teardown has begun.
            watch.release.set()
        return real_shield(arg)

    # The helpers read ``asyncio.shield`` through the asyncio module at call time.
    monkeypatch.setattr(asyncio, "shield", _shield)


@pytest.mark.parametrize("helper", ["run_config_write", "drained_to_thread"])
def test_a_write_ends_when_loop_teardown_cancels_it(monkeypatch, helper):
    from kiro_crew.dashboard import chat_utils

    watch = _Watch()
    _counting_shield(monkeypatch, watch)
    entered = threading.Event()

    def _write() -> str:
        entered.set()
        # True only when the write was released in time and ran to its end.
        watch.seen["write_finished"] = watch.release.wait(30)
        return "written"

    async def _main() -> None:
        watch.track(asyncio.ensure_future(getattr(chat_utils, helper)(_write)))
        await async_wait_until(entered.is_set, describe=lambda: "the worker never started")
        # Returning leaves the write pending: asyncio.run's teardown cancels every task.

    asyncio.run(_main())

    assert watch.calls <= 3, (
        f"{helper} re-awaited its worker {watch.calls} times at loop teardown: "
        "each re-await of a cancelled task raises at once, so it would spin forever"
    )
    assert watch.seen.get("cancelled") is True, f"the write must end cancelled: {watch.seen!r}"
    # asyncio.run waits for the worker thread, so the write itself still finished.
    assert watch.seen.get("write_finished") is True


def test_a_write_queued_behind_a_busy_executor_still_runs_at_teardown(monkeypatch):
    """Teardown's cancellation never cancels a write that has not started yet."""
    from kiro_crew.dashboard.chat_utils import run_config_write

    watch = _Watch()
    _counting_shield(monkeypatch, watch)
    busy = threading.Event()
    queued = threading.Event()

    class _Executor(concurrent.futures.ThreadPoolExecutor):
        submitted = 0

        def submit(self, fn, /, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            self.submitted += 1
            if self.submitted == 2:  # the first is the blocker, the second the write
                queued.set()
            return future

    def _blocker() -> None:
        busy.set()
        watch.seen["blocker_released"] = watch.release.wait(30)

    def _write() -> str:
        watch.seen["write_ran"] = True
        return "written"

    async def _main() -> None:
        executor = _Executor(max_workers=1)
        asyncio.get_running_loop().set_default_executor(executor)
        executor.submit(_blocker)
        await async_wait_until(busy.is_set, describe=lambda: "the blocker never started")
        watch.track(asyncio.ensure_future(run_config_write(_write)))
        await async_wait_until(queued.is_set, describe=lambda: "the write was never queued")
        # The only worker is still busy, so the write is queued when teardown cancels.

    asyncio.run(_main())

    assert watch.seen.get("blocker_released") is True, f"never released: {watch.seen!r}"
    assert watch.seen.get("write_ran") is True, f"the queued write never ran: {watch.seen!r}"
    assert watch.seen.get("cancelled") is True
