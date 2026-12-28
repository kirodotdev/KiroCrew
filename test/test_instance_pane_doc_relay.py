"""Per-document capabilities and stream authority for the pane relay (RFC
rfc-remote-crew-pane-relay).

A model-written document (a widget or artifact frame, an artifact download) is
never served under the pane capability: the pane relay redirects it to
``/instance-doc/<doc-capability>/<path>``, whose capability fetches only that one
document. Separately, a relayed HTTP stream ends when the capability that opened
it stops validating.
"""

from __future__ import annotations

import asyncio
import types

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from instances_helpers import _enable, _FakeReq
from test_instance_pane_relay_route import _GEN, _PORT, _FakeMgr, _FakeUpstream, _state_with

_DOC = "sandbox-doc/d1/t1"
_REMOTE_DOC_CSP = (
    "sandbox allow-scripts allow-same-origin; connect-src 'none'; "
    "frame-ancestors http://127.0.0.1:7777"
)


def _doc_app(tmp_path, monkeypatch, upstream=None):
    """A real app with both relay routes, a minted pane capability, and the route
    shapes the classifier resolves. Returns (app, pane_cap, mgr, store)."""
    from aiohttp import web

    from kiro_crew.dashboard import instance_pane_doc_relay as doc_mod
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    _enable(tmp_path, monkeypatch, pane_relay=True)
    mgr = _FakeMgr(upstream=upstream)
    app = web.Application()
    app["state"] = _state_with(mgr)
    store = store_mod.init_store(app)
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        pane_slot="",
        peer="ip:127.0.0.1",
    )

    async def _ok(_request):
        return web.Response(text="ok")

    for method, pattern in (
        ("GET", "/sandbox-doc/{doc_id}/{token}"),
        ("GET", "/api/artifact-downloads/{doc_id}"),
        ("GET", "/api/artifacts/{slug}"),
        ("GET", "/api/ws"),
        ("GET", "/api/file-raw"),
        ("GET", "/api/theme/{slug}/overlay/{id}"),
        ("GET", "/api/theme/{slug}/assets/{path:.+}"),
        ("GET", "/api/sessions"),
        ("GET", "/"),
        ("GET", "/{name}"),
    ):
        app.router.add_route(method, pattern, _ok)
    app.router.add_route("*", "/instance-pane/{tail:.*}", mod.api_instance_pane_relay)
    app.router.add_get("/instance-doc/{tail:.*}", doc_mod.api_instance_doc_relay)
    return app, cap, mgr, store


async def _doc_location(client, cap, path=_DOC):
    resp = await client.get(f"/instance-pane/{cap}/{path}", allow_redirects=False)
    assert resp.status == 302
    return resp, resp.headers["Location"]


@pytest.mark.asyncio
async def test_a_document_is_redirected_off_the_pane_capability(tmp_path, monkeypatch):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        resp, location = await _doc_location(client, cap)
        assert location.startswith("/instance-doc/") and location.endswith("/" + _DOC)
        assert cap not in location, "the document's own URL must not carry the pane capability"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert mgr.calls == [], "the redirect itself forwards nothing"


@pytest.mark.asyncio
async def test_the_document_loads_opaque_with_no_referrer(tmp_path, monkeypatch):
    upstream = _FakeUpstream(
        headers={"Content-Type": "text/html", "Content-Security-Policy": _REMOTE_DOC_CSP},
        chunks=(b"<p>doc</p>",),
    )
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        doc = await client.get(location)
        assert doc.status == 200
        assert await doc.read() == b"<p>doc</p>"
        assert cap not in str(doc.url)
        csp = doc.headers["Content-Security-Policy"]
        assert csp.startswith("sandbox allow-scripts") and "allow-same-origin" not in csp
        assert "frame-ancestors" not in csp and "connect-src 'none'" in csp
        assert doc.headers["Referrer-Policy"] == "no-referrer"
        assert "Access-Control-Allow-Origin" not in doc.headers
    assert mgr.calls[-1][1:3] == ("GET", _DOC)


