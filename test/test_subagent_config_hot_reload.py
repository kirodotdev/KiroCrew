"""SubagentManager live config: every constructor-captured limit follows config.json.

``SubagentManager`` copies nine ``agent.*`` limits (plus ``session.pool_size`` via the auto
cap) at construction; ``reconfigure`` re-derives them, and the manager subscribes on the
process watcher so a write from any writer reaches it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _hot_reload_helpers import change
from _hot_reload_helpers import write_config as _write

from kiro_crew.config import live
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.subagent import _STALL_IDLE_SECS, _TIMEOUT_SECS, SubagentInfo, SubagentManager
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


def _mgr(max_concurrent: int = 4) -> SubagentManager:
    mgr = SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        max_concurrent=max_concurrent,
        default_turn_limit=100,
        default_timeout=1800,
        stall_idle_secs=300,
    )
    mgr._fire_event = AsyncMock()
    mgr._on_done = AsyncMock()
    return mgr


def _lane_only_admission(mgr: SubagentManager) -> Any:
    """The REAL runner admission over *mgr*'s cap, with no store attached.

    ``admit`` is then exactly the lane slot -- the documented no-store shape --
    so these tests ask about capacity and nothing else. Memory pressure is
    pinned admitted because the factory reads the real host probe, which would
    otherwise turn an admission into a defer on a loaded machine.
    """
    from kiro_crew.taskq.adapters.runner import runner_admission_for

    store, mgr._taskq = mgr._taskq, None
    if store is not None:
        store.close()
    cfg = KiroCrewConfig()
    cfg.agent.task_queue_enabled = False
    return runner_admission_for(
        mgr, cfg=cfg, pressure=lambda: SimpleNamespace(admitted=True, reason="")
    )


async def _dispatch(new: KiroCrewConfig, *paths: str) -> None:
    """Run one reload through the watcher's own prefix filter."""
    live.watch().prime(new)
    await live.watch()._dispatch(change(new, *paths, old=KiroCrewConfig()))


class TestConstructionReadsTheConfigOnce:
    def test_one_load_gives_every_captured_value_and_a_bad_one_falls_back_alone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each load builds every Bot's record again, so the constructor asks once."""
        cfg = KiroCrewConfig()
        cfg.agent.approval_mode = "yolo"
        cfg.agent.subagent_result_ttl_secs = "soon"  # type: ignore[assignment]
        cfg.agent.subagent_spawn_stagger_secs = 1.5
        cfg.agent.session_start_concurrency = 3
        cfg.agent.subagent_queue_max_wait_secs = 90
        loads: list[KiroCrewConfig] = []

        def load(_cls: type[KiroCrewConfig]) -> KiroCrewConfig:
            loads.append(cfg)
            return cfg

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(load))
        monkeypatch.setattr(SubagentManager, "_open_taskq", lambda _self: None)
        mgr = _mgr()

        assert len(loads) == 1
        assert mgr._global_approval_mode == "yolo"
        assert mgr._result_ttl_secs == 3600
        assert mgr._spawn_stagger_secs == 1.5
        assert mgr._session_start_configured == 3
        assert mgr._subagent_queue_max_wait_secs == 90

    def test_a_config_that_cannot_be_read_gives_every_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def load(_cls: type[KiroCrewConfig]) -> KiroCrewConfig:
            raise OSError("config unreadable")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(load))
        monkeypatch.setattr(SubagentManager, "_open_taskq", lambda _self: None)
        mgr = _mgr()

        assert (mgr._global_approval_mode, mgr._result_ttl_secs) == ("", 3600)
        assert (mgr._spawn_stagger_secs, mgr._session_start_configured) == (0.25, 2)


