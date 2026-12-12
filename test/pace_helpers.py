"""An instant start pace for tests that run ``work_dispatch_batch.start_items`` for real.

Each automated start waits ``cpu_lane.THREAD_HOLD_MAX_SECS`` in
``cpu_lane.pace_background_start``. These tests replace that wait's ``_sleep`` seam,
so the wait is recorded instead of slept; the start lane and the order of starts
stay real.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import cpu_lane


def instant_pace(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record each pace wait instead of sleeping it; return the recorded waits.

    An autouse fixture passes ``_floor_monkeypatch``, so a test's own
    ``monkeypatch.undo()`` does not bring the real sleep back.
    """
    waits: list[float] = []

    async def sleep(secs: float) -> None:
        waits.append(secs)
        await asyncio.sleep(0)  # still one yield to the loop, as the real wait is

    monkeypatch.setattr(cpu_lane, "_sleep", sleep)
    return waits
