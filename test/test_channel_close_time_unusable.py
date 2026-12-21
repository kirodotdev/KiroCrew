"""A channel conversation's close instant ignores a ``closed_at`` that is not a real time."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.channel_slots import _close_stands, _close_time


@pytest.mark.parametrize("raw", [float("nan"), float("-inf"), True, 10**400])
def test_an_unusable_closed_at_falls_back_to_the_file_mtime(raw):
    assert _close_time({"closed_at": raw}, 50.0) == 50.0
    session = {"key": "slack:1.2", "modified": 100.0}
    assert not _close_stands(session, {"closed": True, "closed_at": raw}, {"slack:1.2": 50.0})
    assert _close_stands(session, {"closed": True, "closed_at": raw}, {"slack:1.2": 150.0})
