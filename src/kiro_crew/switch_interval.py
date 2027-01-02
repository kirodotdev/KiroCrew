"""How long a busy thread of the gateway may keep the interpreter lock from a waiting one.

CPython takes the lock from a running thread only after another one has waited a *switch
interval* for it, 5 ms by default. Every thread of the gateway, the event loop included, gives
the lock up at each system call and at each hand-over to another thread, and has to win it
back. So while one thread computes (folds a log, parses a file), a request that does ten such
steps waits up to 50 ms for a few hundred microseconds of its own work.

:func:`shorten` asks for :data:`DEFAULT_MS` once, when the gateway starts. Measured inside a
running gateway with its own work in the background, median time of a chat page:

====================================  =====  =====  =====  ======
Background work                        5 ms   2 ms   1 ms  0.5 ms
====================================  =====  =====  =====  ======
none                                     19     20     20      17
rebuilding a work board                 174     89     72      54
parsing JSON lines                      167     90     67      55
both and a chat's row count             529    283    184     135
====================================  =====  =====  =====  ======

**What it costs.** More switches, and each takes some time from the work. One long computation
beside short requests keeps its speed (within 2%); three at once do 14% less for each second
of processor time, twelve 26%. Work that holds the lock inside one C call, such as
``json.loads`` of one huge line, gives it up no sooner, whatever the interval is.

**Who gets it.** Only the gateway's own process: ``gateway_entry.start`` is the one caller, and
the interval belongs to the running interpreter, so a tool, an MCP server or an app backend the
gateway starts has CPython's.

**Windows** counts the wait for the lock in whole milliseconds. Less than one is no wait at
all: every waiting thread would spin and ask for the lock without a pause. So the interval is
at least :data:`WINDOWS_MIN_MS` there. And the wait ends only at a tick of the system timer,
every 15.6 ms: an ``os.stat`` beside one computing thread takes 10.1 ms on average with 5 ms,
7.5 with 1 ms, and 1.5 with a tick every millisecond too, which :class:`FineTimer` asks for while
threads wait. Windows 11 may ignore that for a process with no visible window.

**A free-threaded build** has no such wait while its lock is off. The value is still set,
because an extension module can turn the lock on.

``KIROCREW_SWITCH_INTERVAL_MS`` in the gateway's environment sets another number of
milliseconds; ``0`` leaves CPython's own. ``diag.threads.gil_runtime`` reports the one in force.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Final

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

SWITCH_ENV: Final = "KIROCREW_SWITCH_INTERVAL_MS"
DEFAULT_MS: Final = 0.5
WINDOWS_MIN_MS: Final = 1.0
#: The longest one a person can ask for. Every other thread would stand still that long.
MAX_MS: Final = 1000.0

#: A probe reading that shows a wait, in milliseconds: 0.4% of them in a calm gateway, 70% beside
#: one computing thread. While the fine tick is on, 1.5 shows one: 1% and 58%.
_WAITS_MS: Final = 3.0
_STILL_WAITS_MS: Final = 1.5
#: This many more waits than calm readings. In five calm minutes no wait followed another.
_LASTING: Final = 3
_HOLD_READINGS: Final = 500  # 10 s


def interval_ms() -> float:
    """The interval to run with, in milliseconds; 0 for CPython's own."""
    wanted, asked = DEFAULT_MS, os.environ.get(SWITCH_ENV, "").strip()
    if asked:
        try:
            wanted = float(asked)
        except ValueError:
            wanted = -1.0
        if not 0 <= wanted <= MAX_MS:
            logger.warning(
                "%s must be a number from 0 to %g, not %r: using %g",
                SWITCH_ENV,
                MAX_MS,
                asked,
                DEFAULT_MS,
            )
            wanted = DEFAULT_MS
    if wanted and platform_compat.IS_WINDOWS:
        return max(wanted, WINDOWS_MIN_MS)
    return wanted


def shorten() -> None:
    """Set the interval for this process, unless it is to keep CPython's own."""
    wanted = interval_ms()
    if wanted:
        sys.setswitchinterval(wanted / 1000)


class FineTimer:
    """Windows' timer tick every millisecond, held while threads wait for the lock.

    The gateway's probe (``diag.threads``) hands over how late each of its short sleeps ended.
    The tick costs the host power, so it is given back 10 s after the last lasting wait.
    """

    def __init__(self) -> None:
        self._waits = 0  # one more for each wait, one less for each calm reading
        self._left = 0  # readings until the tick is given back; 0 while it is not asked for
        self._granted = False

    def waited(self, ms: float) -> None:
        bound = _STILL_WAITS_MS if self._left else _WAITS_MS
        self._waits = min(self._waits + 1, _LASTING) if ms >= bound else max(self._waits - 1, 0)
        if self._waits == _LASTING:
            if not self._left:
                self._granted = platform_compat.fine_timer_tick(True)
            self._left = _HOLD_READINGS
        elif self._left:
            self._left -= 1
            if not self._left:
                self.close()

    def close(self) -> None:
        if self._granted:
            platform_compat.fine_timer_tick(False)
        self._granted = False
        self._waits = self._left = 0


def fine_timer() -> FineTimer | None:
    """One for the probe; None off Windows and where CPython's own interval is to stay."""
    return FineTimer() if platform_compat.IS_WINDOWS and interval_ms() else None
