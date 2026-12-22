"""The pane-relay route classification is a positive allowlist pinned to the live
router.

The relay may forward only a route classified ALLOW; a credential-minting route is
DENY_CREDENTIAL; everything else, and anything not classified, is DENY_OTHER and is
refused. These tests pin three things so the allowlist cannot silently widen or go
stale:

1. Every member of ALLOW and DENY_CREDENTIAL names a route the live router actually
   serves (no stale entry drifting out of meaning).
2. DENY_CREDENTIAL is non-empty and names the credential-minting routes.
3. A route the router serves that is in NEITHER set is reported, so whoever adds a
   route to the remote decides whether a pane needs it (ALLOW), it mints a
   credential (DENY_CREDENTIAL), or it stays denied (the default) -- a new route is
   never silently relayable.

Each assertion fails on main, where the classification module does not exist.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard.instance_pane_route_class import (
    _ALLOW,
    _DENY_CREDENTIAL,
    _DENY_LISTED,
    OWNER_ONLY_READS,
    is_credential_route,
    is_owner_only_read,
)

Route = tuple[str, str]

#: SPA calls the relay refuses on purpose, so the call-site pin skips them. The
#: pending-config review is the owner's own consent step for a loosened ceiling:
#: ``test_config_pending.test_no_agent_or_mcp_tool_names_these_routes`` pins that
#: nothing outside the dashboard's own wiring names those routes, so a relayed
#: pane never reaches them (they stay deny-other in the baseline). The Computer Use
#: live view's two routes start and pace a stream whose frames reach the host owner's
#: own sockets only, so a pane relayed from another crew must not start one there. The
#: desktop agent panel's eight routes start and stop work on the host's desktop, which
#: only the person at that machine can watch.
_SPA_CALLS_DENIED_BY_DECISION: frozenset[Route] = frozenset(
    {
        ("GET", "/api/security/config-pending"),
        ("POST", "/api/security/config-pending/{leaf}/apply"),
        ("POST", "/api/security/config-pending/{leaf}/discard"),
        # A narrower soft-confirm allow is the machine owner's own write.
        ("PATCH", "/api/security/soft-confirm-allows"),
        # The Computer Use live view's two routes, described above.
        ("POST", "/api/computer-use/live/visibility"),
        ("POST", "/api/computer-use/live/ack"),
        # The desktop agent panel's routes, described above.
        ("GET", "/api/computer-use/desktop-agent"),
        ("POST", "/api/computer-use/desktop-agent/summon"),
        ("POST", "/api/computer-use/desktop-agent/ask"),
        ("POST", "/api/computer-use/desktop-agent/stop"),
        ("POST", "/api/computer-use/desktop-agent/pause"),
        ("POST", "/api/computer-use/desktop-agent/resume"),
        ("POST", "/api/computer-use/desktop-agent/panel-input"),
        ("POST", "/api/computer-use/desktop-agent/addressed"),
        # A Bot's chat app token is set on the machine running the gateway only, as
        # every channel settings save is (handlers/bot_channels.py).
        ("PUT", "/api/members/{slug}/channels/{kind}"),
        ("DELETE", "/api/members/{slug}/channels/{kind}"),
        # Restarting a connection drops it for a moment: the same machine only.
        ("POST", "/api/members/{slug}/channels/restart"),
        # The crew_api_data preview reads items only after slot detail gives the host
        # owner's own dashboard a chat id. A relayed pane keeps the /api rows.
        ("GET", "/v1/crew/chats/{chat_id}/items"),
        # Kiro Workflows' routes and a chat's Use workflows pick stay deny-other in
        # the baseline: a relayed pane does not read or drive the remote's workflow
        # runs. Its engine read fails, so the Kiro Workflows panels there show as
        # they do with the switch off, and a Use workflows pick fails.
        ("DELETE", "/api/workflows/kas/recipes"),
        ("GET", "/api/workflows/engine"),
        ("GET", "/api/workflows/kas/recipes"),
        ("GET", "/api/workflows/kas/recipes/detail"),
        ("GET", "/api/workflows/kas/runs"),
        ("GET", "/api/workflows/kas/runs/{workflow_id}"),
        ("GET", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/transcript"),
        ("GET", "/api/workflows/kas/slots/{slot}/runs"),
        ("GET", "/api/workflows/kas/state"),
        ("POST", "/api/chat/slots/{slot}/workflow-launch"),
        ("POST", "/api/workflows/kas/approvals/{key}"),
        ("POST", "/api/workflows/kas/questions/{key}"),
        ("POST", "/api/workflows/kas/recipes"),
        ("POST", "/api/workflows/kas/runs"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/restart"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/retry"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/model"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/reply"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/{action}"),
        ("POST", "/api/workflows/kas/slots/{slot}/reconnect"),
        # The one-time Kiro CLI removal notice is the host owner's own read; a
        # relayed pane never shows it, so it never dismisses it.
        ("POST", "/api/kas-bundle/kiro-cli-notice/dismiss"),
    }
)


def _without_implied_head(routes: set[Route]) -> set[Route]:
    """Drop each HEAD route beside a GET of the same path -- aiohttp registers it
    automatically and it carries the GET route's class."""
    return {r for r in routes if r[0] != "HEAD" or ("GET", r[1]) not in routes}


