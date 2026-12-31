"""Kiro's engine says it is waiting to send a limited request again (``kas_wait_notices``).

The sentences are the ones engine 0.66.179 puts in ``_kiro/system/notify``, with an
invented model name. What must hold: the frame is counted once however many sessions
share the engine, a chat shows each cause at most once a turn, and nothing reads the
frame as an answer to the prompt.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _drain, _feed, _make_runtime, _register, _start_reader, _stop_reader
from test_dashboard_chat import TestRunChatTransientRetry as _Suite

from kiro_crew.acp import kas_wait_notices as kwn
from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.transport_errors import AcpError, _raise_acp_error
from kiro_crew.acp.types import EVENT_HARNESS_NOTICE, JsonRpcMessage, TurnUsage
from kiro_crew.acp.user_rate_limit_errors import pace_user_rate_limit
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
    TRANSIENT_RETRY_KIND,
)
from kiro_crew.dashboard.harness_notice_rows import notice_row
from kiro_crew.metrics.events import KIRO_LIMITED_REQUESTS, in_flight_bucket
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)

_USER_LIMIT = "You're sending requests faster than your rate limit allows. Retrying in 8 seconds."
_MODEL_LOAD = (
    "Example Model is experiencing high load and has been rate limited. Retrying may take "
    "longer; consider selecting another model."
)
_GATEWAY = "Your organization\u2019s gateway is limiting requests. Retrying in 8 seconds."

_DONE = LLMEvent(kind=EVENT_COMPLETE, usage=TurnUsage(duration_ms=0, credits=0.5))


def _msg(message: object, **fields) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=kwn.METHOD_KAS_SYSTEM_NOTIFY,
        params={"level": "warning", "message": message},
        **fields,
    )


def _frame(message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": kwn.METHOD_KAS_SYSTEM_NOTIFY,
        "params": {"level": "warning", "message": message},
    }


@pytest.fixture
def counted(monkeypatch) -> list[dict]:
    """The attributes of every limited request counted."""
    points: list[dict] = []

    def _emit(name, attrs=None, *_args, **_kwargs):
        assert name == KIRO_LIMITED_REQUESTS
        points.append(dict(attrs))

    monkeypatch.setattr(rlg, "emit_counter", _emit)
    return points


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (_USER_LIMIT, ("user_limit", 8, "")),
        (
            "You're using credits faster than your rate limit allows. Retrying in 1 second.",
            ("user_limit", 1, ""),
        ),
        (
            "You're sending requests faster than your rate limit allows. Retrying in 2 minutes.",
            ("user_limit", 120, ""),
        ),
        (_MODEL_LOAD, ("model_load", 0, "Example Model")),
        ("Example Model is experiencing high load.", ("model_load", 0, "Example Model")),
        (
            "The selected model is experiencing high load, rate limiting applied. "
            "Consider switching models.",
            ("model_load", 0, ""),
        ),
        (_GATEWAY, ("gateway", 0, "")),
        ("Your organization's gateway is limiting requests.", ("gateway", 0, "")),
    ],
)
def test_each_wait_sentence_is_read(message, expected):
    notice = kwn.read_wait_notice(_msg(message))
    assert notice is not None
    assert (notice.cause, notice.seconds, notice.model) == expected


@pytest.mark.parametrize(
    "msg",
    [
        # The method's other notices, which are not waits.
        _msg("MCP server 'docs' failed to connect."),
        _msg("Your organization\u2019s gateway returned an error. Retrying in 8 seconds."),
        _msg("x" * 600 + _USER_LIMIT),
        _msg(None),
        JsonRpcMessage(method=kwn.METHOD_KAS_SYSTEM_NOTIFY, params=None),
        JsonRpcMessage(method="session/update", params={"message": _USER_LIMIT}),
        # A request wants an answer; only a notification is read here.
        _msg(_USER_LIMIT, id=7),
    ],
)
def test_any_other_frame_is_left_alone(msg, counted):
    assert kwn.read_wait_notice(msg) is None
    assert kwn.wait_event(msg) is None
    kwn.count_wait(msg)
    assert counted == []


def test_the_event_belongs_to_no_session_even_when_one_is_served():
    """A sub-agent counts its own events to tell a refused prompt from one in progress."""
    event = kwn.wait_event(_msg(_USER_LIMIT, fanout_no_owner=False))
    assert event is not None and event.kind == EVENT_HARNESS_NOTICE
    assert event.runtime_global is True


async def _dispatched(session_id: str, frame: JsonRpcMessage) -> list:
    """The events a session's turn yields for *frame* and the end of its prompt."""
    runtime = MagicMock()
    runtime.pid = None
    runtime.is_alive = MagicMock(return_value=True)
    runtime.send_notification = AsyncMock()
    runtime.acp_backend = "kas"
    runtime._last_activity = time.monotonic()
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(frame)
    queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    handle = AcpSessionHandle(session_id, queue, runtime)
    handle._turn_done.clear()
    return [event async for event in handle._dispatch_events(1, 5.0)]


