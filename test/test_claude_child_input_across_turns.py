"""A Claude Code sub-agent's call keeps its input when its request comes a turn later.

Claude Code sends every call of a sub-agent's message at once and runs them one after
another, so the later calls ask for permission after the parent's turn ended
(``serial-calls-0.115.0.jsonl``, a live capture). Each test reads the frames through one
of the two transports: the shared runtime's session handle and the per-chat client.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_claude_shared_agent_turns import _collect
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_runtime import _claude_runtime, _Plane

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.hook_runtime.tool_identity import hook_gate_kwargs
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.usefixtures("harness")

CAPTURE = (
    Path(__file__).parent / "fixtures" / "claude_native_subagents" / "serial-calls-0.115.0.jsonl"
)
PARENT = "parent-0001"
CHILD = "child-0001"
SIBLING = "child-0002"
COMMAND = "touch made0; echo call0"

Frame = dict[str, Any]


class _Handle:
    """A chat on the shared runtime."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        plane = _Plane({"sessionId": PARENT, "modes": {"currentModeId": "default"}})
        self.rt = _claude_runtime(plane)
        self.reader = asyncio.run(self.rt.create_session(cwd=str(tmp_path), agent="kirocrew"))
        self.reader.child_fidelity_aware = True
        self.queue = self.rt._session_queues[PARENT]
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(self.rt, "send_notification", AsyncMock())
        monkeypatch.setattr(self.reader, "reject_tool", AsyncMock())

    async def turn(self, frames: list[Frame]) -> list[AcpEvent]:
        async def send_request(method: str, params: dict, **_: Any) -> int:
            for frame in [*frames, {"id": 77, "result": {"stopReason": "end_turn"}}]:
                self.queue.put_nowait(JsonRpcMessage.from_dict({"jsonrpc": "2.0", **frame}))
            return 77

        self.monkeypatch.setattr(self.rt, "send_request", send_request)
        return await _collect(self.reader.prompt("go"))

    async def stop(self) -> None:
        await self.reader.cancel()


