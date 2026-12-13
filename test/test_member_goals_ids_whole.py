"""Goal ids, key result ids and check-in times are judged whole.

``_GOAL_ID_RE``, ``_KR_ID_RE`` and ``_TIME_RE`` end in ``$``, which also matches
just before a final newline, so every check of one uses ``fullmatch``, as the
key-result set check in the same module already did.
"""

from __future__ import annotations

import pytest

from kiro_crew import member_goals

NEWLINE = chr(10)


def test_a_goal_id_with_a_trailing_newline_is_not_a_goal_id() -> None:
    assert member_goals.is_goal_id("g0123abcd")
    assert not member_goals.is_goal_id("g0123abcd" + NEWLINE)


def test_a_check_in_time_with_a_trailing_newline_is_not_a_check_in_time() -> None:
    assert member_goals.is_check_in_time("09:30")
    assert not member_goals.is_check_in_time("09:30" + NEWLINE)


def test_a_schedule_change_with_a_trailing_newline_in_its_time_is_refused() -> None:
    member_goals._validate_schedules({"time": "09:30"})
    with pytest.raises(member_goals.GoalError):
        member_goals._validate_schedules({"time": "09:30" + NEWLINE})


def test_a_key_result_reading_for_an_id_with_a_trailing_newline_is_refused() -> None:
    with pytest.raises(member_goals.GoalError) as caught:
        member_goals.record_key_result("crew", "member", "k0123abcd" + NEWLINE, 1)
    assert caught.value.code == "invalid_id"
