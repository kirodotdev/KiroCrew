"""A per-session client binds its stub token before the request that starts its stubs.

A harness starts a session's broker stubs, and lists their tools, while it serves
``session/new`` or the restore request. A pooled backend can name the session, and so
apply its ``managedToolPolicy`` to that list, only once the token's signed mapping is
published and gatewayd holds the claim.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp import client_mcp_array
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

KEY = "dashboard:chat-1"


class _Stop(Exception):
    """Ends the handshake at the request under test."""


@pytest.mark.parametrize(
    "backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE, ACP_BACKEND_GOOSE, ACP_BACKEND_PI]
)
@pytest.mark.parametrize("restore", [False, True], ids=["new", "restore"])
@pytest.mark.asyncio
async def test_the_claim_lands_before_the_request_that_starts_the_stubs(
    tmp_path, monkeypatch, backend, restore
):
    events: list[tuple] = []
    client = AcpClient(work_dir=tmp_path, acp_backend=backend)
    proc = MagicMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    client._process = proc
    client._mcp_gateway_socket = str(tmp_path / "gw.sock")
    client._session_key = KEY
    client._channel_id = None
    if restore:
        client._resume_session_id = "prior-session"

    async def _send_claim(*args):
        events.append(("claim", *args))
        return True

    monkeypatch.setattr(client_mcp_array, "send_claim", _send_claim)
    monkeypatch.setattr(
        client_mcp_array,
        "publish_session_token",
        lambda token, key: events.append(("mapping", token, key)),
    )

    async def _send(method, _params):
        events.append(("request", method))
        if method != "initialize":
            raise _Stop
        return 1

    async def _wait(_rid, timeout=50.0, *, method="", expected_mcp=None):
        return {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}

    client._send_request = AsyncMock(side_effect=_send)
    client._wait_for_response = AsyncMock(side_effect=_wait)

    with pytest.raises(_Stop):
        await client._initialize_session()

    start = next(i for i, e in enumerate(events) if e[0] == "request" and e[1] != "initialize")
    assert (events[start][1] == "session/new") is not restore
    token = client._stub_session_token
    assert events[start - 2 : start] == [
        ("mapping", token, KEY),
        ("claim", str(tmp_path / "gw.sock"), UNALLOCATABLE_PID, KEY, None, token),
    ]
