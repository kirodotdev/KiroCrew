"""MiMo Code reports a finished tool call again; Crew hands on the first report alone.

The frames are the ones ``mimo acp`` 0.1.18 sent for one ``echo hello-lab`` that Crew
allowed: ``tool_call``, two ``in_progress``, the permission request, two ``in_progress``,
``completed``, then twice more ``tool_call`` and the same ``completed``.
"""

from __future__ import annotations

import asyncio
import copy
from collections import deque
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import sel as sel_module
from kiro_crew.acp.client import AcpClient, AcpToolGateUnroutable
from kiro_crew.acp.types import (
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    JsonRpcMessage,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_INPUT = {"command": "echo hello-lab", "description": "say hello"}
_ASK_ID = 9


def _frame(kind: str, status: str, call: str = "call-1", **more) -> JsonRpcMessage:
    update = {
        "sessionUpdate": kind,
        "toolCallId": call,
        "status": status,
        "kind": "execute",
        "title": "bash",
        "locations": [],
        "rawInput": _INPUT if status != "pending" else {},
        **more,
    }
    return JsonRpcMessage(method="session/update", params={"sessionId": "s1", "update": update})


def _pending(call: str = "call-1") -> JsonRpcMessage:
    return _frame("tool_call", "pending", call)


def _running(call: str = "call-1") -> JsonRpcMessage:
    return _frame("tool_call_update", "in_progress", call)


def _done(call: str = "call-1", **more) -> JsonRpcMessage:
    told = {
        "title": "say hello",
        "content": [{"type": "content", "content": {"type": "text", "text": "hello-lab\n"}}],
        "rawOutput": {"output": "hello-lab\n", "metadata": {"exit": 0}},
        **more,
    }
    return _frame("tool_call_update", "completed", call, **told)


def _ask(call: str = "call-1") -> JsonRpcMessage:
    tool_call = {"toolCallId": call, "title": "bash", "kind": "execute", "rawInput": _INPUT}
    return JsonRpcMessage(
        id=_ASK_ID,
        method="session/request_permission",
        params={
            "sessionId": "s1",
            "toolCall": tool_call,
            "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow once"}],
        },
    )


def _asked_run(call: str = "call-1") -> list[JsonRpcMessage]:
    return [_pending(call), _running(call), _ask(call), _running(call), _done(call)]


@pytest.fixture
def client(monkeypatch, tmp_path) -> AcpClient:
    monkeypatch.setattr("kiro_crew.permission_floor.refusal_for", lambda event: None)
    monkeypatch.setattr(
        sel_module, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **_f: None)
    )
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_MIMOCODE)
    client._session_id, client._session_key = "s1", "k1"
    client._unasked_shell_tripwire = True
    client._kill_process = AsyncMock(return_value=None)
    client._read_new_tool_results = AsyncMock(return_value=[])

    async def written(_data, _request_id, *, before_write=None) -> None:
        if before_write is not None:
            before_write()

    client._write_response_bounded = written
    client._process = SimpleNamespace(stdin=object(), returncode=None, pid=UNALLOCATABLE_PID)
    client._maybe_fire_pre_tool_hooks = AsyncMock(return_value=None)
    client._maybe_fire_post_tool_hooks = AsyncMock(return_value=None)
    return client


def _turn(
    client: AcpClient, *frames: JsonRpcMessage, asked: list[object] | None = None
) -> tuple[list[str], str]:
    """Run one turn over *frames*, allowing each ask: the tool events' kinds, and the
    text of the error that stopped the harness. *asked* gets each ask's trusted input."""
    queue = deque(copy.deepcopy(list(frames)))
    queue.append(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))

    async def read(timeout: float = 20.0):
        return client._buffer.popleft() if client._buffer else queue.popleft()

    client._read_message = read
    kinds: list[str] = []

    async def run() -> None:
        async with aclosing(client._dispatch_events(1, FALLBACK_TIMEOUT_SECS)) as events:
            async for event in events:
                if event.kind == EVENT_PERMISSION_REQUEST:
                    if asked is not None:
                        asked.append(event.raw_tool_params if event.raw_params_trusted else None)
                    assert await client.approve_tool(event.request_id) is True
                elif event.kind in (EVENT_TOOL_CALL, EVENT_TOOL_RESULT):
                    kinds.append(event.kind)

    try:
        asyncio.run(run())
    except AcpToolGateUnroutable as exc:
        return kinds, str(exc)
    return kinds, ""


_ONE_RUN = [EVENT_TOOL_CALL, EVENT_TOOL_RESULT]


def test_a_finished_call_reported_twice_more_is_one_call(client) -> None:
    kinds, stopped = _turn(client, *_asked_run(), _pending(), _done(), _pending(), _done())
    assert stopped == ""
    assert kinds == _ONE_RUN
    assert client._maybe_fire_pre_tool_hooks.await_count == 1
    assert client._maybe_fire_post_tool_hooks.await_count == 1
    assert client._kill_process.await_count == 0


