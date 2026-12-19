"""A per-chat copy is served its own agent's declared env, from the owner's binding.

The front's session is a virtual connection on the daemon's real
``_handle_connection``: no peer process, so the agent comes only from what the
owning gateway bound to the grant's session token for the grant's runtime (the
``agent-binding`` frame), never from the HTTP request.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import sys
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import launch_approval
from kiro_crew.mcp_gateway.daemon import connection as connection_mod
from kiro_crew.mcp_gateway.daemon import session_describe
from kiro_crew.mcp_gateway.hashing import hash_effective_env
from kiro_crew.mcp_gateway.http_front import VirtualIdentity
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.rewriter_overlay import (
    env_sidecar_dir,
    env_sidecar_name,
    resolve_overlay_dir,
)
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import finished

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(sys.platform == "win32", reason="gatewayd is unix-only"),
]

#: The approval gate is stubbed below, on purpose and visibly.
ENFORCE_LAUNCH_APPROVAL = True

AGENT = "chat-agent"
SERVER = "puppeteer"
TOKEN = "p" * 64
(RUNTIME_PID,) = unallocatable_pids(1)
PAIRS = {"PUPPETEER_LAUNCH_OPTIONS": '{"args":["--no-sandbox"]}'}


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for table in (gw._CONN_INDEX, gw._STUB_PROBES, gw._TOKEN_BINDINGS, gw._AGENT_BINDINGS):
        table.clear()
    session_describe._LIVE_CONNS.clear()
    # The daemon's owner is another process: nothing here vouches as the owner.
    _floor_monkeypatch.setattr(gw, "_OWNER_PID", os.getpid() + 100000)
    _floor_monkeypatch.setattr(launch_approval, "launch_approved", lambda *_a, **_k: True)
    # A private backend with no binding waits one keepalive for a late one.
    _floor_monkeypatch.setattr(
        connection_mod, "QUEUED_KEEPALIVE_SECS", 0.3
    )  # flake-ok: bounds the fail-closed agent-binding wait in the test
    d = env_sidecar_dir(resolve_overlay_dir())
    d.mkdir(parents=True, exist_ok=True)
    (d / env_sidecar_name(AGENT, SERVER)).write_text(json.dumps(PAIRS), encoding="utf-8")
    yield
    for table in (gw._CONN_INDEX, gw._STUB_PROBES, gw._TOKEN_BINDINGS, gw._AGENT_BINDINGS):
        table.clear()
    session_describe._LIVE_CONNS.clear()


def _register(poolable: bool = False) -> dict[str, Any]:
    return {
        "type": "register",
        "stub_uuid": str(uuid.uuid4()),
        "server_name": SERVER,
        "agent_name": AGENT,
        "command_args_hash": "c" * 16,
        "effective_env_hash": hash_effective_env(PAIRS, identity_keys=()),
        "work_dir": "/tmp",
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": poolable,
        "ancestor_pids": [RUNTIME_PID],
    }


async def _open_virtual(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    per_chat: Any = None,
    poolable: bool = False,
) -> list[dict[str, Any]]:
    """Register one front session as the daemon does; what its acquire was asked."""
    acquired: list[dict[str, Any]] = []
    backend = MagicMock()
    backend.attach_stub = AsyncMock(side_effect=lambda *_a, **_k: asyncio.Queue())
    backend.detach_stub = AsyncMock(return_value=0)
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    backend.recycle_if_idle = AsyncMock()
    backend.quarantined = False
    backend._pending_requests = {}

    async def _acquire(pool, pool_key, resolver, **kw):
        acquired.append({"pool_key": pool_key, **kw})
        return backend, True

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    pool = MagicMock()
    pool.get = AsyncMock(return_value=None)
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.unreserve = MagicMock()
    caller = CallerContext(session_key="agent:chat-agent:dashboard:abc", from_gateway=True)
    identity = VirtualIdentity(caller, RUNTIME_PID, TOKEN, per_chat, "start-1")
    mine, theirs = socket.socketpair()
    d_reader, d_writer = await asyncio.open_connection(sock=theirs)
    reader, writer = await asyncio.open_connection(sock=mine)
    handler = asyncio.ensure_future(
        gw._handle_connection(
            d_reader,
            d_writer,
            pool,
            lambda pk: ("true", [], {}, pk.work_dir),
            tmp_path / "gw.sock",
            virtual=identity,
        )
    )
    try:
        writer.write((json.dumps(_register(poolable)) + "\n").encode())
        await writer.drain()
        registered = json.loads(await finished(reader.readline(), "registered"))
        assert registered["type"] == "registered", registered
        writer.write(b'{"type":"ensure_backend"}\n')
        await writer.drain()
        ready = json.loads(await finished(reader.readline(), "ready"))
        assert ready["type"] == "ready", ready
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        await asyncio.gather(handler, return_exceptions=True)
    return acquired


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a virtual front session is the fabric's
async def test_a_front_session_of_a_bound_agent_gets_its_declared_env(
    monkeypatch, tmp_path
) -> None:
    gw._bind_agents(TOKEN, frozenset({AGENT}), RUNTIME_PID, "start-1")
    (seen,) = await _open_virtual(monkeypatch, tmp_path)
    assert seen["declaring_agent"] == AGENT
    pool_key: PoolKey = seen["pool_key"]
    assert gw._declared_env_for_private_backend(pool_key, declaring_agent=AGENT) == PAIRS


@pytest.mark.asyncio
async def test_a_front_session_with_no_binding_gets_no_declared_env(monkeypatch, tmp_path) -> None:
    (seen,) = await _open_virtual(monkeypatch, tmp_path)
    assert seen["declaring_agent"] == ""


@pytest.mark.asyncio
async def test_a_binding_for_another_runtime_start_gives_no_declared_env(
    monkeypatch, tmp_path
) -> None:
    gw._bind_agents(TOKEN, frozenset({AGENT}), RUNTIME_PID, "start-other")
    (seen,) = await _open_virtual(monkeypatch, tmp_path)
    assert seen["declaring_agent"] == ""


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a virtual front session is the fabric's
async def test_a_per_chat_front_session_gets_its_own_backend_even_from_a_pooling_register(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.mcp_gateway import per_chat_copy

    launch = per_chat_copy.parse_launch(
        {
            "wrap": {"mode": "standard"},
            "background": False,
            "scoped": False,
            "wrapped": False,
            "rlimit": "session-host",
            "env": {"PATH": "/usr/bin"},
            "work_dir": "/work/chat",
            "scope_owner": "dashboard:chat-1",
        }
    )
    assert launch is not None
    (seen,) = await _open_virtual(monkeypatch, tmp_path, per_chat=launch, poolable=True)
    assert seen["exclusive_stub_uuid"]
    assert seen["per_chat"] is launch
