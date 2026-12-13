"""Kiro Crew's rewrites of the global ``mcp.json`` keep its top-level ``identityProvider``.

KAS reads the organization sign-in of Enterprise-Managed Authorization only from
the top-level ``identityProvider`` block of the user-level ``mcp.json``, the file
the MCP Servers page writes. A write that rebuilt the file from ``mcpServers``
alone would switch the organization sign-in off for every EMA server, so each
read-modify-write keeps the block byte for byte.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _request

from kiro_crew.dashboard.handlers import mcp as mcp_mod

_IDP = {
    "issuer": "https://login.example.com",
    "clientId": "placeholder-idp-client",
    "name": "Example SSO",
}


def _write(sandbox: SimpleNamespace) -> None:
    data = {
        "identityProvider": _IDP,
        "mcpServers": {
            "srv": {"command": "x"},
            "linear": {"url": "https://mcp.example.com/mcp", "oauth": {"mode": "enterprise"}},
        },
    }
    sandbox.global_json.write_text(json.dumps(data), encoding="utf-8")


def _read(sandbox: SimpleNamespace) -> dict:
    return json.loads(sandbox.global_json.read_text(encoding="utf-8"))


@pytest.fixture
def no_capability_manager(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    from kiro_crew.dashboard.handlers import _shared

    mgr = MagicMock()
    mgr.available.return_value = False
    monkeypatch.setattr(_shared, "_capability_manager", lambda: mgr)
    return mgr


@pytest.mark.asyncio
async def test_a_toggle_keeps_it(sandbox: SimpleNamespace) -> None:
    _write(sandbox)
    resp = await mcp_mod.api_mcp_toggle(_request({"name": "srv", "enabled": False}))
    assert resp.status == 200
    data = _read(sandbox)
    assert data["mcpServers"]["srv"]["disabled"] is True
    assert data["identityProvider"] == _IDP
    assert data["mcpServers"]["linear"]["oauth"] == {"mode": "enterprise"}


@pytest.mark.asyncio
async def test_a_remove_keeps_it(
    sandbox: SimpleNamespace, no_capability_manager: MagicMock
) -> None:
    _write(sandbox)
    resp = await mcp_mod.api_mcp_remove(_request({"name": "srv"}))
    assert resp.status == 200
    data = _read(sandbox)
    assert "srv" not in data["mcpServers"]
    assert data["identityProvider"] == _IDP
