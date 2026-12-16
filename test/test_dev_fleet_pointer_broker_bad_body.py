"""A 200 answer that is not JSON (a proxy's HTML page) is PointerUnavailable, not ValueError."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.builtins.dev_fleet import live, pointer_broker


def _app(*, token_ok: bool) -> web.Application:
    async def token(_request):
        if token_ok:
            return web.json_response({"token": "t1", "expires_in": 300})
        return web.Response(text="<html>proxy</html>", content_type="text/html")

    async def html(_request):
        return web.Response(text="<html>proxy</html>", content_type="text/html")

    app = web.Application()
    app.router.add_post("/api/apps/dev-fleet/token", token)
    app.router.add_get(pointer_broker.POINTER_ROUTE, html)
    app.router.add_post(pointer_broker.LEASE_ROUTE, html)
    return app


async def _broker(app: web.Application):
    client = TestClient(TestServer(app))
    await client.start_server()
    broker = pointer_broker.GatewayPointerBroker(
        origin=str(client.make_url("")).rstrip("/"), app_secret="s"
    )
    return client, broker


@pytest.mark.asyncio
@pytest.mark.parametrize("token_ok", [True, False])
async def test_non_json_state_answer_is_pointer_unavailable(token_ok):
    client, broker = await _broker(_app(token_ok=token_ok))
    try:
        with pytest.raises(live.PointerUnavailable):
            await broker(True)
    finally:
        await broker.aclose()
        await client.close()


@pytest.mark.asyncio
async def test_non_json_lease_answer_is_pointer_unavailable():
    client, broker = await _broker(_app(token_ok=True))
    try:
        with pytest.raises(live.PointerUnavailable):
            await broker.acquire_removal_lease("/wt/x")
    finally:
        await broker.aclose()
        await client.close()
