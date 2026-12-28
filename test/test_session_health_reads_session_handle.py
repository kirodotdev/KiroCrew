"""Session health reads a kiro-cli or KAS chat's turn off its session handle.

On that path turn admission publishes the turn's ``AcpSessionProvider`` as the slot's
``_acp_client``, and the turn's in-flight tool lives on the ``AcpSessionHandle``
behind it. Both are built for real here, on a real ``_ChatSlot``, and the
``spawn_sub_agents`` call is dispatched through the handle's own update path.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from acp_tool_silence_helpers import _tool_call, _update
from guide_route_helpers import in_dashboard_turn

from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.dashboard import session_health as sh
from kiro_crew.dashboard.state import _ChatSlot

_KEY = "chat-1-1"
_SPAWN = _tool_call(
    "tc-ssa",
    kind="other",
    kiro={"toolName": "spawn_sub_agents", "mcpServerName": "kirocrew-core"},
    raw={"agents": [{"task": "build"}, {"task": "test"}, {"task": "docs"}]},
)


def _bot_in_a_wave(monkeypatch) -> _ChatSlot:
    """A dashboard chat whose turn dispatched ``spawn_sub_agents`` and is waiting on it."""
    runtime = AcpRuntime(sandbox_mode="off")
    monkeypatch.setattr(runtime, "is_alive", lambda: True)  # no process is spawned
    handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
    handle._turn_done.clear()  # the turn's prompt is in flight
    handle._handle_update(_update(_SPAWN))
    slot = in_dashboard_turn(_ChatSlot(_KEY))
    slot._acp_client = AcpSessionProvider(handle, runtime, session_key=f"dashboard:{_KEY}")
    return slot


def _health_at(monitor: sh.SessionHealthMonitor, slot: _ChatSlot, children: int, mono: float):
    child = SimpleNamespace(parent_session_key=f"dashboard:{_KEY}")
    state = SimpleNamespace(
        subagents=SimpleNamespace(running=[child] * children), _slots={_KEY: slot}
    )
    return monitor.compute(sh.snapshot_state(state, mono_now=mono))


def test_a_bot_waiting_on_its_running_wave_is_waiting_children_not_stalled(monkeypatch):
    slot = _bot_in_a_wave(monkeypatch)
    monitor = sh.SessionHealthMonitor(include_log_scan=False)
    start = time.monotonic()
    _health_at(monitor, slot, 3, start)

    later = _health_at(monitor, slot, 3, start + sh.STALL_AFTER_SECS + 1)

    assert later["stalled"] == {}
    assert later["slots"][_KEY]["classification"] == sh.HEALTH_WAITING_CHILDREN
    assert later["slots"][_KEY]["evidence"] == ["3 child run(s) active", "in spawn_sub_agents"]


def test_a_wedged_call_is_stalled_naming_the_tool_that_never_returned(monkeypatch):
    slot = _bot_in_a_wave(monkeypatch)
    monitor = sh.SessionHealthMonitor(include_log_scan=False)
    start = time.monotonic()
    _health_at(monitor, slot, 0, start)

    later = _health_at(monitor, slot, 0, start + sh.STALL_AFTER_SECS + 1)

    evidence = later["stalled"][_KEY]["evidence"]
    assert any(line.startswith("tool spawn_sub_agents dispatched ") for line in evidence), evidence
