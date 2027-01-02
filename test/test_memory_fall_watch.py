"""The one-second free-memory watch that wakes the memory guard before a fast fall.

rfc-host-memory-guard.md §4.1 point 4: a sustained fall that reaches the critical
threshold within the horizon signals ``fall``; a burst shorter than the window, a
slow fall, or a fall far from the threshold signals nothing; a crossing below the
tight threshold signals ``sample``; ``resource_critical_gb = 0`` turns it off; one
``fall`` signal per cool-down. On a large host a parallel build that takes tens of GB
and levels off signals nothing, while a runaway signals with the guard's time left;
``fall_goes_on`` reads free memory fresh after the guard's re-measure and goes on only
when the fall since the lowest reading after the signal still reaches critical within
the horizon, gives up when the guard is off, memory rose or sits at critical, and
``rearm`` lets a fall that goes on signal at the next reading.
Every reading is injected: nothing reads the host.
"""

from __future__ import annotations

from collections import deque

import pytest

from kiro_crew.notifications import memory_fall_watch as mfw
from kiro_crew.notifications.memory_fall_watch import (
    FALL_HORIZON_SECS,
    FALL_WINDOW_SECS,
    SIGNAL_FALL,
    SIGNAL_SAMPLE,
    MemoryFallWatch,
    verdict,
)

#: A 123 GB host's shipped lines: 15 % and 5 % of total.
BIG_HOST = (18.45, 6.15)
#: What the guard needs from a signal to a freed host (the horizon's own comment).
GUARD_NEEDS_SECS = 10.0
#: The horizon the code comment says already stops builds.
WIDER_HORIZON_SECS = 15.0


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
    # 1 GB/s with 150 GB free: 148 s to critical, past the horizon.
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


def test_rearm_lets_the_next_reading_signal() -> None:
    # A guard pass that declined because the fall levelled off re-arms the watch, so
    # a fall that goes on signals at the next reading, not after the cool-down.
    feed = _Feed([60.0 - 5.0 * t for t in range(7)])
    got: list[float] = []
    watch = MemoryFallWatch(
        lambda kind, _rate: got.append(feed.t) if kind == SIGNAL_FALL else None,
        read_free_gb=feed.read,
        clock=feed.clock,
    )
    watch.thresholds = (4.0, 2.0)
    for t in range(7):
        feed.t = float(t)
        watch.step()
        if t == 4:
            watch.rearm()
    assert got == [4.0, 5.0]


def _first_fall(values: list[float], lines: tuple[float, float]) -> int | None:
    """The second at which *values* (one a second) first signal ``fall``."""
    feed = _Feed(list(values))
    got: list[float] = []
    watch = MemoryFallWatch(
        lambda kind, _rate: got.append(feed.t) if kind == SIGNAL_FALL else None,
        read_free_gb=feed.read,
        clock=feed.clock,
    )
    watch.thresholds = lines
    for t in range(len(values)):
        feed.t = float(t)
        watch.step()
        if got:
            return t
    return None


def _moves(start: float, steps: list[tuple[int, float]]) -> list[float]:
    """Free GB once a second: each step is (seconds, GB/s fall)."""
    out = [start]
    for secs, rate in steps:
        for _ in range(secs):
            out.append(out[-1] - rate)
    return out


def test_a_big_build_that_takes_tens_of_gb_and_levels_off_signals_nothing() -> None:
    # 123 GB host, 110 GB free, a parallel build at 3.36 GB/s for 6, 10 and 15 s,
    # and 14 s, to about the 64 GB free of a reported stop; each then flat.
    for secs in (6, 10, 15, 14):
        values = _moves(110.0, [(2, 0.0), (secs, 3.36), (30, 0.0)])
        assert _first_fall(values, BIG_HOST) is None, secs


def test_a_build_that_12_s_spares_is_one_that_15_s_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    # 110 GB free, 3.36 GB/s for 16 s, then flat at about 56 GB: a 12 s horizon
    # never reaches critical from there, a 15 s one does (56.2 - 6.15 = 50 GB).
    values = _moves(110.0, [(2, 0.0), (16, 3.36), (30, 0.0)])
    assert _first_fall(values, BIG_HOST) is None
    monkeypatch.setattr(
        mfw, "FALL_HORIZON_SECS", WIDER_HORIZON_SECS
    )  # flake-ok: a rule threshold, not a wait
    assert _first_fall(values, BIG_HOST) is not None


