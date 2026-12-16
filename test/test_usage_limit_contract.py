"""The assumed usage-limit wire shape reads into Kiro Crew's own window form."""

from __future__ import annotations

import ast
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import usage_limit_contract as c

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize(
    ("wire", "window"),
    [
        ("FIVE_HOUR", c.UsageWindow.FIVE_HOUR),
        ("five_hour", c.UsageWindow.FIVE_HOUR),
        ("five-hour", c.UsageWindow.FIVE_HOUR),
        ("FIVE_HOUR_REQUEST_COUNT", c.UsageWindow.FIVE_HOUR),
        ("weekly", c.UsageWindow.WEEKLY),
        ("WEEKLY_REQUEST_COUNT", c.UsageWindow.WEEKLY),
        ("MONTHLY_REQUEST_COUNT", c.UsageWindow.MONTHLY),
        (" Monthly ", c.UsageWindow.MONTHLY),
        # An hour is not a 5-hour window: unknown until the contract says otherwise.
        ("HOURLY_REQUEST_COUNT", c.UsageWindow.UNKNOWN),
        ("DAILY_REQUEST_COUNT", c.UsageWindow.UNKNOWN),
        ("", c.UsageWindow.UNKNOWN),
        (None, c.UsageWindow.UNKNOWN),
        (5, c.UsageWindow.UNKNOWN),
    ],
)
def test_window_from_wire(wire: object, window: c.UsageWindow) -> None:
    assert c.window_from_wire(wire) is window


def test_every_window_reads_its_own_name_back() -> None:
    for window in c.UsageWindow:
        assert c.window_from_wire(window.value) is window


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
        (NOW + c.MAX_RESET_AHEAD_SECS + 1, None),
        (float("nan"), None),
        (float("inf"), None),
        (True, None),
        (None, None),
        ([NOW + 60], None),
    ],
)
def test_reset_at_from_wire(wire: object, expected: float | None) -> None:
    assert c.reset_at_from_wire(wire, NOW) == expected


def test_a_spent_limit_reset_keeps_the_sentence_parsers_bound() -> None:
    from kiro_crew import limit_reset

    assert c.MAX_RESET_AHEAD_SECS == limit_reset.MAX_RESET_AHEAD_SECS
    assert c.reset_at_from_wire(NOW + 30 * 24 * 3600, NOW) is None


def test_a_usage_bound_takes_a_monthly_reset() -> None:
    thirty_days = NOW + 30 * 24 * 3600
    assert (
        c.reset_at_from_wire(thirty_days, NOW, max_ahead=c.USAGE_RESET_MAX_AHEAD_SECS)
        == thirty_days
    )
    too_far = NOW + c.USAGE_RESET_MAX_AHEAD_SECS + 1
    assert c.reset_at_from_wire(too_far, NOW, max_ahead=c.USAGE_RESET_MAX_AHEAD_SECS) is None


def test_a_usage_entry_reads_a_monthly_reset() -> None:
    thirty_days = NOW + 30 * 24 * 3600
    entry = {c.USAGE_WINDOW_TYPE_KEY: "MONTHLY", c.USAGE_WINDOW_RESET_KEY: thirty_days}
    window = c.limit_window_from_usage_entry(entry, NOW)
    assert window is not None and window.reset_at == thirty_days


def test_usage_entry_reads_into_a_limit_window() -> None:
    entry = {
        c.USAGE_WINDOW_TYPE_KEY: "FIVE_HOUR",
        c.USAGE_WINDOW_PERCENT_KEY: 42.5,
        c.USAGE_WINDOW_RESET_KEY: NOW + 600,
    }
    assert c.limit_window_from_usage_entry(entry, NOW) == c.LimitWindow(
        c.UsageWindow.FIVE_HOUR, 42.5, NOW + 600
    )


def test_usage_entry_keeps_a_window_with_no_readable_numbers() -> None:
    entry = {
        c.USAGE_WINDOW_TYPE_KEY: "weekly",
        c.USAGE_WINDOW_PERCENT_KEY: "42",
        c.USAGE_WINDOW_RESET_KEY: "soon",
    }
    assert c.limit_window_from_usage_entry(entry, NOW) == c.LimitWindow(c.UsageWindow.WEEKLY)


@pytest.mark.parametrize(
    "entry",
    [None, [], "FIVE_HOUR", {}, {c.USAGE_WINDOW_TYPE_KEY: "HOURLY"}],
)
def test_usage_entry_that_names_no_known_window_is_skipped(entry: object) -> None:
    assert c.limit_window_from_usage_entry(entry, NOW) is None


@pytest.mark.parametrize("percent", [-1, float("nan"), True, None])
def test_usage_entry_drops_an_unreadable_percent(percent: object) -> None:
    entry = {c.USAGE_WINDOW_TYPE_KEY: "MONTHLY", c.USAGE_WINDOW_PERCENT_KEY: percent}
    window = c.limit_window_from_usage_entry(entry, NOW)
    assert window is not None and window.percent is None


def test_limit_window_is_frozen() -> None:
    window = c.LimitWindow(c.UsageWindow.MONTHLY)
    with pytest.raises(AttributeError):
        window.percent = 1.0  # type: ignore[misc]


def _cfg(previews: object) -> SimpleNamespace:
    return SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews))


@pytest.mark.parametrize(
    ("previews", "on"),
    [
        ({c.USAGE_LIMIT_WINDOWS_PREVIEW: True}, True),
        ({c.USAGE_LIMIT_WINDOWS_PREVIEW: "true"}, False),
        ({c.USAGE_LIMIT_WINDOWS_PREVIEW: False}, False),
        ({}, False),
        (None, False),
    ],
)
def test_preview_switch_reads_an_exact_true_only(previews: object, on: bool) -> None:
    assert c.usage_limit_windows_on(_cfg(previews)) is on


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
