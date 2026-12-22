"""``cron.max_workers``: the cron pool size, 4 by default and held to 1..32."""

import pytest

import kiro_crew.executors as ex
from kiro_crew.config.section_builders import _build_cron_config


def test_an_unset_value_is_four_as_before():
    assert _build_cron_config({}).max_workers == 4 == ex._MAX_CRON_WORKERS


@pytest.mark.parametrize(
    ("raw", "kept"),
    [(1, 1), (12, 12), (32, 32), (0, 1), (-3, 1), (33, 32), (1000, 32), ("8", 8)],
)
def test_a_value_is_held_to_one_through_thirty_two(raw, kept):
    assert _build_cron_config({"max_workers": raw}).max_workers == kept


@pytest.mark.parametrize("raw", [True, "many", None, 2.5, [4]])
def test_a_value_that_is_not_a_whole_number_reads_as_four(raw):
    assert _build_cron_config({"max_workers": raw}).max_workers == 4


def setup_function() -> None:
    ex.shutdown_maintenance_executor()


def teardown_function() -> None:
    ex.shutdown_maintenance_executor()


def test_the_gateway_builds_the_cron_pool_at_the_configured_size(monkeypatch):
    monkeypatch.setattr(ex, "_MAX_CRON_WORKERS", ex._MAX_CRON_WORKERS)
    ex.size_cron_pool_for_gateway(_build_cron_config({"max_workers": 9}).max_workers)
    assert ex.cron_executor()._max_workers == 9


@pytest.mark.parametrize("bad", [0, -1, True, "9", None, 2.5])
def test_a_size_that_is_not_a_whole_number_of_one_or_more_keeps_four(monkeypatch, bad):
    monkeypatch.setattr(ex, "_MAX_CRON_WORKERS", ex._MAX_CRON_WORKERS)
    ex.size_cron_pool_for_gateway(bad)
    assert ex.cron_executor()._max_workers == 4