async def _live_routes(tmp_path: Path, monkeypatch: Any) -> set[Route]:
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard import server

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    # A local frontend build adds one route per app window file it holds. Those routes
    # come from the files on disk, not from the code this classification pins.
    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        registered = {
            (route.method, route.resource.canonical)
            for route in runner.app.router.routes()
            if route.resource is not None and route.method not in ("HEAD", "OPTIONS")
        }
    return _without_implied_head(registered)


@pytest.mark.asyncio
async def test_every_allow_and_deny_credential_entry_is_a_real_route(
    tmp_path: Path, monkeypatch: Any
) -> None:
    live = await _live_routes(tmp_path, monkeypatch)
    # ``*`` in a classified entry matches a route registered with any method.
    live_paths_by_method: dict[str, set[str]] = {}
    for method, path in live:
        live_paths_by_method.setdefault(method, set()).add(path)
    all_paths = {path for _m, path in live}

    def _names_a_route(entry: Route) -> bool:
        method, path = entry
        if method == "*":
            return path in all_paths
        return path in live_paths_by_method.get(method, set())

    stale = sorted(e for e in (_ALLOW | _DENY_CREDENTIAL) if not _names_a_route(e))
    assert (
        stale == []
    ), "pane-route-class entries that name no registered route (remove or fix):\n" + "\n".join(
        f"{m} {p}" for m, p in stale
    )


