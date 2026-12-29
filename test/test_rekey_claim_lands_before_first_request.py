"""A warm-pool claim returns only once gatewayd has the claiming session's identity.

``rekey()`` hands a pooled runtime, and the stub token that survives with it, to
the claiming session. gatewayd stamps the caller on every frame of that token's
stubs from the newest claim it applied, and that stamp outranks every other
identity source (``mcp_core_parts.identity._resolve_session_key_strict``). So a
Kiro Crew write the claiming session makes before the rekey's claim lands is
recorded against the session the runtime served before.

These tests drive ``SessionManager.get_or_create`` over a pooled provider whose
client runs the real ``rekey`` of each client type, against a gatewayd stand-in
on a real socket. The identity it holds when ``get_or_create`` returns is the one
the session's first tool call would be stamped with.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from session_pool_helpers import _make_manager, _make_provider

from kiro_crew.acp import client_lifecycle, session_provider_claim
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import transport
from kiro_crew.testing.wait import async_wait_until, finished, until_parked

_PREVIOUS = "dashboard:chat-previous"
_CLAIMING = "dashboard:chat-claiming"
_TOKEN = "tok-row574"


class _Gatewayd:
    """Applies each claim frame when it reads it, then answers, as gatewayd does.

    ``answer`` False reads the frame and never answers: a claim that never lands.
    """

    def __init__(self, answer: bool = True) -> None:
        self.caller = _PREVIOUS
        self.answer = answer
        self.frames: list[dict[str, Any]] = []
        self._held: list[asyncio.StreamWriter] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        frame = json.loads(await reader.readline())
        self.frames.append(frame)
        if not self.answer:
            self._held.append(writer)
            return
        self.caller = frame["caller"]["session_key"]
        writer.write(json.dumps({"type": "claimed", "updated": 1}).encode() + b"\n")
        await writer.drain()
        writer.close()

    def close(self) -> None:
        for writer in self._held:
            writer.close()


def _acp_client(sock: Path, work_dir: Path) -> MagicMock:
    client = MagicMock()
    client._session_key = _PREVIOUS
    client._channel_id = None
    client._mcp_gateway_socket = str(sock)
    client._process.pid = os.getpid()
    client._stub_session_token = _TOKEN
    client._spawn_work_dir = str(work_dir)
    client._acp_backend = ""
    client._spawn_sandbox_tier = ""
    client.rekey = functools.partial(client_lifecycle.rekey, client)
    return client


def _shared_provider(sock: Path, work_dir: Path) -> MagicMock:
    provider = MagicMock()
    provider._session_key = _PREVIOUS
    provider._runtime._mcp_gateway_socket = str(sock)
    provider._runtime.pid = os.getpid()
    provider._runtime._mcp_switched_off = False
    provider._runtime._acp_backend = ""
    provider._runtime._spawn_sandbox_tier = ""
    provider._runtime._work_dir = str(work_dir)
    provider._handle.stub_session_token = _TOKEN
    provider._handle._bound_cwd = str(work_dir)
    provider.rekey = functools.partial(session_provider_claim.rekey, provider)
    return provider


_CLIENTS = {"acp-client": _acp_client, "shared-runtime": _shared_provider}


async def _claim_pooled(mgr: Any, client: MagicMock) -> Any:
    from kiro_crew.providers.acp import AcpProvider

    pooled = _make_provider()
    pooled.__class__ = AcpProvider
    client.set_model = AsyncMock()
    client.resumed = False
    client._session_id = "fake-sid"
    client.backend = ""
    pooled.client = client
    mgr._drain_and_claim = AsyncMock(return_value=pooled)
    mgr._schedule_replenish = MagicMock()
    provider, _is_new, _resumed = await mgr.get_or_create(_CLAIMING, agent="kirocrew")
    assert provider is pooled
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("make_client", list(_CLIENTS.values()), ids=list(_CLIENTS))
async def test_a_claim_delayed_behind_another_claim_lands_before_the_session_is_returned(
    make_client, short_sock_dir, tmp_path
) -> None:
    gatewayd = _Gatewayd()
    server = await transport.serve(short_sock_dir / "gw.sock", gatewayd.serve, limit=1 << 16)
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    client = make_client(short_sock_dir / "gw.sock", tmp_path)
    identity_at_return: list[str] = []

    async def first_request() -> None:
        await _claim_pooled(mgr, client)
        identity_at_return.append(gatewayd.caller)

    try:
        # Another claim's send holds the lock every claim shares, so the rekey's
        # claim is built and then waits for it.
        async with claim_mod._CLAIM_ORDER:
            request = asyncio.ensure_future(first_request())
            await until_parked(claim_mod._CLAIM_ORDER)
        await finished(request, "the warm-pool claim")
    finally:
        server.close()
        await server.wait_closed()

    assert identity_at_return == [_CLAIMING]
    assert [f["caller"]["session_key"] for f in gatewayd.frames] == [_CLAIMING]


@pytest.mark.asyncio
@pytest.mark.parametrize("make_client", list(_CLIENTS.values()), ids=list(_CLIENTS))
async def test_an_immediate_claim_is_applied_once_and_the_session_is_returned(
    make_client, short_sock_dir, tmp_path
) -> None:
    gatewayd = _Gatewayd()
    server = await transport.serve(short_sock_dir / "gw.sock", gatewayd.serve, limit=1 << 16)
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    try:
        await finished(
            _claim_pooled(mgr, make_client(short_sock_dir / "gw.sock", tmp_path)),
            "the warm-pool claim",
        )
    finally:
        server.close()
        await server.wait_closed()

    assert gatewayd.caller == _CLAIMING
    assert len(gatewayd.frames) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("make_client", list(_CLIENTS.values()), ids=list(_CLIENTS))
async def test_a_claim_that_never_lands_still_returns_the_session(
    make_client, short_sock_dir, tmp_path
) -> None:
    # The claim runs out its own production budget; the test waits on the claim
    # task ending, never on a clock of its own.
    gatewayd = _Gatewayd(answer=False)
    server = await transport.serve(short_sock_dir / "gw.sock", gatewayd.serve, limit=1 << 16)
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    claims_before = set(claim_mod._PENDING)
    try:
        await finished(
            _claim_pooled(mgr, make_client(short_sock_dir / "gw.sock", tmp_path)),
            "the warm-pool claim with a silent gatewayd",
        )
        assert len(gatewayd.frames) == 1
        # The unanswered claim still ends on its own budget, leaving no task behind.
        await async_wait_until(lambda: not claim_mod._PENDING - claims_before)
    finally:
        gatewayd.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_await_rekey_handoff_waits_for_every_pending_step_and_skips_the_rest() -> None:
    loop = asyncio.get_running_loop()
    claim_step: asyncio.Future[bool] = loop.create_future()
    publish_step: asyncio.Future[None] = loop.create_future()
    loop.call_soon(claim_step.set_result, True)
    loop.call_soon(publish_step.set_exception, OSError("read-only record dir"))

    await finished(
        claim_mod.await_rekey_handoff((claim_step, None, publish_step, MagicMock())),
        "the hand-off wait",
    )

    assert claim_step.done() and publish_step.done()
    await finished(claim_mod.await_rekey_handoff(None), "a hand-off wait with nothing pending")
