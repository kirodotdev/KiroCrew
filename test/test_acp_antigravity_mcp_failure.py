"""Google Antigravity's turn that ends because one MCP server did not load.

The two frames are Antigravity's own, read off 1.4.4 and 1.5.2 (macOS arm64) with one
remote server that answers 401: one ``agent_message_chunk`` and then the prompt's
``end_turn``. They run through a real ``AcpClient`` prompt loop.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_CODEX
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_REQ = 4
_SESSION = "antigravity-session-1"
_SAID = (
    "The MCP server 'figma' failed to initialize: calling \"initialize\": sending "
    '"initialize": Unauthorized. Fix the MCP server, or remove it from your configuration '
    "and start a new session, to continue."
)


def _chunk(text: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": _SESSION,
            "update": {
                "content": {"text": text, "type": "text"},
                "sessionUpdate": "agent_message_chunk",
            },
        },
    }


_END_TURN = {"jsonrpc": "2.0", "id": _REQ, "result": {"stopReason": "end_turn"}}


def _client(tmp_path, backend: str, *frames: dict) -> AcpClient:
    client = AcpClient(acp_backend=backend, work_dir=tmp_path)
    reader = asyncio.StreamReader()
    for frame in frames:
        reader.feed_data(json.dumps(frame).encode() + b"\n")
    proc = MagicMock()
    proc.stdout = reader
    proc.returncode = None
    client._process = proc
    return client


async def _read(client: AcpClient) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    async with aclosing(client._prompt_loop(_REQ, timeout=FALLBACK_TIMEOUT_SECS)) as loop:
        async for action, msg in loop:
            seen.append((action, msg.params or msg.result or {}))
            if action == "complete":
                break
    return seen


@pytest.mark.asyncio
async def test_a_server_that_did_not_load_fails_the_turn_by_name(tmp_path):
    client = _client(tmp_path, ACP_BACKEND_ANTIGRAVITY, _chunk(_SAID), _END_TURN)
    with pytest.raises(AcpError) as raised:
        await _read(client)
    assert str(raised.value) == (
        "Google Antigravity ended the turn because the MCP server figma did not start "
        '(calling "initialize": sending "initialize": Unauthorized). Fix it or turn it off '
        "on the MCP Servers page, then start a new chat."
    )
    assert raised.value.transient is False


@pytest.mark.asyncio
async def test_the_failed_turn_leaves_the_prompt_answered(tmp_path):
    client = _client(tmp_path, ACP_BACKEND_ANTIGRAVITY, _chunk(_SAID), _END_TURN)
    client.prompt_unanswered = True
    with pytest.raises(AcpError):
        await _read(client)
    assert client.prompt_unanswered is False


@pytest.mark.asyncio
async def test_a_long_log_of_repeated_headings_is_a_reply(tmp_path):
    log = "The MCP server 'a' failed to initialize: x' failed to initialize: " * 20_000
    client = _client(tmp_path, ACP_BACKEND_ANTIGRAVITY, _chunk(log), _END_TURN)
    assert [a for a, _p in await _read(client)][-1] == "complete"


@pytest.mark.asyncio
async def test_the_sentence_with_more_of_the_turn_after_it_is_a_reply(tmp_path):
    """Model text that quotes the sentence goes on; so does the frame read ahead."""
    client = _client(
        tmp_path, ACP_BACKEND_ANTIGRAVITY, _chunk(_SAID), _chunk(" That was the log."), _END_TURN
    )
    texts = [p["update"]["content"]["text"] for _a, p in await _read(client) if "update" in p]
    assert texts == [_SAID, " That was the log."]


@pytest.mark.asyncio
async def test_another_harness_keeps_the_sentence_as_a_reply(tmp_path):
    client = _client(tmp_path, ACP_BACKEND_CODEX, _chunk(_SAID), _END_TURN)
    assert [a for a, _p in await _read(client)][-1] == "complete"
