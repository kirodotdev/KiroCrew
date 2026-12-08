"""A reconnect's replay of a running KAS engine sub-agent's card keeps its tool count.

The card's tracker counts every tool call the child makes (``child_tool_frame``) and
each live ``subagent_tool`` frame carries that count and the call's id. A page that
reconnects mid-run gets the card back as one ``subagent_snapshot`` built from
``DashboardState.native_subagent_snapshots`` (``frame_extras`` are spread into the
frame, ``dashboard/ws.py``). A managed run's snapshot carries ``tool_count`` and
``last_tool_call_id`` (``ws.build_subagent_snapshot``), and the page reads both: the
count is its age test against live frames (``isStaleSnapshot``) and the chip row's
"N tools", the id matches a later rename of the newest call. This test drives the
card through the real roster pre-pass, sync and activity handler, then reads the
replay.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.chat_runner as cr
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.state import DashboardState

FIXTURE = Path(__file__).parent / "fixtures" / "kas_native_subagents" / "two-helpers-turn.jsonl"


def _recorded() -> list[dict[str, Any]]:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()[1:]
    return [json.loads(line)["params"] for line in lines]


def _kiro(p: dict[str, Any]) -> dict[str, Any]:
    return p["update"].get("_meta", {}).get("kiro", {})


def _first_child_and_call(params: list[dict[str, Any]]) -> tuple[str, str]:
    """The recorded turn's first child, and the id of that child's first tool call."""
    child = next(
        _kiro(p)["agentSubtaskId"] for p in params if _kiro(p).get("kind") == "agent-subtask"
    )
    call = next(
        p["update"]["toolCallId"]
        for p in params
        if _kiro(p).get("agentSubtaskId") == child and _kiro(p).get("kind") != "agent-subtask"
    )
    return child, call


def _with_more_calls(params: list[dict[str, Any]], calls: int) -> list[dict[str, Any]]:
    """The recorded turn, the first child running *calls* shell calls instead of one.

    Each extra call is the recorded call's frames under a new id, sent right after
    it, so every other frame stays as the engine sent it.
    """
    _, first_call = _first_child_and_call(params)
    mine = [p for p in params if p["update"].get("toolCallId") == first_call]
    assert mine
    out: list[dict[str, Any]] = []
    for p in params:
        out.append(p)
        if p is mine[-1]:
            for n in range(1, calls):
                for frame in mine:
                    copy = json.loads(json.dumps(frame))
                    copy["update"]["toolCallId"] = f"{first_call}-{n}"
                    out.append(copy)
    return out


def _engine_turn() -> tuple[Any, Any, Any]:
    state = MagicMock()
    state._native_cards = {}
    slot = MagicMock()
    slot.key = "chat-1"
    slot._native_subagent_tracker = {}
    slot._native_subagent_output = {}
    state._slots = {slot.key: slot}
    turn = SimpleNamespace(
        state=state,
        slot=slot,
        _native_tracker=slot._native_subagent_tracker,
        _native_tc_card={},
        _native_child_tc=set(),
        _native_card_output=slot._native_subagent_output,
        _native_card_output_len={},
        _native_result_seen=set(),
        # The session registered the engine's sub-agent tool: an engine turn.
        _engine_children=True,
        _engine_dispatch_tasks={},
        _engine_turn_key="",
        _turn_native_activity=False,
        client=SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS)),
    )
    return state, slot, turn


def _handle(sid: str) -> AcpSessionHandle:
    rt = MagicMock()
    rt.acp_backend = ACP_BACKEND_KAS
    rt.pid = None
    rt._remote_workspace = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    return AcpSessionHandle(sid, asyncio.Queue(), rt)


async def _play(params: list[dict[str, Any]], turn: Any, upto: int) -> None:
    handle = _handle(params[0]["sessionId"])
    for p in params[:upto]:
        msg = JsonRpcMessage(method="session/update", params=p)
        for event in handle._handle_update_frame(msg) or []:
            if event.kind == EVENT_SUBAGENT_LIST:
                await cr._on_subagent_list(turn, event)
            elif event.kind == EVENT_SUBAGENT_ACTIVITY:
                await cr._on_subagent_activity(turn, event)


def _live_tool_frames(state: Any, card: str) -> list[dict[str, Any]]:
    return [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args[0] == "subagent_tool" and c.args[1]["id"] == card
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("calls", [1, 5, 30])
async def test_a_running_engine_cards_replay_carries_its_tool_count_and_newest_call(
    calls: int,
) -> None:
    params = _with_more_calls(_recorded(), calls)
    child, _ = _first_child_and_call(params)
    # Stop the turn while the first child is still running: before its dispatch
    # frame says ``completed``.
    end = next(
        i
        for i, p in enumerate(params)
        if p["update"].get("status") == "completed"
        and _kiro(p).get("kind") == "agent-subtask"
        and _kiro(p).get("agentSubtaskId") == child
    )
    state, slot, turn = _engine_turn()
    await _play(params, turn, end)

    card = f"native:{child}"
    live = _live_tool_frames(state, card)
    assert live[-1]["tool_count"] == calls  # what the open page was told

    [replay] = [
        s
        for s in DashboardState.native_subagent_snapshots(state)
        if s["id"] == card and not s["done"]
    ]
    extras = replay["frame_extras"]
    # What a reconnecting page is told: the same count and the newest call's id.
    assert extras.get("tool_count") == calls
    assert extras.get("last_tool_call_id") == live[-1]["tool_call_id"]
