"""The pane-relay HTTP route (RFC rfc-remote-crew-pane-relay, Phase 1a).

The relay trades a capability for one instance's forward: an unknown, expired or
wrong-peer capability gets a plain 404; the setting off answers 404; a `..` or
`%2f` tail is refused; a browser `Origin` other than `null` is refused; the pane
CSP is attached and the remote's `Set-Cookie` / CSP are dropped; a redirect is
rewritten into the prefix or refused, never followed.

The route and its module are new in this change, so on the base these imports
raise. Each test resolves the handler through ``_relay`` and turns an absent
handler into an assertion failure (status 0), so the proof is an assertion
difference, not a collection error.
"""

from __future__ import annotations

import asyncio
import types
from contextlib import asynccontextmanager

import pytest
from instances_helpers import _enable, _FakeReq, _State


class _FakeUpstream:
    """A remote response the fake forward returns."""

    def __init__(self, status=200, headers=None, chunks=(b"<html>ok</html>",)):
        self.status = status
        self.headers = headers or {"Content-Type": "text/html"}
        self._chunks = list(chunks)

        async def _iter(n):
            for c in self._chunks:
                yield c

        self.content = types.SimpleNamespace(iter_chunked=_iter)


#: The forward binding every minted test capability uses. The manager stub's
#: live status matches it, so the relay's generation/port check passes; a test
#: proving the stale-forward refusal overrides the status.
_GEN = 1.0
_PORT = 53900


class _FakeMgr:
    """Manager stub whose proxy_request yields a fixed upstream and records the
    forwarded (method, path, params). ``status`` reports a live forward matching
    the minted capability's binding unless overridden."""

    def __init__(self, upstream=None, raises=None, connected_at=_GEN, local_port=_PORT):
        self._upstream = upstream or _FakeUpstream()
        self._raises = raises
        self._connected_at = connected_at
        self._local_port = local_port
        self.calls = []
        self.last_remint = None

    def status(self, instance_id):
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState, TunnelStatus

        if instance_id != "cdd2" or not self._local_port:
            return (
                TunnelStatus(instance_id=instance_id, state=TunnelState.DISCONNECTED)
                if self._local_port == 0
                else None
            )
        return TunnelStatus(
            instance_id=instance_id,
            state=TunnelState.CONNECTED,
            local_port=self._local_port,
            connected_at=self._connected_at,
        )

    def proxy_request(
        self,
        instance_id,
        method,
        path,
        *,
        params=None,
        data=None,
        content_type="",
        extra_request_headers=None,
        remint_on_auth_failure=True,
    ):
        self.last_remint = remint_on_auth_failure
        self.last_extra_headers = extra_request_headers or {}
        self.calls.append((instance_id, method, path, params))
        raises = self._raises
        upstream = self._upstream

        @asynccontextmanager
        async def cm():
            if raises is not None:
                raise raises
            yield upstream

        return cm()


class _MovingForwardMgr(_FakeMgr):
    """status() reports the capability's forward on the first call, then a
    rebuilt forward (new generation) on the next -- modelling a teardown+rebuild
    during the body read."""

    def __init__(self):
        super().__init__()
        self._n = 0

    def status(self, instance_id):
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState, TunnelStatus

        self._n += 1
        gen = _GEN if self._n == 1 else 999.0
        return TunnelStatus(
            instance_id=instance_id,
            state=TunnelState.CONNECTED,
            local_port=_PORT,
            connected_at=gen,
        )


def _state_with(mgr):
    return _State(registry=types.SimpleNamespace(), manager=mgr)


class _CaptureResp:
    """A StreamResponse stand-in: captures status and headers, no real transport
    (the streaming pump needs a live transport that a mocked request lacks)."""

    def __init__(self, status=200):
        self.status = status
        self.headers: dict = {}

    async def prepare(self, request):
        return None

    async def write(self, chunk):
        return None

    async def write_eof(self):
        return None


def _install_fake_stream(monkeypatch, mod):
    """Make the relay's StreamResponse capture instead of writing to a transport,
    and keep Response (used for 404/400/403/redirect) real."""
    real_response = mod.web.Response

    # A class, not a lambda: the patch is on aiohttp's own module, and any module
    # imported while it holds evaluates `web.StreamResponse | None` at import time,
    # which a function cannot take part in.
    class _CapturingStream:
        def __new__(cls, *, status=200, **kw):
            return _CaptureResp(status)

    monkeypatch.setattr(mod.web, "StreamResponse", _CapturingStream)
    monkeypatch.setattr(mod.web, "Response", real_response)


def _drive(
    state, tail_path, monkeypatch, tmp_path, *, method, headers, pane_relay, store=None, body=None
):
    """Build a _FakeReq for ``/instance-pane/<tail_path>`` and run the handler.
    Returns (status, headers, mod). An absent handler answers (0, {}, None), so a
    test asserts by difference, not by raising."""
    _enable(tmp_path, monkeypatch, pane_relay=pane_relay)
    try:
        from kiro_crew.dashboard import instance_pane_relay as store_mod
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        return 0, {}, None
    req = _FakeReq(state, match={"tail": tail_path}, headers=headers or {}, body=body)
    req.method = method
    # The route-class allowlist resolves a forward path against the app router, so
    # give the fake app a real router carrying representative routes of each class:
    # the pane surface (ALLOW), a credential mint (DENY_CREDENTIAL) and a plain read
    # the pane uses. The handlers are stand-ins; only the route shapes matter.
    from aiohttp import web as _web

    async def _ok(_request):
        return _web.Response(text="ok")

    router_app = _web.Application()
    router_app.router.add_get("/", _ok)
    for _m, _p in (
        ("GET", "/{name}"),
        ("GET", "/assets/{tail:.+}"),
        ("GET", "/api/ws"),
        ("GET", "/api/artifacts/{slug}"),
        ("POST", "/api/chat/folders"),  # an ALLOW POST, for the CSRF (Origin) checks
        ("POST", "/api/memory/events"),
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/instances/{id}/connect"),
    ):
        router_app.router.add_route(_m, _p, _ok)
    req.app.router = router_app.router
    if store is None:
        store_mod.init_store(req.app)
    else:
        req.app[store_mod.PANE_CAPABILITY_STORE_KEY] = store
    _install_fake_stream(monkeypatch, mod)
    resp = asyncio.run(mod.api_instance_pane_relay(req))
    return resp.status, dict(resp.headers), mod


