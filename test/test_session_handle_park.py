"""The session handle tells the agent budget when its turn waits in tool calls.

Frames go through the real ``AcpSessionHandle._handle_update``; the budget is the
gateway's own, on an injected clock. A shell call, an approval card's call, Kiro
Crew's ``wait`` and ``spawn_run`` park after ``PARK_SECS`` and count again when
they end; a never-ended built-in, a call with no id, a harness sub-agent call and a
turn with a native sub-agent never park; a harness outside the cap's set says
nothing.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_tool_silence_helpers import _Turn, install_tick_clock

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, JsonRpcMessage
from kiro_crew.agent_budget import AGENT_BUDGET, PARK_SECS, PRIORITY_BACKGROUND
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_KEY = "dashboard:w1"
_FIXTURE = Path(__file__).parent / "fixtures/kas_native_subagents/child-permission-requests.jsonl"


class _Clock:
    def __init__(self) -> None:
        self.now = 5000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(AGENT_BUDGET, "_clock", fake)
    monkeypatch.setattr(AGENT_BUDGET, "_cap_enabled", lambda: True)
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 200)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    return fake


def _handle(backend: str = ACP_BACKEND_KIRO, key: str = _KEY) -> AcpSessionHandle:
    rt = MagicMock()
    rt.acp_backend = backend
    rt.pid = None
    rt._remote_workspace = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    return AcpSessionHandle("sA", asyncio.Queue(), rt, session_key=key)


def _frame(handle: AcpSessionHandle, update: dict) -> None:
    handle._handle_update(
        JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": update})
    )


def _call(call_id: str, kiro: dict, *, kind: str = "other", raw: dict | None = None) -> dict:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": call_id,
        "kind": kind,
        "status": "pending",
        "rawInput": raw or {},
        "_meta": {"kiro": kiro},
    }


def _done(call_id: str) -> dict:
    return {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "completed"}


_SHELL = _call("tc-sh", {"toolName": "shell"}, kind="execute", raw={"command": "sleep 3600"})
_EDIT = _call("tc-edit", {"toolName": "write"}, kind="edit", raw={"path": "a.txt"})
_WAIT = _call("tc-wait", {"toolName": "wait", "mcpServerName": "kirocrew-core"})
_SPAWN = _call("tc-spawn", {"toolName": "spawn_run", "mcpServerName": "kirocrew-core"})
_SUBAGENT = _call("tc-sub", {"toolName": "subagent"}, raw={"task": "x"})
_INTROSPECT = _call("tc-intro", {"toolName": "introspect"})


async def _held() -> None:
    await finished(AGENT_BUDGET.acquire(_KEY, priority=PRIORITY_BACKGROUND), "acquire")


def _parked_after_wait(clock: _Clock) -> bool:
    clock.now += PARK_SECS
    _ = AGENT_BUDGET.parked  # the line's next read
    return AGENT_BUDGET._held[_KEY].parked


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_SHELL, _WAIT, _SPAWN], ids=["shell", "wait", "spawn_run"])
async def test_a_call_with_no_model_call_in_it_parks_and_counts_again_on_return(clock, call):
    await _held()
    handle = _handle()
    _frame(handle, call)
    clock.now += PARK_SECS - 1
    assert AGENT_BUDGET.agent_in_flight == 1
    assert _parked_after_wait(clock) and AGENT_BUDGET.agent_in_flight == 0
    _frame(handle, _done(call["toolCallId"]))
    assert AGENT_BUDGET.agent_in_flight == 1 and AGENT_BUDGET.parked == 0


@pytest.mark.asyncio
async def test_an_approval_card_wait_parks_and_counts_again_on_return(clock):
    await _held()
    handle = _handle()
    _frame(handle, _EDIT)
    card = handle._build_permission_event(
        JsonRpcMessage(
            id=900,
            method="session/request_permission",
            params={
                "sessionId": "sA",
                "toolCall": {"toolCallId": "tc-edit", "title": "Editing a.txt", "kind": "edit"},
                "options": [{"optionId": "allow_once", "name": "Allow", "kind": "allow_once"}],
            },
        )
    )
    assert card is not None
    assert _parked_after_wait(clock)
    _frame(handle, _done("tc-edit"))
    assert AGENT_BUDGET.agent_in_flight == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [_INTROSPECT, {**_SHELL, "toolCallId": ""}, _SUBAGENT],
    ids=["never-ended built-in", "no id", "harness sub-agent"],
)
async def test_a_call_that_may_hide_a_model_call_never_parks(clock, call):
    await _held()
    handle = _handle()
    _frame(handle, call)
    assert not _parked_after_wait(clock) and AGENT_BUDGET.agent_in_flight == 1


@pytest.mark.asyncio
async def test_a_never_ended_built_in_beside_a_shell_keeps_the_turn_counted(clock):
    await _held()
    handle = _handle()
    _frame(handle, _INTROSPECT)
    _frame(handle, _SHELL)
    assert not _parked_after_wait(clock)


@pytest.mark.asyncio
async def test_a_native_child_unparks_the_turn_and_keeps_it_counted(clock):
    await _held()
    handle = _handle()
    _frame(handle, _SHELL)
    assert _parked_after_wait(clock)
    handle._note_native_child("child-1")
    assert AGENT_BUDGET.agent_in_flight == 1
    _frame(handle, _done("tc-sh"))
    _frame(handle, {**_SHELL, "toolCallId": "tc-sh2"})
    assert not _parked_after_wait(clock)


@pytest.mark.asyncio
async def test_a_kas_sub_agent_frame_unparks_its_parent(clock):
    records = [json.loads(line) for line in _FIXTURE.read_text(encoding="utf-8").splitlines()]
    records = [r for r in records if "label" in r]
    own = copy.deepcopy(
        next(r["tool_call"] for r in records if r["tool_call"]["kind"] == "execute")
    )
    del own["_meta"]["kiro"]["agentSubtaskId"]
    subtask = next(r["tool_call"] for r in records if r["tool_call"]["kind"] == "other")
    await _held()
    handle = _handle(ACP_BACKEND_KAS)
    _frame(handle, own)
    assert _parked_after_wait(clock)
    _frame(handle, subtask)
    assert AGENT_BUDGET.agent_in_flight == 1 and not _parked_after_wait(clock)


@pytest.mark.asyncio
async def test_the_model_s_text_counts_the_turn_again(clock):
    await _held()
    handle = _handle()
    _frame(handle, _SHELL)
    assert _parked_after_wait(clock)
    _frame(
        handle, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"}}
    )
    assert AGENT_BUDGET.agent_in_flight == 1
    _frame(handle, {**_SHELL, "toolCallId": "tc-sh3"})
    assert _parked_after_wait(clock)


@pytest.mark.asyncio
async def test_a_harness_outside_the_cap_s_set_says_nothing(clock):
    await _held()
    handle = _handle("codex")
    _frame(handle, _SHELL)
    assert not _parked_after_wait(clock)
    assert (
        AGENT_BUDGET._in_tool == {} and AGENT_BUDGET.learned_cap_state()["park_unknown_keys"] == 0
    )


@pytest.mark.asyncio
async def test_with_the_setting_off_the_handle_tracks_nothing(clock, monkeypatch):
    monkeypatch.setattr(AGENT_BUDGET, "_cap_enabled", lambda: False)
    await _held()
    handle = _handle()
    _frame(handle, _SHELL)
    assert not _parked_after_wait(clock) and AGENT_BUDGET._in_tool == {}


@pytest.mark.asyncio
async def test_a_handle_whose_key_holds_no_slot_is_counted_as_unknown(clock):
    await _held()
    handle = _handle(key="dashboard:other")
    _frame(handle, _SHELL)
    assert AGENT_BUDGET.learned_cap_state()["park_unknown_keys"] == 1
    assert not _parked_after_wait(clock)


def _parked_now() -> bool:
    _ = AGENT_BUDGET.parked  # the line's next read
    return AGENT_BUDGET._held[_KEY].parked


@pytest.mark.asyncio
async def test_a_dispatch_through_the_handle_restarts_the_wait(clock):
    await _held()
    handle = _handle()
    _frame(handle, _SHELL)
    clock.now += PARK_SECS - 1
    _frame(handle, {**_SHELL, "toolCallId": "tc-sh2"})  # the model ran between the two
    clock.now += PARK_SECS - 1
    assert not _parked_now()
    clock.now += 1
    assert _parked_now()


@pytest.mark.asyncio
async def test_a_result_that_leaves_a_call_open_restarts_the_wait(clock):
    """A call X with no terminal frame stays open; the model dispatches Y, Y ends
    25 s later, and the model's next step sends Crew no frame. The turn must not
    park during that step on the time Y was dispatched."""
    await _held()
    handle = _handle()
    _frame(handle, _call("tc-x", {"toolName": "shell"}, kind="execute", raw={"command": "x"}))
    _frame(handle, _call("tc-y", {"toolName": "shell"}, kind="execute", raw={"command": "y"}))
    clock.now += 25
    _frame(handle, _done("tc-y"))
    clock.now += 10
    assert not _parked_now()
    clock.now += PARK_SECS - 10
    assert _parked_now()  # X alone, still open: the stated limit


#: kiro-cli's preview of a call's input while the model writes it (``session.jsonl``).
_CHUNK = {"sessionUpdate": "tool_call_chunk", "toolCallId": "tc-next", "title": "shell"}


@pytest.mark.asyncio
async def test_the_model_writing_a_call_s_input_counts_the_turn_again(clock):
    await _held()
    handle = _handle()
    _frame(handle, _SHELL)
    assert _parked_after_wait(clock)
    _frame(handle, _CHUNK)
    assert not AGENT_BUDGET._held[_KEY].parked and AGENT_BUDGET.agent_in_flight == 1


@pytest.mark.asyncio
async def test_a_kas_child_tool_frame_unparks_its_parent(clock):
    records = [json.loads(line) for line in _FIXTURE.read_text(encoding="utf-8").splitlines()]
    calls = [r["tool_call"] for r in records if "label" in r]
    own = copy.deepcopy(next(c for c in calls if c["kind"] == "execute"))
    del own["_meta"]["kiro"]["agentSubtaskId"]
    child = next(c for c in calls if c["kind"] == "execute")
    await _held()
    handle = _handle(ACP_BACKEND_KAS)
    _frame(handle, own)
    assert _parked_after_wait(clock)
    _frame(handle, child)
    assert not AGENT_BUDGET._held[_KEY].parked and AGENT_BUDGET.agent_in_flight == 1


def _ext(update: dict) -> JsonRpcMessage:
    """kiro-cli's extension spelling, which carries a session's own call preview."""
    return JsonRpcMessage(
        method="_kiro.dev/session/update", params={"sessionId": "sA", "update": update}
    )


def _end(request_id: int) -> JsonRpcMessage:
    return JsonRpcMessage(id=request_id, result={"stopReason": "end_turn"})


@pytest.mark.asyncio
async def test_the_model_writing_a_call_s_input_on_the_extension_spelling(clock, monkeypatch):
    tick_clock = install_tick_clock(monkeypatch)
    await _held()
    seen: list[bool] = []

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        if tick == 1:
            return [
                JsonRpcMessage(
                    method="session/update", params={"sessionId": "sA", "update": _SHELL}
                )
            ]
        if tick == 2:
            clock.now += PARK_SECS
            seen.append(_parked_now())
            return [_ext(_CHUNK)]
        if tick == 3:
            seen.append(AGENT_BUDGET._held[_KEY].parked)
            return [_end(1)]
        return []

    turn = _Turn(tick_clock, script)
    turn.handle._session_key = _KEY
    await turn.run()
    assert seen == [True, False]


@pytest.mark.asyncio
async def test_the_next_prompt_counts_a_turn_left_parked(clock, monkeypatch):
    """A turn ends with its call still open and parked; the next prompt's start
    clears the tracker and reports it, through ``prompt()``."""
    await _held()
    turns = [
        [
            [JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": _SHELL})],
            [_end(1)],
        ],
        [[_end(2)]],
    ]

    def script(tick: int, handle: AcpSessionHandle) -> list[JsonRpcMessage]:
        frames = turns[handle._prompt_starts - 1]
        return frames.pop(0) if frames else []

    turn = _Turn(install_tick_clock(monkeypatch), script)
    turn.handle._session_key = _KEY
    await turn.prompt()
    assert _parked_after_wait(clock)
    await turn.prompt()
    assert not AGENT_BUDGET._held[_KEY].parked and AGENT_BUDGET.agent_in_flight == 1