@pytest.mark.asyncio
async def test_a_document_is_credential_masked_and_an_oversized_one_refused(tmp_path, monkeypatch):
    from kiro_crew.dashboard import instance_pane_body_redaction as scan
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    upstream = _FakeUpstream(
        headers={"Content-Type": "text/html"}, chunks=(f"<p>{secret}</p>".encode(),)
    )
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        doc = await client.get(location)
        assert doc.status == 200
        body = await doc.read()
        assert secret.encode() not in body and body.startswith(b"<p>")
        assert doc.headers["Referrer-Policy"] == "no-referrer"

    upstream = _FakeUpstream(headers={"Content-Type": "text/html"}, chunks=(b"x" * 64,))
    monkeypatch.setattr(scan, "SCAN_MAX_BYTES", 16)
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        doc = await client.get(location)
        assert doc.status == 502


@pytest.mark.asyncio
@pytest.mark.parametrize(("ctype", "want"), [("text/plain", 502), ("image/png", 206)])
async def test_a_document_range_is_refused_when_scanned(tmp_path, monkeypatch, ctype, want):
    from kiro_crew.testing.synthetic_credentials import github_classic

    # Half a token: the pass changes nothing, yet the next slice holds the rest.
    half = github_classic()[:20].encode()
    upstream = _FakeUpstream(status=206, headers={"Content-Type": ctype}, chunks=(half,))
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        doc = await client.get(location)
        assert doc.status == want


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["api/artifacts/x", "api/ws", "sandbox-doc/d2/t2", ""])
async def test_a_doc_capability_reaches_nothing_but_its_document(tmp_path, monkeypatch, other):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        doc_cap = location.split("/")[2]
        resp = await client.get(f"/instance-doc/{doc_cap}/{other}")
        assert resp.status == 404
        query = await client.get(location + "?extra=1")
        assert query.status == 404, "a different query is a different document"
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_a_doc_capability_opens_no_websocket(tmp_path, monkeypatch):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        with pytest.raises(Exception):
            await client.ws_connect(location, headers={"Origin": "null"})
    assert mgr.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
async def test_a_doc_capability_refuses_every_method_but_get(tmp_path, monkeypatch, method):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        resp = await client.request(method, location, headers={"Origin": "null"})
        assert resp.status == 405
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_a_doc_capability_expires_and_dies_with_its_pane(tmp_path, monkeypatch):
    app, cap, mgr, store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _resp, location = await _doc_location(client, cap)
        for entry in store.docs._by_hash.values():
            entry.expires_at = 0.0
        assert (await client.get(location)).status == 404
        _resp, location = await _doc_location(client, cap)
        store._by_hash.clear()  # the pane capability is revoked
        assert (await client.get(location)).status == 404
    assert mgr.calls == []


@pytest.mark.parametrize(
    ("outlived", "reason"),
    [("doc", "unknown or expired"), ("pane", "pane capability gone")],
)
def test_a_doc_capability_is_judged_on_the_clock_read_after_the_peer_read(
    tmp_path, monkeypatch, outlived, reason
):
    """The host slept past the doc capability, or past the pane capability it was minted
    under, while the peer was read: both were live before that await."""
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import instance_pane_doc_relay as doc_mod
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard.instance_pane_doc_capability import DOC_CAPABILITY_TTL_SECS
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    _enable(tmp_path, monkeypatch, pane_relay=True)
    store = store_mod.PaneCapabilityStore()
    pane = store.mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        pane_slot="",
        peer="ip:127.0.0.1",
    )
    # For "pane" the doc capability is minted late enough in the pane's life to outlive it.
    sleep = DOC_CAPABILITY_TTL_SECS
    if outlived == "pane":
        sleep = DOC_CAPABILITY_TTL_SECS // 2
        clock.advance(store_mod.CAPABILITY_TTL_SECS - sleep)
    doc = store.docs.mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        peer="ip:127.0.0.1",
        pane_capability=pane,
        path=_DOC,
        query="",
    )
    req = _FakeReq(_state_with(_FakeMgr()), raw_path=f"/instance-doc/{doc}/{_DOC}")
    req.rel_url = types.SimpleNamespace(raw_query_string="")
    req.app[store_mod.PANE_CAPABILITY_STORE_KEY] = store

    async def _peer_read_while_the_host_sleeps(_request):
        clock.advance(sleep)
        return "ip:127.0.0.1"

    monkeypatch.setattr(doc_mod, "_mint_peer_key", _peer_read_while_the_host_sleeps)
    assert asyncio.run(doc_mod._valid_doc(req, doc)) == (None, reason)


