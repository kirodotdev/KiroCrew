"""Main's own tests for ``test_subagent_cost.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

import kiro_crew.subagent as subagent
import kiro_crew.subagent_cost as sc
from kiro_crew.config.sections import AgentConfig


@pytest.fixture
def cost_log(tmp_path, monkeypatch):
    """Redirect the cost log to a temp file."""
    p = tmp_path / "subagents" / "cost_samples.jsonl"
    monkeypatch.setattr(sc, "_cost_log_path", lambda: p)
    return p


def _seed(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


# --- append ----------------------------------------------------------------


# --- read_cap_costs --------------------------------------------------------


def _heavy_agent_window(heavy: int) -> list[dict]:
    """One agent with *heavy* 22 GB build runs in 50, three agents at ~2 GB."""
    recs = [{"agent": "builder", "mem_gb": 22.0, "cpu_cores": 1.0} for _ in range(heavy)]
    recs += [{"agent": "builder", "mem_gb": 2.0, "cpu_cores": 1.0} for _ in range(50 - heavy)]
    for name, gb in (("kirocrew", 1.9), ("kirocrew-lite", 2.0), ("reviewer", 2.1)):
        recs += [{"agent": name, "mem_gb": gb, "cpu_cores": 0.5} for _ in range(10)]
    return recs


@pytest.mark.parametrize(
    ("heavy", "heavy_peak", "mem_term"), [(5, 4.0, 64), (6, 22.0, 55), (7, 22.0, 55)]
)
def test_auto_cap_prices_slots_at_a_typical_run(cost_log, monkeypatch, heavy, heavy_peak, mem_term):
    # 171.8 GB available, 20% buffer, pool of 2, ~2 GB a slot, the heavy agent's
    # p90 reserved once: floor((171.8 * 0.8 - 2 * 2 - heavy_peak) / 2). Pricing
    # every slot at that p90 instead would swing the term between 32 and 4.
    _seed(cost_log, _heavy_agent_window(heavy))
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 171.8)
    cfg = types.SimpleNamespace(
        agent=types.SimpleNamespace(
            max_subagents=0,
            subagent_mem_buffer_pct=20,
            subagent_cost_gb=0.315,
            subagent_auto_max=AgentConfig().subagent_auto_max,
            # The memory terms size the subagent cap only with the spawn floor
            # off; with it on the cap is the ceiling whatever the terms say.
            spawn_min_memory_gb=0,
        ),
        session=types.SimpleNamespace(pool_size=2),
    )
    typical, peak = sc.read_cap_costs("mem_gb")
    assert typical == pytest.approx(2.0, abs=0.01)
    assert peak == pytest.approx(heavy_peak, abs=0.01)
    assert subagent._host_mem_term(cfg) == mem_term
    # What users get: min(mem_term, 32), so the default ``subagent_auto_max``
    # clamp binds in every case.
    assert subagent.compute_memory_sized_parallel_cap(cfg) == min(mem_term, 32) == 32
    assert subagent.compute_max_subagents(cfg) == AgentConfig().subagent_auto_max == 32


def _floor_off_cfg() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        agent=types.SimpleNamespace(
            max_subagents=0,
            subagent_mem_buffer_pct=20,
            subagent_cost_gb=0.315,
            subagent_auto_max=AgentConfig().subagent_auto_max,
            # The memory terms size the subagent cap only with the spawn floor
            # off; with it on the cap is the ceiling whatever the terms say.
            spawn_min_memory_gb=0,
        ),
        session=types.SimpleNamespace(pool_size=2),
    )


def test_one_huge_whole_run_peak_does_not_pin_the_cap(cost_log, monkeypatch):
    # A 132.3 GB whole-subtree peak (a run that launched a test suite) on a
    # host with 93 GB free. With the spawn floor off, the subagent cap prices
    # from the runtime's own settled size, so the build's peak does not count.
    # The TaskRunner's figure keeps the whole-run reserve: nothing re-checks
    # memory when one of its steps starts.
    import time

    ts = time.time()
    recs = [
        {"agent": "kirocrew", "mem_gb": 2.0, "settled_gb": 0.9, "cpu_cores": 0.5, "ts": ts}
        for _ in range(9)
    ]
    recs.append(
        {"agent": "kirocrew", "mem_gb": 132.3, "settled_gb": 1.0, "cpu_cores": 4.0, "ts": ts}
    )
    # Old-shape heavy runs with no settled reading, and shared-run readings, are
    # not the agent's own runtime and must not price a slot either.
    recs += [{"agent": "builder", "mem_gb": 132.3, "cpu_cores": 4.0, "ts": ts} for _ in range(5)]
    recs += [
        {"agent": "shared", "mem_gb": 132.3, "settled_gb": 60.0, "shared": True, "ts": ts}
        for _ in range(5)
    ]
    _seed(cost_log, recs)
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 93.0)
    cfg = _floor_off_cfg()
    # floor((93 * 0.8 - 2 * 0.9 - 0.91) / 0.9) = 79: p50 0.9, p90 0.91
    assert subagent._host_mem_term(cfg, settled=True) == 79
    assert subagent.compute_memory_sized_parallel_cap(cfg, settled=True) == 32
    assert subagent.compute_max_subagents(cfg) == 32
    # The TaskRunner's figure still reserves the 132.3 GB whole-run peak.
    _mem_typical, mem_peak = sc.read_cap_costs("mem_gb")
    assert mem_peak == pytest.approx(132.3)
    assert subagent._host_mem_term(cfg) < 3
    assert subagent.compute_memory_sized_parallel_cap(cfg) == 3


# --- compaction ------------------------------------------------------------


_BAD_TS = ["yesterday", None, [1], {"a": 1}, float("nan"), 10**400]
_BAD_TS_IDS = ["str", "none", "list", "dict", "nan", "huge-int"]


# --- settled runtime readings (the dedicated start projection) --------------