@pytest.mark.asyncio
async def test_every_registered_route_is_classified_allow_or_denied(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A route in neither ALLOW nor DENY_CREDENTIAL is reported. It is still DENIED
    at runtime (DENY_OTHER is the default), but surfacing it forces a human to
    decide whether the pane needs it or it mints a credential, so a new route is
    never silently left relayable or silently blocked from a pane that needs it."""
    live = await _live_routes(tmp_path, monkeypatch)
    classified_paths = {p for _m, p in (_ALLOW | _DENY_CREDENTIAL)}
    baseline = _read_baseline()

    unclassified = sorted(
        (m, p)
        for (m, p) in live
        if (m, p) not in _ALLOW
        and (m, p) not in _DENY_CREDENTIAL
        and ("*", p) not in _ALLOW
        and ("*", p) not in _DENY_CREDENTIAL
        and p not in classified_paths
        and (m, p) not in baseline
    )
    assert unclassified == [], (
        "routes the pane relay would default-DENY that are not in the deny-other "
        "baseline -- classify each (ALLOW if a pane needs it, DENY_CREDENTIAL if it "
        "mints a credential) or add it to the baseline (deny-other):\n"
        + "\n".join(f"{m} {p}" for m, p in unclassified)
    )


def test_the_deny_credential_set_names_the_minting_routes() -> None:
    assert _DENY_CREDENTIAL, "the credential-minting deny set must not be empty"
    # Every route that mints, returns, or manages a credential/secret/invite/OAuth
    # grant/session must be deny-credential, never relayable through a capability.
    # The SPA calls several of these, so they would otherwise ride the manager
    # session into a durable credential that outlives the pane (the hole the
    # classifier exists to close). Listed explicitly so a regression that drops one
    # back into ALLOW fails here, by name.
    for entry in (
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/tailnet/mobile/qr"),
        ("POST", "/api/instances/{id}/connect"),
        ("POST", "/api/instances/{id}/refresh-token"),
        ("POST", "/api/instances/{id}/embed-token"),
        ("POST", "/api/connections/mint"),
        ("GET", "/api/connections/mint"),
        ("POST", "/api/connections/premint"),
        ("POST", "/api/mcp/oauth/relay"),
        ("POST", "/api/wakatime/oauth/authorize"),
        ("GET", "/api/secrets"),
        ("POST", "/api/secrets"),
        ("POST", "/api/webhooks/tokens"),
        ("POST", "/api/shared-crew/ssm/invites"),
        ("POST", "/api/shared-crew/tailscale/credential"),
        ("POST", "/api/shared-crew/tailscale/invites"),
        ("POST", "/api/channels/weixin/qr/start"),
        ("POST", "/api/channels/whatsapp/qr/start"),
        ("POST", "/api/kas-login/device"),
        ("POST", "/api/kas-login/loopback"),
        ("POST", "/api/kas-login/poll"),
        ("GET", "/api/channels/weixin/qr/status"),
        ("GET", "/api/channels/whatsapp/qr/status"),
        # The remote terminal starts an unsandboxed shell on the remote host.
        ("GET", "/api/ws/terminal/{session_id}"),
        ("POST", "/api/terminal/external"),
        # Routes that define, install or start a process outside the tool gate.
        ("POST", "/api/mcp/custom"),
        ("PUT", "/api/mcp/custom/{name}"),
        ("POST", "/api/mcp/apply"),
        ("POST", "/api/mcp/discover/install"),
        ("POST", "/api/mcp-gateway/servers/launch"),
        ("POST", "/api/capability/mcp/install"),
        ("POST", "/api/agents/detail/{name}/mcp-additions"),
        ("PUT", "/api/agents/{name}"),
        ("POST", "/api/capability/plugins/sync"),
        ("POST", "/api/hooks"),
        ("PUT", "/api/hooks/{hook_id}"),
        ("POST", "/api/hooks/{hook_id}/test"),
        ("POST", "/api/crons"),
        ("PATCH", "/api/crons/{job_id}"),
        ("POST", "/api/apps/install"),
        ("POST", "/api/apps/registry/install"),
        ("POST", "/api/apps/{name}/enable"),
        ("POST", "/api/kas-bundle/install"),
        ("PUT", "/api/agent/config"),
        ("POST", "/api/apps/register"),
        ("GET", "/api/relay-viewer/crews"),
        ("POST", "/api/relay-viewer/browser-open"),
        # Unscanned file bytes, and the switch that turns redaction off.
        ("GET", "/api/file-download"),
        ("PUT", "/api/security/credential-redaction"),
        ("GET", "/api/agent/config"),
        ("GET", "/api/mcp"),
        ("GET", "/api/mcp/custom/{name}"),
        ("GET", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe/{name}"),
        ("GET", "/api/agents/detail/{name}"),
        ("GET", "/api/portability/export"),
        ("GET", "/api/slack/shared-access"),
        ("PUT", "/api/slack/shared-access"),
        ("POST", "/api/slack/shared-access/users"),
        ("PUT", "/api/slack/shared-access/users/{user_id}"),
        ("POST", "/api/security/redacted-value"),
    ):
        assert entry in _DENY_CREDENTIAL, f"{entry} must be classified deny-credential"


@pytest.mark.asyncio
async def test_dom_and_navigation_urls_are_allowed(tmp_path: Path, monkeypatch: Any) -> None:
    """The DOM / navigation URLs the SPA loads outside a fetch call site (a stashed
    sandbox document, an artifact download, theme assets) must classify ALLOW
    against the live router, so a relayed pane can render previews, downloads and
    custom themes instead of a relay 404. Each is a content GET, not a credential
    mint, so it belongs in ALLOW."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        for method, concrete in (
            ("GET", "/sandbox-doc/doc123/tok456"),
            ("GET", "/api/artifact-downloads/doc123"),
            ("GET", "/api/file-read"),
            ("GET", "/api/theme/my-theme/assets/bg.png"),
            ("GET", "/api/theme/my-theme/overlay/1"),
            ("GET", "/api/theme/my-theme/topbar/dark"),
            ("GET", "/api/theme/boot"),
            ("GET", "/apps/my-app/ui/index.js"),
            ("GET", "/apps/my-app/art/hero.png"),
            ("GET", "/feature-videos/1.2.3/clip.mp4"),
            ("GET", "/logo.png"),
            ("GET", "/favicon.ico"),
        ):
            assert (
                classify(router, method, concrete) is PaneRouteClass.ALLOW
            ), f"{method} {concrete} must be ALLOW so a relayed pane can load it"


