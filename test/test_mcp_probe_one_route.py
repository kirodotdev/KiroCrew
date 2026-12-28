"""POST /api/mcp/probe/{name} through the real route table.

Registers the production routes (``routes.agent_config.register``), so the test
catches a route that is not wired, a handler that is not the one the facade
exposes, and the owner gate. The probe is real: it runs against a command that
does not exist, so nothing is spawned.
"""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import mcp_probe
from kiro_crew.dashboard.routes import agent_config
from kiro_crew.mcp_discovery_server_info import McpServerInfo

MISSING = "/nonexistent/kc-probe-one-route-test-binary"


@web.middleware
async def _auth(request: web.Request, handler):
    # The owner gate reads these claims; "app" is an app caller, not the owner.
    who = request.headers.get("X-Test-Auth", "")
    if who == "owner":
        request["user"] = "local-app"
        request["app"] = ""
    elif who == "app":
        request["user"] = "local-app"
        request["app"] = "some-app"
    return await handler(request)


async def _with_client(coro_fn, monkeypatch, servers):
    import kiro_crew.mcp_discovery as disc

    monkeypatch.setattr(disc, "list_servers", lambda: servers)
    monkeypatch.setattr(mcp_probe, "_read_global_mcps", lambda: {})
    monkeypatch.setattr(mcp_probe, "_kirocrew_mcp_servers", lambda: {})
    monkeypatch.setattr(mcp_probe, "_record_probe_verdicts", lambda rows, servers: None)

    app = web.Application(middlewares=[_auth])
    app["state"] = type("S", (), {"_background_tasks": set(), "sessions": None})()
    agent_config.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        return await coro_fn(client)
    finally:
        await client.close()


def _server(name: str) -> McpServerInfo:
    return McpServerInfo(name=name, command=MISSING)


@pytest.mark.asyncio
async def test_owner_probe_of_one_server_answers_its_row(monkeypatch):
    async def run(client):
        resp = await client.post("/api/mcp/probe/alpha", headers={"X-Test-Auth": "owner"})
        assert resp.status == 200
        body = json.loads(await resp.text())
        assert (body["name"], body["status"]) == ("alpha", "error")

    await _with_client(run, monkeypatch, [_server("alpha"), _server("beta")])


@pytest.mark.asyncio
async def test_unknown_name_through_the_router_is_404(monkeypatch):
    async def run(client):
        resp = await client.post("/api/mcp/probe/missing", headers={"X-Test-Auth": "owner"})
        assert resp.status == 404

    await _with_client(run, monkeypatch, [_server("alpha")])


@pytest.mark.asyncio
async def test_a_non_owner_app_is_refused(monkeypatch):
    async def run(client):
        resp = await client.post("/api/mcp/probe/alpha", headers={"X-Test-Auth": "app"})
        assert resp.status == 403

    await _with_client(run, monkeypatch, [_server("alpha")])


async def _probe(client, path: str) -> tuple[int, dict]:
    resp = await client.post(f"/api/mcp/probe/{path}", headers={"X-Test-Auth": "owner"})
    return resp.status, json.loads(await resp.text())


@pytest.mark.asyncio
async def test_a_raw_slash_key_probes_the_row_it_is_listed_as(monkeypatch):
    import kiro_crew.mcp_discovery as disc

    # The list shows these keys under their aliases; the file holds the raw keys.
    keys = {"rf-t4/slash": {}, "rf-t4 odd/名字.x": {}, "rf-t4-plain": {}}
    monkeypatch.setattr(disc, "_load_mcp_json", lambda: keys)

    async def run(client):
        for path, row in [
            ("rf-t4%2Fslash", "rf-t4-slash"),
            ("rf-t4-slash", "rf-t4-slash"),
            ("rf-t4%20odd%2F%E5%90%8D%E5%AD%97.x", "rf-t4-odd---.x"),
            ("rf-t4-plain", "rf-t4-plain"),
        ]:
            status, body = await _probe(client, path)
            assert (status, body["name"]) == (200, row), path
        # A slash spelling no file holds is unknown, even when its alias is a row.
        for path in ("rf-t4%2Fplain", "rf-t4%2Fnope"):
            status, body = await _probe(client, path)
            assert (status, body["code"]) == (404, "unknown_mcp_server"), path

    servers = [_server("rf-t4-slash"), _server("rf-t4-odd---.x"), _server("rf-t4-plain")]
    await _with_client(run, monkeypatch, servers)


@pytest.mark.asyncio
async def test_a_raw_key_of_a_row_that_folds_several_keys_is_refused(monkeypatch):
    import kiro_crew.mcp_discovery as disc

    # Both keys alias to ``team-foo`` and the list folds them into one row.
    keys = {"team/foo": {}, "other:team/foo": {}}
    monkeypatch.setattr(disc, "_load_mcp_json", lambda: keys)

    async def run(client):
        for path in ("team%2Ffoo", "other:team%2Ffoo"):
            status, body = await _probe(client, path)
            assert (status, body["code"]) == (409, "mcp_server_name_ambiguous"), path
        status, body = await _probe(client, "team-foo")
        assert (status, body["name"]) == (200, "team-foo")

    await _with_client(run, monkeypatch, [_server("team-foo")])
