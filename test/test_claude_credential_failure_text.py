"""claude's credential failure, sent as reply text just before the prompt's error.

claude-agent-acp 0.115.0 and 0.117.1 forward Claude Code's synthetic API-error message
as an ``agent_message_chunk`` and 2 ms later fail the prompt
(``ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR``). The two live captures are replayed
through ``AcpClient.stream_events``: the text is no reply, it rides on the error,
and the dashboard's row for that error carries the localized card with the text
as its detail. The captures' ``_claude/sdkMessage`` frames are left out: the
transport reader takes them before any turn reads a frame.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta
from kiro_crew.testing.wait import default_timeout

_FRAMES = Path(__file__).resolve().parent / "fixtures" / "acp_frames" / "claude"
PROMPT_ID = 1000
EXPIRED = "credential-expired-live.jsonl"
UNLOADABLE = "credential-unloadable-live.jsonl"
#: claude-agent-acp 0.117.1's answer to the same expired token, captured live on the
#: same drive: the kind names the refused credential, and the prose, which names a
#: "proxy token" beside the provider's 403, is the chunk's.
_EXPIRED_0117 = {
    "code": -32603,
    "data": {"errorKind": "authentication_failed"},
    "message": (
        "Internal error: AWS authentication failed \u00b7 refresh your AWS credentials "
        "(SSO sign-in, access keys, API key or proxy token) and retry \u00b7 if credentials "
        "are current, check AWS permissions and model access \u00b7 API Error: 403 The "
        "security token included in the request is expired"
    ),
}


def _with_error(frames: list[dict[str, Any]], error: dict[str, Any] | None) -> list[dict[str, Any]]:
    """*frames* with the prompt's error replaced by *error*; None keeps the recorded one."""
    if error is None:
        return frames
    return [
        {"jsonrpc": "2.0", "id": f["id"], "error": error} if "error" in f else f for f in frames
    ]


def _recorded(name: str) -> list[dict[str, Any]]:
    """The capture's turn frames: its reply chunk and the prompt's answer."""
    frames = []
    for line in (_FRAMES / name).read_text(encoding="utf-8").splitlines():
        frame = json.loads(line)
        if "_meta" not in frame and frame.get("method") != "_claude/sdkMessage":
            frames.append(frame)
    return frames


def _chunk_text(frames: list[dict[str, Any]]) -> str:
    (text,) = [
        f["params"]["update"]["content"]["text"]
        for f in frames
        if f.get("method") == "session/update"
    ]
    return text


def _chunk(text: str, message_id: str) -> dict[str, Any]:
    update = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text},
        "messageId": message_id,
    }
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "sess-1", "update": update},
    }


def _client() -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sess-1"
    client._process = MagicMock()
    client._process.returncode = None
    client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
    client._send_prompt = AsyncMock(return_value=PROMPT_ID)  # type: ignore[method-assign]
    client._is_process_alive = lambda: True  # type: ignore[method-assign]
    return client


async def _turn(frames: list[dict[str, Any]]) -> tuple[list[AcpEvent], AcpError | None]:
    """Replay *frames* as one prompt turn: the events it yields, and the error it raised."""
    client = _client()
    inbound: asyncio.Queue[JsonRpcMessage] = asyncio.Queue()
    for frame in frames:
        msg = JsonRpcMessage.from_dict(frame)
        if msg.method is None:
            msg.id = PROMPT_ID
        inbound.put_nowait(msg)

    async def _read(timeout: float = 0.0) -> JsonRpcMessage | None:
        return await inbound.get()

    client._read_message = _read  # type: ignore[method-assign]
    events: list[AcpEvent] = []
    try:
        async with asyncio.timeout(default_timeout()):
            async for event in client.stream_events("hello", timeout=default_timeout()):
                events.append(event)
    except AcpError as exc:
        return events, exc
    return events, None


def _texts(events: list[AcpEvent]) -> list[str]:
    return [e.text for e in events if e.kind == EVENT_TEXT_CHUNK]