@pytest.mark.asyncio
async def test_chat_control_and_approval_resolution_are_allowed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A relayed pane that can send a message must also be able to stop the turn
    it started and answer the tool approvals that turn raises. Each route acts on
    one in-flight turn of the remote and returns no credential, so each is ALLOW."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        for method, concrete in (
            ("POST", "/api/chat/slots/s1/stop"),
            ("POST", "/api/chat/slots/s1/approve"),
            ("POST", "/api/chat/slots/s1/crew-workers/w1/approve"),
            ("POST", "/api/approvals/a1/allow"),
            ("POST", "/api/channels/c1/agents/g1/approve"),
        ):
            assert (
                classify(router, method, concrete) is PaneRouteClass.ALLOW
            ), f"{method} {concrete} must be ALLOW so a relayed pane can stop or approve"


def test_the_call_site_reader_sees_every_transport_spelling(tmp_path: Path) -> None:
    """The reader turns each spelling into (METHOD, sample path): concatenation
    and interpolation become one sample segment, the query is dropped, and a
    ``fetch``/``request`` takes its method from the init."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "fetch('/api/sessions/search?q=' + encodeURIComponent(q)).then(j)\n"
        "fetch('/api/config/kirocrew', { method: 'PATCH', body: x })\n"
        "post('/api/chat/slots/' + encodeURIComponent(slot) + '/stop')\n"
        "apiTransport.request(`/api/terminal/sessions/${id}`, { method: 'DELETE' })\n"
        "apiTransport.get('/api/status')\n"
        "new EventSource('/api/file-watch?path=' + p)\n"
        "fetch('/api/effort-levels' + (slot ? '?slot=' + encodeURIComponent(slot) : ''))\n"
        "export const UPLOAD_PATH = '/api/upload/file'\n"
        "fetch(UPLOAD_PATH, { method: 'POST', body })\n"
        "const srcOf = (p: string) => `/api/file-raw?path=${encodeURIComponent(p)}`\n"
        "// a comment naming '/api/ignored-in-comment'\n",
        encoding="utf-8",
    )
    (tmp_path / "client.test.ts").write_text("post('/api/ignored')\n", encoding="utf-8")
    assert spa_call_sites(tmp_path) == {
        ("GET", "/api/sessions/search"),
        ("PATCH", "/api/config/kirocrew"),
        ("POST", "/api/chat/slots/x1/stop"),
        ("DELETE", "/api/terminal/sessions/x1"),
        ("GET", "/api/status"),
        ("GET", "/api/file-watch"),
        ("GET", "/api/effort-levels"),
        ("POST", "/api/upload/file"),
        ("GET", "/api/file-raw"),
    }


def test_the_reader_counts_only_real_requests(tmp_path: Path) -> None:
    """A path literal widens the relay only where the SPA really requests it: a
    call, or a URL handed to the browser (``return``, ``src=``, ``.href =``, a
    ``.replace`` replacement, a ``*Url`` binding, an arrow builder). A literal in a
    membership set, a prefix compare, an object property, a ``.replace`` pattern
    or a comment is not a request and must not reach the allow set."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "builders.tsx").write_text(
        "function a() { return `/api/built/return/${id}` }\n"
        "const img = <img src={`/api/built/src?p=${p}`} />\n"
        "link.href = '/api/built/href'\n"
        "const v = u.replace('/api/not/pattern', '/api/built/replace')\n"
        "const exportUrl = q ? `/api/built/url?${q}` : '/api/built/url'\n"
        "const srcOf = (path: string) => `/api/built/arrow?path=${path}`\n"
        "  thingUrl: (a: string) =>\n"
        "    `/api/built/method?a=${a}`,\n"
        "api.get<{ rows: Row[] }>(`${OWN_PATH}?app=${app}`)\n"
        "const OWN_PATH = '/api/built/const'\n"
        "read<Page>('/api/built/read?' + params)\n"
        "fetch('/api/built/helper' + storeQuery(store))\n"
        "get(`/api/built/cond${s ? `?s=${s}` : ''}`)\n"
        "get(`/api/built/glued${q}`)\n"
        "const cardPath = (id: string, verb: string) => `/api/built/cards/${encodeURIComponent(id)}/${verb}`\n"
        "post(cardPath(card.id, 'cancel'), { revision })\n",
        encoding="utf-8",
    )
    (tmp_path / "not_requests.ts").write_text(
        "const KNOWN = new Set(['/api/not/set', '/api/not/set2'])\n"
        "if (url.startsWith('/api/not/prefix')) {}\n"
        "if (path === '/api/not/compare') {}\n"
        "const cfg = { tree: '/api/not/property' }\n"
        "const FILE_PREFIX = '/api/not/constant-unused?path='\n"
        "// a comment naming '/api/not/comment'\n",
        encoding="utf-8",
    )
    counted = {path for _method, path in spa_call_sites(tmp_path)}
    assert not {p for p in counted if p.startswith("/api/not/")}, sorted(counted)
    assert {
        "/api/built/return/x1",
        "/api/built/src",
        "/api/built/href",
        "/api/built/replace",
        "/api/built/url",
        "/api/built/arrow",
        "/api/built/method",
        "/api/built/const",
        "/api/built/read",
        "/api/built/helper",
        "/api/built/cond",
        "/api/built/glued",
        "/api/built/cards/x1/cancel",
    } <= counted, sorted(counted)
    assert ("POST", "/api/built/cards/x1/cancel") in spa_call_sites(tmp_path)


