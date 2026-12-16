"""A task run sizes its parallel cap off the event loop.

Each run entry (``run``, ``plan``, ``execute_plan``) re-derives the host-safe parallel cap
from the live config. Sizing it reads the host's available memory and the sub-agent cost
log, and a file read that an on-access scanner or a saturated disk holds would hold the
gateway's event loop with it. The entries therefore size the cap on a worker thread and
hand it to ``_refresh_from_config``, together with the config it was sized from; the
figure a run adopts is the one that config yields when sized inline.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from taskrunner_helpers import _make_mock_sessions

import kiro_crew.subagent as subagent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.subagent import compute_memory_sized_parallel_cap
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner import TaskRunner

#: Available memory the host double reports: enough for a cap above the legacy 3 and
#: below ``agent.subagent_auto_max``, so the adopted figure is the memory arithmetic's.
_HOST_AVAILABLE_GB = 8.0


@dataclasses.dataclass
class _HostReads:
    """The thread of every host-memory and cost-log read, and what the host reports."""

    available_gb: float = _HOST_AVAILABLE_GB
    memory: list[int] = dataclasses.field(default_factory=list)
    cost_log: list[int] = dataclasses.field(default_factory=list)

    def clear(self) -> None:
        self.memory.clear()
        self.cost_log.clear()


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _HostReads:
    """Pin the host's memory and an empty cost log, recording the thread of each read."""
    reads = _HostReads()

    def _available_memory_gb(**_kwargs: Any) -> float:
        reads.memory.append(threading.get_ident())
        return reads.available_gb

    def _read_cap_costs(*_args: Any, **_kwargs: Any) -> tuple[None, None]:
        reads.cost_log.append(threading.get_ident())
        return None, None

    monkeypatch.setattr(subagent, "_available_memory_gb", _available_memory_gb)
    # macOS takes what live managers' runtimes hold off the reading; none is held here.
    monkeypatch.setattr(subagent, "_settled_runtime_hold_total_gb", lambda _cost_gb: 0.0)
    monkeypatch.setattr(subagent, "read_cap_costs", _read_cap_costs)
    return reads


def _runner(tmp_path: Path, **kwargs: Any) -> TaskRunner:
    """A runner constructed against the default config, so its baseline is ``(0, "")``."""
    with patch("kiro_crew.taskrunner.KiroCrewConfig.load", return_value=KiroCrewConfig()):
        return TaskRunner(
            sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path / "work", **kwargs
        )


def _live(cfg: KiroCrewConfig | None) -> Any:
    return patch("kiro_crew.taskrunner.live.snapshot", return_value=cfg)


def _discard_scheduled_coroutine(coro: Any) -> MagicMock:
    """Own the background worker without running it: these tests end at the entry."""
    coro.close()
    return MagicMock()


def _step() -> Task:
    return Task(1, "step", "step")


async def _enter_run(runner: TaskRunner, tmp_path: Path) -> None:
    spec = tmp_path / "spec.md"
    spec.write_text("# Task: Off loop\n## Steps\n1. Do thing\n   - run: echo hi", encoding="utf-8")
    with (
        patch.object(runner, "_decompose", new_callable=AsyncMock, return_value=[_step()]),
        patch.object(runner, "_execute_tasks", new_callable=AsyncMock, return_value=True),
    ):
        await runner.run(spec)


async def _enter_plan(runner: TaskRunner, tmp_path: Path) -> None:
    with patch.object(runner, "_decompose", new_callable=AsyncMock, return_value=[_step()]):
        await runner.plan("a plan")


async def _enter_execute_plan(runner: TaskRunner, tmp_path: Path) -> None:
    run = Project(spec_path="spec.md", spec_content="a plan", status="planned")
    run.task_id = "planned-run"
    run.work_dir = str(tmp_path)
    run.tasks = [_step()]
    runner._runs[run.task_id] = run
    with patch("kiro_crew.taskrunner.asyncio.create_task", _discard_scheduled_coroutine):
        await runner.execute_plan(run.task_id)


_Entry = Callable[[TaskRunner, Path], Awaitable[None]]

ENTRIES = [
    pytest.param(_enter_run, id="run"),
    pytest.param(_enter_plan, id="plan"),
    pytest.param(_enter_execute_plan, id="execute_plan"),
]


