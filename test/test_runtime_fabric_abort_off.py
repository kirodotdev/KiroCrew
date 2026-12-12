"""With the runtime fabric off, a hard stop's abort frame is main's, byte for byte.

The fabric scopes an abort to the stopping session's stub token
(``test_mcp_abort_session_scope.py``, run with the fabric on). Off, the provider names
no token and a shared session with none still sends one, so gatewayd cancels every
call under the pid, as on main. ``MAIN_FRAME`` is what main 3d92e74ebc5's
``send_abort`` writes for this pid and reason under the fixed key below.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.mcp_gateway import abort as abort_mod
from kiro_crew.mcp_gateway import control_proof

PID = 424243
SOCKET = "/run/gw.sock"
KEY = b"k" * 32
MAIN_FRAME = (
    b'{"type": "abort", "pids": [424243], "reason": "session hard-stop", '
    b'"control_proof": "053f7169ee5842c20589a4cc9b81a113c80c503e65688f71ffd67dc32419d7a4"}\n'
)


def _per_session_client(_tmp_path: Any) -> Any:
    """A session's own engine through the ACP client (Kiro CLI, Claude Code, Codex)."""
    from unittest.mock import patch

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.providers.acp import AcpProvider

    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    provider._client = SimpleNamespace(  # type: ignore[assignment]
        _pid=PID, _mcp_gateway_socket=SOCKET, _stub_session_token="tok-own"
    )
    return provider


def _runtime_session(tmp_path: Any, *, shared: bool, token: str) -> Any:
    """A session on a KAS runtime: alone on it, or one of several sharing it."""
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.providers.acp import AcpProvider

    runtime = AcpRuntime(work_dir=tmp_path, acp_backend=ACP_BACKEND_KAS, mcp_gateway_socket=SOCKET)
    runtime._pid = PID
    handle = AcpSessionHandle("sess", asyncio.Queue(), runtime)
    handle.stub_session_token = token
    provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client = AcpSessionProvider(  # type: ignore[assignment]
        handle, runtime, shared_runtime=shared, session_key="dashboard:chat"
    )
    return provider


LAYOUTS = {
    "own-engine": _per_session_client,
    "runtime-alone": lambda p: _runtime_session(p, shared=False, token="tok-alone"),
    "sub-agent-on-parent": lambda p: _runtime_session(p, shared=True, token="tok-child"),
    "two-chats-one-engine": lambda p: _runtime_session(p, shared=True, token="tok-chat-2"),
    "shared-no-token": lambda p: _runtime_session(p, shared=True, token=""),
}


async def _sent_bytes(monkeypatch: pytest.MonkeyPatch, provider: Any) -> list[bytes]:
    seen: list[bytes] = []

    class _Conn:
        def write(self, data: bytes) -> None:
            seen.append(data)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    class _Reader:
        async def readline(self) -> bytes:
            return b'{"type": "aborted", "cancelled": 0, "stubs": 0}\n'

    async def _connect(_path: str, **_kw: Any) -> tuple[_Reader, _Conn]:
        return _Reader(), _Conn()

    monkeypatch.setattr(abort_mod.transport, "connect", _connect)
    monkeypatch.setattr(control_proof, "_root_key", lambda: KEY)
    abort_mod.schedule_abort_for(provider.runtime_abort_target(), "session hard-stop")
    pending = list(abort_mod._PENDING)
    await asyncio.wait_for(asyncio.gather(*pending), timeout=30.0)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
async def test_off_every_layouts_abort_frame_is_mains_bytes(monkeypatch, tmp_path, layout):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    provider = LAYOUTS[layout](tmp_path)

    assert await _sent_bytes(monkeypatch, provider) == [MAIN_FRAME]
