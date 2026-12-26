"""A cron job's zone is stored as its IANA key, whatever spelling opened it.

On Windows ``ZoneInfo`` follows Windows file rules, so ``America\\New_York``,
``utc`` and ``UTC.`` load there and kept their typed spelling, which a Linux host
reading the same job store cannot load. A fake zone folder stands in for the host's,
so no test depends on the zone files of the machine running the suite.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.cron_service import fields, schedule


@pytest.fixture
def zones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "America").mkdir()
    (tmp_path / "America" / "New_York").write_bytes(b"TZif")
    (tmp_path / "UTC").write_bytes(b"TZif")
    # A TZPATH folder that does not exist comes first, as /usr/lib/zoneinfo often does.
    monkeypatch.setattr(schedule, "_zone_roots", lambda: [tmp_path / "missing", tmp_path])
    monkeypatch.setattr(schedule, "_ZONE_KEYS", {})
    return tmp_path


@pytest.mark.parametrize(
    "typed, key",
    [
        ("America\\New_York", "America/New_York"),
        ("america/new_york. ", "America/New_York"),
        ("utc", "UTC"),
        ("UTC.", "UTC"),
        ("UTC::$DATA", "UTC"),
        ("America/New_York", "America/New_York"),
    ],
)
def test_a_spelling_that_opens_a_zone_file_is_stored_as_its_key(
    zones: Path, typed: str, key: str
) -> None:
    assert schedule.timezone_key(typed) == key


@pytest.mark.parametrize("typed", ["Mars/Base", "America", "local", ""])
def test_a_name_no_zone_file_matches_is_kept_as_given(zones: Path, typed: str) -> None:
    assert schedule.timezone_key(typed) == typed


def test_an_exact_name_wins_over_one_that_differs_only_in_case(zones: Path) -> None:
    (zones / "utc").write_bytes(b"TZif")
    if sorted(p.name for p in zones.iterdir() if p.name.casefold() == "utc") != ["UTC", "utc"]:
        pytest.skip("this filesystem folds UTC and utc into one file")
    assert schedule.timezone_key("UTC") == "UTC"
    assert schedule.timezone_key("utc") == "utc"


def test_an_exact_name_in_a_later_folder_wins_over_any_case_in_an_earlier_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "first" / "america").mkdir(parents=True)
    (tmp_path / "first" / "america" / "new_york").write_bytes(b"TZif")
    (tmp_path / "later" / "America").mkdir(parents=True)
    (tmp_path / "later" / "America" / "New_York").write_bytes(b"TZif")
    roots = [tmp_path / "first", tmp_path / "later"]
    monkeypatch.setattr(schedule, "_zone_roots", lambda: roots)
    monkeypatch.setattr(schedule, "_ZONE_KEYS", {})
    assert schedule.timezone_key("America/New_York") == "America/New_York"


def test_a_name_that_matched_nothing_is_looked_up_again(
    zones: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(schedule, "_zone_roots", lambda: [])
    assert schedule.timezone_key("utc") == "utc"
    monkeypatch.setattr(schedule, "_zone_roots", lambda: [zones])
    assert schedule.timezone_key("utc") == "UTC"


def test_the_kept_answers_stay_bounded(zones: Path) -> None:
    for dots in range(1, schedule._ZONE_KEYS_MAX + 10):
        assert schedule.timezone_key("UTC" + "." * dots) == "UTC"
    assert len(schedule._ZONE_KEYS) <= schedule._ZONE_KEYS_MAX


def test_a_new_job_stores_the_key(zones: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Loads only where Windows file rules apply, so the check is taken as passed here.
    monkeypatch.setattr(fields, "is_valid_timezone", lambda _name: True)
    job = fields.build_job(name="n", message="m", every_secs=600, timezone="america\\new_york")
    assert job.timezone == "America/New_York"
