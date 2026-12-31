"""Dashboard HTTP handlers for the WakaTime integration.

Two read endpoints, both single-owner (no per-user identity: this is the local
dashboard owner's own configured WakaTime account):

- ``GET /api/wakatime/stats`` — aggregate stats for a named range, for the
  productivity view (coding time, language/project breakdown).
- ``GET /api/wakatime/export`` — hours grouped by project over a date range,
  as CSV (a download) or JSON, for billable-hours export.

When the integration is disabled or unconfigured the endpoints return a 200 with
``{"configured": false}`` rather than an error, so the frontend renders an
ordinary "connect WakaTime" empty state instead of an error banner. When the
range is empty but the upstream call itself failed, they return a 502 rather
than a false-empty result, so an outage is never mistaken for real zero data.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import secrets
import urllib.parse
from datetime import date
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.wakatime.client import WakaTimeClient

logger = logging.getLogger(__name__)

# Ranges the WakaTime stats endpoint accepts. Guard the query param against this
# allowlist so an arbitrary value is never interpolated into the upstream path.
_ALLOWED_RANGES = frozenset(
    {
        "last_7_days",
        "last_30_days",
        "last_6_months",
        "last_year",
        "today",
        "yesterday",
    }
)
_DEFAULT_RANGE = "last_7_days"

# YYYY-MM-DD is the only date shape WakaTime's summaries endpoint accepts.


def _valid_date(value: str) -> bool:
    """True only for a real calendar date in YYYY-MM-DD form.

    A shape-only regex accepts 2026-02-30, a plausible operator typo, which the
    upstream then rejects into an empty result — a false zero-hour export.
    fromisoformat validates both the format and the calendar.
    """
    try:
        # fromisoformat also accepts compact forms like "20260901" (3.11+), so
        # round-trip through isoformat() to hold the promised YYYY-MM-DD shape.
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _upstream_error() -> web.Response:
    return web.json_response(
        {
            "error": "WakaTime is unreachable or the API key was rejected",
            "code": "upstream_unavailable",
        },
        status=502,
    )


def _reconnect_error() -> web.Response:
    # WakaTime answered 401/403 on a read: it is reachable but refused the
    # credential (an expired or revoked sign-in, or an API key, which is
    # write-only since 1 November 2026). Not a 401 of our own: that would
    # read as a dashboard sign-out.
    return web.json_response(
        {
            "error": "WakaTime refused the read. Reconnect WakaTime in Settings.",
            "code": "reconnect_required",
        },
        status=502,
    )


def _rejected_read_error(client: Any) -> web.Response:
    """Answer a 401/403 on a read.

    Only the public WakaTime API takes the OAuth sign-in, so only there is
    "reconnect" the fix. A self-hosted backend (Wakapi, Hackatime) never gets
    the token, so a refused key there keeps the API-key error.
    """
    from kiro_crew.wakatime import service

    if service._is_public_api_base(client.api_base):
        return _reconnect_error()
    return _upstream_error()


# The callback path WakaTime redirects back to. It is a fixed route, so the
# redirect URI is the dashboard's own origin plus this path. The same value is
# sent at authorize, exchange, and refresh; WakaTime requires all three match,
# so the exchange stores it with the tokens and refresh reuses the stored one.
_OAUTH_CALLBACK_PATH = "/api/wakatime/oauth/callback"

# The dashboard route that mounts the WakaTime panel (Settings > Usage,
# ``?view=wakatime``). The callback returns here so the result is shown.
_WAKATIME_PANEL_PATH = "/settings/usage"


def _forwarded_host(request: web.Request) -> str:
    """The ``host[:port]`` the browser used: ``X-Forwarded-Host`` when allowed.

    ``check_host`` validates ``Host`` only, so a forwarded host is honored only
    when its host is on the same allowlist (tailnet, tunnel, managed proxy,
    ``dashboard.url``, ``KIROCREW_CORS_ORIGINS``). On the trusted-front port the
    allowed hosts are the front origins' hosts and the loopback names every
    listener allows, and none when no front origin is configured. The port is
    kept as written.
    Anything else -- absent, malformed, or not allowed -- falls back to
    ``request.host``, which the barrier already checked.
    """
    from kiro_crew.dashboard.origin import (
        _canonical_host,
        _split_authority,
        _trusted_front_origins_for,
        is_trusted_front_request,
    )
    from kiro_crew.dashboard.urls import build_allowed_hosts

    forwarded = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    if not forwarded:
        return request.host
    # Deny-by-default like check_host: no allowlist means no forwarded host. On the
    # trusted-front port the allowed hosts are the front origins' hosts and the
    # loopback names every listener allows (``build_allowed_hosts``), and none when
    # no front origin is configured: the gateway's own origins are not served there.
    allowed_origins = (
        _trusted_front_origins_for(request)
        if is_trusted_front_request(request)
        else request.app.get("allowed_origins")
    )
    if not allowed_origins:
        return request.host
    parts = _split_authority(forwarded)
    host = _canonical_host(parts[0]) if parts is not None else ""
    # This runs in a worker thread while the tunnel and tailnet add to or
    # discard from the live set on the loop: iterate a snapshot (set() copies
    # in one step under the GIL), never the live set.
    allowed = build_allowed_hosts(set(allowed_origins))
    if host and host in {_canonical_host(h) for h in allowed}:
        return forwarded
    logger.warning(
        "WakaTime: ignoring an X-Forwarded-Host that is not an allowed dashboard host;"
        " set dashboard.url to the public address if a proxy serves the dashboard"
    )
    return request.host


def _oauth_redirect_uri(request: web.Request) -> str:
    """Build the absolute callback URL WakaTime redirects back to.

    WakaTime requires this to match the redirect URI registered on the OAuth
    app exactly, so the configured ``dashboard.url`` is authoritative when
    set: it is the stable, externally-reachable address a maintainer
    registered, not whatever a single request happened to arrive on. Its path
    is kept, so a dashboard served under a sub-path (``/proxy/kirocrew/``) gets
    a callback inside that sub-path; the proxy strips it before forwarding.

    When ``dashboard.url`` is unset (the common local case), fall back to the
    request's own origin: the host from :func:`_forwarded_host` (an allowed
    host only) and ``https`` only when :func:`is_https_request` says so (it
    trusts ``X-Forwarded-Proto`` from a loopback peer only). The origin is
    assembled through ``urlunparse`` rather than string interpolation so the
    shape is explicit and the parts cannot smuggle extra URL structure.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.urls import _ensure_scheme, dashboard_origin

    dashboard_url = (KiroCrewConfig.load().dashboard.url or "").strip()
    configured = dashboard_origin(dashboard_url)
    if configured:
        # dashboard_origin accepted the URL, so it parses the same way here.
        base_path = urllib.parse.urlsplit(_ensure_scheme(dashboard_url)).path.rstrip("/")
        return configured.rstrip("/") + base_path + _OAUTH_CALLBACK_PATH

    from kiro_crew.dashboard.origin import is_https_request

    proto = "https" if is_https_request(request) else request.scheme
    host = _forwarded_host(request)
    return urllib.parse.urlunparse((proto, host, _OAUTH_CALLBACK_PATH, "", "", ""))


