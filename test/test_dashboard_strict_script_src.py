"""The dashboard's ``script-src`` allows no inline script except by hash, and no script host.

Pinned on what a browser receives: the shell (``handlers.core.index``), an app window
(``_window_entry_handler``), the sign-in page and a JSON route, each through the header
policy (``_apply_security_headers``). Each inline script hash is recomputed here from
the served body, independently of ``inline_script_hashes``, so a shell or window whose
script changes keeps running. The two policies that are not the shell's keep their own
``script-src``: a served MCP App's cap (``sandbox_doc``) and a relayed remote pane's
(``instance_pane_relay_route.pane_csp``).
"""

from __future__ import annotations

import base64
import hashlib
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.apps import frame_script_hashes as fsh
from kiro_crew.dashboard.inline_script_hashes import INLINE_SCRIPT_HASHES, inline_script_hashes
from kiro_crew.dashboard.server import _apply_security_headers

#: A page with every kind of script element the build emits, one with CRLF line ends.
_PAGE = (
    "<!doctype html><html><head>"
    '<script type="importmap">{"imports":{"react":"/assets/react.js"}}</script>'
    "<script>\r\nwindow.__boot = 1;\r\n</script>"
    '<script type="module" crossorigin src="/assets/index.js"></script>'
    '<script type="application/json" id="island">{"a":1}</script>'
    "</head><body><div id=root></div>"
    "<script>\nwindow.__boot = 1;\n</script >"
    "</body></html>"
)


def _script_src(policy: str) -> list[str]:
    for directive in policy.split(","):
        for part in directive.split(";"):
            tokens = part.split()
            if tokens and tokens[0] == "script-src":
                return tokens[1:]
    raise AssertionError(f"no script-src in {policy!r}")


