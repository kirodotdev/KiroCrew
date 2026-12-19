"""Main's own tests for ``test_subagent_config_hot_reload.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _hot_reload_helpers import change

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.subagent import SubagentManager


def _mgr(max_concurrent: int = 4) -> SubagentManager:
    mgr = SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        max_concurrent=max_concurrent,
        default_turn_limit=100,
        default_timeout=1800,  # flake-ok: main's own config value, not a wait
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


class TestSubscription:

    def test_watched_paths_are_under_the_subscribed_prefixes(self) -> None:
        for path in SubagentManager.LIVE_CONFIG_PATHS:
            assert path.startswith("agent.") or path == "session.pool_size"