async def _build_authed_client() -> "WakaTimeClient | None":
    """Build a WakaTime client with a fresh OAuth token when one is stored.

    Resolves (and refreshes if due) the OAuth access token, then builds the
    client with it. Falls back to the API key when no token is stored or a
    refresh fails. Returns ``None`` when the integration is off or has no key,
    matching ``service.build_client``.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.wakatime import service

    # One config snapshot for both steps: the base URL the token check passes
    # must be the base URL the client is built for, even if config is saved
    # while a refresh is in flight.
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    token = await service.resolve_oauth_access_token(cfg)
    return await asyncio.to_thread(service.build_client, cfg, oauth_access_token=token or None)


def _oauth_state_cookie_name() -> str:
    return "wakatime_oauth_state"


# How long an issued state stays valid, matching the state cookie's max-age.
_OAUTH_STATE_TTL_SECS = 600
# Cap on outstanding states, so repeated authorize clicks cannot grow the map
# without bound. Only the owner can mint one, so a small cap is plenty.
_OAUTH_STATE_MAX = 16

# States this gateway issued at authorize and not yet used, keyed by value and
# mapped to their deadline-clock expiry. The callback accepts only a state found
# here, and removes it on first use, so a state planted in the browser by
# anything other than this gateway's authorize step never completes, and a
# used state cannot be replayed. One process holds them: the gateway is one
# process, and a restart mid-flow only means clicking Connect again.
_pending_oauth_states: dict[str, float] = {}


def _remember_oauth_state(state: str) -> None:
    now = platform_compat.deadline_now()
    for key, expiry in list(_pending_oauth_states.items()):
        if expiry <= now:
            del _pending_oauth_states[key]
    while len(_pending_oauth_states) >= _OAUTH_STATE_MAX:
        oldest = min(_pending_oauth_states, key=_pending_oauth_states.__getitem__)
        del _pending_oauth_states[oldest]
    _pending_oauth_states[state] = now + _OAUTH_STATE_TTL_SECS


def _consume_oauth_state(state: str) -> bool:
    """Remove ``state`` and return True if this gateway issued it and it is live."""
    expiry = _pending_oauth_states.pop(state, None)
    return expiry is not None and expiry > platform_compat.deadline_now()


async def api_wakatime_oauth_authorize(request: web.Request) -> web.Response:
    """POST /api/wakatime/oauth/authorize: start the OAuth read-auth flow.

    Owner-only. Returns the WakaTime authorize URL for the frontend to open,
    records the state server-side, and sets a short-lived, HttpOnly state
    cookie. The callback checks the value WakaTime echoes back against both,
    so a forged callback cannot complete.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "wakatime.oauth.authorize")
    if denied is not None:
        return denied

    from kiro_crew.dashboard.origin import is_https_request
    from kiro_crew.wakatime import oauth

    # _oauth_redirect_uri loads config from disk; keep it off the event loop.
    redirect_uri = await asyncio.to_thread(_oauth_redirect_uri, request)
    # The state cookie is host-only, so it reaches the callback only when the
    # flow starts on the callback's own host. When dashboard.url names another
    # host, refuse before issuing a state and say where to start instead.
    # A missing port is not a mismatch: a proxy forwarding ``Host $host`` drops
    # the port the dashboard.url keeps. Two different explicit ports are one:
    # the session cookie is named per browser port (``mc_token_<port>``), so the
    # callback on the other port would be refused after the owner consents.
    callback = urllib.parse.urlparse(redirect_uri)
    requested = urllib.parse.urlsplit("//" + _forwarded_host(request))
    try:
        ports = {requested.port, callback.port} - {None}
    except ValueError:  # a port that is not a number: compare hostnames only
        ports = set()
    if (callback.hostname or "") != (requested.hostname or "") or len(ports) > 1:
        base_path = callback.path.removesuffix(_OAUTH_CALLBACK_PATH)
        start_url = urllib.parse.urlunparse(
            (
                callback.scheme,
                callback.netloc,
                base_path + _WAKATIME_PANEL_PATH,
                "",
                "view=wakatime",
                "",
            )
        )
        return web.json_response(
            {
                "error": "Start the WakaTime connection from the configured dashboard address",
                "code": "wrong_host",
                "dashboard_url": start_url,
            },
            status=409,
        )
    try:
        url, state = await asyncio.to_thread(oauth.build_authorize_url, redirect_uri)
    except oauth.WakaTimeOAuthError as exc:
        return web.json_response(
            {"error": "WakaTime OAuth is not configured", "code": exc.code}, status=400
        )

    _remember_oauth_state(state)
    response = web.json_response({"authorize_url": url})
    response.set_cookie(
        _oauth_state_cookie_name(),
        state,
        max_age=600,
        httponly=True,
        # request.scheme reads "http" behind a TLS-terminating proxy that forwards
        # plain HTTP to the loopback gateway, which would drop Secure and let the
        # state cookie travel in the clear. is_https_request honours a loopback-peer
        # X-Forwarded-Proto so the cookie stays Secure over a tunnelled HTTPS browser.
        secure=is_https_request(request),
        samesite="Lax",
        # The path the browser sees, which under a sub-path proxy is longer
        # than the route the gateway serves.
        path=callback.path,
    )
    return response