@pytest.mark.parametrize(
    "error",
    [pytest.param(None, id="recorded-0.115.0"), pytest.param(_EXPIRED_0117, id="0.117.1")],
)
@pytest.mark.asyncio
async def test_an_expired_token_text_is_no_reply_and_the_row_is_the_localized_card(error):
    frames = _with_error(_recorded(EXPIRED), error)
    text = _chunk_text(frames)

    events, exc = await _turn(frames)

    assert _texts(events) == []
    assert exc is not None and exc.sign_in_needed and not exc.transient
    assert exc.harness_failure_text == text
    # Read as a sign-out of Claude Code; the text said the provider refused.
    assert str(exc).startswith("The model provider refused the agent's credentials.")
    assert str(exc).endswith(f"Details: {text}")
    assert "not signed in" not in str(exc)
    assert _terminal_error_meta(exc) == {
        "kind": "sign_in_required",
        **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CREDENTIALS_REFUSED, detail=text),
    }


def test_the_kind_alone_words_the_refused_credential():
    """With no held text to carry (a chat on the shared runtime), the error itself
    names the provider's refusal and quotes its prose, not Claude Code's sign-in."""
    from kiro_crew.acp.transport_errors import _raise_acp_error

    with pytest.raises(AcpError) as raised:
        _raise_acp_error(_EXPIRED_0117, backend=ACP_BACKEND_CLAUDE)

    assert raised.value.sign_in_needed and not raised.value.transient
    assert str(raised.value).startswith(
        "The model provider refused the agent's credentials. Refresh them, then send your "
        "message again. Details: AWS authentication failed"
    )
    assert "not signed in" not in str(raised.value)


@pytest.mark.asyncio
async def test_the_same_prose_without_the_kind_is_not_a_refused_credential():
    """Only the structured kind makes 0.117.1's answer a sign-in error."""
    frames = _with_error(
        _recorded(EXPIRED), {k: v for k, v in _EXPIRED_0117.items() if k != "data"}
    )

    events, exc = await _turn(frames)

    assert exc is not None and not exc.sign_in_needed
    assert not exc.harness_failure_text
    assert _texts(events) == [_chunk_text(frames)]


@pytest.mark.asyncio
async def test_an_unloadable_credential_text_is_no_reply_and_the_give_up_quotes_it():
    frames = _recorded(UNLOADABLE)
    text = _chunk_text(frames)

    events, exc = await _turn(frames)

    assert _texts(events) == []
    assert exc is not None and exc.credential_reload
    assert exc.harness_failure_text == text
    # The reload path words its own rows; the error's message is the frame's.
    assert str(exc).startswith("Internal error: API Error: Could not load AWS credentials")
    from kiro_crew.llm_helpers import credential_give_up_detail

    assert credential_give_up_detail(exc) == text


@pytest.mark.asyncio
async def test_a_reply_streams_whole_and_in_order_when_the_turn_ends_cleanly():
    frames = [
        _chunk("Hel", "msg_1"),
        _chunk("lo.", "msg_1"),
        _chunk("Second message.", "msg_2"),
        {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}},
    ]

    events, exc = await _turn(frames)

    assert exc is None
    assert _texts(events) == ["Hel", "lo.", "Second message."]
    assert events[-1].kind == EVENT_COMPLETE


@pytest.mark.parametrize(
    ("text", "error"),
    [
        # Another error after a reply: the reply was the model's.
        ("Here is the plan.", {"code": -32603, "message": "Internal error: boom"}),
        # Claude Code's own sign-in prompt: the formatter's sign-in wording is the remedy.
        (
            "Not logged in · Please run /login",
            {"code": -32000, "message": "Authentication required"},
        ),
    ],
)
@pytest.mark.asyncio
async def test_the_text_before_any_other_error_is_delivered_before_it(text, error):
    frames = [_chunk(text, "msg_1"), {"jsonrpc": "2.0", "id": 3, "error": error}]

    events, exc = await _turn(frames)

    assert _texts(events) == [text]
    assert exc is not None and not getattr(exc, "harness_failure_text", "")
