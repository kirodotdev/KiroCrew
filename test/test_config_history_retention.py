"""Which versions of ``config.json`` stay: by age, by how long each was in effect, by number.

New and older versions are counted apart: at most 200 new ones and at most 37 older ones. The 20
newest versions count as new, however old.

| Age | In effect for | Up to 200 new ones | More than 200 new ones |
|---|---|---|---|
| under 24 hours | under 10 minutes | all stay | go, oldest first |
| under 24 hours | 10 minutes or longer | all stay | go after every short-lived one |
| 24 hours or more | any | the rule for older ones | the same rule: new ones change nothing |
| unknown: clock set back, old file time | any | stay, as new | bounded, as new |
| wrong: clock behind, then put right | any | stay with an earlier version there, else the 20 newest | bounded |

The rule for older ones, among the older ones only: the 10 newest, the 10 newest in effect for 10
minutes or longer, the longest-lived between each two of those, and the last of each of the 7
newest days. Past 200, the new ones that this rule would hold among the new ones stay too.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from test_config_history import _doc, _keep_at, _on_disk, _restore, _save

from kiro_crew.config import config_history

#: Early on a fixed day, so no burst below crosses midnight.
MORNING = datetime(2026, 1, 10, 6, tzinfo=timezone.utc)
SECOND, MINUTE, HOUR, DAY = (
    timedelta(seconds=1),
    timedelta(minutes=1),
    timedelta(hours=1),
    timedelta(days=1),
)


class _Owner:
    """Saves at a clock the test sets; each copy is written at that time."""

    def __init__(self) -> None:
        self.now = MORNING

    def save(self, note: object, *, lasts: timedelta, **keep) -> None:
        content = json.dumps({"note": note}).encode()
        config_history.keep(content, **keep)
        config_history.prune()
        version = config_history.digest({"note": note})
        [path] = [copy.path for copy in config_history.copies() if copy.digest == version]
        os.utime(path, (self.now.timestamp(), self.now.timestamp()))
        self.now += lasts

    def burst(self, count: int, name: str = "wrong", *, lasts: timedelta = SECOND) -> None:
        for n in range(count):
            self.save(f"{name} {n}", lasts=lasts)


@pytest.fixture
def owner(monkeypatch) -> _Owner:
    owner = _Owner()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return owner.now

    monkeypatch.setattr(config_history, "datetime", Clock)
    return owner


def _notes() -> list[object]:
    return [json.loads(copy.path.read_bytes())["note"] for copy in config_history.copies()]


# ── under 24 hours ──


def test_a_version_with_a_new_bot_survives_ten_quick_wrong_saves(owner) -> None:
    owner.save("settled", lasts=HOUR)
    owner.save("draft", lasts=5 * MINUTE)
    owner.save("good, with a new Bot", lasts=2 * MINUTE)
    owner.burst(12)
    assert {"settled", "draft", "good, with a new Bot"} <= set(_notes())


def test_a_wrong_version_that_lived_longer_does_not_push_out_the_good_one(owner) -> None:
    owner.save("settled", lasts=HOUR)
    owner.save("draft", lasts=5 * MINUTE)
    owner.save("good", lasts=2 * MINUTE)
    owner.save("wrong for longer", lasts=3 * MINUTE)
    owner.burst(12)
    assert {"settled", "draft", "good", "wrong for longer"} <= set(_notes())


def test_a_good_version_survives_199_saves_after_it(owner) -> None:
    owner.save("good", lasts=SECOND)
    owner.burst(199)
    assert len(_notes()) == 200
    assert _notes()[-1] == "good"


def test_every_settled_version_of_a_day_stays(owner) -> None:
    owner.burst(60, "settled", lasts=11 * MINUTE)
    assert len(_notes()) == 60


# ── more than 200 ──


def test_past_200_the_oldest_short_lived_version_goes_first(owner) -> None:
    owner.burst(20, "settled", lasts=11 * MINUTE)
    owner.save("draft", lasts=5 * MINUTE)
    owner.burst(179)
    assert len(_notes()) == 200
    owner.burst(3, "later")
    notes = _notes()
    assert len(notes) == 200
    assert notes[:3] == ["later 2", "later 1", "later 0"]
    assert "draft" in notes  # the longest-lived since the last settled one
    assert {f"settled {n}" for n in range(20)} <= set(notes)
    assert [n for n in range(179) if f"wrong {n}" not in notes] == [0, 1, 2]


def test_past_200_a_settled_version_goes_after_every_short_lived_one(owner) -> None:
    owner.burst(100, "settled", lasts=11 * MINUTE)
    owner.burst(300)
    notes = _notes()
    assert len(notes) == 200
    assert {f"settled {n}" for n in range(100)} <= set(notes)


def test_past_200_none_of_the_20_newest_goes(owner) -> None:
    owner.now += 60 * DAY
    owner.save("clock ahead", lasts=SECOND)
    owner.now -= 60 * DAY
    owner.burst(205, "settled", lasts=4 * HOUR)
    owner.save("draft", lasts=5 * MINUTE)
    owner.save("good", lasts=2 * MINUTE)
    owner.burst(17)
    notes = _notes()
    assert notes[17:20] == ["good", "draft", "settled 204"]
    assert len(notes) == 200


def test_500_saves_never_leave_more_than_200_files(owner) -> None:
    counts = set()
    for n in range(500):
        owner.save(n, lasts=SECOND)
        counts.add(len(_notes()))
    assert max(counts) == 200
    assert _notes()[0] == 499


# ── 24 hours or more ──


def test_a_day_later_the_rule_for_older_ones_applies(owner) -> None:
    owner.burst(20, "settled", lasts=11 * MINUTE)
    owner.save("draft", lasts=5 * MINUTE)
    owner.burst(30, "short")
    owner.now += 20 * HOUR
    owner.save("within the day", lasts=SECOND)
    assert len(_notes()) == 52
    owner.now += 5 * HOUR
    owner.save("a day later", lasts=SECOND)
    notes = _notes()
    # The 20 newest are these two and 18 short ones. Of the older ones: the ten newest, the ten
    # settled, the longest-lived between them.
    assert notes[:2] == ["a day later", "within the day"]
    assert [note for note in notes if str(note).startswith("short")] == [
        f"short {n}" for n in range(29, 1, -1)
    ]
    assert "draft" in notes
    assert [n for n in range(20) if f"settled {n}" in notes] == list(range(10, 20))


def _full_older_set(owner) -> set[object]:
    """Older versions in every place the rule has, made over a week; the clock ends a day later."""
    for day in range(6):
        owner.save(f"day {day}", lasts=DAY)
    for n in range(10):
        owner.save(f"between {n}", lasts=5 * MINUTE)
        owner.save(f"settled {n}", lasts=11 * MINUTE)
    owner.burst(10, "last")
    owner.now += 25 * HOUR
    owner.burst(20, "today")
    older = set(_notes()) - {f"today {n}" for n in range(20)}
    # "last 9" stayed in effect overnight, so it is also one of the ten settled ones.
    assert older == (
        {f"last {n}" for n in range(10)}
        | {f"settled {n}" for n in range(1, 10)}
        | {f"between {n}" for n in range(2, 10)}
        | {f"day {n}" for n in range(6)}
    )
    return older


def test_a_full_set_of_older_ones_takes_no_place_from_today(owner) -> None:
    older = _full_older_set(owner)
    owner.save("good", lasts=2 * MINUTE)
    owner.burst(179)
    today = {f"today {n}" for n in range(20)} | {f"wrong {n}" for n in range(179)}
    assert set(_notes()) == older | today | {"good"}
    owner.burst(2, "more")
    notes = _notes()
    assert "good" in notes
    assert len(notes) == 200 + len(older)


def test_a_full_day_takes_no_place_from_the_older_ones(owner) -> None:
    older = _full_older_set(owner)
    owner.burst(400)
    notes = _notes()
    assert older <= set(notes)
    assert len(notes) == 200 + len(older) <= 237


def test_a_day_of_200_that_turns_older_leaves_what_the_rule_holds(owner) -> None:
    owner.burst(12, "settled", lasts=11 * MINUTE)
    owner.save("draft", lasts=5 * MINUTE)
    owner.burst(187)
    assert len(_notes()) == 200
    owner.now += 25 * HOUR
    owner.save("next day", lasts=SECOND)
    # The 20 newest, then of the older ones the ten newest, the longest-lived and ten settled.
    assert _notes() == [
        "next day",
        *(f"wrong {n}" for n in range(186, 157, -1)),
        "draft",
        *(f"settled {n}" for n in range(11, 1, -1)),
    ]


def test_each_version_turns_older_on_its_own(owner) -> None:
    owner.burst(30, "hourly", lasts=HOUR)
    # Six are a day old or more: the ten newest of the older ones still hold them all.
    assert len(_notes()) == 30


def test_the_version_in_effect_stays_however_old(owner) -> None:
    owner.save("in effect", lasts=400 * DAY)
    owner.save("next", lasts=SECOND)
    assert _notes() == ["next", "in effect"]


# ── an age that cannot be told ──


def test_a_clock_set_back_deletes_nothing(owner) -> None:
    owner.now += 30 * DAY
    owner.save("good", lasts=2 * MINUTE)
    owner.save("draft", lasts=5 * MINUTE)
    owner.now -= 30 * DAY
    owner.burst(50)
    assert {"good", "draft"} <= set(_notes())
    assert len(_notes()) == 52


def test_an_old_file_time_does_not_make_a_version_old(owner) -> None:
    owner.save("before", lasts=MINUTE)
    old = (MORNING - 900 * DAY).timestamp()
    owner.save("copied in", lasts=MINUTE, since=old)
    owner.save("late", lasts=MINUTE, since=old, unless_held=True)
    owner.burst(50)
    assert {"before", "copied in", "late"} <= set(_notes())


@pytest.mark.parametrize("earlier", [True, False], ids=["with a history", "history empty"])
@pytest.mark.parametrize("behind", [26 * HOUR, 2 * DAY, 400 * DAY], ids=str)
def test_a_clock_that_was_behind_and_is_put_right_costs_no_version(owner, earlier, behind) -> None:
    if earlier:
        owner.save("before", lasts=HOUR)
    owner.now -= behind
    owner.save("draft", lasts=5 * MINUTE)
    owner.save("good", lasts=2 * MINUTE)
    # The 20 newest stay whatever the clock says; with an earlier version there, more do.
    owner.burst(100 if earlier else 17)
    owner.now += behind
    owner.save("clock right", lasts=SECOND)
    assert {"draft", "good"} <= set(_notes())
    assert len(_notes()) == (104 if earlier else 20)


def test_a_clock_that_was_ahead_and_is_put_right_keeps_what_was_saved_meanwhile(owner) -> None:
    owner.burst(5, "before", lasts=HOUR)
    owner.now += 2 * DAY
    owner.save("good", lasts=2 * MINUTE)
    owner.save("draft", lasts=5 * MINUTE)
    owner.burst(50, "ahead")
    owner.now -= 2 * DAY
    owner.save("clock right", lasts=SECOND)
    notes = _notes()
    assert notes == [
        "clock right",
        *(f"ahead {n}" for n in range(49, -1, -1)),
        "draft",
        "good",
        *(f"before {n}" for n in range(4, -1, -1)),
    ]


@pytest.mark.parametrize("jump", [-400 * DAY, -26 * HOUR, 26 * HOUR, 400 * DAY], ids=str)
def test_no_clock_makes_more_than_237_files(owner, jump) -> None:
    _full_older_set(owner)
    owner.burst(100)
    owner.now += jump
    owner.burst(250, "jumped")
    owner.now -= jump
    counts = set()
    for n in range(30):
        owner.save(f"right {n}", lasts=SECOND)
        counts.add(len(_notes()))
    assert max(counts) <= 237
    assert _notes()[:30] == [f"right {n}" for n in range(29, -1, -1)]


@pytest.mark.parametrize("file_age", [HOUR, 5 * DAY + HOUR, 200 * DAY], ids=str)
@pytest.mark.parametrize("days", [12, 60])
def test_a_late_copy_with_an_old_file_time_takes_one_place_like_any_other(
    owner, days, file_age
) -> None:
    owner.burst(days, "day", lasts=DAY)
    before = _notes()
    since = (owner.now - file_age).timestamp()
    owner.save("at start", lasts=MINUTE, since=since, unless_held=True)
    owner.save("next", lasts=SECOND)
    owner.now += 2 * DAY
    owner.save("later", lasts=SECOND)
    gone = [note for note in before if note not in _notes()]
    # Three more versions push out at most the three oldest, as three ordinary saves do.
    assert gone == before[len(before) - len(gone) :]
    assert len(gone) <= (3 if days == 60 else 0)


def test_a_restore_deletes_neither_what_it_puts_back_nor_what_it_replaces(owner) -> None:
    for note in range(60):
        _save(_doc(note=note))
        newest = config_history.copies()[0].path
        os.utime(newest, (owner.now.timestamp(), owner.now.timestamp()))
        owner.now += SECOND
    owner.now += 3 * DAY
    listed = config_history.copies()
    assert len(listed) == 60
    _restore(listed[-1].digest)
    assert _on_disk() == _doc(note=0)
    left = [copy.digest for copy in config_history.copies()]
    assert left[:2] == [listed[-1].digest, listed[0].digest]
    assert len(left) < 60
    _restore(listed[0].digest)
    assert _on_disk() == _doc(note=59)


@pytest.mark.parametrize("back", [timedelta(), 30 * DAY], ids=["old file times", "clock set back"])
def test_versions_of_unknown_age_are_bounded_too(owner, back) -> None:
    owner.now += back
    owner.burst(150, "first")
    owner.now -= back
    old = (MORNING - 900 * DAY).timestamp()
    for n in range(150):
        owner.save(f"then {n}", lasts=SECOND, since=old)
    assert len(_notes()) == 200
    assert _notes()[0] == "then 149"


# ── the rule for older ones ──


def test_a_run_of_wrong_saves_cannot_push_out_a_settled_version() -> None:
    start = datetime.now(timezone.utc) - timedelta(days=2)
    _keep_at(start, "good")
    for n in range(200):
        _keep_at(start + timedelta(hours=1, seconds=n), f"wrong {n}")
    assert "good" in _notes()
    assert len(_notes()) <= 57  # the 20 newest and 37 older ones


def test_a_long_burst_leaves_no_wrong_version_that_looks_settled() -> None:
    """Pruning leaves gaps between the copies; a gap is not how long the older one lasted."""
    start = datetime.now(timezone.utc) - timedelta(days=2)
    for n in range(8):
        _keep_at(start + timedelta(minutes=30 * n), f"good {n}")
    for n in range(300):
        _keep_at(start + timedelta(hours=4, seconds=20 * n), f"wrong {n}")
    assert {f"good {n}" for n in range(8)} <= set(_notes())
    assert len(_notes()) <= 57


def test_an_old_version_too_young_to_be_settled_outlasts_a_faster_burst() -> None:
    start = datetime.now(timezone.utc) - timedelta(days=3)
    _keep_at(start, "older")
    _keep_at(start + timedelta(hours=1), "good")
    for n in range(100):
        _keep_at(start + timedelta(hours=1, minutes=5, seconds=n), f"wrong {n}")
    for n in range(12):
        _keep_at(start + timedelta(hours=6, seconds=n), f"later {n}")
    assert {"older", "good"} <= set(_notes())


def test_the_older_copies_are_bounded_and_span_days(owner) -> None:
    owner.burst(12 * 12, "older", lasts=2 * HOUR)
    owner.now += 2 * DAY
    owner.save("now", lasts=SECOND)
    older = config_history.copies()[20:]
    assert 10 <= len(older) <= 37
    assert len({copy.since.date() for copy in older}) == 7
