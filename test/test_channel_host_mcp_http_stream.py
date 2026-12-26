"""``McpHttpClient.stream``: a stalled ``events/stream`` counts as dead.

Two stand-in servers on loopback, each answering the stream's POST its own way: one
accepts the connection and never sends headers, one sends SSE comments only, which
make no message. Either way the stream raises within its idle bound, so the shim
reconnects instead of waiting on it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import aiohttp
import pytest

from kiro_crew.channel_host.mcp_http import ChannelServerUnreachable, McpHttpClient
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

Answer = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


async def _never_answers(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readuntil(b"\r\n\r\n")
    await asyncio.Event().wait()


async def _comments_only(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
    await writer.drain()
    while True:
        writer.write(b": keepalive\n\n")
        await writer.drain()
        await asyncio.sleep(0.05)  # flake-ok: the stand-in's own send pace, not a barrier


async def _client(answer: Answer) -> AsyncIterator[McpHttpClient]:
    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = McpHttpClient(f"http://127.0.0.1:{port}/mcp", "k")
    client._session = aiohttp.ClientSession()  # the handshake is not under test
    try:
        yield client
    finally:
        await client._session.close()
        server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [_never_answers, _comments_only])
async def test_a_stalled_stream_raises_within_its_idle_bound(answer: Answer) -> None:
    gen = _client(answer)
    client = await gen.__anext__()
    try:

        async def read() -> None:
            idle = 0.3
            async with client.stream("events/stream", {"name": "x"}, lambda: idle) as frames:
                async for _ in frames:
                    pass

        with pytest.raises(ChannelServerUnreachable):
            await asyncio.wait_for(read(), FALLBACK_TIMEOUT_SECS)
    finally:
        await gen.aclose()
