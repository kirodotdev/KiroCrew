"""An MCP server name and a capability package name are judged whole.

Each pattern ends in ``$``, which also matches just before a final newline, so
every check of one uses ``fullmatch``. The OAuth relay depends on it: the name
it accepts becomes a SEL audit label and a log line.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.handlers import connections
from kiro_crew.dashboard.handlers.agents import _is_valid_capability_package
from kiro_crew.dashboard.handlers.mcp_config_files import _is_valid_mcp_name

NEWLINE = chr(10)


def test_the_name_checks_refuse_a_trailing_newline() -> None:
    assert _is_valid_mcp_name("myServer")
    assert not _is_valid_mcp_name("myServer" + NEWLINE)
    assert _is_valid_capability_package("@org/tools")
    assert not _is_valid_capability_package("@org/tools" + NEWLINE)


@pytest.mark.asyncio
async def test_the_relay_refuses_a_server_name_ending_in_a_newline_before_auditing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "myServer" + NEWLINE, "redirect_url": "http://127.0.0.1:43123/?code=x"},
        )
        assert response.status == 400
        assert (await response.json())["code"] == "invalid_server"
        audit.log_api_access.assert_not_called()
    finally:
        await relay_client.close()
