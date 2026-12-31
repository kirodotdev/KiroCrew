"""Four task-queue settings apply with no restart.

``agent.admit_wait_secs`` is how long a row deferred for memory waits before its
re-check, in the subagent pump and in the runner admission. ``agent.task_dispatch_window``
bounds how many queued spawns the open store lets into memory. The two
``agent.recovery_backoff_*`` keys are the shared retry schedule of the process
recovery ladder and of the dependency coordinator. Each is read at use: the
subagent manager's applier moves its own copies, the open store and the
coordinator, and the gateway's applier moves the process ladder, keeping the
failure counts already recorded.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.recovery import ladder as lad
from kiro_crew.subagent import SubagentManager
from kiro_crew.taskq.adapters.runner import RunnerAdmission, runner_admission_for
from kiro_crew.taskq.dependency import DependencyCoordinator
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.wait import finished

_PATHS = (
    "agent.admit_wait_secs",
    "agent.task_dispatch_window",
    "agent.recovery_backoff_base_secs",
    "agent.recovery_backoff_max_secs",
)


@pytest.fixture(autouse=True)
def _fresh_ladder() -> Iterator[None]:
    lad._reset_default_ladder_for_tests()
    yield
    lad._reset_default_ladder_for_tests()


def _config(**agent: object) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for name, value in agent.items():
        setattr(cfg.agent, name, value)
    return cfg


def _mgr() -> SubagentManager:
    mgr = SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        max_concurrent=4,
        default_turn_limit=100,
        default_timeout=1800,  # flake-ok: a sub-agent run's budget, not a wait
        stall_idle_secs=300,
    )
    mgr._fire_event = AsyncMock()
    mgr._on_done = AsyncMock()
    return mgr


def test_none_of_the_four_settings_needs_a_restart() -> None:
    for path in _PATHS:
        assert not requires_restart(path), path


def test_the_subagent_manager_follows_the_four_settings() -> None:
    assert set(_PATHS) <= set(SubagentManager.LIVE_CONFIG_PATHS)


def test_a_new_admit_wait_reaches_the_subagent_pump() -> None:
    mgr = _mgr()
    mgr.apply_limits(_config(admit_wait_secs=90), max_concurrent=4)
    assert mgr._admission.taskq_admit_wait_secs() == 90.0

    mgr.apply_limits(_config(admit_wait_secs=5), max_concurrent=4)
    assert mgr._admission.taskq_admit_wait_secs() == 5.0


@pytest.mark.asyncio
async def test_the_runner_admission_reads_the_admit_wait_at_each_defer() -> None:
    """A refused admit sleeps the admit wait as it reads at that defer."""
    wait = [20.0]
    slept: list[float] = []
    answers = iter([False, True, False, True])

    async def sleep(secs: float) -> None:
        slept.append(secs)

    admission = RunnerAdmission(
        None,
        pressure=lambda: SimpleNamespace(admitted=next(answers), reason="memory"),
        admit_wait_secs=lambda: wait[0],
        sleep=sleep,
    )
    first = await finished(admission.admit("t1"), "the first admission")
    first.settle("succeeded")
    wait[0] = 3.0
    second = await finished(admission.in_memory().admit("t2"), "the second admission")
    second.settle("succeeded")

    assert slept == [20.0, 3.0]


def test_the_gateways_runner_admission_follows_the_managers_admit_wait() -> None:
    mgr = _mgr()
    store, mgr._taskq = mgr._taskq, None
    if store is not None:
        store.close()
    cfg = _config(task_queue_enabled=False, admit_wait_secs=30)
    admission = runner_admission_for(
        mgr, cfg=cfg, pressure=lambda: SimpleNamespace(admitted=True, reason="")
    )
    mgr.apply_limits(_config(admit_wait_secs=7), max_concurrent=4)

    assert admission.admit_wait_secs == 7.0
    assert admission.in_memory().admit_wait_secs == 7.0


def test_a_new_dispatch_window_bounds_the_open_store(tmp_path: Path) -> None:
    mgr = _mgr()
    old, mgr._taskq = mgr._taskq, TaskStore(tmp_path / "tasks.db", window=64)
    if old is not None:
        old.close()
    try:
        mgr.apply_limits(_config(task_dispatch_window=3), max_concurrent=4)
        assert mgr._taskq.window == 3
        mgr.apply_limits(_config(task_dispatch_window=200), max_concurrent=4)
        assert mgr._taskq.window == 200
    finally:
        mgr._taskq.close()


def test_a_new_backoff_moves_the_dependency_coordinator() -> None:
    mgr = _mgr()
    coordinator = DependencyCoordinator(None)
    mgr._taskq_dependency_coordinator = coordinator

    mgr.apply_limits(
        _config(recovery_backoff_base_secs=7.0, recovery_backoff_max_secs=300.0),
        max_concurrent=4,
    )

    assert coordinator.backoff_ceiling(1) == 7.0
    assert coordinator.backoff_max_secs == 300.0


@pytest.mark.asyncio
async def test_a_new_backoff_moves_the_process_ladder_and_keeps_its_counts() -> None:
    from kiro_crew.recovery_schedule import follow_recovery_schedule

    installed = lad.configure_default_ladder(
        _config(recovery_backoff_base_secs=7.0, recovery_backoff_max_secs=300.0)
    )
    installed.observe_failure(lad.L1_TOOL_CALL, "unit-a")
    follow_recovery_schedule()
    new = _config(recovery_backoff_base_secs=30.0, recovery_backoff_max_secs=600.0)
    live.watch().prime(new)
    await live.watch()._dispatch(
        ConfigChange(
            old=KiroCrewConfig(),
            new=new,
            changed=frozenset({"agent.recovery_backoff_base_secs"}),
        )
    )

    assert lad.default_ladder() is installed
    lp = installed.layer_policy(lad.L1_TOOL_CALL)
    assert (lp.base_secs, lp.max_secs) == (30.0, 600.0)
    assert installed.attempts(lad.L1_TOOL_CALL, "unit-a") == 1


def test_the_gateway_follows_the_recovery_schedule_from_its_boot() -> None:
    """Source-level pin on the boot seam; no gateway is booted for it."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    source = inspect.getsource(GatewayOrchestrator._init_subagents)
    assert source.index("configure_default_ladder(self._cfg)") < source.index(
        "follow_recovery_schedule()"
    )