async def api_wakatime_oauth_callback(request: web.Request) -> web.Response:
    """GET /api/wakatime/oauth/callback?code=&state= : finish the flow.

    Owner-only. Verifies the state was issued by this gateway's authorize step
    and matches the cookie, consumes it, exchanges the code for
    tokens, and stores them. Redirects back to the settings page on success or
    with an error marker on failure, so the browser lands on a real page rather
    than a JSON blob.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "wakatime.oauth.callback")
    if denied is not None:
        return denied

    from kiro_crew.wakatime import oauth

    code = request.query.get("code", "")
    state = request.query.get("state", "")
    expected = request.cookies.get(_oauth_state_cookie_name(), "")
    # The state must be one this gateway issued at authorize (consumed here, so
    # it works once) AND match the browser's cookie. A cookie alone is not
    # enough: a page on another port of the same host can plant one. Constant-
    # time compare on the cookie: the state is a CSRF token, so a timing side
    # channel on the check is the kind of leak this parameter exists to prevent.
    # Compared as bytes: ``compare_digest`` raises on a non-ASCII str, and a bad
    # cookie byte arrives as a lone surrogate, so both map through surrogatepass.
    issued = bool(state) and _consume_oauth_state(state)
    # _oauth_redirect_uri loads config from disk; keep it off the event loop.
    redirect_uri = await asyncio.to_thread(_oauth_redirect_uri, request)
    if (
        not code
        or not issued
        or not expected
        or not secrets.compare_digest(
            state.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass")
        )
    ):
        raise _oauth_redirect_back(redirect_uri, ok=False, code="state_mismatch")

    # Hold the token-mutation lock across exchange+store so a refresh running
    # for a concurrent read cannot store an older grant over this one.
    try:
        async with oauth.token_mutation_lock():
            tokens = await oauth.exchange_code(code, redirect_uri)
            await asyncio.to_thread(oauth.store_tokens, tokens)
    except oauth.WakaTimeOAuthError as exc:
        raise _oauth_redirect_back(redirect_uri, ok=False, code=exc.code)

    redirect = _oauth_redirect_back(redirect_uri, ok=True, code=None)
    redirect.del_cookie(_oauth_state_cookie_name(), path=urllib.parse.urlparse(redirect_uri).path)
    raise redirect


async def api_wakatime_oauth_disconnect(request: web.Request) -> web.Response:
    """POST /api/wakatime/oauth/disconnect: revoke and clear stored tokens.

    Owner-only. Revokes at the provider (best effort) then deletes the local
    tokens, so the integration falls back to the API key.
    The local clear happens even if the provider revoke fails.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "wakatime.oauth.disconnect")
    if denied is not None:
        return denied

    from kiro_crew.wakatime import oauth

    # Hold the token-mutation lock across revoke+clear so a refresh running for
    # a concurrent read cannot re-store tokens between them. clear_tokens runs
    # in a finally so a provider revoke that raises still leaves no local token.
    async with oauth.token_mutation_lock():
        try:
            await oauth.revoke_tokens()
        finally:
            await asyncio.to_thread(oauth.clear_tokens)
    return web.json_response({"disconnected": True})