@pytest.mark.parametrize("enter", ENTRIES)
class TestRunEntriesSizeTheCapOffTheEventLoop:
    @pytest.mark.asyncio
    async def test_host_memory_and_the_cost_log_are_read_off_the_loop_thread(
        self, tmp_path: Path, host: _HostReads, enter: _Entry
    ) -> None:
        runner = _runner(tmp_path)
        host.clear()
        loop_thread = threading.get_ident()

        with _live(KiroCrewConfig()):
            await enter(runner, tmp_path)

        assert host.memory and host.cost_log
        assert loop_thread not in host.memory, "host memory was read on the event loop thread"
        assert loop_thread not in host.cost_log, "the cost log was read on the event loop thread"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("constructed", "configured", "adopted"),
        [
            pytest.param(0, 0, None, id="auto-takes-the-ceiling"),
            pytest.param(2, 0, 2, id="an-unmoved-knob-keeps-the-constructor-value"),
            pytest.param(0, 2, 2, id="a-knob-moved-lower-is-kept"),
            pytest.param(0, 50, None, id="a-knob-moved-higher-is-clamped"),
        ],
    )
    async def test_the_entry_adopts_the_figure_its_config_yields_inline(
        self,
        tmp_path: Path,
        host: _HostReads,
        enter: _Entry,
        constructed: int,
        configured: int,
        adopted: int | None,
    ) -> None:
        runner = _runner(tmp_path, max_parallel_steps=constructed)
        cfg = KiroCrewConfig()
        cfg.taskrunner.max_parallel_steps = configured
        ceiling = compute_memory_sized_parallel_cap(cfg)
        assert 3 < ceiling < cfg.agent.subagent_auto_max
        # A cap the entry must replace, so the figure asserted below is the entry's.
        runner._max_parallel_steps = 1

        with _live(cfg):
            await enter(runner, tmp_path)

        assert runner._max_parallel_steps == (ceiling if adopted is None else adopted)

    @pytest.mark.asyncio
    async def test_unreadable_memory_still_falls_back_to_the_legacy_cap(
        self, tmp_path: Path, host: _HostReads, enter: _Entry
    ) -> None:
        runner = _runner(tmp_path, max_parallel_steps=1)
        cfg = KiroCrewConfig()
        cfg.taskrunner.max_parallel_steps = 50
        host.available_gb = -1.0
        host.clear()

        with _live(cfg):
            await enter(runner, tmp_path)

        assert host.memory and host.cost_log == []
        assert runner._max_parallel_steps == 3

    @pytest.mark.asyncio
    async def test_a_failing_cap_computation_still_falls_back_to_the_legacy_cap(
        self, tmp_path: Path, host: _HostReads, enter: _Entry
    ) -> None:
        runner = _runner(tmp_path, max_parallel_steps=1)
        cfg = KiroCrewConfig()
        cfg.taskrunner.max_parallel_steps = 50
        with (
            _live(cfg),
            patch(
                "kiro_crew.taskrunner.compute_memory_sized_parallel_cap",
                side_effect=RuntimeError("boom"),
            ),
        ):
            await enter(runner, tmp_path)
        assert runner._max_parallel_steps == 3

    @pytest.mark.asyncio
    async def test_before_the_watcher_is_primed_nothing_is_read(
        self, tmp_path: Path, host: _HostReads, enter: _Entry
    ) -> None:
        runner = _runner(tmp_path, max_parallel_steps=1)
        host.clear()
        with _live(None):
            await enter(runner, tmp_path)
        assert host.memory == [] and host.cost_log == []
        assert runner._max_parallel_steps == 1

    @pytest.mark.asyncio
    async def test_a_runner_with_no_config_baseline_reads_nothing(
        self, tmp_path: Path, host: _HostReads, enter: _Entry
    ) -> None:
        runner = _runner(tmp_path, max_parallel_steps=1)
        runner._config_baseline = None
        cfg = KiroCrewConfig()
        cfg.taskrunner.max_parallel_steps = 50
        host.clear()
        with _live(cfg):
            await enter(runner, tmp_path)
        assert host.memory == [] and host.cost_log == []
        assert runner._max_parallel_steps == 1

    @pytest.mark.asyncio
    async def test_a_reload_during_the_hop_is_adopted_with_its_own_ceiling(
        self, tmp_path: Path, enter: _Entry
    ) -> None:
        """The entry adopts the live snapshot and that snapshot's ceiling, never a mix.

        A reload lands while the first ceiling is being sized. Adopting the snapshot the
        hop started from would put an older config back over a newer one that another
        entry adopted meanwhile; pairing either config's knob with the other's ceiling
        would adopt a figure neither config yields.
        """
        runner = _runner(tmp_path, max_parallel_steps=1)
        read_first = KiroCrewConfig()
        read_first.taskrunner.max_parallel_steps = 5
        landed_meanwhile = KiroCrewConfig()
        landed_meanwhile.taskrunner.max_parallel_steps = 8
        ceilings = {id(read_first): 7, id(landed_meanwhile): 9}
        sized: list[KiroCrewConfig] = []

        def _ceiling(cfg: KiroCrewConfig) -> int:
            sized.append(cfg)
            return ceilings[id(cfg)]

        def _snapshot() -> KiroCrewConfig:
            return landed_meanwhile if sized else read_first

        with (
            patch("kiro_crew.taskrunner.live.snapshot", _snapshot),
            patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", _ceiling),
        ):
            await enter(runner, tmp_path)

        assert sized == [read_first, landed_meanwhile]
        assert runner._max_parallel_steps == 8


class TestAPresizedCeiling:
    def test_the_clamp_uses_a_ceiling_it_is_handed_and_reads_nothing(
        self, host: _HostReads
    ) -> None:
        cfg = KiroCrewConfig()
        assert TaskRunner._clamp_parallel_steps(0, cfg, 5) == 5
        assert TaskRunner._clamp_parallel_steps(2, cfg, 5) == 2
        assert TaskRunner._clamp_parallel_steps(50, cfg, 5) == 5
        assert host.memory == [] and host.cost_log == []

    def test_the_clamp_sizes_the_ceiling_itself_when_handed_none(self, host: _HostReads) -> None:
        cfg = KiroCrewConfig()
        ceiling = compute_memory_sized_parallel_cap(cfg)
        host.clear()
        assert TaskRunner._clamp_parallel_steps(0, cfg) == ceiling
        assert TaskRunner._clamp_parallel_steps(50, cfg) == ceiling
        assert host.memory and host.cost_log

    def test_a_refresh_handed_no_ceiling_sizes_it_on_the_calling_thread(
        self, tmp_path: Path, host: _HostReads
    ) -> None:
        """The synchronous form keeps working for a caller with no loop to protect."""
        runner = _runner(tmp_path, max_parallel_steps=1)
        cfg = KiroCrewConfig()
        cfg.taskrunner.max_parallel_steps = 50
        ceiling = compute_memory_sized_parallel_cap(cfg)
        host.clear()
        with _live(cfg):
            runner._refresh_from_config()
        assert host.cost_log == [threading.get_ident()]
        assert runner._max_parallel_steps == ceiling