def test_a_runaway_on_a_big_host_signals_with_the_guards_time_left() -> None:
    values = _moves(110.0, [(3, 0.0), (22, 5.0)])
    at = _first_fall(values, BIG_HOST)
    assert at is not None
    secs_left = (values[at] - BIG_HOST[1]) / 5.0
    assert GUARD_NEEDS_SECS <= secs_left <= FALL_HORIZON_SECS


def test_a_fall_after_a_flat_spell_reads_its_own_speed() -> None:
    # 32 GB host, flat for 3 s, then 4 GB/s: the 5 s average reads 1.6 GB/s, the
    # last 2 s read 4, so the signal comes at the first full window.
    values = _moves(28.0, [(3, 0.0), (7, 4.0)])
    assert _first_fall(values, (4.8, 2.0)) == 4
    readings = _series([(float(t), values[t]) for t in range(6)])
    assert mfw.fall_rate_gb_per_sec(readings) == 4.0


def test_a_build_taking_back_what_a_compiler_batch_gave_up_signals_nothing() -> None:
    # Free memory holds at 34 GB, a batch exits (46 GB), the next batch grows back
    # to 34 GB. The last 2 s fall 6 GB, but the window shows no loss at all.
    values = [34.0, 34.0, 34.0, 46.0, 46.0, 46.0, 40.0, 34.0]
    assert _first_fall(values, BIG_HOST) is None
    readings = _series([(float(t), values[t]) for t in range(2, 8)])
    assert mfw.fall_rate_gb_per_sec(readings) == 0.0
    # Once the window starts at the 46 GB peak it reads a fall, but by the time the
    # guard's pass asks, after its scans, the last 2 s are flat: nothing is stopped.
    flat = values + [34.0, 34.0, 34.0]
    later = _series([(float(t), flat[t]) for t in range(5, 11)])
    assert mfw.verdict(later, None, 0.0, BIG_HOST[1]) is not None
    assert not mfw.fall_goes_on((10.0, 34.0), (11.2, 34.0), BIG_HOST[1])


def test_batches_turning_over_and_a_runaway_signal_alike_and_the_next_second_parts_them() -> None:
    # A batch exits (60 -> 72 GB) and the next grows past where the last one was;
    # a runaway after a batch exit starts the same way. Both signal at the same
    # reading: no rule on those five readings can tell them apart.
    harmless = [60.0, 60.0, 72.0, 64.0, 56.0]
    runaway = [90.0, 90.0, 103.0, 95.0, 87.0]
    assert _first_fall(harmless, BIG_HOST) == 4
    assert _first_fall(runaway, BIG_HOST) == 4
    # The confirm's fresh read does: 56 -> 55 GB is 49 s from critical, 87 -> 79 is 9.
    assert not mfw.fall_goes_on((4.0, 56.0), (5.0, 55.0), BIG_HOST[1])
    assert mfw.fall_goes_on((4.0, 87.0), (5.0, 79.0), BIG_HOST[1])


def test_the_confirm_measures_over_the_real_time_between_reads() -> None:
    # Polls 1.25 s apart: 64, 64, 76, 68, 55.5 signals; the fresh 55 GB is 0.4 GB/s
    # over the 1.25 s since the last reading, not 0.5 over a second.
    times = [1.25 * i for i in range(5)]
    feed = _Feed([64.0, 64.0, 76.0, 68.0, 55.5, 55.0])
    got: list[float] = []
    watch = MemoryFallWatch(
        lambda kind, _rate: got.append(feed.t) if kind == SIGNAL_FALL else None,
        read_free_gb=feed.read,
        clock=feed.clock,
        poll_secs=1.25,
    )
    watch.thresholds = BIG_HOST
    for t in times:
        feed.t = t
        watch.step()
    assert got == [5.0]
    feed.t = 6.25
    assert not watch.fall_goes_on()


