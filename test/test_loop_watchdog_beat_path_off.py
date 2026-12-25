"""With the runtime fabric off, the watchdog's beat runs main's steps and no more.

``beat()`` re-arms the kernel alarm through ``_rearm_alarm`` with no
``unless_beat_since``, under ``_alarm_lock``. Only the fabric's deferral passes one,
so the beat path must never read the switch (a read there widened the window in which
a stopped child had no alarm armed: ``test_loop_stall_host_memory_hold`` ``[False]``).
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.dashboard import loop_watchdog
from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog


@pytest.fixture
def switch_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    reads: list[int] = []
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(loop_watchdog, "runtime_fabric_on", lambda *_a: reads.append(1) or False)
    return reads


def _armed() -> tuple[LoopStallWatchdog, list[float]]:
    arms: list[float] = []
    wd = LoopStallWatchdog(
        stall_after=30.0,
        exit_after=25.0,
        poll_interval=5.0,
        dump=lambda: None,
        arm_later=arms.append,
        cancel_later=lambda: None,
        log=logging.getLogger("test.loop_watchdog_beat_path"),
    )
    wd._later_active = True
    return wd, arms


def test_off_a_beat_never_reads_the_switch(switch_reads: list[int]) -> None:
    wd, arms = _armed()
    wd.beat()
    assert arms, "the beat re-armed the alarm"
    assert switch_reads == []


def test_off_the_plain_rearm_never_reads_the_switch(switch_reads: list[int]) -> None:
    wd, arms = _armed()
    assert wd._rearm_alarm(10.0) is True
    assert arms == [10.0]
    assert switch_reads == []
