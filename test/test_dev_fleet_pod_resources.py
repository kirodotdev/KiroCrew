"""Unit tests for the Dev Fleet per-pod system-resource readout.

Everything is injected: no real ``systemctl``, no real ``du``, no network, and
no writes. The readout is the ``usage`` on each ``pod ls --json --usage`` row the fleet
build hands in (the CLI's one ``systemctl --user show``), so rows, unit names and pod
homes are given here as plain values, and these run identically on any platform and
exercise the readout / CPU-delta / TTL-cache / absent-off-Linux contracts.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.apps.builtins.dev_fleet import fleet_state, pod_cli, runtime

# Pod HOME values are opaque (the listing's ``home``), but built from the temp dir
# so no path in this file is impossible on Windows.
_TMP = tempfile.gettempdir()
_HOME_ALPHA = os.path.join(_TMP, "kc-pods", "alpha")

_UNIT_A = "kirocrew-pod@alpha.service"

#: Two readouts as the pinned CLI prints them: alpha's accounting is on, beta's is off
#: and it has no ``MemoryMax``, so the CLI prints those fields null.
_ALPHA = {
    "memory_current": 652242944,
    "memory_max": 4294967296,
    "cpu_usage_nsec": 430854771000,
    "tasks_current": 108,
    "invocation_id": "aaa",
}
_BETA = {
    "memory_current": None,
    "memory_max": None,
    "cpu_usage_nsec": None,
    "tasks_current": 3,
    "invocation_id": "bbb",
}


def _units(*names: str) -> dict[str, str]:
    """Running pod name -> its unit, as the ``pod ls --json`` rows name it."""
    return {name: f"kirocrew-pod@{name}.service" for name in names}


def _rows(**usage) -> dict[str, dict]:
    """The listing's rows by name, each carrying the ``usage`` given for it."""
    return {name: {"name": name, "usage": readout} for name, readout in usage.items()}


@pytest.fixture(autouse=True)
def _reset_module_state():
    """Isolate the module-level CPU/home caches between tests."""
    fleet_state._POD_CPU_SAMPLES.clear()
    fleet_state._POD_HOME_SIZE_CACHE.clear()
    yield
    fleet_state._POD_CPU_SAMPLES.clear()
    fleet_state._POD_HOME_SIZE_CACHE.clear()


def test_a_usage_count_is_a_non_negative_int_or_none():
    assert fleet_state._usage_count(652242944) == 652242944
    assert fleet_state._usage_count(0) == 0
    for not_a_count in (None, -1, True, False, 1.5, "7", [], {}):
        assert fleet_state._usage_count(not_a_count) is None, not_a_count


def test_resources_read_two_pods():
    out = fleet_state._pod_resources(_units("alpha", "beta"), _rows(alpha=_ALPHA, beta=_BETA))

    assert out["alpha"] == {
        "mem_current": 652242944,
        "mem_max": 4294967296,
        "cpu_pct": None,  # first sample -> null, never a fake 0
        "tasks": 108,
        "home_bytes": None,  # the caller's `du`
    }
    # Accounting off and no ceiling: absent, never a fabricated number.
    assert out["beta"] == {
        "mem_current": None,
        "mem_max": None,
        "cpu_pct": None,
        "tasks": 3,
        "home_bytes": None,
    }


def test_a_pod_with_no_readout_has_no_entry():
    """``usage`` null (macOS, Windows, a failed query) or missing leaves the pod absent,
    and a pod the listing has no row for is never filled with another pod's figures."""
    rows = {"alpha": {"name": "alpha", "usage": _ALPHA}, "beta": {"name": "beta", "usage": None}}
    rows["gamma"] = {"name": "gamma"}
    out = fleet_state._pod_resources(_units("alpha", "beta", "gamma", "delta"), rows)

    assert set(out) == {"alpha"}
    assert out["alpha"]["mem_current"] == 652242944


def test_a_readout_of_another_shape_is_no_measurement():
    weird = {
        "memory_current": "652242944",
        "memory_max": -1,
        "cpu_usage_nsec": True,
        "tasks_current": 2.0,
        "invocation_id": 7,
    }
    [entry] = fleet_state._pod_resources(_units("alpha"), _rows(alpha=weird)).values()

    assert entry == {
        "mem_current": None,
        "mem_max": None,
        "cpu_pct": None,
        "tasks": None,
        "home_bytes": None,
    }
    assert _UNIT_A not in fleet_state._POD_CPU_SAMPLES


