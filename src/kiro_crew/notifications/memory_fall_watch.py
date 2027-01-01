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
  growing, not the largest one (``session_memory_guard``, trigger ``fall``), once
  :attr:`MemoryFallWatch.levelled_off` does not say the fall stopped during its
  re-measure.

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
#: The span the fall rate is measured over. No rate is read until the readings
#: span most of it, so the first fast step after a start or a gap is not a rate.
FALL_WINDOW_SECS = 5.0
#: Below this average fall nothing is signalled, however close the threshold is: the
#: posture sample at 5 s covers a slow fall.
FALL_MIN_GB_PER_SEC = 0.5
#: The span of the newest rate. A fall that starts after a flat spell is averaged
#: down by the flat part of the window, so the rate is the faster of the two.
RECENT_SECS = 2.0
#: How soon, at the measured rate, free memory must reach the critical threshold.
#: The guard needs 10 s from a signal to a freed host: up to 3 s before the loop
#: runs the pass under pressure, 2 s for its two scans around the 1 s re-measure,
#: and the 5 s SIGTERM grace before SIGKILL; 2 s of margin on top. Not wider: the
#: horizon is in seconds, so on a large host a parallel build that takes tens of GB
#: in a few seconds and then levels off reads as a runaway. Replayed at 0 and 3 s
#: of added delay, 15 s already stops such a build; 12 s stops none and leaves a
#: 5 GB/s runaway on a 123 GB host with 15 GB free (rfc-host-memory-guard.md §4.1
#: point 4).
FALL_HORIZON_SECS = 12.0
#: The least time between two ``fall`` signals; the guard pass is single-flight, so
#: this keeps the loop from being woken every second while one runs. A pass that
#: stopped nothing because the fall levelled off re-arms it (:meth:`rearm`): if
#: the fall goes on, the retry comes at the next reading.
SIGNAL_COOLDOWN_SECS = 5.0

SIGNAL_SAMPLE = "sample"
SIGNAL_FALL = "fall"


def _rate_since(readings: "deque[tuple[float, float]]", secs: float) -> float:
    """The fall in GB/s from the newest reading at least *secs* old to the newest."""
    t1, gb1 = readings[-1]
    for t0, gb0 in reversed(readings):
        if t1 - t0 >= secs:
            return (gb0 - gb1) / (t1 - t0)
    t0, gb0 = readings[0]
    return (gb0 - gb1) / (t1 - t0)


def fall_rate_gb_per_sec(readings: "deque[tuple[float, float]]") -> float | None:
    """The fall in GB/s over *readings* ``(clock, free GB)``, or None.

    The average over the window, or the last :data:`RECENT_SECS` when they fall
    faster and the window itself falls at least :data:`FALL_MIN_GB_PER_SEC`: a build
    that takes back memory one compiler batch just gave up shows no loss over the
    window, so its two-second step is not a rate. The last :data:`RECENT_SECS` claim
    no more than the whole window lost: free memory at 60, 60, 72, 64, 56 GB lost
    4 GB, not the 16 GB of its last two seconds. A fall after a flat spell loses all
    of the window's loss in those seconds, so it reads at its full speed. None until the
    readings span most of :data:`FALL_WINDOW_SECS`, so one fast step on the first two
    reads is not a rate.
    """
    if len(readings) < 2:
        return None
    t0, t1 = readings[0][0], readings[-1][0]
    if t1 - t0 < FALL_WINDOW_SECS * 0.8:
        return None
    window = _rate_since(readings, t1 - t0)
    if window < FALL_MIN_GB_PER_SEC:
        return window
    # shortcut: a fall that starts right after free memory rose inside the window
    # reads slower until the rise leaves it (about 1 s); measure the fall from the
    # window's highest reading if such a late signal is ever seen to matter.
    recent = min(_rate_since(readings, RECENT_SECS), window * (t1 - t0) / RECENT_SECS)
    return max(window, recent)


def levelled_off(readings: "deque[tuple[float, float]]", critical_gb: float) -> bool:
    """Whether *readings* show the fall has levelled off. Pure.

    True only on a measured window (:func:`fall_rate_gb_per_sec` is not None) that
    does not call for ``fall``, or whose last :data:`RECENT_SECS` fall slower than
    :data:`FALL_MIN_GB_PER_SEC`. Too few readings, an unread gap or the guard's off
    switch show nothing, so they read False: the guard then acts as it would
    without the check. The guard asks this after its 1 s re-measure: a fall that
    has levelled off by then is no reason to stop the tree that grew in that second.
    """
    if critical_gb <= 0 or fall_rate_gb_per_sec(readings) is None:
        return False
    found = verdict(readings, None, 0.0, critical_gb)
    if found is None or found[0] != SIGNAL_FALL:
        return True
    return _rate_since(readings, RECENT_SECS) < FALL_MIN_GB_PER_SEC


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
        #: :func:`levelled_off` at the newest reading, written here, read by the
        #: guard after its re-measure: a bool swap.
        self.levelled_off = False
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

    def rearm(self) -> None:
        """Let the next ``fall`` reading signal at once, past the cool-down.

        Called when a guard pass stopped nothing because the fall levelled off, so
        a fall that resumes is retried at the next reading. A float swap.
        """
        self._last_fall = float("-inf")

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
                self.levelled_off = False
                return
            now = self._clock()
            self._readings.append((now, gb))
            while len(self._readings) > 2 and now - self._readings[1][0] >= FALL_WINDOW_SECS:
                self._readings.popleft()
            pressure_gb, critical_gb = self.thresholds
            self.levelled_off = levelled_off(self._readings, critical_gb)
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
