"""A text chunk of a non-kiro AcpClient turn reads no kiro-cli session file.

The kiro-cli session JSONL holds the tool results only kiro-cli writes there, and the client seeds
its read offset only for kiro-cli (``client_start``). The turn loop asks for new tool results before
it yields a text chunk; for any other harness that asked a worker thread to look for a file that is
never there, once per chunk. Counted: the thread hops a turn of text chunks makes.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

import kiro_crew.acp.client as acp_client
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import (
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_RESULT,
    AcpPromptStats,
    JsonRpcMessage,
)
from kiro_crew.testing import wait

CHUNKS = 40


def _chunk(text: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "sX",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": text},
            },
        },
    )


def _client(backend: str) -> AcpClient:
    client = AcpClient(acp_backend=backend)
    client._session_id = "sX"

    async def prompt_loop(req_id, timeout):
        for k in range(CHUNKS):
            yield "update", _chunk(f"chunk {k} ")
        yield "complete", JsonRpcMessage(id=1, result={"stopReason": "end_turn"})

    client._prompt_loop = prompt_loop
    client.last_prompt_stats = AcpPromptStats()
    client._tool_call_inputs = {}
    client._stale_eligible = False
    client._turn_done = asyncio.Event()
    client._last_stop_reason = ""
    return client


async def _turn(client: AcpClient):
    return [ev async for ev in client._dispatch_events(req_id=1, timeout=wait.default_timeout())]


def _count_hops(monkeypatch) -> list[str]:
    hops: list[str] = []
    real = asyncio.to_thread

    async def counting(func, /, *args, **kwargs):
        hops.append(getattr(func, "__name__", repr(func)))
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", counting)
    return hops


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["claude", "opencode", "copilot"])
async def test_a_non_kiro_turn_makes_no_session_file_thread_hop(backend, tmp_path, monkeypatch):
    monkeypatch.setattr(acp_client, "kiro_sessions_dir", lambda: tmp_path)
    client = _client(backend)
    hops = _count_hops(monkeypatch)

    events = await _turn(client)

    assert [e.kind for e in events].count(EVENT_TEXT_CHUNK) == CHUNKS
    assert "_read_new_tool_results_sync" not in hops


@pytest.mark.asyncio
async def test_a_kiro_turn_still_reads_the_session_file_before_each_chunk(tmp_path, monkeypatch):
    monkeypatch.setattr(acp_client, "kiro_sessions_dir", lambda: tmp_path)
    entry = {
        "kind": "ToolResults",
        "data": {
            "content": [
                {
                    "kind": "toolResult",
                    "data": {"toolUseId": "tu-1", "content": [{"kind": "text", "data": "out"}]},
                }
            ]
        },
    }
    (tmp_path / "sX.jsonl").write_text(json.dumps(entry) + "\n")
    client = _client("")
    client._jsonl_pos = 0
    hops = _count_hops(monkeypatch)

    events = await _turn(client)

    kinds = [e.kind for e in events]
    assert kinds.index(EVENT_TOOL_RESULT) < kinds.index(EVENT_TEXT_CHUNK)
    assert hops.count("_read_new_tool_results_sync") == CHUNKS + 1
