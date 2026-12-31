"""The Telemetry panel's cache: its TTL, and the closed shards a miss reuses."""

from __future__ import annotations

import gzip
import json
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import telemetry as h
from kiro_crew.metrics.schema import RESOURCE_ATTR_PROCESS_START_TIME

_PROBE = "kirocrew.zz.closed_probe"
_LIFETIME = "kirocrew.zz.closed_lifetime"
# One frozen instant, so no run straddles a UTC midnight: 18:00 UTC, its noon 6 h back.
_NOW = datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc)
_NOON = _NOW.replace(hour=12)


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime.fromtimestamp(_NOW.timestamp(), tz)


def _state(directory: Path) -> h._TelemetryState:
    return h._TelemetryState(
        enabled=True, directory=directory, env_pinned=False, env_var="", otlp_configured=False
    )


def _ns(at: datetime, plus: int = 0) -> int:
    return int(at.timestamp()) * 10**9 + plus


def _cycle(value: float, ns: int, lifetime: float | None = None) -> bytes:
    """One export cycle as a gzip member: a DELTA counter and a gauge point, and
    optionally a lifetime total, from a process with an identity and one without."""
    point = {"value": value, "time_unix_nano": ns, "attributes": {}}
    metrics = [
        {"name": _PROBE, "data": {"aggregation_temporality": 1, "data_points": [point]}},
        {"name": "kirocrew.zz.closed_gauge", "data": {"data_points": [dict(point)]}},
    ]
    rms: list[dict] = [{"scope_metrics": [{"metrics": metrics}]}]
    if lifetime is not None:
        total = {"value": lifetime, "time_unix_nano": ns, "attributes": {}}
        data = {"aggregation_temporality": 2, "is_monotonic": True, "data_points": [total]}
        sm = [{"metrics": [{"name": _LIFETIME, "data": data}]}]
        rms.append({"resource": {"attributes": {RESOURCE_ATTR_PROCESS_START_TIME: "t"}}})
        rms[-1]["scope_metrics"] = sm
        rms.append({"scope_metrics": sm})  # a legacy process: no identity
    line = {"resource_metrics": rms}
    return gzip.compress((json.dumps(line) + "\n").encode(), mtime=0)


def _shards(directory: Path, days_back: range) -> dict[int, Path]:
    """One shard per day back from the frozen day, its point at noon of that day."""
    out = {}
    for back in days_back:
        noon = _NOON - timedelta(days=back)
        path = directory / f"metrics-{noon.date().isoformat()}-{40 + back}.jsonl.gz"
        path.write_bytes(_cycle(float(2**back), _ns(noon)))
        out[back] = path
    return out


@pytest.fixture
def panel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """Point the panel at *tmp_path*, empty its caches, and record each read's shards."""
    monkeypatch.setattr(h, "datetime", _FrozenDateTime)
    monkeypatch.setattr(h, "_telemetry_cfg", lambda: _state(tmp_path))
    monkeypatch.setattr(h, "_CACHE", None)
    monkeypatch.setattr(h, "_CACHE_KEY", None)
    monkeypatch.setattr(h, "_CLOSED", None, raising=False)
    reads: list[list[str]] = []
    real = h._iter_export_cycles

    def recording(paths, *rest):
        reads.append(sorted(p.name.split("-")[4].split(".")[0] for p in paths))
        return real(paths, *rest)

    monkeypatch.setattr(h, "_iter_export_cycles", recording)
    return reads


def _total(result: dict, name: str = _PROBE) -> float:
    (row,) = [o for o in result["other"] if o["name"] == name]
    return float(row["total"])


def _week() -> h.TimeWindow:
    return h.TimeWindow(_NOW.timestamp() - 7 * 86400, _NOW.timestamp(), True)


