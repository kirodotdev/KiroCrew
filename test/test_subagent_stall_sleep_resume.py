"""A host sleep must not read as idle time on a running subagent.

The reaper's other ages (startup, first prompt, run deadline) are measured on the
monotonic clock (``awake_now``, which is ``time.monotonic()`` off Windows). The idle-stall flag read ``time.time() - last_activity``, so a
sleep that moved the wall clock but not the monotonic clock marked every running
subagent stalled two sweeps after wake.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard.ws import build_subagent_snapshot
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

_WALL0 = 1_800_000_000.0
_MONO0 = 5_000.0


def _manager() -> SubagentManager:
    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), stall_idle_secs=120)
    mgr._fire_event = AsyncMock()
    return mgr


def _running_info() -> SubagentInfo:
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    info.turns = 1
    info.last_activity = _WALL0
    info._exec_started_mono = _MONO0
    info._last_activity_mono = _MONO0
    return info


async def _two_sweeps(mgr: SubagentManager, info: SubagentInfo, wall: float, mono: float) -> None:
    clock = SimpleNamespace(time=lambda: wall, monotonic=lambda: mono)
    with (
        patch("kiro_crew.subagent.time", clock),
        patch("kiro_crew.subagent.awake_now", lambda: clock.monotonic()),
        patch("kiro_crew.subagent.record_slow_command"),
    ):
        await mgr._maybe_flag_stall(info.id, info, wall)
        clock.time = lambda: wall + 60
        clock.monotonic = lambda: mono + 60
        await mgr._maybe_flag_stall(info.id, info, wall + 60)


@pytest.mark.asyncio
@pytest.mark.parametrize("sleep_secs", [3_600.0, 8 * 3_600.0])
async def test_sleep_does_not_flag_a_running_subagent_stalled(sleep_secs: float) -> None:
    mgr = _manager()
    info = _running_info()
    await _two_sweeps(mgr, info, _WALL0 + 30 + sleep_secs, _MONO0 + 30)
    assert info.stalled is False
    mgr._fire_event.assert_not_called()


@pytest.mark.asyncio
async def test_awake_silence_still_flags_a_running_subagent_stalled() -> None:
    mgr = _manager()
    info = _running_info()
    await _two_sweeps(mgr, info, _WALL0 + 300, _MONO0 + 300)
    assert info.stalled is True


@pytest.mark.asyncio
async def test_a_stall_after_a_sleep_reports_only_the_awake_silence() -> None:
    mgr = _manager()
    info = _running_info()
    await _two_sweeps(mgr, info, _WALL0 + 300 + 3_600, _MONO0 + 300)
    assert info.stalled is True
    mgr._fire_event.assert_awaited_once_with(
        "subagent_stalled", info, {"stalled": True, "idle_secs": 360}
    )


def test_a_reconnect_snapshot_reports_the_same_span_as_the_live_stall() -> None:
    info = _running_info()
    info.stalled = True
    clock = SimpleNamespace(time=lambda: _WALL0 + 360 + 3_600, monotonic=lambda: _MONO0 + 360)
    with (
        patch("kiro_crew.dashboard.ws.time", clock),
        patch("kiro_crew.platform_compat.awake_now", clock.monotonic),
    ):
        data = build_subagent_snapshot(info, now=_WALL0 + 360 + 3_600)
    assert data["idle_secs"] == 360