def test_resources_measure_cpu_across_two_refreshes(monkeypatch):
    """Two listings of one invocation give a CPU percentage; the first gives none."""
    clock = iter([100.0, 102.0])
    monkeypatch.setattr(fleet_state, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    first = {**_ALPHA, "cpu_usage_nsec": 1_000_000_000}
    second = {**_ALPHA, "cpu_usage_nsec": 2_000_000_000}

    readings = [
        fleet_state._pod_resources(_units("alpha"), _rows(alpha=usage))["alpha"]["cpu_pct"]
        for usage in (first, second)
    ]

    assert readings == [None, 50.0]


def test_home_size_cache_drops_pods_that_stopped():
    """A worktree evicted mid-TTL must stop contributing its cached size.

    The cache is pruned against the same liveness signal as the CPU samples, so
    a removed pod is not summed into the fleet total.
    """
    fleet_state._POD_HOME_SIZE_CACHE[_UNIT_A] = (1.0, 111)
    fleet_state._POD_HOME_SIZE_CACHE["kirocrew-pod@evicted.service"] = (1.0, 999)
    fleet_state._POD_CPU_SAMPLES["kirocrew-pod@evicted.service"] = (1.0, 5, "aaa")
    fleet_state._pod_resources(_units("alpha", "beta"), _rows(alpha=_ALPHA, beta=None))
    assert _UNIT_A in fleet_state._POD_HOME_SIZE_CACHE
    assert "kirocrew-pod@evicted.service" not in fleet_state._POD_HOME_SIZE_CACHE
    assert "kirocrew-pod@evicted.service" not in fleet_state._POD_CPU_SAMPLES


def test_resources_empty_running_set_short_circuits():
    assert fleet_state._pod_resources({}, _rows(alpha=_ALPHA)) == {}


# CPU delta: null on first sample, correct % on the second
def test_cpu_percent_null_then_pct():
    unit = "kirocrew-pod@alpha.service"
    # First observation at t=100.0 (1.0s cpu) -> null (no prior sample).
    assert fleet_state._cpu_percent(unit, 1_000_000_000, "", 100.0) is None
    # Second observation 2 wall-seconds later, +1.0 cpu-second -> 50.0%.
    assert fleet_state._cpu_percent(unit, 2_000_000_000, "", 102.0) == 50.0


def test_cpu_percent_absent_when_the_counter_has_no_value():
    """The CLI prints ``cpu_usage_nsec`` null while CPU accounting is off."""
    unit = "kirocrew-pod@x.service"
    assert fleet_state._cpu_percent(unit, 5, "", 1.0) is None
    assert fleet_state._cpu_percent(unit, None, "", 2.0) is None
    # Accounting-off must not leave a stale sample that fakes a later delta.
    assert unit not in fleet_state._POD_CPU_SAMPLES


def test_cpu_percent_null_on_counter_reset():
    unit = "kirocrew-pod@y.service"
    assert fleet_state._cpu_percent(unit, 500, "", 10.0) is None
    # Counter went backwards (unit restarted) -> null, not a negative %.
    assert fleet_state._cpu_percent(unit, 100, "", 12.0) is None


def test_cpu_percent_null_across_a_fast_restart():
    """A restart must not be read as one continuous counter.

    The backwards-counter guard misses a fast restart that already burned past
    the old total; only the invocation id makes the restart unambiguous.
    """
    unit = "kirocrew-pod@z.service"
    assert fleet_state._cpu_percent(unit, 1_000_000_000, "aaa", 100.0) is None
    # Restarted (new invocation) AND already past the old total, so the delta is
    # positive -- the guard that would catch a backwards counter does not fire.
    assert fleet_state._cpu_percent(unit, 3_000_000_000, "bbb", 102.0) is None
    # The new invocation's own next sample is comparable again.
    assert fleet_state._cpu_percent(unit, 4_000_000_000, "bbb", 104.0) == 50.0


def test_empty_running_set_clears_stale_caches():
    """No pods running is liveness information, not a reason to skip pruning.

    Otherwise a stale home size keeps feeding the fleet total and a stale CPU
    sample is compared against a restarted pod's counter.
    """
    fleet_state._POD_CPU_SAMPLES["kirocrew-pod@gone.service"] = (1.0, 5, "aaa")
    fleet_state._POD_HOME_SIZE_CACHE["kirocrew-pod@gone.service"] = (1.0, 999)
    assert fleet_state._pod_resources({}, {}) == {}
    assert fleet_state._POD_CPU_SAMPLES == {}
    assert fleet_state._POD_HOME_SIZE_CACHE == {}


# Home-size cache is not recomputed within its TTL
@pytest.mark.asyncio
async def test_home_size_cached_within_ttl(monkeypatch):
    calls = {"n": 0, "argv": None}

    async def _fake_run_cmd(argv, **kw):
        calls["n"] += 1
        calls["argv"] = argv
        return 0, f"123456\t{_HOME_ALPHA}\n", ""

    monkeypatch.setattr(runtime, "_run_cmd", _fake_run_cmd)

    unit = "kirocrew-pod@alpha.service"
    # t=1000: first call runs du.
    monkeypatch.setattr(runtime, "_trusted_bin", lambda name: "/usr/bin/du")
    assert await fleet_state._pod_home_size(_HOME_ALPHA, unit, 1000.0) == 123456
    assert calls["n"] == 1
    # t=1000+30 (< TTL 60): served from cache, du NOT re-run.
    assert await fleet_state._pod_home_size(_HOME_ALPHA, unit, 1030.0) == 123456
    assert calls["n"] == 1
    # t=1000+61 (> TTL): recomputed.
    assert await fleet_state._pod_home_size(_HOME_ALPHA, unit, 1061.0) == 123456
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_home_size_goes_through_the_routed_chokepoint(monkeypatch):
    """The `du` must be issued via `_run_cmd`, not a bare subprocess.

    `_run_cmd` vets the binary instead of trusting the service PATH (which leads
    with agent-writable directories), pins the child's PATH and encoding, and
    keeps the spawn inside the sandbox chokepoint the spawn audit requires.
    """
    seen = {}

    async def _fake_run_cmd(argv, **kw):
        seen["argv"] = argv
        return 0, "1\t.\n", ""

    monkeypatch.setattr(runtime, "_run_cmd", _fake_run_cmd)
    monkeypatch.setattr(runtime, "_trusted_bin", lambda name: "/usr/bin/du")
    raw = MagicMock()
    monkeypatch.setattr(subprocess, "run", raw)
    await fleet_state._pod_home_size(_HOME_ALPHA, "kirocrew-pod@alpha.service", 1.0)
    # Routed by NAME -- `_run_cmd` resolves and vets it; the caller never picks
    # the binary path itself.
    assert seen["argv"][0] == "du"
    assert str(_HOME_ALPHA) in seen["argv"][-1]
    raw.assert_not_called()


@pytest.mark.asyncio
async def test_home_size_failure_is_none(monkeypatch):

    async def _fail(argv, **kw):
        return 1, "", "err"

    monkeypatch.setattr(runtime, "_run_cmd", _fail)
    assert await fleet_state._pod_home_size(_HOME_ALPHA, "kirocrew-pod@alpha.service", 1.0) is None


def test_orphan_count():
    """The header counts the homes nothing uses, the ones ``pod prune`` reclaims."""
    rows = (
        {"name": "dead1", "home": "/p/dead1", "age": 9, "unused": True},
        {"name": "dead2", "home": "/p/dead2", "age": None, "unused": True},
        {"name": "busy", "home": "/p/busy", "age": 1, "unused": False},
    )
    assert fleet_state._orphan_count(pod_cli.PodListing({}, rows)) == 2

    # Homes that could not be listed, or no listing at all, are unknown, never 0.
    assert fleet_state._orphan_count(pod_cli.PodListing({}, None)) is None
    assert fleet_state._orphan_count(None) is None


@pytest.mark.asyncio
async def test_home_size_with_no_home_named_is_none(monkeypatch):
    """A row that names no home measures nothing, and runs no ``du``."""
    run = MagicMock()
    monkeypatch.setattr(runtime, "_run_cmd", run)
    assert await fleet_state._pod_home_size("", "kirocrew-pod@alpha.service", 1.0) is None
    run.assert_not_called()