def test_the_doc_csp_is_always_opaque():
    from kiro_crew.dashboard.instance_pane_doc_relay import doc_csp

    assert doc_csp(None).startswith("sandbox allow-scripts")
    assert "allow-same-origin" not in doc_csp("sandbox allow-same-origin allow-scripts")
    assert doc_csp("default-src 'none'; frame-ancestors 'self'") == (
        "sandbox allow-scripts allow-popups allow-modals allow-downloads; default-src 'none'"
    )


def test_the_doc_csp_keeps_every_policy_of_a_multi_policy_header():
    # A remote crew on an older release serves a stashed MCP App with the
    # dashboard's own policy as a second one; a split on ';' alone would let the
    # dropped frame-ancestors swallow the second policy's first directive.
    from kiro_crew.dashboard.instance_pane_doc_relay import doc_csp

    out = doc_csp(
        "sandbox allow-scripts allow-forms; connect-src https://esm.sh; frame-ancestors 'self', "
        "default-src 'self'; connect-src 'self' https://esm.sh; frame-ancestors 'none'"
    )
    assert out == (
        "sandbox allow-scripts allow-forms; connect-src https://esm.sh, "
        "default-src 'self'; connect-src 'self' https://esm.sh"
    )


class _EndlessUpstream:
    """A remote stream that sends one chunk, then waits for bytes that never come."""

    status = 200
    headers = {"Content-Type": "text/event-stream"}

    def __init__(self) -> None:
        async def _iter(_n):
            yield b"first"
            await asyncio.Event().wait()

        self.content = types.SimpleNamespace(iter_chunked=_iter)


@pytest.mark.asyncio
async def test_a_stream_ends_when_its_capability_is_revoked(tmp_path, monkeypatch):
    # A watch or event stream is bound to the capability that opened it, like a
    # WebSocket: the recheck runs while the pump waits for upstream bytes.
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    monkeypatch.setattr(
        mod, "_WS_AUTH_RECHECK_SECS", 0.05
    )  # flake-ok: shortens the production recheck cadence; the test awaits the stream end
    app, cap, _mgr, store = _doc_app(tmp_path, monkeypatch, upstream=_EndlessUpstream())
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/api/artifacts/x", headers={"Origin": "null"})
        assert await resp.content.readany() == b"first"
        store._by_hash.clear()
        try:
            # The connection is closed under the client; bounded so a stream that
            # keeps going fails the test instead of hanging it.
            await asyncio.wait_for(resp.read(), 5)  # flake-ok: bounded, the close must arrive
        except asyncio.TimeoutError:
            pytest.fail("the stream outlived its capability")
        except aiohttp.ClientError:
            pass  # the closed connection: the expected end


@pytest.mark.asyncio
@pytest.mark.parametrize("through_doc", [False, True], ids=["pane", "doc"])
async def test_an_open_stream_ends_when_the_relay_is_turned_off(tmp_path, monkeypatch, through_doc):
    # Turning instances.pane_relay off ends a relay already streaming, on the pane
    # capability and on a doc capability alike: both watchdogs re-read the setting.
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    monkeypatch.setattr(
        mod, "_WS_AUTH_RECHECK_SECS", 0.05
    )  # flake-ok: shortens the production recheck cadence; the test awaits the stream end
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=_EndlessUpstream())
    async with TestClient(TestServer(app)) as client:
        if through_doc:
            _resp, url = await _doc_location(client, cap)
            resp = await client.get(url)
        else:
            resp = await client.get(
                f"/instance-pane/{cap}/api/artifacts/x", headers={"Origin": "null"}
            )
        assert await resp.content.readany() == b"first"
        _enable(tmp_path, monkeypatch, pane_relay=False)
        try:
            await asyncio.wait_for(resp.read(), 5)  # flake-ok: bounded, the close must arrive
        except asyncio.TimeoutError:
            pytest.fail("the stream outlived the relay setting")
        except aiohttp.ClientError:
            pass  # the closed connection: the expected end


_SVG_CSP = "script-src 'none'; style-src 'unsafe-inline'"


