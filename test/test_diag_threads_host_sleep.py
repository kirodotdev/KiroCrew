"""The probe's stall watch must not read a host sleep as a loop stall.

``time.monotonic()`` counts a host sleep on Windows (``platform_compat.awake_now``
says so and exists for this), while the loop watchdog and the gateway heartbeat
both measure silence on ``platform_compat.awake_now``. The fake clock below is a
Windows host: a sleep advances ``time.monotonic()`` and leaves the awake clock
where it was. The probe is driven through its real ``start``, ``beat`` and ``_run``
with the recorder hook replaced by a list, and the tests count the ``loop_stall``
events it emits. Each ``_run`` is one probe tick whose sleep returns at once, so
the tests count the same on every platform.
"""

from __future__ import annotations

import time as real_time
import types
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.diag import threads as dt


class _HostClock:
    """``monotonic`` counts suspend (as on Windows); ``awake`` does not."""

    def __init__(self) -> None:
        self.awake = 1000.0
        self.suspended = 0.0

    def monotonic(self) -> float:
        return self.awake + self.suspended

    def awake_now(self) -> float:
        return self.awake


@pytest.fixture()
def host(monkeypatch: pytest.MonkeyPatch):
    clock = _HostClock()
    probe = dt._Probe()
    events: list[tuple[str, dict[str, Any]]] = []

    def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    probe._emit_event = emit
    probe._stall_after = dt.DEFAULT_STALL_AFTER

    def one_tick(_seconds: float) -> None:
        # The tick's own sleep is where the host slept; then the loop sees the
        # stop flag and returns.
        probe._stop.set()

    # The module's own bindings, each delegating every other name to the real
    # module: a patch of ``time`` or ``platform_compat`` itself would reach every
    # thread of the worker (testing-conventions.md, "Never rebind a stdlib clock").
    fake_time = types.SimpleNamespace(
        **{**vars(real_time), "monotonic": clock.monotonic, "sleep": one_tick}
    )
    fake_compat = types.SimpleNamespace(**{**vars(platform_compat), "awake_now": clock.awake_now})
    monkeypatch.setattr(dt, "time", fake_time)
    monkeypatch.setattr(dt, "platform_compat", fake_compat)

    def tick() -> None:
        probe._stop.clear()
        probe._run()

    yield types.SimpleNamespace(clock=clock, probe=probe, events=events, emit=emit, tick=tick)
    probe.stop()


def _stalls(events: list[tuple[str, dict[str, Any]]]) -> list[float]:
    return [payload["drift_ms"] for kind, payload in events if kind == "loop_stall"]


def test_a_host_sleep_is_not_reported_as_a_loop_stall(host) -> None:
    host.probe.beat()  # the loop beat just before the lid closed
    host.clock.suspended += 2 * 3600.0  # two hours asleep; no awake time passed
    host.tick()
    assert _stalls(host.events) == [], host.events


def test_a_real_wedge_is_still_reported_once(host) -> None:
    """The control: awake time without a beat is a stall, captured once."""
    host.probe.beat()
    host.clock.awake += 3.0
    host.tick()
    host.clock.awake += 0.02
    host.tick()
    assert _stalls(host.events) == [3000.0], host.events


def test_a_stall_across_a_sleep_counts_only_the_awake_silence(host) -> None:
    host.probe.beat()
    host.clock.awake += 0.6  # the loop goes quiet
    host.clock.suspended += 3600.0  # the lid closes mid-stall
    host.clock.awake += 0.6  # still no beat after the wake
    host.tick()
    assert _stalls(host.events) == [1200.0], host.events


def test_start_seeds_the_heartbeat_on_the_awake_clock(host) -> None:
    # The host slept before the probe started: a seed read on ``monotonic`` would
    # sit an hour ahead of every later check and hide a stall right after start.
    host.clock.suspended += 3600.0
    host.probe.start(emit_event=host.emit)
    host.probe.stop()  # its thread ran one tick; the stop also drops the hook
    host.probe._emit_event = host.emit
    host.clock.awake += 3.0
    host.tick()
    assert _stalls(host.events) == [3000.0], host.events