def test_the_confirm_reads_from_the_newest_reading_at_least_a_second_old() -> None:
    feed = _Feed([50.0 - 3.0 * t for t in range(5)])
    watch = MemoryFallWatch(lambda *_a: None, read_free_gb=feed.read, clock=feed.clock)
    watch.thresholds = (18.45, 6.15)
    for t in range(5):
        feed.t = float(t)
        watch.step()  # the newest reading is 38 GB at t=4
    # Half a second after it: measured from 41 GB at t=3, so 3 GB/s over 1.5 s.
    feed.values = [36.5]
    feed.t = 4.5
    assert watch.fall_goes_on()
    # The same fresh read with the fall slowed to nothing in the newest second.
    feed.values = [38.0]
    feed.t = 5.0
    assert not watch.fall_goes_on()


def _watch_over(values: list[float]) -> tuple[MemoryFallWatch, _Feed, list[float]]:
    """A watch that has read *values* one a second, with the fall signals it gave."""
    feed = _Feed(list(values))
    fell: list[float] = []
    watch = MemoryFallWatch(
        lambda kind, _rate: fell.append(feed.t) if kind == SIGNAL_FALL else None,
        read_free_gb=feed.read,
        clock=feed.clock,
    )
    watch.thresholds = BIG_HOST
    for t in range(len(values)):
        feed.t = float(t)
        watch.step()
    return watch, feed, fell


def test_the_confirm_measures_from_the_lowest_reading_since_the_signal() -> None:
    # Two batches turn over back to back: 60, 60, 72, 64, 56 signals at 56 GB, then
    # 55, 55, 67, 59. The second batch's newest second falls 8 GB, but since the
    # lowest reading after the signal (55 GB) free memory lost 4 GB in 3 s.
    watch, feed, fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0, 55.0, 67.0, 59.0])
    assert fell[0] == 4.0
    feed.values, feed.t = [51.0], 9.0
    assert not watch.fall_goes_on()
    # A runaway only falls, so the lowest reading is its newest one at least 1 s old.
    watch, feed, fell = _watch_over([90.0, 90.0, 103.0, 95.0, 87.0])
    assert fell == [4.0]
    feed.values, feed.t = [79.0], 5.0
    assert watch.fall_goes_on()


def test_a_signal_while_the_pass_confirms_keeps_what_it_measures_from() -> None:
    values = [60.0, 60.0, 72.0, 64.0, 56.0, 55.0]
    watch, feed, fell = _watch_over(values)
    feed.values, feed.t = [55.0], 5.2
    assert not watch.fall_goes_on()  # the first confirm: slowed; the pass retries
    # The second batch falls while the pass retries, and the watch signals again
    # once the cool-down has passed: the readings still start at the first signal.
    for t, gb in [(6.0, 67.0), (7.0, 59.0), (8.0, 51.0), (9.0, 43.0)]:
        feed.values, feed.t = [gb], t
        watch.step()
        if t < 9.0:
            feed.values, feed.t = [gb], t + 0.2
            watch.fall_goes_on()
    assert fell == [4.0, 9.0]
    assert watch._since_fall_snapshot[0] == (4.0, 56.0)
    # Once the pass gives up (rearm), the next signal measures from itself.
    watch.rearm()
    feed.values, feed.t = [35.0], 10.0
    watch.step()
    assert fell[-1] == 10.0
    assert watch._since_fall_snapshot == ((10.0, 35.0),)


def test_a_cancelled_pass_never_holds_the_readings_for_good() -> None:
    watch, feed, _fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0])
    feed.values, feed.t = [55.0], 5.2
    assert not watch.fall_goes_on()
    # No further confirm and no rearm: the pass was cancelled. The first signal at
    # least 5 s after that confirm starts the readings afresh.
    falls = [(float(t), 55.0 - 5.0 * (t - 5)) for t in range(6, 15)]
    for t, gb in falls:
        feed.values, feed.t = [gb], t
        watch.step()
    assert watch._since_fall_snapshot[0][0] > 10.0


