"""``assert_elapsed_at_least`` takes two clock ticks of loss and no more."""

from __future__ import annotations

import pytest
from clock_tick_helpers import (
    CLOCK_SLACK,
    WINDOWS_TICK,
    assert_elapsed_at_least,
    clock_slack,
)


def test_windows_slack_covers_the_main_run_reading() -> None:
    # Two stamps on a 1/64 s clock around a 0.3 s window can read 17614.25 and
    # 17614.546: the span comes out 4 ms short with the window honoured.
    slack = clock_slack("win32")
    assert slack >= 2 * WINDOWS_TICK
    assert 0.3 - slack <= 17614.546 - 17614.25


def test_a_span_within_the_slack_passes() -> None:
    assert_elapsed_at_least(0.3 - CLOCK_SLACK, 0.3)


def test_a_span_short_by_more_than_the_slack_fails() -> None:
    with pytest.raises(AssertionError, match="short of 0.3000s"):
        assert_elapsed_at_least(0.3 - CLOCK_SLACK - 0.01, 0.3)