class TestReconfigureDerivesEveryField:
    @pytest.mark.asyncio
    async def test_dispatched_change_updates_each_captured_value(self) -> None:
        mgr = _mgr(max_concurrent=4)
        mgr._global_approval_mode = "interactive"  # the value cached at boot
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 7
        fresh.agent.subagent_timeout_secs = 900
        fresh.agent.subagent_stall_idle_secs = 77
        fresh.agent.subagent_spawn_stagger_secs = 0.25
        fresh.agent.subagent_result_ttl_secs = 123
        fresh.agent.approval_mode = "auto"  # boot-only: must NOT be adopted
        fresh.agent.completion_keep = "tail"
        fresh.agent.completion_keep_chars = 1234

        await _dispatch(
            fresh,
            "agent.max_subagents",
            "agent.subagent_timeout_secs",
            "agent.subagent_stall_idle_secs",
            "agent.subagent_spawn_stagger_secs",
            "agent.subagent_result_ttl_secs",
            "agent.approval_mode",  # dispatched, ignored by the manager
            "agent.completion_keep",
            "agent.completion_keep_chars",
        )

        assert mgr.max_concurrent == 7
        # No config path sets a turn limit: the manager keeps the one it was built with.
        assert mgr._default_turn_limit == 100
        assert mgr._default_timeout == 900
        assert mgr._stall_idle_secs == 77
        assert mgr._spawn_stagger_secs == 0.25
        assert mgr._result_ttl_secs == 123
        # ``agent.approval_mode`` is restart-marked: every channel dispatcher
        # resolves it once at start, so the manager keeps its boot value too.
        assert mgr._global_approval_mode == "interactive"
        assert mgr._completion_keep == "tail"
        assert mgr._completion_keep_chars == 1234

    def test_zero_timeout_and_stall_keep_the_builtin_sentinel(self) -> None:
        mgr = _mgr()
        fresh = KiroCrewConfig()
        fresh.agent.subagent_timeout_secs = 0
        fresh.agent.subagent_stall_idle_secs = 0
        mgr.apply_limits(fresh, max_concurrent=4)
        assert mgr._default_timeout == _TIMEOUT_SECS
        assert mgr._stall_idle_secs == _STALL_IDLE_SECS

    def test_negative_stagger_floors_at_zero(self) -> None:
        mgr = _mgr()
        fresh = KiroCrewConfig()
        fresh.agent.subagent_spawn_stagger_secs = -3.0
        mgr.apply_limits(fresh, max_concurrent=4)
        assert mgr._spawn_stagger_secs == 0.0

    def test_auto_cap_is_resolved_through_resolve_max_subagents(self) -> None:
        mgr = _mgr(max_concurrent=4)
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 0  # auto sentinel
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=11) as resolve:
            mgr.apply_limits(fresh)
        resolve.assert_called_once_with(fresh)
        assert mgr.max_concurrent == 11

    def test_cap_resolution_failure_keeps_the_current_cap(self) -> None:
        mgr = _mgr(max_concurrent=4)
        with patch("kiro_crew.subagent.resolve_max_subagents", side_effect=RuntimeError("x")):
            mgr.apply_limits(KiroCrewConfig())
        assert mgr.max_concurrent == 4

    @pytest.mark.asyncio
    async def test_untouched_change_is_ignored(self) -> None:
        mgr = _mgr(max_concurrent=4)
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 7
        await _dispatch(fresh, "agent.model")
        assert mgr.max_concurrent == 4
        # A watched path through the same dispatcher does reach the manager, so
        # the unchanged cap above is the prefix filter and not a detached manager.
        await _dispatch(fresh, "agent.max_subagents")
        assert mgr.max_concurrent == 7

    @pytest.mark.asyncio
    async def test_pool_size_change_recomputes_the_cap(self) -> None:
        """``session.pool_size`` sizes the auto cap when the spawn floor is off, so a
        change re-resolves it."""
        mgr = _mgr(max_concurrent=4)
        fresh = KiroCrewConfig()
        fresh.session.pool_size = 5
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=6):
            await _dispatch(fresh, "session.pool_size")
        assert mgr.max_concurrent == 6

    @pytest.mark.asyncio
    async def test_disabling_the_spawn_floor_recomputes_the_cap(self) -> None:
        """A floor switched off live moves the auto cap onto host memory at once."""
        mgr = _mgr(max_concurrent=4)
        fresh = KiroCrewConfig()
        fresh.agent.spawn_min_memory_gb = 0.0
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=7):
            await _dispatch(fresh, "agent.spawn_min_memory_gb")
        assert mgr.max_concurrent == 7

    @pytest.mark.asyncio
    async def test_a_non_sizing_change_skips_the_resolve_thread_hop(self) -> None:
        """``resolve_max_subagents`` probes host memory/cgroups off-thread. A
        reload that only touches e.g. ``agent.completion_keep`` cannot move the
        resolved cap, so it must not pay for that probe."""
        mgr = _mgr(max_concurrent=4)
        # First reconfigure establishes the sizing snapshot.
        baseline = KiroCrewConfig()
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=4) as resolve:
            await _dispatch(baseline, "agent.completion_keep")
        resolve.assert_called_once()

        # Second reload changes only a non-sizing path -- same sizing fields.
        changed = KiroCrewConfig()
        changed.agent.completion_keep = "tail"
        with patch("kiro_crew.subagent.resolve_max_subagents") as resolve2:
            await _dispatch(changed, "agent.completion_keep")
        resolve2.assert_not_called()
        assert mgr.max_concurrent == 4
        assert mgr._completion_keep == "tail"

    @pytest.mark.asyncio
    async def test_a_sizing_change_still_calls_resolve(self) -> None:
        mgr = _mgr(max_concurrent=4)
        baseline = KiroCrewConfig()
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=4):
            await _dispatch(baseline, "agent.completion_keep")

        sized = KiroCrewConfig()
        sized.agent.max_subagents = 9
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=9) as resolve:
            await _dispatch(sized, "agent.max_subagents")
        resolve.assert_called_once_with(sized)
        assert mgr.max_concurrent == 9