def test_the_ttl_starts_when_the_scan_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, panel: list[list[str]]
) -> None:
    """A scan longer than the TTL still serves the next poll from the cache."""
    _shards(tmp_path, range(0, 1))
    clock = [1_000_000.0]
    fake = types.SimpleNamespace(time=lambda: clock[0], time_ns=time.time_ns)
    monkeypatch.setattr(h, "time", fake)
    scans: list[int] = []

    def slow(*_a, **_k):
        scans.append(1)
        clock[0] += h._CACHE_TTL + 1  # the scan outlasts the TTL
        return {"startup": None, "turn": None, "other": []}

    monkeypatch.setattr(h, "_aggregate", slow)
    h._parse_startup_metrics(_week(), whole_shards=True)
    h._parse_startup_metrics(_week(), whole_shards=True)
    assert len(scans) == 1


@pytest.mark.parametrize("view", ["whole-shards", "rolling-7d", "range-ending-today"])
def test_a_miss_reads_only_the_shards_a_process_may_still_append_to(
    tmp_path: Path, panel: list[list[str]], view: str
) -> None:
    shards = _shards(tmp_path, range(0, 6))
    whole = view == "whole-shards"
    window = _week()
    if view == "range-ending-today":  # a fixed range's end is the next minute boundary
        window = h.TimeWindow(window.start, _NOW.timestamp() + 60, False)
    first = h._parse_startup_metrics(window, whole_shards=whole)
    assert sorted(sum(panel, [])) == ["40", "41", "42", "43", "44", "45"]
    assert _total(first) == 63.0

    panel.clear()
    with shards[0].open("ab") as fh:  # today's writer appends one more cycle
        fh.write(_cycle(64.0, _ns(_NOON, 1)))
    if not window.rolling:  # a minute later, so the range's end has moved
        window = window._replace(end=window.end + 60)
    span = None if whole else (h._bound_ns(window.start), window.until and h._bound_ns(window.end))
    second = h._parse_startup_metrics(window, whole_shards=whole)
    # Only today's shard is read again. A rolling window also rereads the two
    # days nearest its start (none here: its start is 7 days back).
    assert panel == [["40"]]
    assert _total(second) == 127.0
    assert second == {**h._aggregate(sorted(shards.values()), span), "shard_count": 6}


def test_a_closed_shard_that_changes_is_read_again(tmp_path: Path, panel: list[list[str]]) -> None:
    shards = _shards(tmp_path, range(0, 3))
    assert _total(h._parse_startup_metrics(_week(), whole_shards=True)) == 7.0

    panel.clear()
    with shards[2].open("ab") as fh:  # a shard dated two days ago grows after all
        fh.write(_cycle(8.0, _ns(_NOON - timedelta(days=2), 1)))
    assert _total(h._parse_startup_metrics(_week(), whole_shards=True)) == 15.0
    assert sorted(sum(panel, [])) == ["40", "41", "42"]


def test_a_closed_shard_that_cannot_be_read_is_not_kept(
    tmp_path: Path, panel: list[list[str]]
) -> None:
    shards = _shards(tmp_path, range(0, 2))
    (tmp_path / f"metrics-{(_NOON - timedelta(days=1)).date().isoformat()}-49.jsonl.gz").mkdir()
    assert _total(h._parse_startup_metrics(_week(), whole_shards=True)) == 3.0
    assert h._CLOSED is None

    panel.clear()
    with shards[0].open("ab") as fh:
        fh.write(_cycle(4.0, _ns(_NOON, 1)))
    assert _total(h._parse_startup_metrics(_week(), whole_shards=True)) == 7.0
    assert sorted(panel) == [["40"], ["41", "49"]]  # the closed ones are tried again


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX only")
def test_a_change_of_host_zone_rebuilds_the_closed_days(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, panel: list[list[str]]
) -> None:
    """The daily buckets are local days, so closed accumulators from another zone are dropped."""
    shards = _shards(tmp_path, range(0, 3))
    try:
        # POSIX zone specs, so no zone database is needed. Scoped: undoing the
        # whole monkeypatch would also undo the panel fixture's patches.
        with monkeypatch.context() as mp:
            mp.setenv("TZ", "UTC0")
            time.tzset()
            h._parse_startup_metrics(_week(), whole_shards=True)
            mp.setenv("TZ", "KIR-14")  # UTC+14: noon UTC is the next day there
            time.tzset()
            panel.clear()
            with shards[0].open("ab") as fh:
                fh.write(_cycle(8.0, _ns(_NOON, 1)))
            second = h._parse_startup_metrics(_week(), whole_shards=True)
            assert sorted(panel) == [["40"], ["41", "42"]]
            assert second == {**h._aggregate(sorted(shards.values())), "shard_count": 3}
    finally:
        time.tzset()  # the context has restored TZ