@pytest.mark.asyncio
async def test_any_non_shell_document_load_leaves_the_pane_capability(tmp_path, monkeypatch):
    # An SVG from file-raw opened in a frame or a tab is a document whose script
    # could read its URL: the browser says so with Sec-Fetch-Dest, and the relay
    # hands it to a doc capability like a sandbox doc.
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        for dest in ("iframe", "document"):
            resp = await client.get(
                f"/instance-pane/{cap}/api/file-raw?path=a.svg",
                headers={"Sec-Fetch-Dest": dest},
                allow_redirects=False,
            )
            assert resp.status == 302, dest
            location = resp.headers["Location"]
            assert location.startswith("/instance-doc/") and cap not in location
            assert location.endswith("/api/file-raw?path=a.svg")
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_a_subresource_load_keeps_the_remote_policy_as_a_second_csp(tmp_path, monkeypatch):
    upstream = _FakeUpstream(
        headers={"Content-Type": "image/svg+xml", "Content-Security-Policy": _SVG_CSP},
        chunks=(b"<svg/>",),
    )
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/file-raw?path=a.svg", headers={"Sec-Fetch-Dest": "image"}
        )
        assert resp.status == 200
        policies = [p.strip() for p in resp.headers["Content-Security-Policy"].split(",")]
        assert policies[0].startswith("sandbox allow-scripts")
        assert policies[1] == _SVG_CSP, "the remote's own policy must still bind"


@pytest.mark.asyncio
async def test_the_pane_document_itself_stays_on_the_pane_capability(tmp_path, monkeypatch):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        for path in ("", "chat", "popout/chat/s1"):
            resp = await client.get(
                f"/instance-pane/{cap}/{path}",
                headers={"Sec-Fetch-Dest": "iframe"},
                allow_redirects=False,
            )
            assert resp.status == 200, path
    # A nested client-side route (a popout) has no server route; it is the shell.
    assert [c[2] for c in mgr.calls] == ["", "chat", "popout/chat/s1"]


@pytest.mark.asyncio
async def test_a_theme_page_loads_its_own_theme_assets_and_nothing_else(tmp_path, monkeypatch):
    # A theme overlay is a document (loaded through a doc capability), and its CSP
    # lets it play media from its own theme (`media-src 'self'`, a relative
    # `../assets/...`). Those resolve under the doc capability's prefix, so the doc
    # capability covers that one theme's asset folder too: inert data, never another
    # theme's assets, an API route, or a second overlay.
    from aiohttp import web

    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)

    async def _ok(_request):
        return web.Response(text="ok")

    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/theme/neon/overlay/rain",
            headers={"Sec-Fetch-Dest": "iframe"},
            allow_redirects=False,
        )
        assert resp.status == 302
        base = resp.headers["Location"].rsplit("/overlay/", 1)[0]
        assert (await client.get(base + "/assets/audio/rain.mp3")).status == 200
        doc_prefix = base.split("/api/theme/", 1)[0]
        for other in (
            "/api/theme/other/assets/a.mp3",
            "/api/sessions",
            "/api/theme/neon/overlay/b",
        ):
            assert (await client.get(doc_prefix + other)).status == 404, other
    assert [c[2] for c in mgr.calls] == ["api/theme/neon/assets/audio/rain.mp3"]


@pytest.mark.asyncio
async def test_an_escaped_hash_in_the_query_survives_the_redirect(tmp_path, monkeypatch):
    # `C# guide.pdf`: the decoded query would turn `%23` into a fragment marker.
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/file-raw?path=C%23%20guide.pdf",
            headers={"Sec-Fetch-Dest": "iframe"},
            allow_redirects=False,
        )
        location = resp.headers["Location"]
        assert location.endswith("?path=C%23%20guide.pdf")
        assert (await client.get(location)).status == 200
    assert mgr.calls[-1][3] == [("path", "C# guide.pdf")]