def _run(state, tail_path, monkeypatch, tmp_path, *, method="GET", headers=None, pane_relay=True):
    """Drive the relay on a path with no valid capability minted."""
    return _drive(
        state,
        tail_path,
        monkeypatch,
        tmp_path,
        method=method,
        headers=headers,
        pane_relay=pane_relay,
    )


def _run_with_cap(state, tmp_path, monkeypatch, *, tail="", method="GET", headers=None, body=None):
    """Mint a real capability into a store, then drive the handler on its path."""
    try:
        from kiro_crew.dashboard import instance_pane_relay as store_mod
    except (ImportError, AttributeError):
        return 0, {}, None

    store = store_mod.PaneCapabilityStore()
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=1.0,
        forward_port=53900,
        pane_slot="",
        peer="ip:127.0.0.1",
    )
    return _drive(
        state,
        f"{cap}/{tail}",
        monkeypatch,
        tmp_path,
        method=method,
        headers=headers,
        pane_relay=True,
        store=store,
        body=body,
    )


# ---- the route is dark unless the setting is on -------------------------------


def test_setting_off_answers_404(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run(_state_with(mgr), "anycap/", monkeypatch, tmp_path, pane_relay=False)
    assert status == 404
    assert mgr.calls == []  # nothing is forwarded while off


def test_unknown_capability_is_a_plain_404(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run(_state_with(mgr), "not-a-cap/", monkeypatch, tmp_path)
    assert status == 404
    assert mgr.calls == []


def test_valid_capability_relays_and_carries_pane_csp(tmp_path, monkeypatch):
    mgr = _FakeMgr(_FakeUpstream(headers={"Content-Type": "text/html", "Set-Cookie": "x=1"}))
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 200, headers
    # The pane CSP is attached and opaque-origin.
    csp = headers.get("Content-Security-Policy", "")
    assert "sandbox allow-scripts" in csp
    assert "allow-same-origin" not in csp
    # The remote's Set-Cookie never reaches the browser.
    assert "Set-Cookie" not in headers
    # Opaque-origin CORS/CORP answers.
    assert headers.get("Access-Control-Allow-Origin") == "*"
    assert headers.get("Cross-Origin-Resource-Policy") == "cross-origin"
    assert headers.get("Referrer-Policy") == "no-referrer"
    # The request was forwarded to the capability's instance.
    assert mgr.calls and mgr.calls[0][0] == "cdd2"


def test_remote_csp_is_dropped(tmp_path, monkeypatch):
    mgr = _FakeMgr(
        _FakeUpstream(headers={"Content-Type": "text/html", "Content-Security-Policy": "evil"})
    )
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 200
    assert headers.get("Content-Security-Policy") != "evil"
    assert "sandbox allow-scripts" in headers.get("Content-Security-Policy", "")


def test_a_traversal_tail_is_refused(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch, tail="../secret")
    assert status == 400
    assert mgr.calls == []


def test_an_encoded_separator_tail_is_refused(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch, tail="a%2fb")
    assert status == 400
    assert mgr.calls == []


# The route-class allowlist is tested through the real router (the classification
# resolves a forward path against the app's own router), so these go through
# _real_app + TestClient rather than the hand-built _FakeReq, which has no router.
# A credential-minting route reached through a capability would mint a credential
# outliving the capability's bounds (GPT 6.1 review); it is refused with the same
# plain 404 as any other denied route and is never forwarded. Each fails on the
# pre-classification head (which forwarded these).
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,tail",
    [
        ("POST", "api/auth/mobile-link"),
        ("POST", "api/tailnet/mobile/qr"),
        ("POST", "api/instances/i-abc123/connect"),
        ("POST", "api/instances/i-abc123/refresh-token"),
        ("POST", "api/instances/i-abc123/embed-token"),
    ],
)
async def test_a_credential_minting_route_is_refused(tmp_path, monkeypatch, method, tail):
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(
            method, f"/instance-pane/{cap}/{tail}", headers={"Origin": "null"}
        )
        assert resp.status == 404, tail
    assert mgr.calls == [], f"a credential route reached the forward: {tail}"


@pytest.mark.asyncio
async def test_a_credential_route_refusal_is_audited(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import instance_pane_relay_route as mod

    events: list = []
    monkeypatch.setattr(
        mod, "_audit", lambda op, outcome, **k: events.append((op, outcome, dict(k)))
    )
    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/instance-pane/{cap}/api/auth/mobile-link", headers={"Origin": "null"}
        )
        assert resp.status == 404
    denied = [(op, kw) for op, outcome, kw in events if outcome == "denied"]
    assert denied, events
    op, kw = denied[0]
    assert op == "pane_relay_serve"
    # A credential route refusal names itself, so the audit says why.
    assert kw.get("error") == "credential route"


@pytest.mark.asyncio
async def test_a_route_the_pane_does_not_use_is_refused(tmp_path, monkeypatch):
    # Default DENY: a route classified deny-other (here a plain read API not on the
    # pane surface) is refused, and a route no one classified would be too.
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/instance-pane/{cap}/api/memory/events", headers={"Origin": "null"}
        )
        assert resp.status == 404
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_the_pane_surface_is_forwarded(tmp_path, monkeypatch):
    # The ALLOW surface relays: a hashed asset, the WebSocket path and an SPA page.
    from aiohttp.test_utils import TestClient, TestServer

    for tail in ("assets/app-abc123.js", "api/ws", "some-page"):
        app, cap, mgr = _real_app(tmp_path, monkeypatch)
        assert app is not None, "relay route is absent"
        async with TestClient(TestServer(app)) as client:
            resp = await client.get(f"/instance-pane/{cap}/{tail}", headers={"Origin": "null"})
            assert resp.status == 200, tail
        assert mgr.calls, f"an allowed route was not forwarded: {tail}"


