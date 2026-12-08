"""Session health reads the ACP session handle behind a kiro-cli / KAS chat's provider.

On the unified runtime path (kiro-cli and KAS) the slot's ``_acp_client`` is the
``AcpSessionProvider`` the turn claimed (``turn_admission`` publishes
``provider.client``), and the liveness facts the health snapshot reads --
``is_turn_active``, ``awaiting_permission``, ``_tool_dispatched``,
``_inflight_tool``, ``parked_for_secs``, ``_ingress_seq`` -- live on the
``AcpSessionHandle`` behind it (``provider._handle``), as
``engine_subagent_cards`` already reads them. Read off the provider they are all
missing, so the snapshot sees no in-flight tool: a Bot blocked in
``spawn_sub_agents`` on running children is never ``waiting_children`` and is
called ``stalled`` once ten minutes pass.

Real ``AcpSessionHandle``, real ``AcpSessionProvider`` around it, real
``_ChatSlot``, the real ``snapshot_state`` and monitor; the clock is the
injected ``mono_now``.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from kiro_crew.acp.liveness import ToolCallState
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.dashboard import session_health as sh
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.session_directive import CORE_MCP_SERVER

SLOT = "chat-1-1"


class _RunningTask:
    """The slot's turn task: not done, so ``_ChatSlot.turn_running`` is True."""

    def done(self) -> bool:
        return False


def _provider_with_tool(
    tool: ToolCallState,
) -> tuple[AcpSessionProvider, AcpSessionHandle]:
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = None
    handle = AcpSessionHandle("sA", asyncio.Queue(), rt)
    handle._turn_done.clear()  # a prompt is in flight
    # The dispatch path's own writes for a tool_call frame (session_handle_updates).
    handle._tool_dispatched = True
    handle._tool_tracker.dispatch("call-1", tool, None)
    return AcpSessionProvider(handle, rt), handle


def _slot(provider: AcpSessionProvider) -> _ChatSlot:
    slot = _ChatSlot(SLOT)
    slot.task = _RunningTask()  # type: ignore[assignment]
    # What turn_admission publishes: ``getattr(client, "client", None)`` of the
    # claimed AcpProvider, which is the AcpSessionProvider on the runtime path.
    slot._acp_client = provider  # type: ignore[assignment]
    return slot


def _state(slot: _ChatSlot, children: int) -> SimpleNamespace:
    running = [SimpleNamespace(parent_session_key=f"dashboard:{SLOT}") for _ in range(children)]
    return SimpleNamespace(
        _slots={SLOT: slot},
        subagents=SimpleNamespace(running=running, max_concurrent=4, running_count=children),
    )


def _wave_tool(dispatch_ts: float) -> ToolCallState:
    return ToolCallState(
        title="spawn_sub_agents",
        command="{}",
        dispatch_ts=dispatch_ts,
        mcp_server_name=CORE_MCP_SERVER,
        tool_name="spawn_sub_agents",
    )


def _compute(mon: sh.SessionHealthMonitor, state, mono: float) -> dict:
    snap = sh.snapshot_state(state, now=1_700_000_000.0 + mono, mono_now=mono)
    return mon.compute(snap)


def test_the_snapshot_sees_the_in_flight_tool_of_a_runtime_path_chat():
    provider, _handle = _provider_with_tool(_wave_tool(dispatch_ts=100.0))
    snap = sh.snapshot_slot(_slot(provider), children_running=3, mono_now=160.0)
    assert snap.turn_active is True
    assert snap.tool_dispatched is True
    assert snap.inflight_tool_name == "spawn_sub_agents"
    assert snap.inflight_dispatch_age_secs == 60.0


def test_a_bot_waiting_on_its_running_wave_is_waiting_children_not_stalled():
    """Three children run for 15 minutes; the parent's spawn_sub_agents call blocks."""
    provider, _handle = _provider_with_tool(_wave_tool(dispatch_ts=0.0))
    state = _state(_slot(provider), children=3)
    mon = sh.SessionHealthMonitor(include_log_scan=False)
    seen = []
    for mono in range(0, 901, 15):
        out = _compute(mon, state, float(mono))
        seen.append(out["slots"][SLOT]["classification"])
        assert out["stalled"] == {}, f"stalled at {mono}s while 3 children run"
    assert set(seen) == {sh.HEALTH_WAITING_CHILDREN}
    assert out["waiting"][0]["key"] == SLOT
    assert "in spawn_sub_agents" in out["slots"][SLOT]["evidence"]


def test_the_wedge_evidence_names_the_tool_that_never_returned():
    """A shell call with no children and nothing moving is still a stall at 600 s,
    and its evidence names the call that never returned."""
    provider, _handle = _provider_with_tool(
        ToolCallState(
            title="Running: make",
            command="make",
            dispatch_ts=0.0,
            is_shell=True,
            tool_name="execute_bash",
        )
    )
    state = _state(_slot(provider), children=0)
    mon = sh.SessionHealthMonitor(include_log_scan=False)
    assert _compute(mon, state, 0.0)["stalled"] == {}
    assert _compute(mon, state, 599.0)["stalled"] == {}
    out = _compute(mon, state, 600.0)
    assert SLOT in out["stalled"]
    assert any("execute_bash dispatched 600s ago" in e for e in out["stalled"][SLOT]["evidence"])