def test_the_doc_store_is_bounded():
    from kiro_crew.dashboard.instance_pane_doc_capability import (
        DOC_CAPABILITY_MAX,
        DocCapabilityStore,
    )

    store = DocCapabilityStore()
    first = store.mint(
        instance_id="i",
        forward_generation=1.0,
        forward_port=1,
        peer="p",
        pane_capability="c",
        path="sandbox-doc/a/b",
        query="",
        now=0.0,
    )
    for n in range(DOC_CAPABILITY_MAX):
        store.mint(
            instance_id="i",
            forward_generation=1.0,
            forward_port=1,
            peer="p",
            pane_capability="c",
            path=f"sandbox-doc/{n}/b",
            query="",
            now=0.0,
        )
    assert len(store) == DOC_CAPABILITY_MAX
    assert store.lookup(first, now=0.0) is None, "the oldest is dropped first"


@pytest.mark.asyncio
async def test_an_overlong_document_path_is_refused(tmp_path, monkeypatch):
    from kiro_crew.dashboard.instance_pane_doc_capability import DOC_PATH_MAX_CHARS

    app, cap, _mgr, store = _doc_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/artifact-downloads/x?q={'a' * DOC_PATH_MAX_CHARS}",
            allow_redirects=False,
        )
        assert resp.status == 404
    assert len(store.docs) == 0


def test_every_app_header_the_relay_admits_also_reaches_the_remote():
    # The opaque pane's preflight is answered with _APP_REQUEST_HEADERS, and the
    # peer forwards only _CALLER_FORWARDABLE_HEADERS. A header in the first and
    # not the second passes the browser and is then silently dropped (a change
    # card's X-Card-* attribution was).
    from kiro_crew.dashboard.instance_pane_relay_route import (
        _APP_REQUEST_HEADERS,
        _PREFLIGHT_ALLOW_HEADERS,
    )
    from kiro_crew.instances.ssh_tunnel_manager_peer import _CALLER_FORWARDABLE_HEADERS

    assert {h.lower() for h in _APP_REQUEST_HEADERS} <= _CALLER_FORWARDABLE_HEADERS
    for name in ("X-Card-Id", "X-Card-Revision", "X-Card-Op", "X-Card-Step"):
        assert name in _PREFLIGHT_ALLOW_HEADERS


def test_every_request_header_the_spa_sends_passes_the_opaque_preflight():
    # Every custom `X-...` request header the SPA writes must be admitted by the
    # pane's preflight, or the browser blocks that request before it is relayed
    # (a guided creation's X-Guide-Id, Delete all's X-Kirocrew-Confirm were).
    import re
    from pathlib import Path

    from kiro_crew.dashboard.instance_pane_relay_route import _APP_REQUEST_HEADERS

    src = Path(__file__).resolve().parent.parent / "website" / "src"
    sent: set[str] = set()
    pattern = re.compile(
        r"""['"](X-[A-Za-z0-9-]+)['"]\s*:|headers\.(?:set|append)\(['"](X-[A-Za-z0-9-]+)"""
    )
    for path in src.rglob("*.ts*"):
        if ".test." in path.name:
            continue
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            sent.add(match.group(1) or match.group(2))
    assert "X-Session-Key" in sent, "the SPA header reader found nothing"
    admitted = {h.lower() for h in _APP_REQUEST_HEADERS}
    missing = sorted(h for h in sent if h.lower() not in admitted)
    assert missing == [], f"SPA request headers the pane preflight refuses: {missing}"


def test_the_pane_csp_names_one_scheme_behind_a_proxy_chain():
    # `X-Forwarded-Proto: https, http` from a proxy chain must not reach the CSP:
    # a comma there splits it into two policies and blocks the pane's own API.
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.instance_pane_relay_route import _prefix_origin

    request = make_mocked_request(
        "GET", "/", headers={"Host": "hub.example", "X-Forwarded-Proto": "https, http"}
    )
    origin = _prefix_origin(request, "cap1")
    assert "," not in origin
    assert origin.startswith(("https://hub.example/", "http://hub.example/"))


def test_a_relayed_stylesheet_keeps_its_root_urls_under_the_prefix():
    from kiro_crew.dashboard.instance_pane_shell_rewrite import rewrite_pane_css

    css = (
        "@font-face{src:url('/fonts/od/OD.woff2')}"
        ".a{background:url(/assets/x.png)}"
        '.b{background:url("//cdn.example/y.png")}'
        ".c{background:url(data:image/png;base64,AA)}"
        ".d{background:url('../assets/z.png')}"
    )
    out = rewrite_pane_css(css, "/instance-pane/CAP/")
    assert "url('/instance-pane/CAP/fonts/od/OD.woff2')" in out
    assert "url(/instance-pane/CAP/assets/x.png)" in out
    assert 'url("//cdn.example/y.png")' in out
    assert "url(data:image/png;base64,AA)" in out
    assert "url('../assets/z.png')" in out


