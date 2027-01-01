"""A shared server's client over HTTP is told that its tool list can change.

The daemon sends ``notifications/tools/list_changed`` itself when it replaces a backend
whose tools changed, and KAS (``@kiro/agent`` 0.66.117, ``_setupListChangedHandlers``)
acts on it only when the handshake said ``tools.listChanged``. What the front keeps of the
handshake stays the server's own answer: the next daemon compares it with a fresh one.
"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import (
    grant_frame,
    needs_listener_handoff,
    registers_name_only,
    release,
    rpc_answer,
    start_front,
)

from kiro_crew.mcp_gateway import http_front, http_front_carry
from kiro_crew.testing.wait import finished

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), needs_listener_handoff]

_TOKEN = "d" * 64
_SERVER = "kirocrew-core"
_OWN_ANSWER = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "core", "version": "1"},
}
_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}


async def _serve(reader: Any, writer: Any, identity: Any) -> None:
    """A backend that declares tools and never says their list can change."""
    await reader.readline()
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    with contextlib.suppress(ConnectionError):
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if "id" not in msg or "method" not in msg:
                continue
            result = _OWN_ANSWER if msg["method"] == "initialize" else {"tools": []}
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("plain_secs", [240.0, 0.0], ids=["json", "held"])
async def test_the_client_is_told_and_the_servers_own_answer_is_kept(monkeypatch, plain_secs):
    registers_name_only(monkeypatch)
    monkeypatch.setattr(http_front, "_CONNECT_AS_JSON_SECS", plain_secs)
    url = f"http://127.0.0.1:{await start_front(_serve)}/mcp/{_SERVER}"
    try:
        caller = {"session_key": "dashboard:chat-a", "session_type": "dashboard"}
        frame = grant_frame(_TOKEN, "stub-list", caller=caller, rule="not_in_force")
        http_front.apply_grant(frame, os.getpid(), os.getpid())
        body = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
        headers = {"Authorization": f"Bearer {_TOKEN}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(url, json=body, headers=headers) as resp:
                assert resp.status == 200
                answer = await finished(rpc_answer(resp), "the handshake's answer")
                session_id = resp.headers["Mcp-Session-Id"]
        told = {**_OWN_ANSWER, "capabilities": {"tools": {"listChanged": True}}}
        assert answer == {"jsonrpc": "2.0", "id": 0, "result": told}
        (grant,) = http_front._GRANTS.values()
        kept = http_front_carry._row(grant, session_id)
        assert kept.told == http_front_carry.digest(_OWN_ANSWER)
    finally:
        await http_front.stop()
        release()
