"""The app API proxy relays every field line of a backend's response headers.

``Link``, ``Vary``, ``Cache-Control`` and ``WWW-Authenticate`` may each come as
several lines. The browser acts on all of them, so the relay keeps each line, in
order, and drops only the hop-by-hop headers.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env
from multidict import CIMultiDict

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.manager import enable_app
from kiro_crew.apps.routes import invalidate_app_secret_cache

_REPEATED = [
    ("Link", "</a.css>; rel=preload; as=style"),
    ("Link", "</b.js>; rel=preload; as=script"),
    ("Vary", "Accept"),
    ("Vary", "Accept-Language"),
    ("Cache-Control", "no-store"),
    ("Cache-Control", "private"),
    ("WWW-Authenticate", 'Bearer realm="app"'),
    ("WWW-Authenticate", 'Basic realm="app"'),
]


@pytest.mark.asyncio
async def test_a_header_sent_as_several_lines_reaches_the_client_as_all_of_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    enable_app(APP)
    (home / "apps" / APP / ".app_secret").write_text("proxy-key", encoding="utf-8")
    invalidate_app_secret_cache(APP)

    async def _backend_handler(request: web.Request) -> web.Response:
        headers: CIMultiDict[str] = CIMultiDict(_REPEATED)
        headers.add("X-App-Single", "one")
        headers.add("Proxy-Authenticate", 'Basic realm="hop"')
        return web.Response(status=203, body=b"ok", headers=headers)

    backend = web.Application()
    backend.router.add_route("*", "/api/{tail:.*}", _backend_handler)
    async with TestServer(backend) as backend_server:
        monkeypatch.setattr(
            routes_mod,
            "_resolve_app_backend_url",
            lambda n: f"http://127.0.0.1:{backend_server.port}",
        )
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/apps/{APP}/api/status")
            body = await resp.read()

    assert resp.status == 203
    assert body == b"ok"
    for name in ("Link", "Vary", "Cache-Control", "WWW-Authenticate"):
        assert resp.headers.getall(name) == [v for k, v in _REPEATED if k == name]
    assert resp.headers.getall("X-App-Single") == ["one"]
    assert "Proxy-Authenticate" not in resp.headers