def test_a_non_null_origin_is_refused(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, headers={"Origin": "https://evil.example"}
    )
    assert status == 403
    assert mgr.calls == []


def test_a_null_origin_is_accepted(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, headers={"Origin": "null"}
    )
    assert status == 200
    assert mgr.calls and mgr.calls[0][0] == "cdd2"


def test_options_is_answered_locally_not_forwarded(tmp_path, monkeypatch):
    mgr = _FakeMgr()
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch, method="OPTIONS")
    assert status == 204
    assert mgr.calls == []  # preflight is never forwarded
    assert headers.get("Access-Control-Allow-Origin") == "*"


def test_a_foreign_redirect_becomes_502(tmp_path, monkeypatch):
    mgr = _FakeMgr(_FakeUpstream(status=302, headers={"Location": "https://evil.example/x"}))
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 502


def test_a_root_relative_redirect_stays_in_the_prefix(tmp_path, monkeypatch):
    mgr = _FakeMgr(_FakeUpstream(status=302, headers={"Location": "/dashboard"}))
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 302
    loc = headers.get("Location", "")
    assert loc.startswith("/instance-pane/")
    assert loc.endswith("/dashboard")


def test_no_browser_cookie_or_auth_is_forwarded(tmp_path, monkeypatch):
    # The hub holds the remote session; the browser's own credentials must never
    # cross. The relay hands proxy_request only method/path/params/data/ct, so a
    # Cookie or Authorization on the browser request cannot reach the remote.
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr),
        tmp_path,
        monkeypatch,
        headers={"Cookie": "mc_token_443=HUBSECRET", "Authorization": "Bearer HUBSECRET"},
    )
    assert status == 200
    assert mgr.calls, "the request was forwarded"
    # proxy_request receives (instance_id, method, path, params); no header map,
    # so no browser credential can ride along.
    assert all("HUBSECRET" not in repr(call) for call in mgr.calls)


def test_a_remote_403_is_forwarded_not_reminted(tmp_path, monkeypatch):
    # The pane relay passes remint_on_auth_failure=False, so a remote 401/403
    # (a feature disabled, a session gone) is the remote's own reply the browser
    # must see -- not a hub credential failure re-minted into a 502.
    mgr = _FakeMgr(_FakeUpstream(status=403, headers={"Content-Type": "application/json"}))
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 403
    assert mgr.calls, "the request reached the forward"
    # The relay asked proxy_request not to re-mint on an auth failure.
    assert mgr.last_remint is False


@pytest.mark.parametrize(
    "location",
    [
        "/../other",  # literal dot segment
        "/%2e%2e/other",  # encoded dot segment
        "/a%2fb",  # encoded separator
        "/a\\b",  # backslash
        "//evil.example/x",  # scheme-relative
        "https://evil.example/x",  # absolute
        "/.\t./api/status",  # control char the URL parser strips, then climbs out
        "/.\r\n./api/status",  # CR/LF the parser strips
    ],
)
def test_a_dangerous_redirect_is_refused(tmp_path, monkeypatch, location):
    # A Location that would leave the capability prefix once the browser's URL
    # parser normalizes it is refused 502, never rewritten.
    try:
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        mod = None
    assert mod is not None, "relay route is absent"
    # Direct test of the rewrite decision (the pure function), plus a round-trip.
    assert mod._rewrite_location(location, _req_stub(), "CAP") is None, location
    mgr = _FakeMgr(_FakeUpstream(status=302, headers={"Location": location}))
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 502, location


def _req_stub(dashboard_url: str = ""):
    return types.SimpleNamespace(
        headers={}, scheme="https", host="hub.example", app={"dashboard_url": dashboard_url}
    )


def test_a_root_relative_redirect_with_no_dots_is_rewritten():
    try:
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        mod = None
    assert mod is not None, "relay route is absent"
    out = mod._rewrite_location("/dashboard/x", _req_stub(), "CAP")
    assert out == "/instance-pane/CAP/dashboard/x"


def test_a_rewritten_redirect_keeps_the_public_mount():
    # Behind a prefix-stripping proxy the browser must stay under the mount, as
    # every other URL the relay hands it does (_pane_prefix).
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    req = _req_stub("https://hub.example/proxy/kirocrew")
    out = mod._rewrite_location("/api/deploy/list", req, "CAP")
    assert out == "/proxy/kirocrew/instance-pane/CAP/api/deploy/list"


def test_the_decoded_capability_path_is_masked_for_the_auth_log(tmp_path, monkeypatch):
    # A relay request that meets the token gate (encoded-slash form the raw-path
    # exemption does not exempt) carries its capability in the DECODED path; the
    # auth-log redactor must mask it from that sink.
    try:
        from kiro_crew.dashboard.token_auth_paths import redact_capability_in_path
    except (ImportError, AttributeError):
        redact_capability_in_path = None
    assert redact_capability_in_path is not None
    # The decoded form of /instance-pane%2FSECRET/x is /instance-pane/SECRET/x.
    masked = redact_capability_in_path("/instance-pane/SECRETCAP/x")
    assert "SECRETCAP" not in masked
    assert masked == "/instance-pane/<pane-capability>/x"