class _Client:
    """A chat with its own adapter process."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reader = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
        self.reader._session_id = PARENT
        process = MagicMock(returncode=None)
        process.stdin.drain = AsyncMock()
        self.reader._process = process
        monkeypatch.setattr(self.reader, "reject_tool", AsyncMock())

    async def turn(self, frames: list[Frame]) -> list[AcpEvent]:
        async def loop(req_id: int, timeout: float) -> AsyncIterator[tuple[str, Any]]:
            for frame in frames:
                kind = "permission" if "id" in frame else "update"
                yield kind, JsonRpcMessage.from_dict({"jsonrpc": "2.0", **frame})
            yield "complete", JsonRpcMessage(id=1, result={"stopReason": "end_turn"})

        self.reader._prompt_loop = loop  # type: ignore[assignment]
        events = self.reader._dispatch_events(req_id=1, timeout=FALLBACK_TIMEOUT_SECS)
        return [event async for event in events]

    async def stop(self) -> None:
        await self.reader.cancel_session()


@pytest.fixture(params=[_Handle, _Client], ids=["shared", "per-chat"])
def chat(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    return request.param(tmp_path, monkeypatch)


def _update(sid: str, **update: Any) -> Frame:
    return {"method": "session/update", "params": {"sessionId": sid, "update": update}}


#: What closes a turn the agent started.
AUTONOMOUS_END = _update(
    PARENT,
    sessionUpdate="usage_update",
    used=1,
    size=10,
    _meta={"_claude/origin": {"kind": "task-notification"}},
)


def _child(sid: str, state: str = "running") -> Frame:
    report: dict[str, Any] = {"state": {"state": state}}
    if state == "running":
        report |= {"title": sid, "capabilities": {"cancel": {}}}
    return _update(PARENT, sessionUpdate="subagent_update", sessionId=sid, **report)


def _tool(call: str, command: str | None, title: str = "") -> dict[str, Any]:
    return {
        "toolCallId": call,
        "name": "Bash",
        "title": title or command or "Bash",
        "kind": "execute",
        "status": "pending",
        "rawInput": {} if command is None else {"command": command},
        "_meta": {"claudeCode": {"toolName": "Bash", "parentToolUseId": "toolu_agent"}},
    }


def _call(sid: str, call: str = "t0", command: str | None = COMMAND) -> Frame:
    return _update(sid, sessionUpdate="tool_call", **_tool(call, command))


def _done(sid: str, call: str = "t0", status: str = "completed") -> Frame:
    return _update(sid, sessionUpdate="tool_call_update", toolCallId=call, status=status)


def _refine(sid: str, command: str, call: str = "t0") -> Frame:
    update = {"toolCallId": call, "rawInput": {"command": command}}
    return _update(sid, sessionUpdate="tool_call_update", **update)


def _ask(sid: str, call: str = "t0", command: str | None = COMMAND, title: str = "") -> Frame:
    options = [{"optionId": "allow-once", "name": "Yes", "kind": "allow_once"}]
    params = {"sessionId": sid, "toolCall": _tool(call, command, title), "options": options}
    return {"id": 5, "method": "session/request_permission", "params": params}


def _asked(events: list[AcpEvent]) -> list[AcpEvent]:
    return [event for event in events if event.kind == EVENT_PERMISSION_REQUEST]


async def _asked_next_turn(chat: Any, first: list[Frame], ask: Frame) -> AcpEvent:
    await chat.turn(first)
    (event,) = _asked(await chat.turn([ask]))
    return event


def _assert_unverified(chat: Any, event: AcpEvent) -> None:
    """The gates get no input to judge, so the request asks a person."""
    assert not event.raw_params_trusted
    if isinstance(chat, _Handle) and event.sub_session_id:
        assert event.child_low_fidelity


def test_the_captured_requests_of_a_later_turn_keep_their_input(chat: Any) -> None:
    frames = [json.loads(x) for x in CAPTURE.read_text(encoding="utf-8").splitlines()][1:]
    end = next(i for i, frame in enumerate(frames) if "result" in frame)

    async def scenario() -> tuple[list[AcpEvent], list[AcpEvent]]:
        first = _asked(await chat.turn(frames[:end]))
        return first, _asked(await chat.turn(frames[end + 1 :]))

    first, later = asyncio.run(scenario())
    assert (len(first), len(later)) == (1, 3)
    for n, event in enumerate([*first, *later]):
        assert event.raw_params_trusted and not event.child_low_fidelity
        assert event.is_shell and f"touch made{n};" in event.tool_input
    # Each had its result, so nothing is held for the next turn.
    assert not any(chat.reader._claude_open_calls.values())


def test_a_request_read_in_a_turn_the_agent_started_keeps_its_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order a chat meets: no prompt, the request itself opens the next turn."""
    chat = _Handle(tmp_path, monkeypatch)

    async def scenario() -> list[AcpEvent]:
        chat.reader.watch_agent_turns(lambda: None)
        await chat.turn([_child(CHILD), _call(CHILD)])
        chat.queue.put_nowait(JsonRpcMessage.from_dict({"jsonrpc": "2.0", **_ask(CHILD)}))
        chat.queue.put_nowait(JsonRpcMessage.from_dict({"jsonrpc": "2.0", **AUTONOMOUS_END}))
        assert chat.reader.agent_turn_pending()
        return _asked(await _collect(chat.reader.stream_unsolicited()))

    (event,) = asyncio.run(scenario())
    assert event.raw_params_trusted and not event.child_low_fidelity


def test_a_call_queued_as_the_turn_closes_keeps_its_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One call lands behind the turn's own answer, the next while the turn closes.

    The later one is the first the idle queue is asked about, so the next turn must still
    start at the earlier one instead of discarding it as a leftover.
    """
    chat = _Handle(tmp_path, monkeypatch)

    def queue(*frames: Frame) -> None:
        for frame in frames:
            chat.queue.put_nowait(JsonRpcMessage.from_dict({"jsonrpc": "2.0", **frame}))

    async def send_request(method: str, params: dict, **_: Any) -> int:
        answer = {"id": 77, "result": {"stopReason": "end_turn"}}
        queue(_child(CHILD), _call(CHILD, "t0"), answer, _call(CHILD, "t1"))
        return 77

    monkeypatch.setattr(chat.rt, "send_request", send_request)

    async def scenario() -> list[AcpEvent]:
        calls: list[str] = []
        chat.reader.watch_agent_turns(lambda: calls.append("turn"))
        async for event in chat.reader.prompt("go"):
            if event.kind == EVENT_COMPLETE:
                queue(_call(CHILD, "t2"))
        queue(*(_ask(CHILD, f"t{n}") for n in range(3)), AUTONOMOUS_END)
        await asyncio.sleep(0)
        assert calls == ["turn"]
        return _asked(await _collect(chat.reader.stream_unsolicited()))

    events = asyncio.run(scenario())
    assert [event.raw_params_trusted for event in events] == [True, True, True]


def test_a_result_no_turn_read_still_ends_its_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat that reads no agent-started turn discards it at the next turn's start."""
    chat = _Handle(tmp_path, monkeypatch)

    async def scenario() -> list[AcpEvent]:
        await chat.turn([_child(CHILD), _call(CHILD)])
        chat.queue.put_nowait(JsonRpcMessage.from_dict({"jsonrpc": "2.0", **_done(CHILD)}))
        return _asked(await chat.turn([_ask(CHILD)]))

    (event,) = asyncio.run(scenario())
    _assert_unverified(chat, event)


