"""The fall watch and the guard's fall pass on one clock, as the host would run them.

rfc-host-memory-guard.md §4.1 point 4 and §4.2 "On ``fall``": free memory follows
a shape, one tree under a chat's runtime holds what the host lost, the watch reads
free memory once a second and the guard's pass scans, re-measures 1 s and scans
again. Each scan takes host time, fast or slow, and the watch keeps reading while
the pass runs. A build that takes tens of GB and levels off is not stopped; a tree
that keeps growing is, before free memory reaches critical. Nothing reads the host:
the clock, the readings and the process table are all the test's own.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_session_memory_guard import GATEWAY, FakeHost, FakeManager, _runtime, _shell_tree

from kiro_crew import session_memory_guard, session_memory_guard_hold
from kiro_crew.notifications.memory_fall_watch import SIGNAL_FALL, MemoryFallWatch
from kiro_crew.notifications.resource_pressure import ResourcePressureNotifier
from kiro_crew.resource_status import POSTURE_AMPLE, ResourceStatus
from kiro_crew.session_memory_guard import Candidate, ProcessView

#: A 123 GB host's shipped lines: 15 % and 5 % of total.
TIGHT_GB, CRITICAL_GB = 18.45, 6.15
#: Host seconds one scan of the process table takes.
FAST_SCAN, SLOW_SCAN = 0.25, 2.0
#: The grower: a build's compiler under chat-b's shell tree.
ROOT, GROWER = 210, 211


def _shape(start: float, steps: list[tuple[float, float]]):
    """Free GB at host time *t*: each step is (seconds, GB/s fall), then flat."""

    def free(t: float) -> float:
        gb, at = start, 0.0
        for secs, rate in steps:
            span = min(max(t - at, 0.0), secs)
            gb -= span * rate
            at += secs
        return gb

    return free


class _Replay:
    """One host clock shared by the watch, the process table and the guard's pass."""

    def __init__(self, free, scan_secs: float, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.shape = free
        self.frozen_at: float | None = None  # the host time the tree was stopped
        self.scan_secs = scan_secs
        self.scans = 0
        self.stops: list[float] = []
        self.lowest = free(0.0)
        self.signals: list[float] = []
        self.watch = MemoryFallWatch(
            lambda kind, _rate: self.signals.append(self.now) if kind == SIGNAL_FALL else None,
            read_free_gb=self.free,
            clock=lambda: self.now,
        )
        self.watch.thresholds = (TIGHT_GB, CRITICAL_GB)
        self.host = FakeHost()
        _runtime(self.host, 200)
        _shell_tree(self.host, 200, ROOT, 600.0)
        self.manager = FakeManager({"chat-b": 200})
        self.confirms = 0
        self.passes = 0
        self.manager._memory_guard.fall_continues = self.confirm
        monkeypatch.setattr(session_memory_guard, "host_view", self.view)
        # The pass's 1 s re-measure is host time here: the second scan adds it.
        monkeypatch.setattr(session_memory_guard, "GROWTH_REMEASURE_SECS", 0.0)
        # And so is the 1 s between the confirm's retries: each retry adds it.
        monkeypatch.setattr(session_memory_guard, "FALL_CONFIRM_SECS", 0.0)
        monkeypatch.setattr(
            session_memory_guard_hold, "os", SimpleNamespace(getpid=lambda: GATEWAY)
        )
        monkeypatch.setattr(session_memory_guard, "can_stop_trees", lambda: True)
        monkeypatch.setattr(session_memory_guard, "stop", self.stop)

    def confirm(self, last: bool) -> bool:
        if self.confirms:
            self.advance(1.0)
        self.confirms += 1
        return ResourcePressureNotifier.fall_continues(
            SimpleNamespace(_fall_watch=self.watch), last  # type: ignore[arg-type]
        )

    def free(self) -> float:
        t = self.now if self.frozen_at is None else self.frozen_at
        return self.shape(t)

    def advance(self, secs: float) -> None:
        """Move host time on, with the watch reading at each whole second it passes."""
        end = self.now + secs
        while int(self.now) + 1 <= end:
            self.now = float(int(self.now) + 1)
            self.read()
        self.now = end

    def read(self) -> None:
        self.watch.step()
        self.lowest = min(self.lowest, self.free())

    def view(self) -> ProcessView:
        self.scans += 1
        self.advance(self.scan_secs + (1.0 if self.scans % 2 == 0 else 0.0))
        taken_mb = (self.shape(0.0) - self.free()) * 1024.0
        base = self.host.view()
        return ProcessView(
            children=base.children,
            cmdline=base.cmdline,
            rss_mb=lambda pid: base.rss_mb(pid) + (taken_mb if pid == GROWER else 0.0),
            start_id=base.start_id,
            leftovers=base.leftovers,
            parent_of=base.parent_of,
            verifies_parents=True,
            is_shell_tool=base.is_shell_tool,
        )

    def stop(self, candidate: Candidate, _protected: frozenset[int]) -> tuple[int, str]:
        self.stops.append(self.now)
        self.frozen_at = self.now  # the tree obeys SIGTERM: it takes nothing more
        return candidate.procs, "TERM"

    def run(self, secs: int) -> None:
        status = ResourceStatus(
            available_gb=self.free(),
            cpu_count=8,
            load_per_cpu=0.5,
            posture=POSTURE_AMPLE,
            pressure_gb=TIGHT_GB,
            critical_gb=CRITICAL_GB,
        )
        while self.now < secs:
            self.advance(1.0)
            if self.signals and not self.stops:
                self.signals.clear()
                self.confirms = 0
                self.passes += 1
                asyncio.run(
                    session_memory_guard.pressure_reclaim(self.manager, status, 3.0, "fall")
                )
                self.signals.clear()  # a signal during the pass is dropped: single-flight


@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_a_build_that_takes_tens_of_gb_and_levels_off_is_not_stopped(
    scan_secs: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reported stop: 110 GB free, a parallel build at 3.36 GB/s down to about
    # 64 GB, then flat.
    replay = _Replay(_shape(110.0, [(2.0, 0.0), (13.66, 3.36)]), scan_secs, monkeypatch)
    replay.run(45)
    assert replay.stops == []
    assert replay.lowest == pytest.approx(64.1, abs=0.01)


@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_a_build_that_levels_off_while_the_pass_runs_is_not_stopped(
    scan_secs: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 3.36 GB/s to about 46 GB, then flat: the watch signals on the last seconds of
    # the fall, and the pass finds it levelled off by its second scan.
    replay = _Replay(_shape(110.0, [(2.0, 0.0), (19.0, 3.36)]), scan_secs, monkeypatch)
    replay.run(45)
    assert replay.scans >= 2  # the pass ran
    assert replay.stops == []


@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_a_tree_that_keeps_growing_is_stopped_before_critical(
    scan_secs: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    replay = _Replay(_shape(110.0, [(3.0, 0.0), (40.0, 5.0)]), scan_secs, monkeypatch)
    replay.run(45)
    assert len(replay.stops) == 1
    assert replay.lowest > CRITICAL_GB


@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_compiler_batches_turning_over_with_55_gb_free_are_not_stopped(
    scan_secs: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read from 1 s: 60, 60, 72, 64, 56, 55, then flat. The watch signals at 56 GB,
    # and the pass's fresh read finds the newest second 49 s from critical.
    batches = _shape(60.0, [(2.0, 0.0), (1.0, -12.0), (2.0, 8.0), (1.0, 1.0)])
    replay = _Replay(batches, scan_secs, monkeypatch)
    replay.run(30)
    assert replay.scans >= 2  # the pass ran
    assert replay.stops == []


@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_a_runaway_after_a_batch_exit_is_stopped_before_critical(
    scan_secs: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read from 1 s: 90, 90, 103, then 8 GB/s. The same shape as the batches above
    # until the next second.
    runaway = _shape(90.0, [(2.0, 0.0), (1.0, -13.0), (20.0, 8.0)])
    replay = _Replay(runaway, scan_secs, monkeypatch)
    replay.run(30)
    assert len(replay.stops) == 1
    assert replay.lowest > CRITICAL_GB


@pytest.mark.parametrize("jitter_gb", [0.0, 0.05])
@pytest.mark.parametrize("pause_secs", [1.0, 2.0, 3.0])
@pytest.mark.parametrize("scan_secs", [FAST_SCAN, SLOW_SCAN])
def test_a_runaway_that_pauses_at_the_confirm_is_stopped_in_the_same_pass(
    scan_secs: float, pause_secs: float, jitter_gb: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 5 GB/s from 110 GB; the watch signals at 65 GB and the tree pauses right
    # then, for up to 3 s. The pass's retries read on, once a second, and stop it
    # as soon as it falls again, instead of waiting a whole new signal and pass.
    # Free memory jitters by up to 50 MB a reading, as MemAvailable does in a pause;
    # with a fast scan and a 3 s pause a confirm reads above the base and must retry.
    fall = _shape(110.0, [(3.0, 0.0), (9.0, 5.0), (pause_secs, 0.0), (30.0, 5.0)])

    def shape(t: float) -> float:
        return fall(t) + (jitter_gb if int(t * 4) % 3 == 1 else -jitter_gb)

    replay = _Replay(shape, scan_secs, monkeypatch)
    replay.run(45)
    assert replay.passes == 1
    assert len(replay.stops) == 1
    # A second signal and pass would cost about 5 s more at 5 GB/s: 25 GB.
    assert replay.lowest >= 40.0


def test_a_second_turnover_while_the_pass_confirms_is_not_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Read from 1 s: 60, 60, 72, 64, 56, 55, then at once 67, 59, 51, 50. The second
    # batch's falling seconds read 8 GB/s alone, but measured from the lowest
    # reading since the signal (55 GB) free memory lost 5 GB in 4 s.
    turn = [(1.0, -12.0), (2.0, 8.0), (1.0, 1.0)]
    replay = _Replay(_shape(60.0, [(2.0, 0.0)] + turn + turn), SLOW_SCAN, monkeypatch)
    replay.run(30)
    assert replay.passes >= 1
    assert replay.stops == []
