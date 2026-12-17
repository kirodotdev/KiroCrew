"""A percentile the Telemetry panel reads from buckets lies inside its samples.

Each data point carries the EXACT ``min``/``max`` of what it recorded, and the
panel prints them beside p50/p90, so a tight cluster inside one wide bucket must
not read a p50 above every sample. An estimate already inside the range keeps
the bucket interpolation, and a group with a point lacking a usable range is
left unclipped. The end-to-end cases record through a real ``MeterProvider``
with the production bucket views and read the shard back through ``_aggregate``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View

from kiro_crew.dashboard.handlers.telemetry import _aggregate, _Hist, _pct_from_buckets
from kiro_crew.metrics.provider import histogram_bounds
from kiro_crew.metrics.temporality import delta_preference
from kiro_crew.metrics.turns import TURN_CREDITS_METRIC, TURN_METRIC
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_STARTUP = "kirocrew.session.startup.duration"
_BOUNDS = [1000.0, 3000.0, 5000.0, 60000.0]


def _shard(tmp_path: Path, record) -> Path:
    reader = InMemoryMetricReader(preferred_temporality=delta_preference())
    mp = MeterProvider(
        metric_readers=[reader],
        views=[
            View(instrument_name=name, aggregation=ExplicitBucketHistogramAggregation(bounds))
            for name, bounds in histogram_bounds().items()
        ],
    )
    record(mp.get_meter("t"))
    line = reader.get_metrics_data().to_json(indent=None)
    p = tmp_path / f"metrics-2026-12-07-{UNALLOCATABLE_PID}.jsonl"
    p.write_text(line + "\n", encoding="utf-8")
    return p


def _outside(stats: dict, lo_key: str, keys: tuple[str, ...], hi_key: str) -> list[str]:
    """Names of the percentile keys outside [min, max], or ``["order"]`` if p50 > p90."""
    lo, hi = stats[lo_key], stats[hi_key]
    out = [k for k in keys if not (lo <= stats[k] <= hi)]
    values = [stats[k] for k in keys]
    return out if out or values == sorted(values) else ["order"]


def _point(counts: list[int], lo: float | None, hi: float | None) -> dict:
    point = {"count": sum(counts), "sum": 0.0, "bucket_counts": counts, "explicit_bounds": _BOUNDS}
    if lo is not None:
        point["min"], point["max"] = lo, hi
    return point


def test_turn_percentiles_stay_between_the_fastest_and_slowest_turn(tmp_path: Path) -> None:
    # Ten turns of 125..140 s: one wide (120 s, 180 s] bucket holds them all.
    turns = [125_000.0 + 1_500.0 * i for i in range(10)]

    def record(meter) -> None:
        h = meter.create_histogram(TURN_METRIC, unit="ms")
        for v in turns:
            h.record(v, attributes={"outcome": "ok"})

    turn = _aggregate([_shard(tmp_path, record)])["turn"]
    assert turn["count"] == 10
    assert (turn["min_ms"], turn["max_ms"]) == (min(turns), max(turns))
    assert _outside(turn, "min_ms", ("p50_ms", "p90_ms"), "max_ms") == [], turn


def test_one_cold_start_reads_its_own_duration(tmp_path: Path) -> None:
    # One cold start of 4.2 s: bucket (3000, 5000].
    def record(meter) -> None:
        meter.create_histogram(_STARTUP, unit="ms").record(
            4_200.0, attributes={"spawned": True, "outcome": "ready", "phase": "total"}
        )

    s = _aggregate([_shard(tmp_path, record)])["startup"]
    assert (s["cold"]["count"], s["cold"]["p50_ms"], s["cold"]["p90_ms"]) == (1, 4200.0, 4200.0)
    (day,) = s["daily"]
    assert (day["cold_p50_ms"], day["cold_p90_ms"], day["warm_p50_ms"]) == (4200.0, 4200.0, 0.0)


def test_credit_percentiles_stay_between_the_cheapest_and_dearest_turn(tmp_path: Path) -> None:
    credits = [0.31, 0.33, 0.35, 0.36, 0.38]

    def record(meter) -> None:
        h = meter.create_histogram(TURN_CREDITS_METRIC, unit="credit")
        for v in credits:
            h.record(v, attributes={"model": "m"})

    c = _aggregate([_shard(tmp_path, record)])["turn"]["credits"]
    assert c["count"] == 5
    assert _outside(c, "min", ("p50", "p90"), "max") == [], c


def test_two_samples_in_one_bucket_read_inside_them() -> None:
    # 4.1 s and 4.3 s in (3000, 5000]: the bucket line alone reads 4000 and 4800.
    h = _Hist()
    h.add(_point([0, 0, 2, 0, 0], 4100.0, 4300.0))
    s = h.stats()
    assert (s["p50_ms"], s["p90_ms"]) == (4100.0, 4300.0)


def test_samples_past_the_last_bound_read_inside_them() -> None:
    # Three starts of 70-90 s in the overflow bucket, which reports its 60 s bound.
    h = _Hist()
    h.add(_point([0, 0, 0, 0, 3], 70000.0, 90000.0))
    s = h.stats()
    assert _outside(s, "min_ms", ("p50_ms", "p90_ms"), "max_ms") == [], s


def test_an_estimate_inside_the_range_keeps_the_bucket_interpolation() -> None:
    counts = [2, 3, 4, 1, 0]
    h = _Hist()
    h.add(_point(counts, 500.0, 20000.0))
    s = h.stats()
    expected = tuple(round(_pct_from_buckets(counts, _BOUNDS, q), 1) for q in (0.50, 0.90))
    assert (s["p50_ms"], s["p90_ms"]) == expected
    assert _outside(s, "min_ms", ("p50_ms", "p90_ms"), "max_ms") == [], s


def test_a_point_without_min_and_max_leaves_the_estimate_unclipped() -> None:
    # Four samples in (1000, 3000] from a point with no min/max, then one 4.2 s
    # sample that carries them: min reads 4200, but the median sits in the
    # first point's bucket, so clipping it up to 4200 would invent a value.
    h = _Hist()
    h.add(_point([0, 4, 0, 0, 0], None, None))
    h.add(_point([0, 0, 1, 0, 0], 4200.0, 4200.0))
    s = h.stats()
    assert s["p50_ms"] == round(_pct_from_buckets([0, 4, 1, 0, 0], _BOUNDS, 0.50), 1)
    assert s["p50_ms"] < s["min_ms"] == 4200.0


@pytest.mark.parametrize(
    "point",
    [
        {"count": 2, "sum": 8400.0, "min": 4100.0, "max": 4300.0, "explicit_bounds": _BOUNDS},
        _point([0, 0, 2, 0, 0], 4300.0, 4100.0),
    ],
    ids=["count-only", "min-above-max"],
)
def test_a_point_with_no_usable_range_keeps_the_bucket_estimate(point: dict) -> None:
    h = _Hist()
    h.add(point)
    s = h.stats()
    expected = tuple(round(_pct_from_buckets(h.buckets, h.bounds, q), 1) for q in (0.50, 0.90))
    assert (s["p50_ms"], s["p90_ms"]) == expected


def test_an_unbounded_older_generation_leaves_the_reported_one_clipped() -> None:
    # The row reports the dominant boundary generation, so a point without
    # min/max under other bounds does not unclip it.
    h = _Hist()
    h.add({"count": 1, "sum": 0.0, "bucket_counts": [1, 0], "explicit_bounds": [2000.0]})
    h.add(_point([0, 0, 2, 0, 0], 4100.0, 4300.0))
    s = h.stats()
    assert (s["other_generations"], s["p50_ms"], s["p90_ms"]) == (1, 4100.0, 4300.0)


def test_an_empty_window_reads_zero() -> None:
    out = _aggregate([])
    assert (out["turn"]["count"], out["turn"]["p50_ms"], out["turn"]["p90_ms"]) == (0, 0.0, 0.0)
    assert (out["startup"]["cold"]["p50_ms"], out["startup"]["daily"]) == (0.0, [])
