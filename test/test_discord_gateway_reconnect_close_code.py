"""A Discord gateway close that means "reconnect and resume" goes out as 4000, not 1000.

Discord ends the session when a client closes with 1000 or 1001, so the RESUME
that follows is refused and every event sent in the gap is lost. The spec
(``messaging.md`` § Discord channel) says every reconnect-meaning close (op 7,
op 9, a missed or failed heartbeat) sends ``4000``. These tests run the real
``DiscordClient`` Gateway loop against a local aiohttp WebSocket server and
count the close codes that server receives. No timing is asserted: each test
waits on the server seeing a close frame, and every wait and teardown step is
bounded so the whole test stays inside half its timeout.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import WSMsgType, web

from kiro_crew.discord import client_gateway
from kiro_crew.discord.client import DiscordClient
from kiro_crew.testing.wait import default_timeout


class _FakeGateway:
    """A local Gateway: HELLO, then whatever ``behaviour`` does; records close codes."""

    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour
        self.close_codes: list[int] = []
        self.client_ops: list[int] = []
        self.closed = asyncio.Event()

    async def handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(autoclose=False)
        await ws.prepare(request)
        # The client clamps the interval to at least 1 s.
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": 1000}})
        while True:
            msg = await ws.receive()
            if msg.type == WSMsgType.TEXT:
                frame = json.loads(msg.data)
                op = frame.get("op")
                self.client_ops.append(op)
                if op == 2:  # IDENTIFY
                    await ws.send_json(
                        {
                            "op": 0,
                            "s": 1,
                            "t": "READY",
                            "d": {"session_id": "sid", "user": {"id": "1"}},
                        }
                    )
                    if self.behaviour == "reconnect_op":
                        await ws.send_json({"op": 7, "d": None})
                elif op == 1 and self.behaviour != "no_ack":
                    await ws.send_json({"op": 11})
                # behaviour "no_ack": heartbeats are never acknowledged.
                continue
            if msg.type == WSMsgType.CLOSE:
                self.close_codes.append(int(msg.data))
                await ws.close(code=int(msg.data))
            self.closed.set()
            return ws


async def _serve(monkeypatch: pytest.MonkeyPatch, gateway: _FakeGateway) -> web.AppRunner:
    """Serve ``gateway`` on a loopback port and point the client's Gateway URL at it."""
    app = web.Application()
    app.router.add_get("/", gateway.handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    monkeypatch.setattr(client_gateway, "_GATEWAY_URL", f"ws://127.0.0.1:{port}/")
    return runner


def _deadline() -> float:
    """The loop time by which a test's own steps must be done: a quarter of its timeout."""
    return asyncio.get_running_loop().time() + default_timeout() / 2


async def _within(awaitable, deadline: float):
    """Await ``awaitable``, failing with ``TimeoutError`` once ``deadline`` has passed."""
    remaining = deadline - asyncio.get_running_loop().time()
    return await asyncio.wait_for(awaitable, max(remaining, 0.0))


async def _teardown(client: DiscordClient, runner: web.AppRunner) -> None:
    """Close the client, then the server even when the client's close hangs; each bounded."""
    share = default_timeout() / 4
    try:
        await asyncio.wait_for(client.close(), share)
    finally:
        await asyncio.wait_for(runner.cleanup(), share)


async def _run(monkeypatch: pytest.MonkeyPatch, behaviour: str) -> _FakeGateway:
    gateway = _FakeGateway(behaviour)
    runner = await _serve(monkeypatch, gateway)
    client = DiscordClient(token="t", proxy="")
    deadline = _deadline()
    await client.start()
    try:
        if behaviour in ("shutdown", "reconnect_call"):
            await _within(client.ready.wait(), deadline)
        if behaviour == "shutdown":
            await _within(client.close(), deadline)
        elif behaviour == "reconnect_call":
            await _within(client.reconnect(), deadline)
        await _within(gateway.closed.wait(), deadline)
    finally:
        await _teardown(client, runner)
    return gateway


@pytest.mark.asyncio
async def test_a_missed_heartbeat_ack_closes_with_the_resume_code(monkeypatch) -> None:
    gateway = await _run(monkeypatch, "no_ack")

    assert gateway.client_ops[:2] == [2, 1]  # identified, then heartbeated
    # The first connection's close: a slow host may reconnect before teardown.
    assert gateway.close_codes[:1] == [4000], (
        f"close codes the gateway received for a missed heartbeat ACK: {gateway.close_codes}; "
        "Discord ends the session on 1000, so the RESUME after it fails"
    )


@pytest.mark.asyncio
async def test_an_op7_reconnect_closes_with_the_resume_code(monkeypatch) -> None:
    """Sibling: the close the read loop makes itself already sends 4000."""
    gateway = await _run(monkeypatch, "reconnect_op")

    assert gateway.close_codes[:1] == [4000]


@pytest.mark.asyncio
async def test_a_deliberate_shutdown_still_ends_the_session(monkeypatch) -> None:
    """``DiscordClient.close()`` keeps the 1000 that ends the session on purpose."""
    gateway = await _run(monkeypatch, "shutdown")

    assert gateway.close_codes == [1000]


@pytest.mark.asyncio
async def test_a_deliberate_reconnect_still_ends_the_session(monkeypatch) -> None:
    """``DiscordClient.reconnect()`` identifies afresh, so its close keeps 1000."""
    gateway = await _run(monkeypatch, "reconnect_call")

    # The first close is the old connection's; the fresh one closes at teardown.
    assert gateway.close_codes[:1] == [1000]
