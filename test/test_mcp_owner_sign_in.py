"""``POST /api/mcp/owner-sign-in``: the owner allows a server's dashboard sign-in.

A remote server that reached the main agent spec some other way than the
dashboard's custom-server form (a Kiro Power, a hand edit of ``mcp.json``) has no
owner record, so the MCP Servers table cannot sign in to it. The owner confirms
it from the table, which shows its url; the route writes the same sealed record
the add form writes, only for the url the spec still starts. These tests pin
that bound, and that the server mint accepts the server afterwards.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.connections import mint
from kiro_crew.dashboard.handlers import connections
from kiro_crew.dashboard.handlers.mcp_owner_sign_in import api_mcp_owner_sign_in

_POWER_URL = "https://mcp.power.example.com/mcp"
NON_OWNER = {"X-Test-User": "someone-else"}


def _owner_record(home: Path) -> dict[str, Any]:
    path = home / "config.json"
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8"))
    return dict((config.get("connections") or {}).get("owner_mcp_servers") or {})


@pytest.fixture()
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A scratch main agent spec and an empty data home (no owner record)."""
    directory = tmp_path / "agents"
    directory.mkdir()
    (directory / "kirocrew.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "power-docs-docs": {"url": _POWER_URL},
                    "with-headers": {"url": _POWER_URL, "headers": {"X-Team": "a"}},
                    "local-tool": {"command": "local-tool-bin", "args": []},
                    "notion": {"url": "https://self-hosted.example.com/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("kiro_crew.agent.kiro_agents_dir_path", lambda: directory)
    data_home = tmp_path / "home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setattr(mint, "_mints", {})
    monkeypatch.setattr(mint, "_mints_lock", asyncio.Lock())
    return data_home


@pytest.fixture()
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record the mints the mint route schedules instead of spawning kiro-cli."""
    calls: list[tuple[str, str]] = []

    async def _fake_start(
        slug: str, mcp_url: str, token: Any = None, prior: Any = None, pinned: Any = None
    ) -> None:
        calls.append((slug, mcp_url))

    monkeypatch.setattr(mint, "start_oauth_mint", _fake_start)
    return calls


async def _client() -> TestClient:
    app = web.Application()
    app.router.add_post("/api/mcp/owner-sign-in", api_mcp_owner_sign_in)
    app.router.add_post("/api/connections/mint", connections.api_connections_mint)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


async def _drain_mint_tasks() -> None:
    if connections._mint_tasks:
        await asyncio.gather(*list(connections._mint_tasks))


@pytest.mark.asyncio
async def test_a_confirmed_server_is_recorded_and_the_mint_then_accepts_it(
    home: Path, started: list[tuple[str, str]]
):
    client = await _client()
    try:
        before = await client.post("/api/connections/mint", json={"server": "power-docs-docs"})
        assert before.status == 400
        resp = await client.post(
            "/api/mcp/owner-sign-in", json={"server": "power-docs-docs", "url": _POWER_URL}
        )
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "server": "power-docs-docs"}
        after = await client.post("/api/connections/mint", json={"server": "power-docs-docs"})
        assert after.status == 200
        await _drain_mint_tasks()
    finally:
        await client.close()
    assert _owner_record(home) == {"power-docs-docs": {"url": _POWER_URL}}
    assert started == [("power-docs-docs", _POWER_URL)]


@pytest.mark.asyncio
async def test_a_url_the_spec_no_longer_starts_is_not_recorded(home: Path):
    client = await _client()
    try:
        resp = await client.post(
            "/api/mcp/owner-sign-in",
            json={"server": "power-docs-docs", "url": "https://elsewhere.example.com/mcp"},
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "url_changed"
    finally:
        await client.close()
    assert _owner_record(home) == {}


@pytest.mark.asyncio
async def test_a_server_with_headers_of_its_own_is_not_recorded(home: Path):
    client = await _client()
    try:
        resp = await client.post(
            "/api/mcp/owner-sign-in", json={"server": "with-headers", "url": _POWER_URL}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "own_headers"
    finally:
        await client.close()
    assert _owner_record(home) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "server",
    [
        "not-configured",
        "local-tool",
        # A registry name stays on its Connections card.
        "notion",
        "../escape",
    ],
)
async def test_a_server_the_dashboard_sign_in_cannot_serve_is_refused(home: Path, server: str):
    client = await _client()
    try:
        resp = await client.post(
            "/api/mcp/owner-sign-in", json={"server": server, "url": _POWER_URL}
        )
        assert resp.status == 404
        assert (await resp.json())["code"] == "unknown_server"
    finally:
        await client.close()
    assert _owner_record(home) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"server": "power-docs-docs"},
        {"url": _POWER_URL},
        {"server": 42, "url": _POWER_URL},
        {"server": "power-docs-docs", "url": ""},
        ["power-docs-docs"],
    ],
)
async def test_a_malformed_body_is_refused(home: Path, body: Any):
    client = await _client()
    try:
        resp = await client.post("/api/mcp/owner-sign-in", json=body)
        assert resp.status == 400
    finally:
        await client.close()
    assert _owner_record(home) == {}


@pytest.mark.asyncio
async def test_only_the_owner_can_record_a_server(home: Path):
    client = await _client()
    try:
        resp = await client.post(
            "/api/mcp/owner-sign-in",
            json={"server": "power-docs-docs", "url": _POWER_URL},
            headers=NON_OWNER,
        )
        assert resp.status == 403
    finally:
        await client.close()
    assert _owner_record(home) == {}
