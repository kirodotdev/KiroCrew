"""One export collection walks each pooled backend's process tree once, not once per gauge."""

from __future__ import annotations

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from kiro_crew.mcp_gateway import pool as pool_mod
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.metrics import mcp_gateway_gauges as gauges


class _Key:
    def __init__(self, server_name):
        self.server_name = server_name


class _FakeBackend:
    """The fields the gauges read from a ``Backend``."""

    def __init__(self, server_name, *, pid, refcount):
        self.pool_key = _Key(server_name)
        self.pid = pid
        self.refcount = refcount
        self.is_alive = True


@pytest.mark.parametrize("backends", [5, 20, 60])
def test_one_collection_walks_each_backend_tree_once(monkeypatch, backends):
    walked: list[int] = []

    def counting_probe(pid):
        walked.append(pid)
        return 1024

    monkeypatch.setattr(pool_mod, "backend_rss_kb", counting_probe)
    monkeypatch.setattr(gauges, "_pool", None)
    pool = BackendPool(max_backends=backends)
    for i in range(backends):
        pool._backends[f"digest-{i}"] = _FakeBackend(f"server-{i}", pid=1000 + i, refcount=3)
    gauges.bind_pool(pool)

    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    try:
        gauges.register_mcp_gateway_gauges(provider.get_meter("test"))
        data = reader.get_metrics_data()
    finally:
        provider.shutdown()

    got = {
        metric.name: {dp.attributes.get("class"): dp.value for dp in metric.data.data_points}
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for metric in sm.metrics
    }
    assert got[gauges.GAUGE_BACKENDS_LIVE] == {"first_party": 0, "third_party": backends}
    assert got[gauges.GAUGE_SESSIONS_ATTACHED] == {"first_party": 0, "third_party": backends * 3}
    assert got[gauges.GAUGE_BACKENDS_RSS] == {
        "first_party": 0,
        "third_party": backends * 1024 * 1024,
    }
    assert sorted(walked) == [
        1000 + i for i in range(backends)
    ], f"{len(walked)} tree walks for {backends} backends in one collection, expected one each"
