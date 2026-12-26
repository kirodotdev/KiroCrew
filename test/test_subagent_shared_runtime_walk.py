"""A cost sweep walks each shared runtime's process tree once, whatever the number of sharers.

Session-shared sub-agents, and the dedicated run hosting them, all report the
runtime's pid. The sweep reads that tree once and charges every run on it its share
of the one reading (dynamic-subagent-sizing.md *Session-shared sub-agents*).
"""

from __future__ import annotations

from collections import Counter
from unittest.mock import MagicMock

import pytest

import kiro_crew.subagent as sub
from kiro_crew.platform_compat import SubtreeSample
from kiro_crew.subagent import SubagentInfo, SubagentManager, _attributed_count
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

_GB_KB = 1024 * 1024
_TICKS = 100
_SWEEPS = 2
_PROCS, _STUBS = 10, 2
# pid -> (shared sub-agents on it, GB of RSS its tree reads, jiffies its tree adds per sweep)
_TREES = {4242: (5, 4, 500), 4343: (2, 3, 200)}
# A dedicated run alone in its process, and one hosting shared children on its own pid.
_DEDICATED_PID, _DEDICATED_TREE = 5151, (0, 2, 100)
_HOST_PID, _HOST_TREE = 6161, (3, 6, 300)


def _manager() -> SubagentManager:
    sessions = MagicMock()
    sessions.get_agent_selection.return_value = ("template", "")
    return SubagentManager(sessions=sessions, ctx_builder=MagicMock(), max_concurrent=64)


def _info(agent_id: str, pid: int, *, shared: bool, parent: str | None = None) -> SubagentInfo:
    info = SubagentInfo(id=agent_id, task="t", agent="kirocrew", parent_session_key=parent)
    info._pid = pid
    info._session_sharing = shared
    return info


@pytest.mark.parametrize("extra_sharers", [0, 15])
def test_each_runtime_tree_is_walked_once_and_every_sharer_keeps_its_share(
    monkeypatch, extra_sharers
) -> None:
    trees = dict(_TREES)
    first_pid = next(iter(trees))
    n, gb, step = trees[first_pid]
    trees[first_pid] = (n + extra_sharers, gb, step)
    trees[_DEDICATED_PID] = _DEDICATED_TREE
    trees[_HOST_PID] = _HOST_TREE
    host = _info("host", _HOST_PID, shared=False)
    shared = [
        _info(f"{pid}-{i}", pid, shared=True, parent="subagent:host" if pid == _HOST_PID else None)
        for pid, (sharers, _gb, _step) in trees.items()
        for i in range(sharers)
    ]
    dedicated = _info("dedicated", _DEDICATED_PID, shared=False)
    m = _manager()
    m._agents = {info.id: info for info in (host, *shared, dedicated)}
    monkeypatch.setattr(sub, "_CLK_TCK", _TICKS)
    clock = ManualClock(monotonic_start=10.0)
    clock.install(monkeypatch, sub)
    sweep = {"n": 0}
    walks: Counter[int] = Counter()

    def walk(pid, **_kw):
        walks[pid] += 1
        _sharers, tree_gb, tree_step = trees[pid]
        return SubtreeSample(tree_gb * _GB_KB, sweep["n"] * tree_step, _PROCS, _STUBS)

    monkeypatch.setattr(sub, "_proc_subtree_sample", walk)
    for _ in range(_SWEEPS):
        m._sample_live_costs()
        sweep["n"] += 1
        clock.advance(1.0)

    assert walks == Counter({pid: _SWEEPS for pid in trees}), (
        f"walks per pid over {_SWEEPS} sweeps: {dict(walks)}; one walk per tree per "
        "sweep answers for every sub-agent on it"
    )
    for info in shared:
        sharers, tree_gb, tree_step = trees[info._pid]
        assert info.last_rss_gb == pytest.approx(tree_gb / sharers)
        assert info.last_cpu_cores == pytest.approx(tree_step / _TICKS / sharers)
        assert info.last_procs == _attributed_count(_PROCS, sharers, None)
        assert info.last_stubs == _attributed_count(_STUBS, sharers, None)
    for info, (_n, tree_gb, tree_step) in ((dedicated, _DEDICATED_TREE), (host, _HOST_TREE)):
        assert info.last_rss_gb == pytest.approx(tree_gb)
        assert info.last_cpu_cores == pytest.approx(tree_step / _TICKS)
        assert (info.last_procs, info.last_stubs) == (_PROCS, _STUBS)
