"""Lower bounds on a span read off the real clock, with two clock ticks of slack.

On Windows through Python 3.12 ``time.monotonic()`` (``GetTickCount64``) and
``time.time()`` step once per timer tick, 1/64 s, and ``platform_compat.awake_now()``
(``QueryUnbiasedInterruptTime``) advances on the same interrupt. Each reading can lag
the true time by up to a tick, so the difference of two readings can come out one tick
short of the sleep or window it spans, and one more when the code under test waited
on a different clock than the test reads. ``assert elapsed >= 0.3`` then fails as
``0.296 >= 0.3``. The flake-pattern ratchet counts that bare shape as
``K26-tickless-elapsed-floor``; :func:`assert_elapsed_at_least` is the form it accepts.

A dedicated ``*_helpers.py`` imported by bare name, per the repo convention.
"""

from __future__ import annotations

import sys
import time

#: One step of Windows' timer interrupt.
WINDOWS_TICK = 1 / 64


def clock_slack(platform: str = sys.platform) -> float:
    """What a lower bound may lose on *platform*: one tick per reading of the two
    readings that make a span."""
    tick = max(
        time.get_clock_info("monotonic").resolution, time.get_clock_info("time").resolution
    )
    if platform == "win32":
        # Windows reports a finer resolution for some clocks than the interrupt that
        # advances awake_now(), so its floor is the interrupt tick itself.
        tick = max(tick, WINDOWS_TICK)
    return 2 * tick


CLOCK_SLACK = clock_slack()


def assert_elapsed_at_least(elapsed: float, expected: float, what: str = "span") -> None:
    """Assert *elapsed* reached *expected*, allowing :data:`CLOCK_SLACK` of tick loss.

    Both are seconds: convert a ``monotonic_ns()`` span first. A span that really
    falls short (measured from the wrong point, or a window that closes early by more
    than the clock's own step) still fails."""
    assert elapsed >= expected - CLOCK_SLACK, (
        f"{what} was {elapsed:.4f}s, short of {expected:.4f}s by more than the "
        f"clock's {CLOCK_SLACK:.4f}s slack"
    )
