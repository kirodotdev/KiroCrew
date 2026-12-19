"""A per-chat copy's call is audited as sent by its own session, forwarded as the copy's.

One copy carries the requests of every session of its chat on one virtual connection
(``http_per_chat``). The daemon's real ``_handle_connection`` forwards each request
as the copy's caller, unchanged, and hands the backend the session that sent it,
which the backend's audit rows name (``_PendingRequest.sent_by``). Nothing else about
the call follows the sender: not the stub's session, not the roots.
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
from mcp_gateway_backend_coverage_helpers import _frames, _make_backend

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import backend_mcp_apps, folder_scope
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import launch_approval
from kiro_crew.mcp_gateway.daemon import connection as connection_mod
from kiro_crew.mcp_gateway.daemon import session_describe
from kiro_crew.mcp_gateway.hashing import hash_effective_env
from kiro_crew.mcp_gateway.http_front import VirtualIdentity
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(sys.platform == "win32", reason="gatewayd is unix-only"),
]

#: The approval gate is stubbed below, on purpose and visibly.
ENFORCE_LAUNCH_APPROVAL = True

(RUNTIME_PID,) = unallocatable_pids(1)
STARTER = CallerContext(session_key="dashboard:chat-1", from_gateway=True)
SUB = CallerContext(session_key="subagent:chat-1-a", from_gateway=True)


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for table in (gw._CONN_INDEX, gw._STUB_PROBES, gw._TOKEN_BINDINGS, gw._AGENT_BINDINGS):
        table.clear()
    session_describe._LIVE_CONNS.clear()
    _floor_monkeypatch.setattr(gw, "_OWNER_PID", os.getpid() + 100000)
    _floor_monkeypatch.setattr(launch_approval, "launch_approved", lambda *_a, **_k: True)
    _floor_monkeypatch.setattr(caller_scope, "_SHARED_ROOTS", [True])
    # A private backend with no binding waits one keepalive for a late one.
    _floor_monkeypatch.setattr(
        connection_mod, "QUEUED_KEEPALIVE_SECS", 0.3
    )  # flake-ok: bounds the fail-closed agent-binding wait in the test
    yield
    for table in (gw._CONN_INDEX, gw._STUB_PROBES, gw._TOKEN_BINDINGS, gw._AGENT_BINDINGS):
        table.clear()
    session_describe._LIVE_CONNS.clear()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_daemon_forwards_as_the_copy_and_names_each_sender(monkeypatch, tmp_path):
    forwarded: list[tuple[Any, str]] = []
    backend = MagicMock()
    backend.attach_stub = AsyncMock(side_effect=lambda *_a, **_k: asyncio.Queue())
    backend.detach_stub = AsyncMock(return_value=0)
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    backend.recycle_if_idle = AsyncMock()
    backend.quarantined = False
    backend.is_alive = True
    backend.owner_port = None
    backend.control_plane = False
    backend._pending_requests = {}

    async def _forward(stub_uuid, msg, *, caller=None, sent_by="", **_kw):
        forwarded.append((caller.session_key if caller else None, sent_by))

    backend.forward_from_stub = _forward

    async def _acquire(pool, pool_key, resolver, **kw):
        return backend, True

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    monkeypatch.setattr(connection_mod, "_should_leave_unshareable", lambda *a: False)
    pool = MagicMock()
    pool.get = AsyncMock(return_value=None)
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.unreserve = MagicMock()
    senders = {"kirocrew-per-chat-1": SUB, "kirocrew-per-chat-2": STARTER}
    identity = VirtualIdentity(STARTER, RUNTIME_PID, "t" * 64, None, "s", senders)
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
    register = {
        "type": "register",
        "stub_uuid": str(uuid.uuid4()),
        "server_name": "git",
        "agent_name": "chat-agent",
        "command_args_hash": "c" * 16,
        "effective_env_hash": hash_effective_env({}, identity_keys=()),
        "work_dir": "/tmp",
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": False,
        "ancestor_pids": [RUNTIME_PID],
    }
    try:
        for frame in (register, {"type": "ensure_backend"}):
            writer.write((json.dumps(frame) + "\n").encode())
            await writer.drain()
            json.loads(await finished(reader.readline(), "an answer"))
        for fid in senders:
            call = {"jsonrpc": "2.0", "id": fid, "method": "tools/call", "params": {}}
            writer.write((json.dumps(call) + "\n").encode())
        await writer.drain()
        await async_wait_until(lambda: len(forwarded) == 2, describe=lambda: f"{forwarded}")
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        await asyncio.gather(handler, return_exceptions=True)
    assert forwarded == [
        (STARTER.session_key, SUB.session_key),
        (STARTER.session_key, STARTER.session_key),
    ], "forwarded as the copy's caller, each sender named"


@pytest.mark.asyncio
async def test_a_senders_call_moves_neither_the_stubs_session_nor_the_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The real backend, two calls on one copy stub: the stub keeps the copy's session,
    no roots/list_changed goes out, and the audit row names the sender."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    folder_scope.record_session_folder(STARTER.session_key, str(a), pid=os.getpid())
    folder_scope.record_session_folder(SUB.session_key, str(b), pid=os.getpid())
    backend = _make_backend()
    await backend.attach_stub("stub-copy")
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x"}}
    await backend.forward_from_stub("stub-copy", call, caller=STARTER)
    before = len(
        [f for f in _frames(backend) if f.get("method") == "notifications/roots/list_changed"]
    )
    call2 = dict(call, id=2)
    await backend.forward_from_stub("stub-copy", call2, caller=STARTER, sent_by=SUB.session_key)
    after = len(
        [f for f in _frames(backend) if f.get("method") == "notifications/roots/list_changed"]
    )
    assert caller_scope.state(backend).stub_sessions["stub-copy"] == STARTER.session_key
    assert after == before
    (pending,) = [p for p in backend._pending_requests.values() if p.sent_by]
    assert (pending.session_key, pending.sent_by) == (STARTER.session_key, SUB.session_key)
    rows: list[dict] = []
    log = MagicMock()
    log.log_api_access = lambda **kw: rows.append(kw)
    from kiro_crew.mcp_gateway import backend as backend_facade

    monkeypatch.setattr(backend_facade, "SecurityEventLog", lambda: log)
    hidden = MagicMock(declared=("t",), unreadable=())
    backend_mcp_apps._audit_visibility_withhold(backend, pending, hidden)
    assert rows[0]["caller"] == STARTER.session_key
    assert f"sent_by={SUB.session_key}" in rows[0]["resources"]


def _mock_backend(forward: Any) -> MagicMock:
    backend = MagicMock()
    backend.attach_stub = AsyncMock(side_effect=lambda *_a, **_k: asyncio.Queue())
    backend.detach_stub = AsyncMock(return_value=0)
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    backend.recycle_if_idle = AsyncMock()
    backend.quarantined = False
    backend.is_alive = True
    backend.owner_port = None
    backend.control_plane = False
    backend._pending_requests = {}
    backend.forward_from_stub = forward
    return backend


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_call_resent_to_the_replacement_backend_still_names_its_sender(
    monkeypatch, tmp_path
):
    """A call the dead backend never received goes to the replacement, and the
    audit there named only the copy's caller, not the session that sent it."""
    from kiro_crew.mcp_gateway.backend import BackendGone

    resent: list[str] = []

    async def _dies(stub_uuid, msg, **_kw):
        exc = BackendGone("died before the write")
        exc.never_sent = True  # type: ignore[attr-defined]
        raise exc

    async def _replacement_forward(stub_uuid, msg, *, sent_by="", **_kw):
        resent.append(sent_by)

    old, replacement = _mock_backend(_dies), _mock_backend(_replacement_forward)
    parked = asyncio.ensure_future(asyncio.Event().wait())

    async def _acquire(pool, pool_key, resolver, **kw):
        return old, True

    async def _respawn(*_a, **_k):
        return replacement, asyncio.Queue(), parked

    async def _now(old, stub_uuid, then, *_a, **_k):
        return await then()

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    monkeypatch.setattr(gw, "_respawn_backend_for_stub", _respawn)
    monkeypatch.setattr(connection_mod._scope_hooks, "retired", lambda b: False)
    monkeypatch.setattr(connection_mod._scope_hooks, "after_own_calls", _now)
    monkeypatch.setattr(connection_mod._scope_hooks, "take_resend", lambda *a, **k: [])
    monkeypatch.setattr(connection_mod, "_should_leave_unshareable", lambda *a: False)
    pool = MagicMock()
    pool.get = AsyncMock(return_value=None)
    pool.release_exclusive = AsyncMock(return_value=None)
    pool.unreserve = MagicMock()
    senders = {"kirocrew-per-chat-1": SUB}
    identity = VirtualIdentity(STARTER, RUNTIME_PID, "t" * 64, None, "s", senders)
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
    register = {
        "type": "register",
        "stub_uuid": str(uuid.uuid4()),
        "server_name": "git",
        "agent_name": "chat-agent",
        "command_args_hash": "c" * 16,
        "effective_env_hash": hash_effective_env({}, identity_keys=()),
        "work_dir": "/tmp",
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": False,
        "ancestor_pids": [RUNTIME_PID],
    }
    try:
        for frame in (register, {"type": "ensure_backend"}):
            writer.write((json.dumps(frame) + "\n").encode())
            await writer.drain()
            json.loads(await finished(reader.readline(), "an answer"))
        call = {"jsonrpc": "2.0", "id": "kirocrew-per-chat-1", "method": "tools/call"}
        writer.write((json.dumps(call) + "\n").encode())
        await writer.drain()
        await async_wait_until(lambda: len(resent) == 1, describe=lambda: f"{resent}")
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        await asyncio.gather(handler, return_exceptions=True)
        parked.cancel()
    assert resent == [SUB.session_key]
