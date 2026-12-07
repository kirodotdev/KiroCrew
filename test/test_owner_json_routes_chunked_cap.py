"""Each owner JSON route keeps its own byte cap when the body comes chunked.

A chunked body carries no Content-Length, so a cap checked only on that header
let it through. Here each route answers the same body the same way whether it is
declared or chunked, on both sides of its cap.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import (
    browser_recipes_routes,
    browser_sites_routes,
    owner_ceilings_routes,
    release_notes_routes,
)
from kiro_crew.shared_crew import routes_invites, routes_preview

_INVITES_JSON = "/test/invites-json"

# method, path, cap, answer at the cap, answer one byte over it
_ROUTES = [
    (
        "PUT",
        routes_preview.PREVIEW_PATH,
        routes_preview._MAX_JSON_BYTES,
        (400, "invalid_body"),
        (413, "invalid_body"),
    ),
    ("POST", _INVITES_JSON, routes_invites._MAX_JSON_BYTES, (200, "parsed"), (200, "refused")),
    (
        "POST",
        "/api/browser/recipe-watch-off",
        browser_recipes_routes.MAX_BODY_BYTES,
        (400, "bad_request"),
        (413, "body_too_large"),
    ),
    (
        "POST",
        "/api/apps/tunes/browser-sites",
        browser_sites_routes.MAX_BODY_BYTES,
        (400, "bad_request"),
        (413, "body_too_large"),
    ),
    (
        "PUT",
        "/api/apps/tunes/owner-ceilings/limits.json",
        owner_ceilings_routes.MAX_BODY_BYTES,
        (404, "app_not_installed"),
        (413, "body_too_large"),
    ),
    (
        "POST",
        "/api/release-notes/apps/tunes/seen",
        release_notes_routes.MAX_BODY_BYTES,
        (400, "bad_request"),
        (400, "bad_request"),
    ),
    (
        "POST",
        "/api/release-notes/apps/tunes/mute",
        release_notes_routes.MAX_BODY_BYTES,
        (400, "bad_request"),
        (400, "bad_request"),
    ),
]


async def _invites_json(request: web.Request) -> web.Response:
    """The invite routes' shared body reader, behind a route of its own."""
    parsed = await routes_invites._json(request) is not None
    return web.json_response({"code": "parsed" if parsed else "refused"})


async def _no_refusal(*_args: Any) -> None:
    return None


def _app(monkeypatch: pytest.MonkeyPatch) -> web.Application:
    for module in (
        routes_invites,
        browser_recipes_routes,
        browser_sites_routes,
        owner_ceilings_routes,
        release_notes_routes,
    ):
        monkeypatch.setattr(module, "_owner_refusal", _no_refusal)
    monkeypatch.setattr(owner_ceilings_routes, "_declarations", lambda _name: None)
    app = web.Application()
    app.router.add_put(routes_preview.PREVIEW_PATH, routes_preview.api_put_preview)
    app.router.add_post(_INVITES_JSON, _invites_json)
    browser_recipes_routes.register_browser_recipes_routes(app)
    browser_sites_routes.register_browser_sites_routes(app)
    owner_ceilings_routes.register_owner_ceiling_routes(app)
    release_notes_routes.register_release_notes_routes(app)
    return app


def _body(size: int) -> bytes:
    """A JSON object of exactly *size* bytes that names none of a route's fields."""
    head, tail = b'{"pad": "', b'"}'
    return head + b"x" * (size - len(head) - len(tail)) + tail


async def _pieces(raw: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(raw), 1000):
        yield raw[start : start + 1000]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "cap", "at_cap", "over_cap"),
    _ROUTES,
    ids=[
        "preview",
        "invites",
        "recipe-watch-off",
        "browser-sites",
        "owner-ceilings",
        "release-notes-seen",
        "release-notes-mute",
    ],
)
async def test_a_chunked_body_gets_the_answer_the_same_declared_body_gets(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    cap: int,
    at_cap: tuple[int, str],
    over_cap: tuple[int, str],
) -> None:
    got: dict[tuple[int, bool], tuple[int, str]] = {}
    async with TestClient(TestServer(_app(monkeypatch))) as client:
        for size in (cap, cap + 1):
            raw = _body(size)
            for chunked in (False, True):
                resp = await client.request(
                    method,
                    path,
                    data=_pieces(raw) if chunked else raw,
                    headers={"Content-Type": "application/json"},
                )
                got[size, chunked] = (resp.status, (await resp.json())["code"])
    assert got == {
        (cap, False): at_cap,
        (cap, True): at_cap,
        (cap + 1, False): over_cap,
        (cap + 1, True): over_cap,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "content_type", "raw"),
    [
        (method, path, content_type, raw)
        for method, path, cap, *_ in _ROUTES[2:]
        for content_type, raw in (
            ("application/json; charset=bogus", _body(64)),
            # The deepest nesting the cap admits.
            ("application/json", b"[" * cap),
        )
    ],
    ids=[
        f"{route}-{case}"
        for route in (
            "recipe-watch-off",
            "browser-sites",
            "owner-ceilings",
            "release-notes-seen",
            "release-notes-mute",
        )
        for case in ("unknown-charset", "nested")
    ],
)
async def test_an_unreadable_body_gets_the_routes_own_bad_request(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, content_type: str, raw: bytes
) -> None:
    async with TestClient(TestServer(_app(monkeypatch))) as client:
        resp = await client.request(method, path, data=raw, headers={"Content-Type": content_type})
        assert resp.status == 400
        assert (await resp.json())["code"] == "bad_request"
