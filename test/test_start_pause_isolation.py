"""A test that pauses new starts (``start_pause``) leaves no pause for the next test.

``test_loop_watchdog`` drives the watchdog's paging path, which pauses new session
starts for 30 s; without a per-test reset the next test on that worker to claim a
session waited that long. The two tests below run in file order on one worker.
"""

from __future__ import annotations

import pytest

from kiro_crew import start_pause

#: The pause is the runtime fabric's (``conftest_limits_on``).
pytestmark = [
    pytest.mark.xdist_group("start_pause_isolation"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]


def test_a_test_that_pages_and_never_resets():
    start_pause.note_paging()
    assert start_pause.paused()


def test_the_next_test_starts_with_no_pause():
    assert not start_pause.paused()
