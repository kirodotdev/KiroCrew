"""Kiro Crew Server portal: how the page and the build files it loads are served.

The portal page is the web app's ``kirocrew-server.html`` build, served at every
portal address under its own Content-Security-Policy.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Awaitable, Callable, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.kirocrew_server import portal
from kiro_crew.kirocrew_server.config import ServerConfig
from kiro_crew.kirocrew_server.context import ServerContext


def make_ctx(tmp_path: Path) -> ServerContext:
    config = ServerConfig(home=tmp_path, public_url="https://crews.example.com")
    return ServerContext(config=config, store=cast(Any, None))


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <title>Kiro Crew</title>
  <script type="module" crossorigin src="/assets/kirocrew-server-abc123.js"></script>
</head>
<body><div id="root"></div></body>
</html>
"""


def make_build(root: Path) -> Path:
    """A stand-in for the web app's build: the page, one chunk, a font and the icons."""
    (root / "assets").mkdir(parents=True)
    (root / "fonts" / "space-grotesk").mkdir(parents=True)
    (root / portal.ENTRY).write_text(PAGE_TEMPLATE, encoding="utf-8")
    (root / "assets" / "kirocrew-server-abc123.js").write_text("export {};\n", encoding="utf-8")
    (root / "fonts" / "space-grotesk" / "a.woff2").write_bytes(b"wOF2")
    (root / "icon-192.png").write_bytes(b"\x89PNG192")
    (root / "icon-512.png").write_bytes(b"\x89PNG512")
    (root.parent / "secret.txt").write_text("outside", encoding="utf-8")
    return root


def page_app(tmp_path: Path, *, built: bool = True) -> web.Application:
    dist = tmp_path / "dist"
    if built:
        make_build(dist)
    app = web.Application()
    portal.install(app, make_ctx(tmp_path), dist)
    return app


def run(app: web.Application, check: Callable[[TestClient], Awaitable[None]]) -> None:
    async def main() -> None:
        async with TestClient(TestServer(app)) as client:
            await asyncio.wait_for(check(client), timeout=30)

    asyncio.run(main())


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/keys",
        "/admin/settings/sign_in",
        "/sign-in",
        "/setup",
        "/set-password",
    ],
)
def test_every_portal_address_answers_the_built_page(tmp_path: Path, path: str) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Content-Type"] == "text/html; charset=utf-8"
        assert response.headers["Cache-Control"] == "no-cache"
        assert "Access-Control-Allow-Origin" not in response.headers
        body = await response.text()
        assert '<div id="root"></div>' in body
        assert 'src="/assets/kirocrew-server-abc123.js"' in body

    run(page_app(tmp_path), check)


def test_the_page_carries_the_product_name(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        body = await (await client.get("/")).text()
        assert "<title>Kiro Crew</title>" in body

    run(page_app(tmp_path), check)


def test_the_page_policy_allows_only_its_own_scripts(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        policy = (await client.get("/keys")).headers["Content-Security-Policy"]
        directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
        assert directives["script-src"] == "'self'"
        assert directives["connect-src"] == "'self'"
        assert directives["object-src"] == "'none'"
        assert directives["img-src"] == "'self' data: blob:"
        assert directives["frame-ancestors"] == "'self'"

    run(page_app(tmp_path), check)


def test_without_a_build_the_page_says_to_build_the_frontend(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get("/keys")
        assert response.status == 200
        assert response.headers["Content-Type"] == "text/html; charset=utf-8"
        body = await response.text()
        assert "npm run build" in body
        assert "<script" not in body
        assert (await client.get("/assets/kirocrew-server-abc123.js")).status == 404

    run(page_app(tmp_path, built=False), check)


@pytest.mark.parametrize(
    ("path", "cache_control", "body"),
    [
        ("/assets/kirocrew-server-abc123.js", portal.IMMUTABLE, b"export {};\n"),
        ("/fonts/space-grotesk/a.woff2", "no-cache", b"wOF2"),
        ("/icon-192.png", "no-cache", b"\x89PNG192"),
        ("/icon-512.png", "no-cache", b"\x89PNG512"),
    ],
)
def test_build_files_are_served(tmp_path: Path, path: str, cache_control: str, body: bytes) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Cache-Control"] == cache_control
        assert await response.read() == body

    run(page_app(tmp_path), check)


def test_the_logo_is_the_packaged_product_logo(tmp_path: Path) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get("/logo.png")
        assert response.status == 200
        assert await response.read() == portal.LOGO_FILE.read_bytes()

    run(page_app(tmp_path), check)


@pytest.mark.parametrize(
    "path",
    [
        "/assets/../secret.txt",
        "/assets/%2e%2e/secret.txt",
        "/assets/..%2fsecret.txt",
        "/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/fonts/../../secret.txt",
        "/assets/missing.js",
        "/assets//etc/passwd",
    ],
)
def test_build_files_stay_inside_the_build(tmp_path: Path, path: str) -> None:
    async def check(client: TestClient) -> None:
        response = await client.get(path)
        assert response.status == 404
        assert "outside" not in await response.text()

    run(page_app(tmp_path), check)


def test_a_link_out_of_the_build_is_refused(tmp_path: Path) -> None:
    app = page_app(tmp_path)
    (tmp_path / "dist" / "assets" / "escape.js").symlink_to(tmp_path / "secret.txt")

    async def check(client: TestClient) -> None:
        assert (await client.get("/assets/escape.js")).status == 404

    run(app, check)


@pytest.mark.parametrize("tail", ["/etc/passwd", "\\\\server\\share\\x", "C:/x", "C:\\x"])
def test_an_anchored_tail_is_refused_before_the_filesystem(tmp_path: Path, tail: str) -> None:
    assert portal.resolve_build_file(make_build(tmp_path / "dist"), "assets", tail) is None