def test_a_slow_pass_keeps_what_it_measures_from() -> None:
    # The first confirm comes 15 s after the signal (a thrashing host): the signals
    # in between do not move the readings it measures from.
    values = [60.0, 60.0, 72.0, 64.0, 56.0] + [56.0 - 2.5 * i for i in range(1, 16)]
    watch, feed, fell = _watch_over(values)
    assert fell == [4.0, 12.0, 17.0]  # 17 s: past the 10 s a fast pass needs
    assert watch._since_fall_snapshot[0] == (4.0, 56.0)


def test_the_confirm_gives_up_when_free_memory_rose_or_is_under_critical() -> None:
    # Rose above the lowest reading since the signal: a retry could only measure a
    # new fall from a reading it already left behind, so the pass gives up now.
    watch, feed, _fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0])
    feed.values, feed.t = [70.0], 6.0
    assert watch.fall_goes_on() is None
    # A paused runaway's jitter, 30 MB over the base, is no rise: it keeps its retries.
    watch, feed, _fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0])
    feed.values, feed.t = [55.03], 6.0
    assert watch.fall_goes_on() is False
    # Flat at the critical line: the guard's critical trigger acts, not this pass.
    watch, feed, _fell = _watch_over([30.0, 28.0, 26.0, 20.0, 14.0, 8.0, 6.0])
    feed.values, feed.t = [6.0], 7.0
    assert watch.fall_goes_on() is None


def test_the_confirm_stops_nothing_once_the_guard_is_off() -> None:
    watch, feed, _fell = _watch_over([90.0, 90.0, 103.0, 95.0, 87.0])
    watch.thresholds = (0.0, 0.0)  # resource_critical_gb = 0 arrived mid-pass
    feed.values, feed.t = [79.0], 5.0
    assert watch.fall_goes_on() is None
    assert feed.values == [79.0]  # nothing read


def test_the_confirm_goes_on_when_it_shows_nothing() -> None:
    # No reading old enough, a failed fresh read, an unread gap or the guard's off
    # switch: the guard acts as it would without the check.
    feed = _Feed([40.0, 40.0, None, None, 40.0])
    watch = MemoryFallWatch(lambda *_a: None, read_free_gb=feed.read, clock=feed.clock)
    watch.thresholds = (18.45, 6.15)
    assert watch.fall_goes_on()  # no readings at all; reads 40
    feed.t = 0.0
    watch.step()  # 40 at t=0
    assert watch.fall_goes_on()  # fresh read None
    feed.t = 1.0
    watch.step()  # None: the gap clears the window
    feed.t = 2.0
    assert watch.fall_goes_on()  # nothing left to measure from; reads 40
    assert mfw.fall_goes_on((0.0, 40.0), (1.0, 39.0), 0.0)
    assert mfw.fall_goes_on((1.0, 40.0), (1.0, 20.0), 6.15)


def test_a_retry_that_cannot_read_after_a_slowdown_stops_nothing() -> None:
    # The first confirm reads a slowdown; every retry after it fails to read, or
    # reads with the watch's readings cleared by a failed reading: only a read that
    # measures may stop the tree, so the pass ends with nothing stopped.
    watch, feed, _fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0])
    feed.values, feed.t = [55.0], 5.2
    assert watch.fall_goes_on() is False
    feed.values, feed.t = [None, None], 6.2
    assert watch.fall_goes_on() is False
    watch.step()  # a failed reading clears the readings the confirm measures from
    feed.values, feed.t = [54.0], 7.2
    assert watch.fall_goes_on() is False
    # The next accepted signal's first confirm acts as without the check again,
    # whether the pass re-armed the watch or was cancelled before it could.
    watch.rearm()
    feed.values, feed.t = [None], 8.0
    assert watch.fall_goes_on() is True
    watch, feed, _fell = _watch_over([60.0, 60.0, 72.0, 64.0, 56.0, 55.0])
    feed.values, feed.t = [55.0], 5.2
    assert watch.fall_goes_on() is False  # then cancelled: no rearm
    falls = [(float(t), 55.0 - 5.0 * (t - 5)) for t in range(12, 16)]
    for t, gb in falls:
        feed.values, feed.t = [gb], t
        watch.step()
    assert _fell[-1] >= 12.0
    feed.values, feed.t = [None], 15.2
    assert watch.fall_goes_on() is True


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