class TestCapChangesAndTheQueue:
    def test_raised_cap_admits_a_queued_spawn_through_the_pump(self) -> None:
        mgr = _mgr(max_concurrent=3)
        mgr._running_count = 3
        mgr._spawn_stagger_secs = 0.0
        mgr._last_spawn_ts = 0.0
        mgr.spawn = MagicMock(return_value=None)  # type: ignore[method-assign]
        mgr._emit_queue_depth = MagicMock()  # type: ignore[method-assign]
        mgr._queue.append({"task": "queued work", "parent_session_key": "p", "batch_id": ""})

        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 5
        mgr.apply_limits(fresh)

        assert mgr.max_concurrent == 5
        assert mgr._queue == []
        mgr.spawn.assert_called_once()
        assert mgr.spawn.call_args.kwargs["task"] == "queued work"
        assert mgr.spawn.call_args.kwargs["_from_queue"] is True

    def test_unchanged_or_lowered_cap_does_not_pump(self) -> None:
        mgr = _mgr(max_concurrent=8)
        mgr._drain_queue = MagicMock()  # type: ignore[method-assign]
        mgr._queue.append({"task": "queued"})
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 3
        mgr.apply_limits(fresh)
        mgr._drain_queue.assert_not_called()
        assert mgr.max_concurrent == 3
        assert mgr._queue == [{"task": "queued"}]
        mgr.apply_limits(fresh)  # unchanged cap
        mgr._drain_queue.assert_not_called()
        # Raising past the old cap is what pumps the queue.
        fresh.agent.max_subagents = 9
        mgr.apply_limits(fresh)
        mgr._drain_queue.assert_called_once_with()

    def test_lowered_cap_cancels_nothing_in_flight(self) -> None:
        mgr = _mgr(max_concurrent=8)
        loop = asyncio.new_event_loop()
        try:
            tasks = [loop.create_task(asyncio.sleep(3600)) for _ in range(5)]
            for i, t in enumerate(tasks):
                info = SubagentInfo(id=f"agent{i:03d}", task="t", agent="")
                mgr._agents[info.id] = info
                mgr._tasks[info.id] = t
            mgr._running_count = 5

            fresh = KiroCrewConfig()
            fresh.agent.max_subagents = 3
            mgr.apply_limits(fresh)

            assert mgr.max_concurrent == 3
            assert mgr._running_count == 5
            assert not any(t.cancelled() for t in tasks)
            assert all(not info.done for info in mgr._agents.values())
            # Over the new cap: a new spawn is queued, not admitted, until the
            # running count drains below it on its own.
            should_queue, slot_free = mgr._admission._should_stagger_queue_impl(1e9)
            assert should_queue is True and slot_free is False
        finally:
            for t in tasks:
                t.cancel()
            loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            loop.close()


