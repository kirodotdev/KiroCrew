"""Nothing the front holds is lost on an error path.

A cancelled call: the stdio side answers no cancelled call
(``mcp_shared_dispatch._settle_cancelled_pending``), so the front settles the call's
POST itself once the cancel is forwarded, and the stop drain's count goes down.

A GET stream whose client is gone: it can take a server request off the session's
queue and then fail to write it; the request is refused back to its server, never
dropped, so the tool waiting on it is not left to its own timeout.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import grant_frame, registers_name_only, release, start_front

from kiro_crew.mcp_gateway import (
    http_front,
    http_front_stream,
    http_per_chat,
    per_chat_record,
)
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "f" * 64
_NEVER = 1e9  # past any uptime: an idle stream's keepalive comes at its multiples
_ELICIT = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}}

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _Daemon:
    """The stub handler's answers; a ``hold`` call is never answered."""

    def __init__(self) -> None:
        self.held = asyncio.Event()
        self.elicit = asyncio.Event()
        self.got: list[dict[str, Any]] = []

    async def serve(self, reader, writer, identity) -> None:
        json.loads(await reader.readline())
        writer.write(b'{"type":"registered"}\n')
        json.loads(await reader.readline())
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()

        async def ask() -> None:
            await self.elicit.wait()
            writer.write(json.dumps(_ELICIT).encode() + b"\n")
            await writer.drain()

        asker = asyncio.ensure_future(ask())
        try:
            while line := await reader.readline():
                msg = json.loads(line)
                self.got.append(msg)
                if "id" not in msg or "method" not in msg:
                    continue
                if (msg.get("params") or {}).get("name") == "hold":
                    self.held.set()
                    continue
                reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()
        finally:
            asker.cancel()


@pytest_asyncio.fixture
async def daemon(monkeypatch):
    registers_name_only(monkeypatch)
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", _NEVER)  # flake-ok: never waited out
    monkeypatch.setattr(
        http_front_stream, "_IDLE_KEEPALIVE_SECS", _NEVER
    )  # flake-ok: never waited out
    d = _Daemon()
    port = await start_front(d.serve)
    frame = grant_frame(
        TOKEN,
        "stub-token-lost",
        caller={"session_key": "dashboard:chat-lost", "session_type": "dashboard"},
    )
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"
    d.url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"  # type: ignore[attr-defined]
    try:
        yield d
    finally:
        await http_front.stop()
        release()


async def _open(http: aiohttp.ClientSession, d: _Daemon) -> dict[str, str]:
    auth = {"Authorization": f"Bearer {TOKEN}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with http.post(d.url, json=init, headers=auth) as resp:  # type: ignore[attr-defined]
        return {**auth, "Mcp-Session-Id": resp.headers["Mcp-Session-Id"]}


async def _data_line(stream: Any) -> dict[str, Any]:
    while line := await stream.content.readline():
        if line.startswith(b"data: "):
            return json.loads(line[6:])
    raise AssertionError("the stream ended")


def _cancel(request_id: Any) -> dict[str, Any]:
    params = {"requestId": request_id, "reason": "the user stopped it"}
    return {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}


@pytest.mark.asyncio
async def test_a_forwarded_cancel_settles_the_cancelled_calls_post(daemon):
    async with aiohttp.ClientSession() as http:
        headers = await _open(http, daemon)
        session = next(iter(http_front._GRANTS.values())).sessions[headers["Mcp-Session-Id"]]
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "hold"}}

        async def held() -> Any:
            async with http.post(daemon.url, json=call, headers=headers) as resp:
                # Headers go out as a stream once the plain-JSON window has passed.
                if resp.headers["Content-Type"].startswith("text/event-stream"):
                    return await _data_line(resp)
                return await resp.json()

        post = asyncio.ensure_future(held())
        await finished(daemon.held.wait(), "the call reaching its server")
        assert http_front.calls_in_flight() == 1
        # A cancel naming no call in flight changes nothing.
        async with http.post(daemon.url, json=_cancel(99), headers=headers) as resp:
            assert resp.status == 202
        assert not post.done() and list(session.waiters) == [http_front.id_key(7)]
        async with http.post(daemon.url, json=_cancel(7), headers=headers) as resp:
            assert resp.status == 202
        reply = await finished(post, "the cancelled call's answer")
        assert reply["id"] == 7 and reply["error"]["message"] == "request cancelled"
        assert session.waiters == {} and http_front.calls_in_flight() == 0
        assert _cancel(7) in daemon.got  # the server was told


@pytest.mark.asyncio
async def test_a_server_request_a_dead_get_could_not_write_reaches_the_next_get(daemon):
    async with aiohttp.ClientSession() as http:
        headers = await _open(http, daemon)
    server = http_front._STATE["runner"].server
    await async_wait_until(lambda: not server.connections)
    async with aiohttp.ClientSession() as gone:
        resp = await gone.get(daemon.url, headers=headers)  # the old GET, now waiting
        assert resp.status == 200
        resp.close()
    # Its connection is gone; its handler, which aiohttp does not cancel, still waits.
    await async_wait_until(
        lambda: server.connections and all(h.transport is None for h in server.connections)
    )
    daemon.elicit.set()  # its handler, outliving its client, takes the request
    (grant,) = http_front._GRANTS.values()
    (session,) = grant.sessions.values()
    await async_wait_until(lambda: len(session.asked) == 1 and session.events.qsize() == 1)
    async with aiohttp.ClientSession() as back:
        async with back.get(daemon.url, headers=headers) as resp:
            line = await finished(_data_line(resp), "the question on the next stream")
    assert line["method"] == "elicitation/create" and line["id"].endswith('-"srv-1"')
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # nothing refused


# -- a per-chat session's cancel ----------------------------------------------
@pytest.mark.asyncio
async def test_a_per_chat_cancel_settles_the_call_through_the_copys_own_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    virtual = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "browser")  # type: ignore[arg-type]
    sent: list[dict[str, Any]] = []

    async def _write(frame: dict[str, Any], asker: Any = None) -> None:
        sent.append(frame)

    virtual._write = _write  # type: ignore[method-assign]
    copy = http_per_chat.copy_for("k-cancel", "browser", "rk", lambda: (virtual, None))
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    try:
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x"}}
        answer = asyncio.ensure_future(session.request(call))
        await async_wait_until(lambda: virtual.waiters)
        inner = sent[-1]["id"]
        assert inner != 7
        await session.send(_cancel(7))
        reply = await finished(answer, "the cancelled call's answer")
        assert reply["id"] == 7 and reply["error"]["message"] == "request cancelled"
        assert sent[-1]["params"]["requestId"] == inner and virtual.waiters == {}
        assert session.outstanding == {}
    finally:
        for each in list(http_per_chat._COPIES.values()):
            each.close()