class _BrokenZoneDateTime(datetime):
    def astimezone(self, tz=None):  # type: ignore[override]
        raise OSError("broken tz database")


def test_a_broken_zone_database_still_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, panel: list[list[str]]
) -> None:
    """``_day_of`` falls back when ``astimezone()`` raises, so the zone key must too."""
    shards = _shards(tmp_path, range(0, 3))
    # By name, so this file still collects with the helper module reverted (prove.py).
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.telemetry_closed_shards.datetime", _BrokenZoneDateTime
    )
    result = h._parse_startup_metrics(_week(), whole_shards=True)
    assert result == {**h._aggregate(sorted(shards.values())), "shard_count": 3}


def test_a_rolling_window_rereads_the_two_days_its_start_can_cut(
    tmp_path: Path, panel: list[list[str]]
) -> None:
    """The start falls inside the oldest day, so that shard keeps its per-point cut."""
    _shards(tmp_path, range(0, 5))
    start = _NOON - timedelta(days=4) + timedelta(hours=1)  # after the oldest shard's point
    window = h.TimeWindow(start.timestamp(), _NOW.timestamp(), True)

    result = h._parse_startup_metrics(window)
    assert _total(result) == 1.0 + 2.0 + 4.0 + 8.0  # the 4-day-old point is cut
    assert sorted(panel) == [["40", "43", "44"], ["41", "42"]]


def test_a_closed_lifetime_total_keeps_two_samples_and_the_same_answer(
    tmp_path: Path, panel: list[list[str]]
) -> None:
    """One process's lifetime total spans yesterday's shard and today's."""
    yesterday, today = _NOON - timedelta(days=1), _NOON
    old = tmp_path / f"metrics-{yesterday.date().isoformat()}-77.jsonl.gz"
    new = tmp_path / f"metrics-{today.date().isoformat()}-77.jsonl.gz"
    # 10..14 yesterday with a drop to 3 (a restart, for the stream with no identity).
    values = [10, 11, 3, 13, 14]
    old.write_bytes(b"".join(_cycle(0.0, _ns(yesterday, i), v) for i, v in enumerate(values)))
    new.write_bytes(_cycle(0.0, _ns(today), 16.0))

    result = h._parse_startup_metrics(_week(), whole_shards=True)
    assert result == {**h._aggregate([old, new]), "shard_count": 2}
    # identity: 16 - 10; no identity: segments 11, then 3..16 banked from 10: 11 + 16 - 10
    assert _total(result, _LIFETIME) == 6.0 + 17.0
    streams = h._CLOSED[1].other_cum[_LIFETIME]
    assert sorted(len(s) for s in streams.values()) == [2, 5]


def test_closed_samples_past_the_budget_are_used_once_and_not_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, panel: list[list[str]]
) -> None:
    """A stream with no identity keeps every sample, so its entry is bounded by count."""
    yesterday = _NOON - timedelta(days=1)
    old = tmp_path / f"metrics-{yesterday.date().isoformat()}-77.jsonl.gz"
    new = tmp_path / f"metrics-{_NOON.date().isoformat()}-77.jsonl.gz"
    old.write_bytes(b"".join(_cycle(0.0, _ns(yesterday, i), 10.0 + i) for i in range(5)))
    new.write_bytes(_cycle(0.0, _ns(_NOON), 16.0))
    monkeypatch.setattr(h, "_CLOSED_MAX_SAMPLES", 6)  # 2 kept with an identity + 5 without
    copies: list[object] = []
    real = h.copy.deepcopy
    fake = types.SimpleNamespace(deepcopy=lambda x: (copies.append(x), real(x))[1])
    monkeypatch.setattr(h, "copy", fake)

    result = h._parse_startup_metrics(_week(), whole_shards=True)
    assert h._CLOSED is None
    assert copies == []
    assert result == {**h._aggregate([old, new]), "shard_count": 2}
