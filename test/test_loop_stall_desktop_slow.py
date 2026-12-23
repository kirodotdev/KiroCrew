"""The desktop watchdog as the gateway builds it, on a real loop thread and a fake clock."""

from __future__ import annotations

import asyncio

from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog


def _silent_polls(run_poll, **watchdog) -> float:
    """Poll through 50 s of silence with *run_poll*; the last alarm deadline, in seconds."""
    clock = {"now": 100.0, "due": 0.0}
    wd = LoopStallWatchdog(
        exit_after=25.0,
        desktop_hosted=True,
        now=lambda: clock["now"],
        suspend_clock=lambda: None,
        dump=lambda: None,
        enrich=lambda silence: [],
        arm_later=lambda seconds: clock.update(due=clock["now"] + seconds),
        cancel_later=lambda: None,
        **watchdog,
    )
    wd._later_active = True

    def poll() -> None:
        clock["now"] += 5.0
        wd.check()

    async def main() -> None:
        wd.beat()
        await run_poll(poll)

    asyncio.run(main())
    return clock["due"] - 100.0


def test_a_silent_loop_that_runs_new_callbacks_gets_a_later_alarm() -> None:
    async def slow(poll) -> None:
        for _ in range(10):
            poll()
            await asyncio.sleep(0)

    assert _silent_polls(slow) == 75.0


def test_a_silent_loop_inside_one_callback_keeps_the_exact_alarm() -> None:
    from kiro_crew.dashboard.loop_progress import LoopProgress

    async def stuck(poll) -> None:
        for _ in range(10):
            poll()

    # No CPU reading: the polls themselves run on this thread and would count as its work.
    progress = LoopProgress(25.0, cpu=lambda thread_id: None)
    assert _silent_polls(stuck, progress=progress) == 25.0