@pytest.mark.asyncio
async def test_every_spa_call_site_is_classified(tmp_path: Path, monkeypatch: Any) -> None:
    """Every HTTP call the SPA makes, in every transport spelling (the helpers and
    a bare ``fetch``), resolves to a route classified ALLOW or DENY_CREDENTIAL.
    A call that resolves to deny-other is a pane feature the relay 404s: a
    conversation search, the session list or a status read. A call that resolves
    to no route at all is not the relay's concern and is skipped."""
    from pane_spa_call_sites import spa_call_sites
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import _resolve

    calls = spa_call_sites()
    assert len(calls) > 300, "the SPA call-site reader found almost nothing"
    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        resolved = {_resolve(router, method, sample) for method, sample in calls}
    resolved.discard(None)
    # A ``*`` mount forwards into an app's own backend, which the relay never
    # reaches by decision (it is deny-other in the baseline).
    resolved = {route for route in resolved if route is not None and route[0] != "*"}
    resolved -= _SPA_CALLS_DENIED_BY_DECISION
    unclassified = sorted(
        "%s %s" % route
        for route in resolved
        if route not in _ALLOW and route not in _DENY_CREDENTIAL  # type: ignore[comparison-overlap]
    )
    assert unclassified == [], "SPA calls the relay would 404:\n" + "\n".join(unclassified)


def test_allow_and_deny_credential_are_disjoint() -> None:
    """A credential route must never also be in ALLOW. ``_ALLOW`` subtracts
    ``_DENY_CREDENTIAL`` so this holds structurally; the test pins it so a future
    edit that reorders or widens the sets cannot let a credential route become
    relayable."""
    overlap = sorted(_ALLOW & _DENY_CREDENTIAL)
    assert overlap == [], f"routes classified BOTH allow and deny-credential: {overlap}"


def test_a_braced_regex_quantifier_canonical_resolves_through_aiohttp() -> None:
    """A canonical with a braced regex quantifier (``{id:\\d{1,8}}``) must classify
    through aiohttp's OWN compiled pattern, not a regex this module rebuilds.

    The rebuilt matcher split on ``{...}`` tokens and mis-parsed the nested brace,
    so a concrete path could fall through to a broader ALLOW. aiohttp compiled the
    authoritative pattern at registration, so classify asks it directly: a path that
    fits the quantifier matches, one that overruns it does not.
    """
    from aiohttp import web

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    app = web.Application()

    async def _h(_request: Any) -> web.Response:
        return web.Response(text="ok")

    # Two distinct resources: one bounded by a quantifier, one open segment.
    app.router.add_get(r"/api/thing/{id:\d{1,8}}", _h)
    app.router.add_get("/api/other/{name}", _h)
    router = app.router

    # The quantifier is honoured: an 8-digit id resolves, a 9-digit one does not
    # (no route serves it -> DENY_OTHER, the safe default), and a non-digit id does
    # not either. None of these are in the allowlist, so each is DENY_OTHER, but the
    # point is the resolver neither throws nor mis-parses the braced pattern.
    assert classify(router, "GET", "/api/thing/12345678") is PaneRouteClass.DENY_OTHER
    assert classify(router, "GET", "/api/thing/123456789") is PaneRouteClass.DENY_OTHER
    assert classify(router, "GET", "/api/thing/abc") is PaneRouteClass.DENY_OTHER
    # And the module does not raise while classifying a braced-quantifier canonical:
    # reaching this line at all is the regression guard.