class TestCapChangeVersusAdaptiveClamp:
    """A config cap change moves the CEILING; the adaptive bound sits under it.

    ``set_effective_cap`` (the adaptive controller's seam) and ``apply_limits``
    (the user's cap) write two different fields; every admission read site sees
    ``min`` of the two. Neither path ever writes the other's value.
    """

    def test_reload_raises_the_ceiling_but_the_adaptive_bound_holds(self) -> None:
        mgr = _mgr(max_concurrent=4)
        mgr.set_effective_cap(2)
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 8
        mgr.apply_limits(fresh)
        assert mgr.user_max_concurrent == 8
        assert mgr.max_concurrent == 2

    def test_reload_below_the_adaptive_bound_clamps_to_the_new_ceiling(self) -> None:
        mgr = _mgr(max_concurrent=8)
        mgr.set_effective_cap(6)
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 3
        mgr.apply_limits(fresh)
        assert mgr.max_concurrent == 3
        # Lifting the adaptive bound later cannot exceed the ceiling.
        assert mgr.set_effective_cap(None) == 3

    def test_adaptive_raise_pumps_the_queue_like_a_config_raise(self) -> None:
        mgr = _mgr(max_concurrent=5)
        mgr.set_effective_cap(3)
        mgr._running_count = 3
        mgr._spawn_stagger_secs = 0.0
        mgr._last_spawn_ts = 0.0
        mgr.spawn = MagicMock(return_value=None)  # type: ignore[method-assign]
        mgr._emit_queue_depth = MagicMock()  # type: ignore[method-assign]
        mgr._queue.append({"task": "queued work", "parent_session_key": "p", "batch_id": ""})
        assert mgr.set_effective_cap(4) == 4
        assert mgr._queue == []
        mgr.spawn.assert_called_once()
        assert mgr.spawn.call_args.kwargs["task"] == "queued work"
        assert mgr.spawn.call_args.kwargs["_from_queue"] is True

    def test_adaptive_pause_admits_nothing_and_cancels_nothing(self) -> None:
        mgr = _mgr(max_concurrent=8)
        mgr._running_count = 3
        mgr.set_effective_cap(0)
        assert mgr.max_concurrent == 0
        assert mgr._running_count == 3
        should_queue, slot_free = mgr._admission._should_stagger_queue_impl(1e9)
        assert should_queue is True and slot_free is False

    @pytest.mark.asyncio
    async def test_dispatched_reload_never_shrinks_the_ceiling_to_the_bound(self) -> None:
        mgr = _mgr(max_concurrent=4)
        mgr.set_effective_cap(1)
        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 6
        with patch("kiro_crew.subagent.resolve_max_subagents", return_value=6):
            await _dispatch(fresh, "agent.max_subagents")
            # A second, unrelated reload takes the "sizing unchanged" path and
            # must keep the USER cap, not adopt the adaptive value as ceiling.
            fresh.agent.completion_keep = "tail"
            await _dispatch(fresh, "agent.completion_keep")
        assert mgr.user_max_concurrent == 6
        assert mgr.max_concurrent == 1


