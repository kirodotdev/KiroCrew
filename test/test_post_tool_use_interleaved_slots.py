"""Two dashboard slots whose shell calls finish interleaved each fire their own PostToolUse.

Two workers of one agent run a shell call each. The second slot's call starts after
the first's, and its result arrives while the first slot's PostToolUse is still
running. Each turn loop must fire PostToolUse once, on its own terminal result,
under its own session key and with its own call's input, whatever the other slot
is doing. Run it with the runtime fabric switch on and off: the firing path is the
same in both.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import _complete_event, _make_slot, _make_state

from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, HOOK_EVENT_PRE_TOOL_USE
from kiro_crew.providers.base import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)

# Every wait below is on a signal the other turn sets; the bound only turns a turn
# that never sets it into a named failure instead of a hung worker.
_WAIT_SECS = 20.0


def _call(call_id: str, command: str) -> list[LLMEvent]:
    params = {"command": command}
    common = {
        "tool_call_id": call_id,
        "title": f"Running: {command}",
        "tool_kind": "execute",
        "raw_tool_params": params,
        "tool_input": json.dumps(params, indent=2),
    }
    return [
        LLMEvent(kind=EVENT_TOOL_CALL, **common),
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id=f"req-{call_id}",
            raw_params_trusted=True,
            is_shell=True,
            shell_classified=True,
            **common,
        ),
    ]


def _result(call_id: str, output: str) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_output=output, tool_final=True
    )


def _script(steps: list):
    """An event stream that yields each event and, between them, waits on or sets a signal."""

    async def stream():
        for step in steps:
            if isinstance(step, LLMEvent):
                yield step
            elif isinstance(step, asyncio.Event):
                await asyncio.wait_for(step.wait(), _WAIT_SECS)
            else:
                step()

    return stream()


def _client(steps: list) -> AsyncMock:
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    client.capabilities = capabilities_for(ACP_BACKEND_KAS)
    calls = {"n": 0}

    def _stream(*_a, **_kw):
        calls["n"] += 1
        return _script([*steps, _complete_event()] if calls["n"] == 1 else [_complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    return client


@pytest.mark.asyncio
async def test_interleaved_shell_results_on_two_slots_each_fire_their_own_post_tool_use(tmp_path):
    state, _unused = _make_state(tmp_path)
    first, second = _make_slot("chat-4-rf", trust=True), _make_slot("chat-3-rf", trust=True)
    first_called, second_called = asyncio.Event(), asyncio.Event()
    first_post_running, second_post_done = asyncio.Event(), asyncio.Event()
    fires: list[tuple[str, str, dict | None]] = []

    async def _fire(event, *_a, **kw):
        key = kw.get("session_key") or ""
        fires.append((event, key, kw.get("tool_input")))
        if event == HOOK_EVENT_POST_TOOL_USE and first.key in key:
            # The first slot's PostToolUse is still running when the second's result lands.
            first_post_running.set()
            await asyncio.wait_for(second_post_done.wait(), _WAIT_SECS)
        elif event == HOOK_EVENT_POST_TOOL_USE and second.key in key:
            second_post_done.set()
        return []

    state._hook_store.fire = AsyncMock(side_effect=_fire)
    clients = {
        first.key: _client(
            [
                *_call("tc-a", "echo RFTAG-a"),
                first_called.set,
                second_called,
                _result("tc-a", "RFTAG-a"),
            ]
        ),
        second.key: _client(
            [
                first_called,
                *_call("tc-b", "echo RFTAG-b"),
                second_called.set,
                first_post_running,
                _result("tc-b", "RFTAG-b"),
            ]
        ),
    }

    async def _get_or_create(session_key, *_a, **_kw):
        [client] = [c for k, c in clients.items() if k in session_key]
        return client, True, False

    state.sessions.get_or_create = AsyncMock(side_effect=_get_or_create)

    async def _turn(slot):
        await chat_runner._run_chat(state, slot, "run the shell task")
        if slot.task:
            await slot.task

    with patch("kiro_crew.dashboard.chat.sel"):
        await asyncio.wait_for(asyncio.gather(_turn(first), _turn(second)), _WAIT_SECS * 3)

    for slot, command in ((first, "echo RFTAG-a"), (second, "echo RFTAG-b")):
        mine = [(ev, ti) for ev, key, ti in fires if slot.key in key]
        posts = [ti for ev, ti in mine if ev == HOOK_EVENT_POST_TOOL_USE]
        pres = [ti for ev, ti in mine if ev == HOOK_EVENT_PRE_TOOL_USE]
        assert len(pres) == 1, mine
        assert len(posts) == 1, mine
        assert posts[0] == pres[0]
        assert posts[0]["command"] == command
