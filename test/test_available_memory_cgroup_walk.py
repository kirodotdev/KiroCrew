"""One available-memory probe on Linux reads the cgroup headroom once.

``check_memory_available`` already takes the tighter of ``/proc/meminfo`` and
the cgroup headroom, so ``_available_memory_gb`` must return that figure rather
than walk the cgroup tree a second time to clamp it again.
"""

from __future__ import annotations

import io

import pytest

import kiro_crew.subagent as sub

HOST_GB = 100.0


@pytest.fixture
def cgroup_reads(monkeypatch):
    """The Linux branch on any host: 100 GB in /proc/meminfo, a counted cgroup headroom.

    The readers run in ``kiro_crew.subagent``'s namespace, so the stand-ins go there.
    """
    monkeypatch.setattr(sub.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(sub.platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(sub.platform_compat, "IS_WINDOWS", False)
    real_open = open
    inputs = {"headroom_gb": 0.5, "meminfo_readable": True}

    def meminfo_open(path, *args, **kwargs):
        if path == "/proc/meminfo":
            if not inputs["meminfo_readable"]:
                raise PermissionError(path)
            return io.StringIO(f"MemAvailable: {int(HOST_GB * 1024 * 1024)} kB\n")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sub, "open", meminfo_open, raising=False)
    reads: list[bool] = []

    def counting(*, measured_only: bool = False) -> float:
        reads.append(measured_only)
        return inputs["headroom_gb"]

    monkeypatch.setattr(sub, "_cgroup_available_gb", counting)
    return reads, inputs


@pytest.mark.parametrize("measured_only", [False, True])
def test_one_probe_reads_the_cgroup_headroom_once(cgroup_reads, measured_only):
    reads, _ = cgroup_reads
    assert sub._available_memory_gb(measured_only=measured_only) == 0.5
    assert reads == [measured_only], (
        f"one available-memory probe walked the cgroup tree {len(reads)} times "
        f"(measured_only={measured_only})"
    )


@pytest.mark.parametrize(("headroom_gb", "want"), [(0.5, 0.5), (0.0, 0.0), (-1.0, HOST_GB)])
def test_the_probe_answers_the_tighter_reading(cgroup_reads, headroom_gb, want):
    _, inputs = cgroup_reads
    inputs["headroom_gb"] = headroom_gb
    assert sub.check_memory_available(min_gb=0.0)[1] == want
    assert sub._available_memory_gb() == want


@pytest.mark.parametrize(("headroom_gb", "want"), [(0.5, 0.5), (-1.0, -1.0)])
def test_unreadable_meminfo_leaves_the_cgroup_reading(cgroup_reads, headroom_gb, want):
    _, inputs = cgroup_reads
    inputs.update(headroom_gb=headroom_gb, meminfo_readable=False)
    assert sub._available_memory_gb() == want
