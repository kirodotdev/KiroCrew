"""Every route the router serves, swept for its guard and its fresh-home answer.

The routes are read from the live router at boot (``gw.registered_routes()``),
so a route added anywhere in the dashboard is swept the next time this runs,
and a route that stops being guarded or starts failing on a fresh home is
named by path. Four sweeps. Two over the parameter-less GETs:

* GUARDED -- without credentials the route answers 401 or 403. The routes that
  answer anything else unauthenticated are listed in ``UNGUARDED_GET`` with
  the status each answers and the reason; a route that is not listed and
  answers outside 401/403 is a guard regression, and a route that is listed
  and stops answering its status is a broken liveness, pre-login or asset
  contract.
* SERVES -- with credentials the route does not fail with a 5xx on a fresh
  home. The routes that answer 503 on a fresh home are listed in
  ``UNAVAILABLE_ON_A_FRESH_HOME`` with what each says is unavailable; a route
  that is listed must still answer 503 with that JSON ``error``, a route that
  is not listed must answer below 500, and a 500 is never a contract.

Two small exclusion tables carry the routes the SERVES sweep cannot judge:
``HELD_OPEN`` (a long-poll or SSE response that does not end) and
``REACHES_NETWORK`` (a fetch the rootdir conftest fences, or a call to the
operator's cloud account the harness fences). Every table is exact paths
with a reason; nothing is pattern- or prefix-excluded. The GUARDED sweep
skips nothing: the held-open and network routes answer 401/403 at once
without credentials, and are asserted to.

And two over everything else -- every mutating route and every route with a
path parameter, with ``STAND_IN`` substituted for each ``{token}`` (or the
``CONSTRAINED_STAND_IN`` value where the route's regex would refuse it):

* GUARDED, again -- without credentials every one of them answers 401 or
  403, the mutating ones with no body, so the guard is proven to run before
  any handler could act. The routes that answer otherwise are ``UNGUARDED_OTHER``
  with the status and the reason (URL-token routes, the PWA and build asset
  routes, an idempotent logout, an inbound webhook with its own signature auth).
* UNKNOWN ID -- with credentials, every parameterized GET asked for an id
  that does not exist answers below 500: 404 is the contract, 403/400/200
  are how some routes say it, a 5xx never is. ``HELD_OPEN_PARAM`` carries the
  one stream; ``UNKNOWN_ID_ANSWERS_5XX`` carries the routes that answer 5xx
  today, each with its tracking issue, and an entry comes out when the
  status moves below 500.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

pytestmark = pytest.mark.integration

#: Routes that answer something other than 401/403 WITHOUT credentials: the
#: status each answers, and why it may. Every GET the router serves is swept,
#: the SPA shell and its assets included; this table is the whole exception.
UNGUARDED_GET: dict[str, tuple[int, str]] = {
    "/": (200, "the SPA shell; an unauthenticated browser needs it to render the login"),
    "/favicon.ico": (200, "SPA asset served beside the shell"),
    "/logo.png": (200, "SPA asset served beside the shell"),
    "/api/health": (200, "liveness probe for supervisors; carries only ok/app/version"),
    "/api/live": (200, "liveness probe (alias of health)"),
    "/api/ready": (200, "readiness probe for supervisors; boolean startup checks only"),
    "/api/theme/boot": (
        200,
        "pre-login theme and onboarding flags the SPA needs to render the login",
    ),
    "/.well-known/oauth-authorization-server": (
        200,
        "local authorization's metadata (RFC 8414): endpoint addresses and scope names, "
        "served only to a direct loopback request",
    ),
    "/oauth/authorize": (
        400,
        "local authorization: an app with no credential yet asks for a grant; it records "
        "a request the owner must answer and grants nothing, and no parameters is a 400",
    ),
    "/api/connections/oauth/callback": (
        400,
        "a vendor's OAuth redirect back to a pod's DCR sign-in; admitted only by a pending "
        "sign-in's state, else a fixed 400 page",
    ),
    "/embed": (
        200,
        "the embed page an app on this machine frames; static, reads nothing until it holds "
        "an embed credential, served only to a direct local request",
    ),
    "/embed/embed.js": (200, "the embed page's script, static"),
    "/embed/embed.css": (200, "the embed page's style, static"),
    "/embed/sign-in.js": (200, "the embed sign-in window's script, static"),
    "/embed/confirm": (
        200,
        "the window the embed page opens to confirm an Allow; static, reads nothing until "
        "the page that opened it hands it the embed credential",
    ),
    "/embed/confirm.js": (200, "the embed confirm window's script, static"),
    "/embed/sign-in": (
        200,
        "the window where the owner signs the embed page in; static, reads nothing; its "
        "script's one POST needs the host owner's dashboard sign-in",
    ),
}

#: Routes whose authenticated GET holds the connection open (SSE, long-poll):
#: a timeout here is the contract, so the SERVES sweep does not judge them.
HELD_OPEN: dict[str, str] = {
    "/api/stream": "SSE event stream",
    "/api/logs": "long-poll log tail",
}

#: Routes whose authenticated GET reaches the network on a fresh home. The
#: app catalog fetch is fenced by the rootdir conftest with an AssertionError
#: the handler does not catch (it is not a network error), so the fenced answer
#: is a 500 that says nothing about the product. The cloud preflight shells the
#: real ``aws`` CLI four times against whatever ``~/.aws`` resolves; the
#: harness points the CLI at credential files that do not exist, so on a
#: developer machine it fails to resolve rather than exercising their account,
#: and the route is judged by its own tests, not by this sweep.
REACHES_NETWORK: dict[str, str] = {
    "/api/apps/registry": "fetches the official app catalog (apps.crew.kiro.dev)",
    "/api/cloud/preflight": "shells the aws CLI (sts, iam) against the operator's profile",
    "/api/deploy/profiles": "shells `aws configure list-profiles`; the CLI's start-up on a "
    "host that has it is not bounded by this sweep",
}

#: Routes that answer 503 on a fresh home, and what each names as unavailable.
#: Exact paths, like every other table here: a 503 elsewhere is a failure.
#:
#: ``/api/models`` is here because a fresh home runs KAS on Kiro Crew's own engine
#: with no Kiro sign-in, and that catalog needs one: the route answers 503
#: ``kas_bundle_sign_in_required`` (``dashboard/handlers/models_kas_bundle.py``),
#: which ``kirocrew models`` reads as signed out.
UNAVAILABLE_ON_A_FRESH_HOME: dict[str, str] = {
    "/api/models": "Not signed in to Kiro",
    "/api/capability/agents": "capability manager not available",
    "/api/capability/mcp": "capability manager not available",
    "/api/capability/mcp/registry": "capability manager not available",
    "/api/capability/plugins": "capability manager not available",
    "/api/capability/skills": "capability manager not available",
    # A fresh home has added no Kiro Space store, so the listings read for one
    # answers 503 market_registry_unavailable, as every store route does then.
    "/api/apps/market/listings": "this Kiro Space store is not added",
}

#: Substituted for every ``{token}`` in a parameterized path. Chosen so it
#: matches no real id, slot, provider or file on a fresh home.
STAND_IN = "sweep-probe"

#: Canonical paths whose token carries a regex the stand-in does not satisfy
#: (the constraint is not part of the canonical form the router reports).
#: Substituting ``STAND_IN`` there would miss the route and be answered by
#: whatever serves the leftover path, so its handler would be asserted -- and
#: credited to the ratchet -- without ever running. Each value satisfies the
#: regex and still names nothing a build ships.
CONSTRAINED_STAND_IN: dict[str, str] = {
    # ``{name:manifest\.json|sw\.js|icon-\d+\.png|pcm-worklet\.js}``
    "/{name}": "/icon-999999.png",
}

#: Mutating or parameterized routes that answer something other than 401/403
#: WITHOUT credentials: ``(METHOD, canonical path) -> (status, reason)``.
UNGUARDED_OTHER: dict[tuple[str, str], tuple[int, str]] = {
    ("POST", "/oauth/token"): (
        400,
        "local authorization: redeems a one-time code with the asking app's PKCE verifier, "
        "or a refresh token; neither is a 400",
    ),
    ("POST", "/oauth/revoke"): (
        400,
        "local authorization (RFC 7009): an app gives up the grant of a token it holds; "
        "no token is a 400",
    ),
    ("GET", "/{name}"): (
        200,
        "PWA asset route (manifest, service worker, icons), fetched by the browser before "
        "login; an asset the build does not ship falls through to the SPA shell",
    ),
    ("GET", "/assets/{tail}"): (
        404,
        "build chunks the login page loads before any session (token_auth bypass); "
        "the stand-in names no file",
    ),
    ("GET", "/fonts/{tail}"): (
        404,
        "self-hosted fonts the login page loads before any session (token_auth bypass); "
        "the stand-in names no file",
    ),
    ("GET", "/vendor/{tail}"): (
        404,
        "import-map shims, public like /assets (token_auth bypass); the stand-in names no file",
    ),
    ("GET", "/artifact-app/{slug}/{token}/{path}"): (
        404,
        "authenticated by the token in the URL, not the cookie; an unknown token is 404",
    ),
    ("*", "/instance-pane/{tail}"): (
        404,
        "the remote-crew pane relay (RFC rfc-remote-crew-pane-relay): authenticated by the "
        "capability in the URL path, not the hub cookie, so the hub auth gate exempts the "
        "exact /instance-pane/ prefix. With the setting off (the fresh-home default) and for "
        "any capability that does not validate, it answers the same plain 404 -- never a 401 "
        "that would say the prefix is auth-exempt, nor a 403 that would be an oracle",
    ),
    ("GET", "/instance-doc/{tail}"): (
        404,
        "one model-written document of a relayed pane, authenticated by the per-document "
        "capability in the URL path, not the hub cookie (the same exact-prefix exemption as "
        "/instance-pane/). Off by default, and any capability that does not validate gets "
        "the same plain 404",
    ),
    ("GET", "/app-frame/{name}/{point}/{point_id}/{frame_id}/{token}"): (
        404,
        "an app frame (link preview, message action), authenticated by the token in the URL, not the "
        "cookie; an unknown token is 404",
    ),
    ("GET", "/sandbox-doc/{doc_id}/{token}"): (
        404,
        "authenticated by the token in the URL, not the cookie; an unknown token is 404",
    ),
    ("POST", "/api/auth/logout"): (200, "idempotent: logging out without a session is a no-op"),
    ("POST", "/api/messaging/teams"): (
        503,
        "inbound Teams webhook, authenticated by the channel's own signature; 503 while "
        "the channel is not enabled",
    ),
}

#: Parameterized GETs whose authenticated response holds the connection open.
HELD_OPEN_PARAM: dict[str, str] = {
    "/api/sessions/{id}/agents/{agent_id}/stream": "SSE per-agent stream",
}

#: Parameterized GETs that answer 5xx for an id that does not exist. Each is a
#: defect with a tracking issue; an entry comes out when the status moves
#: below 500 (the test fails on a listed route that answers below 500).
UNKNOWN_ID_ANSWERS_5XX: dict[str, str] = {}

PER_REQUEST_SECS = 10.0


def _parameterless_get_routes(gw) -> list[str]:
    return sorted(
        canonical
        for (method, canonical) in gw.registered_routes()
        if method == "GET" and "{" not in canonical
    )


_TOKEN = re.compile(r"\{[^}]+\}")


def _concrete(canonical: str) -> str:
    fixed = CONSTRAINED_STAND_IN.get(canonical)
    return fixed if fixed is not None else _TOKEN.sub(STAND_IN, canonical)


def _other_routes(gw) -> list[tuple[str, str]]:
    """Every ``(METHOD, canonical)`` that is not a parameter-less GET."""
    return sorted(
        (method, canonical)
        for (method, canonical) in gw.registered_routes()
        if not (method == "GET" and "{" not in canonical)
    )


def _parameterized_get_routes(gw) -> list[str]:
    return sorted(
        canonical
        for (method, canonical) in gw.registered_routes()
        if method == "GET" and "{" in canonical
    )


async def _status(gw, path: str, *, auth: bool, method: str = "GET") -> tuple[int | str, str]:
    try:
        resp = await gw.request(method, path, auth=auth, timeout=PER_REQUEST_SECS)
    except asyncio.TimeoutError:
        return "timeout", ""
    try:
        body = await resp.read()
    except asyncio.TimeoutError:
        return "timeout", ""
    finally:
        resp.release()
    return resp.status, body[:200].decode("utf-8", "replace")


def _error_text(body: str) -> str:
    try:
        doc = json.loads(body)
    except ValueError:
        return ""
    return (
        doc.get("error", "") if isinstance(doc, dict) and isinstance(doc.get("error"), str) else ""
    )


@pytest.mark.asyncio
async def test_every_parameterless_get_route_is_guarded(gateway_boot) -> None:
    async with gateway_boot() as gw:
        routes = _parameterless_get_routes(gw)
        assert len(routes) > 300, len(routes)
        unguarded: list[tuple[str, int | str]] = []
        listed_but_changed: list[tuple[str, int | str, int]] = []
        for path in routes:
            status, _ = await _status(gw, path, auth=False)
            if path in UNGUARDED_GET:
                expected = UNGUARDED_GET[path][0]
                if status != expected:
                    listed_but_changed.append((path, status, expected))
            elif status not in (401, 403):
                unguarded.append((path, status))
        assert not unguarded, f"answered without credentials: {unguarded}"
        assert not listed_but_changed, f"listed unguarded but status moved: {listed_but_changed}"
        assert set(UNGUARDED_GET) <= set(routes), sorted(set(UNGUARDED_GET) - set(routes))
        # The routes the SERVES sweep cannot judge were judged here: a held-open
        # or network-reaching route that stopped refusing would be in
        # ``unguarded`` above (a timeout is not 401/403 either).
        assert set(HELD_OPEN) | set(REACHES_NETWORK) <= set(routes)


@pytest.mark.asyncio
async def test_every_parameterless_get_route_serves_on_a_fresh_home(gateway_boot) -> None:
    async with gateway_boot() as gw:
        routes = _parameterless_get_routes(gw)
        skipped = {**HELD_OPEN, **REACHES_NETWORK}
        for table in (skipped, UNAVAILABLE_ON_A_FRESH_HOME):
            assert set(table) <= set(routes), sorted(set(table) - set(routes))
        failing: list[tuple[str, int | str, str]] = []
        for path in routes:
            if path in skipped:
                continue
            status, body = await _status(gw, path, auth=True)
            if status == "timeout":
                failing.append((path, status, "held the connection open; list it in HELD_OPEN"))
            elif path in UNAVAILABLE_ON_A_FRESH_HOME:
                expected = UNAVAILABLE_ON_A_FRESH_HOME[path]
                if status != 503 or expected not in _error_text(body):
                    failing.append((path, status, f"listed as 503 {expected!r}; got {body}"))
            elif not isinstance(status, int) or status >= 500:
                failing.append((path, status, body))
        assert not failing, "\n".join(f"{p} -> {s}: {b}" for p, s, b in failing)


@pytest.mark.asyncio
async def test_every_other_route_is_guarded(gateway_boot) -> None:
    """Every mutating route and every parameterized route, without credentials.
    A mutating route is sent with no body: the guard runs before the handler,
    so a refusal here proves no handler could have acted.
    """
    async with gateway_boot() as gw:
        routes = _other_routes(gw)
        assert len(routes) > 800, len(routes)
        assert set(UNGUARDED_OTHER) <= set(routes), sorted(set(UNGUARDED_OTHER) - set(routes))
        unguarded: list[tuple[str, str, int | str]] = []
        listed_but_changed: list[tuple[str, str, int | str, int]] = []
        for method, canonical in routes:
            wire = "POST" if method == "*" else method
            status, _ = await _status(gw, _concrete(canonical), auth=False, method=wire)
            if (method, canonical) in UNGUARDED_OTHER:
                expected = UNGUARDED_OTHER[(method, canonical)][0]
                if status != expected:
                    listed_but_changed.append((method, canonical, status, expected))
            elif status not in (401, 403):
                unguarded.append((method, canonical, status))
        assert not unguarded, f"answered without credentials: {unguarded}"
        assert not listed_but_changed, f"listed unguarded but status moved: {listed_but_changed}"


def _bot_messaging_off(home) -> None:
    """Turn the default-on ``bot_messaging`` preview off in *home*'s overlay.

    While its chat server starts, every ``/v1/crew/bot-messaging`` route answers
    503 "bot messaging is starting", which says nothing about an unknown id. With
    the preview off they answer 404, as their Crew API contract cases read them.
    Merged into the overlay the harness wrote, so its sandbox consent stays.
    """
    path = home / "config.local.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("dashboard", {}).setdefault("feature_previews", {})["bot_messaging"] = False
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.asyncio
async def test_every_parameterized_get_answers_an_unknown_id_below_500(
    gateway_boot, integration_home
) -> None:
    _bot_messaging_off(integration_home)
    async with gateway_boot() as gw:
        routes = _parameterized_get_routes(gw)
        assert len(routes) > 100, len(routes)
        for table in (HELD_OPEN_PARAM, UNKNOWN_ID_ANSWERS_5XX):
            assert set(table) <= set(routes), sorted(set(table) - set(routes))
        failing: list[tuple[str, int | str, str]] = []
        for canonical in routes:
            if canonical in HELD_OPEN_PARAM:
                continue
            status, body = await _status(gw, _concrete(canonical), auth=True)
            if status == "timeout":
                failing.append(
                    (canonical, status, "held the connection open; list it in HELD_OPEN_PARAM")
                )
            elif canonical in UNKNOWN_ID_ANSWERS_5XX:
                if not (isinstance(status, int) and status >= 500):
                    failing.append(
                        (
                            canonical,
                            status,
                            f"listed under {UNKNOWN_ID_ANSWERS_5XX[canonical]!r} but no longer 5xx; remove the entry",
                        )
                    )
            elif not isinstance(status, int) or status >= 500:
                failing.append((canonical, status, body))
        assert not failing, "\n".join(f"{p} -> {s}: {b}" for p, s, b in failing)