def test_a_deny_rule_judges_the_command_of_a_later_turns_request(chat: Any) -> None:
    """The rule reads the call's own command, whatever the request is titled."""
    command = "rm -rf /"
    event = asyncio.run(
        _asked_next_turn(
            chat,
            [_child(CHILD), _call(CHILD, "t0", command)],
            _ask(CHILD, "t0", None, "List files"),
        )
    )
    verdict = HookManager().on_tool_call(event.title, **hook_gate_kwargs(event))
    assert verdict.action == TOOL_DENY


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_a_finished_calls_input_is_not_kept(chat: Any, status: str) -> None:
    first = [_child(CHILD), _call(CHILD), _done(CHILD, status=status)]
    _assert_unverified(chat, asyncio.run(_asked_next_turn(chat, first, _ask(CHILD))))


def test_an_ended_childs_input_is_not_kept(chat: Any) -> None:
    first = [_child(CHILD), _call(CHILD), _child(CHILD, "idle")]
    _assert_unverified(chat, asyncio.run(_asked_next_turn(chat, first, _ask(CHILD))))


@pytest.mark.parametrize(
    "stop",
    [lambda chat: chat.stop(), lambda chat: chat.reader.cancel_native_child(CHILD)],
    ids=["the turn", "the child"],
)
def test_a_stop_drops_the_input(chat: Any, stop: Callable[[Any], Any]) -> None:
    async def scenario() -> None:
        await chat.turn([_child(CHILD), _call(CHILD)])
        assert chat.reader._claude_open_calls == {CHILD: {"t0"}}
        await stop(chat)
        assert not chat.reader._claude_open_calls
        (event,) = _asked(await chat.turn([_ask(CHILD)]))
        _assert_unverified(chat, event)

    asyncio.run(scenario())


def test_a_client_whose_process_ended_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = _Client(tmp_path, monkeypatch)
    asyncio.run(chat.turn([_child(CHILD), _call(CHILD)]))
    chat.reader._process = None
    chat.reader._reset_state()
    assert not chat.reader._claude_open_calls


def test_a_client_whose_session_was_replaced_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = _Client(tmp_path, monkeypatch)
    asyncio.run(chat.turn([_child(CHILD), _call(CHILD)]))
    chat.reader._store_session_config({"sessionId": "parent-0002"})
    assert not chat.reader._claude_open_calls


@pytest.mark.parametrize(("calls", "chars"), [(1, 10_000), (10, 60)])
def test_a_call_past_a_cap_asks(
    chat: Any, monkeypatch: pytest.MonkeyPatch, calls: int, chars: int
) -> None:
    monkeypatch.setattr("kiro_crew.acp.claude_open_calls.MAX_OPEN_CALLS", calls)
    monkeypatch.setattr("kiro_crew.acp.claude_open_calls.MAX_KEPT_CHARS", chars)

    async def scenario() -> list[AcpEvent]:
        await chat.turn([_child(CHILD), _call(CHILD, "t0"), _call(CHILD, "t1")])
        return _asked(await chat.turn([_ask(CHILD, "t0"), _ask(CHILD, "t1")]))

    kept, dropped = asyncio.run(scenario())
    assert kept.raw_params_trusted
    _assert_unverified(chat, dropped)


