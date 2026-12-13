"""``kirocrew.crew_log.write.lost`` must count a loss that lands after telemetry is on
but before the metrics reader's first collection.

The gauge's first COLLECTION is its baseline. The local sink collects every
``telemetry.export_interval_seconds`` (60 s by default), so every crew-log loss in the
first interval after the recorder was built was adopted as the baseline and never
reported -- and a process that lives shorter than one interval (its only collection is
the shutdown flush) reported zero whatever it lost.

The intent the module states -- losses accrued BEFORE telemetry was enabled are not
reported -- still holds: the test checks that too.

Counts only: drop counts read through the real ``crew_log.eager`` counter and the
values a real OTel ``InMemoryMetricReader`` collects. No clock, no sleep.
"""

from __future__ import annotations

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from kiro_crew.crew_log import eager
from kiro_crew.metrics import crew_log_health as health


@pytest.fixture(autouse=True)
def _fresh_totals():
    health.reset_for_tests()
    yield
    health.reset_for_tests()


def _lost(reader: InMemoryMetricReader) -> "dict[str, int]":
    """The ``write.lost`` reading per cause from one collection."""
    out: "dict[str, int]" = {}
    data = reader.get_metrics_data()
    for rm in data.resource_metrics if data else ():
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name != health.WRITE_LOST:
                    continue
                for point in metric.data.data_points:
                    out[str(point.attributes["cause"])] = int(point.value)
    return out


def _build() -> "tuple[MeterProvider, InMemoryMetricReader]":
    """One live provider build, as ``provider._build_recorder`` does it."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    health.register_crew_log_health_instruments(provider.get_meter("kirocrew"))
    return provider, reader


def _drop_wakes(n: int) -> None:
    for _ in range(n):
        eager._count_drop("unit-x", "turn/started")


def test_a_loss_before_the_first_collection_is_counted():
    provider, reader = _build()
    _drop_wakes(5)  # telemetry is on; the reader has not collected yet
    try:
        assert _lost(reader)["wake_dropped"] == 5
    finally:
        provider.shutdown()


def test_a_short_process_reports_what_it_lost_at_its_only_collection():
    provider, reader = _build()
    _drop_wakes(3)
    # A process under one interval gets one collection, at its shutdown flush; the
    # reader's collect runs the same callback that flush does.
    first = _lost(reader)
    _drop_wakes(2)
    second = _lost(reader)
    provider.shutdown()
    assert (first["wake_dropped"], second["wake_dropped"]) == (3, 5)


def test_losses_from_before_telemetry_was_enabled_stay_out():
    _drop_wakes(7)  # before any live recorder build
    provider, reader = _build()
    _drop_wakes(2)
    try:
        assert _lost(reader)["wake_dropped"] == 2
    finally:
        provider.shutdown()


def test_a_rebuilt_provider_does_not_restart_the_count():
    first, _reader = _build()
    _drop_wakes(2)
    # A consent change rebuilds the provider; the totals are the process's, not the build's.
    second, reader = _build()
    _drop_wakes(1)
    try:
        assert _lost(reader)["wake_dropped"] == 3
    finally:
        first.shutdown()
        second.shutdown()


def test_a_failed_baseline_read_still_registers_the_gauge(monkeypatch):
    def _unreadable():
        raise AttributeError("a crew log module still initialising")

    with monkeypatch.context() as patched:
        patched.setattr(health, "_read_raw_losses", _unreadable)
        provider, reader = _build()
    _drop_wakes(1)
    try:
        # No baseline was taken, so the first collection takes it; the next counts.
        assert _lost(reader)["wake_dropped"] == 0
        _drop_wakes(2)
        assert _lost(reader)["wake_dropped"] == 2
    finally:
        provider.shutdown()
