"""A relayed app API response carries the dashboard's security headers.

The proxy sends the head on ``prepare()`` inside its handler, before the dashboard
middleware that sets these headers on every other response runs. These drive the
REAL handler against a REAL backend, in a gateway with no security middleware, so a
header present on the wire was set by the relay.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import routes
from kiro_crew.dashboard.server import _apply_security_headers

_PAGE = "<!doctype html><p>relayed</p>"

#: Every header ``_apply_security_headers`` sets on an ordinary dashboard response.
_DASHBOARD = (
    "Cache-Control",
    "Pragma",
    "Expires",
    "Content-Security-Policy",
    "Permissions-Policy",
    "X-Frame-Options",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Strict-Transport-Security",
)


async def _backend() -> web.Application:
    """An app backend: a bare page, and pages that set headers of their own."""

    async def bare(request: web.Request) -> web.Response:
        return web.Response(text=_PAGE, content_type="text/html")

    async def own(request: web.Request) -> web.Response:
        return web.Response(
            text=_PAGE,
            content_type="text/html",
            headers={
                "Cache-Control": "max-age=60",
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
            },
        )

    async def sandboxed(request: web.Request) -> web.Response:
        return web.Response(
            text=_PAGE,
            content_type="text/html",
            headers={"Content-Security-Policy": "sandbox; default-src 'none'"},
        )

    async def cookies(request: web.Request) -> web.Response:
        resp = web.Response(text=_PAGE, content_type="text/html")
        resp.headers.add("Set-Cookie", "example=1; Path=/")
        resp.headers.add("Set-Cookie", "other=2; Path=/")
        resp.headers.add("Clear-Site-Data", '"cache"')
        resp.headers.add("X-App-Note", "one")
        resp.headers.add("X-App-Note", "two")
        return resp

    app = web.Application()
    app.router.add_get("/api/cookies", cookies)
    app.router.add_get("/api/bare", bare)
    app.router.add_get("/api/own", own)
    app.router.add_get("/api/sandboxed", sandboxed)
    return app


def _gateway(monkeypatch, backend_base: str) -> web.Application:
    """A gateway carrying the real proxy handler; only installed-state lookups stubbed."""
    monkeypatch.setattr(routes, "is_app_enabled", lambda name: True)
    monkeypatch.setattr(routes, "_resolve_app_backend_url", lambda name: backend_base)
    monkeypatch.setattr(routes, "_get_app_secret", lambda name: "test-secret")
    app = web.Application()
    app.router.add_route("*", "/apps/{name}/api/{path:.*}", routes.handle_app_api_proxy)
    return app


async def _relayed(monkeypatch, path: str):
    backend = TestServer(await _backend())
    await backend.start_server()
    try:
        gateway = TestClient(TestServer(_gateway(monkeypatch, f"http://127.0.0.1:{backend.port}")))
        await gateway.start_server()
        try:
            resp = await gateway.get(f"/apps/demo/api/{path}")
            assert resp.status == 200
            assert await resp.text() == _PAGE
            return resp.headers
        finally:
            await gateway.close()
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_a_relayed_page_carries_the_dashboard_headers(monkeypatch) -> None:
    headers = await _relayed(monkeypatch, "bare")
    reference = web.Response(text="ok")
    _apply_security_headers(
        reference, _gateway(monkeypatch, "http://127.0.0.1:1"), "/apps/demo/api/bare"
    )
    assert all(reference.headers.getall(name, []) for name in _DASHBOARD)
    assert {name: headers.getall(name, []) for name in _DASHBOARD} == {
        name: reference.headers.getall(name, []) for name in _DASHBOARD
    }
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert "frame-ancestors 'self'" in headers.get("Content-Security-Policy", "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "cache", "framing", "policies"),
    [
        ("own", "max-age=60", "SAMEORIGIN", ["default-src 'self'; frame-ancestors 'none'"]),
        (
            "sandboxed",
            "no-store, no-cache, must-revalidate, max-age=0",
            "DENY",
            ["sandbox; default-src 'none'", "frame-ancestors 'self'"],
        ),
    ],
)
async def test_a_backend_value_stays(monkeypatch, path, cache, framing, policies) -> None:
    headers = await _relayed(monkeypatch, path)
    assert headers.get("Cache-Control") == cache
    assert headers.get("X-Frame-Options") == framing
    assert headers.getall("Content-Security-Policy", []) == policies
    assert headers.get("X-Content-Type-Options") == "nosniff"


@pytest.mark.asyncio
async def test_a_backend_cannot_set_or_clear_the_dashboards_cookies(monkeypatch) -> None:
    """The dashboard page calls this route with its own credentials."""
    headers = await _relayed(monkeypatch, "cookies")
    assert headers.getall("Set-Cookie", []) == []
    assert headers.getall("Clear-Site-Data", []) == []
    assert headers.getall("X-App-Note", []) == ["one", "two"]