class TestCapRaiseReachesTheRunnerLane:
    """Freed capacity has to reach the gate that is NOT this manager's queue.

    A runner-lane waiter parked while the cap was 0 holds no slot, so no release wakes it;
    the raise is its only edge. No raise grants more than the new cap, and a lowered cap
    cancels nothing in flight.
    """

    @staticmethod
    async def _park(adm: Any, granted: list[str], name: str) -> asyncio.Task[None]:
        async def _step() -> None:
            await adm.admit(f"taskrunner:r:{name}")
            granted.append(name)

        task = asyncio.create_task(_step())
        await asyncio.sleep(0)
        return task

    @pytest.mark.asyncio
    async def test_an_adaptive_raise_wakes_parked_runner_lane_waiters_in_order(self) -> None:
        mgr = _mgr(max_concurrent=4)
        adm = _lane_only_admission(mgr)
        mgr.set_cap_raise_listener(adm.lane.pump)
        granted: list[str] = []

        assert mgr.set_effective_cap(0) == 0
        first = await self._park(adm, granted, "s1")
        second = await self._park(adm, granted, "s2")
        assert granted == [] and adm.lane.waiting == 2 and adm.lane.running == 0

        assert mgr.set_effective_cap(2) == 2

        # No lane.release() and no lane.set_effective_cap(): the manager's raise
        # is the whole wake, and it is FIFO.
        await await_until(asyncio.ensure_future(asyncio.gather(first, second)))
        assert granted == ["s1", "s2"]
        assert adm.lane.running == 2 and adm.lane.waiting == 0

    @pytest.mark.asyncio
    async def test_a_pause_grants_nothing_and_the_raise_back_does_not_over_grant(self) -> None:
        mgr = _mgr(max_concurrent=1)
        adm = _lane_only_admission(mgr)
        mgr.set_cap_raise_listener(adm.lane.pump)
        granted: list[str] = []

        held = await adm.admit("taskrunner:r:a")
        parked = await self._park(adm, granted, "b")
        assert adm.lane.running == 1 and adm.lane.waiting == 1

        assert mgr.set_effective_cap(0) == 0
        await asyncio.sleep(0)
        assert granted == [] and adm.lane.running == 1  # in flight, not cancelled

        assert mgr.set_effective_cap(1) == 1
        await asyncio.sleep(0)
        assert granted == [] and adm.lane.waiting == 1  # the one slot is taken

        held.release_slot()  # the ordinary wake, once the slot is actually free
        await await_until(parked)
        assert granted == ["b"]

    @pytest.mark.asyncio
    async def test_a_config_ceiling_raise_wakes_parked_runner_lane_waiters(self) -> None:
        mgr = _mgr(max_concurrent=1)
        adm = _lane_only_admission(mgr)
        mgr.set_cap_raise_listener(adm.lane.pump)
        granted: list[str] = []

        await adm.admit("taskrunner:r:a")
        first = await self._park(adm, granted, "b")
        second = await self._park(adm, granted, "c")
        assert granted == [] and adm.lane.waiting == 2

        fresh = KiroCrewConfig()
        fresh.agent.max_subagents = 4
        mgr.apply_limits(fresh)

        await await_until(asyncio.ensure_future(asyncio.gather(first, second)))
        assert granted == ["b", "c"]
        assert mgr.max_concurrent == 4 and adm.lane.running == 3

    @pytest.mark.asyncio
    async def test_removing_the_adaptive_bound_wakes_a_parked_waiter(self) -> None:
        mgr = _mgr(max_concurrent=3)
        adm = _lane_only_admission(mgr)
        mgr.set_cap_raise_listener(adm.lane.pump)
        granted: list[str] = []

        mgr.set_effective_cap(1)
        await adm.admit("taskrunner:r:a")
        parked = await self._park(adm, granted, "b")
        assert granted == [] and adm.lane.waiting == 1

        assert mgr.set_effective_cap(None) == 3

        await await_until(parked)
        assert granted == ["b"]

    @pytest.mark.asyncio
    async def test_a_manager_with_no_listener_registered_is_unaffected(self) -> None:
        mgr = _mgr(max_concurrent=2)
        mgr._queue.append({"task": "queued work", "parent_session_key": "p", "batch_id": ""})
        mgr._spawn_stagger_secs = 0.0
        mgr._last_spawn_ts = 0.0
        mgr.spawn = MagicMock(return_value=None)  # type: ignore[method-assign]
        mgr._emit_queue_depth = MagicMock()  # type: ignore[method-assign]
        mgr.set_effective_cap(1)
        assert mgr.set_effective_cap(2) == 2  # the queue still drains
        mgr.spawn.assert_called_once()


