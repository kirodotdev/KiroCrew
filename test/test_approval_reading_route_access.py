"""Who GET /api/approvals/reading/{id} answers, and with what, over HTTP."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_owner_or_teammate_route_gates import TEAMMATES, _app, _fresh, _routed_client  # noqa: F401

from kiro_crew.approval_reading import gateway
from kiro_crew.dashboard import server
from kiro_crew.dashboard.handlers import api_approval_reading
from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify
from kiro_crew.dashboard.routes import system
from kiro_crew.dashboard.token_auth import token_auth_middleware


def _kept(tmp_path) -> str:
    script = tmp_path / "s.sh"
    script.write_text("echo SCRIPTTEXT\nrm -rf /data/LOSSTARGET\n", newline="\n")
    ident = gateway.keep_reading(f"bash {script.as_posix()}", cwd=str(tmp_path), why="ask")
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
            # The red line names its target; no other line of the script goes.
            assert "s.sh" in text and "LOSSTARGET" in text, who
            assert "SCRIPTTEXT" not in text, who
        # A stranger's dashboard session, then a caller with no app claim (internal).
        for headers in ({"X-Test-Who": "other"}, {}):
            resp = await client.get(url, headers=headers)
            assert resp.status == 403, headers
            assert "s.sh" not in await resp.text(), headers


@pytest.mark.asyncio
async def test_an_app_is_told_there_is_nothing_there(tmp_path) -> None:
    url = _kept(tmp_path)

    @web.middleware
    async def as_app(request: web.Request, handler):
        request["app"], request["user"] = "notes", "app:notes"
        return await handler(request)

    app = _app()
    app.middlewares.append(as_app)
    app.router.add_get("/api/approvals/reading/{id}", api_approval_reading)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(url)
        assert resp.status == 404
        assert "s.sh" not in await resp.text()


def test_the_pane_relay_does_not_forward_it() -> None:
    app = web.Application()
    system.register(app)
    path = "/api/approvals/reading/abc"
    for method in ("GET", "HEAD"):
        assert classify(app.router, method, path) is PaneRouteClass.DENY_OTHER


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
