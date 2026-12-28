"""Who GET /api/approvals/reading/{id} answers, and with what, over HTTP."""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_owner_or_teammate_route_gates import (  # noqa: F401
    TEAMMATES,
    _app,
    _fresh,
    _routed_client,
)

from kiro_crew.approval_reading import gateway
from kiro_crew.dashboard import server
from kiro_crew.dashboard.handlers import api_approval_reading
from kiro_crew.dashboard.routes import system
from kiro_crew.dashboard.token_auth import token_auth_middleware


def _kept(tmp_path) -> str:
    script = tmp_path / "s.sh"
    script.write_text("rm -rf /data/SCRIPTTEXT\n")
    ident = gateway.keep_reading(f"bash {script}", cwd=str(tmp_path), why="ask")
    return f"/api/approvals/reading/{ident}"


@pytest.mark.asyncio
async def test_each_caller_gets_no_more_than_their_card(tmp_path) -> None:
    url = _kept(tmp_path)
    async with _routed_client(system.register) as client:
        owner = await client.get(url, headers={"X-Test-Who": "owner"})
        assert owner.status == 200
        assert "SCRIPTTEXT" in await owner.text()
        for who in TEAMMATES:
            resp = await client.get(url, headers={"X-Test-Who": who})
            text = await resp.text()
            assert resp.status == 200, who
            assert "s.sh" in text and "SCRIPTTEXT" not in text, who
        # A stranger's dashboard session, then a caller with no app claim (internal).
        for headers in ({"X-Test-Who": "other"}, {}):
            resp = await client.get(url, headers=headers)
            assert resp.status == 403, headers
            assert "s.sh" not in await resp.text(), headers


@pytest.mark.asyncio
async def test_no_token_and_the_internal_secret_are_refused(tmp_path) -> None:
    url = _kept(tmp_path)
    app = _app()
    app.middlewares.append(
        token_auth_middleware(
            internal_paths=server._STRICT_INTERNAL_API_PATHS,
            mixed_internal_paths=server._MIXED_INTERNAL_API_PATHS,
            internal_secret="not-a-real-secret",
            local_only=True,
        )
    )
    app.router.add_get("/api/approvals/reading/{id}", api_approval_reading)
    async with TestClient(TestServer(app)) as client:
        for headers in ({}, {"X-Internal-Secret": "not-a-real-secret"}):
            resp = await client.get(url, headers=headers)
            assert resp.status == 403, headers
            assert "s.sh" not in await resp.text(), headers