@pytest.mark.asyncio
async def test_a_shared_engine_counts_one_frame_once_and_hands_it_to_each_session(counted):
    rt, reader, _ = _make_runtime()
    queues = _register(rt, "sA", "sB")
    task = await _start_reader(rt)
    try:
        _feed(reader, _frame(_USER_LIMIT))
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert counted == [{"cause": "user_limit", "outcome": "retrying", "in_flight": "unknown"}]
    for sid, queue in queues.items():
        (frame,) = [queue.get_nowait() for _ in range(queue.qsize())]
        events = await _dispatched(sid, frame)
        waits = [event for event in events if event.kind == EVENT_HARNESS_NOTICE]
        assert [event.harness_notice.seconds for event in waits] == [8]


@pytest.mark.parametrize(
    ("throttle", "text", "backend", "expected"),
    [
        (True, "USER_REQUEST_RATE_EXCEEDED", "kas", ["user_limit"]),
        (True, "INSUFFICIENT_MODEL_CAPACITY", "kas", ["model_load"]),
        (True, "Example Model is experiencing high traffic. Try again.", "kas", ["model_load"]),
        # Another harness's limit is not Kiro's, and an error that is no throttle is neither.
        (True, "USER_REQUEST_RATE_EXCEEDED", "claude_code", []),
        (True, "Too many requests", "kas", []),
        (False, "INSUFFICIENT_MODEL_CAPACITY", "kas", []),
    ],
)
def test_a_prompt_that_fails_on_a_limit_is_counted(throttle, text, backend, expected, counted):
    pace_user_rate_limit(throttle, text, backend)
    assert [(p["cause"], p["outcome"]) for p in counted] == [(c, "failed") for c in expected]


@pytest.mark.parametrize(
    ("retry", "backend", "expected"),
    [
        ("THROTTLING", "kas", [("gateway", "failed")]),
        ("CLIENT_ERROR", "kas", []),
        ("TRANSIENT", "kas", []),
        ("THROTTLING", "claude", []),
    ],
)
def test_a_prompt_the_organizations_gateway_limited_is_counted(retry, backend, expected, counted):
    """It is raised before any text rule reads it, and it stays terminal."""
    frame = {
        "code": -32000,
        "message": "Your organization\u2019s gateway returned an error (HTTP 429): slow down",
        "data": {"errorType": "GatewayError", "retryErrorType": retry},
    }
    with pytest.raises(AcpError) as raised:
        _raise_acp_error(frame, None, backend=backend)
    assert [(p["cause"], p["outcome"]) for p in counted] == expected
    assert raised.value.throttle is False and raised.value.transient is False


@pytest.mark.asyncio
async def test_the_count_carries_the_prompts_in_flight_with_the_gate_off(counted):
    gate = rlg.install(rlg.RequestLimitGate(enabled=lambda: False))
    try:
        tickets = [await gate.admit(object(), "kas") for _ in range(3)]
        rlg.count_limited("user_limit", "retrying")
        for ticket in tickets:
            ticket.release()
        rlg.count_limited("user_limit", "retrying")
    finally:
        rlg.uninstall()
    assert [p["in_flight"] for p in counted] == ["2-4", "0-1"]