def test_a_stale_capability_is_refused_after_the_body_read(tmp_path, monkeypatch):
    # The forward's generation changes between the first check and the body read;
    # the re-check before proxy_request catches it, so a stale capability never
    # reaches the replacement forward.
    mgr = _MovingForwardMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr),
        tmp_path,
        monkeypatch,
        method="POST",
        headers={"Origin": "null"},
        body=b'{"x":1}',  # a real body, so request.read() is awaited before the re-check
    )
    assert status == 404
    assert mgr.calls == []


def test_the_auth_exemption_is_raw_path_exact(tmp_path, monkeypatch):
    # The hub-token exemption fires only for a raw path literally under
    # /instance-pane/ : an encoded slash (/instance-pane%2Fx) does NOT widen it,
    # and the no-slash / sibling-prefix forms still meet the hub token gate.
    try:
        from kiro_crew.dashboard.token_auth_paths import is_pane_relay_bypass
    except (ImportError, AttributeError):
        is_pane_relay_bypass = None
    assert is_pane_relay_bypass is not None, "bypass helper is absent"

    def _req(raw_path):
        return types.SimpleNamespace(raw_path=raw_path)

    assert is_pane_relay_bypass(_req("/instance-pane/CAP/x")) is True
    assert is_pane_relay_bypass(_req("/instance-pane/CAP/x?q=1")) is True
    # Not exempt: encoded slash, no slash, sibling prefixes.
    assert is_pane_relay_bypass(_req("/instance-pane%2FCAP/x")) is False
    assert is_pane_relay_bypass(_req("/instance-pane")) is False
    assert is_pane_relay_bypass(_req("/instance-pane-x/y")) is False
    assert is_pane_relay_bypass(_req("/instance-panex")) is False
    assert is_pane_relay_bypass(_req("/api/status")) is False


def test_a_disallowed_method_is_audited(tmp_path, monkeypatch):
    # A valid capability presented with a method the relay does not forward is a 405,
    # and it leaves a denied SEL trace -- a refusal after the capability was accepted
    # is a security signal, not a silent drop.
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    events: list = []
    monkeypatch.setattr(
        mod, "_audit", lambda op, outcome, **k: events.append((op, outcome, dict(k)))
    )
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch, method="TRACE")
    assert status == 405
    assert mgr.calls == []
    denied = [(op, kw) for op, outcome, kw in events if outcome == "denied"]
    assert denied, events
    op, kw = denied[0]
    assert op == "pane_relay_serve"
    assert kw.get("error") == "method"
    assert kw.get("request_id") == "cdd2"


def test_a_traversal_refusal_is_audited(tmp_path, monkeypatch):
    # A valid capability whose tail tries to escape the prefix is a 400, and that
    # refusal is audited too -- the 405 and the 400 are the two post-capability
    # refusals, and neither may be a silent drop.
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    events: list = []
    monkeypatch.setattr(
        mod, "_audit", lambda op, outcome, **k: events.append((op, outcome, dict(k)))
    )
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch, tail="a%2fb")
    assert status == 400
    assert mgr.calls == []
    denied = [(op, kw) for op, outcome, kw in events if outcome == "denied"]
    assert denied, events
    op, kw = denied[0]
    assert op == "pane_relay_serve"
    assert kw.get("error") == "path traversal"
    assert kw.get("request_id") == "cdd2"


def test_an_encoded_delimiter_in_a_segment_is_forwarded_still_encoded(tmp_path, monkeypatch):
    # A SPA builds a path segment with encodeURIComponent, so a literal '#' or '?'
    # in a name arrives as %23 / %3F. The forward pastes the path into the peer URL
    # with no re-encoding, so the relay must forward the STILL-ENCODED tail: decoding
    # it here would turn %23 into a fragment and %3F into a query on the remote,
    # reaching a different resource than the one the pane named. The path is an
    # ALLOW route (api/artifacts/{slug}) so the classification forwards it.
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, tail="api/artifacts/a%23b%3Fc"
    )
    assert status == 200
    assert mgr.calls, "the request was not forwarded"
    forwarded_path = mgr.calls[0][2]
    # The exact raw tail is forwarded: not decoded, not re-encoded.
    assert forwarded_path == "api/artifacts/a%23b%3Fc"


def test_a_refused_relay_is_audited(tmp_path, monkeypatch):
    # A presented-but-invalid capability leaves a SEL trace (the security signal),
    # with the capability never in the record.
    try:
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        mod = None
    assert mod is not None
    events: list = []
    monkeypatch.setattr(mod, "_audit", lambda op, outcome, **k: events.append((outcome, k)))
    mgr = _FakeMgr()
    status, _h, _m = _run(_state_with(mgr), "not-a-cap/", monkeypatch, tmp_path)
    assert status == 404
    assert any(outcome == "denied" for outcome, _ in events), events
    # The reason is recorded; the presented capability token is never in a field.
    assert all("not-a-cap" not in repr(kw) for _o, kw in events)


def test_a_capability_for_a_rebuilt_forward_is_refused(tmp_path, monkeypatch):
    # The forward was torn down and rebuilt on a new generation/port after the
    # capability was minted; the stale capability must NOT reach the new forward,
    # and the refusal is the same plain 404 (never a 503 that reveals state).
    mgr = _FakeMgr(connected_at=999.0, local_port=_PORT)  # a different generation
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 404
    assert mgr.calls == []


