"""Every CPU-derived size follows a cgroup v2 ``cpu.max`` quota, as the start gate does.

A CFS quota (``docker --cpus``, a Kubernetes CPU limit, systemd ``CPUQuota=``) sets
no affinity mask, so a sizer that reads only the affinity count sees every host
CPU. The embedding default, the STT Auto count (engine and settings page), the
xdist auto workers and the recall children cap the count they read through
``session_start_sizing.quota_capped_cpus``. These tests build a scratch cgroup
tree with a real ``cpu.max`` file, point the shared mountinfo walk at it and drop
the process's pinned host reading so it is read again from that tree.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.embeddings as embeddings_mod
from kiro_crew import recall_pool_v2 as rp2
from kiro_crew import resource_status as rs
from kiro_crew import session_start_sizing as sss
from kiro_crew import subagent
from kiro_crew.dashboard.handlers import core_stt_settings
from kiro_crew.stt import engine as engine_mod

_HOST_CPUS = 64
_TWO_CPU_QUOTA = "200000 100000"


def _host(
    monkeypatch, tmp_path: Path, cpu_max: str | None, *, affinity: int = _HOST_CPUS, unit: str = ""
) -> Path:
    """Report *affinity* CPUs on a 64-CPU host; *cpu_max* sits on the gateway's cgroup.

    With no *unit* the gateway's cgroup is the namespace root, as in a container;
    a *unit* places it in that child of the root, as a systemd service.
    """
    monkeypatch.setattr(os, "cpu_count", lambda: _HOST_CPUS)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(affinity)), raising=False)
    leaf = tmp_path / unit if unit else tmp_path
    leaf.mkdir(exist_ok=True)
    if cpu_max is not None:
        (leaf / "cpu.max").write_text(cpu_max + "\n", encoding="utf-8")
    monkeypatch.setattr(subagent, "_cgroup_memory_roots", lambda: [(leaf, tmp_path, True)])
    monkeypatch.setattr(sss, "_host_cached", None)
    monkeypatch.setattr(embeddings_mod, "_read_memory_config", lambda: {})
    monkeypatch.delenv(engine_mod.THREADS_ENV, raising=False)
    monkeypatch.setattr(rp2, "MAX_CHILDREN", None)
    return leaf


def _xdist_workers() -> str:
    env: dict[str, str] = {}
    with (
        patch.object(rs, "_xdist_cap_config", return_value=-1),
        patch.object(rs, "_resolve_xdist_per_worker_gb", return_value=1.0),
        patch.object(rs, "_read_available_gb", return_value=1000.0),
    ):
        rs.inject_xdist_auto_cap(env)
    return env[rs.XDIST_AUTO_ENV]


def _sizes() -> dict[str, object]:
    return {
        "embed": embeddings_mod._embed_threads(),
        "stt": engine_mod.thread_count(engine_mod.THREADS_AUTO, environ={}),
        "xdist": _xdist_workers(),
        "recall": rp2._max_children(),
    }


#: What each sizer answers on a 64-CPU host with no quota, as on main.
_UNCAPPED = {"embed": 6, "stt": 16, "xdist": "64", "recall": 8}


def test_a_two_cpu_quota_caps_every_sizer(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, _TWO_CPU_QUOTA)
    assert _sizes() == {"embed": 1, "stt": 1, "xdist": "2", "recall": 2}


def test_the_settings_page_auto_value_follows_the_quota(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, "800000 100000")
    monkeypatch.setenv(core_stt_settings.STT_THREADS_ENV, "auto")
    assert core_stt_settings._stt_threads_env() == "4"
    assert engine_mod.thread_count(engine_mod.THREADS_AUTO) == 4


@pytest.mark.parametrize(
    "cpu_max", [pytest.param("max 100000", id="no-quota"), pytest.param(None, id="no-file")]
)
def test_no_quota_answers_as_before(monkeypatch, tmp_path: Path, cpu_max: str | None) -> None:
    _host(monkeypatch, tmp_path, cpu_max)
    assert _sizes() == _UNCAPPED


def test_an_unreadable_cgroup_walk_answers_as_before(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, _TWO_CPU_QUOTA)

    def _fail() -> list:
        raise OSError("no mountinfo")

    monkeypatch.setattr(subagent, "_cgroup_memory_roots", _fail)
    assert _sizes() == _UNCAPPED


def test_a_quota_above_the_host_changes_nothing(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, "10000000 100000")
    assert _sizes() == _UNCAPPED


def test_a_fractional_quota_rounds_down_but_never_to_zero(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, "50000 100000")
    assert _sizes() == {"embed": 1, "stt": 1, "xdist": "1", "recall": 1}


def test_affinity_below_the_quota_still_binds(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, "3200000 100000", affinity=4)
    sizes = _sizes()
    assert sizes["stt"] == 2 and sizes["embed"] == 3 and sizes["xdist"] == "4"
    assert sizes["recall"] == 4


@pytest.mark.parametrize(
    ("cores", "children"),
    [(1, 1), (2, 2), (4, 4), (8, 8), (16, 8), (None, 1)],
    ids=["1-core", "2-cores", "4-cores", "8-cores", "16-cores", "unknown"],
)
def test_the_recall_cap_is_one_child_per_core_up_to_eight(
    monkeypatch, cores: int | None, children: int
) -> None:
    monkeypatch.setattr(rp2, "MAX_CHILDREN", None)
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    monkeypatch.setattr(sss, "quota_capped_cpus", lambda cpus: cpus)
    assert rp2._max_children() == children


def test_the_recall_cap_counts_the_cores_the_process_is_pinned_to(monkeypatch) -> None:
    monkeypatch.setattr(rp2, "MAX_CHILDREN", None)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0, 1, 2, 3}, raising=False)
    monkeypatch.setattr(sss, "quota_capped_cpus", lambda cpus: cpus)
    assert rp2._max_children() == 4


def test_an_explicit_setting_keeps_its_affinity_clamp(monkeypatch, tmp_path: Path) -> None:
    _host(monkeypatch, tmp_path, _TWO_CPU_QUOTA)
    monkeypatch.setattr(embeddings_mod, "_read_memory_config", lambda: {"embedding_threads": 8})
    assert embeddings_mod._embed_threads() == 8
    assert engine_mod.thread_count(12, environ={}) == 12
    monkeypatch.setattr(rp2, "MAX_CHILDREN", 3)
    assert rp2._max_children() == 3


def test_a_quota_on_the_gateway_unit_leaves_agent_children_alone(
    monkeypatch, tmp_path: Path
) -> None:
    """Agent children run in the agents slice, which a quota on the gateway unit misses."""
    _host(monkeypatch, tmp_path, _TWO_CPU_QUOTA, unit="gateway.service")
    assert _sizes() == {"embed": 1, "stt": 1, "xdist": "64", "recall": 2}
    (tmp_path / "cpu.max").write_text("300000 100000\n", encoding="utf-8")
    assert _xdist_workers() == "3"
