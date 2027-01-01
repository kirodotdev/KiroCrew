"""The shared remote session's HTTP client keeps a bounded cookie jar.

One client serves every chat on a share, so cookies the upstream sets would
otherwise grow without a bound and ride on every request of every chat. aiohttp
3.12+ stores a response's ``Set-Cookie`` fields through ``update_cookies_from_headers``,
so a real response is held to the bound too."""

from __future__ import annotations

import asyncio

from aiohttp import web
from yarl import URL

from kiro_crew.mcp_gateway import remote_share
from kiro_crew.mcp_gateway import resource_holder_net as net

URL_ = "http://localhost:9/mcp"


def _kept(feed) -> int:
    async def run() -> int:
        client = await remote_share._client_factory(URL_)()
        try:
            feed(client.cookie_jar)
            return len(client.cookie_jar)
        finally:
            await client.close()

    return asyncio.run(run())


def test_the_shared_client_keeps_at_most_max_cookies():
    cookies = {f"c{i}": "v" for i in range(net.MAX_COOKIES + 8)}
    assert _kept(lambda jar: jar.update_cookies(cookies, URL(URL_))) == net.MAX_COOKIES


def test_set_cookie_fields_of_a_response_meet_the_same_bound(monkeypatch):
    """A real response, so the installed aiohttp picks its own response-cookie path."""
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)

    async def answer(request: web.Request) -> web.Response:
        resp = web.Response(text="{}")
        for i in range(net.MAX_COOKIES + 8):
            resp.set_cookie(f"c{i}", "v")
        return resp

    async def run() -> int:
        app = web.Application()
        app.router.add_post("/mcp", answer)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        url = f"http://localhost:{port}/mcp"
        client = await remote_share._client_factory(url)()
        try:
            async with client.post(url, json={}) as resp:
                await resp.read()
            return len(client.cookie_jar)
        finally:
            await client.close()
            await runner.cleanup()

    assert asyncio.run(run()) == net.MAX_COOKIES