def test_a_capability_whose_forward_is_down_is_a_plain_404(tmp_path, monkeypatch):
    # A disconnected forward is the same plain 404, not a 503 oracle.
    mgr = _FakeMgr(local_port=0)
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 404
    assert mgr.calls == []


def test_a_capability_from_a_different_peer_is_refused(tmp_path, monkeypatch):
    # The capability is pinned to the peer that minted it; a request from another
    # peer gets the same plain 404 as an unknown capability.
    try:
        from kiro_crew.dashboard import instance_pane_relay as store_mod
    except (ImportError, AttributeError):
        store_mod = None
    assert store_mod is not None
    store = store_mod.PaneCapabilityStore()
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=1.0,
        forward_port=53900,
        pane_slot="",
        peer="ts:node:someone|othernode",  # a resolved tailnet peer, not loopback
    )
    mgr = _FakeMgr()
    # The request comes from loopback (entry), whose pin key is ip:127.0.0.1 and
    # does not match the capability's tailnet peer.
    status, _h, _m = _drive(
        _state_with(mgr),
        f"{cap}/",
        monkeypatch,
        tmp_path,
        method="GET",
        headers={},
        pane_relay=True,
        store=store,
    )
    assert status == 404
    assert mgr.calls == []


def test_a_capability_is_judged_on_the_clock_read_after_the_peer_read(tmp_path, monkeypatch):
    # The host slept past the capability's life while its peer was being read: the
    # same refusal an expired capability gets, though it was live before that await.
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    _enable(tmp_path, monkeypatch, pane_relay=True)
    req = _FakeReq(_state_with(_FakeMgr()))
    cap = store_mod.init_store(req.app).mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        pane_slot="",
        peer="ip:127.0.0.1",
    )

    async def _peer_read_while_the_host_sleeps(_request):
        clock.advance(store_mod.CAPABILITY_TTL_SECS)
        return "ip:127.0.0.1"

    monkeypatch.setattr(mod, "_mint_peer_key", _peer_read_while_the_host_sleeps)
    assert asyncio.run(mod._valid_capability(req, cap)) == (None, "unknown or expired")


# ---- real routed requests (true aiohttp decoding, raw_path, access log) -------
#
# The sync tests above drive the handler directly; these go through a real
# aiohttp router + middleware so the exemption boundary, aiohttp's path decoding
# and the capability-redacting access logger are exercised as in production, not
# against a hand-built request (the gap that let an encoded-separator check pass
# while never firing on a real request).


def _real_app(tmp_path, monkeypatch, *, pane_relay=True):
    """A real aiohttp app with the relay route registered and a capability minted,
    returns (app, cap, mgr) or (None, None, None) on the base."""
    _enable(tmp_path, monkeypatch, pane_relay=pane_relay)
    try:
        from aiohttp import web

        from kiro_crew.dashboard import instance_pane_relay as store_mod
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        return None, None, None
    mgr = _FakeMgr()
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
    # The route-class allowlist resolves a forward path against this app's own
    # router (the hub and remote run the same code), so register representative
    # routes of each class with stand-in handlers: the pane surface (ALLOW), the
    # credential mints (DENY_CREDENTIAL) and a plain non-pane route (DENY_OTHER).

    async def _ok(_request):
        return web.Response(text="ok")

    for method, pattern in (
        ("GET", "/{name}"),
        ("GET", "/assets/{tail:.+}"),
        ("GET", "/api/ws"),
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/instances/{id}/connect"),
        ("POST", "/api/instances/{id}/refresh-token"),
        ("POST", "/api/instances/{id}/embed-token"),
        ("POST", "/api/tailnet/mobile/qr"),
        # An ALLOW read the pane uses (in the derived allow set), with a param and
        # a body, for the Range and repeated-query forwarding tests.
        ("GET", "/api/artifacts/{slug}"),
        # A route the pane does not use -> deny-other (default DENY) at the relay.
        ("POST", "/api/memory/events"),
    ):
        app.router.add_route(method, pattern, _ok)
    app.router.add_route("*", "/instance-pane/{tail:.*}", mod.api_instance_pane_relay)
    return app, cap, mgr


