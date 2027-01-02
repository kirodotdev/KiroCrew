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
  :meth:`MemoryFallWatch.fall_goes_on` confirms it after the guard's re-measure.

The signal comes early, from the last seconds; it cannot tell a compiler batch that
takes back the memory the one before it gave up (60, 60, 72, 64, 56) from a runaway
that started the same way (90, 90, 103, 95, 87). Only the next seconds can, so the
guard's confirm reads free memory fresh and goes on only when the fall since the
lowest reading after the signal still reaches the critical threshold within the
horizon: 56 to 55 GB is 49 s away and stops nothing, 87 to 79 GB is 9 s away and
stops the tree. When it does not, the guard reads again once a second, a few times,
in the same pass, so a runaway that only paused is stopped there.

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
#: stopped nothing because its confirm found the fall slowed re-arms it
#: (:meth:`rearm`): if the fall goes on, the retry comes at the next reading.
SIGNAL_COOLDOWN_SECS = 5.0

#: The confirm measures a fresh read from a watch reading at least this old.
CONFIRM_SECS = 1.0
#: The readings the confirm measures from start at the ``fall`` signal that woke
#: the guard, and a signal while that pass runs never moves them. A later signal
#: starts them afresh once the pass has ended: it let the tree go on or gave up
#: (:meth:`MemoryFallWatch.rearm`), or no confirm has read for CONFIRM_HOLD_SECS
#: (a cancelled pass; the loop may lag 3 s under pressure), or none came within
#: CONFIRM_WAKE_SECS of the signal (a pass that ended before its confirm). A slow
#: pass keeps its readings for that long; a base left from such a pass costs at
#: most one pass, since a fresh read well above it gives up at once.
CONFIRM_WAKE_SECS = 30.0
CONFIRM_HOLD_SECS = 5.0
#: A fresh read more than this far above the confirm's base is a rise that gives
#: up. Less than one second of the least fall rate the watch acts on cannot be told
#: from the jitter of a paused runaway, which keeps its retries.
CONFIRM_RISE_GB = FALL_MIN_GB_PER_SEC * CONFIRM_SECS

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
    window, so its two-second step is not a rate. None until the readings span most
    of :data:`FALL_WINDOW_SECS`, so one fast step on the first two reads is not a rate.
    """
    if len(readings) < 2:
        return None
    t0, t1 = readings[0][0], readings[-1][0]
    if t1 - t0 < FALL_WINDOW_SECS * 0.8:
        return None
    window = _rate_since(readings, t1 - t0)
    if window < FALL_MIN_GB_PER_SEC:
        return window
    return max(window, _rate_since(readings, RECENT_SECS))


def fall_goes_on(base: tuple[float, float], fresh: tuple[float, float], critical_gb: float) -> bool:
    """Whether the fall from *base* to *fresh* ``(clock, free GB)`` still calls for ``fall``.

    Pure. The rate is over the real time between the two reads, so a slow poll is
    not read as a fast fall. ``critical_gb <= 0`` (the guard's off switch) and a
    base no older than *fresh* show nothing, so they read True: the guard then acts
    as it would without the check.
    """
    (t0, gb0), (t1, gb1) = base, fresh
    if critical_gb <= 0 or t1 <= t0:
        return True
    rate = (gb0 - gb1) / (t1 - t0)
    return rate >= FALL_MIN_GB_PER_SEC and (gb1 - critical_gb) / rate <= FALL_HORIZON_SECS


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
        #: The readings as of the newest one, and those since the last ``fall``
        #: signal, written here, read by :meth:`fall_goes_on` off this thread:
        #: tuple swaps.
        self._snapshot: tuple[tuple[float, float], ...] = ()
        self._since_fall: deque[tuple[float, float]] = deque(maxlen=64)
        self._since_fall_snapshot: tuple[tuple[float, float], ...] = ()
        #: When the readings since the signal last started, and when
        #: :meth:`fall_goes_on` last read: float swaps; see CONFIRM_WAKE_SECS.
        self._woke_at = float("-inf")
        self._confirmed_at = float("-inf")
        #: Whether a confirm since the last accepted signal found the fall slowed:
        #: a bool swap, written by :meth:`step`, :meth:`rearm` and
        #: :meth:`fall_goes_on`, read by :meth:`fall_goes_on`.
        self._slowed = False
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

        Called when a guard pass stopped nothing because its confirms found the fall
        slowed, so a fall that resumes is retried at the next reading, measured from
        that signal on. Float swaps.
        """
        self._confirmed_at = self._woke_at = float("-inf")
        self._last_fall = float("-inf")
        self._slowed = False

    def fall_goes_on(self) -> bool | None:
        """The guard's confirm: read free memory now and judge the fall since the signal.

        :func:`fall_goes_on` to a fresh read from the LOWEST watch reading since the
        last ``fall`` signal that is at least :data:`CONFIRM_SECS` old (the latest
        of equal ones), or from the newest such reading when none is. Measured from
        the lowest, memory a compiler batch takes back after the last one gave it up
        is no fall; a runaway, which only falls, is measured over its newest second.

        True: the fall goes on, so the guard stops the growing tree; also when there
        is no such reading or the read fails, as the guard would act without the
        check. Once a confirm since the signal found the fall slowed, a retry that
        cannot measure keeps that answer, so only a read stops the tree after a
        slowdown. False: it slowed, and a retry may still find it falling. None: give
        up now and stop nothing, since the guard is off (``critical_gb <= 0``),
        free memory rose more than :data:`CONFIRM_RISE_GB` above the base (a retry
        could only measure a new fall from a reading it already left behind), or it
        is at or under the critical line, where the guard's ``critical`` trigger
        acts without waiting on this pass.
        Reads procfs, so the guard calls it off the loop.
        """
        # shortcut: a runaway that starts right after a fast fall and a rise, within
        # one pass, is measured from the low before the rise, so this pass gives up
        # and the next signal's pass stops it; replayed, 24 of 11,040 shapes of that
        # kind end at 0 GB where main stops the first fall (worst: 25 GB against
        # 73). Measure from the last rise if such a shape is seen on a real host.
        critical_gb = self.thresholds[1]
        if critical_gb <= 0:
            return None
        gb = self._read()
        if gb is None:
            return not self._slowed
        now = self._clock()
        self._confirmed_at = now
        old = [r for r in self._since_fall_snapshot if now - r[0] >= CONFIRM_SECS]
        if old:
            base: tuple[float, float] | None = min(old, key=lambda r: (r[1], -r[0]))
        else:
            base = next((r for r in reversed(self._snapshot) if now - r[0] >= CONFIRM_SECS), None)
        if base is None and self._slowed:
            return False
        if base is None or fall_goes_on(base, (now, gb), critical_gb):
            self._confirmed_at = self._woke_at = float("-inf")
            self._slowed = False
            return True
        if gb > base[1] + CONFIRM_RISE_GB or gb <= critical_gb:
            return None
        self._slowed = True
        return False

    def _pass_ended(self, now: float) -> bool:
        """Whether the pass the last wake started has ended its confirms."""
        if self._confirmed_at >= self._woke_at:
            return now - self._confirmed_at >= CONFIRM_HOLD_SECS
        return now - self._woke_at >= CONFIRM_WAKE_SECS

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
                self._snapshot = ()
                self._since_fall.clear()
                self._since_fall_snapshot = ()
                return
            now = self._clock()
            self._readings.append((now, gb))
            while len(self._readings) > 2 and now - self._readings[1][0] >= FALL_WINDOW_SECS:
                self._readings.popleft()
            self._snapshot = tuple(self._readings)
            self._since_fall.append((now, gb))
            pressure_gb, critical_gb = self.thresholds
            found = verdict(self._readings, self._previous, pressure_gb, critical_gb)
            self._previous = gb
            if found is not None and found[0] == SIGNAL_FALL:
                if now - self._last_fall < SIGNAL_COOLDOWN_SECS:
                    found = None
                else:
                    self._last_fall = now
                    self._slowed = False
                    if self._pass_ended(now):
                        self._woke_at = now
                        self._since_fall.clear()
                        self._since_fall.append((now, gb))
            self._since_fall_snapshot = tuple(self._since_fall)
            if found is None:
                return
            self._on_signal(*found)
        except Exception:
            logger.debug("memory fall watch step failed", exc_info=True)


def linux_free_gb() -> float | None:
    """The host's ``MemAvailable`` in GB, or None when it cannot be read."""
    from kiro_crew.platform_compat_metrics import _linux_available_mib

    mib = _linux_available_mib()
    return None if mib <= 0 else mib / 1024.0
