"""Workflow steps spread over a few shared engines by the steps each holds.

A pool worker starts two at a time and then runs step after step, so the start
burst alone put every worker of a run on one engine, whose one node thread then
capped the run (a test host: 2641 s on one engine against 988 s on 16).
"""

from __future__ import annotations

import asyncio
import itertools

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import runtime_spread
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@pytest.fixture
def fresh(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rof, "_now", lambda: now[0])
    monkeypatch.setattr(runtime_spread, "engine_ceiling", lambda: 3)
    ro._reset_for_tests()
    yield now
    ro._reset_for_tests()


def _spawner():
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    return spawn


def _place_one_by_one(keys, _now):
    spawn = _spawner()

    async def run():
        out = []
        for key in keys:
            acq = await ro.table().acquire("k", key, spawn, cap=1_000_000)
            ro.table().mark_started(acq.lease)
            out.append(acq)
        return out

    return asyncio.run(run())


def _per_runtime(placed):
    per = {}
    for acq in placed:
        per.setdefault(id(acq.runtime), 0)
        per[id(acq.runtime)] += 1
    return sorted(per.values())


def test_workers_started_one_after_another_spread_up_to_the_ceiling(fresh):
    n = runtime_spread.busy_per_engine() * 3 + 2
    placed = _place_one_by_one([f"wf-pool:wf_1:{i}" for i in range(n)], fresh)
    per = _per_runtime(placed)
    assert len(per) == 3
    # Past the ceiling each joins the engine with the fewest steps.
    assert max(per) - min(per) <= 1


def test_spawn_run_workers_spread_like_workflow_steps(fresh):
    n = runtime_spread.busy_per_engine() * 3 + 2
    placed = _place_one_by_one([f"subagent:{i:04d}" for i in range(n)], fresh)
    per = _per_runtime(placed)
    assert len(per) == 3 and max(per) - min(per) <= 1


def test_chats_started_one_after_another_still_share_one_engine(fresh):
    placed = _place_one_by_one([f"dashboard:chat-{i}-1" for i in range(12)], fresh)
    assert _per_runtime(placed) == [12]


def test_place_founds_only_while_every_engine_is_full(monkeypatch):
    monkeypatch.setattr(runtime_spread, "engine_ceiling", lambda: 3)
    full = runtime_spread.busy_per_engine()
    assert runtime_spread.place([full, full - 1], engines=2) == 1
    assert runtime_spread.place([full, full], engines=2) is None
    assert runtime_spread.place([full + 3, full, full], engines=3) == 1


@pytest.mark.parametrize("prefix", ["wf-pool:wf_1:", "subagent:"])
def test_at_the_memory_ceiling_a_step_joins_the_open_engine_with_the_fewest(
    fresh, monkeypatch, prefix
):
    """Many cores and little memory: the spread asks for a third engine the ceiling does
    not allow, while both engines have room and nothing is starting on them."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    full = runtime_spread.busy_per_engine()
    spawn = _spawner()

    async def run():
        out = []
        for i in range(full * 2 + 2):
            asked = ro.table().acquire("k", f"{prefix}{i}", spawn, cap=1_000_000)
            acq = await finished(asked, f"step {i}")
            ro.table().mark_started(acq.lease)
            out.append(acq)
        return out

    assert _per_runtime(asyncio.run(run())) == [full + 1, full + 1]
