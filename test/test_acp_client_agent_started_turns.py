"""The idle reader and ``stream_unsolicited``: a turn the agent starts between prompts.

claude-agent-acp streams such a turn (a background command finished) while no
prompt is in flight. These tests drive ``AcpClient`` over a real
``asyncio.StreamReader`` fed with JSON-RPC lines, so the stream's rule of one
waiting ``readline()`` at a time is the real one. See
docs/request-for-change/rfc-agent-started-turns.md, Phase 1.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import sys
import time
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import client as acp_client
from kiro_crew.acp import client_transport
from kiro_crew.acp.client import _CLIENT_OWNERS, AcpClient, AcpError, ClaudeAcpClient
from kiro_crew.acp.client_transport import _ends_agent_started_turn, _starts_agent_turn
from kiro_crew.acp.liveness import VERDICT_UNKNOWN
from kiro_crew.acp.transport_errors import AcpTimeoutError
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    METHOD_SESSION_STEERING,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_AGENT_STARTED_TURNS,
)
from kiro_crew.session_directive import QUIET_END_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

_ACP_DIR = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "acp"
# AcpClient binds members its owner modules define, so a stdout reader can live in any of them.
_CLIENT_SOURCES = [_ACP_DIR / "client.py"] + [
    _ACP_DIR / f"{owner.rsplit('.', 1)[-1]}.py" for owner in _CLIENT_OWNERS
]


def _client(
    backend: str = "claude", *, on_turn=None
) -> tuple[AcpClient, asyncio.StreamReader, MagicMock]:
    client = AcpClient(acp_backend=backend)
    if backend in ACP_BACKENDS_AGENT_STARTED_TURNS:
        # The claude adapter's spawn step does this (ClaudeLaunch.resolve_spawn).
        client._install_idle_reader()
    reader = asyncio.StreamReader()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    client._process = proc
    client.on_agent_turn = on_turn
    return client, reader, proc


def _line(frame: dict) -> bytes:
    return (json.dumps(frame) + "\n").encode()


def _feed(reader: asyncio.StreamReader, *frames: dict) -> None:
    for frame in frames:
        reader.feed_data(_line(frame))


def _update(update: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "s1", "update": update},
    }


def _chunk(text: str) -> dict:
    return _update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


def _usage(origin: dict | None = None, *, used: int = 10) -> dict:
    update: dict = {"sessionUpdate": "usage_update", "used": used, "size": 100}
    if origin is not None:
        update["_meta"] = {"_claude/origin": origin}
    return _update(update)


_AUTONOMOUS_ORIGIN = {"kind": "task-notification", "producer": "session-task", "runId": "r"}
_AUTONOMOUS_END = _usage(_AUTONOMOUS_ORIGIN)
_HUMAN_END = _usage({"kind": "human"})
_SESSION_INFO = _update({"sessionUpdate": "session_info_update", "title": "probe"})
_PERMISSION = {
    "jsonrpc": "2.0",
    "id": 3,
    "method": "session/request_permission",
    "params": {"sessionId": "s1", "toolCall": {"toolCallId": "t1"}, "options": []},
}


def _kinds(client: AcpClient) -> list[str]:
    return [m.params["update"]["sessionUpdate"] if m.params else str(m.id) for m in client._buffer]


async def _parked(reader: asyncio.StreamReader) -> None:
    """Wait until a coroutine waits on *reader* for a line."""
    await async_wait_until(lambda: reader._waiter is not None, timeout=5)


async def _reader_exits(client: AcpClient) -> None:
    task = client._idle_reader
    assert task is not None
    await async_wait_until(task.done, timeout=5)


async def _stop_restarted_reader(client: AcpClient) -> None:
    """Stop the reader a finished turn restarts once its read loop is closed."""
    await async_wait_until(lambda: client._stdout_claims == 0, timeout=5)
    await client._stop_idle_reader()


async def _handed_off(client: AcpClient, reader: asyncio.StreamReader, *frames: dict) -> None:
    """Start the idle reader, feed *frames*, and wait for the hand-off."""
    client._maybe_start_idle_reader()
    _feed(reader, *frames)
    await _reader_exits(client)
    assert client._agent_turn_pending() is True


# ── The reader hand-off ──


@pytest.mark.asyncio
async def test_activity_between_turns_hands_off_once_and_keeps_every_frame_in_order() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)

    await _handed_off(client, reader, _usage(), _chunk("build passed"))

    assert turns == [client]
    assert _kinds(client) == ["usage_update", "agent_message_chunk"]


@pytest.mark.asyncio
async def test_a_permission_request_between_turns_starts_a_turn() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)

    await _handed_off(client, reader, _PERMISSION)

    assert turns == [client]
    assert client._buffer[0].method == "session/request_permission"


@pytest.mark.parametrize(
    "kind", ["agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan"]
)
def test_each_activity_kind_starts_a_turn(kind: str) -> None:
    assert _starts_agent_turn(
        JsonRpcMessage.from_dict(_update({"sessionUpdate": kind})), ACP_BACKEND_CLAUDE
    )


@pytest.mark.asyncio
async def test_a_notice_between_turns_hands_off_and_streams_as_the_turn_text() -> None:
    """A client that declares ``session.notices`` is sent an advisory as a ``notice``
    where claude-agent-acp would send it a chunk (``session-notices.js``
    ``noticeOrTranscriptUpdate``), so the notice starts the turn a chunk would."""
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    notice = {
        "sessionUpdate": "notice",
        "severity": "info",
        "title": "Task stopped by user",
        "description": "build watcher.",
    }

    await _handed_off(client, reader, _usage(), _update(notice))

    assert turns == [client]
    assert _kinds(client) == ["usage_update", "notice"]
    async with contextlib.aclosing(
        client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
    ) as stream:
        first = await stream.__anext__()
        _feed(reader, _AUTONOMOUS_END)
        rest = [e async for e in stream]

    assert (first.kind, first.text) == (
        EVENT_TEXT_CHUNK,
        "\n\n> **Task stopped by user:** build watcher.\n\n",
    )
    assert first.harness_notice.title == "Task stopped by user"
    assert [e.kind for e in rest] == [EVENT_COMPLETE]
    await _stop_restarted_reader(client)


@pytest.mark.parametrize(
    "kind", ["task-notification", "peer", "coordinator", "observer", "observer-activity"]
)
def test_each_autonomous_origin_ends_the_turn(kind: str) -> None:
    assert _ends_agent_started_turn(JsonRpcMessage.from_dict(_usage({"kind": kind})))


@pytest.mark.parametrize("frame", [_SESSION_INFO, _AUTONOMOUS_END, _HUMAN_END])
@pytest.mark.asyncio
async def test_a_frame_that_reports_state_starts_no_turn(frame: dict) -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._maybe_start_idle_reader()
    _feed(reader, frame)
    await async_wait_until(lambda: reader._buffer == b"", timeout=5)
    await _parked(reader)

    await client._stop_idle_reader()

    assert turns == []
    assert client._agent_turn_pending() is False
    assert _kinds(client) == [frame["params"]["update"]["sessionUpdate"]]


@pytest.mark.asyncio
async def test_frames_go_back_ahead_of_what_was_already_buffered() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._buffer.extend(
        [
            JsonRpcMessage.from_dict(_usage()),
            JsonRpcMessage.from_dict(_chunk("a")),
            JsonRpcMessage(id=9, result={}),
        ]
    )

    client._maybe_start_idle_reader()
    await _reader_exits(client)

    # The reader stopped at the chunk, the first activity, with the response still queued.
    assert _kinds(client) == ["usage_update", "agent_message_chunk", "9"]


@pytest.mark.asyncio
async def test_the_reader_stops_at_the_buffer_bound_and_leaves_the_rest_in_the_pipe() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._buffer = deque(maxlen=3)
    client._maybe_start_idle_reader()
    _feed(reader, _SESSION_INFO, _SESSION_INFO, _SESSION_INFO, _chunk("late"))

    await _reader_exits(client)

    assert turns == []
    assert _kinds(client) == ["session_info_update"] * 3
    left = await await_until(
        asyncio.ensure_future(reader.readline()), what="the line left in the pipe"
    )
    assert left == _line(_chunk("late"))


# ── Snapshot frames while the reader waits ──


def _commands(*names: str) -> dict:
    return _update(
        {
            "sessionUpdate": "available_commands_update",
            "availableCommands": [{"name": name, "description": ""} for name in names],
        }
    )


def _costed_usage(amount: float, *, used: int) -> dict:
    frame = _usage(used=used)
    frame["params"]["update"]["cost"] = {"amount": amount, "currency": "USD"}
    return frame


def _in_session(frame: dict, session_id: str) -> dict:
    return {**frame, "params": {**frame["params"], "sessionId": session_id}}


def _with_meta(frame: dict, meta: dict) -> dict:
    update = {**frame["params"]["update"], "_meta": meta}
    return {**frame, "params": {**frame["params"], "update": update}}


def _config(value: str) -> dict:
    return _update(
        {
            "sessionUpdate": "config_option_update",
            "configOptions": [{"id": "effort", "currentValue": value, "options": []}],
        }
    )


def _frames(client: AcpClient) -> list[tuple]:
    return [(m.id, m.params) for m in client._buffer]


def _wire(*frames: dict) -> list[tuple]:
    return [(frame.get("id"), frame.get("params")) for frame in frames]


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        (_usage(used=10), _usage(used=90)),
        (_costed_usage(0.5, used=10), _costed_usage(0.5, used=90)),
        (_AUTONOMOUS_END, _usage(_AUTONOMOUS_ORIGIN, used=90)),
        (_commands("review"), _commands("review", "deploy")),
    ],
)
def test_a_later_snapshot_supersedes_one_that_differs_only_in_its_snapshot_fields(
    older: dict, newer: dict
) -> None:
    assert client_transport._supersedes(
        JsonRpcMessage.from_dict(newer), JsonRpcMessage.from_dict(older)
    )


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        (_costed_usage(0.5, used=10), _costed_usage(0.7, used=10)),
        (_costed_usage(0.5, used=10), _usage(used=90)),
        (_usage(used=10), _in_session(_usage(used=90), "child")),
        (
            _with_meta(_usage(used=10), {"_claude/rateLimit": {"status": "allowed"}}),
            _with_meta(_usage(used=10), {"_claude/rateLimit": {"status": "rejected"}}),
        ),
        (_HUMAN_END, _AUTONOMOUS_END),
        (_config("low"), _config("high")),
        (_SESSION_INFO, _update({"sessionUpdate": "session_info_update", "title": "next"})),
        (_update({"sessionUpdate": "future_update"}), _update({"sessionUpdate": "future_update"})),
        (_usage(used=10), _commands("review")),
    ],
)
def test_a_frame_that_differs_outside_the_snapshot_fields_supersedes_nothing(
    older: dict, newer: dict
) -> None:
    assert not client_transport._supersedes(
        JsonRpcMessage.from_dict(newer), JsonRpcMessage.from_dict(older)
    )


@pytest.mark.asyncio
async def test_more_snapshot_frames_than_the_buffer_holds_still_hand_off_the_turn() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._maybe_start_idle_reader()
    for used in range(1, 151):
        _feed(reader, _usage(used=used), _commands(f"skill-{used}"))

    _feed(reader, _chunk("background done"))
    await _reader_exits(client)

    assert turns == [client]
    assert _frames(client) == _wire(
        _usage(used=150), _commands("skill-150"), _chunk("background done")
    )
    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        first = await stream.__anext__()
        # The usage frame was read before the chunk, so its count is applied by now.
        assert client.last_prompt_stats.context_used_tokens == 150
        _feed(reader, _AUTONOMOUS_END)
        rest = [e async for e in stream]

    assert (first.kind, first.text) == (EVENT_TEXT_CHUNK, "background done")
    assert [e.kind for e in rest] == [EVENT_COMPLETE]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_prompt_after_a_run_of_snapshots_reads_only_the_latest() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._maybe_start_idle_reader()
    _feed(reader, *[_usage(used=used) for used in range(1, 121)])
    await async_wait_until(lambda: reader._buffer == b"", timeout=5)
    await _parked(reader)

    _feed(reader, {"jsonrpc": "2.0", "id": 9, "result": {"stopReason": "end_turn"}})
    read: list[tuple[str, object]] = []
    async with contextlib.aclosing(client._prompt_loop(9, 5.0)) as loop:
        async for action, msg in loop:
            read.append((action, msg.params["update"]["used"] if msg.params else msg.id))
            if action == "complete":
                break

    assert read == [("update", 120), ("complete", 9)]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_frames_no_snapshot_supersedes_are_kept_in_arrival_order() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._maybe_start_idle_reader()
    future = _update({"sessionUpdate": "future_update", "detail": "x"})
    response = {"jsonrpc": "2.0", "id": 9, "result": {}}
    metadata = {"jsonrpc": "2.0", "method": "_kiro.dev/metadata", "params": {"sessionId": "s1"}}
    _feed(
        reader,
        _usage(used=1),
        _config("low"),
        _costed_usage(0.5, used=2),
        future,
        response,
        metadata,
        _usage(used=3),
        _config("high"),
        _costed_usage(0.5, used=4),
        _costed_usage(0.7, used=5),
        future,
        _chunk("reply"),
    )

    await _reader_exits(client)

    assert turns == [client]
    # Only the plain usage at 1 and the costed usage at 2 were superseded.
    assert _frames(client) == _wire(
        _config("low"),
        future,
        response,
        metadata,
        _usage(used=3),
        _config("high"),
        _costed_usage(0.5, used=4),
        _costed_usage(0.7, used=5),
        future,
        _chunk("reply"),
    )


@pytest.mark.asyncio
async def test_an_agent_started_turn_that_is_only_the_end_token_yields_no_text() -> None:
    """``stream_unsolicited`` reads its turn through the quiet-end token drop
    (``test_acp_end_token.py``), as a prompt turn does."""
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk(QUIET_END_TOKEN))
    _feed(reader, _AUTONOMOUS_END)

    async with contextlib.aclosing(
        client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
    ) as stream:
        kinds = [e.kind async for e in stream]

    assert kinds == [EVENT_COMPLETE]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_superseded_end_markers_between_turns_do_not_change_where_the_turn_ends() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    markers = [_usage(_AUTONOMOUS_ORIGIN, used=used) for used in range(1, 121)]

    await _handed_off(client, reader, *markers, _chunk("real "))
    assert _frames(client) == _wire(markers[-1], _chunk("real "))
    _feed(reader, _chunk("reply"), _AUTONOMOUS_END, _chunk("next turn"))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    # The kept marker precedes the turn's first activity, so only the closing one ends it.
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["real ", "reply"]
    assert [e.kind for e in events].count(EVENT_COMPLETE) == 1
    await async_wait_until(lambda: len(turns) == 2, timeout=5)
    assert client._buffer[0].params["update"]["content"]["text"] == "next turn"


@pytest.mark.asyncio
async def test_snapshot_frames_do_not_pile_up_across_reader_restarts() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._maybe_start_idle_reader()
    used = 0
    for _ in range(3):
        _feed(reader, *[_usage(used=used + step) for step in range(1, 61)])
        used += 60
        await async_wait_until(lambda: reader._buffer == b"", timeout=5)
        await _parked(reader)
        # A claim puts the held frames back in _buffer; its release restarts the reader.
        await client._claim_stdout()
        assert _frames(client) == _wire(_usage(used=used))
        client._release_stdout()

    _feed(reader, _chunk("after 180 usage frames"))
    await _reader_exits(client)

    assert turns == [client]
    assert _frames(client) == _wire(_usage(used=180), _chunk("after 180 usage frames"))


@pytest.mark.asyncio
async def test_a_cancel_inside_readline_loses_no_bytes_of_a_partial_line() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._maybe_start_idle_reader()
    whole = _line(_chunk("split across writes"))
    reader.feed_data(whole[:10])
    await _parked(reader)

    await client._stop_idle_reader()
    reader.feed_data(whole[10:])
    msg = await client._read_message(timeout=5)

    assert msg is not None
    assert msg.params["update"]["content"]["text"] == "split across writes"


@pytest.mark.asyncio
async def test_the_reader_runs_after_a_cancelled_turn() -> None:
    """A turn the user stopped still lets a later background result through."""
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    client._cancelled = True
    client._cancel_ts = time.monotonic() - 3600

    await _handed_off(client, reader, _chunk("background finished"))

    assert turns == [client]


async def _run_entry(client: AcpClient, entry: str) -> None:
    if entry == "send_message":
        await client.send_message("first", timeout=FALLBACK_TIMEOUT_SECS)
        return
    stream = getattr(client, entry)("first", timeout=FALLBACK_TIMEOUT_SECS)
    async with contextlib.aclosing(stream):
        async for _event in stream:
            pass


@pytest.mark.parametrize("failure", ["refused", "cancelled"])
@pytest.mark.parametrize("entry", ["stream_events", "send_message_stream", "send_message"])
@pytest.mark.asyncio
async def test_a_prompt_that_never_went_out_leaves_the_reader_free_to_start(
    entry: str, failure: str
) -> None:
    """A prompt entry that ends before its prompt is sent ends its turn too.

    Otherwise ``_turn_done`` stays clear, the idle reader never starts, and the
    reply the agent sends next (a background command finishing) waits in the pipe
    for the next prompt, which shows it under that message.
    """
    turns: list[AcpClient] = []
    client, reader, _sent = _steering_client(on_turn=turns.append)
    raised: type[BaseException] = AcpError if failure == "refused" else asyncio.CancelledError
    client._send_prompt = AsyncMock(side_effect=raised("not sent"))

    with pytest.raises(raised):
        await _run_entry(client, entry)

    assert client._turn_done.is_set()
    _feed(reader, _chunk("the background job finished"))
    await _reader_exits(client)
    assert turns == [client]
    assert client._agent_turn_pending() is True


@pytest.mark.parametrize("case", ["no_callback", "turn_in_flight", "dead"])
@pytest.mark.asyncio
async def test_no_idle_reader_when_nothing_could_take_the_turn(case: str) -> None:
    client, _reader, proc = _client(on_turn=None if case == "no_callback" else (lambda _c: None))
    if case == "turn_in_flight":
        client._turn_done.clear()
    if case == "dead":
        proc.returncode = 1

    client._maybe_start_idle_reader()

    assert client._idle_reader is None


@pytest.mark.parametrize("stopped_by", ["claim", "reset"])
@pytest.mark.asyncio
async def test_held_frames_go_back_unless_the_process_was_reset(stopped_by: str) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._maybe_start_idle_reader()
    task = client._idle_reader
    assert task is not None
    _feed(reader, _usage())
    await async_wait_until(lambda: reader._buffer == b"", timeout=5)
    await _parked(reader)

    if stopped_by == "claim":
        await client._stop_idle_reader()
    else:
        client._reset_state()
        await async_wait_until(task.done, timeout=5)

    assert _kinds(client) == (["usage_update"] if stopped_by == "claim" else [])
    assert task.done()


# ── Every stdout reader claims stdout first ──


def _callers_of(method: str) -> set[str]:
    callers: set[str] = set()
    for source in _CLIENT_SOURCES:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(node):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == method
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "self"
                ):
                    callers.add(node.name)
    return callers


_BOUND_BY_THE_CLAUDE_ADAPTER = (
    "_read_message",
    "ensure_ready",
    "_initialize_session",
    "_wait_for_response",
    "_drain_notifications",
    "wait_for_compaction",
    "_drain_post_compaction_metadata",
    "_read_steer_answers",
    "_prompt_loop",
    "_kill_process",
    "_reset_state",
)
# Prompt entry points the adapter queues behind an agent-started turn.
_QUEUED_BY_THE_CLAUDE_ADAPTER = (
    "send_message",
    "send_message_stream",
    "stream_events",
    "stream_command",
)


def test_every_read_message_caller_claims_stdout() -> None:
    client, _reader, _proc = _client()
    sites = _callers_of("_read_message")
    # _kill_process and _reset_state drop the reader, and _read_message holds a
    # pending turn's frames; they do not claim stdout.
    claimed = set(_BOUND_BY_THE_CLAUDE_ADAPTER) - {"_read_message", "_kill_process", "_reset_state"}
    assert claimed <= set(vars(client))

    # The idle reader is the one reader that is stopped instead of stopping. A
    # reader called only from claimed methods reads under their claim.
    unclaimed = sorted(
        name
        for name in sites
        if name not in claimed and not (_callers_of(name) and _callers_of(name) <= claimed)
    )

    assert sites >= {
        "_prompt_loop",
        "_wait_for_response",
        "_drain_notifications",
        "wait_for_compaction",
        "_drain_post_compaction_metadata",
    }
    assert unclaimed == ["_idle_read_loop"]


@pytest.mark.asyncio
async def test_a_kiro_client_runs_its_own_methods_and_never_reads_between_turns() -> None:
    """harness-parity H13: the idle reader adds no step to the Kiro path."""
    client, reader, _proc = _client(backend=ACP_BACKEND_KIRO, on_turn=lambda _c: None)

    bound = _BOUND_BY_THE_CLAUDE_ADAPTER + _QUEUED_BY_THE_CLAUDE_ADAPTER
    assert [name for name in bound if name in vars(client)] == []
    _feed(reader, {"jsonrpc": "2.0", "id": 5, "result": {}})
    await client._wait_for_response(5, timeout=5)
    assert client._idle_reader is None


def test_the_claude_adapter_binds_the_reader_once_across_respawns(monkeypatch, tmp_path) -> None:
    from kiro_crew.acp.harness import SpawnContext
    from kiro_crew.acp.harness import claude as claude_mod
    from kiro_crew.acp.harness import process_adapter_for
    from kiro_crew.agent_sdk.drivers.acp import forget_cached_resolution

    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    monkeypatch.setattr(
        claude_mod, "_resolve_claude_acp_bin", lambda: (["/opt/bin/claude-agent-acp"], "")
    )
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.87.0")
    monkeypatch.setattr(ClaudeAcpClient, "_seed_session_settings", AsyncMock())
    monkeypatch.setattr(AcpClient, "_prepare_session_mcp", AsyncMock())
    ctx = SpawnContext(
        agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path, session=client
    )
    forget_cached_resolution(ACP_BACKEND_CLAUDE)
    bound = _BOUND_BY_THE_CLAUDE_ADAPTER + _QUEUED_BY_THE_CLAUDE_ADAPTER
    try:
        assert [name for name in bound if name in vars(client)] == []
        asyncio.run(process_adapter_for(ACP_BACKEND_CLAUDE).resolve_spawn(ctx))
        first = {name: vars(client)[name] for name in bound}
        asyncio.run(process_adapter_for(ACP_BACKEND_CLAUDE).resolve_spawn(ctx))
    finally:
        forget_cached_resolution(ACP_BACKEND_CLAUDE)

    # A respawn runs the step again and wraps nothing twice.
    assert {name: vars(client)[name] for name in bound} == first


async def _run_site(client: AcpClient, reader: asyncio.StreamReader, site: str) -> None:
    if site == "ensure_ready":
        # A ready client, as when a prompt starts: nothing to spawn or read.
        client._work_dir_ready = True
        client._session_id = "s1"
        await client.ensure_ready()
    elif site == "_prompt_loop":
        _feed(reader, {"jsonrpc": "2.0", "id": 5, "result": {"stopReason": "end_turn"}})
        async with contextlib.aclosing(client._prompt_loop(5, 5.0)) as loop:
            async for action, _msg in loop:
                if action == "complete":
                    break
    elif site == "_wait_for_response":
        _feed(reader, {"jsonrpc": "2.0", "id": 5, "result": {}})
        await client._wait_for_response(5, timeout=5)
    elif site == "_drain_notifications":
        await client._drain_notifications(duration=0.2, idle_exit=0.1)
    elif site == "wait_for_compaction":
        await client.wait_for_compaction(timeout=0.2)
    elif site == "_read_steer_answers":
        _feed(reader, {"jsonrpc": "2.0", "id": 5, "result": {"stopReason": "end_turn"}})
        await client._read_steer_answers({5}, 5.0, into={})
    else:
        await client._drain_post_compaction_metadata(grace=0.2)


@pytest.mark.parametrize(
    "site",
    [
        "ensure_ready",
        "_prompt_loop",
        "_wait_for_response",
        "_drain_notifications",
        "wait_for_compaction",
        "_drain_post_compaction_metadata",
        "_read_steer_answers",
    ],
)
@pytest.mark.asyncio
async def test_each_read_site_stops_the_idle_reader_and_the_last_release_restarts_it(
    site: str,
) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._maybe_start_idle_reader()
    first = client._idle_reader
    assert first is not None
    await _parked(reader)

    # A second waiting readline() would raise "readuntil() called while another
    # coroutine is already waiting", so this only passes if the site stopped it.
    await await_until(
        asyncio.ensure_future(_run_site(client, reader, site)), what=f"the {site} read to return"
    )

    assert first.done()
    assert client._idle_reader is not first and client._idle_reader is not None
    await client._stop_idle_reader()


_THOUGHT = _update(
    {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "checking"}}
)
_COMPACTED = {
    "jsonrpc": "2.0",
    "method": "_kiro.dev/compaction/status",
    "params": {"status": {"type": "completed"}, "summary": ""},
}
_METADATA = {
    "jsonrpc": "2.0",
    "method": "_kiro.dev/metadata",
    "params": {"contextUsagePercentage": 12.5},
}
# Readers that file the notifications they read in _mcp_notifications.
_READERS_IN_THE_HAND_OFF_WINDOW = [
    "_wait_for_response",
    "wait_for_compaction",
    "_drain_post_compaction_metadata",
]


async def _run_reader(
    client: AcpClient, reader: asyncio.StreamReader, site: str, *frames: dict
) -> None:
    """Feed *frames*, then the frames that end the *site* reader, and run it."""
    if site == "_wait_for_response":
        _feed(reader, *frames, {"jsonrpc": "2.0", "id": 9, "result": {}})
        await client._wait_for_response(9, timeout=5)
    elif site == "wait_for_compaction":
        _feed(reader, *frames, _COMPACTED, _METADATA)
        await client.wait_for_compaction(timeout=5)
    else:
        _feed(reader, *frames, _METADATA)
        await client._drain_post_compaction_metadata(grace=5)


@pytest.mark.parametrize("site", _READERS_IN_THE_HAND_OFF_WINDOW)
@pytest.mark.asyncio
async def test_a_reader_in_the_hand_off_window_keeps_the_turns_frames_for_it(site: str) -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    await _handed_off(client, reader, _chunk("one"))

    await _run_reader(client, reader, site, _THOUGHT, _SESSION_INFO, _chunk("two"))

    # A frame that only reports state is still the reader's.
    assert [m.params for m in client._mcp_notifications] == [_SESSION_INFO["params"]]
    assert client._agent_turn_pending() is True
    assert turns == [client]
    _feed(reader, _AUTONOMOUS_END)
    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    assert (events[0].kind, events[0].text) == (EVENT_TEXT_CHUNK, "one")
    assert [
        (e.kind, e.text) for e in events if e.kind in (EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK)
    ] == [(EVENT_TEXT_CHUNK, "one"), (EVENT_THINKING_CHUNK, "checking"), (EVENT_TEXT_CHUNK, "two")]
    assert events[-1].kind == EVENT_COMPLETE
    await _stop_restarted_reader(client)


@pytest.mark.parametrize("site", _READERS_IN_THE_HAND_OFF_WINDOW)
@pytest.mark.asyncio
async def test_a_permission_request_in_the_window_keeps_its_place_among_the_turns_frames(
    site: str,
) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))

    await _run_reader(client, reader, site, _PERMISSION, _chunk("two"))

    assert [m.params for m in client._buffer] == [
        frame["params"] for frame in (_chunk("one"), _PERMISSION, _chunk("two"))
    ]
    assert client._agent_turn_pending() is True
    assert client._mcp_notifications == []


@pytest.mark.parametrize("site", _READERS_IN_THE_HAND_OFF_WINDOW)
@pytest.mark.asyncio
async def test_a_reader_in_the_window_keeps_the_turns_closing_usage_update(site: str) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))

    await _run_reader(client, reader, site, _chunk("two"), _AUTONOMOUS_END)

    # The turn's end is held with its chunks, so the turn still ends on it.
    assert client._mcp_notifications == []
    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["one", "two"]
    assert events[-1].kind == EVENT_COMPLETE
    assert list(client._buffer) == []
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_held_frames_go_back_ahead_of_what_the_reader_left_unread() -> None:
    client, _reader, _proc = _client(on_turn=lambda _c: None)
    response = {"jsonrpc": "2.0", "id": 9, "result": {}}
    client._buffer.extend(
        JsonRpcMessage.from_dict(f) for f in (_chunk("one"), response, _chunk("two"))
    )
    client._maybe_start_idle_reader()
    await _reader_exits(client)
    assert client._agent_turn_pending() is True

    await client._wait_for_response(9, timeout=5)

    assert [m.params["update"]["content"]["text"] for m in client._buffer] == ["one", "two"]


@pytest.mark.asyncio
async def test_frames_past_the_buffers_room_get_the_readers_own_handling() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._buffer = deque(maxlen=3)
    await _handed_off(client, reader, _chunk("1"))

    await _run_reader(client, reader, "_wait_for_response", _chunk("2"), _chunk("3"), _chunk("4"))

    # Holding the fourth would push one out of the deque when they go back.
    assert [m.params["update"]["content"]["text"] for m in client._buffer] == ["1", "2", "3"]
    assert [m.params["update"]["content"]["text"] for m in client._mcp_notifications] == ["4"]


@pytest.mark.asyncio
async def test_a_reset_during_the_window_drops_what_the_reader_held() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))
    wait = asyncio.ensure_future(client._wait_for_response(9, timeout=5))
    await _parked(reader)

    client._reset_state()
    _feed(reader, {"jsonrpc": "2.0", "id": 9, "result": {}})
    await await_until(wait, what="the request wait to return")

    assert list(client._buffer) == []
    assert client._agent_turn_held is None


@pytest.mark.asyncio
async def test_a_request_wait_that_puts_the_first_frame_back_keeps_the_hand_off() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    await _handed_off(client, reader, _PERMISSION)

    _feed(reader, {"jsonrpc": "2.0", "id": 9, "result": {}})
    await client._wait_for_response(9, timeout=5)

    assert client._agent_turn_pending() is True
    assert client._buffer[0].method == "session/request_permission"
    assert client._idle_reader is not None and client._idle_reader.done()
    assert turns == [client]


# ── Reading the turn while another reader holds its frames ──


async def _collect(stream) -> list:
    async with contextlib.aclosing(stream) as events:
        return [e async for e in events]


@pytest.mark.parametrize("site", _READERS_IN_THE_HAND_OFF_WINDOW)
@pytest.mark.asyncio
async def test_stream_unsolicited_waits_for_a_reader_that_holds_the_turns_frames(
    site: str,
) -> None:
    """A config-option push in the hand-off window must not leave the turn unread.

    The turn reads only once that reader has put the frames back, and then reads
    every one of them in order, the first included.
    """
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))
    if site == "_wait_for_response":
        holder = asyncio.ensure_future(client._wait_for_response(9, timeout=FALLBACK_TIMEOUT_SECS))
        ends: tuple[dict, ...] = ({"jsonrpc": "2.0", "id": 9, "result": {}},)
    elif site == "wait_for_compaction":
        holder = asyncio.ensure_future(client.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS))
        ends = (_COMPACTED, _METADATA)
    else:
        holder = asyncio.ensure_future(
            client._drain_post_compaction_metadata(grace=FALLBACK_TIMEOUT_SECS)
        )
        ends = (_METADATA,)
    _feed(reader, _chunk("two"))
    await async_wait_until(lambda: len(client._agent_turn_held or ()) == 2)
    assert client.has_pending_agent_turn() is True

    turn = asyncio.ensure_future(_collect(client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)))
    hold_end = client._agent_turn_hold_end
    assert hold_end is not None
    await async_wait_until(lambda: bool(hold_end._waiters) or turn.done())
    assert not turn.done()
    _feed(reader, *ends)
    await await_until(holder, what="the reader in the window")
    _feed(reader, _chunk("three"), _AUTONOMOUS_END)
    events = await await_until(turn, what="the agent-started turn")

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["one", "two", "three"]
    assert events[-1].kind == EVENT_COMPLETE
    assert client.has_pending_agent_turn() is False
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_turn_counts_as_pending_while_a_reader_holds_its_first_frame() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))
    wait = asyncio.ensure_future(client._wait_for_response(9, timeout=FALLBACK_TIMEOUT_SECS))
    await async_wait_until(lambda: client._agent_turn_held == [client._agent_turn_start])

    assert client._agent_turn_pending() is False
    assert client.has_pending_agent_turn() is True
    _feed(reader, {"jsonrpc": "2.0", "id": 9, "result": {}})
    await await_until(wait, what="the request wait")
    assert client.has_pending_agent_turn() is True

    loop = client._prompt_loop(5, FALLBACK_TIMEOUT_SECS)
    await loop.__anext__()
    await loop.aclose()
    assert client.has_pending_agent_turn() is False
    await client._stop_idle_reader()


@pytest.mark.parametrize("ended_by", ["_reset_state", "_kill_process"])
@pytest.mark.asyncio
async def test_a_kill_or_reset_wakes_a_stream_waiting_for_the_held_frames(
    ended_by: str, monkeypatch
) -> None:
    # On Windows the kill drains the real process tree, which a mock process has none of.
    monkeypatch.setattr(
        platform_compat, "terminate_windows_asyncio_tree", AsyncMock(return_value=True)
    )
    client, reader, proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("one"))
    wait = asyncio.ensure_future(client._wait_for_response(9, timeout=FALLBACK_TIMEOUT_SECS))
    await async_wait_until(lambda: client._agent_turn_held == [client._agent_turn_start])
    turn = asyncio.ensure_future(_collect(client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)))
    hold_end = client._agent_turn_hold_end
    assert hold_end is not None
    await async_wait_until(lambda: bool(hold_end._waiters) or turn.done())

    if ended_by == "_reset_state":
        client._reset_state()
    else:
        await client._kill_process()

    assert await await_until(turn, what="the woken agent-started turn") == []
    assert client.has_pending_agent_turn() is False
    proc.stdin.write.assert_not_called()
    _feed(reader, {"jsonrpc": "2.0", "id": 9, "result": {}})
    await await_until(wait, what="the request wait")


# ── stream_unsolicited ──


@pytest.mark.asyncio
async def test_stream_unsolicited_sends_nothing_and_ends_on_the_autonomous_result() -> None:
    turns: list[AcpClient] = []
    client, reader, proc = _client(on_turn=turns.append)
    await _handed_off(client, reader, _chunk("build "))
    _feed(reader, _HUMAN_END, _chunk("passed"), _AUTONOMOUS_END, _chunk("next turn"))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    # A human origin is a usage frame here; only the autonomous one ends the turn.
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["build ", "passed"]
    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].stop_reason == "end_turn"
    proc.stdin.write.assert_not_called()
    # The frame after the end marker is left for the restarted reader: a new turn.
    await async_wait_until(lambda: len(turns) == 2, timeout=5)
    assert client._agent_turn_pending() is True
    assert client._buffer[0].params["update"]["content"]["text"] == "next turn"


@contextlib.contextmanager
def _no_generator_finalization():
    """Keep every async generator started inside alive, as a reference cycle does until a
    later collection: only an explicit close runs its ``finally``."""
    hooks = sys.get_asyncgen_hooks()
    kept: list[object] = []

    def firstiter(agen: object) -> None:
        kept.append(agen)
        if hooks.firstiter is not None:
            hooks.firstiter(agen)

    sys.set_asyncgen_hooks(firstiter=firstiter, finalizer=hooks.finalizer)
    try:
        yield
    finally:
        sys.set_asyncgen_hooks(*hooks)
        kept.clear()


@pytest.mark.parametrize("stops_at_the_completion", [False, True])
@pytest.mark.asyncio
async def test_an_agent_started_turn_ends_without_waiting_on_garbage_collection(
    stops_at_the_completion: bool,
) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("build passed"))

    async def read() -> list:
        events: list = []
        async with contextlib.aclosing(
            client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
        ) as stream:
            async for event in stream:
                events.append(event)
                if stops_at_the_completion and event.kind == EVENT_COMPLETE:
                    break
        return events

    with _no_generator_finalization():
        _feed(reader, _AUTONOMOUS_END)
        events = await await_until(asyncio.ensure_future(read()), what="the agent-started turn")

    assert events[-1].kind == EVENT_COMPLETE
    assert client._turn_lock.locked() is False
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_prompts_reply_frees_the_turn_without_waiting_on_garbage_collection() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=8)

    with _no_generator_finalization():
        prompt = asyncio.ensure_future(client.send_message("hi", timeout=FALLBACK_TIMEOUT_SECS))
        await _parked(reader)
        _feed(reader, _chunk("answer"), {"jsonrpc": "2.0", "id": 8, "result": {}})
        assert await await_until(prompt, what="the prompt's reply") == "answer"

        assert client._turn_lock.locked() is False
        assert client._stdout_claims == 0


@pytest.mark.asyncio
async def test_a_scheduler_fire_ends_on_its_costed_usage_update_and_not_on_a_mid_turn_one() -> None:
    """A ScheduleWakeup cycle's result has no origin (acp_frames shape, adapter 0.114.0).

    Its usage_updates carry ``_claude/model`` and no ``_claude/origin``; only the
    closing one carries ``cost``, so the turn ends there and not mid-turn.
    """
    model_meta = {"_claude/model": "<model>"}
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    await _handed_off(client, reader, _chunk("It's"))
    _feed(
        reader,
        _with_meta(_usage(used=20), model_meta),
        _chunk(" 13:10 UTC."),
        _with_meta(_usage(used=21), model_meta),
        _with_meta(_costed_usage(0.01, used=21), model_meta),
        _chunk("next turn"),
    )

    async with contextlib.aclosing(
        client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
    ) as stream:
        events = [e async for e in stream]

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["It's", " 13:10 UTC."]
    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].stop_reason == "end_turn"
    assert [e.kind for e in events].count(EVENT_COMPLETE) == 1
    # The frame after the closing usage_update is left for the restarted reader.
    await async_wait_until(lambda: len(turns) == 2, timeout=FALLBACK_TIMEOUT_SECS)
    assert client._buffer[0].params["update"]["content"]["text"] == "next turn"


@pytest.mark.asyncio
async def test_a_stop_during_the_turn_ends_it_as_cancelled_on_the_autonomous_result() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("long reply"))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        first = await stream.__anext__()
        client._cancelled = True
        client._cancel_ts = time.monotonic()
        _feed(reader, _AUTONOMOUS_END)
        rest = [e async for e in stream]

    assert first.kind == EVENT_TEXT_CHUNK
    assert rest[-1].kind == EVENT_COMPLETE
    assert rest[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_stream_unsolicited_raises_when_the_process_dies() -> None:
    client, reader, proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("half"))
    proc.returncode = 1
    reader.feed_eof()

    events = []
    with pytest.raises(AcpError):
        async for event in client.stream_unsolicited(timeout=30):
            events.append(event)

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["half"]


@pytest.mark.asyncio
async def test_stream_unsolicited_ends_on_the_timeout_gate() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("no end marker"))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=0.3)) as stream:
        events = [e async for e in stream]

    # Text streamed, so the deadline ends it the way a user turn's stale end does.
    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].synthetic_completion is True
    await _stop_restarted_reader(client)


_PLAN = _update(
    {
        "sessionUpdate": "plan",
        "entries": [{"content": "check the build", "priority": "medium", "status": "pending"}],
    }
)
_ASK = {
    "jsonrpc": "2.0",
    "id": 3,
    "method": "session/request_permission",
    "params": {
        "sessionId": "s1",
        "toolCall": {"toolCallId": "t1", "title": "fs_write"},
        "options": [{"optionId": "allow", "kind": "allow_once", "name": "Allow"}],
    },
}


@pytest.fixture
def _stale_gate_expired(_floor_monkeypatch) -> None:
    """Any silence is past the stale-turn cutoff, and a silent read returns quickly."""
    _floor_monkeypatch.setattr(acp_client, "_STALE_TURN_TIMEOUT", 0)
    _floor_monkeypatch.setattr(
        acp_client,
        "_READ_TIMEOUT",
        0.05,  # flake-ok: silent-read poll interval, no test waits on it
    )


async def _read_approving(client: AcpClient) -> list:
    events = []
    async with contextlib.aclosing(client.stream_unsolicited()) as stream:
        async for event in stream:
            events.append(event)
            if event.kind == EVENT_PERMISSION_REQUEST:
                await client.approve_tool(event.request_id, "allow")
    return events


@pytest.mark.parametrize("first", [_THOUGHT, _PLAN, _ASK], ids=["thought", "plan", "permission"])
@pytest.mark.asyncio
async def test_an_agent_turn_that_goes_silent_before_any_text_ends_on_the_stale_turn_gate(
    first: dict, _stale_gate_expired: None
) -> None:
    """The cycle goes quiet after a frame that is not text and sends no closing frame.

    The adapter skips the closing usage_update of a cycle no assistant message set
    usage for. With no response to wait for either, only the stale-turn gate can end
    this read before the prompt timeout.
    """
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._consult_liveness_model_wait = AsyncMock(return_value=(VERDICT_UNKNOWN, "no movement"))
    await _handed_off(client, reader, first)

    # The read keeps the configured prompt timeout, which is hours, so only the
    # stale-turn gate can end it within this wait.
    events = await await_until(
        asyncio.ensure_future(_read_approving(client)),
        what="the silent agent-started turn to end",
    )

    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].synthetic_completion is True
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_user_turn_that_goes_silent_after_thinking_is_not_ended_by_the_stale_turn_gate(
    _stale_gate_expired: None,
) -> None:
    client, reader, _proc = _client()
    client._consult_liveness_model_wait = AsyncMock(return_value=(VERDICT_UNKNOWN, "no movement"))
    client._buffer.append(JsonRpcMessage.from_dict(_THOUGHT))

    with pytest.raises(AcpTimeoutError):
        async for _event in client._dispatch_events(
            5, 0.5  # flake-ok: the user turn must run to this deadline; that is what is tested
        ):
            pass

    client._consult_liveness_model_wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_prompt_that_starts_first_reads_the_frames_as_its_own() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("background result"))

    loop = client._prompt_loop(5, 5.0)
    action, msg = await loop.__anext__()
    await loop.aclose()

    assert action == "update"
    assert msg.params["update"]["content"]["text"] == "background result"
    assert client._agent_turn_pending() is False
    assert [e async for e in client.stream_unsolicited(timeout=30)] == []
    await client._stop_idle_reader()


@pytest.mark.asyncio
async def test_an_end_marker_before_the_first_activity_does_not_end_the_turn() -> None:
    """The lone marker an earlier cycle leaves between turns is read as usage."""
    turns: list[AcpClient] = []
    client, reader, _proc = _client(on_turn=turns.append)
    await _handed_off(client, reader, _AUTONOMOUS_END, _chunk("real "))
    _feed(reader, _chunk("reply"), _AUTONOMOUS_END)

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["real ", "reply"]
    assert [e.kind for e in events].count(EVENT_COMPLETE) == 1
    assert turns == [client]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_stream_unsolicited_yields_nothing_while_a_prompt_is_in_flight() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("background result"))
    # A prompt was written and its turn has not reached _prompt_loop yet.
    client._turn_done.clear()

    assert [e async for e in client.stream_unsolicited(timeout=30)] == []
    assert client._agent_turn_pending() is True


@pytest.mark.asyncio
async def test_a_claim_cancelled_while_the_reader_stops_restarts_it(monkeypatch) -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._maybe_start_idle_reader()
    first = client._idle_reader
    assert first is not None
    await _parked(reader)
    stop = client._stop_idle_reader

    async def _stop_then_cancelled() -> None:
        await stop()
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(client, "_stop_idle_reader", _stop_then_cancelled)
        with pytest.raises(asyncio.CancelledError):
            await client._claim_stdout()

    assert client._stdout_claims == 0
    assert first.done()
    assert client._idle_reader is not first and client._idle_reader is not None
    await client._stop_idle_reader()


@pytest.mark.asyncio
async def test_the_tail_of_a_prompt_whose_turn_ended_early_ends_on_its_response() -> None:
    """A user turn reaped before its reply finished leaves a tail that ends on its response."""
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._next_id = 8  # the prompt was request 7
    await _handed_off(client, reader, _chunk("late tail"))
    late_response = {"jsonrpc": "2.0", "id": 7, "result": {"stopReason": "cancelled"}}
    _feed(reader, _HUMAN_END, late_response, _chunk("next"))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["late tail"]
    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].stop_reason == "cancelled"
    assert events[-1].synthetic_completion is False
    await async_wait_until(client._agent_turn_pending, timeout=5)
    assert client._buffer[0].params["update"]["content"]["text"] == "next"


@pytest.mark.asyncio
async def test_a_response_to_a_request_sent_during_the_turn_is_left_for_its_reader() -> None:
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client._next_id = 8
    await _handed_off(client, reader, _chunk("background "))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        first = await stream.__anext__()
        req_id = client._next_req_id()
        _feed(reader, {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        rest = [e async for e in stream]

    assert first.kind == EVENT_TEXT_CHUNK
    assert [e.kind for e in rest] == [EVENT_COMPLETE]
    await _stop_restarted_reader(client)
    assert client._buffer[0].id == req_id


@pytest.mark.asyncio
async def test_a_prompt_waits_behind_the_agent_started_turn_and_keeps_its_own_state() -> None:
    """RFC decision 3: a user message queues behind the agent-started turn."""
    client, reader, _proc = _client(on_turn=lambda _c: None)
    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=8)
    await _handed_off(client, reader, _chunk("background "))
    gate = client._agent_turn_gate
    assert gate is not None

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        assert (await stream.__anext__()).kind == EVENT_TEXT_CHUNK
        # The user stops the agent-started turn, then sends a message.
        client._cancelled = True
        client._cancel_ts = time.monotonic()
        prompt = asyncio.create_task(client.send_message("hi", timeout=30))
        await async_wait_until(lambda: bool(gate._waiters), timeout=5)
        assert client._cancelled is True
        client._send_prompt.assert_not_awaited()
        _feed(reader, _AUTONOMOUS_END)
        rest = [e async for e in stream]

    assert rest[-1].stop_reason == "cancelled"
    # The prompt's own loop reads stdout, so what is fed next is its reply.
    await async_wait_until(
        lambda: client._send_prompt.await_count == 1 and client._stdout_claims == 1, timeout=5
    )
    await _parked(reader)
    assert client.has_active_turn() is True
    _feed(
        reader, _chunk("answer"), {"jsonrpc": "2.0", "id": 8, "result": {"stopReason": "end_turn"}}
    )
    assert await await_until(prompt, what="the prompt's reply") == "answer"
    assert client.has_active_turn() is False
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_prompt_past_the_gate_keeps_stream_unsolicited_out(monkeypatch) -> None:
    from kiro_crew.acp import client as acp_client

    client, reader, _proc = _client(on_turn=lambda _c: None)
    await _handed_off(client, reader, _chunk("background result"))
    release = asyncio.Event()

    async def _timeout(value: float | None) -> float:
        if value == 30:  # the prompt's, which has not cleared _turn_done yet
            await release.wait()
        return value or 5

    monkeypatch.setattr(acp_client, "_effective_prompt_timeout_async", _timeout)
    prompt = asyncio.create_task(client.send_message("hi", timeout=30))
    await async_wait_until(lambda: client._prompts_in_flight == 1, timeout=5)
    assert client._turn_done.is_set()

    assert [e async for e in client.stream_unsolicited(timeout=5)] == []
    assert client._agent_turn_pending() is True
    prompt.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await prompt
    assert client._prompts_in_flight == 0
    await client._stop_idle_reader()


# ── Steers ──


_PROMPT_END = {"jsonrpc": "2.0", "id": 8, "result": {"stopReason": "end_turn"}}


def _steering_client(*, on_turn=None) -> tuple[AcpClient, asyncio.StreamReader, list[dict]]:
    """A claude client whose adapter takes ``_session/steering``, and the frames it writes."""
    client, reader, _proc = _client(on_turn=on_turn or (lambda _c: None))
    client._session_id = "s1"
    client._agent_version = "0.89.1"
    client._steering_advertised = True
    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=8)
    client._next_id = 9  # the prompt was request 8
    sent: list[dict] = []

    async def _write(data: bytes, request_id: int, method: str) -> None:
        sent.append(json.loads(data))

    client._write_request_bounded = _write
    return client, reader, sent


def _steering_ids(sent: list[dict]) -> list[int]:
    return [frame["id"] for frame in sent if frame.get("method") == METHOD_SESSION_STEERING]


def _steering_answer(request_id: int, outcome: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": {"outcome": outcome}}


async def _user_turn(client: AcpClient) -> asyncio.Future[list]:
    """Read a user turn in the background, returned once it takes steers."""

    async def _read() -> list:
        async with contextlib.aclosing(client.stream_events("first", timeout=30)) as events:
            return [event async for event in events]

    turn = asyncio.ensure_future(_read())
    await async_wait_until(lambda: client._steering_turn_req == 8 or turn.done(), timeout=5)
    return turn


@pytest.mark.asyncio
async def test_an_agent_started_turn_takes_no_steer_and_the_next_user_turn_does() -> None:
    client, reader, sent = _steering_client()
    await _handed_off(client, reader, _chunk("background "))

    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        assert (await stream.__anext__()).kind == EVENT_TEXT_CHUNK
        # False sends the caller down its queue path.
        assert await client.steer("change course") is False
        _feed(reader, _AUTONOMOUS_END)
        rest = [e async for e in stream]

    assert rest[-1].kind == EVENT_COMPLETE
    assert sent == []
    await async_wait_until(lambda: client._stdout_claims == 0, timeout=5)
    turn = await _user_turn(client)
    steer = asyncio.ensure_future(client.steer("change course"))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent), timeout=5)
    _feed(reader, _steering_answer(steering_id, "injected"))
    assert await await_until(steer, what="the steer") is True
    _feed(reader, _HUMAN_END, _PROMPT_END)
    events = await await_until(turn, what="the user turn")

    assert [e.kind for e in events][-2:] == [EVENT_STEER_CONSUMED, EVENT_COMPLETE]
    assert client._unanswered_steering_ids() == set()
    await _stop_restarted_reader(client)


@pytest.mark.parametrize(
    ("stopped_waiting_on", "outcome"), [("timeout", "injected"), ("turn_end", "promptRequired")]
)
@pytest.mark.asyncio
async def test_a_late_steering_answer_does_not_end_the_agent_started_turn(
    monkeypatch, stopped_waiting_on: str, outcome: str
) -> None:
    """A steer sent in a user turn stops waiting; its answer lands in the next turn."""
    from kiro_crew.acp import client as acp_client

    if stopped_waiting_on == "timeout":
        monkeypatch.setattr(acp_client, "STEERING_ANSWER_WAIT_SECS", 0.0)
    turns: list[AcpClient] = []
    client, reader, sent = _steering_client(on_turn=turns.append)
    turn = await _user_turn(client)
    steer = asyncio.ensure_future(client.steer("change course"))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent), timeout=5)
    if stopped_waiting_on == "timeout":
        assert await await_until(steer, what="the steer") is False
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    assert await await_until(steer, what="the steer") is False

    await async_wait_until(lambda: client._stdout_claims == 0, timeout=5)
    await _handed_off(client, reader, _chunk("background "))
    _feed(reader, _steering_answer(steering_id, outcome), _chunk("finished"), _AUTONOMOUS_END)
    async with contextlib.aclosing(client.stream_unsolicited(timeout=30)) as stream:
        events = [e async for e in stream]

    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["background ", "finished"]
    assert [e.kind for e in events].count(EVENT_COMPLETE) == 1
    assert events[-1].stop_reason == "end_turn"
    assert turns == [client]
    assert client._unanswered_steering_ids() == set()
    await _stop_restarted_reader(client)
