"""What the chat's live run clock reads off the gateway.

``run_started_ts`` on a slot's projection: the epoch second the running run was
stamped, so the chat counts a live clock up from it, and null between runs.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import run_clock, slot_projection
from kiro_crew.dashboard.state import _ChatSlot


class _Clocks:
    """``run_clock``'s ``time``: a run clock and a wall clock the test moves apart."""

    def __init__(self) -> None:
        self.mono = 42.25
        self.wall = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall


@pytest.fixture
def clocks(monkeypatch: pytest.MonkeyPatch) -> _Clocks:
    fake = _Clocks()
    monkeypatch.setattr(run_clock, "time", fake)
    return fake


class TestRunStartedTs:
    def test_a_run_stamp_projects_as_the_wall_second_read_with_it(self, clocks: _Clocks) -> None:
        slot = _ChatSlot("stamp-clock")
        slot.task = SimpleNamespace()  # type: ignore[assignment]
        assert slot_projection._run_started_ts(slot) == 1_700_000_000.0

    def test_a_sleep_between_the_clocks_does_not_shift_the_projected_start(
        self, clocks: _Clocks
    ) -> None:
        slot = _ChatSlot("sleep-clock")
        slot.task = SimpleNamespace()  # type: ignore[assignment]
        # The machine slept an hour: the wall clock moved, the run clock did not.
        clocks.wall += 3_600.0
        clocks.mono += 5.0
        assert slot_projection._run_started_ts(slot) == 1_700_000_000.0

    def test_no_stamp_projects_as_null(self) -> None:
        assert slot_projection._run_started_ts(SimpleNamespace(_run_started_at=None)) is None
        assert slot_projection._run_started_ts(SimpleNamespace()) is None
        assert slot_projection._run_started_ts(SimpleNamespace(_run_started_at=1.0)) is None

    def test_an_idle_slot_projects_no_run_start(self) -> None:
        slot = _ChatSlot("idle-clock")
        slot._run_started_at = run_clock.now()
        assert slot.to_dict()["run_started_ts"] is None
