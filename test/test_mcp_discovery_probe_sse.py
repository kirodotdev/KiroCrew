"""MCP discovery: a remote server on the older HTTP+SSE transport.

kiro-cli falls back to that transport, so such a server works in a chat. Its row used
to read "Can't connect", because the probe only knew the POST the server refuses.
"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import pytest
from aiohttp import web
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)

from kiro_crew import mcp_discovery_sse as sse

# Bound at import, before the autouse fixture swaps the module attribute out.
from kiro_crew.link_unfurl import pinned_connector as _real_pinned_connector
from kiro_crew.mcp_discovery import McpServerInfo, _probe_cache, _probe_remote


class _SseServer:
    """An older-transport server: GET ``/sse`` streams, POST ``/messages`` takes requests."""

    def __init__(self) -> None:
        self.endpoint = "/messages?session=1"
        self.key = ""
        self.stream_status = 200
        self.replies: dict[str, dict] = {
            "initialize": {"result": {"protocolVersion": "2024-11-05", "capabilities": {}}},
            "tools/list": {"result": {"tools": [{"name": "notes"}, {"name": "search"}]}},
        }
        self.only_version = ""
        self.versions: list[str] = []
        self.sent: list[str] = []
        self.keys: list[str] = []
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def stream(self, request: web.Request) -> web.StreamResponse:
        if self.key and request.headers.get("X-Key") != self.key:
            return web.Response(
                status=401, headers={"WWW-Authenticate": 'Bearer scope="notes:read"'}
            )
        if self.stream_status != 200:
            return web.Response(status=self.stream_status)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        if self.endpoint:
            await resp.write(f"event: endpoint\r\ndata: {self.endpoint}\r\n\r\n".encode())
        while (line := await self._queue.get()) is not None:
            await resp.write(line.encode())
        return resp

    async def message(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.sent.append(body["method"])
        if body["method"] == "initialize":
            self.versions.append(body["params"]["protocolVersion"])
            if self.only_version and self.versions[-1] != self.only_version:
                data = {"supported": [self.only_version], "requested": self.versions[-1]}
                await self._reply(body, {"error": {"code": -32602, "message": "x", "data": data}})
                return web.Response(status=202)
        self.keys.append(request.headers.get("X-Key", ""))
        reply = self.replies.get(body["method"])
        if "id" in body and reply is not None:
            # A keep-alive comment and a server message of its own come first.
            await self._queue.put(": ping\n\n")
            await self._queue.put('event: message\ndata: {"method": "notifications/x"}\n\n')
            await self._reply(body, reply)
        if body["method"] == "tools/list" and reply is None:
            await self._queue.put(None)
        return web.Response(status=202)

    async def _reply(self, body: dict, reply: dict) -> None:
        text = json.dumps({"jsonrpc": "2.0", "id": body["id"], **reply})
        await self._queue.put(f"event: message\ndata: {text}\n\n")

    def close(self) -> None:
        self._queue.put_nowait(None)


@pytest.fixture(autouse=True)
def _real_connector(_floor_monkeypatch, _stub_remote_probe_ssrf_vet):  # noqa: F811
    """The pinned connector itself, which allows one connection."""
    from kiro_crew import link_unfurl as lu

    _floor_monkeypatch.setattr(lu, "pinned_connector", _real_pinned_connector)
    _probe_cache.clear()
    yield
    _probe_cache.clear()


async def _probe(server: _SseServer, **kwargs) -> McpServerInfo:
    """The row a probe of *server*, really listening on 127.0.0.1, leaves."""
    app = web.Application()
    app.router.add_get("/sse", server.stream)
    app.router.add_post("/messages", server.message)
    runner = web.AppRunner(app, shutdown_timeout=0)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/sse"
        return await _probe_remote(McpServerInfo(name="old", url=url, **kwargs))
    finally:
        server.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_a_server_that_only_streams_reads_as_connected() -> None:
    lab = _SseServer()
    row = await _probe(lab, headers={"X-Key": "k1"})
    assert (row.status, row.error, row.tools) == ("ok", "", ["notes", "search"])
    assert lab.sent == ["initialize", "notifications/initialized", "tools/list"]
    # The credential goes along on each message, as it does over the other transport.
    assert lab.keys == ["k1", "k1", "k1"]


@pytest.mark.asyncio
async def test_a_server_that_speaks_only_an_older_version_is_asked_again_in_it() -> None:
    lab = _SseServer()
    lab.only_version = "2024-11-05"
    row = await _probe(lab)
    assert (row.status, row.tools) == ("ok", ["notes", "search"])
    assert len(lab.versions) == 2 and lab.versions[1] == "2024-11-05"


@pytest.mark.asyncio
async def test_a_sign_in_asked_for_at_the_stream_reads_as_sign_in_needed() -> None:
    lab = _SseServer()
    lab.key = "secret"
    row = await _probe(lab)
    assert (row.status, row.auth_challenge) == ("needs_auth", True)
    assert lab.sent == []


@pytest.mark.asyncio
async def test_a_message_address_on_another_host_is_never_contacted() -> None:
    lab = _SseServer()
    lab.endpoint = "https://elsewhere.example/messages"
    row = await _probe(lab, headers={"X-Key": "k1"})
    assert row.status == "error"
    assert "another host" in row.error
    assert lab.sent == []


@pytest.mark.asyncio
async def test_the_servers_own_error_is_the_rows() -> None:
    lab = _SseServer()
    lab.replies["tools/list"] = {"error": {"code": -32000, "message": "no licence"}}
    row = await _probe(lab)
    assert (row.status, row.error, row.probe_mode) == (
        "error",
        "tools/list: no licence",
        "refused",
    )


@pytest.mark.asyncio
async def test_a_stream_that_ends_first_says_so() -> None:
    lab = _SseServer()
    del lab.replies["tools/list"]
    row = await _probe(lab)
    assert (row.status, row.error) == (
        "error",
        "the server closed its stream before it answered",
    )


@pytest.mark.parametrize("how", ["no-endpoint", "no-stream"])
@pytest.mark.asyncio
async def test_a_refusal_that_is_not_the_older_transport_keeps_its_status(monkeypatch, how) -> None:
    lab = _SseServer()
    if how == "no-endpoint":
        monkeypatch.setattr(sse, "ENDPOINT_WAIT_SECS", 0)
        lab.endpoint = ""
    else:
        lab.stream_status = 404
    row = await _probe(lab)
    assert (row.status, row.error) == ("error", "HTTP 405")


@pytest.mark.asyncio
async def test_a_stream_that_never_stops_is_cut_off(monkeypatch) -> None:
    lab = _SseServer()
    monkeypatch.setattr(sse, "MAX_STREAM_CHARS", 200)
    lab.replies["initialize"] = {"result": {"padding": "x" * 400}}
    row = await _probe(lab)
    assert (row.status, row.error) == ("error", "the server's stream is too large")


@pytest.mark.parametrize(
    ("endpoint", "same"),
    [
        ("/messages", True),
        ("messages?s=1", True),
        ("https://mcp.example.com:443/m", True),
        ("http://mcp.example.com/m", False),
        ("https://mcp.example.com:8443/m", False),
        ("//elsewhere.example/m", False),
        ("https://mcp.example.com:port/m", False),
        ("javascript:alert(1)", False),
    ],
)
def test_the_message_address_stays_on_the_configured_origin(endpoint, same) -> None:
    url = "https://mcp.example.com/sse"
    if same:
        found = urlsplit(sse.message_url(url, endpoint))
        assert (found.scheme, found.hostname) == ("https", "mcp.example.com")
    else:
        with pytest.raises(sse.SseStreamError):
            sse.message_url(url, endpoint)
