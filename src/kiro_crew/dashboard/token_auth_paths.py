"""Which requests pass token auth untouched, and what a refused request receives.

The public static-asset and self-authenticating webhook bypasses, the CSRF exemptions,
the SPA shell and app-window path rules, and the shared refusal response, credential
mismatch detail and auth-decision log line every token-auth layer uses.

Served through :mod:`kiro_crew.dashboard.token_auth`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from collections.abc import Iterable

from aiohttp import web

from kiro_crew.dashboard.origin import is_entry_request, is_proxied_request
from kiro_crew.sel import sel as _sel_fn

logger = logging.getLogger("kiro_crew.dashboard.token_auth")


# Public static-asset prefixes exempt from token auth (GET of non-secret files
# the dashboard HTML references before the auth cookie is established).
# /fonts/ holds the self-hosted AWS Diatype woff2 files (public.html @font-face
# url('/fonts/...')); without the exemption the auth middleware 403s each font
# request and the browser, parsing the 403 HTML body as a font, logs
# "invalid sfntVersion" and falls back to a default typeface.
# /artifact-app/ is the webapp-artifact local preview channel: auth is the
# HMAC path token minted by the authed /api/artifacts/{slug}/app-preview
# endpoint (sandboxed preview iframes carry no cookies). See
# dashboard/handlers/webapp_preview.py for the full security model.
# /vendor/ holds same-origin vendored JS (the Tailwind v4 browser runtime at
# /vendor/tailwindcss-browser.js plus app import-map shims) that sandboxed
# widget/artifact iframes load via <script src>. Those iframes are null-origin
# srcdoc sandboxes (widgetSrcdoc.ts), so the request carries no auth cookie;
# without the exemption the middleware 403s the runtime and every <mcwidget>
# renders unstyled (Tailwind classes silently ignored, inline styles only).
# Same exposure class as /assets/: static non-secret files.
# /sandbox-doc/ is the model-authored-HTML document channel: auth is the HMAC
# path token minted by the authed POST /api/sandbox-doc endpoint. It exists
# because a blob: URL is refused outright by some WebKit-based in-app browsers,
# so artifact and widget frames load a real document instead. See
# dashboard/handlers/sandbox_doc.py for the full security model.
# Same exposure class as /assets/: static non-secret files.
# /app-frame/ and /app-frame-fetch/ are an app frame (a link-preview card or a message action):
# the frame document (auth: an HMAC path token) and its ctx.fetch (auth: the
# capability in the X-KiroCrew-Capability header, never a cookie), both minted by
# the session-authed mints under /api/apps/<name>/. The frame is an
# opaque-origin sandbox that does not reliably send a cookie. See
# apps/app_frame.py for the full security model.
_BYPASS_PREFIXES = (
    "/assets/",
    "/static/",
    "/fonts/",
    "/vendor/",
    "/artifact-app/",
    "/sandbox-doc/",
    "/app-frame/",
    "/app-frame-fetch/",
)


#: The remote-crew pane relay prefix (RFC rfc-remote-crew-pane-relay, Phase 1a).
#: A request under it carries no hub credential; the capability in the path is
#: its only proof, and the relay route validates it.
_PANE_RELAY_PREFIX = "/instance-pane/"
#: The per-document prefix a relayed pane's model-written documents load under;
#: the doc capability in the path is its only proof, as with the pane prefix.
_PANE_DOC_PREFIX = "/instance-doc/"
_PANE_PREFIXES = (_PANE_RELAY_PREFIX, _PANE_DOC_PREFIX)


#: What a masked capability reads as in a log line.
_PANE_CAPABILITY_REDACTED = "<pane-capability>"


def redact_capability_in_path(path: str) -> str:
    """Mask the capability segment of a pane-relay path so a bearer secret in the
    URL never reaches a log or audit line. ``/instance-pane/<cap>/rest`` becomes
    ``/instance-pane/<pane-capability>/rest``; any other path is unchanged. Lives
    here, beside the prefix, so both the relay route and the security middleware's
    audit sink can mask without importing the relay module (which would cycle)."""
    for prefix in _PANE_PREFIXES:
        if path.startswith(prefix):
            _capability, slash, tail = path[len(prefix) :].partition("/")
            return f"{prefix}{_PANE_CAPABILITY_REDACTED}{slash}{tail}"
    return path


def is_pane_relay_bypass(request: "web.Request") -> bool:
    """Whether *request* is exempt from the hub token gate as a pane-relay
    request. Matched on the RAW (un-decoded) path, NOT the generic decoded-prefix
    tuple: the decoded ``request.path`` turns ``/instance-pane%2Fx`` into
    ``/instance-pane/x``, which would widen the exemption to a path that is not
    actually under the prefix. The TRAILING SLASH is load-bearing too, so
    ``/instance-pane``, ``/instance-pane-x`` and ``/instance-panex`` still meet
    the gate and get its 401. Within the prefix, every capability that does not
    validate gets the same plain 404 from the relay, so the auth status is never
    an oracle for whether a capability is valid."""
    raw = getattr(request, "raw_path", None)
    # Only a real string path can be under the prefix. Guarding on the type keeps
    # a non-string (a test double's unset attribute) from reading as a bypass,
    # and fails CLOSED -- an unreadable path meets the token gate, never skips it.
    if not isinstance(raw, str):
        return False
    return raw.split("?", 1)[0].startswith(_PANE_PREFIXES)


_BYPASS_EXACT = {
    "/logo.png",
    # Alias of /logo.png for clients that hardcode the favicon path instead of
    # parsing <link rel="icon"> — same handler, same static-asset exposure.
    "/favicon.ico",
    "/manifest.json",
    "/sw.js",
    "/pcm-worklet.js",
    "/api/token/local",
    "/api/shutdown",
    # `kirocrew logout` (CLI) authenticates with loopback + the local secret via
    # an X-Local-Secret header, exactly like /api/token/local and /api/shutdown
    # above — api_logout re-checks BOTH itself before revoking anything. It must
    # bypass the cookie/token gate for the same reason they do: the CLI holds no
    # dashboard token, and the middleware only honors X-Internal-Secret, so
    # without this entry every `kirocrew logout` is denied 403 by the middleware
    # before the handler (and its audit events) ever run.
    "/api/logout",
    # `kirocrew logout --link`: the same caller and the same two checks, re-run by
    # api_logout_link before it revokes anything.
    "/api/logout/link",
    "/api/theme/boot",
    # Liveness/readiness probes (rec #6): orchestrators / load balancers carry
    # no auth cookie, so these must be reachable without a token. Each exposes
    # only liveness + coarse readiness booleans + the build version — no
    # secrets, paths, ids, or user/session content.
    "/api/health",
    "/api/live",
    "/api/ready",
}

# Exact-path bypasses that apply to SOME methods only, path -> allowed methods.
#
# A path-only bypass is unsound whenever another route pattern also matches the
# same literal path under a different method: the entry opens every one of those
# methods, not just the self-authenticating one it was written for. Scoping the
# entry to the method whose handler does its own auth leaves the rest on the
# ordinary token gate. Every self-authenticating webhook belongs here rather than
# in the path-only set above, whether or not another route currently collides —
# the collision is a property of the route table, which moves.
#
# ``POST /api/hooks/agent`` is the inbound agent webhook: external systems (CI
# runners, code-review bots, deploy pipelines) post here holding a webhook token
# and nothing else — no dashboard cookie, no gateway IPC secret. The handler does
# its OWN auth (api_hooks_agent -> _verify_hook_token compares the bearer against
# the sha256 of every stored token entry with hmac.compare_digest and refuses
# with 401 when none match, including when no token exists at all, so the
# endpoint is closed by default on a fresh install). It is a deliberate exposure
# decision: a valid token authorizes a real agent turn with full tool access, so
# the handler also rate-limits repeated failures per source
# (webhooks.auth_throttle) and records every 401 in the run history.
#
# For that entry the method scope is load-bearing, not tidiness. The literal
# string ``agent`` also matches the ``{hook_id}`` wildcard of the dashboard's own
# hook CRUD routes — PUT and DELETE ``/api/hooks/{hook_id}`` — whose handler
# (api_hook_detail) authenticates via the dashboard token alone. Unscoped, both
# reach it with no credential of any kind.
#
# ``POST /api/messaging/teams`` is the Microsoft Teams inbound webhook: Bot
# Framework (Microsoft's servers, no dashboard cookie) posts activities there and
# the handler does its OWN auth, validating the Bot Framework JWT (issuer +
# App-ID audience + signature) before processing. Only POST is routed today, so
# the scope closes nothing yet — it is here so the shape a future entry gets
# copied from is the safe one.

#: The Bot Framework inbound webhook route. Named once because TWO independent
#: middleware exemptions target it (the token gate in ``token_auth`` and the CSRF Origin
#: check in ``server``), and a hand-copied second spelling is how one control
#: ends up pointed at a route the other is not.
TEAMS_WEBHOOK_PATH = "/api/messaging/teams"

#: The inbound agent webhook route, named once for exactly the same reason
#: :data:`TEAMS_WEBHOOK_PATH` is: the same two independent middleware exemptions
#: target it, and one of them keying off a re-typed literal is how a route ends
#: up exempt from one control and not the other.
AGENT_HOOK_PATH = "/api/hooks/agent"

#: Method scope shared by every self-authenticating external webhook entry: POST
#: is the only method whose handler carries its own credential check.
_SELF_AUTH_WEBHOOK_METHODS = frozenset({"POST"})

#: The CLI's post-update badge-revalidate route. `kirocrew update` (git checkout)
#: POSTs here over loopback holding the local secret in X-Local-Secret and no
#: dashboard token, exactly like /api/logout and /api/token/local; the handler
#: (api_update_revalidate) re-checks BOTH loopback origin and the secret itself
#: before touching the cache. Scoped to POST — the only method routed and the
#: only one the handler's self-auth covers — so a future collision on this path
#: under another method stays on the ordinary token gate.
UPDATE_REVALIDATE_PATH = "/api/update/revalidate"

#: The inbound agent webhook's read half: the caller that started a run reads how
#: it ended. Its handler (api_hooks_agent_status) checks the same webhook bearer
#: the POST does and answers only for that source's own runs. GET only; HEAD and
#: every other method stay behind the ordinary gate.
AGENT_HOOK_STATUS_PATH = "/api/hooks/agent/status"

#: A vendor's OAuth redirect back to a DCR Connection sign-in on a gateway with a
#: public HTTPS URL (``connections.crew_oauth_dcr.gateway_callback``). The browser
#: arrives from the vendor with no Crew credential; the handler admits only a
#: pending sign-in's ``state`` (constant-time, single use, 600 s) and answers a
#: fixed page. GET only.
CREW_OAUTH_CALLBACK_PATH = "/api/connections/oauth/callback"

#: A Kiro Crew Server's redirect back to this gateway when the owner
#: connects to it (``dashboard.handlers.connected_servers``). The browser arrives
#: from that server holding no Crew credential (the desktop app opens the system
#: browser); the handler admits only a pending connect's ``state`` (constant-time,
#: single use, 600 s), redeems the code with a PKCE verifier that never leaves the
#: gateway, and answers a fixed page. GET only.
CONNECTED_SERVER_CALLBACK_PATH = "/api/connected-servers/callback"

#: The relay viewer's access token mint for the desktop app's main process, which
#: holds the local secret and no dashboard token. Its handler (api_relay_viewer_token)
#: admits only loopback or the same-user unix socket, the X-Local-Secret and a
#: verified host process, the /api/token/local admission. POST only.
RELAY_VIEWER_TOKEN_PATH = "/api/relay-viewer/token"

#: A connected computer's connector socket (the WebSocket upgrade, GET only). It
#: skips token auth only while the ``connected_computers`` preview is on in the live
#: configuration (:func:`_exact_method_bypass`); with it off the path goes through
#: the ordinary token gate and then answers the router's 404, exactly as a path no
#: route serves. With it on, the handler
#: (``connected_computers.ws_route.api_connector_connect``) refuses the upgrade
#: unless Session Environments is reachable too, no ``Origin`` and no
#: ``Authorization`` header came, and the named device has a record here: an
#: active one, or, when the connector names a credential generation no newer than
#: the record's (``protocol.GENERATION_HEADER``), a revoked or removed one too, so
#: that computer still hears an authenticated refusal; it is never admitted. On the
#: socket the gateway proves itself first (``hello``); the connector's OWN scoped
#: credential arrives only after that proof and is verified in full --
#: signature, expiry, revocation generation, audience, this gateway's id, the
#: device record, its credential generation and its owner -- before any tool
#: channel opens, else the socket closes. A dashboard cookie or token is never
#: accepted there, and a connector credential is never accepted anywhere else
#: (it is not a session).
CONNECTOR_CONNECT_PATH = "/api/connected-computers/connect"

#: The four local authorization routes (``routes/local_authorization.py``): an app on
#: this machine asks for a grant before it holds any credential. Each handler admits
#: only a direct loopback request and gives nothing by itself: the owner answers the
#: request through the Owner tier, and a code is redeemed only with the asking app's
#: PKCE verifier. One method each; every other method stays behind the token gate.
LOCAL_AUTH_METADATA_PATH = "/.well-known/oauth-authorization-server"
LOCAL_AUTH_AUTHORIZE_PATH = "/oauth/authorize"
LOCAL_AUTH_TOKEN_PATH = "/oauth/token"
LOCAL_AUTH_REVOKE_PATH = "/oauth/revoke"

#: An app on another machine trades an entry grant's client id and secret for an access
#: token here (``crew_api_entry_grants``). It holds no credential yet, so a POST on the
#: entry port that sends no ``Authorization`` header skips the token gate
#: (:func:`_exact_method_bypass`); on the gateway's own port it is a Crew API route that
#: needs a credential like any other. The handler answers only a request that arrived on the entry port, and
#: gives a token only for a secret the owner was shown when they made the grant.
ENTRY_TOKEN_PATH = "/v1/crew/token"

#: A pod's own gateway asks this host for an access token, and whether one it was
#: lent is refused (``dashboard.handlers.pod_host_sign_in``). POST only, and only
#: while the lend is on in the live configuration (the ``pod_host_sign_in`` preview, or
#: the owner's ``pods.host_login_allowed``)
#: (:func:`_exact_method_bypass`); off, they meet the ordinary token gate. The
#: handler admits only this gateway's unix socket, a same-user peer whose pid is
#: the named pod unit's main process in this gateway's namespaces, while an
#: enabled app holds the owner's grant for these routes. It answers an access
#: token, its expiry and its account metadata, never a refresh token.
POD_HOST_SIGN_IN_PATHS = frozenset(
    {"/api/pods/host-sign-in/token", "/api/pods/host-sign-in/refused"}
)

#: The embed page (``crew_api_embed``): the frame an app shows, its files, the trade of
#: the owner's one-time code for the embed credential, and the read of one approval
#: with that credential. A frame in another site's page carries no dashboard cookie, so
#: each handler judges its own caller: only a direct local request, a POST only from
#: the gateway's own origin, the read only with an embed credential. The confirm window
#: (``/embed/confirm``) is a static page the frame hands the credential to. The sign-in
#: window (``GET /embed/sign-in``) is a static page too: its script asks for a code at
#: ``POST /embed/sign-in``, which stays behind this gate, since only the host owner
#: signs it in.
EMBED_OPEN_METHODS: dict[str, frozenset[str]] = {
    "/embed": frozenset({"GET"}),
    "/embed/embed.js": frozenset({"GET"}),
    "/embed/sign-in": frozenset({"GET"}),
    "/embed/sign-in.js": frozenset({"GET"}),
    "/embed/confirm": frozenset({"GET"}),
    "/embed/confirm.js": frozenset({"GET"}),
    "/embed/embed.css": frozenset({"GET"}),
    "/embed/approval": frozenset({"GET"}),
    "/embed/session": frozenset({"POST"}),
}

#: ``POST /v1/crew/approvals/{approval_id}/decision`` takes only the embed credential
#: (``crew_api_embed_decision``). A request that carries one and no other credential
#: skips the token gate and the handler verifies it; any other meets the gate.
_EMBED_DECISION_RE = re.compile(r"/v1/crew/approvals/[^/]+/decision")
#: The credential travels in this header only. No cookie carries it: a cookie of a
#: loopback host is sent to every port of that host, an app's own server included.
EMBED_CREDENTIAL_HEADER = "X-Crew-Embed-Credential"


def is_embed_decision_request(path: str, request: "web.Request") -> bool:
    """Whether *request* is the embed page's answer: a POST to the decision route that
    carries an embed credential and no bearer or internal secret."""
    return (
        request.method == "POST"
        and _EMBED_DECISION_RE.fullmatch(path) is not None
        and "Authorization" not in request.headers
        and "X-Internal-Secret" not in request.headers
        and bool(request.headers.get(EMBED_CREDENTIAL_HEADER))
    )


_BYPASS_EXACT_METHODS: dict[str, frozenset[str]] = {
    **EMBED_OPEN_METHODS,
    AGENT_HOOK_PATH: _SELF_AUTH_WEBHOOK_METHODS,
    LOCAL_AUTH_METADATA_PATH: frozenset({"GET"}),
    LOCAL_AUTH_AUTHORIZE_PATH: frozenset({"GET"}),
    LOCAL_AUTH_TOKEN_PATH: frozenset({"POST"}),
    LOCAL_AUTH_REVOKE_PATH: frozenset({"POST"}),
    AGENT_HOOK_STATUS_PATH: frozenset({"GET"}),
    CREW_OAUTH_CALLBACK_PATH: frozenset({"GET"}),
    CONNECTED_SERVER_CALLBACK_PATH: frozenset({"GET"}),
    RELAY_VIEWER_TOKEN_PATH: frozenset({"POST"}),
    TEAMS_WEBHOOK_PATH: _SELF_AUTH_WEBHOOK_METHODS,
    UPDATE_REVALIDATE_PATH: _SELF_AUTH_WEBHOOK_METHODS,
}


def _exact_method_bypass(path: str, method: str, request: "web.Request | None" = None) -> bool:
    """Whether *path* + *method* skips token auth by an exact, method-scoped grant.

    :data:`_BYPASS_EXACT_METHODS` grants unconditionally. ``POST`` to
    :data:`ENTRY_TOKEN_PATH` is granted only to a *request* that arrived on the entry port
    and sends no ``Authorization`` header: anywhere else, or with a credential, it meets
    the token gate like any Crew API route. The connector socket's
    GET is granted only while its preview is on in the live configuration; off,
    or before a configuration is loaded, it meets the token gate like any path.
    """
    if method in _BYPASS_EXACT_METHODS.get(path, frozenset()):
        return True
    if request is not None and is_embed_decision_request(path, request):
        return True
    if path == ENTRY_TOKEN_PATH:
        return (
            method == "POST"
            and request is not None
            and is_entry_request(request)
            and "Authorization" not in request.headers
        )
    if path in POD_HOST_SIGN_IN_PATHS and method == "POST":
        from kiro_crew.pod_host_sign_in import live_lend_on as pod_host_sign_in_on

        return pod_host_sign_in_on()
    if path != CONNECTOR_CONNECT_PATH or method != "GET":
        return False
    from kiro_crew.connected_computers.flag import live_preview_on

    return live_preview_on()


# Exact-path exemptions from the CSRF **Origin** check, path -> allowed methods.
# A separate map from the token-auth bypass above, deliberately: skipping the
# cookie gate and skipping the Origin check are two different grants, and a route
# may need one without the other.
#
# ONE entry, and adding a second is a security review rather than a copy of this
# line. `/api/hooks/agent` shares the shape -- self-authenticating, cookie-less,
# server-to-server -- and is in the token-auth bypass above, but it is NOT here:
# no reported failure named it, its own proxy topologies already work, and a
# perimeter exemption is far harder to withdraw once a caller depends on it than
# it is to add later with its own cause.
#
# WHY dropping the Origin check is sound for the Teams route: CSRF exists to stop
# a BROWSER making a cross-origin state-changing request that the browser then
# decorates with the victim's cookies. ``api_teams_activity`` reads no cookie at
# all, so there is nothing for a cross-origin page to ride; it authenticates the
# Bot Framework JWT instead (issuer, App-ID audience, RS256 signature over the
# Bot Framework JWKS, expiry). A cross-origin page can neither obtain nor forge
# one, so an Origin the check would have rejected buys an attacker nothing.
#
# WHY the exemption is REQUIRED and not a convenience: the Connector is
# server-to-server and sends neither ``Origin`` nor ``Referer``.
# ``origin.check_origin`` trusts a header-less request only from a loopback peer
# or the dashboard's unix socket, so such a POST arriving straight at the gateway
# is refused 403 before the credential is ever examined -- which is the "public
# hostname on a VM/App Service" topology in ``docs/teams-integration.md``.
# Nothing an operator can configure widens it: unlike the Host allowlist, which
# ``dashboard.url`` feeds, there is no setting that admits an Origin-less
# non-loopback POST.
#
# The METHOD scope is load-bearing: only POST is exempt, so the ``PUT``/``DELETE``
# ``/api/hooks/{hook_id}`` CRUD routes -- whose handler authenticates by dashboard
# token alone -- keep their Origin check even though the literal ``agent`` matches
# their wildcard.
CSRF_EXEMPT_EXACT_METHODS: dict[str, frozenset[str]] = {
    TEAMS_WEBHOOK_PATH: _SELF_AUTH_WEBHOOK_METHODS,
}


# An app frame.s fetch (``apps/app_frame.py``) is exempt on every
# method for the reason the webhook is: its handler reads no cookie at all and
# authenticates the capability in the ``X-KiroCrew-Capability`` header, which a
# cross-origin page can neither obtain nor forge. The exemption is REQUIRED: the
# caller is an opaque-origin sandboxed frame, whose writes carry ``Origin: null``
# and so always fail the Origin check. The prefix is spelled out in
# ``is_csrf_exempt`` below.


def is_csrf_exempt(path: str, method: str) -> bool:
    """Whether *path* + *method* is exempt from the CSRF Origin check.

    The single read point for :data:`CSRF_EXEMPT_EXACT_METHODS` and the
    app-frame fetch prefix, so both dashboard middleware chains share one
    exemption rather than a literal list each.
    """
    if path.startswith("/app-frame-fetch/"):
        return True
    return method in CSRF_EXEMPT_EXACT_METHODS.get(path, frozenset())


# Anchored bypass for installed-app static UI bundles only (federated-app
# design). Matches /apps/{name}/ui/<anything>, where {name} is the
# canonical app-name pattern. Must NOT match /apps/{name}/api/... — that
# path is the gateway-authenticated reverse proxy to the app backend
# (handle_app_api_proxy in kiro_crew/apps/routes_proxy.py) and continues to
# require a valid token. The bounded character class prevents ReDoS.
_APPS_UI_BYPASS_RE = re.compile(r"^/apps/[a-z0-9][a-z0-9_-]*/ui/")

# Single source of truth for "paths that are NEVER the SPA (Single-Page
# Application) shell." One list, read by BOTH consumers below so they cannot
# drift:
#   1. the auth middleware — never serves these the shell on a cold start
#   2. server.py's SPA fallback — never serves these index.html on a 404
# Each entry owns its own response: gated JSON (/api/), the OpenAI-compat
# data API (/v1/), and static bundles. Any GET/HEAD path NOT under one of
# these is a client-side SPA navigation the server answers with index.html.
#
# NOTE: /apps/ is intentionally NOT in this tuple. /apps/ path handling is
# governed solely by _APPS_SPA_EXCLUDED_RE in _is_spa_shell_request:
#   - bare /apps/{name}              → SPA shell (browser refresh must work)
#   - /apps/{name}/api|art|ui/...    → real server handler (proxy / static)
#   - any other /apps/ path          → SPA shell (React Router owns it, e.g.
#                                      /apps/detail/{name}, /apps/migrate/{name})
# test_no_get_route_outside_shell_exclusions validates /apps/ routes against
# _APPS_SPA_EXCLUDED_RE directly, not this tuple.
SPA_FALLBACK_EXCLUDED_PREFIXES = (
    "/api/",
    "/v1/",
    "/assets/",
    "/static/",
    "/sprites/",
    "/vendor/",
    "/fonts/",
    "/app-assets/",
    "/artifact-app/",
    "/sandbox-doc/",
    # Cached feature-video clips and posters (feature_videos_cache.py). A data
    # route: a GET with no session must be refused, never answered with the
    # shell — the browser's <video> would otherwise receive index.html with a
    # 200 and render nothing, and a future non-/api GET registered beside it in
    # routes/realtime.py would inherit the same silent fallback.
    "/feature-videos/",
    # An app frame and its fetch (apps/app_frame.py):
    # token-credentialed data routes that must never answer with the shell, which
    # would load the dashboard inside the app.s frame.
    "/app-frame/",
    "/app-frame-fetch/",
)

# App window entries (`/app-windows/<app>/<name>.html`) are their own Vite bundles, served
# from this origin and authenticated by the same session cookie as the
# dashboard. Without an exclusion they land in the SPA-shell fallback, which
# answers UNAUTHENTICATED GETs so the token bootstrap can load — meaning the
# shell would be handed out for these paths with no session at all. The set is
# registered at startup by dashboard/server.py from the SAME filesystem
# discovery that registers the routes, so route and exclusion cannot drift:
# a served window entry is excluded by construction.
_APP_WINDOW_EXCLUDED_PATHS: frozenset[str] = frozenset()


def register_app_window_paths(paths: Iterable[str]) -> None:
    """Exclude app window-entry paths from the SPA-shell fallback.

    Called once at startup with the concrete route paths server.py registered
    (e.g. every discovered ``/app-windows/<app>/<name>.html``). Exact-path matching, not
    prefixes: the routes are enumerated files, so the full set is known.
    """
    global _APP_WINDOW_EXCLUDED_PATHS
    _APP_WINDOW_EXCLUDED_PATHS = frozenset(paths)


# Regex that matches /apps/ paths with real server-side handlers, which must NOT
# be shadowed by the SPA shell. apps/routes.py registers exactly two
# sub-namespaces under /apps/{name}: /ui/ (the app's static bundle) and /api/
# (the gateway-authenticated reverse proxy to the app backend). Every other
# /apps/ path is a client-side React Router entry and needs the shell.
#
# Naming those two sub-namespaces is load-bearing. Matching any sub-path (the
# earlier `^/apps/[a-z0-9][a-z0-9_-]*/`) read the FIRST segment as the app name,
# so the router's own /apps/detail/{name} and /apps/migrate/{name} entries were
# treated as server routes and returned 404 on direct navigation or refresh.
# test_apps_router_subpaths_are_spa_shell locks that in, and
# test_apps_server_routes_are_excluded_from_shell guards the other direction by
# reading the live route literals out of apps/routes.py.
#
# The trailing slash is also load-bearing. Every handler is registered with a
# path segment after the sub-namespace (`/apps/{name}/ui/{path:.*}`,
# `/apps/{name}/art/{path:.*}` and `/apps/{name}/api/{path:.*}`), and no bare
# `/apps/{name}/ui`, `/apps/{name}/art` or `/apps/{name}/api` route exists. An
# earlier `(?:/|$)` therefore excluded paths that no handler serves, and since
# the app name occupies the same segment position as the router's
# `detail`/`migrate` verbs, an app named literally "api" or "ui" got a 404 on
# /apps/detail/api. Requiring the slash costs no real server route and resolves
# that collision toward the client route.
_APPS_SPA_EXCLUDED_RE = re.compile(r"^/apps/[a-z0-9][a-z0-9_-]*/(?:api|art|ui)/")


def _is_spa_shell_request(request: web.Request) -> bool:
    """True if this GET/HEAD request should be answered with the SPA shell.

    Why: lets the React app boot on a cold start (token expired) so it can run
    its own ``/api/auth/me`` -> ``/api/auth/refresh`` recovery, instead of a
    dead-end 403 whose recovery JS never loads. Safe because the shell is
    static and secret-free and every data namespace is excluded.

    Special case for ``/apps/``: only ``/apps/{name}/api/...``,
    ``/apps/{name}/art/...`` and ``/apps/{name}/ui/...`` have server-side
    handlers. Every other ``/apps/`` path is a React Router navigation entry
    with no server route -- bare ``/apps/{name}``, plus ``/apps/detail/{name}``
    and ``/apps/migrate/{name}`` -- so those must fall through to the SPA shell.
    """
    # A guide link opened as an address starts a guide in the shell, so the
    # shell is its answer only for the person's own navigation, the same rule
    # its route (``guide_link.go_page``) applies to a signed-in load.
    if request.path.startswith("/go/") and request.headers.get("Sec-Fetch-User") != "?1":
        return False
    return is_spa_shell_path(request.method, request.path)


def is_spa_shell_path(method: str, path: str) -> bool:
    """:func:`_is_spa_shell_request` for a method and a decoded path, so a caller
    holding no request (the pane relay, asking about a forwarded path) applies
    the same rule."""
    if method not in ("GET", "HEAD"):
        return False
    # Fast-path: most paths don't start with /apps/
    if not path.startswith("/apps/"):
        if path in _APP_WINDOW_EXCLUDED_PATHS:
            return False
        return not path.startswith(SPA_FALLBACK_EXCLUDED_PREFIXES)
    # /apps/ sub-namespace: exclude only the paths apps/routes.py actually
    # serves (/apps/{name}/api/..., /apps/{name}/art/... and
    # /apps/{name}/ui/...). Everything else under /apps/ belongs to React
    # Router — bare /apps/{name} as well as /apps/detail/{name} and
    # /apps/migrate/{name} — and gets the shell.
    return not _APPS_SPA_EXCLUDED_RE.match(path)


# The sign-in page's one script. It is fixed text (``{reason}`` lands only in the
# heading), so the page's own policy names it by hash and allows no other script; the
# button is wired here rather than by an ``onclick`` attribute, which a hash cannot
# allow.
_403_SCRIPT = (
    "function go(){var v=document.getElementById('u').value.trim();if(!v)return;"
    "var t;try{var u=new URL(v);t=u.searchParams.get('token')}"
    "catch(_){t=v}if(t){var d=new URL(window.location.href);"
    "d.searchParams.set('token',t);window.location.href=d.toString()}"
    "else{document.getElementById('e').style.display='block'}}"
    "document.getElementById('b').addEventListener('click',go);"
    "document.getElementById('u').addEventListener('keydown',"
    "function(e){if(e.key==='Enter')go()});"
)
_403_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_403_SCRIPT.encode()).digest()).decode()

_403_HTML = (
    "<!DOCTYPE html><html><head><meta charset='UTF-8'><meta name='viewport' "
    "content='width=device-width,initial-scale=1'><title>Access Denied</title>"
    "<style>"
    "*{{margin:0;padding:0;box-sizing:border-box}}"
    "body{{font-family:system-ui,-apple-system,sans-serif;display:flex;"
    "align-items:center;justify-content:center;height:100vh;"
    "background:#f8fafc;color:#1e293b}}"
    ".c{{text-align:center;max-width:420px;padding:24px}}"
    ".logo{{font-size:48px;margin-bottom:16px}}"
    "h1{{font-size:20px;margin-bottom:8px}}"
    "p{{color:#64748b;font-size:13px;line-height:1.6;margin-bottom:16px}}"
    "code{{background:#e2e8f0;padding:2px 6px;border-radius:4px;color:#c2410c;"
    "font-size:13px}}"
    "input{{width:100%;padding:10px 12px;border-radius:8px;border:1px solid #cbd5e1;"
    "background:#fff;color:#1e293b;font-size:14px;margin-bottom:10px;outline:none}}"
    "input:focus{{border-color:#f97316}}"
    "button{{padding:8px 24px;border-radius:8px;border:none;cursor:pointer;"
    "background:#f97316;color:#fff;font-size:14px;font-weight:600}}"
    "button:hover{{background:#ea580c}}"
    ".err{{color:#dc2626;font-size:12px;margin-top:8px;display:none}}"
    "@media(prefers-color-scheme:dark){{body{{background:#0f1117;color:#e2e8f0}}"
    "p{{color:#94a3b8}}code{{background:#1e293b;color:#f97316}}"
    "input{{border-color:#334155;background:#1e293b;color:#e2e8f0}}"
    ".err{{color:#ef4444}}}}"
    "</style></head><body>"
    "<div class='c'>"
    "<div class='logo'>👻</div>"
    "<h1>Sign in required — {reason}</h1>"
    "<p>This browser does not have a dashboard session.</p>"
    "<p>On a device already signed in, open <strong>Connect your phone</strong> in the left rail, "
    "then send the sign-in link to this device. Or paste a sign-in link below.</p>"
    "<p>No other signed-in device? Run <code>kirocrew token</code> in your terminal, then paste the URL below.</p>"
    "<input id='u' type='text' placeholder='Paste sign-in link or token…' autofocus>"
    "<button id='b'>Connect</button>"
    "<div class='err' id='e'>Invalid URL</div>"
    "</div>"
    "<script>" + _403_SCRIPT.replace("{", "{{").replace("}", "}}") + "</script>"
    "</body></html>"
)


def _403_csp(request: web.Request) -> str:
    """The sign-in page's own policy: its one script by hash, nothing else to load.

    It replaces the shell's policy, which still allows inline script. ``frame-ancestors``
    is built the way every framed dashboard response builds it, so the Instances embed
    still shows this page inside its parent.
    """
    # Function-local: ``server`` imports this module through the token_auth facade,
    # and the facade serves every module-level name of its owners.
    from kiro_crew.dashboard.origin import frame_ancestors_value
    from kiro_crew.dashboard.server import _extra_frame_ancestors

    ancestors = frame_ancestors_value(_extra_frame_ancestors(request, request.app))
    return (
        f"default-src 'none'; script-src 'sha256-{_403_SCRIPT_HASH}'; "
        "style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; "
        f"frame-ancestors {ancestors}"
    )


def _credential_fingerprint(value: str) -> str:
    """Identify a credential without disclosing it: short digest + length.

    ``absent`` for an empty value, which is a distinct and common case (a caller
    that could not read any credential file at all) and must not be confused with
    a caller holding the wrong one.

    Eight hex characters of a SHA-256 is an identifier, not the credential: it
    does not survive inversion for a 128-bit random value, and it goes only to the
    SEL audit log, which already sits on the keystone floor. Without it a
    cross-generation mismatch is indistinguishable from a forged header, which is
    what made a real desync take hours to attribute -- the log said only
    "wrong secret" and named no side.
    """
    if not value:
        return "absent"
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return f"{digest}/len={len(value)}"


def _credential_mismatch_detail(expected: str, provided: str) -> str:
    """Both fingerprints, for the one log line that has to explain a 403."""
    return (
        f"expected={_credential_fingerprint(expected)} "
        f"received={_credential_fingerprint(provided)}"
    )


def _deny(request: web.Request, reason: str, code: str = "") -> web.Response:
    headers = {"X-Auth-Required": "true"}
    if request.path.startswith("/api/"):
        # A machine-readable code alongside the prose: a caller cannot distinguish
        # a credential desync from a genuine permission denial by matching the
        # body text, and a tool that guesses from prose misdiagnoses the other one.
        # Written as a dict LITERAL with the key present so the error-code ratchet
        # can still read this sink statically -- handing it a prebuilt variable
        # would trade a `missing_code` for an `opaque_body`, which is the bucket
        # that hides every future regression here.
        return web.json_response(
            {"error": reason, "code": code or "forbidden"}, status=403, headers=headers
        )
    # Function-local: the token_auth facade mirrors every module-level name of its
    # owners, and these are not part of its surface.
    from kiro_crew.dashboard.crew_api_errors import (
        contract_error,
        is_crew_api_path,
        request_id_for,
    )

    if is_crew_api_path(request.path):
        # The Crew API's own error body, on every /v1/ path but the frozen
        # /v1/chat/completions. ``owner_only`` is the one
        # refusal about what a known caller may do, so it is the one 403. Every other
        # refusal here is a credential this layer could not accept, the contract's
        # 401: ``invalid_token`` unless the refusal names its own reason.
        return contract_error(
            403 if code == "owner_only" else 401,
            code or "invalid_token",
            reason,
            request_id_for(request),
            headers,
        )
    from kiro_crew.dashboard.headless import HEADLESS_KEY

    if request.app.get(HEADLESS_KEY, False) is True:
        return web.json_response(
            {"error": reason, "code": code or "forbidden"}, status=403, headers=headers
        )
    return web.Response(
        text=_403_HTML.format(reason=reason),
        status=403,
        content_type="text/html",
        headers={**headers, "Content-Security-Policy": _403_csp(request)},
    )


def _log_auth(request: web.Request, user_id: str, outcome: str, error: str) -> None:
    try:
        _sel_fn().log_api_access(
            caller=user_id or request.remote or "unknown",
            forwarded=is_proxied_request(request),
            operation="dashboard.token_auth",
            outcome=outcome,
            # A pane-relay request that meets the token gate (e.g. an encoded-slash
            # form the raw-path exemption deliberately does NOT exempt) carries its
            # capability in the DECODED path; mask it so the 401's audit row never
            # holds the bearer secret. This writes to the SEL audit STORE, not a
            # logging handler, so the log_redaction record factory never sees it --
            # the mask here is required, not a duplicate of that floor.
            resources=redact_capability_in_path(request.path),
            error=error,
        )
    except Exception:
        logger.warning("Failed to log auth event to SEL", exc_info=True)


def _log_query_token_refused(request: web.Request, user_id: str, reason: str) -> None:
    """Record why a ``?token=`` was refused when the session cookie beside it authenticated.

    That request still succeeds on the cookie, so without this row a link that did
    not work looks exactly like one that did: the page loads signed in, and a link
    whose exchange opens something (a Slack challenge window) silently opens nothing.
    *reason* is the fixed refusal string from token validation; the token itself is
    never logged.
    """
    _log_auth(request, user_id, "query_token_rejected", reason)
    # The path is decoded from the URL, so a ``%0D%0A`` (or ``%E2%80%A8``) in a
    # crafted link would otherwise start a forged-looking line in gateway.log;
    # ``%r`` escapes every line breaker ``str.splitlines`` honours. A pane-relay
    # capability in the path is masked by the log_redaction record factory, which
    # covers this logger like every other -- no per-call masking needed here.
    logger.info(
        "dashboard link refused (%s); trying the session cookie on %r",
        reason,
        request.path,
    )
