"""A front session opened ahead is named to its backend before it attaches.

The session sends its first frame about 0.5 s after it attaches. A server that asks for
its roots in between is answered by the gateway with the Runtime Fabric on
(``connection_fabric.name_caller``); off, the unnamed session makes the gateway refuse
the request and withdraw the server from sharing, as on main.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import _frames, _line, _make_backend
from test_mcp_folder_scope import FS_TOOLS, SHELL_TOOL, _caller, _folders, backend_pending
from test_mcp_gateway_exclusive_backend import (
    _FrameReader,
    _NullWriter,
    _RecordingPool,
    _register_frame,
)

from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import folder_scope
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards, socketsec
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.fixture(params=["on", "off"])
def fabric(request, monkeypatch) -> bool:
    if request.param == "on":
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    return request.param == "on"


@pytest.fixture
def daemon(monkeypatch, tmp_path) -> Any:
    """gatewayd's identity checks, folder table and ledger, its own and empty."""

    class _NullSEL:
        def log_api_access(self, **kwargs: Any) -> None:
            pass

    monkeypatch.setattr(caller_scope, "_SHARED_ROOTS", [True])
    monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(tmp_path / "h.json"))
    monkeypatch.setattr(socketsec, "PEER_IDENTITY_SUPPORTED", True)
    monkeypatch.setattr(socketsec, "check_peer_is_self", lambda _w: socketsec.PeerCredResult.MATCH)
    monkeypatch.setattr(socketsec, "socket_owner_only", lambda _path: True)
    monkeypatch.setattr(gw, "SecurityEventLog", _NullSEL)
    folder_scope.forget_session_folders()
    yield
    folder_scope.forget_session_folders()


class _AheadReader(_FrameReader):
    """A session opened ahead: its register, its ``ensure_backend``, then silence until told."""

    def __init__(self, frames: list[dict[str, Any]]) -> None:
        super().__init__(frames)
        self.silent = asyncio.Event()
        self.hang_up = asyncio.Event()

    async def readuntil(self, sep: bytes = b"\n") -> bytes:
        if not self._q:
            self.silent.set()
            await self.hang_up.wait()
        return await super().readuntil(sep)


def _hazards_of(backend: Any) -> tuple[str, ...]:
    key = backend.pool_key
    identity = hazards.launch_identity(
        key.command_args_hash, key.effective_env_hash, key.binary_version
    )
    return hazards.observed_codes(key.server_name, identity)


async def _roots_asked_while_a_session_is_ahead(
    monkeypatch, tmp_path: Path, tools: list[dict], *, session_key: str = "dashboard:chat-b"
) -> tuple[Any, dict]:
    """Chat a uses *backend*; a session for *session_key* attaches ahead; the server asks."""
    _folders(tmp_path)
    backend = _make_backend()
    await backend.attach_stub("stub-a")
    await caller_scope.note_caller(backend, "stub-a", _caller("dashboard:chat-a"))
    caller_scope.state(backend).harness_offers_roots = False
    caller_scope.note_tools_list(
        backend, backend_pending("tools/list"), {"result": {"tools": tools}}
    )

    async def acquire(*_a: Any, **_kw: Any) -> tuple[Any, bool]:
        return backend, False

    monkeypatch.setattr(gw, "_acquire_backend", acquire)
    register = {**_register_frame(poolable=True), "session_key": session_key}
    reader = _AheadReader([register, {"type": "ensure_backend"}])
    handler = asyncio.ensure_future(
        gw._handle_connection(
            reader,
            _NullWriter(),
            pool=_RecordingPool(),
            resolver=object(),
            socket_path=Path("/tmp/ahead.sock"),
            hot_keys=None,
            virtual=SimpleNamespace(
                pid=os.getpid(),
                pid_start_id=None,
                stub_session_token="",
                caller=_caller(session_key),
            ),
        )
    )
    try:
        await finished(reader.silent.wait(), "the ahead session is attached and silent")
        assert len(backend._stub_inboxes) == 2
        await backend._route_backend_line(_line({"id": "srv-roots", "method": "roots/list"}))

        def answer() -> Any:
            return next((f for f in _frames(backend) if f.get("id") == "srv-roots"), None)

        await async_wait_until(lambda: answer() is not None)
        return backend, answer()
    finally:
        reader.hang_up.set()
        await finished(handler, "the ahead session hung up")


@pytest.mark.asyncio
async def test_roots_asked_while_a_session_is_ahead_are_answered(
    daemon, monkeypatch, tmp_path, fabric
):
    backend, answer = await _roots_asked_while_a_session_is_ahead(monkeypatch, tmp_path, FS_TOOLS)
    if fabric:
        assert [r["uri"] for r in answer["result"]["roots"]] == [
            (tmp_path / name).as_uri() for name in ("projA", "projB")
        ]
        assert backend.unshareable_reason == ""
        assert _hazards_of(backend) == ()
    else:
        assert "2 stubs share this backend" in answer["error"]["message"]
        assert backend.unshareable_reason
        assert hazards.HAZARD_UNROUTABLE_SERVER_REQUEST in _hazards_of(backend)


@pytest.mark.asyncio
async def test_a_server_that_cannot_be_scoped_stays_shared_too(daemon, monkeypatch, tmp_path):
    """``server-everything`` asks, though its tools name no folder: it is told "not
    available" and no evidence is kept, as when every session had sent a frame."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    backend, answer = await _roots_asked_while_a_session_is_ahead(
        monkeypatch, tmp_path, [SHELL_TOOL]
    )
    assert answer["error"] == {
        "code": -32601,
        "message": "roots are not available for this server yet",
    }
    assert backend.unshareable_reason == ""
    assert _hazards_of(backend) == ()


@pytest.mark.asyncio
async def test_a_channel_chat_ahead_is_not_counted_as_local(daemon, monkeypatch, tmp_path):
    """Naming it early lets nothing more through: its roots stay per chat."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    backend, answer = await _roots_asked_while_a_session_is_ahead(
        monkeypatch, tmp_path, FS_TOOLS, session_key="telegram:42"
    )
    assert "2 stubs share this backend" in answer["error"]["message"]
    assert caller_scope.state(backend).retired_reason == ""