@pytest.mark.asyncio
async def test_a_stylesheet_is_rewritten_through_the_relay(tmp_path, monkeypatch):
    upstream = _FakeUpstream(
        headers={"Content-Type": "text/css"},
        chunks=(b"@font-face{src:url('/fonts/od/OD.woff2')}",),
    )
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/api/file-raw?path=a.css")
        body = (await resp.read()).decode()
        assert f"url('/instance-pane/{cap}/fonts/od/OD.woff2')" in body


def test_the_pane_csp_admits_the_shim_worker_loader():
    # The opaque pane's shim starts a module worker through a `data:` loader
    # (website/src/lib/opaqueOriginShim.ts); the pane CSP must admit it.
    from kiro_crew.dashboard.instance_pane_relay_route import pane_csp

    csp = pane_csp("https://hub.example/instance-pane/CAP/")
    worker = [d for d in csp.split("; ") if d.startswith("worker-src ")]
    assert worker and "data:" in worker[0].split()


def test_every_response_header_the_spa_reads_reaches_the_opaque_pane():
    # A relayed pane reads a relay response cross-origin, so a header the SPA reads
    # must be both forwarded and exposed; a dropped X-Truncated lets an editor save
    # the read prefix over the whole file.
    import re
    from pathlib import Path

    from kiro_crew.dashboard.instance_pane_relay_route import (
        _APP_RESPONSE_HEADERS,
        _RELAY_RESP_ALLOW_HEADERS,
    )

    src = Path(__file__).resolve().parents[1] / "website" / "src"
    read = set()
    for path in src.rglob("*.ts*"):
        if ".test." in path.name or "test" in path.relative_to(src).parts[:-1]:
            continue
        names = {
            name.lower()
            for name in re.findall(
                r"headers\.get\(['\"]([A-Za-z0-9-]+)['\"]\)",
                path.read_text(encoding="utf-8"),
            )
        }
        # The dashboard starts no window read from a relayed pane: ``useFilePeek``
        # is off under ``isRelayedPane()``, pinned by
        # website/src/test/MarkdownRenderer.filePeek.test.tsx. The remote serves any
        # other relayed window read whole without these headers, so the pane never
        # needs them; a second reader of either header still fails here.
        if path.relative_to(src).as_posix() == "components/markdown/filePeekRead.ts":
            names -= {"x-line-start", "x-window-truncated"}
        read.update(names)
    # Not relay concerns: CORS-safelisted, the hub's own relay-client error, and a
    # header read off a direct fetch to another origin.
    read -= {"content-type", "x-kiro-relay-error", "access-control-allow-origin"}
    assert read, "found no headers.get sites"
    missing = sorted(read - _RELAY_RESP_ALLOW_HEADERS)
    unexposed = sorted(read - {h.lower() for h in _APP_RESPONSE_HEADERS})
    assert missing == [] and unexposed == [], (missing, unexposed)


@pytest.mark.asyncio
async def test_a_file_read_keeps_its_truncation_mark_through_the_relay(tmp_path, monkeypatch):
    upstream = _FakeUpstream(
        headers={"Content-Type": "text/plain", "X-Truncated": "1", "X-Redacted": "1"},
        chunks=(b"partial",),
    )
    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch, upstream=upstream)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/api/file-raw?path=a.txt")
        assert resp.headers.get("X-Truncated") == "1"
        assert "X-Truncated" in resp.headers.get("Access-Control-Expose-Headers", "")


