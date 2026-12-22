"""``cron.max_workers`` sets the width of the cron pool, clamped to 1..32."""

from __future__ import annotations

import pytest
from conftest_resets_cron_workers import _reset_cron_worker_width

import kiro_crew.executors as ex
from kiro_crew.config.section_builders import _build_cron_config
from kiro_crew.config.service_sections import (
    CRON_MAX_WORKERS_DEFAULT,
    CRON_MAX_WORKERS_MAX,
    CRON_MAX_WORKERS_MIN,
)


@pytest.fixture
def fresh_cron_pool():
    ex.shutdown_maintenance_executor()
    yield
    ex.shutdown_maintenance_executor()


def test_an_absent_key_keeps_the_old_width_of_four() -> None:
    assert _build_cron_config({}).max_workers == CRON_MAX_WORKERS_DEFAULT == 4


@pytest.mark.parametrize(
    ("stored", "used"),
    [
        (8, 8),
        (0, CRON_MAX_WORKERS_MIN),
        (-3, CRON_MAX_WORKERS_MIN),
        (1000, CRON_MAX_WORKERS_MAX),
        ("abc", CRON_MAX_WORKERS_DEFAULT),
        (True, CRON_MAX_WORKERS_DEFAULT),
        (None, CRON_MAX_WORKERS_DEFAULT),
    ],
)
def test_a_stored_value_is_clamped_so_dispatch_always_has_a_worker(stored, used) -> None:
    assert _build_cron_config({"max_workers": stored}).max_workers == used


def test_the_pool_is_built_at_the_configured_width(monkeypatch, fresh_cron_pool) -> None:
    monkeypatch.setattr(ex, "_cron_workers", ex._cron_workers)
    ex.configure_cron_workers(7)

    assert ex.cron_executor()._max_workers == 7


def test_the_per_test_guard_restores_the_default_width_on_both_sides() -> None:
    ex.configure_cron_workers(7)
    cycle = _reset_cron_worker_width()
    next(cycle)
    assert ex._cron_workers == CRON_MAX_WORKERS_DEFAULT

    ex.configure_cron_workers(9)
    with pytest.raises(StopIteration):
        next(cycle)
    assert ex._cron_workers == CRON_MAX_WORKERS_DEFAULT


def test_a_pool_already_built_keeps_its_width(monkeypatch, fresh_cron_pool) -> None:
    monkeypatch.setattr(ex, "_cron_workers", ex._cron_workers)
    width = ex.cron_executor()._max_workers
    ex.configure_cron_workers(width + 3)

    assert ex.cron_executor()._max_workers == width


@pytest.mark.parametrize("width", [0, -1, True, "8", 2.0, None, object()])
def test_a_width_that_is_not_a_positive_int_is_ignored(monkeypatch, fresh_cron_pool, width):
    monkeypatch.setattr(ex, "_cron_workers", 5)
    ex.configure_cron_workers(width)

    assert ex.cron_executor()._max_workers == 5
