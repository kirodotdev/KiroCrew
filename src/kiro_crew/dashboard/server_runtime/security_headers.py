"""The dashboard's response header policy.

Cache control for hashed build assets, the Content-Security-Policy with its frame
ancestors, Permissions-Policy, the ``/vendor`` CORS and Private Network Access answers,
and the browser hardening headers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        _BASE_CSP,
        _DEFAULT_PORT,
        _IMMUTABLE_CACHE_CONTROL,
        _IMMUTABLE_PATH_PREFIXES,
        _INSTANCES_FRAME_SRC_EXTRA,
        _LOOPBACK_FRAME_SRC,
        _NO_STORE_CACHE_CONTROL,
        _PERMISSIONS_POLICY,
        _PNA_REQUEST_HEADER,
        _PNA_RESPONSE_HEADER,
        _VENDOR_CORS_HEADER_VALUE,
        _VENDOR_PATH_PREFIX,
        _VENDOR_PREFLIGHT_MAX_AGE_SECS,
        _WORKER_ASSET_MARKER,
        _WORKER_CACHE_CONTROL,
        _app_frame_src_extra,
        _cookie_port_from_host,
        frame_ancestors_value,
        token_embed_parent_port,
    )


async def _vendor_preflight_handler(request: web.Request) -> web.Response:
    """Answer the CORS / Private Network Access preflight for ``/vendor/*``.

    Forward-compat: current Chromium blocks the insecure-initiator load at
    the CORS layer WITHOUT sending a PNA preflight (verified empirically —
    the GET-with-Access-Control-Allow-Origin path of ``_apply_security_headers`` is
    the live fix).
    Chrome's PNA rollout answers a private-network subresource fetch with a
    preflight OPTIONS carrying ``Access-Control-Request-Private-Network:
    true``; ``add_static`` registers GET/HEAD only, so if/when that ships
    for this initiator class the preflight would 405 and the runtime load
    would fail closed again. The PNA grant header is echoed only when the
    request actually asks for it, per the PNA spec's request/response
    pairing.
    """
    headers = {
        "Access-Control-Allow-Origin": _VENDOR_CORS_HEADER_VALUE,
        "Access-Control-Allow-Methods": "GET, HEAD",
        "Access-Control-Max-Age": str(_VENDOR_PREFLIGHT_MAX_AGE_SECS),
    }
    if request.headers.get(_PNA_REQUEST_HEADER, "").lower() == "true":
        headers[_PNA_RESPONSE_HEADER] = "true"
    return web.Response(status=204, headers=headers)


def _asset_cache_control(path: str) -> str | None:
    """Cache-Control for a content-hashed ``/assets/`` path, or ``None``.

    Returns the year-long ``immutable`` policy for an ordinary hashed chunk
    (its URL is its version, so it is safe to cache forever), the short-lived
    ``_WORKER_CACHE_CONTROL`` for a worker script (whose CSP lives in its own
    cached header, so it must be re-fetched within a minute of a header-only
    build while staying cache-servable across a brief gateway-down window), or
    ``None`` for a path that is not under ``/assets/`` at all — the caller then
    applies the default no-store policy.
    """
    if not path.startswith(_IMMUTABLE_PATH_PREFIXES):
        return None
    if _WORKER_ASSET_MARKER in path.rsplit("/", 1)[-1].lower():
        return _WORKER_CACHE_CONTROL
    return _IMMUTABLE_CACHE_CONTROL


def _extra_frame_ancestors(
    request: "web.Request | None", app: "web.Application | None" = None
) -> list[str]:
    """Exact parent origins (beyond ``'self'``) permitted to frame this dashboard.

    Read from the ``embed_parent_port`` claim of the request's signed token: the
    multi-instance connect flow mints the remote token carrying the *parent*
    (embedding) dashboard's port — its ``KIROCREW_PORT`` — so the embedded remote
    authorizes exactly that loopback parent origin as a CSP frame-ancestor. The
    claim is carried through the link→session token exchange into the session
    cookie (see token_auth_middleware), which also stashes the validated port on
    the request BEFORE it revokes the link nonce. This reader prefers that stashed
    value, then the query token, then the ``mc_token_<port>`` cookie — so it works
    for the first ``?token=`` framed document (whose link nonce is revoked by the
    exchange) AND every subsequent cookie-authenticated framed load. The port is
    expanded to the loopback hosts (the desktop app may load on any of them).
    Exact origins only — **never a wildcard, never a hardcoded port** — and gated
    on a validly-signed token, so a random local page (which has no token) can
    never get its origin into ``frame-ancestors`` (clickjacking, CSE SEC-016).
    Empty (default ``'self'`` + ``X-Frame-Options`` posture) for any request
    without such a token. See docs/system-specs/modules/security.md.
    """
    port = _embed_parent_port(request, app)
    if port is None:
        return []
    return parent_port_frame_ancestors(port)


def _embed_parent_port(
    request: "web.Request | None", app: "web.Application | None" = None
) -> int | None:
    """The validated ``embed_parent_port`` claim of the request's signed token, or ``None``.

    The reader behind :func:`_extra_frame_ancestors`; see there for the order.
    """
    if request is None:
        return None
    from kiro_crew.dashboard.origin import is_trusted_front_request

    if is_trusted_front_request(request):
        # No Crew credential is read on the trusted-front port, so a token in its
        # query or cookie names no parent there.
        return None
    # Prefer the claim the auth middleware validated and stashed on the request:
    # it is set BEFORE the link→session exchange revokes the link nonce, so the
    # first ``?token=`` framed document (whose header the browser enforces) still
    # carries the parent origin. Fall back to the query token, then the
    # ``mc_token_<port>`` session cookie (steady-state cookie-authenticated
    # framed loads), mirroring token_auth_middleware's own extraction.
    port: int | None = None
    stashed = request.get("embed_parent_port")
    if isinstance(stashed, str) and stashed.isdigit():
        _p = int(stashed)
        if 1 <= _p <= 65535:
            port = _p
    if port is None:
        # Prefer the credential token_auth actually VALIDATED (it publishes it
        # as request["auth_token"]): its extraction can adopt the session cookie
        # over an invalid query token, so a fixed query-then-cookie re-derivation
        # could read an unverified value. Fall back to that order only when no
        # credential was published (e.g. a surface that never reached the
        # middleware's authenticated paths).
        published = request.get("auth_token", "")
        token = published if isinstance(published, str) else ""
        if not token:
            token = request.query.get("token") or ""
        if not token:
            port_fallback = app.get("port", _DEFAULT_PORT) if app is not None else _DEFAULT_PORT
            cookie_port = _cookie_port_from_host(request, port_fallback)
            token = request.cookies.get(f"mc_token_{cookie_port}", "")
        port = token_embed_parent_port(token)
    return port


def parent_port_frame_ancestors(port: int) -> list[str]:
    """The loopback origins of an embedding parent dashboard on ``port``.

    Also used by a document whose request carries no dashboard credential (the
    app frame), which recovers the port from its own signed URL instead.
    """
    if not 1 <= port <= 65535:
        return []
    # A CSP host-source admits only letters, digits and hyphens in the host, so a
    # bracketed IPv6 literal cannot be expressed: `http://[::1]:<port>` is refused by
    # the browser ("the directive 'frame-ancestors' does not support the source
    # expression") and dropped, so it never granted anything — it only logged a
    # warning on every framed response. There is no valid spelling to substitute,
    # so an IPv6-loopback parent cannot be authorized at all.
    return [f"http://{host}:{port}" for host in ("127.0.0.1", "localhost", "kirocrew.localhost")]


def _apply_security_headers(
    resp: web.StreamResponse,
    app: web.Application,
    path: str = "",
    request: "web.Request | None" = None,
) -> None:
    """Apply cache-control and security headers to a dashboard response.

    Sets four groups of headers (all via ``setdefault`` so handlers keep
    the ability to override):

    1. Cache-Control / Pragma / Expires — prevent Chrome from caching stale
       assets across upgrades. Content-hashed paths (``/assets/``) are the
       exception: their URL *is* the version, so they are served as
       ``immutable`` instead (see ``_IMMUTABLE_PATH_PREFIXES``).
    2. Content-Security-Policy — defense-in-depth against XSS. Primary XSS
       protection is rehypeSanitize (strips script/iframe/form/foreignObject
       at HAST level before rendering). ``script-src`` allows no inline
       script except by hash: the inline scripts of the page itself, which
       its handler stores on the response under ``INLINE_SCRIPT_HASHES``,
       and the scripts an app frame's srcdoc fallback runs
       (``apps/frame_script_hashes.py``). A frame the shell builds in the
       browser inherits this policy, so widgets and MCP Apps load from
       ``/sandbox-doc/``, whose responses carry their own. When the instances
       feature is enabled, ``frame-src`` is extended with a loopback
       wildcard so dynamically-connected tunnel ports can be framed.
    3. Permissions-Policy — required by Chrome 143+ to permit
       ``navigator.clipboard.writeText`` even on secure contexts. Without
       an explicit ``clipboard-write=(self)`` grant, the Copy-link button
       on published artifacts fails with a permissions-policy violation
       (crbug.com/414348233).
    """
    # Immutable only on success — during cold-start a request to /assets/*
    # may get 404 (static route not mounted) or 503 (SPA fallback answering).
    # Caching that error with max-age=31536000 would be a permanent black
    # screen, the same bug class sw.js fixes for the cache layer.
    # 206 (range) and 304 (conditional) are also valid static-handler
    # responses for hashed assets: a 304's headers merge into the stored
    # cache entry, so answering it with no-store would degrade the cached
    # immutable bundle.
    #
    # This check is NOT sufficient on its own for the static route: aiohttp's
    # ``FileResponse`` is built with status 200 and only stats the file inside
    # ``prepare()``, after the middleware chain has returned. A missing chunk
    # therefore passes through here as a 200 and becomes a 404 later, still
    # wearing the immutable header. ``_finalize_asset_cache_control`` (an
    # ``on_response_prepare`` handler, which runs once the status is final)
    # closes that hole; this early decision stays as the common path.
    status = getattr(resp, "status", None)
    asset_cc = _asset_cache_control(path) if status in (200, 206, 304) else None
    if asset_cc is not None:
        resp.headers.setdefault("Cache-Control", asset_cc)
    else:
        resp.headers.setdefault("Cache-Control", _NO_STORE_CACHE_CONTROL)
        resp.headers.setdefault("Pragma", "no-cache")
        resp.headers.setdefault("Expires", "0")

    state = app.get("state")
    instances_mgr = getattr(state, "instances_manager", None) if state else None
    # Loopback preview origins are always framable (Web Preview panel), and so are
    # app web origins (apps/app_web_origin.py), which are also connectable for an
    # app's no-cors reachability probe on its frame; the *.localhost tunnel
    # wildcard is added only when instances mode is active.
    from kiro_crew.apps.app_web_origin import APP_WEB_ORIGIN_CSP_SOURCE

    frame_src_extra = (
        _LOOPBACK_FRAME_SRC
        + APP_WEB_ORIGIN_CSP_SOURCE
        + (_INSTANCES_FRAME_SRC_EXTRA if instances_mgr is not None else "")
        # Origins enabled, trusted apps declare in ui.frameSources: a cached
        # string, republished on app lifecycle changes (apps/frame_sources.py).
        + _app_frame_src_extra()
    )
    # frame-ancestors: ``'self'`` plus the EXACT parent origin carried in the
    # request token's embed_parent_port claim (see _extra_frame_ancestors) — never
    # a wildcard, never a hardcoded port. Lets the desktop app frame an embedded
    # instance dashboard across loopback ports, while any local page without a
    # validly-signed token stays blocked (clickjacking).
    extra_ancestors = _extra_frame_ancestors(request, app)
    # Same builder the sandboxed-document responses use. Hand-joining here instead
    # would leave the shell as the one ancestor source nothing validates, which is
    # exactly how an inexpressible entry (a bracketed IPv6 literal) reached a
    # header before and made engines drop the whole directive.
    frame_ancestors = frame_ancestors_value(extra_ancestors)
    from kiro_crew.dashboard.token_auth_paths import is_pane_relay_bypass

    # A pane-relay response (``/instance-pane/``, ``/instance-doc/``) sets its own
    # policy and leaves ``frame-ancestors`` out on purpose: a frame nested in the
    # relayed pane has the opaque pane as an ancestor, which ``'self'`` can never
    # match, and the opaque sandbox plus the path capability are what protect it.
    # Only a response whose handler already set a policy qualifies, so anything
    # else under those prefixes keeps the default framing rule.
    relay_owns_framing = (
        request is not None
        and is_pane_relay_bypass(request)
        and "Content-Security-Policy" in resp.headers
    )
    from kiro_crew.apps.frame_script_hashes import frame_script_src_extra
    from kiro_crew.dashboard.inline_script_hashes import INLINE_SCRIPT_HASHES

    # The page's own inline scripts by hash, then the app-frame fallback's: a cached
    # string, republished with the frame origins (apps/frame_script_hashes.py).
    script_src_extra = "".join(f" {h}" for h in resp.get(INLINE_SCRIPT_HASHES, ()))
    script_src_extra += frame_script_src_extra()
    resp.headers.setdefault(
        "Content-Security-Policy",
        _BASE_CSP.format(
            script_src_extra=script_src_extra,
            connect_src_extra=_LOOPBACK_FRAME_SRC + APP_WEB_ORIGIN_CSP_SOURCE,
            frame_src_extra=frame_src_extra,
            frame_ancestors=frame_ancestors,
        ),
    )
    # A handler that sets its own policy (a sandboxed PDF, a theme overlay) keeps
    # it, but a policy without ``frame-ancestors`` would leave X-Frame-Options as
    # the response's only framing rule, and DENY would then refuse the dashboard's
    # own frames of it. A second policy carrying only the directive fixes that for
    # every such handler at once: policies are enforced together, so the handler's
    # own directives still apply, and a browser that sees an enforced
    # ``frame-ancestors`` ignores X-Frame-Options.
    if not relay_owns_framing and not any(
        "frame-ancestors" in policy.lower()
        for policy in resp.headers.getall("Content-Security-Policy", ())
    ):
        resp.headers.add("Content-Security-Policy", f"frame-ancestors {frame_ancestors}")
    resp.headers.setdefault("Permissions-Policy", _PERMISSIONS_POLICY)
    # CORS approval for the vendored runtime files fetched by null-origin
    # sandboxed iframes; pairs with the /vendor OPTIONS preflight handler.
    # See _VENDOR_PATH_PREFIX for the full Private-Network-Access rationale.
    if path.startswith(_VENDOR_PATH_PREFIX):
        resp.headers.setdefault("Access-Control-Allow-Origin", _VENDOR_CORS_HEADER_VALUE)
    # Defense-in-depth browser headers (CWE-1021/693/200/319). All via setdefault
    # so a handler can override. The clickjacking control is CSP ``frame-ancestors``
    # above, which every response leaving here carries. X-Frame-Options is the
    # legacy backstop for a browser without ``frame-ancestors``: DENY, because a
    # browser that does support the directive ignores X-Frame-Options whenever an
    # enforced ``frame-ancestors`` is present (CSP3, "Relation to X-Frame-Options"),
    # so the dashboard's own same-origin frames are governed by ``'self'`` and DENY
    # refuses only where nothing better is understood. It is set ONLY in the default
    # posture (no extra ancestor trusted); when a cross-port embed origin is trusted
    # it is omitted, as a header that cannot express the allowlist. nosniff blocks
    # MIME-confusion; Referrer-Policy avoids leaking the (token-bearing) dashboard
    # URL cross-origin. HSTS (18 months) is inert over the default loopback HTTP
    # bind but protects HTTPS tunnel/desktop access, so it is set unconditionally
    # (browsers ignore it on plain HTTP).
    if not extra_ancestors and not relay_owns_framing:
        resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Strict-Transport-Security", "max-age=47304000; includeSubDomains")


async def _finalize_asset_cache_control(request: web.Request, response: web.StreamResponse) -> None:
    """``on_response_prepare`` hook: never let an error under ``/assets/`` out
    with ``immutable``.

    ``_apply_security_headers`` runs in middleware, when a ``FileResponse``
    still reports status 200 — aiohttp defers the ``stat`` to ``prepare()``.
    A request for a chunk the running ``dist/`` does not have (mid-upgrade, or
    a stale bundle asking for a chunk the new build renamed) thus reached the
    wire as ``404`` + ``public, max-age=31536000, immutable``, and Chromium
    kept that 404 for a year under the request URL. Lucide icon chunks keep
    their content hash across releases, so one poisoned entry breaks the module
    graph of every later bundle that imports it: the entry ``<script
    type=module>`` fails silently and the page never boots — tunnel rebuilds and
    gateway restarts cannot fix it because the cache key is the local URL. This
    hook runs after the status is final and overwrites (not ``setdefault``) the
    header for exactly that case: a hashed-asset path whose final status is not
    one the cacheable policies admit. Covers both the ``immutable`` policy of an
    ordinary chunk and the short-lived ``_WORKER_CACHE_CONTROL`` of a worker —
    the worker policy is cacheable (``max-age`` plus an intermediary
    ``stale-if-error``), so leaving it on a 404 would let a browser cache the
    error and an intermediary serve the stale bytes of an orphaned worker.
    """
    if response.status in (200, 206, 304):
        return
    if not request.path.startswith(_IMMUTABLE_PATH_PREFIXES):
        return
    if response.headers.get("Cache-Control") not in (
        _IMMUTABLE_CACHE_CONTROL,
        _WORKER_CACHE_CONTROL,
    ):
        return
    response.headers["Cache-Control"] = _NO_STORE_CACHE_CONTROL
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


def _install_asset_cache_control_finalizer(app: web.Application) -> None:
    """Register ``_finalize_asset_cache_control`` on ``app``. Idempotent."""
    if _finalize_asset_cache_control not in app.on_response_prepare:
        app.on_response_prepare.append(_finalize_asset_cache_control)
