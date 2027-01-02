"""The notifier's side of the free-memory watch and of kernel OOM kills.

rfc-host-memory-guard.md §4.1 point 4 and §4.4: a ``fall`` signal from the watch
samples now, inside the 30 s gate, and hands the guard the ``fall`` trigger with the
rate, once; a critical reading wins over it; a ``sample`` signal only samples now;
the watch starts only when the gateway asks for it and the guard is wired; kernel
OOM kills read on the probe thread reach ``kernel_oom`` on the loop, kept across a
sample until wired. Every reading is injected.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.kernel_oom_log import OomKill
from kiro_crew.notifications import resource_pressure
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.notifications.memory_fall_watch import SIGNAL_FALL, SIGNAL_SAMPLE
from kiro_crew.notifications.resource_pressure import ResourcePressureNotifier
from kiro_crew.resource_status import POSTURE_AMPLE, POSTURE_CRITICAL, ResourceStatus


@pytest.fixture(autouse=True)
def _no_slice_io(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(resource_pressure, "check_agents_slice_pressure", lambda: None)
    _floor_monkeypatch.setattr(resource_pressure, "reclaim_agents_slice_page_cache", lambda: None)


def _status(posture: str = POSTURE_AMPLE, gb: float = 40.0) -> ResourceStatus:
    return ResourceStatus(
        available_gb=gb,
        cpu_count=8,
        load_per_cpu=0.5,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=2.0,
    )


class _OomLog:
    def __init__(self) -> None:
        self.batches: list[tuple[list[OomKill], int]] = []

    def read_new(self) -> tuple[list[OomKill], int]:
        return self.batches.pop(0) if self.batches else ([], 0)


def _notifier(
    statuses: list[ResourceStatus], clock: list[float], **kw: Any
) -> tuple[ResourcePressureNotifier, list[tuple[str, float | None]]]:
    calls: list[tuple[str, float | None]] = []
    notifier = ResourcePressureNotifier(
        NotificationBus(sink=lambda note: None),
        probe_fn=lambda: statuses.pop(0),
        clock=lambda: clock[0],
        disk_fn=lambda: (POSTURE_AMPLE, "", None),
        psi_fn=lambda: None,
        view_stall_fn=lambda: None,
        **kw,
    )
    notifier.memory_guard = lambda status, psi, trigger: calls.append((trigger, psi))
    return notifier, calls


def test_a_fall_signal_samples_now_and_hands_the_guard_the_rate_once() -> None:
    clock = [0.0]
    notifier, calls = _notifier([_status(), _status(), _status()], clock)

    async def scenario() -> None:
        await notifier.maybe_sample()  # t=0: ample, next sample due at 30
        clock[0] = 3.0
        notifier.on_fall_signal(SIGNAL_FALL, 4.5)
        await notifier._fall_sample  # type: ignore[misc]
        clock[0] = 40.0
        await notifier.maybe_sample()  # the rate was consumed

    asyncio.run(scenario())
    assert calls == [("fall", 4.5)]


def test_fall_continues_reads_the_watch_and_is_true_without_one() -> None:
    notifier, _calls = _notifier([], [0.0])
    assert notifier.fall_continues() is True
    rearmed: list[bool] = []
    goes_on = [True]
    watch = SimpleNamespace(fall_goes_on=lambda: goes_on[0], rearm=lambda: rearmed.append(True))
    notifier._fall_watch = watch  # type: ignore[assignment]
    assert notifier.fall_continues() is True
    assert rearmed == []
    # The fresh read shows the fall slowed: on a retry the watch keeps its window;
    # on the pass's last read it is re-armed, so a fall that resumes signals at its
    # next reading.
    goes_on[0] = False
    assert notifier.fall_continues(False) is False
    assert rearmed == []
    assert notifier.fall_continues() is False
    assert rearmed == [True]
    # Given up (the guard off, free memory rose, or under critical): re-armed on
    # any read, the last or not.
    goes_on[0] = None  # type: ignore[call-overload]
    assert notifier.fall_continues(False) is None
    assert rearmed == [True, True]


def test_critical_wins_over_a_fall() -> None:
    clock = [0.0]
    notifier, calls = _notifier([_status(), _status(POSTURE_CRITICAL, 1.5)], clock)

    async def scenario() -> None:
        await notifier.maybe_sample()
        clock[0] = 2.0
        notifier.on_fall_signal(SIGNAL_FALL, 6.0)
        await notifier._fall_sample  # type: ignore[misc]

    asyncio.run(scenario())
    assert calls == [("critical", None)]


def test_a_sample_signal_samples_now_without_a_trigger() -> None:
    clock = [0.0]
    statuses = [_status(), _status()]
    notifier, calls = _notifier(statuses, clock)

    async def scenario() -> None:
        await notifier.maybe_sample()
        clock[0] = 1.0
        notifier.on_fall_signal(SIGNAL_SAMPLE, 0.0)
        await notifier._fall_sample  # type: ignore[misc]

    asyncio.run(scenario())
    assert statuses == []  # both probes ran: the second inside the 30 s gate
    assert calls == []


def test_the_watch_starts_only_when_asked_and_wired(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []

    class _Watch:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            self.thresholds = (0.0, 0.0)

        def start(self) -> None:
            started.append(self)

    monkeypatch.setattr(resource_pressure, "MemoryFallWatch", _Watch)
    monkeypatch.setattr(resource_pressure.platform_compat, "IS_LINUX", True)
    clock = [0.0]
    off, _ = _notifier([_status()], clock)
    on, _ = _notifier([_status()], clock, fall_watch=True)

    async def scenario() -> None:
        await off.maybe_sample()
        await on.maybe_sample()

    asyncio.run(scenario())
    assert len(started) == 1
    assert started[0].thresholds == (4.0, 2.0)  # type: ignore[attr-defined]


def test_kernel_oom_kills_reach_the_sink_on_the_loop() -> None:
    clock = [0.0]
    log = _OomLog()
    kill = OomKill(15550, "kas-rs", 148433)
    log.batches = [([], 0), ([kill], 2)]
    notifier, _ = _notifier([_status(), _status()], clock, oom_log_factory=lambda: log)
    got: list[tuple[list[OomKill], int]] = []
    notifier.kernel_oom = lambda kills, unnamed: got.append((kills, unnamed))

    async def scenario() -> None:
        await notifier.maybe_sample()
        clock[0] = 30.0
        await notifier.maybe_sample()

    asyncio.run(scenario())
    assert got == [([kill], 2)]


def test_kills_past_the_bound_are_counted_and_logged(caplog: Any) -> None:
    clock = [0.0]
    log = _OomLog()
    kills = [
        OomKill(pid, "kas-rs", 1) for pid in range(resource_pressure.MAX_PENDING_OOM_REPORTS + 1)
    ]
    log.batches = [(kills, 0)]
    notifier, _ = _notifier([_status(), _status()], clock, oom_log_factory=lambda: log)
    got: list[tuple[list[OomKill], int]] = []
    notifier.kernel_oom = lambda k, unnamed: got.append((k, unnamed))
    caplog.set_level("WARNING", logger=resource_pressure.__name__)

    async def scenario() -> None:
        await notifier.maybe_sample()
        clock[0] = 30.0
        await notifier.maybe_sample()

    asyncio.run(scenario())
    assert [len(k) for k, _u in got] == [resource_pressure.MAX_PENDING_OOM_REPORTS]
    assert any("1 earlier kill(s) were not kept" in r.getMessage() for r in caplog.records)


def test_no_kernel_log_is_opened_until_the_sink_is_wired() -> None:
    clock = [0.0]
    opened: list[int] = []

    def factory() -> _OomLog:
        opened.append(1)
        return _OomLog()

    notifier, _ = _notifier([_status()], clock, oom_log_factory=factory)
    asyncio.run(notifier.maybe_sample())
    assert opened == []
