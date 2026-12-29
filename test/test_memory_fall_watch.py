"""The one-second free-memory watch that wakes the memory guard before a fast fall.

rfc-host-memory-guard.md §4.1 point 4: a sustained fall that reaches the critical
threshold within the horizon signals ``fall``; a burst shorter than the window, a
slow fall, or a fall far from the threshold signals nothing; a crossing below the
tight threshold signals ``sample``; ``resource_critical_gb = 0`` turns it off; one
``fall`` signal per cool-down. Every reading is injected: nothing reads the host.
"""

from __future__ import annotations

from collections import deque

from kiro_crew.notifications import memory_fall_watch as mfw
from kiro_crew.notifications.memory_fall_watch import (
    FALL_WINDOW_SECS,
    SIGNAL_FALL,
    SIGNAL_SAMPLE,
    MemoryFallWatch,
    verdict,
)


def _series(points: list[tuple[float, float]]) -> deque[tuple[float, float]]:
    return deque(points)


def test_a_sustained_fall_within_the_horizon_signals_fall() -> None:
    # 5 GB/s for 5 s from 60 GB: critical (2 GB) in about 6 s.
    readings = _series([(t, 60.0 - 5.0 * t) for t in range(6)])
    found = verdict(readings, 40.0, pressure_gb=4.0, critical_gb=2.0)
    assert found is not None
    assert found[0] == SIGNAL_FALL
    assert abs(found[1] - 5.0) < 1e-9


def test_a_fall_far_from_the_threshold_signals_nothing() -> None:
    # 1 GB/s with 150 GB free: 148 s to critical, past the 30 s horizon.
    readings = _series([(t, 155.0 - t) for t in range(6)])
    assert verdict(readings, 151.0, pressure_gb=4.0, critical_gb=2.0) is None


def test_a_slow_fall_near_the_threshold_signals_nothing() -> None:
    readings = _series([(t, 8.0 - 0.1 * t) for t in range(6)])
    assert verdict(readings, 7.6, pressure_gb=4.0, critical_gb=2.0) is None


def test_a_burst_shorter_than_the_window_is_no_rate() -> None:
    # Two reads 2 s apart: too short a span to be a rate, however steep.
    readings = _series([(0.0, 40.0), (2.0, 20.0)])
    assert mfw.fall_rate_gb_per_sec(readings) is None
    assert verdict(readings, 40.0, pressure_gb=4.0, critical_gb=2.0) is None


def test_a_crossing_below_tight_asks_for_a_sample_now() -> None:
    readings = _series([(0.0, 4.5), (1.0, 3.9)])
    assert verdict(readings, 4.5, pressure_gb=4.0, critical_gb=2.0) == (SIGNAL_SAMPLE, 0.0)
    # Already below: no new crossing.
    assert verdict(readings, 3.95, pressure_gb=4.0, critical_gb=2.0) is None


def test_critical_zero_turns_the_watch_off() -> None:
    readings = _series([(t, 60.0 - 5.0 * t) for t in range(6)])
    assert verdict(readings, 40.0, pressure_gb=4.0, critical_gb=0.0) is None


class _Feed:
    def __init__(self, values: list[float | None]) -> None:
        self.values = values
        self.t = 0.0

    def read(self) -> float | None:
        return self.values.pop(0)

    def clock(self) -> float:
        return self.t


def test_the_watch_signals_one_fall_per_cooldown_and_keeps_its_window() -> None:
    feed = _Feed([60.0 - 5.0 * t for t in range(12)])
    got: list[tuple[str, float]] = []
    watch = MemoryFallWatch(
        lambda kind, rate: got.append((kind, rate)), read_free_gb=feed.read, clock=feed.clock
    )
    watch.thresholds = (4.0, 2.0)
    for t in range(12):
        feed.t = float(t)
        watch.step()
        assert watch._readings[-1][0] - watch._readings[0][0] <= FALL_WINDOW_SECS
    kinds = [kind for kind, _rate in got]
    # The first fall at t=4 (span 4 s), the next only after the 5 s cool-down.
    assert kinds == [SIGNAL_FALL, SIGNAL_FALL]


def test_an_unreadable_reading_clears_the_window() -> None:
    feed = _Feed([60.0, 55.0, None, 50.0])
    watch = MemoryFallWatch(lambda *_a: None, read_free_gb=feed.read, clock=feed.clock)
    for t in range(4):
        feed.t = float(t)
        watch.step()
    assert list(watch._readings) == [(3.0, 50.0)]


def test_a_failing_sink_never_stops_the_watch() -> None:
    feed = _Feed([60.0 - 5.0 * t for t in range(6)])

    def boom(_kind: str, _rate: float) -> None:
        raise RuntimeError("loop closed")

    watch = MemoryFallWatch(boom, read_free_gb=feed.read, clock=feed.clock)
    watch.thresholds = (4.0, 2.0)
    for t in range(6):
        feed.t = float(t)
        watch.step()  # raises nothing
