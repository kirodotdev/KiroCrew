"""A hard stop aborts only its own session's tool calls on a shared KAS process.

The abort frame named a process, and gatewayd cancelled every
in-flight call of every connection under that pid. With chats sharing a process,
chat A's hard stop sent ``notifications/cancelled`` to chat B's running
``kirocrew-core`` or cron call. The frame now carries the session's stub token and
gatewayd cancels that session's connections only.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import abort as abort_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.providers.base import LLMProvider

PID = 424243
#: The scoped abort is the runtime fabric's; off, the frame is main's
#: (``test_runtime_fabric_abort_off.py``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _conn(stub: str, token: str) -> object:
    conn = gw._StubConn(stub, [PID], "pool", None, stub_session_token=token)
    gw._conn_index_add(conn)
    return conn


@pytest.mark.asyncio
async def test_a_session_s_abort_leaves_the_other_sessions_on_its_process_running():
    backend = MagicMock()
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=["call"])
    pool = MagicMock()
    pool.all_backends.return_value = [backend]
    conns = [_conn("stub-a", "tok-a"), _conn("stub-b", "tok-b"), _conn("stub-legacy", "")]
    try:
        frame = abort_mod.build_abort_frame([PID], "hard-stop", "tok-a")
        result = await gw._apply_abort(frame, pool)
        assert result["stubs"] == 1
        assert [c.args[0] for c in backend.cancel_in_flight_for_stub.await_args_list] == ["stub-a"]
    finally:
        for conn in conns:
            gw._conn_index_discard(conn)


@pytest.mark.asyncio
async def test_a_process_of_one_session_still_cancels_its_tokenless_stubs():
    backend = MagicMock()
    backend.cancel_in_flight_for_stub = AsyncMock(return_value=[])
    pool = MagicMock()
    pool.all_backends.return_value = [backend]
    conns = [_conn("stub-a", "tok-a"), _conn("stub-legacy", "")]
    try:
        await gw._apply_abort(abort_mod.build_abort_frame([PID], "hard-stop", "tok-a"), pool)
        stubs = {c.args[0] for c in backend.cancel_in_flight_for_stub.await_args_list}
        assert stubs == {"stub-a", "stub-legacy"}
    finally:
        for conn in conns:
            gw._conn_index_discard(conn)


def test_the_provider_s_abort_target_names_its_session_token():
    provider = SimpleNamespace(
        _client=SimpleNamespace(_pid=PID, _mcp_gateway_socket="/run/gw.sock"),
        _handle=SimpleNamespace(stub_session_token="tok-a"),
    )
    target = LLMProvider.runtime_abort_target(provider)  # type: ignore[arg-type]
    assert target is not None and target._stub_session_token == "tok-a"


def test_a_real_providers_abort_target_names_its_shared_sessions_token(tmp_path):
    """The real AcpProvider keeps its handle on its client, so the token is read there:
    a provider-level ``_handle`` is a shape the class does not have."""
    import asyncio

    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.providers.acp import AcpProvider

    runtime = AcpRuntime(
        work_dir=tmp_path, acp_backend=ACP_BACKEND_KAS, mcp_gateway_socket="/run/gw.sock"
    )
    runtime._pid = PID
    handle = AcpSessionHandle("sess-a", asyncio.Queue(), runtime)
    handle.stub_session_token = "tok-a"
    provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client = AcpSessionProvider(  # type: ignore[assignment]
        handle, runtime, shared_runtime=True, session_key="dashboard:chat-a"
    )
    assert not hasattr(provider, "_handle")
    target = provider.runtime_abort_target()
    assert target is not None and target._stub_session_token == "tok-a"


def test_a_per_session_clients_abort_target_names_its_token():
    from unittest.mock import patch

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.providers.acp import AcpProvider

    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    provider._client = SimpleNamespace(  # type: ignore[assignment]
        _pid=PID, _mcp_gateway_socket="/run/gw.sock", _stub_session_token="tok-c"
    )
    target = provider.runtime_abort_target()
    assert target is not None and target._stub_session_token == "tok-c"


def test_a_shared_session_with_no_token_sends_no_abort(tmp_path):
    """A session on a process several share that holds no stub token has no calls
    of its own on the gateway, and a frame with no token cancels every call of the
    pid, the other chats' too. So it sends none."""
    import asyncio

    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.providers.acp import AcpProvider

    runtime = AcpRuntime(
        work_dir=tmp_path, acp_backend=ACP_BACKEND_KAS, mcp_gateway_socket="/run/gw.sock"
    )
    runtime._pid = PID
    handle = AcpSessionHandle("sess-a", asyncio.Queue(), runtime)
    provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client = AcpSessionProvider(  # type: ignore[assignment]
        handle, runtime, shared_runtime=True, session_key="dashboard:chat-a"
    )
    assert provider.runtime_abort_target() is None
    provider._client._shared_runtime = False  # type: ignore[attr-defined]
    target = provider.runtime_abort_target()
    assert target is not None and target._stub_session_token == "", "its own process"
