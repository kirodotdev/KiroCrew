"""The GetUsageLimits window shape reads into Kiro Crew's own window form."""

from __future__ import annotations

import ast
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import usage_limit_contract as c

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).timestamp()


def _entry(name: object = "5-hour limit", percent: object = 42.5, reset: object = NOW + 600):
    entry = {c.WINDOW_NAME_KEY: name, c.WINDOW_PERCENT_KEY: percent}
    if reset is not None:
        entry[c.WINDOW_RESET_KEY] = reset
    return entry


@pytest.mark.parametrize(
    ("wire", "expected"),
    [
        (NOW + 3600, NOW + 3600),
        (int(NOW + 60), float(int(NOW + 60))),
        ((NOW + 3600) * 1000, NOW + 3600),  # epoch milliseconds
        ("2026-01-01T17:00:00Z", NOW + 5 * 3600),
        ("2026-01-01T09:00:00-08:00", NOW + 5 * 3600),
        ("2026-01-01T17:00:00", None),  # naive: the zone is unknown
        ("tomorrow", None),
        (NOW, None),  # not ahead
        (NOW - 10, None),
        (NOW + c.USAGE_RESET_MAX_AHEAD_SECS + 1, None),
        (float("nan"), None),
        (float("inf"), None),
        (True, None),
        (None, None),
        ([NOW + 60], None),
    ],
)
def test_reset_at_from_wire(wire: object, expected: float | None) -> None:
    assert c.reset_at_from_wire(wire, NOW) == expected


def test_a_reset_bound_can_be_narrowed_to_the_spent_limit_one() -> None:
    from kiro_crew import limit_reset

    assert c.MAX_RESET_AHEAD_SECS == limit_reset.MAX_RESET_AHEAD_SECS
    thirty_days = NOW + 30 * 24 * 3600
    assert c.reset_at_from_wire(thirty_days, NOW) == thirty_days
    assert c.reset_at_from_wire(thirty_days, NOW, max_ahead=c.MAX_RESET_AHEAD_SECS) is None


def test_an_entry_reads_into_a_window() -> None:
    assert c.usage_window_from_entry(_entry(), NOW) == c.UsageWindowReading(
        "5-hour limit", 42.5, NOW + 600
    )


@pytest.mark.parametrize("reset", [None, NOW - 1, "soon"], ids=["absent", "past", "unreadable"])
def test_a_window_with_no_reset_ahead_has_not_started_and_reads_zero(reset: object) -> None:
    window = c.usage_window_from_entry(_entry(percent=80.0, reset=reset), NOW)
    assert window == c.UsageWindowReading("5-hour limit", 0.0, None)
    assert not window.spent


def test_a_percent_past_the_limit_reads_as_the_limit() -> None:
    window = c.usage_window_from_entry(_entry(percent=140), NOW)
    assert window is not None and window.percent == 100.0 and window.spent


def test_the_name_is_trimmed_and_capped() -> None:
    window = c.usage_window_from_entry(_entry(name="  Weekly limit  "), NOW)
    assert window is not None and window.name == "Weekly limit"
    long = c.usage_window_from_entry(_entry(name="x" * 200), NOW)
    assert long is not None and len(long.name) == 60


@pytest.mark.parametrize(
    "entry",
    [
        None,
        [],
        "5-hour limit",
        {},
        _entry(name=None),
        _entry(name=""),
        _entry(name="   "),
        _entry(name="bad\nname"),
        _entry(name=5),
        _entry(percent=None),
        _entry(percent="42"),
        _entry(percent=-1),
        _entry(percent=float("nan")),
        _entry(percent=True),
    ],
)
def test_an_entry_it_cannot_draw_is_skipped(entry: object) -> None:
    assert c.usage_window_from_entry(entry, NOW) is None


def test_usage_windows_of_keeps_the_service_order() -> None:
    pool = {
        c.USAGE_WINDOWS_KEY: [
            _entry("Weekly limit", 10.0),
            "junk",
            _entry("5-hour limit", 100.0, NOW + 60),
        ]
    }
    assert c.usage_windows_of(pool, NOW) == [
        c.UsageWindowReading("Weekly limit", 10.0, NOW + 600),
        c.UsageWindowReading("5-hour limit", 100.0, NOW + 60),
    ]


def test_usage_windows_of_keeps_at_most_five() -> None:
    pool = {c.USAGE_WINDOWS_KEY: [_entry(f"w{i}", float(i)) for i in range(7)]}
    windows = c.usage_windows_of(pool, NOW)
    assert windows is not None and len(windows) == c.MAX_USAGE_WINDOWS == 5
    assert [w.name for w in windows] == ["w0", "w1", "w2", "w3", "w4"]


@pytest.mark.parametrize(
    "pool",
    [
        None,
        [],
        {},
        {c.USAGE_WINDOWS_KEY: None},
        {c.USAGE_WINDOWS_KEY: "nope"},
        {c.USAGE_WINDOWS_KEY: {}},
        {c.USAGE_WINDOWS_KEY: []},
        {c.USAGE_WINDOWS_KEY: [{"displayName": ""}, "junk"]},
    ],
)
def test_usage_windows_of_is_none_without_a_window_to_draw(pool: object) -> None:
    assert c.usage_windows_of(pool, NOW) is None


def test_spent_reset_at_is_the_latest_spent_reset() -> None:
    windows = [
        c.UsageWindowReading("5-hour limit", 100.0, NOW + 3600),
        c.UsageWindowReading("Weekly limit", 100.0, NOW + 86400),
        c.UsageWindowReading("Monthly limit", 99.9, NOW + 10 * 86400),
    ]
    assert c.spent_reset_at(windows) == NOW + 86400


@pytest.mark.parametrize(
    "windows",
    [
        [],
        [c.UsageWindowReading("5-hour limit", 99.0, NOW + 3600)],
        [c.UsageWindowReading("5-hour limit", 100.0, None)],
    ],
    ids=["none", "not-spent", "no-reset"],
)
def test_spent_reset_at_is_none_without_a_spent_window_that_resets(windows) -> None:
    assert c.spent_reset_at(windows) is None


def test_a_window_reading_is_frozen() -> None:
    window = c.UsageWindowReading("Weekly limit", 1.0)
    with pytest.raises(AttributeError):
        window.percent = 2.0  # type: ignore[misc]


def _top_level_imports(module: object) -> set[str]:
    tree = ast.parse(Path(getattr(module, "__file__")).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_import_loads_the_standard_library_only() -> None:
    from kiro_crew import limit_reset

    for module in (c, limit_reset):
        for name in _top_level_imports(module) - {"__future__", "kiro_crew.limit_reset"}:
            assert name.split(".")[0] in sys.stdlib_module_names, (module, name)
