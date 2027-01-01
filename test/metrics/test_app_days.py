"""``kirocrew.app.active`` and its siblings: one point per app per period (``metrics/app_days.py``)."""

from __future__ import annotations

from datetime import date

import pytest

from kiro_crew.metrics import app_days, feature_usage


@pytest.fixture
def sent(monkeypatch):
    points: list[tuple] = []
    monkeypatch.setattr(app_days, "_consent", lambda: True)
    monkeypatch.setattr(
        feature_usage, "emit_app_active", lambda a, u: points.append(("active", a, u))
    )
    monkeypatch.setattr(
        feature_usage, "emit_app_viewer_active", lambda a: points.append(("viewer", a))
    )
    monkeypatch.setattr(feature_usage, "emit_app_active_week", lambda a: points.append(("week", a)))
    app_days.reset_for_testing()
    yield points
    app_days.reset_for_testing()


def _use(monkeypatch, day: date, viewed: bool = False) -> None:
    monkeypatch.setattr(app_days, "_today", lambda: day)
    app_days.record_use("weather", viewed=viewed)
    app_days.flush()


def test_one_point_per_day_and_week(sent, monkeypatch):
    for _ in range(3):
        _use(monkeypatch, date(2026, 12, 28))
    assert sent == [("active", "weather", "first"), ("week", "weather")]


def test_next_day_same_week_is_again_without_a_week_point(sent, monkeypatch):
    _use(monkeypatch, date(2026, 12, 28))
    sent.clear()
    _use(monkeypatch, date(2026, 12, 29))
    assert sent == [("active", "weather", "again")]


def test_a_view_after_a_run_adds_only_the_viewer_point(sent, monkeypatch):
    _use(monkeypatch, date(2026, 12, 28))
    sent.clear()
    _use(monkeypatch, date(2026, 12, 28), viewed=True)
    assert sent == [("viewer", "weather")]


def test_a_restart_the_same_day_sends_nothing(sent, monkeypatch):
    _use(monkeypatch, date(2026, 12, 28), viewed=True)
    sent.clear()
    app_days.reset_for_testing()
    _use(monkeypatch, date(2026, 12, 28), viewed=True)
    assert sent == []


def test_usage_data_off_writes_and_sends_nothing(sent, monkeypatch):
    monkeypatch.setattr(app_days, "_consent", lambda: False)
    _use(monkeypatch, date(2026, 12, 28), viewed=True)
    assert sent == []
    assert not app_days._store_path().exists()


def test_a_failed_write_sends_nothing_and_can_be_retried(sent, monkeypatch):
    real = app_days.atomic_write

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(app_days, "atomic_write", boom)
    _use(monkeypatch, date(2026, 12, 28))
    assert sent == []
    monkeypatch.setattr(app_days, "atomic_write", real)
    _use(monkeypatch, date(2026, 12, 28))
    assert sent == [("active", "weather", "first"), ("week", "weather")]


def test_an_unreadable_record_is_kept_and_nothing_is_sent(sent, monkeypatch):
    path = app_days._store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ cut off")
    _use(monkeypatch, date(2026, 12, 28))
    assert sent == []
    assert path.read_text() == "{ cut off"


def test_a_full_record_is_not_written_over(sent, monkeypatch):
    _use(monkeypatch, date(2026, 12, 28))
    sent.clear()
    before = app_days._store_path().read_text()
    monkeypatch.setattr(app_days, "_STORE_MAX_BYTES", len(before.encode()))
    monkeypatch.setattr(app_days, "_today", lambda: date(2026, 12, 29))
    app_days.record_use("a-second-app-with-a-long-name")
    app_days.flush()
    assert sent == []
    assert app_days._store_path().read_text() == before


def test_consent_lost_before_the_write_does_not_hold_the_claim(sent, monkeypatch):
    answers = iter([True, False])
    monkeypatch.setattr(app_days, "_consent", lambda: next(answers, True))
    _use(monkeypatch, date(2026, 12, 28))
    assert sent == []
    _use(monkeypatch, date(2026, 12, 28))
    assert sent == [("active", "weather", "first"), ("week", "weather")]


def test_reset_stops_the_writer_thread(sent, monkeypatch):
    _use(monkeypatch, date(2026, 12, 28))
    app_days.reset_for_testing()
    assert app_days._pool is None
