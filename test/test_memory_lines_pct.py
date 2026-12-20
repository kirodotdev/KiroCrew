"""The tight / critical memory lines scale with the memory agents can use.

At their shipped defaults (4.0 / 2.0 GB) the GB settings are floors under
``resource_pressure_pct`` / ``resource_critical_pct`` percent of the total; any
other GB value is used exactly, 0 stays off, ``*_pct: 0`` pins the floor, and an
unreadable total leaves the floors. Every reader takes its lines from
``resource_status.resolve_memory_lines``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from kiro_crew import resource_status
from kiro_crew import subagent as host_memory  # the facade: owner functions run on its globals
from kiro_crew.adaptive.policy import params_from_config
from kiro_crew.config.loader import KiroCrewConfig


def _cfg(**agent: object) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for key, value in agent.items():
        setattr(cfg.agent, key, value)
    return cfg


# Values in GB. Two bases per machine: the agents slice (75% of RAM, bare Linux)
# and host RAM alone (macOS, Windows, Linux before the slice exists).
@pytest.mark.parametrize(
    ("total_gb", "tight_gb", "critical_gb"),
    [
        # host RAM base
        (16, 4.0, 2.0),
        (32, 4.8, 2.0),
        (61, 9.15, 3.05),
        (100, 15.0, 5.0),
        (256, 38.4, 12.8),
        # agents-slice base: 75% of RAM on the same machines
        (12.0, 4.0, 2.0),
        (24.0, 4.0, 2.0),
        (45.75, 6.8625, 2.2875),
        (75, 11.25, 3.75),
        (192, 28.8, 9.6),
    ],
)
def test_default_lines_scale_with_the_total(
    total_gb: float, tight_gb: float, critical_gb: float
) -> None:
    lines = resource_status.resolve_memory_lines(_cfg(), total_gb)
    assert lines == pytest.approx((tight_gb, critical_gb))
    assert resource_status._resolve_thresholds(_cfg(), total_gb) == pytest.approx(lines)


@pytest.mark.parametrize("pressure_gb", [3.0, 6.0, 8.0])
def test_hand_set_pressure_is_used_exactly(pressure_gb: float) -> None:
    pressure, critical = resource_status.resolve_memory_lines(
        _cfg(resource_pressure_gb=pressure_gb), 256
    )
    assert pressure == pressure_gb
    assert critical == pytest.approx(12.8)


@pytest.mark.parametrize("critical_gb", [1.0, 3.0])
def test_hand_set_critical_is_used_exactly(critical_gb: float) -> None:
    pressure, critical = resource_status.resolve_memory_lines(
        _cfg(resource_critical_gb=critical_gb), 256
    )
    assert pressure == pytest.approx(38.4)
    assert critical == critical_gb


def test_zero_stays_off_with_the_percentage_on() -> None:
    cfg = _cfg(resource_pressure_gb=0.0, resource_critical_gb=0.0)
    assert resource_status.resolve_memory_lines(cfg, 256) == (0.0, 0.0)
    assert resource_status._classify(0.5, *resource_status._resolve_thresholds(cfg, 256)) == (
        resource_status.POSTURE_AMPLE
    )


def test_pct_zero_pins_the_floors() -> None:
    cfg = _cfg(resource_pressure_pct=0, resource_critical_pct=0)
    assert resource_status.resolve_memory_lines(cfg, 256) == (4.0, 2.0)


def test_unreadable_total_leaves_the_floors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resource_status.resolve_memory_lines(_cfg(), -1.0) == (4.0, 2.0)
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: -1.0)
    assert resource_status.resolve_memory_lines(_cfg()) == (4.0, 2.0)


def test_total_is_not_read_when_nothing_scales(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail() -> float:
        raise AssertionError("total read although no line scales")

    monkeypatch.setattr(resource_status, "_read_agent_total_gb", _fail)
    cfg = _cfg(resource_pressure_gb=6.0, resource_critical_gb=3.0)
    assert resource_status.resolve_memory_lines(cfg) == (6.0, 3.0)


def test_hand_set_pressure_below_scaled_critical_clamps() -> None:
    cfg = _cfg(resource_pressure_gb=3.0)
    assert resource_status.resolve_memory_lines(cfg, 256) == pytest.approx((3.0, 12.8))
    assert resource_status._resolve_thresholds(cfg, 256) == (3.0, 3.0)


def test_no_config_scales_like_the_defaults() -> None:
    assert resource_status.resolve_memory_lines(None, 100) == pytest.approx((15.0, 5.0))


def test_decisions_follow_the_scaled_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """20 GB free is ample under the 4 GB floor and tight under 15% of 256 GB."""
    assert resource_status.prewarm_allowance(20.0, _cfg()) == resource_status.PREWARM_MAX_LIVE
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 256.0)
    assert resource_status.prewarm_allowance(20.0, _cfg()) == 1
    assert resource_status.prewarm_allowance(10.0, _cfg()) == 0


@pytest.mark.parametrize(("free_gb", "low"), [(4, True), (6, False)])
def test_scaled_posture_line_does_not_apply_to_gateway_cap_or_remote_workspace(
    monkeypatch: pytest.MonkeyPatch, free_gb: int, low: bool
) -> None:
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 80.0)
    monkeypatch.setattr(resource_status, "_read_posture_available_gb", lambda *_: 20.0)
    monkeypatch.setattr(resource_status, "_read_load_per_cpu", lambda _: None)
    monkeypatch.setattr(resource_status, "_memory_limit_out_of_view", lambda: False)
    monkeypatch.setattr(resource_status, "_read_agent_slice_tasks", lambda: (-1, -1, -1))
    monkeypatch.setattr(resource_status, "read_memory_pressure_level", lambda: None)
    read_cap = mock.Mock(return_value=resource_status.GatewayCap(32, free_gb))
    monkeypatch.setattr(resource_status, "_read_gateway_cap", read_cap)

    status = resource_status.probe(_cfg())

    assert status.pressure_gb == 12.0
    assert status.gateway_cap_low is low
    summary = "\n".join(status.summary_lines())
    assert "tight ≤ 12 GB" in summary
    assert ("— LOW" in summary) is low
    remote = status.context_line(remote=True, workspace_memory=(free_gb * 1024**3, 32 * 1024**3))
    assert ("remote workspace machine is tight" in remote) is low
    read_cap.assert_called_once_with(4.0)


def test_adaptive_policy_agrees_with_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 256.0)
    cfg = _cfg(resource_pressure_gb=3.0)  # tight hand-set below the scaled critical
    thresholds = params_from_config(cfg, exec_ceiling=4).thresholds
    assert thresholds.mem_pressure_mb == pytest.approx(3.0 * 1024)
    # unclamped: the gate still pauses at the scaled critical line
    assert thresholds.mem_critical_mb == pytest.approx(12.8 * 1024)


def test_container_limit_notice_reads_the_resolved_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from kiro_crew import resource_status_container_limit as notice
    from kiro_crew import subagent

    # A 3 GiB limit is the total; 5% of it is under the 2 GB floor, so the floor
    # is the line and the limit is above it: no warning.
    monkeypatch.setattr(subagent, "_container_cgroup_reading", lambda **_: (3 * 1024**3, 1.0))
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 3.0)
    with caplog.at_level(logging.WARNING, logger=notice.__name__):
        notice.warn_container_limit_at_critical(_cfg())
    assert [r for r in caplog.records if r.name == notice.__name__] == []
    # A hand-set 4 GB critical is at or over the 3 GiB limit: one warning.
    with caplog.at_level(logging.WARNING, logger=notice.__name__):
        notice.warn_container_limit_at_critical(_cfg(resource_critical_gb=4.0))
    assert len([r for r in caplog.records if r.name == notice.__name__]) == 1


# ── the total ────────────────────────────────────────────────────────────────


def _stub_totals(
    monkeypatch: pytest.MonkeyPatch,
    *,
    host_mib: int,
    limit_bytes: int | None,
    slice_gb: float,
    linux: bool = True,
) -> None:
    monkeypatch.setattr(host_memory.platform_compat, "IS_LINUX", linux)
    monkeypatch.setattr(host_memory.platform_compat, "host_total_mib", lambda: host_mib)
    monkeypatch.setattr(host_memory, "_container_cgroup_reading", lambda **_: (limit_bytes, 1.0))
    monkeypatch.setattr(host_memory, "_agents_slice_ceiling_gb", lambda: slice_gb)


@pytest.mark.parametrize(
    ("host_mib", "limit_bytes", "slice_gb", "expected"),
    [
        (61 * 1024, None, 48.8, 48.8),  # bare host with the slice
        (61 * 1024, None, -1.0, 61.0),  # before the slice exists
        (61 * 1024, 8 * 1024**3, 48.8, 8.0),  # a container limit binds
        (0, None, -1.0, -1.0),  # nothing readable
    ],
)
def test_total_is_the_smallest_readable(
    monkeypatch: pytest.MonkeyPatch,
    host_mib: int,
    limit_bytes: int | None,
    slice_gb: float,
    expected: float,
) -> None:
    _stub_totals(monkeypatch, host_mib=host_mib, limit_bytes=limit_bytes, slice_gb=slice_gb)
    assert host_memory._read_agent_memory_total_gb() == pytest.approx(expected)


def test_total_off_linux_is_host_ram(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_totals(monkeypatch, host_mib=32 * 1024, limit_bytes=1024**3, slice_gb=1.0, linux=False)
    assert host_memory._read_agent_memory_total_gb() == 32.0


def test_total_read_leaves_the_spawn_gate_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    def _reading(**_: object) -> tuple[int, float]:
        host_memory._memory_check_cause.value = "cgroup usage unreadable"
        return 8 * 1024**3, 0.0

    _stub_totals(monkeypatch, host_mib=61 * 1024, limit_bytes=None, slice_gb=-1.0)
    monkeypatch.setattr(host_memory, "_container_cgroup_reading", _reading)
    host_memory._memory_check_cause.value = "earlier"
    host_memory._read_agent_memory_total_gb()
    assert host_memory.pop_memory_check_cause() == "earlier"


def test_agents_slice_ceiling_is_the_smallest_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pod's 32 GB child slice bounds its agents under a 96 GB shared slice."""
    child, shared = tmp_path / "child", tmp_path / "shared"
    child.mkdir()
    shared.mkdir()
    (child / "memory.max").write_text(str(32 * 1024**3))
    (shared / "memory.high").write_text(str(96 * 1024**3))
    (shared / "memory.max").write_text("max")
    monkeypatch.setattr(host_memory, "_agents_slice_levels", lambda: [child, shared])
    assert host_memory._agents_slice_ceiling_gb() == 32.0
    monkeypatch.setattr(host_memory, "_agents_slice_levels", lambda: [])
    assert host_memory._agents_slice_ceiling_gb() == -1.0


# ── config ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("stored", "loaded"), [(15, 15), (80, 50), (-3, 0), ("x", 15)])
def test_pct_keys_load_clamped(tmp_path: Path, stored: object, loaded: int) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"agent": {"resource_pressure_pct": stored}}), encoding="utf-8")
    with mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        cfg = KiroCrewConfig.load()
    assert cfg.agent.resource_pressure_pct == loaded
    assert cfg.agent.resource_critical_pct == 5


def test_duck_typed_config_without_pct_keys_scales() -> None:
    cfg = SimpleNamespace(agent=SimpleNamespace(resource_pressure_gb=4.0, resource_critical_gb=2.0))
    assert resource_status.resolve_memory_lines(cfg, 100) == pytest.approx((15.0, 5.0))