class TestSubscription:
    def test_manager_registers_on_the_process_watcher(self, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")  # main's prefixes; on is pinned below
        mgr = _mgr()
        subs = [s for s in live.watch().subscriptions() if s.name == "SubagentManager"]
        assert len(subs) == 1
        assert subs[0].prefixes == SubagentManager.LIVE_CONFIG_PATHS
        assert mgr._config_sub is subs[0]

    @pytest.mark.usefixtures("runtime_fabric_on")
    def test_on_the_manager_also_watches_the_sharing_switches(self) -> None:
        mgr = _mgr()
        subs = [s for s in live.watch().subscriptions() if s.name == "SubagentManager"]
        assert len(subs) == 1
        assert subs[0].prefixes == (
            *SubagentManager.LIVE_CONFIG_PATHS,
            "agent.acp_backend",
            "agent.chat_runtime_sharing_harnesses",
            "dashboard.feature_previews",
        )
        assert mgr._config_sub is subs[0]

    def test_watched_paths_are_under_the_subscribed_prefixes(self) -> None:
        for path in SubagentManager.LIVE_CONFIG_PATHS:
            assert path.startswith("agent.") or path == "session.pool_size"


class TestEndToEndThroughConfigWatch:
    @pytest.mark.asyncio
    async def test_a_file_write_reaches_the_manager(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "config.json"
        local = tmp_path / "config.local.json"
        _write(cfg_file, {"agent": {"max_subagents": 4, "subagent_timeout_secs": 900}})
        with (
            patch("kiro_crew.config.loader.config_path", return_value=cfg_file),
            patch("kiro_crew.config.loader.config_local_path", return_value=local),
            patch("kiro_crew.config.live._WATCH", ConfigWatch(poll_interval_secs=0.05)),
        ):
            watch = live.watch()
            mgr = _mgr(max_concurrent=4)
            watch.prime(KiroCrewConfig.load())
            _write(
                cfg_file,
                {
                    "agent": {
                        "max_subagents": 6,
                        "subagent_timeout_secs": 600,
                        "subagent_max_turns": 9,
                    }
                },
            )
            change = await watch.refresh_now()

        assert change is not None
        assert {"agent.max_subagents", "agent.subagent_timeout_secs"} <= change.changed
        assert mgr.max_concurrent == 6
        assert mgr._default_timeout == 600
        # A turn limit the file still stores is a retired key: the manager keeps the
        # one it was built with.
        assert mgr._default_turn_limit == 100


#: Each switch that makes this gateway's chats stop sharing an engine.
#: The live switches. The runtime fabric itself is frozen at gateway start, and the
#: retired ``chat_runtime_sharing`` preview moves nothing.
_UNSHARED_SWITCHES = [
    {"agent": {"acp_backend": "claude"}},
    {"agent": {"chat_runtime_sharing_harnesses": {"kas": False}}},
]


@pytest.mark.usefixtures("runtime_fabric_on")
class TestALiveSharingSwitchMovesTheAutoCap:
    """The auto cap is 64 where chats share and 32 where they do not, and a live switch
    of the backend or a sharing switch moves it both ways with no restart."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("unshared", _UNSHARED_SWITCHES, ids=["backend", "harness switch"])
    async def test_to_unshared_and_back(self, tmp_path: Path, monkeypatch, unshared) -> None:
        import kiro_crew.subagent as subagent
        from kiro_crew import limits_off

        monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
        cfg_file = tmp_path / "config.json"
        local = tmp_path / "config.local.json"
        _write(cfg_file, {"agent": {}})
        with (
            patch("kiro_crew.config.loader.config_path", return_value=cfg_file),
            patch("kiro_crew.config.loader.config_local_path", return_value=local),
            patch("kiro_crew.config.live._WATCH", ConfigWatch(poll_interval_secs=0.05)),
        ):
            watch = live.watch()
            mgr = _mgr(max_concurrent=4)
            watch.prime(KiroCrewConfig.load())
            await mgr.reconfigure(live.adopted())
            assert mgr.user_max_concurrent == 64
            _write(cfg_file, unshared)
            assert await watch.refresh_now() is not None
            assert limits_off.shares_processes() is False
            assert mgr.user_max_concurrent == 32
            _write(cfg_file, {"agent": {}})
            assert await watch.refresh_now() is not None
            assert limits_off.shares_processes() is True
            assert mgr.user_max_concurrent == 64
