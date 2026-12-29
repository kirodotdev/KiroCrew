"""One card's whole life over HTTP, on real files in the test's own data home.

``card_home`` replaces only what would leave the test: the agent spec rebuild, the
warm pool, and the sign-in engine. A mint is a row in the real mint table that the
test ends itself (:meth:`CardHome.end`), which is all any engine does at that point.
Suites bind the fixture by importing it by name.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import agent, mcp_grant
from kiro_crew.config import config_dir
from kiro_crew.connections import (
    access_token,
    get_provider,
    mint,
    status,
    warm,
)
from kiro_crew.dashboard.handlers import connections, connections_access_token, mcp_custom

#: The session manager of the next :func:`card_client`, for a suite with an open chat.
OPEN_SESSIONS: Any = None

NON_OWNER = {"X-Test-User": "someone-else"}


class CardHome:
    """The state one test drives: the store, the rows, and what was audited."""

    def __init__(self) -> None:
        self.rebuilds = 0
        self.audits: list[dict[str, Any]] = []
        self.mints = 0

    @property
    def store(self) -> Path:
        return config_dir() / "mcp.json"

    def servers(self) -> dict[str, Any]:
        if not self.store.exists():
            return {}
        return json.loads(self.store.read_text(encoding="utf-8")).get("mcpServers", {})

    def write(self, servers: dict[str, Any]) -> None:
        self.store.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    def vault(self) -> list[str]:
        return access_token.open_vault().list_names()

    def start(self, slug: str) -> str:
        """What a sign-in engine does first: a new row for this click."""
        self.mints += 1
        token = f"row-{self.mints}"
        mint._mints[slug] = {"state": "waiting", "token": token, "started": 0.0}
        return token

    def end(self, slug: str, state: str, reason: str = "") -> None:
        row = mint._mints[slug]
        row["state"] = state
        if reason:
            row["reason"] = reason

    def decline(self, slug: str) -> None:
        """What every engine leaves when the person says no at the provider."""
        self.end(slug, "failed", "mint_sign_in_rejected")
        mint._mints[slug]["declined"] = True

    def operations(self) -> list[tuple[str, str]]:
        return [(str(a.get("operation")), str(a.get("outcome"))) for a in self.audits]


@pytest.fixture()
def card_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CardHome:
    home = CardHome()

    def _rebuild(**kwargs: Any) -> Path:
        home.rebuilds += 1
        wrote_out = kwargs.get("_wrote_out")
        if wrote_out is not None:
            wrote_out.append(True)
        return Path("/dev/null")

    async def _start(slug: str, *_a: Any, **_k: Any) -> web.Response:
        return web.json_response(
            {"ok": True, "slug": slug, "state": "minting", "token": home.start(slug)}
        )

    async def _no_adoption(*_a: Any, **_k: Any) -> None:
        return None

    def _record(**kwargs: Any) -> None:
        home.audits.append(kwargs)

    cache_dir = tmp_path / "grants"
    cache_dir.mkdir()
    monkeypatch.setattr(mcp_grant, "kiro_oauth_cache_dir", lambda **_k: cache_dir)
    monkeypatch.setattr(agent, "rebuild_agent_config", _rebuild)
    monkeypatch.setattr(connections, "_start_cold_mint", _start)
    monkeypatch.setattr(connections, "_connect_signs_in_on_kas", lambda _slug: True)
    monkeypatch.setattr(warm, "adopt_shared_mint", _no_adoption)
    monkeypatch.setattr(warm, "rearm_invalidated_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(mint, "_mints", {})
    monkeypatch.setattr(mint, "_mints_lock", asyncio.Lock())
    monkeypatch.setattr(status, "chat_backend_is_kas", lambda: False)
    sel = SimpleNamespace(log_api_access=_record)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)
    for module in (connections, connections_access_token, mcp_custom):
        monkeypatch.setattr(module, "sel", lambda: sel)
    return home


async def card_client() -> TestClient:
    app = web.Application()
    app["state"] = SimpleNamespace(
        owner_id="", _slots={}, _background_tasks=set(), sessions=OPEN_SESSIONS
    )
    app.router.add_post("/api/mcp/custom", mcp_custom.api_mcp_custom_add)
    base = "/api/connections"
    app.router.add_post(f"{base}/mint", connections.api_connections_mint)
    app.router.add_get(f"{base}/mint", connections.api_connections_mint_state)
    app.router.add_get(f"{base}/status", connections.api_connections_status)
    app.router.add_post(f"{base}/disconnect", connections.api_connections_disconnect)
    token_route = f"{base}/{{slug}}/access-token"
    app.router.add_post(token_route, connections_access_token.api_connections_access_token_post)
    app.router.add_delete(token_route, connections_access_token.api_connections_access_token_delete)
    client = TestClient(TestServer(as_owner(app)))
    await client.start_server()
    return client


def card_entry(slug: str) -> dict[str, Any]:
    """The entry the card's own Connect sends."""
    provider = get_provider(slug)
    assert provider is not None
    return {"url": str(provider["mcp_url"]), "scopes": list(provider["recommended_scopes"])}


async def status_row(client: TestClient, slug: str) -> dict[str, Any]:
    resp = await client.get("/api/connections/status")
    assert resp.status == 200
    return next(r for r in (await resp.json())["connections"] if r["slug"] == slug)


async def add_and_connect(client: TestClient, slug: str) -> None:
    """The two requests a first Connect sends."""
    added = await client.post(
        "/api/mcp/custom", json={"servers": {slug: card_entry(slug)}, "enable": True}
    )
    assert added.status == 200, await added.text()
    await connect(client, slug)


async def connect(client: TestClient, slug: str) -> None:
    started = await client.post("/api/connections/mint", json={"slug": slug})
    assert started.status == 200, await started.text()
