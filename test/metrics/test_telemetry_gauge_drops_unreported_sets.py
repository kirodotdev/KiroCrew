"""A gauge's "latest" breakdown holds only what its process still reports.

An observable gauge's callback reports one observation per attribute set it has
a reading for: after the person switches dictation from ``local`` to ``codex``,
the next cycle carries ``{stt, codex}`` and not ``{stt, local}``, so the panel's
gauge row lists the new provider only, while the headline ``latest`` keeps its
rule. One test records a cycle through a real ``MeterProvider``; the others write
the same line shape with explicit cycle timestamps, never the wall clock.
"""

from __future__ import annotations

import json
from pathlib import Path

from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from kiro_crew.dashboard.handlers.telemetry import _aggregate
from kiro_crew.metrics.inventory_gauges import GAUGE_VOICE_PROVIDER
from kiro_crew.metrics.mcp_gateway_gauges import GAUGE_BACKENDS_LIVE, GAUGE_BACKENDS_RSS
from kiro_crew.testing.ids import unallocatable_pids

_PID, _OTHER_PID = unallocatable_pids(2)
_CYCLE_NS = 60_000_000_000


def _shard(tmp_path: Path, name: str, cycles: list[dict[str, float]], pid: int = _PID) -> Path:
    """One export line per cycle; a cycle maps ``"k=v,k2=v2"`` attributes to a value."""
    lines = []
    for i, cycle in enumerate(cycles, start=1):
        points = [
            {
                "attributes": dict(pair.split("=") for pair in attrs.split(",")),
                "time_unix_nano": i * _CYCLE_NS,
                "value": value,
            }
            for attrs, value in cycle.items()
        ]
        metric = {"name": name, "data": {"data_points": points}}
        lines.append(json.dumps({"resource_metrics": [{"scope_metrics": [{"metrics": [metric]}]}]}))
    tmp_path.mkdir(exist_ok=True)
    p = tmp_path / f"metrics-2026-12-07-{pid}.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _gauge(shards: list[Path], name: str) -> dict:
    (row,) = [o for o in _aggregate(shards)["other"] if o["name"] == name]
    assert row["kind"] == "gauge"
    return row


def test_one_recorded_cycle_keeps_every_set_it_reported(tmp_path: Path) -> None:
    reader = InMemoryMetricReader()
    mp = MeterProvider(metric_readers=[reader])

    def _cb(_options):
        for kind, provider in (("stt", "local"), ("tts", "system")):
            yield Observation(1, attributes={"kind": kind, "provider": provider})

    mp.get_meter("t").create_observable_gauge(GAUGE_VOICE_PROVIDER, callbacks=[_cb], unit="1")
    p = tmp_path / f"metrics-2026-12-07-{_PID}.jsonl"
    p.write_text(reader.get_metrics_data().to_json(indent=None) + "\n", encoding="utf-8")
    row = _gauge([p], GAUGE_VOICE_PROVIDER)
    assert row["by_attr"] == {"kind=stt,provider=local": 1, "kind=tts,provider=system": 1}


def test_a_switched_provider_is_not_still_reported_as_selected(tmp_path: Path) -> None:
    switch = [
        {"kind=stt,provider=local": 1, "kind=tts,provider=system": 1},
        {"kind=stt,provider=codex": 1, "kind=tts,provider=system": 1},
    ]
    row = _gauge([_shard(tmp_path, GAUGE_VOICE_PROVIDER, switch)], GAUGE_VOICE_PROVIDER)
    assert row["by_attr"] == {"kind=stt,provider=codex": 1, "kind=tts,provider=system": 1}


def test_a_provider_switched_back_reads_as_the_one_selected(tmp_path: Path) -> None:
    cycles = [{"kind=stt,provider=local": 1}, {"kind=stt,provider=codex": 1}]
    cycles.append(cycles[0])
    row = _gauge([_shard(tmp_path, GAUGE_VOICE_PROVIDER, cycles)], GAUGE_VOICE_PROVIDER)
    assert row["by_attr"] == {"kind=stt,provider=local": 1}


def test_a_backend_class_that_exits_leaves_the_breakdown_until_it_returns(tmp_path: Path) -> None:
    # The gateway publishes ``other`` only while it has a live backend.
    idle = {"class=first_party": 2.0, "class=third_party": 0.0}
    cycles = [{**idle, "class=other": 1.0}, idle]
    row = _gauge([_shard(tmp_path / "a", GAUGE_BACKENDS_LIVE, cycles)], GAUGE_BACKENDS_LIVE)
    assert row["by_attr"] == idle
    cycles.append(cycles[0])
    row = _gauge([_shard(tmp_path / "b", GAUGE_BACKENDS_LIVE, cycles)], GAUGE_BACKENDS_LIVE)
    assert row["by_attr"] == cycles[0]


def test_a_class_whose_backends_could_not_be_measured_reads_as_a_gap(tmp_path: Path) -> None:
    # The gateway leaves such a class out of the RSS cycle rather than send 0.
    cycles = [
        {"class=first_party": 9.0e7, "class=third_party": 3.0e8},
        {"class=first_party": 9.1e7},
    ]
    row = _gauge([_shard(tmp_path, GAUGE_BACKENDS_RSS, cycles)], GAUGE_BACKENDS_RSS)
    assert (row["latest"], row["by_attr"]) == (9.1e7, {"class=first_party": 9.1e7})


def test_a_gauge_missing_from_the_newest_cycle_keeps_its_last_cycle(tmp_path: Path) -> None:
    # The voice callback failed on the newest cycle while another gauge reported.
    voice = _shard(tmp_path / "a", GAUGE_VOICE_PROVIDER, [{"kind=stt,provider=codex": 1}])
    live = _shard(tmp_path / "b", GAUGE_BACKENDS_LIVE, [{"class=other": 1.0}] * 2)
    row = _gauge([voice, live], GAUGE_VOICE_PROVIDER)
    assert row["by_attr"] == {"kind=stt,provider=codex": 1}


def test_a_gauge_with_one_attribute_set_keeps_its_newest_value(tmp_path: Path) -> None:
    cycles = [{"class=first_party": 2.0}, {"class=first_party": 3.0}]
    row = _gauge([_shard(tmp_path, GAUGE_BACKENDS_RSS, cycles)], GAUGE_BACKENDS_RSS)
    assert (row["latest"], row["by_attr"]) == (3.0, {"class=first_party": 3.0})


def test_each_process_keeps_its_own_newest_cycle(tmp_path: Path) -> None:
    # A gateway restart: the old process switched once, then the new one did.
    old = [{"kind=stt,provider=local": 1}, {"kind=stt,provider=apple": 1}]
    new = [{"kind=stt,provider=apple": 1}, {"kind=stt,provider=codex": 1}]
    shards = [
        _shard(tmp_path, GAUGE_VOICE_PROVIDER, old),
        _shard(tmp_path, GAUGE_VOICE_PROVIDER, new, pid=_OTHER_PID),
    ]
    row = _gauge(shards, GAUGE_VOICE_PROVIDER)
    assert row["by_attr"] == {
        f"pid={_PID},kind=stt,provider=apple": 1,
        f"pid={_OTHER_PID},kind=stt,provider=codex": 1,
    }