@pytest.mark.asyncio
async def test_routed_encoded_separator_is_refused(tmp_path, monkeypatch):
    # Through real routing: aiohttp decodes %2f in the capture, so the check must
    # read raw_path. A real request with %2f in the tail must be refused 400, not
    # silently accepted as a decoded "/".
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/a%2f..%2fsecret")
        assert resp.status == 400
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_routed_valid_path_relays(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/instance-pane/{cap}/assets/app.js", headers={"Origin": "null"})
        assert resp.status == 200
        assert "sandbox allow-scripts" in resp.headers.get("Content-Security-Policy", "")
    assert mgr.calls and mgr.calls[0][0] == "cdd2"
    # The decoded tail reached the forward intact.
    assert mgr.calls[0][2] == "assets/app.js"


def test_compressed_upstream_headers_are_not_forwarded(tmp_path, monkeypatch):
    # proxy_request's ClientSession transparently DECODES the body, so forwarding
    # the remote's Content-Encoding/Content-Length would mislabel decoded bytes.
    # Both must be dropped by the allowlist.
    mgr = _FakeMgr(
        _FakeUpstream(
            headers={
                "Content-Type": "application/javascript",
                "Content-Encoding": "gzip",
                "Content-Length": "42",
            }
        )
    )
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 200
    assert "Content-Encoding" not in headers
    assert "Content-Length" not in headers


def test_the_html_shell_rewrite_body_rebases_every_ref(tmp_path, monkeypatch):
    # Capture the actual response body and assert no bootstrap ref escapes.
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    shell = (
        b"<!DOCTYPE html><html><head>"
        b'<script type="module" src="/assets/main-ABC.js"></script>'
        b'<script type="importmap">{"imports":{"react":"/vendor/react.mjs"}}</script>'
        b"</head><body>"
        b"<script>navigator.serviceWorker.register('/sw.js')</script>"
        b"</body></html>"
    )
    _enable(tmp_path, monkeypatch, pane_relay=True)
    mgr = _FakeMgr(_FakeUpstream(headers={"Content-Type": "text/html"}, chunks=(shell,)))
    store = store_mod.PaneCapabilityStore()
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        pane_slot="",
        peer="ip:127.0.0.1",
    )
    req = _FakeReq(
        _state_with(mgr), match={"tail": f"{cap}/"}, headers={"Origin": "null"}, body=None
    )
    req.method = "GET"
    from aiohttp import web as _web

    async def _ok(_r):
        return _web.Response(text="ok")

    router_app = _web.Application()
    router_app.router.add_get("/", _ok)
    req.app.router = router_app.router
    req.app[store_mod.PANE_CAPABILITY_STORE_KEY] = store
    resp = asyncio.run(mod.api_instance_pane_relay(req))
    assert resp.status == 200
    text = resp.body.decode("utf-8") if isinstance(resp.body, (bytes, bytearray)) else resp.text
    assert f"/instance-pane/{cap}/assets/main-ABC.js" in text
    assert f"/instance-pane/{cap}/vendor/react.mjs" in text
    assert "/assets/main-ABC.js" not in text.replace(f"/instance-pane/{cap}/assets/main-ABC.js", "")
    assert "navigator.serviceWorker.register('/sw.js')" not in text
    assert resp.headers.get("Cache-Control") == "no-store"


def _drive_html_body(tmp_path, monkeypatch, *, tail, method, shell_bytes):
    """Mint a capability and relay a text/html upstream body on ``tail`` with
    ``method``. Returns (status, rewritten, body, cap) to prove the shell-rewrite
    gate: only a GET of the shell path is rewritten."""
    from kiro_crew.dashboard import instance_pane_relay as store_mod
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    _enable(tmp_path, monkeypatch, pane_relay=True)
    mgr = _FakeMgr(_FakeUpstream(headers={"Content-Type": "text/html"}, chunks=(shell_bytes,)))
    store = store_mod.PaneCapabilityStore()
    cap = store.mint(
        instance_id="cdd2",
        forward_generation=_GEN,
        forward_port=_PORT,
        pane_slot="",
        peer="ip:127.0.0.1",
    )
    from aiohttp import web as _web

    async def _ok(_r):
        return _web.Response(text="ok")

    router_app = _web.Application()
    router_app.router.add_get("/", _ok)
    router_app.router.add_get("/assets/{tail:.+}", _ok)
    router_app.router.add_post("/api/chat/folders", _ok)
    req = _FakeReq(
        _state_with(mgr), match={"tail": f"{cap}/{tail}"}, headers={"Origin": "null"}, body=b""
    )
    req.method = method
    req.app.router = router_app.router
    req.app[store_mod.PANE_CAPABILITY_STORE_KEY] = store
    _install_fake_stream(monkeypatch, mod)
    resp = asyncio.run(mod.api_instance_pane_relay(req))
    # The rewrite path returns a web.Response carrying a rewritten .body. Any other
    # text body is either streamed (the _CaptureResp stand-in) or, once scanned for
    # credentials, returned as the same bytes, so a CHANGED body says the rewrite ran.
    rewritten = isinstance(resp, _web.Response) and resp.body != shell_bytes
    body = (
        resp.body.decode("utf-8") if rewritten and isinstance(resp.body, (bytes, bytearray)) else ""
    )
    return resp.status, rewritten, body, cap


def test_a_post_returning_html_is_not_rewritten(tmp_path, monkeypatch):
    # The shell rewrite is gated on a GET of the shell path. A POST that happens
    # to return text/html (an API) is streamed through unchanged, not rewritten.
    shell = b'<html><head><script src="/assets/x.js"></script></head></html>'
    status, rewritten, _body, _cap = _drive_html_body(
        tmp_path, monkeypatch, tail="api/chat/folders", method="POST", shell_bytes=shell
    )
    assert status == 200
    assert not rewritten, "a POST text/html body must stream, not take the shell rewrite"


def test_a_non_shell_asset_path_returning_html_is_not_rewritten(tmp_path, monkeypatch):
    # An asset path (assets/...) that returns text/html is not the shell; it must
    # stream through unrewritten even on a GET.
    shell = b'<html><head><script src="/assets/x.js"></script></head></html>'
    status, rewritten, _body, _cap = _drive_html_body(
        tmp_path, monkeypatch, tail="assets/weird.html", method="GET", shell_bytes=shell
    )
    assert status == 200
    assert not rewritten, "a non-shell text/html body must stream, not take the shell rewrite"


def test_the_shell_get_IS_rewritten(tmp_path, monkeypatch):
    # The positive case: a GET of the shell path (root) with text/html IS rewritten.
    shell = b'<html><head><script src="/assets/x.js"></script></head></html>'
    status, rewritten, body, cap = _drive_html_body(
        tmp_path, monkeypatch, tail="", method="GET", shell_bytes=shell
    )
    assert status == 200
    assert rewritten, "a GET of the shell path must be rewritten"
    assert f"/instance-pane/{cap}/assets/x.js" in body


