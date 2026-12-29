"""A one-second watch on the host's free memory that wakes the memory guard early.

``ResourcePressureNotifier`` samples every 30 s while the host is ample and every 5 s
once it is tight, on the event-loop heartbeat. A runaway child on a large swapless
host can take all of it between two of those samples, so the host stalls before any
sample reads it as tight (rfc-host-memory-guard.md §2.3, §4.1 point 4). This thread
reads ``MemAvailable``
once a second, off the loop, and hands the notifier one of two signals:

* ``"sample"``: free memory just crossed below the tight threshold, so the next
  posture sample runs now instead of up to 30 s later;
* ``"fall"``: free memory fell at least :data:`FALL_MIN_GB_PER_SEC` on average over
  the last :data:`FALL_WINDOW_SECS`, and at that rate it reaches the critical
  threshold within :data:`FALL_HORIZON_SECS`. The guard then stops the tree that is
  growing, not the largest one (``session_memory_guard``, trigger ``fall``).

The thread only reads one procfs file and calls back; it decides nothing about which
process to stop. Linux only: elsewhere no tree is stopped, so an early wake buys
nothing.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable

logger = logging.getLogger(__name__)

#: How often the thread reads free memory.
POLL_SECS = 1.0
#: The span the fall rate is measured over. A burst shorter than this (a linker, an
#: unpack) averages down; a runaway keeps the rate up for the whole window.
FALL_WINDOW_SECS = 5.0
#: Below this average fall nothing is signalled, however close the threshold is: the
#: posture sample at 5 s covers a slow fall.
FALL_MIN_GB_PER_SEC = 0.5
#: How soon, at the measured rate, free memory must reach the critical threshold.
#: Wider than the guard's own work: a 1 s re-measure, the 5 s SIGTERM grace and the
#: loop's latency under pressure.
FALL_HORIZON_SECS = 30.0
#: The least time between two ``fall`` signals; the guard pass is single-flight, so
#: this only keeps the loop from being woken every second while one runs.
SIGNAL_COOLDOWN_SECS = 5.0

SIGNAL_SAMPLE = "sample"
SIGNAL_FALL = "fall"


def fall_rate_gb_per_sec(readings: "deque[tuple[float, float]]") -> float | None:
    """The average fall in GB/s over *readings* ``(clock, free GB)``, or None.

    None until the readings span most of :data:`FALL_WINDOW_SECS`, so one fast step
    on the first two reads is not a rate.
    """
    if len(readings) < 2:
        return None
    (t0, gb0), (t1, gb1) = readings[0], readings[-1]
    span = t1 - t0
    if span < FALL_WINDOW_SECS * 0.8:
        return None
    return (gb0 - gb1) / span


def verdict(
    readings: "deque[tuple[float, float]]",
    previous_gb: float | None,
    pressure_gb: float,
    critical_gb: float,
) -> tuple[str, float] | None:
    """``(signal, fall GB/s)`` for the newest reading, or None. Pure.

    ``critical_gb <= 0`` is the guard's off switch, so it signals nothing. A fall
    wins over a crossing: it carries more.
    """
    if critical_gb <= 0 or not readings:
        return None
    now_gb = readings[-1][1]
    rate = fall_rate_gb_per_sec(readings)
    if rate is not None and rate >= FALL_MIN_GB_PER_SEC:
        if (now_gb - critical_gb) / rate <= FALL_HORIZON_SECS:
            return SIGNAL_FALL, rate
    if pressure_gb > 0 and previous_gb is not None and previous_gb > pressure_gb >= now_gb:
        return SIGNAL_SAMPLE, rate or 0.0
    return None


class MemoryFallWatch:
    """The daemon thread; :meth:`thresholds` is set from each posture sample."""

    def __init__(
        self,
        on_signal: Callable[[str, float], None],
        *,
        read_free_gb: Callable[[], float | None],
        clock: Callable[[], float] = time.monotonic,
        poll_secs: float = POLL_SECS,
    ) -> None:
        self._on_signal = on_signal
        self._read = read_free_gb
        self._clock = clock
        self._poll = poll_secs
        self._readings: deque[tuple[float, float]] = deque()
        self._previous: float | None = None
        self._last_fall = float("-inf")
        # (pressure_gb, critical_gb), written on the loop, read here: a tuple swap.
        self.thresholds: tuple[float, float] = (0.0, 0.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="kirocrew-memory-fall-watch", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self._poll):
            self.step()

    def step(self) -> None:
        """Take one reading and signal when it calls for one. Never raises."""
        try:
            gb = self._read()
            if gb is None:
                self._readings.clear()
                self._previous = None
                return
            now = self._clock()
            self._readings.append((now, gb))
            while len(self._readings) > 2 and now - self._readings[1][0] >= FALL_WINDOW_SECS:
                self._readings.popleft()
            pressure_gb, critical_gb = self.thresholds
            found = verdict(self._readings, self._previous, pressure_gb, critical_gb)
            self._previous = gb
            if found is None:
                return
            signal, rate = found
            if signal == SIGNAL_FALL:
                if now - self._last_fall < SIGNAL_COOLDOWN_SECS:
                    return
                self._last_fall = now
            self._on_signal(signal, rate)
        except Exception:
            logger.debug("memory fall watch step failed", exc_info=True)


def linux_free_gb() -> float | None:
    """The host's ``MemAvailable`` in GB, or None when it cannot be read."""
    from kiro_crew.platform_compat_metrics import _linux_available_mib

    mib = _linux_available_mib()
    return None if mib <= 0 else mib / 1024.0
