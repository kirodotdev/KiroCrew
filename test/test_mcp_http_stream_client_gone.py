"""A client that leaves its event stream is no error of the MCP front.

A closed chat ends its streams by closing their sockets, and the front finds out at its
next write. Raised out of the handler, that write's error reaches gatewayd's log as
"Error handling request" with a traceback, once for each stream of each closed chat.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import grant_frame, registers_name_only, release, start_front
from test_mcp_http_get_replaced import (  # noqa: F401 -- daemon is a fixture
    _ELICIT,
    _NOTE,
    TOKEN,
    _events,
    _gone_get,
    _open,
    daemon,
)

from kiro_crew.mcp_gateway import http_front, http_front_stream
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def _server_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith("aiohttp")]


async def _no_connection_left() -> None:
    server = http_front._STATE["runner"].server
    await async_wait_until(lambda: not server.connections)


@pytest.mark.asyncio
async def test_an_event_for_a_client_that_left_waits_for_the_next_stream(
    daemon, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    headers = await _open(daemon)
    await _no_connection_left()
    with caplog.at_level(logging.ERROR):
        await _gone_get(daemon, headers)
        daemon.send.set()  # the write of the first event finds the client gone
        await _no_connection_left()
        async with aiohttp.ClientSession() as http:
            async with http.get(daemon.url, headers=headers) as resp:
                got = await finished(_events(resp, 2), "both events on the next stream")
    assert got == [dict(_ELICIT, id=got[0]["id"]), _NOTE]
    assert _server_errors(caplog) == []


@pytest.mark.asyncio
async def test_a_keepalive_to_a_client_that_left_ends_the_stream(
    daemon, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    headers = await _open(daemon)
    await _no_connection_left()
    monkeypatch.setattr(
        http_front_stream, "_IDLE_KEEPALIVE_SECS", 0.01
    )  # flake-ok: writes until it ends
    with caplog.at_level(logging.ERROR):
        async with aiohttp.ClientSession() as http:
            resp = await http.get(daemon.url, headers=headers)
            assert await finished(resp.content.readline(), "a keepalive") == b": keepalive\n"
            resp.close()
        await _no_connection_left()
    assert _server_errors(caplog) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed", [None, "call:7"], ids=["a session's stream", "a cut call's"])
async def test_a_client_that_left_before_its_stream_began_is_no_error(
    daemon,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    resumed: str | None,
) -> None:
    headers = await _open(daemon)

    async def gone(self: Any, request: Any) -> None:
        raise ConnectionResetError("the client went away")

    monkeypatch.setattr(aiohttp.web.StreamResponse, "prepare", gone)
    extra = {"Last-Event-ID": resumed} if resumed else {}
    with caplog.at_level(logging.ERROR):
        async with aiohttp.ClientSession() as http:
            with pytest.raises(aiohttp.ClientError):
                await http.get(daemon.url, headers={**headers, **extra})
        await _no_connection_left()
    assert _server_errors(caplog) == []


@pytest.mark.asyncio
async def test_a_client_that_left_a_held_call_is_no_error_and_the_call_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registers_name_only(monkeypatch)
    monkeypatch.setattr(http_front, "_CALL_AS_JSON_SECS", 0.0)
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", 0.01)  # flake-ok: writes until it ends
    got: list[dict[str, Any]] = []

    async def serve(reader: Any, writer: Any, identity: Any) -> None:
        for answer in (b'{"type":"registered"}\n', b'{"type":"ready"}\n'):
            await reader.readline()
            writer.write(answer)
        while line := await reader.readline():
            msg = json.loads(line)
            got.append(msg)
            if msg.get("method") == "initialize":
                reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
                writer.write(json.dumps(reply).encode() + b"\n")

    port = await start_front(serve)
    caller = {"session_key": "dashboard:chat-gone", "session_type": "dashboard"}
    frame = grant_frame(TOKEN, "stub-token-gone", caller=caller)
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"
    url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "wait"}}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    try:
        with caplog.at_level(logging.ERROR):
            async with aiohttp.ClientSession() as http:
                async with http.post(url, json=init, headers=headers) as resp:
                    headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
                held = await http.post(url, json=call, headers=headers)
                opening = await finished(held.content.readline(), "the held call's first line")
                assert opening == b"id: call:7\n"
                held.close()
            await _no_connection_left()
        assert _server_errors(caplog) == []
        methods = [m.get("method") for m in got]
        assert "tools/call" in methods and "notifications/cancelled" not in methods
    finally:
        await http_front.stop()
        release()


@pytest.mark.asyncio
async def test_a_cancelled_write_stays_a_cancel() -> None:
    """Only the client's leaving is the end of a stream; the server's stop goes on up."""

    async def step() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await http_front_stream._sent(step())
