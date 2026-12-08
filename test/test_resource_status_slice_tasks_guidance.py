"""``resource_status``: a slice near its task ceiling is not "ample headroom".

The injected ``[RESOURCES]`` line raised by the slice's task count tells the
agent to avoid large sub-agent waves and to "call the resource_status tool to
re-check". The tool must not then answer that same reading with "ample
headroom right now" (or "proceed with normal caution" when the memory figure
is unreadable): past ``pids.max`` every agent under the slice fails to fork.

Every read is pinned: the probe returns a real ``ResourceStatus`` snapshot, the
spawn floor is met, no adaptive controller, no caller memory block, no temp
block. Nothing touches a gateway, a cgroup or the network.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.resource_status import (
    _SLICE_TASKS_TIGHT_RATIO,
    POSTURE_AMPLE,
    POSTURE_UNKNOWN,
    ResourceStatus,
    SpawnFloorReading,
)

_LIMIT = 8192
# The first task count inside the tight band, derived from the production ratio.
_AT_BAND = math.ceil(_SLICE_TASKS_TIGHT_RATIO * _LIMIT)


def _status(posture: str, *, tasks: int, limit: int) -> ResourceStatus:
    return ResourceStatus(
        available_gb=24.0 if posture == POSTURE_AMPLE else -1.0,
        cpu_count=16,
        load_per_cpu=0.2,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=2.0,
        slice_tasks=tasks,
        slice_tasks_limit=limit,
        slice_tasks_own=tasks,
    )


def _run(rstatus: ResourceStatus) -> str:
    spawn = SpawnFloorReading(floor_gb=2.0, available_gb=16.0, min_start_gb=2.15)
    cfg = SimpleNamespace(load=staticmethod(lambda: object()))
    with (
        patch("kiro_crew.resource_status.probe", return_value=rstatus),
        patch("kiro_crew.resource_status.spawn_floor_reading", return_value=spawn),
        patch("kiro_crew.resource_status.temp_headroom_lines", return_value=[]),
        patch("kiro_crew.resource_status.adaptive_state", return_value=None),
        patch("kiro_crew.mcp_tools.spawn.KiroCrewConfig", cfg),
        patch("kiro_crew.mcp_tools.spawn.resolve_max_subagents", lambda _c: 8),
        patch("kiro_crew.mcp_tools.spawn._live_adaptive_state", return_value=None),
        patch("kiro_crew.mcp_tools.spawn.session_memory_lines", return_value=[]),
        patch("kiro_crew.mcp_tools.spawn._caller_runs_remotely", return_value=False),
    ):
        return _call_tool_inner("resource_status", {})


def _guidance(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("Guidance:")]


@pytest.mark.parametrize("posture", [POSTURE_AMPLE, POSTURE_UNKNOWN])
def test_a_slice_near_its_task_ceiling_is_named_in_the_guidance(posture: str) -> None:
    rstatus = _status(posture, tasks=_AT_BAND, limit=_LIMIT)
    assert rstatus.slice_tasks_tight
    # The advisory the agent was injected with points it at this tool.
    line = rstatus.context_line()
    assert "near its task ceiling" in line and "resource_status" in line

    out = _run(rstatus)

    slice_rows = [row for row in out.splitlines() if "Agent slice tasks:" in row]
    assert len(slice_rows) == 1, out
    assert f"{_AT_BAND} of {_LIMIT} tasks" in slice_rows[0], slice_rows[0]
    assert slice_rows[0].endswith("— TIGHT"), slice_rows[0]
    guidance = _guidance(out)
    assert len(guidance) == 1, out
    assert "ample headroom" not in guidance[0], (
        "the tool calls a slice one fork from its task ceiling ample headroom: " + guidance[0]
    )
    assert "normal caution" not in guidance[0], guidance[0]
    assert "task ceiling" in guidance[0], guidance[0]
    # The tool repeats the advisory's own reading, so the two cannot disagree.
    assert guidance[0] == "Guidance: " + line.removeprefix("[RESOURCES] ")


def test_a_slice_outside_the_band_keeps_the_ample_guidance() -> None:
    rstatus = _status(POSTURE_AMPLE, tasks=_AT_BAND - 1, limit=_LIMIT)
    assert not rstatus.slice_tasks_tight
    out = _run(rstatus)
    assert _guidance(out) == [
        "Guidance: ample headroom right now — nothing is reserved, so it can change before you act."
    ]