def test_head_is_classified_as_the_get_it_mirrors() -> None:
    """aiohttp auto-serves HEAD from a GET route and registers no HEAD of its own,
    so a HEAD probe must classify as the mirrored GET rather than resolving to
    nothing and being denied."""
    from aiohttp import web

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    app = web.Application()

    async def _h(_request: Any) -> web.Response:
        return web.Response(text="ok")

    # The SPA shell / asset surface is ALLOW for GET; a HEAD on the same path (a
    # browser asset probe) must classify the same.
    app.router.add_get("/", _h)
    assert classify(app.router, "GET", "/") is PaneRouteClass.ALLOW
    assert classify(app.router, "HEAD", "/") is PaneRouteClass.ALLOW


def _read_baseline() -> set[Route]:
    """The checked-in deny-other baseline: every route a pane does not reach and
    that mints no credential. Each line ``METHOD /path``; the file only grows when a
    new non-pane route lands and shrinks when one leaves."""
    path = Path(__file__).resolve().parent.parent / ".github" / "pane-route-class-baseline.txt"
    rows: set[Route] = set()
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        method, _, p = line.partition(" ")
        rows.add((method, p))
    return rows


def test_no_route_the_kiro_relay_holds_local_is_relayable() -> None:
    """The Kiro relay refuses every remote caller the routes that mint, return or
    store a credential outliving the session (``is_local_credential_path``). A pane
    capability is a shorter-lived bearer still, so none of those may be ALLOW."""
    from kiro_crew.dashboard.kiro_relay.limits import is_local_credential_path

    def concrete(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "x", path)

    relayable = sorted(e for e in _ALLOW if is_local_credential_path(concrete(e[1])))
    assert relayable == [], f"local-credential routes must be deny-credential: {relayable}"


def test_a_relayed_pane_keeps_only_chat_writes() -> None:
    """Every write a relayed pane may send is inside the chat-use scopes. A write
    that administers the remote (a file write, then a restart; a setting; an
    install) is denied however the SPA reaches it, so no unlisted route turns a
    capability into durable control of the remote."""
    from kiro_crew.dashboard.instance_pane_route_class import (
        _RELAYED_WRITE_EXACT,
        _RELAYED_WRITE_EXCLUDED,
        _RELAYED_WRITE_SCOPES,
    )

    writes = sorted(e for e in _ALLOW if e[0] not in ("GET", "HEAD", "*"))
    outside = [
        e
        for e in writes
        if e not in _RELAYED_WRITE_EXACT
        and not any(e[1] == s or e[1].startswith(s + "/") for s in _RELAYED_WRITE_SCOPES)
    ]
    assert outside == [], f"writes outside the relayed scopes: {outside}"
    assert not set(writes) & _RELAYED_WRITE_EXCLUDED
    for denied in (
        ("POST", "/api/file-write"),
        ("POST", "/api/restart"),
        ("PATCH", "/api/config/kirocrew"),
        ("PUT", "/api/chat/slots/{slot}/environment/file"),
        ("GET", "/api/hooks"),
        ("POST", "/api/chat/mode"),
        ("POST", "/api/chat/slots/{slot}/approve-for-me"),
        ("GET", "/api/chat/slots/{slot}/environment/browse"),
    ):
        assert denied in _DENY_CREDENTIAL, denied
    assert ("POST", "/api/artifact-downloads") in _ALLOW
    assert ("POST", "/api/upload/file") in _ALLOW
    assert ("POST", "/api/voice/synthesize") in _ALLOW
    assert ("POST", "/api/mcp-apps/call") in _ALLOW
    assert ("POST", "/api/mcp-apps/message") in _ALLOW
    assert ("POST", "/api/chat/slots/{slot}/slack-link") in _DENY_CREDENTIAL
    assert ("POST", "/api/chat/slots/{slot}/mirror-link") in _DENY_CREDENTIAL
    assert ("POST", "/api/chat") in _ALLOW
    assert ("POST", "/api/approvals/{id}/{action}") in _ALLOW
    # A Bot's chat opens, greets and starts afresh in a relayed pane; the Bot's
    # definition and its administration stay denied.
    bot_chat = {
        ("POST", "/api/members/{slug}/thread"),
        ("POST", "/api/members/{slug}/greet"),
        ("POST", "/api/members/{slug}/fresh-start"),
    }
    assert _RELAYED_WRITE_EXACT == bot_chat
    for chat in bot_chat:
        assert chat in _ALLOW, chat
    for bot_admin in (
        ("POST", "/api/members/import"),
        ("POST", "/api/members/{slug}/export"),
        ("POST", "/api/members/{slug}/export/lessons-draft"),
        ("POST", "/api/members/{slug}/held-limits/release"),
        ("POST", "/api/members/{slug}/self-changes/{change_id}/undo"),
        ("POST", "/api/members/{slug}/dashboard/preview/apply"),
        ("POST", "/api/members/{slug}/dashboard/preview/discard"),
        ("POST", "/api/members/{slug}/dashboard/refetch"),
        ("PUT", "/api/members/{slug}/soul"),
    ):
        assert bot_admin in _DENY_CREDENTIAL, bot_admin
        assert bot_admin not in _ALLOW, bot_admin