def test_a_second_run_under_the_same_id_still_needs_its_own_ask(client) -> None:
    """The same command with the same output, run again after approvals were switched off."""
    kinds, stopped = _turn(client, *_asked_run(), _pending(), _running(), _done())
    assert "without asking" in stopped
    assert kinds == [*_ONE_RUN, EVENT_TOOL_CALL]
    assert client._kill_process.await_count == 1


def test_a_second_run_that_asks_is_a_call_of_its_own(client) -> None:
    again = [_pending(), _ask(), _running(), _done()]
    assert _turn(client, *_asked_run(), *again) == ([*_ONE_RUN, *_ONE_RUN], "")


@pytest.mark.parametrize(
    "changed",
    [
        {"rawInput": {"command": "rm -r x"}},
        {"rawOutput": {"output": "other"}},
        {"content": []},
    ],
    ids=["input", "output", "content"],
)
def test_a_frame_that_reports_something_else_is_not_a_repeat(client, changed) -> None:
    _kinds, stopped = _turn(client, *_asked_run(), _pending(), _done(**changed))
    assert "without asking" in stopped


def test_a_command_told_after_the_ask_still_reaches_the_ask(client) -> None:
    """MiMo Code can ask for a shell call before the update that names its command."""
    from kiro_crew.acp.client_mimocode_session import _MIMOCODE_COMMANDLESS_SHELL_ASKS

    title = sorted(_MIMOCODE_COMMANDLESS_SHELL_ASKS)[0]
    ask = _ask()
    ask.params["toolCall"] |= {"title": title, "rawInput": {}}
    asked: list[object] = []
    again = [_pending(), ask, _running(), _done()]
    assert _turn(client, *_asked_run(), *again, asked=asked) == ([*_ONE_RUN, *_ONE_RUN], "")
    assert asked == [_INPUT, _INPUT]


def test_a_turn_that_ends_early_leaves_no_frame_for_the_next_one(client) -> None:
    async def cut_short() -> None:
        queue = deque([*_asked_run(), _pending()])

        async def read(timeout: float = 20.0):
            if client._buffer:
                return client._buffer.popleft()
            if queue:
                return queue.popleft()
            raise ConnectionError("pipe closed")

        client._read_message = read
        async with aclosing(client._dispatch_events(1, FALLBACK_TIMEOUT_SECS)) as events:
            async for event in events:
                if event.kind == EVENT_PERMISSION_REQUEST:
                    await client.approve_tool(event.request_id)

    with pytest.raises(ConnectionError):
        asyncio.run(cut_short())
    assert client._mimocode_repeats.held is None
    assert _turn(client) == ([], "")


def _handled(repeats, *frames: JsonRpcMessage | None) -> list[JsonRpcMessage]:
    unread = deque(frames)
    handled = []
    while unread:
        out = repeats.deliver(unread.popleft(), unread)
        if out is not None:
            handled.append(out)
    return handled


def test_a_held_frame_is_handled_before_the_frame_after_it() -> None:
    from kiro_crew.acp.mimocode_repeated_result import RepeatedResults

    text = JsonRpcMessage(method="session/update", params={"update": {"sessionUpdate": "x"}})
    end = JsonRpcMessage(id=1, result={"stopReason": "end_turn"})
    for after in (text, end, _pending("call-2"), _ask(), _done("call-2")):
        frames = [_pending(), _done(), _pending(), after]
        assert _handled(RepeatedResults(), *frames) == frames


def test_a_held_frame_followed_by_silence_is_a_call_that_runs() -> None:
    from kiro_crew.acp.mimocode_repeated_result import RepeatedResults

    frames = [_pending(), _done(), _pending()]
    assert _handled(RepeatedResults(), *frames, None) == frames


def test_what_is_kept_is_bounded_in_number_and_in_size() -> None:
    from kiro_crew.acp import mimocode_repeated_result

    repeats = mimocode_repeated_result.RepeatedResults()
    long_id = "x" * 100_000
    run = [_pending(long_id), _done(long_id)]
    assert _handled(repeats, *run) == run
    assert max(map(len, repeats.settled)) < 1000
    assert _handled(repeats, *run) == []
    for n in range(mimocode_repeated_result._MAX_SETTLED):
        _handled(repeats, _done(f"call-{n}"))
    assert len(repeats.settled) == mimocode_repeated_result._MAX_SETTLED
    assert "call-0" in repeats.settled


def test_only_mimo_code_frames_are_looked_at(client, monkeypatch) -> None:
    """Another harness's repeated completion is still a call that skipped the gate."""
    client._acp_backend = ACP_BACKEND_OPENCODE
    assert client.backend == ACP_BACKEND_OPENCODE
    _kinds, stopped = _turn(client, *_asked_run(), _pending(), _done())
    assert "without asking" in stopped
