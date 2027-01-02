"""Over the front, Kiro Crew's own servers hear how long an answer KAS passes on whole.

KAS cuts a tool result past its own limit, and a server of ours fits its answer to the
limit named in the call's ``_meta`` (``mcp_reply_limit``). A session's stub writes it
there. On the front there is no stub, so the front does.
"""

from __future__ import annotations

import json
import os
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import grant_frame, registers_name_only, release, start_front

from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext
from kiro_crew.mcp_gateway import http_front, http_rule
from kiro_crew.mcp_reply_limit import KAS_ANSWER_LIMIT, REPLY_LIMIT_META_KEY, limit_for

TOKEN = "b4" * 32


async def _echo_params(reader: Any, writer: Any, identity: Any) -> None:
    """gatewayd's side of one connection: each request is answered with its own params."""
    await reader.readline()
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": msg.get("params")}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False])
async def test_only_a_call_to_a_server_of_ours_names_the_limit(monkeypatch, own):
    registers_name_only(monkeypatch)
    port = await start_front(_echo_params)
    try:
        http_front.apply_grant(grant_frame(TOKEN, "stub-1", "c"), os.getpid(), os.getpid())
        (grant,) = http_front._GRANTS.values()
        grant.rule = http_rule.NOT_IN_FORCE
        grant.rule_known.set()
        if not own:
            grant.own = frozenset()
        url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with aiohttp.ClientSession(headers=headers) as http:

            async def ask(req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
                body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
                async with http.post(url, json=body) as resp:
                    http.headers.setdefault("Mcp-Session-Id", resp.headers["Mcp-Session-Id"])
                    return (await resp.json())["result"]

            await ask(1, "initialize", {})
            assert await ask(2, "tools/list", {}) == {}
            sent = {"name": "x", "arguments": {"a": 1}, "_meta": {"progressToken": 7}}
            got = await ask(3, "tools/call", sent)
    finally:
        await http_front.stop()
        release()
    if not own:
        assert got == sent
        return
    limit = got["_meta"].pop(REPLY_LIMIT_META_KEY)
    assert got == sent
    # What the server reads from it, beside the caller block gatewayd adds.
    block = {"schemaVersion": 1, "sessionKey": "c"}
    caller = CallerContext.from_meta({CALLER_META_KEY: block, REPLY_LIMIT_META_KEY: limit})
    assert limit_for(caller) == KAS_ANSWER_LIMIT