# ── the listed set without a router (``ctx.pods.api``) ──


def _instantiated(canonical: str) -> str:
    return re.sub(r"\{[^{}]*\}", "x", canonical)


def test_the_router_free_match_names_every_listed_route_and_no_allowed_one() -> None:
    """Every listed credential route is matched, and no route of the pane surface is."""
    for method, canonical in _DENY_LISTED:
        assert is_credential_route(method, _instantiated(canonical)), (method, canonical)
    for method, canonical in _ALLOW - {r for r in _ALLOW if r[0] == "*"}:
        assert not is_credential_route(method, _instantiated(canonical)), (method, canonical)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/auth/mobile%2Dlink"),
        ("POST", "/api/auth/mobile%252Dlink"),
        ("POST", "/api/x/../auth/./mobile-link"),
        ("POST", "/api//auth/mobile-link/"),
        ("POST", "/API/Auth/Mobile-Link"),
        ("POST", "/api\\auth\\mobile-link"),
        ("POST", "/api/auth/mobile-link?next=/x#frag"),
        ("HEAD", "/api/secrets"),
        ("get", "/api/ws/terminal/one/two"),
    ],
)
def test_every_spelling_a_server_may_route_as_a_listed_route_matches(
    method: str, path: str
) -> None:
    assert is_credential_route(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/status"),
        ("GET", "/api/crons"),
        ("POST", "/api/chat"),
        ("GET", "/api/auth/mobile-link"),
        ("POST", "/api/auth/mobile-link-x"),
    ],
)
def test_a_route_outside_the_listed_set_does_not_match(method: str, path: str) -> None:
    assert not is_credential_route(method, path)


# ── the owner-only reads (``ctx.pods.api``) ──


def test_every_owner_only_read_is_a_pane_get_outside_the_listed_set() -> None:
    """Each owner-only read is one the relayed pane keeps (a GET in ALLOW), so naming it
    narrows only the router-free caller and never the pane."""
    assert OWNER_ONLY_READS
    for route in OWNER_ONLY_READS:
        assert route[0] == "GET", route
        assert route in _ALLOW, route
        assert route not in _DENY_LISTED, route


def test_the_owner_only_match_names_every_entry_in_every_spelling() -> None:
    for method, canonical in OWNER_ONLY_READS:
        path = _instantiated(canonical)
        for spelled in (path, path.upper(), path + "/", path + "?a=b", "/api/x/.." + path[4:]):
            assert is_owner_only_read(method, spelled), spelled
            assert is_owner_only_read("HEAD", spelled), spelled
            assert is_owner_only_read("get", spelled), spelled
        assert not is_owner_only_read("POST", path), canonical
        assert not is_credential_route("GET", path), canonical


def test_every_pane_read_of_a_file_diff_is_owner_only() -> None:
    """The paged diff's summary, hunks, lines and blob each return a named file's text
    or bytes, like the whole-file diff beside them."""
    diff_reads = {r for r in _ALLOW if r[0] == "GET" and r[1].startswith("/api/file-diff")}
    assert len(diff_reads) >= 5, diff_reads
    assert diff_reads <= OWNER_ONLY_READS, sorted(diff_reads - OWNER_ONLY_READS)


@pytest.mark.parametrize(
    "path", ["/api/status", "/api/sessions", "/api/kas-bundle", "/api/config/kirocrew-x"]
)
def test_an_ordinary_read_is_not_owner_only(path: str) -> None:
    assert not is_owner_only_read("GET", path)
