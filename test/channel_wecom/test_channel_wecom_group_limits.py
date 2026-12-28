"""The caps on WeCom group messages: 6 a minute and 50 a day per sender, 300 a day in all."""

from __future__ import annotations

from pathlib import Path

from kirocrew_channel_wecom import limits as group_limits
from kirocrew_channel_wecom.limits import GroupLimits


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_a_sender_gets_six_a_minute_then_more_after_the_minute(tmp_path: Path) -> None:
    clock = _Clock()
    limits = GroupLimits(tmp_path / "l.json", clock)
    assert [limits.take("alice") for _ in range(6)] == [None] * 6
    assert limits.take("alice") == group_limits.SENDER_MINUTE
    assert limits.take("bob") is None
    clock.now += group_limits.MINUTE_SECS + 1
    assert limits.take("alice") is None


def test_a_sender_gets_fifty_a_day(tmp_path: Path) -> None:
    clock = _Clock()
    limits = GroupLimits(tmp_path / "l.json", clock)
    for _ in range(group_limits.PER_DAY):
        assert limits.take("alice") is None
        clock.now += group_limits.MINUTE_SECS
    assert limits.take("alice") == group_limits.SENDER_DAY
    clock.now += group_limits.DAY_SECS
    assert limits.take("alice") is None


def test_everyone_together_gets_three_hundred_a_day(tmp_path: Path) -> None:
    clock = _Clock()
    limits = GroupLimits(tmp_path / "l.json", clock)
    for n in range(group_limits.TOTAL_PER_DAY):
        assert limits.take(f"s{n}") is None
    assert limits.take("new") == group_limits.TOTAL_DAY


def test_the_counts_outlive_a_restart_and_a_bad_file_starts_empty(tmp_path: Path) -> None:
    clock = _Clock()
    path = tmp_path / "l.json"
    first = GroupLimits(path, clock)
    for _ in range(group_limits.PER_MINUTE):
        first.take("alice")
    assert GroupLimits(path, clock).take("alice") == group_limits.SENDER_MINUTE
    path.write_text("{not json", encoding="utf-8")
    assert GroupLimits(path, clock).take("alice") is None