def test_a_file_write_counts_its_whole_content(chat: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its shown text is a diff cut at 64K characters; the kept arguments are not cut."""
    monkeypatch.setattr("kiro_crew.acp.claude_open_calls.MAX_KEPT_CHARS", 150_000)
    content = "x" * 79 + "\n"
    write = _call(CHILD)
    write["params"]["update"] |= {
        "name": "Write",
        "kind": "edit",
        "rawInput": {"file_path": "/w/a.txt", "content": content * 2500},
        "content": [{"type": "diff", "path": "/w/a.txt", "newText": content * 2500}],
        "_meta": {"claudeCode": {"toolName": "Write", "parentToolUseId": "toolu_agent"}},
    }

    async def scenario() -> None:
        await chat.turn([_child(CHILD), write])
        assert len(next(iter(chat.reader._tool_call_inputs.values()))) < 150_000
        await chat.turn([])
        assert not chat.reader._tool_call_inputs

    asyncio.run(scenario())


def test_the_parents_own_call_is_cleared_as_before(chat: Any) -> None:
    first = [_child(CHILD), _call(PARENT)]
    event = asyncio.run(_asked_next_turn(chat, first, _ask(PARENT)))
    assert not event.raw_params_trusted


def test_a_request_with_other_arguments_is_refused(chat: Any) -> None:
    async def scenario() -> list[AcpEvent]:
        await chat.turn([_child(CHILD), _call(CHILD)])
        return _asked(await chat.turn([_ask(CHILD, "t0", "echo something else")]))

    assert asyncio.run(scenario()) == []
    chat.reader.reject_tool.assert_awaited_once()


@pytest.mark.parametrize("asker", [SIBLING, PARENT])
def test_another_session_cannot_use_a_childs_call(chat: Any, asker: str) -> None:
    first = [_child(CHILD), _child(SIBLING), _call(CHILD)]
    _assert_unverified(chat, asyncio.run(_asked_next_turn(chat, first, _ask(asker))))


@pytest.mark.parametrize("other", [SIBLING, PARENT])
def test_an_update_from_another_session_never_becomes_a_childs_input(chat: Any, other: str) -> None:
    async def scenario() -> AcpEvent:
        await chat.turn([_child(CHILD), _child(SIBLING), _call(CHILD)])
        return await _asked_next_turn(chat, [_refine(other, "echo other")], _ask(CHILD, "t0", None))

    event = asyncio.run(scenario())
    assert "echo other" not in event.tool_input
    if isinstance(chat, _Client):  # its keys carry no session, so the child's row goes too
        _assert_unverified(chat, event)
    else:
        assert event.raw_params_trusted and COMMAND in event.tool_input


def test_a_path_that_is_not_text_does_not_stop_the_next_turn(chat: Any) -> None:
    async def scenario() -> AcpEvent:
        await chat.turn([_child(CHILD), _call(CHILD)])
        (key,) = chat.reader._tool_call_inputs
        chat.reader._tool_call_diff_path[key] = 7
        (event,) = _asked(await chat.turn([_ask(CHILD)]))
        return event

    assert asyncio.run(scenario()).raw_params_trusted


def test_a_dropped_call_is_not_followed_again(chat: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A later update would hold the arguments without the rest of the call's record."""
    monkeypatch.setattr("kiro_crew.acp.claude_open_calls.MAX_KEPT_CHARS", 60)

    async def scenario() -> AcpEvent:
        await chat.turn([_child(CHILD), _call(CHILD, "t0", COMMAND * 5)])
        return await _asked_next_turn(chat, [_refine(CHILD, COMMAND)], _ask(CHILD))

    _assert_unverified(chat, asyncio.run(scenario()))


def test_a_call_sent_without_input_asks(chat: Any) -> None:
    """The request's own arguments are never taken in its place."""
    first = [_child(CHILD), _call(CHILD, "t0", None)]
    _assert_unverified(chat, asyncio.run(_asked_next_turn(chat, first, _ask(CHILD))))


def test_a_call_id_sent_again_drops_what_it_held(chat: Any) -> None:
    async def scenario() -> list[AcpEvent]:
        await chat.turn([_child(CHILD), _call(CHILD)])
        return _asked(await chat.turn([_call(CHILD, "t0", None), _ask(CHILD)]))

    (event,) = asyncio.run(scenario())
    _assert_unverified(chat, event)
