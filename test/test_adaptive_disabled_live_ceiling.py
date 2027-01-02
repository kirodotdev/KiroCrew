"""A switched-off adaptive controller reports the subagent limit in force.

With ``agent.adaptive_concurrency`` off, a live edit of ``agent.max_subagents``
reaches the subagent manager at once (``SubagentManager.apply_limits``). The
controller's state is what ``resource_status.adaptive_exec_cap()``, the spawn
tool's description and the Tasks & capacity card's Subagent runs lane read as
the cap in force, so it must name the manager's new limit as soon as the edit
lands, with or without a tick. With the switch on, the published ceiling moves
on the next tick, as the policy re-reads it there.
"""

from __future__ import annotations

import json
import re

import pytest
from test_adaptive_controller import _cfg, _clean, _controller, _real_manager

from kiro_crew import resource_status
from kiro_crew.adaptive import controller as ctl_mod
from kiro_crew.dashboard import session_health
from kiro_crew.dashboard.handlers import tasks as tasks_handler
from kiro_crew.mcp_tools.spawn_parts import schemas as spawn_schemas

pytestmark = [pytest.mark.timeout(60), pytest.mark.usefixtures("close_subagent_managers")]


def _readings(mgr) -> tuple[int, list[int], dict]:
    """What a Bot and a person read: the cap in force, the spawn tool's
    "up to N" figures and the summary's Subagent runs lane."""
    told = sorted(
        {
            int(n)
            for n in re.findall(
                r"run up to (\d+) sub-agents concurrently", json.dumps(spawn_schemas.schemas())
            )
        }
    )
    snapshot = session_health.HealthSnapshot(subagents_cap=mgr.max_concurrent, subagents_running=0)
    monitor = session_health.SessionHealthMonitor(include_log_scan=False)
    lane = tasks_handler._summary_sync(None, snapshot, monitor)["lanes"]["subagents"]
    return resource_status.adaptive_exec_cap(), told, lane


@pytest.mark.asyncio
@pytest.mark.parametrize("new_cap", [4, 12])
@pytest.mark.parametrize("ticks", [0, 1, 20])
async def test_switched_off_controller_follows_a_live_ceiling_edit(new_cap, ticks):
    mgr = _real_manager(8)
    ctl, clock = _controller(mgr)  # type: ignore[arg-type]
    ctl_mod.register(ctl)
    try:
        await ctl.step(_clean(clock.t))
        ctl.apply_config(_cfg(adaptive_concurrency=False))
        mgr.apply_limits(
            _cfg(adaptive_concurrency=False, max_subagents=new_cap), max_concurrent=new_cap
        )
        assert mgr.max_concurrent == new_cap

        stale_ticks = 0
        for _ in range(ticks):
            clock.advance(5)
            await ctl.step(_clean(clock.t))
            stale_ticks += ctl.state()["exec_ceiling"] != new_cap

        cap, told, lane = _readings(mgr)
        assert stale_ticks == 0
        assert ctl.state()["exec_ceiling"] == new_cap
        assert cap == new_cap
        assert told == [new_cap]
        assert lane["effective"] == new_cap and lane["user_max"] == new_cap
        assert resource_status.adaptive_summary_lines()[-1].endswith(f"user max {new_cap}")
    finally:
        ctl_mod.register(None)


@pytest.mark.asyncio
async def test_enabled_controller_still_takes_the_ceiling_on_its_tick():
    mgr = _real_manager(8)
    ctl, clock = _controller(mgr)  # type: ignore[arg-type]
    ctl_mod.register(ctl)
    try:
        await ctl.step(_clean(clock.t))
        mgr.apply_limits(_cfg(max_subagents=4), max_concurrent=4)
        # Between ticks the state keeps the policy's own ceiling.
        assert ctl.state()["exec_ceiling"] == 8
        clock.advance(5)
        await ctl.step(_clean(clock.t))
        state = ctl.state()
        assert state["exec_ceiling"] == 4 and state["effective_exec_cap"] == 4
        assert resource_status.adaptive_exec_cap() == 4

        # Switched off, edited, then back on: the published ceiling is the
        # manager's throughout, and the re-enabled cap starts from it.
        ctl.apply_config(_cfg(adaptive_concurrency=False))
        mgr.apply_limits(_cfg(adaptive_concurrency=False, max_subagents=6), max_concurrent=6)
        assert ctl.state()["exec_ceiling"] == 6
        ctl.apply_config(_cfg(adaptive_concurrency=True))
        state = ctl.state()
        assert state["exec_ceiling"] == 6 and state["effective_exec_cap"] == 6
    finally:
        ctl_mod.register(None)
