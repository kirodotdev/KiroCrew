"""``HELD_FROM_EXPORT``: a held metric leaves through no network destination.

Every reader here is built by the real ``provider._build_otlp_reader``, the one
place a network destination gets a reader, with only the OTLP exporter swapped
for an in-memory one. They sit on one ``MeterProvider`` beside the real local
JSONL sink, so what is asserted is the batch each destination was handed on a
real ``force_flush``:

* a destination with no ``allow`` drops the held counter and still sends another;
* a destination whose ``allow`` names the held counter drops it;
* two destinations with different allowlists both drop it;
* the local sink still records it;
* with the name taken out of the set, it goes through, so lifting the hold is
  one line.

Nothing is held today, so each test holds a test-only name (``HELD``) for its own
run; the last test pins the real set and what an empty one builds.
"""

from __future__ import annotations

import json
import math

import pytest
from metric_shard_helpers import shard_lines, shard_paths
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExportResult, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from kiro_crew.metrics import product_metrics
from kiro_crew.metrics import provider as pm
from kiro_crew.metrics.local_exporter import JsonlMetricExporter
from kiro_crew.metrics.temporality import delta_preference
from kiro_crew.platform.interfaces import OtlpDestination

#: The set as the module defines it, read before any test patches it.
_REAL_HELD = product_metrics.HELD_FROM_EXPORT

#: A test-only name, held for each test by ``_hold`` below.
HELD = "kirocrew.zz.held_probe"
OTHER = "kirocrew.cron.fires"
ALSO = "kirocrew.artifact.created"


def _otlp_available() -> bool:
    try:
        import opentelemetry.exporter.otlp.proto.http.metric_exporter  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _otlp_available(),
    reason='needs the optional extra: pip install -e ".[otlp]"',
)


class _Recording:
    """An OTLP exporter stand-in that keeps every batch, in memory."""

    def __init__(self, **_kwargs):
        self._preferred_temporality = delta_preference()
        self._preferred_aggregation = None
        self.batches: list = []

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        return None

    def names(self) -> "set[str]":
        return {
            metric.name
            for batch in self.batches
            for rm in batch.resource_metrics
            for sm in rm.scope_metrics
            for metric in sm.metrics
        }


class _Cfg:
    export_interval_seconds = 3600
    otlp_endpoint = ""
    otlp_endpoints: list = []


@pytest.fixture(autouse=True)
def _hold(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold ``HELD`` for this test, as a reviewed change would hold a real name."""
    _floor_monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", frozenset({HELD}))


@pytest.fixture
def exporters(monkeypatch: pytest.MonkeyPatch) -> "dict[str, _Recording]":
    """The exporter ``_build_otlp_reader`` creates for each endpoint, by endpoint."""
    import opentelemetry.exporter.otlp.proto.http.metric_exporter as mod

    made: "dict[str, _Recording]" = {}

    def fake(**kwargs):
        made[kwargs["endpoint"]] = _Recording()
        return made[kwargs["endpoint"]]

    monkeypatch.setattr(mod, "OTLPMetricExporter", fake)
    return made


def _dest(name: str, port: int, allow: "frozenset[str] | None" = None) -> OtlpDestination:
    return OtlpDestination(
        name, f"http://127.0.0.1:{port}/v1/metrics", frozenset({"metrics"}), allow=allow
    )


def _export(tmp_path, destinations) -> "set[str]":
    """Build each destination's real reader, record both counters once, flush.

    Returns the metric names the local sink wrote.
    """
    local_dir = tmp_path / "local"
    local_dir.mkdir()
    readers = [
        PeriodicExportingMetricReader(
            JsonlMetricExporter(local_dir), export_interval_millis=math.inf
        )
    ]
    for dest in destinations:
        reader = pm._build_otlp_reader(dest, _Cfg())
        assert reader is not None, dest.name
        readers.append(reader)
    provider = MeterProvider(metric_readers=readers, resource=Resource({"service.name": "t"}))
    try:
        meter = provider.get_meter("kiro_crew")
        for name in (HELD, OTHER, ALSO):
            meter.create_counter(name).add(1, {"feature": "chat"} if name == HELD else {})
        provider.force_flush()
    finally:
        provider.shutdown()
    written: "set[str]" = set()
    for shard in shard_paths(local_dir):
        for line in shard_lines(shard):
            for rm in json.loads(line).get("resource_metrics") or []:
                for sm in rm.get("scope_metrics") or []:
                    written.update(m["name"] for m in sm.get("metrics") or [])
    return written


def _sent(exporters, port: int) -> "set[str]":
    return exporters[f"http://127.0.0.1:{port}/v1/metrics"].names()


def test_a_destination_with_no_allowlist_drops_the_held_metric_and_sends_the_rest(
    tmp_path, exporters
):
    _export(tmp_path, [_dest("ops", 1)])
    assert HELD not in _sent(exporters, 1)
    assert {OTHER, ALSO} <= _sent(exporters, 1)


def test_an_allowlist_that_names_the_held_metric_still_drops_it(tmp_path, exporters):
    _export(tmp_path, [_dest("ops", 1, allow=frozenset({HELD, OTHER}))])
    assert _sent(exporters, 1) == {OTHER}


def test_two_destinations_with_different_allowlists_both_drop_it(tmp_path, exporters):
    _export(
        tmp_path,
        [
            _dest("first", 1, allow=frozenset({HELD, OTHER})),
            _dest("second", 2, allow=frozenset({HELD, ALSO})),
        ],
    )
    assert _sent(exporters, 1) == {OTHER}
    assert _sent(exporters, 2) == {ALSO}


def test_the_local_sink_still_records_it(tmp_path, exporters):
    written = _export(tmp_path, [_dest("ops", 1)])
    assert HELD in written
    assert HELD not in _sent(exporters, 1)


def test_taking_the_name_out_of_the_set_lets_it_through(tmp_path, exporters, monkeypatch):
    """The later change is one line: the name leaves ``HELD_FROM_EXPORT``."""
    monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", frozenset())
    _export(tmp_path, [_dest("ops", 1), _dest("named", 2, allow=frozenset({HELD}))])
    assert HELD in _sent(exporters, 1)
    assert _sent(exporters, 2) == {HELD}


def test_nothing_is_held_today_so_hold_back_wraps_nothing(monkeypatch):
    """The real set is empty, and ``hold_back`` then hands each exporter back as is."""
    from kiro_crew.metrics import destination_filter

    assert _REAL_HELD == frozenset()
    assert "kirocrew.feature.used" in product_metrics.PRODUCT_METRICS
    monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", _REAL_HELD)
    exporter = _Recording()
    assert destination_filter.hold_back(exporter, "ops") is exporter