class _InlineScripts(HTMLParser):
    """The text of each inline script, read by an HTML parser rather than a pattern,
    so the check does not share the production pattern it checks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.texts: list[str] = []
        self._inline = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self._inline = not any(name == "src" for name, _ in attrs)
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._inline:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._inline:
            self.texts.append("".join(self._parts))
            self._inline = False


def _served_hashes(body: str) -> set[str]:
    """Each inline script's hash over the text the browser's HTML parser produces."""
    parser = _InlineScripts()
    parser.feed(body)
    parser.close()
    found = set()
    for text in parser.texts:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd")
        digest = base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
        found.add(f"'sha256-{digest}'")
    return found


def _assert_strict(tokens: list[str]) -> None:
    assert "'unsafe-inline'" not in tokens
    assert "'unsafe-eval'" not in tokens
    for token in tokens:
        # No host, scheme or wildcard: only the page's origin, WASM and hashes.
        assert token in ("'self'", "'wasm-unsafe-eval'") or token.startswith("'sha256-"), token


def _app(*routes: tuple[str, object]) -> web.Application:
    @web.middleware
    async def headers(request: web.Request, handler: object) -> web.StreamResponse:
        resp = await handler(request)  # type: ignore[operator]
        _apply_security_headers(resp, request.app, request.path, request)
        return resp

    app = web.Application(middlewares=[headers])
    app["state"] = SimpleNamespace(instances_manager=None)
    for path, handler in routes:
        app.router.add_get(path, handler)  # type: ignore[arg-type]
    return app


async def _get(app: web.Application, path: str) -> tuple[int, str, str]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        return resp.status, resp.headers["Content-Security-Policy"], await resp.text()


def test_the_hashes_are_of_each_inline_script_as_the_browser_reads_it() -> None:
    hashes = inline_script_hashes(_PAGE)
    # The import map, the CRLF script (once, though it appears twice), the data island;
    # not the module that runs from its URL.
    assert len(hashes) == 3
    assert set(hashes) == _served_hashes(_PAGE)


@pytest.mark.asyncio
async def test_the_shell_names_its_inline_scripts_by_hash_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.dashboard.handlers.core as core

    index = tmp_path / "index.html"
    index.write_bytes(_PAGE.encode("utf-8"))
    monkeypatch.setattr(core, "_DIST_INDEX", index)
    monkeypatch.setattr(core, "_INDEX_HTML_CACHE", None)

    status, policy, body = await _get(_app(("/", core.index)), "/")

    assert status == 200
    tokens = _script_src(policy)
    _assert_strict(tokens)
    assert {t for t in tokens if t.startswith("'sha256-")} == _served_hashes(body)


@pytest.mark.asyncio
async def test_an_app_window_names_its_inline_scripts_by_hash_and_nothing_else(
    tmp_path: Path,
) -> None:
    from kiro_crew.dashboard import server as srv

    entry = tmp_path / "src" / "apps" / "papyrus" / "board.html"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(_PAGE.encode("utf-8"))
    app = _app(("/w.html", srv._window_entry_handler(tmp_path, "papyrus/board.html")))

    status, policy, body = await _get(app, "/w.html")

    assert status == 200
    assert body == _PAGE
    tokens = _script_src(policy)
    _assert_strict(tokens)
    assert {t for t in tokens if t.startswith("'sha256-")} == _served_hashes(body)


@pytest.mark.asyncio
async def test_a_missing_app_window_is_a_404_with_the_strict_policy(tmp_path: Path) -> None:
    from kiro_crew.dashboard import server as srv

    app = _app(("/w.html", srv._window_entry_handler(tmp_path, "papyrus/board.html")))
    status, policy, _ = await _get(app, "/w.html")
    assert status == 404
    _assert_strict(_script_src(policy))


@pytest.mark.asyncio
async def test_a_json_route_carries_no_inline_allowance() -> None:
    async def api(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    status, policy, _ = await _get(_app(("/api/x", api)), "/api/x")
    assert status == 200
    tokens = _script_src(policy)
    _assert_strict(tokens)
    assert tokens == ["'self'", "'wasm-unsafe-eval'"]


@pytest.mark.asyncio
async def test_the_sign_in_page_names_only_its_own_script() -> None:
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    mw = token_auth_middleware()
    resp = await mw(_make_request(path="/dashboard", method="POST", remote="10.0.0.1"), _ok_handler)
    assert resp.status == 403
    _apply_security_headers(resp, _app(), "/dashboard")
    tokens = _script_src(resp.headers["Content-Security-Policy"])
    _assert_strict(tokens)
    assert set(tokens) == _served_hashes(resp.body.decode())


def test_the_published_app_frame_hashes_follow_the_page_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fsh, "_published", " 'sha256-frame'")
    resp = web.Response(text="x")
    resp[INLINE_SCRIPT_HASHES] = ("'sha256-page'",)
    _apply_security_headers(resp, _app())
    tokens = _script_src(resp.headers["Content-Security-Policy"])
    assert tokens == ["'self'", "'wasm-unsafe-eval'", "'sha256-page'", "'sha256-frame'"]


@pytest.mark.asyncio
async def test_an_app_frame_hash_published_after_a_page_load_reaches_only_the_next_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A document keeps the policy it was served with. An app enabled or updated while
    a page is open has its fallback frame blocked there (the frame reports it failed)
    until the page is reloaded."""
    import kiro_crew.dashboard.handlers.core as core

    index = tmp_path / "index.html"
    index.write_bytes(_PAGE.encode("utf-8"))
    monkeypatch.setattr(core, "_DIST_INDEX", index)
    monkeypatch.setattr(core, "_INDEX_HTML_CACHE", None)
    async with TestClient(TestServer(_app(("/", core.index)))) as client:
        before = (await client.get("/")).headers["Content-Security-Policy"]
        monkeypatch.setattr(fsh, "_published", " 'sha256-appEnabledLater'")
        after = (await client.get("/")).headers["Content-Security-Policy"]
    assert "'sha256-appEnabledLater'" not in _script_src(before)
    assert "'sha256-appEnabledLater'" in _script_src(after)


def test_a_served_mcp_app_keeps_its_own_script_cap() -> None:
    """The cap is a copy: the app's inline modules and its esm.sh runtime still run in
    its opaque sandbox, while the shell's own policy allows neither."""
    from kiro_crew.dashboard.handlers import sandbox_doc

    tokens = _script_src(sandbox_doc._MCP_APP_CAP_POLICY)
    assert tokens == [
        "'self'",
        "'unsafe-inline'",
        "'wasm-unsafe-eval'",
        "https://cdn.tailwindcss.com",
        "https://cdn.jsdelivr.net",
        "https://cdnjs.cloudflare.com",
        "https://esm.sh",
    ]
    assert "frame-ancestors" not in sandbox_doc._MCP_APP_CAP_POLICY


def test_a_relayed_pane_keeps_its_own_script_src() -> None:
    """The relayed shell is the remote crew's build, which the hub cannot hash."""
    from kiro_crew.dashboard.instance_pane_relay_route import _PANE_SCRIPT_SRC, pane_csp

    policy = pane_csp("https://hub.example/instance-pane/cap")
    assert policy.count("script-src") == 1
    assert _script_src(policy) == _PANE_SCRIPT_SRC.split()[1:]
    assert "'unsafe-inline'" in _script_src(policy)
    assert policy.startswith("sandbox allow-scripts ")
