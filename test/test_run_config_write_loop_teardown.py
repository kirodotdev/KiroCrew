"""``run_config_write`` ends when the loop's own teardown cancels its worker task.

``asyncio.run`` ends by cancelling every task still pending (``_cancel_all_tasks``):
the write's caller AND the ``to_thread`` task the helper made for its worker. Once
that worker task is cancelled, re-awaiting it through ``asyncio.shield`` raises at
once without yielding, so a helper that absorbs every ``CancelledError`` re-awaits
it forever and the loop never runs another callback. ``run_to_completion`` checks
``task.cancelled()`` for exactly this; the count of re-awaits is what the test reads.
The order is forced with events, never slept for.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from kiro_crew.testing.wait import async_wait_until

#: Past this many shields the helper is spinning; the guard breaks the loop so the
#: test can report the count instead of hanging.
_SPIN_GUARD = 50


class _Spinning(Exception):
    """Raised by the counting shield once the helper has re-awaited past the guard."""


def _counting_shield(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    real_shield = asyncio.shield

    def _shield(arg):
        calls[0] += 1
        if calls[0] > _SPIN_GUARD:
            raise _Spinning(calls[0])
        return real_shield(arg)

    # The helpers read ``asyncio.shield`` through the asyncio module at call time.
    monkeypatch.setattr(asyncio, "shield", _shield)
    return calls


def _run_with_write_pending_at_teardown(start_write) -> dict:
    """``asyncio.run`` a main that returns while a write's worker thread is still busy."""
    entered = threading.Event()
    release = threading.Event()
    seen: dict = {}

    def _write() -> str:
        entered.set()
        # True only when the write was released in time and ran to its end.
        seen["write_finished"] = release.wait(30)
        return "written"

    async def _main() -> None:
        task = asyncio.ensure_future(start_write(_write))

        def _done(t: asyncio.Future) -> None:
            seen["cancelled"] = t.cancelled()
            seen["error"] = None if t.cancelled() else t.exception()
            release.set()  # let the worker thread finish so the executor can shut down

        task.add_done_callback(_done)
        await async_wait_until(entered.is_set, describe=lambda: "the worker never started")
        # Returning leaves the write pending: asyncio.run's teardown cancels every task.

    asyncio.run(_main())
    return seen


def test_run_config_write_ends_when_loop_teardown_cancels_its_worker(monkeypatch):
    from kiro_crew.dashboard.chat_utils import run_config_write

    calls = _counting_shield(monkeypatch)
    seen = _run_with_write_pending_at_teardown(run_config_write)

    assert calls[0] <= 3, (
        f"run_config_write re-awaited its cancelled worker {calls[0]} times at loop "
        "teardown: each re-await raises at once, so without the guard the loop spins forever"
    )
    assert seen.get("cancelled") is True, f"the write must end cancelled, got {seen!r}"
    # asyncio.run waits for the worker thread, so the write itself still finished.
    assert seen.get("write_finished") is True


def test_run_to_completion_already_ends_when_loop_teardown_cancels_its_task(monkeypatch):
    """The sibling helper, left as on the pin: ``drained_to_thread`` goes through it."""
    from kiro_crew.dashboard.chat_utils import drained_to_thread

    calls = _counting_shield(monkeypatch)
    seen = _run_with_write_pending_at_teardown(drained_to_thread)

    assert calls[0] <= 3
    assert seen.get("cancelled") is True
    assert seen.get("write_finished") is True