def test_the_relay_frame_sandbox_matches_the_pane_csp_sandbox():
    # The SPA mounts a relayed pane with a `sandbox` attribute naming exactly the
    # grants of the relay's own CSP sandbox, so a response that lost its CSP still
    # cannot run on the hub origin, and the frame grants nothing the CSP does not.
    import re
    from pathlib import Path

    from kiro_crew.dashboard.instance_pane_relay_route import pane_csp

    src = (
        Path(__file__).resolve().parent.parent
        / "website"
        / "src"
        / "utils"
        / "instancePaneRelayUrl.ts"
    ).read_text(encoding="utf-8")
    match = re.search(r"RELAY_PANE_SANDBOX = '([^']+)'", src)
    assert match, "RELAY_PANE_SANDBOX not found"
    frame_flags = set(match.group(1).split())
    csp_sandbox = pane_csp("https://hub.example/instance-pane/c/").split(";", 1)[0].split()
    assert csp_sandbox[0] == "sandbox"
    assert frame_flags == set(csp_sandbox[1:])
    assert "allow-same-origin" not in frame_flags


def test_a_relayed_request_never_takes_the_owner_redaction_bypass(monkeypatch):
    # A relayed pane presents the owner's session for a capability holder. The
    # relay marks every request it forwards, the peer forwards the marker, and
    # the remote's owner-view seam reads such a request as no owner view, so a
    # file read stays credential-redacted even with the owner's switch off.
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import owner_identity
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
    from kiro_crew.dashboard.instance_pane_relay_route import _relay_forwarded_header
    from kiro_crew.instances.ssh_tunnel_manager_peer import _CALLER_FORWARDABLE_HEADERS

    assert _relay_forwarded_header()[PANE_RELAY_MARKER]
    assert PANE_RELAY_MARKER.lower() in _CALLER_FORWARDABLE_HEADERS
    monkeypatch.setattr(owner_identity, "is_host_owner_dashboard_request", lambda request: True)
    owner = make_mocked_request("GET", "/api/file-read")
    relayed = make_mocked_request("GET", "/api/file-read", headers={PANE_RELAY_MARKER: "1"})
    assert owner_identity.owner_view_for_request(owner) is True
    assert owner_identity.owner_view_for_request(relayed) is False


def test_every_unredacted_disclosure_site_reads_a_relayed_request_as_no_owner(monkeypatch):
    # The class behind the owner-view bypass: every site that decides "the owner
    # sees it unredacted" asks the one seam, owner_view_for_request, which reads a
    # request the relay forwarded as no owner view.
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew import redaction_seams
    from kiro_crew.dashboard import owner_identity, redaction_audience
    from kiro_crew.dashboard.file_api import outbox
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    monkeypatch.setattr(owner_identity, "is_host_owner_dashboard_request", lambda request: True)
    owner = make_mocked_request("GET", "/api/outbox/x")
    relayed = make_mocked_request("GET", "/api/outbox/x", headers={PANE_RELAY_MARKER: "1"})
    assert redaction_audience.request_audience(owner) == redaction_seams.OWNER_DASHBOARD
    assert redaction_audience.request_audience(relayed) == redaction_seams.NON_OWNER
    assert outbox._caller_is_owner(owner) is True
    assert outbox._caller_is_owner(relayed) is False


def test_browser_facing_pane_urls_keep_the_public_mount():
    # Behind a prefix-stripping proxy the hub never sees `/proxy/kirocrew`, so the
    # mount comes from `dashboard.url`; every URL handed to the browser keeps it.
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.instance_pane_relay_route import _pane_prefix, _prefix_origin

    app = web.Application()
    app["dashboard_url"] = "https://hub.example/proxy/kirocrew"
    request = make_mocked_request("GET", "/", headers={"Host": "hub.example"}, app=app)
    assert _pane_prefix(request, "cap1") == "/proxy/kirocrew/instance-pane/cap1/"
    assert _prefix_origin(request, "cap1").endswith(
        "://hub.example/proxy/kirocrew/instance-pane/cap1/"
    )
    root = make_mocked_request("GET", "/", headers={"Host": "hub.example"}, app=web.Application())
    assert _pane_prefix(root, "cap1") == "/instance-pane/cap1/"


async def _pane_scopes(
    tmp_path, monkeypatch, dashboard_url, headers, *, allowed=None
) -> list[list[str]]:
    """The connect-src and form-action sources of a relayed pane's response, with
    the capability written as CAP. The live origin set is *allowed*, or by default
    holds the ``dashboard_url`` origin, as at start."""
    from kiro_crew.dashboard.urls import dashboard_origin

    app, cap, _mgr, _store = _doc_app(tmp_path, monkeypatch)
    app["dashboard_url"] = dashboard_url
    app["allowed_origins"] = allowed or {dashboard_origin(dashboard_url)}
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/", headers=headers)
        assert resp.status == 200
        policy = resp.headers["Content-Security-Policy"].split(",")[0].replace(cap, "CAP")
    directives = {d.split()[0]: d.split()[1:] for d in policy.split("; ")}
    return [directives["connect-src"], directives["form-action"]]