def test_every_count_has_a_bucket():
    counts = (None, 0, 1, 2, 4, 5, 9, 10, 19, 20, 400)
    assert [in_flight_bucket(n) for n in counts] == [
        "unknown", "0-1", "0-1", "2-4", "2-4", "5-9", "5-9", "10-19", "10-19", "20+", "20+",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("message", "token", "args", "text"),
    [
        (
            _USER_LIMIT,
            "engine_wait_user_limit",
            {"seconds": 8},
            "⚠️ You reached Kiro's rate limit. Trying again in 8 s.",
        ),
        (
            _MODEL_LOAD,
            "engine_wait_model_load",
            {"model": "Example Model"},
            "⚠️ Example Model is busy. Trying again.",
        ),
        (
            "The selected model is experiencing high load.",
            "engine_wait_model_load_unnamed",
            None,
            "⚠️ The selected model is busy. Trying again.",
        ),
        (
            _GATEWAY,
            "engine_wait_gateway",
            None,
            "⚠️ Your organization's gateway is limiting requests. Trying again.",
        ),
    ],
)
def test_each_cause_has_its_row(message, token, args, text):
    row = notice_row(kwn.read_wait_notice(_msg(message)))
    assert row is not None
    content, meta = row
    assert content == text
    assert meta["notice"] == token and meta.get("notice_args") == args


def _wait(message: str) -> LLMEvent:
    event = kwn.wait_event(_msg(message))
    assert event is not None
    return event


def _tokens(slot) -> list[str]:
    found = [(m.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY) for m in slot.messages]
    return [token for token in found if token and token.startswith("engine_wait")]


async def _run(tmp_path, monkeypatch, stream):
    state = _Suite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    client = _Suite._client(stream)
    client.backend = "kas"
    _Suite._wire_sessions(state, client)
    await _run_chat(state, slot, "hi")
    await _Suite._drain_bg(state)
    return slot


@pytest.mark.asyncio
async def test_a_turn_shows_each_cause_once_above_the_reply(tmp_path, monkeypatch):
    async def _stream(msg):
        for message in (_USER_LIMIT, _USER_LIMIT, _MODEL_LOAD, _USER_LIMIT):
            yield _wait(message)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _wait(_GATEWAY)  # another chat's: this one is streaming its reply
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream)
    assert _tokens(slot) == ["engine_wait_user_limit", "engine_wait_model_load"]
    roles = [m["role"] for m in slot.messages if m["role"] in ("notice", "assistant")]
    assert roles == ["notice", "notice", "assistant"]


@pytest.mark.asyncio
async def test_a_wait_after_a_tool_call_is_shown(tmp_path, monkeypatch):
    """The turn's next model request can be the limited one: the call ended the segment."""

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Reading it. ")
        yield LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title="read", tool_kind="read")
        yield _wait(_USER_LIMIT)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream)
    assert _tokens(slot) == ["engine_wait_user_limit"]


@pytest.mark.asyncio
async def test_a_wait_is_not_the_models_first_event(tmp_path, monkeypatch):
    """The request was refused, so the turn's first-event notice stays armed."""
    armed: list[bool] = []
    turns: list = []
    real_arm = chat_runner._arm_first_event_notice

    def _arm(turn):
        real_arm(turn)
        turns.append(turn)

    monkeypatch.setattr(chat_runner, "_arm_first_event_notice", _arm)

    async def _stream(msg):
        yield _wait(_USER_LIMIT)
        armed.append(turns[0]._first_event_wait is not None)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        armed.append(turns[0]._first_event_wait is not None)
        yield _DONE

    await _run(tmp_path, monkeypatch, _stream)
    assert armed == [True, False]


def test_no_second_row_under_the_pending_throttle_row():
    """The ladder's own row already says the limit was reached and a retry follows."""
    pending = {
        "role": "error",
        "content": "x",
        "meta": {
            "kind": TRANSIENT_RETRY_KIND,
            TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING,
        },
    }
    turn = SimpleNamespace(
        slot=SimpleNamespace(messages=[pending]),
        has_assistant_text=False,
        _engine_waits_shown=set(),
    )
    assert chat_runner._on_engine_wait(turn, _wait(_USER_LIMIT)) is True
    assert turn.slot.messages == [pending] and turn._engine_waits_shown == set()
    assert chat_runner._on_engine_wait(turn, _DONE) is False