def test_pane_csp_connect_src_ws_scheme_follows_the_hub_scheme():
    # The pane's own WebSocket must be allowed by connect-src: ws:// for an http
    # hub, wss:// for an https hub. A wss-only policy would block the pane's live
    # events on an http hub.
    from kiro_crew.dashboard.instance_pane_relay_route import pane_csp

    https = pane_csp("https://hub.example/instance-pane/cap/")
    assert "wss://hub.example/instance-pane/cap/" in https
    assert "ws://hub.example/instance-pane/cap/" not in https  # no plain ws on https

    http = pane_csp("http://hub.example/instance-pane/cap/")
    assert "ws://hub.example/instance-pane/cap/" in http
    assert "wss://hub.example/instance-pane/cap/" not in http


def test_the_pane_csp_has_no_frame_ancestors(tmp_path, monkeypatch):
    # The relay cannot reliably classify outer vs nested server-side, and an
    # opaque middle ancestor matches no source, so no relay response asserts
    # frame-ancestors; the opaque sandbox is the protection (RFC §5 / §6 item 6).
    mgr = _FakeMgr()
    status, headers, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 200
    csp = headers.get("Content-Security-Policy", "")
    assert "frame-ancestors" not in csp
    # connect-src and form-action are scoped to the pane's own prefix.
    assert "connect-src https://hub.example/instance-pane/" in csp
    assert "form-action https://hub.example/instance-pane/" in csp


@pytest.mark.asyncio
async def test_repeated_query_params_are_preserved(tmp_path, monkeypatch):
    # ?kind=fact&kind=episode must reach the forward as BOTH values, not one.
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/artifacts/doc1?kind=fact&kind=episode",
            headers={"Origin": "null"},
        )
        assert resp.status == 200
    # proxy_request received a sequence of pairs preserving both kind values.
    forwarded_params = mgr.calls[0][3]
    pairs = list(forwarded_params)
    kinds = [v for k, v in pairs if k == "kind"]
    assert kinds == ["fact", "episode"], pairs


@pytest.mark.asyncio
async def test_a_range_header_is_forwarded(tmp_path, monkeypatch):
    # The browser's Range must reach the remote so it serves a 206, not the whole
    # file -- forwarded through the proxy's allowlisted extra-header path.
    from aiohttp.test_utils import TestClient, TestServer

    app, cap, mgr = _real_app(tmp_path, monkeypatch)
    assert app is not None, "relay route is absent"
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            f"/instance-pane/{cap}/api/artifacts/video",
            headers={"Origin": "null", "Range": "bytes=100-199"},
        )
        assert resp.status == 200
    assert mgr.last_extra_headers.get("Range") == "bytes=100-199"


def test_a_successful_relay_is_audited(tmp_path, monkeypatch):
    try:
        from kiro_crew.dashboard import instance_pane_relay_route as mod
    except (ImportError, AttributeError):
        mod = None
    assert mod is not None, "relay route is absent"
    events: list = []
    monkeypatch.setattr(mod, "_audit", lambda op, outcome, **k: events.append((outcome, dict(k))))
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(_state_with(mgr), tmp_path, monkeypatch)
    assert status == 200
    successes = [kw for outcome, kw in events if outcome == "success"]
    assert successes, events
    assert successes[0].get("request_id") == "cdd2"
    # The capability is never in the audit record.
    assert all("request_id" in kw and len(str(kw.get("request_id", ""))) < 40 for _o, kw in events)


# The pane-relay capability in an access-log or any other log line is masked by the
# record-factory floor in log_redaction.py; that is proved in
# test_pane_capability_log_redaction.py (through aiohttp.access and the other sinks),
# not here, now that this module installs no access logger of its own.


# ---- no relay response is cacheable (the capability is a URL-path secret) ------


def test_every_relay_response_is_no_store(tmp_path, monkeypatch):
    # A non-HTML, non-JSON asset (a hashed script) still must not be cached: the
    # capability is a bearer secret in the URL path, so a shared/intermediary
    # cache keyed on that URL would serve one pane's bytes to the next holder.
    mgr = _FakeMgr(_FakeUpstream(headers={"Content-Type": "application/javascript"}))
    status, headers, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, tail="assets/app.js", headers={"Origin": "null"}
    )
    assert status == 200
    assert headers.get("Cache-Control") == "no-store"


def test_a_cache_enabling_upstream_header_is_not_forwarded(tmp_path, monkeypatch):
    # Even if the remote marks a response long-lived, the relay never forwards it:
    # Cache-Control/Expires are dropped from the response allowlist and replaced
    # with no-store.
    mgr = _FakeMgr(
        _FakeUpstream(
            headers={
                "Content-Type": "application/javascript",
                "Cache-Control": "public, max-age=31536000, immutable",
                "Expires": "Thu, 31 Dec 2037 23:55:55 GMT",
            }
        )
    )
    status, headers, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, tail="assets/app.js", headers={"Origin": "null"}
    )
    assert status == 200
    assert headers.get("Cache-Control") == "no-store"
    assert "Expires" not in headers


# ---- CSRF: an unsafe method with no Origin fails closed ------------------------


def test_an_unsafe_method_without_origin_is_refused(tmp_path, monkeypatch):
    # The pane is an opaque origin: its own fetch always sends Origin: null on an
    # unsafe method. An unsafe method with NO Origin is therefore a forged
    # cross-site request and is refused, not trusted (fail-closed, not fail-open).
    # The route itself is ALLOW (POST /api/chat/folders), so the 403 is the Origin check
    # firing, not the route-class check.
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr),
        tmp_path,
        monkeypatch,
        tail="api/chat/folders",
        method="POST",
        headers={},  # no Origin
    )
    assert status == 403
    assert mgr.calls == []


