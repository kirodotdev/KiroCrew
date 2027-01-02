"""With the runtime fabric off, the session handle's liveness seams give main's answers.

Each test sets the switch off itself and pins the value main gives for the same
input. Where the on path calls a fabric function, that function is replaced by one
that would change the answer, so a seam that reads on while the switch is off turns
its test red.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from acp_tool_silence_helpers import _TICK, _tool_call, _Turn, _update, install_tick_clock

from kiro_crew.acp import session_handle, session_handle_updates
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, LivenessOracle
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import AGENT_STARTED_REQUEST_ID
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
)

_READ = _tool_call("tc-read", kind="read", kiro={}, raw={"path": "some-file"})


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _handle() -> AcpSessionHandle:
    runtime = MagicMock()
    runtime.pid = None
    return AcpSessionHandle("sid", asyncio.Queue(), runtime)


def _frame(handle: AcpSessionHandle, update: dict) -> None:
    handle._handle_update(
        JsonRpcMessage(method="session/update", params={"sessionId": "sid", "update": update})
    )


@pytest.mark.asyncio
async def test_off_a_handle_builds_mains_oracle_class():
    """Main: ``LivenessOracle``. On, a ``DispatchLoopOracle`` that shares readings."""
    assert type(_handle()._oracle) is LivenessOracle


@pytest.mark.asyncio
async def test_off_a_held_hook_list_is_no_call_in_flight():
    """Main: a held hook task is not a tool, so no call is in flight (True)."""
    handle = _handle()
    handle._hook_tasks.add(MagicMock())
    assert handle._no_tool_in_flight() is True


@pytest.mark.asyncio
async def test_off_no_park_state_is_reported(monkeypatch: pytest.MonkeyPatch):
    """Main has no park report: the agent budget hears nothing."""
    from kiro_crew.acp import turn_park

    reported = MagicMock()
    monkeypatch.setattr(turn_park, "note_park_state", reported)
    session_handle_updates._note_park(_handle(), restart=True)
    session_handle_updates._note_park(_handle(), parkable=True)
    assert reported.call_count == 0


@pytest.mark.asyncio
async def test_off_a_finished_call_leaves_no_tool_dispatched(monkeypatch: pytest.MonkeyPatch):
    """Main: after the only call's terminal frame, nothing is dispatched (False)."""
    from kiro_crew.acp import fabric_session_handle_updates

    monkeypatch.setattr(fabric_session_handle_updates, "tool_or_child_running", lambda *a: True)
    handle = _handle()
    call = _tool_call("tc-a", kind="execute", kiro={"toolName": "shell"}, raw={"command": "true"})
    _frame(handle, call)
    _frame(
        handle,
        {"sessionUpdate": "tool_call_update", "toolCallId": "tc-a", "status": "completed"},
    )
    assert handle._tool_dispatched is False
    assert handle._stale_eligible is True


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        session_handle, "_CANCEL_GRACE_SECS", 4 * _TICK
    )  # flake-ok: tick-clock grace
    return install_tick_clock(monkeypatch)


@pytest.mark.asyncio
async def test_off_a_stall_end_without_an_answer_notes_nothing(clock, monkeypatch):
    """Main: an agent-started turn's stall ends in tool-stall recovery, queue untouched."""
    from kiro_crew.acp import fabric_session_handle_watchdog

    noted = MagicMock()
    monkeypatch.setattr(fabric_session_handle_watchdog, "note_stalled_left", noted)
    turn = _Turn(clock, lambda tick, handle: [], backend=ACP_BACKEND_KAS, answers_cancel=False)
    events = [
        ev
        async for ev in turn.handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=AGENT_STARTED_REQUEST_ID
        )
    ]
    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.queue.tick == 0
    assert noted.call_count == 0


@pytest.mark.asyncio
async def test_off_an_answered_stall_end_notes_nothing(clock, monkeypatch):
    """Main: the answered stall ends in tool-stall recovery; nothing is noted."""
    from kiro_crew.acp import fabric_session_handle_watchdog

    noted = MagicMock()
    monkeypatch.setattr(fabric_session_handle_watchdog, "note_stalled_left", noted)

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        if tick == 1:
            return [_update(_READ)]
        if turn.cancelled_at is not None:
            return [JsonRpcMessage(id=1, result={"stopReason": "cancelled"})]
        return []

    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS, answers_cancel=False)
    first = await turn.prompt()
    assert first[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert noted.call_count == 0
