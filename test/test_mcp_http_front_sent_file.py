"""Over the front, a call that sends a file hands the shared server a copy of it.

A shared ``kirocrew-core`` opens no path a call names: it takes the sealed copy the chat's
stub made (``mcp_sent_file``). A chat on the front has no stub, so the front makes it.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import grant_frame, registers_name_only, release, start_front

from kiro_crew import mcp_caller, mcp_sent_file
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_gateway import http_front, http_front_stream, http_rule, spill
from kiro_crew.testing.wait import default_timeout

TOKEN, NONCE = "c5" * 32, "7" * 32


class _Chat:
    """One chat's MCP session with ``kirocrew-core`` on the front."""

    def __init__(self, http: aiohttp.ClientSession, port: int) -> None:
        self._http = http
        self._url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"

    async def post(self, body: dict[str, Any]) -> Any:
        async with self._http.post(self._url, json={"jsonrpc": "2.0", **body}) as resp:
            if sid := resp.headers.get("Mcp-Session-Id"):
                self._http.headers["Mcp-Session-Id"] = sid
            return await resp.json() if resp.status == 200 else None

    async def call(self, req_id: int, tool: str, **args: Any) -> Any:
        params = {"name": tool, "arguments": args}
        return await self.post({"id": req_id, "method": "tools/call", "params": params})


@pytest.fixture(name="home")
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    return home


@pytest.fixture(name="calls")
def _calls(home: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The params of each tool call that reached the server."""
    registers_name_only(monkeypatch)
    return []


def _daemon(calls: list[dict[str, Any]]) -> Any:
    async def serve(reader: Any, writer: Any, identity: Any) -> None:
        await reader.readline()
        named = {"type": "registered", "sent_key": mcp_sent_file.key_for(NONCE)}
        writer.write(json.dumps(named).encode() + b"\n")
        await reader.readline()
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if msg.get("method") == "tools/call":
                calls.append(msg["params"])
            if "id" in msg:
                writer.write(json.dumps({"id": msg["id"], "result": {}}).encode() + b"\n")
                await writer.drain()

    return serve


async def _with_chat(calls: list[dict[str, Any]], run: Any) -> None:
    port = await start_front(_daemon(calls))
    try:
        http_front.apply_grant(grant_frame(TOKEN, "stub-1", "c"), os.getpid(), os.getpid())
        (grant,) = http_front._GRANTS.values()
        grant.rule = http_rule.NOT_IN_FORCE
        grant.rule_known.set()
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            chat = _Chat(http, port)
            await chat.post({"id": 1, "method": "initialize", "params": {}})
            await run(chat)
    finally:
        await http_front.stop()
        release()


def _server_reads(params: dict[str, Any], path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What ``file_send`` reads on the shared server for a call that came with *params*."""
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    mcp_caller.set_current_tenant_nonce(NONCE)
    mcp_caller.CURRENT_CALL_META.set(params.get("_meta"))
    try:
        return mcp_sent_file.read_chat_file(str(path))
    finally:
        mcp_caller.CURRENT_CALL_META.set(None)
        mcp_caller.set_current_tenant_nonce("")


@pytest.mark.asyncio
async def test_the_server_gets_the_file_the_chat_sends(home, calls, tmp_path, monkeypatch):
    mine, gone = tmp_path / "report.txt", tmp_path / "gone.txt"
    mine.write_bytes(b"the report")

    async def run(chat: _Chat) -> None:
        await chat.call(2, "file_send", path=str(mine))
        await chat.call(3, "file_send", path=str(gone))
        await chat.call(4, "wait", seconds=1)

    await _with_chat(calls, run)
    sent, missing, other = calls
    assert sent["arguments"] == {"path": str(mine)}
    assert _server_reads(sent, mine, monkeypatch) == b"the report"
    assert _server_reads(missing, gone, monkeypatch) is None
    assert mcp_sent_file.SENT_FILE_META_KEY not in other.get("_meta", {})
    assert list((home / "mcp_spill").iterdir()) == []


@pytest.mark.asyncio
async def test_a_send_cancelled_while_its_file_is_copied_never_runs(calls, tmp_path, monkeypatch):
    copying, copied = asyncio.Event(), asyncio.Event()

    async def held(server: str, key: str, msg: dict[str, Any]) -> None:
        if msg.get("method") == "tools/call":
            copying.set()
            await asyncio.wait_for(copied.wait(), default_timeout())

    monkeypatch.setattr(http_front_stream, "copy_for_call", held)

    async def run(chat: _Chat) -> None:
        send = asyncio.ensure_future(chat.call(2, "file_send", path=str(tmp_path / "a.txt")))
        await asyncio.wait_for(copying.wait(), default_timeout())
        await chat.post({"method": "notifications/cancelled", "params": {"requestId": 2}})
        copied.set()
        answer = await asyncio.wait_for(send, default_timeout())
        assert answer["error"]["message"] == "request cancelled"

    await _with_chat(calls, run)
    assert calls == []