_LOCAL_SOURCES = [
    "https://localhost:5476/instance-pane/CAP/",
    "wss://localhost:5476/instance-pane/CAP/",
]
_PUBLIC_SOURCES = [
    "https://hub.example/instance-pane/CAP/",
    "wss://hub.example/instance-pane/CAP/",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("forwarded_host", [None, "hub.example", "evil.example"])
async def test_the_pane_csp_names_the_public_origin_when_a_proxy_rewrites_host(
    tmp_path, monkeypatch, forwarded_host
):
    # The proxy sends `Host: localhost:<port>`; the browser is on `dashboard.url`.
    # Both origins are named, and X-Forwarded-Host never changes the policy.
    headers = {"Host": "localhost:5476", "X-Forwarded-Proto": "https"}
    if forwarded_host:
        headers["X-Forwarded-Host"] = forwarded_host
    scopes = await _pane_scopes(tmp_path, monkeypatch, "https://hub.example", headers)
    assert scopes == [_LOCAL_SOURCES + _PUBLIC_SOURCES] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dashboard_url", "host", "expected"),
    [
        ("", "localhost:5476", _LOCAL_SOURCES),
        ("https://hub.example", "hub.example", _PUBLIC_SOURCES),
        # Not one plain CSP source: a wildcard, or a character that ends one.
        ("https://*.example", "localhost:5476", _LOCAL_SOURCES),
        ("https://a.example; script-src *", "localhost:5476", _LOCAL_SOURCES),
        ("https://a.example,b.example", "localhost:5476", _LOCAL_SOURCES),
    ],
)
async def test_the_pane_csp_adds_no_origin_beyond_a_plain_differing_dashboard_url(
    tmp_path, monkeypatch, dashboard_url, host, expected
):
    headers = {
        "Host": host,
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "evil.example",
    }
    scopes = await _pane_scopes(tmp_path, monkeypatch, dashboard_url, headers)
    assert scopes == [expected] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("dashboard_url", ["https://hub.example", "https://bücher.example"])
async def test_the_pane_csp_drops_a_dashboard_url_origin_governance_withdrew(
    tmp_path, monkeypatch, dashboard_url
):
    headers = {"Host": "localhost:5476", "X-Forwarded-Proto": "https"}
    scopes = await _pane_scopes(
        tmp_path, monkeypatch, dashboard_url, headers, allowed={"https://other.example"}
    )
    assert scopes == [_LOCAL_SOURCES] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed_as_ascii", [False, True])
@pytest.mark.parametrize(
    ("host", "ascii_host"),
    [("bücher.example", "xn--bcher-kva.example"), ("faß.example", "xn--fa-hia.example")],
)
async def test_the_pane_csp_names_an_international_dashboard_url_as_a_browser_does(
    tmp_path, monkeypatch, host, ascii_host, allowed_as_ascii
):
    headers = {"Host": "localhost:5476", "X-Forwarded-Proto": "https"}
    allowed = {f"https://{ascii_host if allowed_as_ascii else host}:8443"}
    scopes = await _pane_scopes(
        tmp_path, monkeypatch, f"https://{host}:8443", headers, allowed=allowed
    )
    public = [f"{s}://{ascii_host}:8443/instance-pane/CAP/" for s in ("https", "wss")]
    assert scopes == [_LOCAL_SOURCES + public] * 2


@pytest.mark.asyncio
async def test_a_document_redirect_keeps_the_public_mount(tmp_path, monkeypatch):
    app, cap, mgr, _store = _doc_app(tmp_path, monkeypatch)
    app["dashboard_url"] = "https://hub.example/proxy/kirocrew"
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/file-raw?path=a.svg",
            headers={"Sec-Fetch-Dest": "document"},
            allow_redirects=False,
        )
        assert resp.status == 302
        assert resp.headers["Location"].startswith("/proxy/kirocrew/instance-doc/")
    assert mgr.calls == []