async def api_wakatime_oauth_status(request: web.Request) -> web.Response:
    """GET /api/wakatime/oauth/status: report the OAuth connection state.

    Owner-only. ``connected`` is true when an access token is stored, so the
    settings UI shows a Disconnect control; ``client_configured`` is true when
    an OAuth client id and secret are set, so the UI can prompt for app setup
    before offering Connect. Reports no token material, only these two booleans.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "wakatime.oauth.status")
    if denied is not None:
        return denied

    from kiro_crew.wakatime import oauth

    connected = bool(await asyncio.to_thread(oauth.read_access_token))
    # Use the exchange's check, keeping config and vault reads off the event loop.
    try:
        await asyncio.to_thread(oauth._client_credentials)
    except oauth.WakaTimeOAuthError as exc:
        if exc.code != "not_configured":
            raise
        client_configured = False
    else:
        client_configured = True
    return web.json_response({"connected": connected, "client_configured": client_configured})


def _oauth_redirect_back(redirect_uri: str, *, ok: bool, code: str | None) -> web.HTTPFound:
    """Build a 302 back to the WakaTime settings page with a result marker.

    Returns the ``HTTPFound`` for the caller to ``raise`` (aiohttp's idiom for
    a redirect), so a cookie set on it before raising still rides along.

    A dashboard at the root of its origin gets a path, as before. A dashboard
    served under a sub-path gets the whole address: a bare ``/settings/...``
    would leave the sub-path, and a proxy that rewrites ``Location`` paths
    leaves a whole address alone, so the prefix is never added twice.
    """
    params = (
        {"view": "wakatime", "wakatime_oauth": "connected"}
        if ok
        else {"view": "wakatime", "wakatime_oauth": "error", "reason": code or "unknown"}
    )
    location = _WAKATIME_PANEL_PATH + "?" + urllib.parse.urlencode(params)
    callback = urllib.parse.urlparse(redirect_uri)
    base_path = callback.path.removesuffix(_OAUTH_CALLBACK_PATH)
    if base_path:
        location = f"{callback.scheme}://{callback.netloc}{base_path}{location}"
    return web.HTTPFound(location)


async def api_wakatime_stats(request: web.Request) -> web.Response:
    """GET /api/wakatime/stats?range=last_7_days — aggregate coding stats.

    Returns the WakaTime ``stats`` payload (languages, projects, totals) for the
    range, ``{"configured": false}`` when the integration is off, or a 502 when
    the upstream call fails (never a false-empty payload).
    """
    range_param = request.query.get("range", _DEFAULT_RANGE)
    if range_param not in _ALLOWED_RANGES:
        return web.json_response(
            {
                "error": f"unsupported range; allowed: {sorted(_ALLOWED_RANGES)}",
                "code": "invalid_range",
            },
            status=400,
        )

    # Import the optional WakaTime subsystem lazily, on first request, so it
    # stays off the gateway boot path (handlers/__init__ is imported at startup).
    from kiro_crew.wakatime import WakaTimeAuthError, WakaTimeUnavailableError

    # Build with a fresh OAuth token when one is stored (refreshed ahead of its
    # expiry), else the API key. The config-load, vault-decrypt, and any refresh
    # run off the event loop so a request never stalls the loop.
    client = await _build_authed_client()
    if client is None:
        return web.json_response({"configured": False})

    try:
        # fetch_stats RAISES on an upstream failure rather than degrading to {},
        # so an outage is reported as a 502, never a false-empty stats payload.
        data = await client.fetch_stats(range_param)
    except WakaTimeAuthError:
        return _rejected_read_error(client)
    except WakaTimeUnavailableError:
        return _upstream_error()
    finally:
        await client.close()

    return web.json_response({"configured": True, "range": range_param, "stats": data})


# Characters a spreadsheet treats as the start of a formula. A project name
# is external data (it comes from WakaTime), so a name like "=cmd|..." would
# execute on import if written raw. Prefixing an apostrophe forces the cell to
# be read as text; the leading control chars are equivalents some parsers honor.
_CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    """Neutralize a leading formula trigger so a CSV cell imports as text."""
    if value and value[0] in _CSV_FORMULA_TRIGGERS:
        return "'" + value
    return value


def _rows_by_project(summaries: list[dict]) -> list[dict[str, Any]]:
    """Fold WakaTime daily summaries into per-project totals.

    Each summary day carries a ``projects`` list of ``{name, total_seconds}``;
    sum the seconds per project name across the range.
    """
    # Lazy, like the handlers below: keeps the WakaTime package off the boot path.
    from kiro_crew.wakatime.client import sum_seconds_by_name

    return [
        {
            "project": name,
            "seconds": round(secs, 2),
            "hours": round(secs / 3600.0, 4),
        }
        for name, secs in sum_seconds_by_name(summaries, "projects")
    ]


async def api_wakatime_export(request: web.Request) -> web.Response:
    """GET /api/wakatime/export?start=&end=&format=csv|json — billable hours.

    Hours grouped by project over ``start``..``end`` (inclusive, YYYY-MM-DD).
    ``format`` is ``csv`` (default, a download) or ``json``.
    """
    start = request.query.get("start", "")
    end = request.query.get("end", "")
    fmt = request.query.get("format", "csv").lower()

    if not _valid_date(start) or not _valid_date(end):
        return web.json_response(
            {"error": "start and end must be YYYY-MM-DD", "code": "invalid_date"},
            status=400,
        )
    if start > end:
        return web.json_response(
            {"error": "start must not be after end", "code": "invalid_range"},
            status=400,
        )
    if fmt not in ("csv", "json"):
        return web.json_response(
            {"error": "format must be csv or json", "code": "invalid_format"},
            status=400,
        )

    # Import the optional WakaTime subsystem lazily, on first request, so it
    # stays off the gateway boot path (handlers/__init__ is imported at startup).
    from kiro_crew.wakatime import WakaTimeAuthError, WakaTimeUnavailableError

    # Build with a fresh OAuth token when one is stored (refreshed ahead of its
    # expiry), else the API key. The config-load, vault-decrypt, and any refresh
    # run off the event loop so a request never stalls the loop.
    client = await _build_authed_client()
    if client is None:
        return web.json_response({"configured": False})

    try:
        # fetch_summaries RAISES on an upstream failure of THIS endpoint, rather
        # than degrading to []. A blank billing export must not pass off an
        # outage as "zero hours worked", and only the summaries call itself can
        # tell those apart — a probe of a different endpoint cannot.
        summaries = await client.fetch_summaries(start, end)
    except WakaTimeAuthError:
        return _rejected_read_error(client)
    except WakaTimeUnavailableError:
        return _upstream_error()
    finally:
        await client.close()

    rows = _rows_by_project(summaries)

    if fmt == "json":
        # An attachment disposition (mirroring the CSV branch) so the browser
        # downloads a file rather than navigating the dashboard away to a raw
        # JSON blob with no way back.
        payload = json.dumps({"configured": True, "start": start, "end": end, "projects": rows})
        filename = f"wakatime-hours-{start}-to-{end}.json"
        quoted = urllib.parse.quote(filename, safe="")
        return web.Response(
            body=payload.encode("utf-8"),
            content_type="application/json",
            charset="utf-8",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # CSV: generated in-memory, returned with a download disposition.
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["project", "hours", "seconds"])
    for r in rows:
        # Project names are neutralized by _csv_safe against formula injection;
        # the taint rule cannot see that wrapper, so scope a waiver to this sink.
        # nosemgrep: python.django.security.injection.csv-writer-injection.csv-writer-injection
        writer.writerow([_csv_safe(r["project"]), r["hours"], r["seconds"]])
    filename = f"wakatime-hours-{start}-to-{end}.csv"
    quoted = urllib.parse.quote(filename, safe="")
    return web.Response(
        body=buf.getvalue().encode("utf-8"),
        content_type="text/csv",
        charset="utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
            "X-Content-Type-Options": "nosniff",
        },
    )