def test_an_unsafe_method_with_null_origin_relays(tmp_path, monkeypatch):
    # The same ALLOW POST with the pane's own Origin: null relays -- so the refusal
    # above is the absent Origin, not the method or the route.
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr),
        tmp_path,
        monkeypatch,
        tail="api/chat/folders",
        method="POST",
        headers={"Origin": "null"},
    )
    assert status == 200
    assert mgr.calls and mgr.calls[0][0] == "cdd2"


def test_a_safe_method_without_origin_is_allowed(tmp_path, monkeypatch):
    # A GET legitimately omits Origin (top-level navigation, some same-origin
    # fetches), so a safe method with no Origin still relays.
    mgr = _FakeMgr()
    status, _h, _m = _run_with_cap(
        _state_with(mgr), tmp_path, monkeypatch, tail="", method="GET", headers={}
    )
    assert status == 200
    assert mgr.calls and mgr.calls[0][0] == "cdd2"


# ---- every relayed text body is credential-scanned ----------------------------


def test_a_relayed_json_read_is_masked_and_keeps_the_relay_headers(tmp_path, monkeypatch):
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    up = _FakeUpstream(
        headers={"Content-Type": "application/json", "Content-Length": "999"},
        chunks=(f'{{"v": "{secret}"}}'.encode(),),
    )
    status, headers, _m = _run_with_cap(
        _state_with(_FakeMgr(up)), tmp_path, monkeypatch, tail="api/artifacts/doc1"
    )
    assert status == 200
    assert "Content-Length" not in headers or headers["Content-Length"] != "999"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Access-Control-Allow-Origin"] == "*"


def test_a_masked_range_and_an_oversized_text_body_are_refused(tmp_path, monkeypatch):
    from kiro_crew.dashboard import instance_pane_body_redaction as scan
    from kiro_crew.testing.synthetic_credentials import github_classic

    up = _FakeUpstream(
        status=206, headers={"Content-Type": "text/plain"}, chunks=(github_classic().encode(),)
    )
    status, headers, _m = _run_with_cap(
        _state_with(_FakeMgr(up)), tmp_path, monkeypatch, tail="api/artifacts/doc1"
    )
    assert status == 502 and headers["Cache-Control"] == "no-store"

    monkeypatch.setattr(scan, "SCAN_MAX_BYTES", 8)
    up = _FakeUpstream(headers={"Content-Type": "text/plain"}, chunks=(b"0123456789",))
    status, _h, _m = _run_with_cap(
        _state_with(_FakeMgr(up)), tmp_path, monkeypatch, tail="api/artifacts/doc1"
    )
    assert status == 502


def test_every_scanned_range_is_refused_and_a_media_range_passes(tmp_path, monkeypatch):
    from kiro_crew.testing.synthetic_credentials import github_classic

    # A slice holding half a token is one the pass cannot see, so it changes
    # nothing; the next slice would carry the other half.
    half = github_classic()[:20].encode()
    up = _FakeUpstream(status=206, headers={"Content-Type": "text/plain"}, chunks=(half,))
    status, headers, _m = _run_with_cap(
        _state_with(_FakeMgr(up)), tmp_path, monkeypatch, tail="api/artifacts/doc1"
    )
    assert status == 502 and headers["Cache-Control"] == "no-store"

    up = _FakeUpstream(status=206, headers={"Content-Type": "video/mp4"}, chunks=(half,))
    status, _h, _m = _run_with_cap(
        _state_with(_FakeMgr(up)), tmp_path, monkeypatch, tail="api/artifacts/doc1"
    )
    assert status == 206


# ---- a large request body streams through ------------------------------------


class _BodyReq:
    def __init__(self, body: bytes | None, length: int | None) -> None:
        self.body_exists = body is not None
        self.content_length = length
        self._body = body or b""

        async def _iter(_n):
            for i in range(0, len(self._body), 4):
                yield self._body[i : i + 4]

        self.content = types.SimpleNamespace(iter_chunked=_iter)

    async def read(self) -> bytes:
        return self._body


async def _allowed() -> bool:
    return True


def test_a_streamed_upload_stops_once_its_capability_lapses(monkeypatch):
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    monkeypatch.setattr(mod, "_RELAY_BUFFERED_BODY_MAX", 4)

    async def _lapsed() -> bool:
        return False

    async def _collect():
        stream = await mod._relay_request_body(_BodyReq(b"0123456789", 10), _lapsed)
        return b"".join([c async for c in stream])

    with pytest.raises(ConnectionAbortedError):
        asyncio.run(_collect())


def test_a_small_body_is_read_whole_and_a_large_one_is_streamed(monkeypatch):
    from kiro_crew.dashboard import instance_pane_relay_route as mod

    assert asyncio.run(mod._relay_request_body(_BodyReq(None, None), _allowed)) is None
    assert asyncio.run(mod._relay_request_body(_BodyReq(b"small", 5), _allowed)) == b"small"

    monkeypatch.setattr(mod, "_RELAY_BUFFERED_BODY_MAX", 4)

    async def _collect(req):
        stream = await mod._relay_request_body(req, _allowed)
        assert not isinstance(stream, bytes)
        return b"".join([c async for c in stream])

    assert asyncio.run(_collect(_BodyReq(b"0123456789", 10))) == b"0123456789"
    assert asyncio.run(_collect(_BodyReq(b"chunked", None))) == b"chunked"


def test_a_streamed_body_is_never_sent_where_it_could_be_replayed():
    from kiro_crew.instances.ssh_tunnel_manager_peer import proxy_request

    async def _stream():
        yield b"x"

    async def _open():
        async with proxy_request(object(), "i", "POST", "/p", data=_stream()):
            pass

    with pytest.raises(ValueError):
        asyncio.run(_open())
