"""A MiMo Code turn whose model call returned nothing fails instead of ending empty.

MiMo Code 0.1.18, signed out on a picked Xiaomi model, gets 401 from Xiaomi's API,
logs it, and answers ``session/prompt`` with one ``usage_update`` (``used`` 0) and
``end_turn`` with zero usage: no text, no JSON-RPC error. The read loop fails that turn.
A turn that answered anything, even with zero usage (the recorded rejected-tool turn in
``fixtures/acp_frames/mimocode/session-live.jsonl``), and an answer with no usage at all
(the busy-session drop), still end as before.
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.base import HarnessReadBack
from kiro_crew.acp.no_model_provider import mimocode_hosted_fallback_message
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import ACP_BACKEND_MIMOCODE, ACP_BACKEND_OPENCODE, JsonRpcMessage
from kiro_crew.agent_sdk import host_auth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SESSION = "ses-1"
_MODEL = "xiaomi/mimo-v2.6-pro-ultraspeed"
_REQ = 7
_ZERO = {"totalTokens": 0, "inputTokens": 0, "outputTokens": 0}


def _client(tmp_path, *, backend=ACP_BACKEND_MIMOCODE, model=_MODEL, credential=False):
    client = AcpClient(work_dir=tmp_path, acp_backend=backend)
    client._session_id = _SESSION
    client._resolved_model_id = model
    client._process_adapter = SimpleNamespace(  # type: ignore[assignment]
        read_back=HarnessReadBack(hosted_credential=credential)
    )
    return client


def _update(kind: str, **fields) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={"sessionId": _SESSION, "update": {"sessionUpdate": kind, **fields}},
    )


def _usage_zero() -> JsonRpcMessage:
    return _update("usage_update", used=0, size=200000)


def _text() -> JsonRpcMessage:
    return _update("agent_message_chunk", content={"type": "text", "text": "hi"})


def _answer(usage=_ZERO, stop="end_turn") -> JsonRpcMessage:
    result: dict = {"stopReason": stop, "_meta": {}}
    if usage is not None:
        result["usage"] = usage
    return JsonRpcMessage(id=_REQ, result=result)


async def _turn(client: AcpClient, frames: list[JsonRpcMessage]) -> list:
    queued = deque(frames)

    async def fake_read(timeout=20.0):
        if client._buffer:
            return client._buffer.popleft()
        return queued.popleft() if queued else None

    client._read_message = fake_read  # type: ignore[method-assign]
    client._read_new_tool_results = AsyncMock(return_value=[])  # type: ignore[method-assign]

    async def collect() -> list:
        events = []
        async with aclosing(
            client._dispatch_events(req_id=_REQ, timeout=FALLBACK_TIMEOUT_SECS)
        ) as stream:
            async for event in stream:
                events.append(event)
        return events

    return await asyncio.wait_for(collect(), timeout=30.0)


class TestAnEmptyTurnFails:
    @pytest.mark.asyncio
    async def test_signed_out_on_a_xiaomi_model_names_the_sign_in(self, tmp_path):
        client = _client(tmp_path)

        with pytest.raises(AcpError) as info:
            await _turn(client, [_usage_zero(), _answer()])

        text = str(info.value)
        assert _MODEL in text
        assert "returned nothing" in text
        assert host_auth.signed_out_message(ACP_BACKEND_MIMOCODE) in text
        assert info.value.transient is False
        assert info.value.user_worded is True
        assert info.value.sign_in_needed is True
        # The turn lock is released on the raise, so the next turn can read.
        assert not client._turn_lock.locked()

    @pytest.mark.asyncio
    async def test_signed_in_says_the_call_returned_nothing(self, tmp_path):
        client = _client(tmp_path, credential=True)

        with pytest.raises(AcpError) as info:
            await _turn(client, [_answer()])

        text = str(info.value)
        assert "returned nothing" in text
        assert "not signed in" not in text
        assert info.value.sign_in_needed is False

    @pytest.mark.asyncio
    async def test_a_provider_of_the_operators_own_is_not_told_to_sign_in(self, tmp_path):
        client = _client(tmp_path, model="local/fake-model")

        with pytest.raises(AcpError) as info:
            await _turn(client, [_answer({"totalTokens": 0})])

        assert info.value.sign_in_needed is False


class TestOtherTurnsEndAsBefore:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "frames",
        [
            pytest.param([_text(), _usage_zero(), _answer()], id="text-with-zero-usage"),
            pytest.param(
                [_update("tool_call", toolCallId="c1", title="bash", status="pending"), _answer()],
                id="tool-call-with-zero-usage",
            ),
            pytest.param([_answer(usage=None)], id="busy-drop-no-usage"),
            pytest.param([_answer({})], id="empty-usage"),
            pytest.param([_answer({"totalTokens": 12, "outputTokens": 12})], id="tokens-used"),
            pytest.param([_answer(stop="cancelled")], id="cancelled"),
        ],
    )
    async def test_mimocode_turn_is_not_failed(self, tmp_path, frames):
        events = await _turn(_client(tmp_path), frames)
        assert events

    @pytest.mark.asyncio
    async def test_another_backend_is_untouched(self, tmp_path):
        client = _client(tmp_path, backend=ACP_BACKEND_OPENCODE, model="opencode/big-pickle")
        events = await _turn(client, [_usage_zero(), _answer()])
        assert events


def test_the_refusal_no_longer_offers_the_hosted_model_unsigned():
    text = mimocode_hosted_fallback_message(_MODEL)
    assert "without signing in on purpose" not in text
    assert "model picker" not in text
    assert host_auth.signed_out_message(ACP_BACKEND_MIMOCODE) in text
