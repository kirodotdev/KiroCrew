"""Headless mode: the gateway serves its HTTP API and no dashboard.

``kirocrew gateway --headless`` runs the whole gateway for clients that bring their
own interface. After app and relay web-origin dispatch, the headless middleware
refuses the dashboard shell, its PWA entries and unmatched shell navigations before
page fallback or sign-in redirect. Shared public build directories (``/assets/``,
``/fonts/``, ``/vendor/``) stay served; other listed resources stay refused because
they require authentication or can serve files outside the frontend build.
Every other registered route keeps its own authentication and handler, including
API, local authorization, app routes and app-window pages. Token auth and the LTS
gate have no dashboard shell callback. Authentication refusals return JSON instead
of a dashboard sign-in page, with their status and authentication checks unchanged.

Known limit: the embed pages (``/embed/chat/*``, ``/embed/sessions``,
``/embed/settings``) are routes inside the dashboard page, not routes the gateway
registers. A headless gateway answers them 404 ``headless``. It also refuses the
approval embed's pages (``/embed``, ``/embed/sign-in``, ``/embed/confirm``): their
sign-in window uses the dashboard cookie session, and a headless gateway serves no
dashboard pages. The owner answers approvals through the Owner approval routes.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.dashboard.token_auth_paths import _is_spa_shell_request

HEADLESS_KEY = web.AppKey("headless", bool)
_LOOPBACK = "127.0.0.1"


def bind_address(headless: bool, configured: str) -> str:
    """The address the primary listener binds: loopback, always, when headless.

    *configured* is what an ordinary launch binds (``urls.bind_address_for``, which
    reads ``dashboard.url`` and ``KIROCREW_BIND``). A headless gateway serves programs
    on its own machine; a request from another machine reaches it through an entry
    point in front.
    """
    return _LOOPBACK if headless else configured


def print_client_access(port: int, entry_port: int | None = None) -> None:
    """Print API access and, at startup, entry status; never a sign-in link or credential."""
    print(f"👻 Headless: API on http://{_LOOPBACK}:{port}/v1")
    # Restart callers do not know the live entry port; startup passes the bound one.
    if entry_port is not None:
        print(f"   Entry port: {_LOOPBACK}:{entry_port}" if entry_port else "   Entry port: off")
    if entry_port:
        # Imported here: a restart caller passes no entry port and prints without
        # loading the gate and the auth modules it imports.
        from kiro_crew.dashboard.entry_gate import HOST_HINT

        print(f"   On the entry port {HOST_HINT}")
    # The port is named: without it the command resolves the configured port, which
    # is another one when this gateway was started with ``--port``.
    print(f"   Credential for a Crew API client: kirocrew token --bearer --port {port}")


#: Dashboard shell/PWA entries and resources outside the public-build exception.
DASHBOARD_RESOURCES = frozenset(
    {
        "/",
        "/logo.png",
        "/favicon.ico",
        "/{name}",
        "/app-assets/{tail}",
        "/sprites/{tail}",
        "/static",
        "/feature-videos/{release}/{name}",
        # A guide link opened as an address answers with the dashboard shell.
        "/go/{kind}/{target}",
        # The approval embed's pages: their sign-in window uses the dashboard cookie
        # session, and headless serves no dashboard pages. The owner answers
        # approvals through the Owner approval routes instead.
        "/embed",
        "/embed/sign-in",
        "/embed/confirm",
    }
)


@web.middleware
async def api_only_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Refuse dashboard resources and unmatched shell navigations, not other services."""
    resource = request.match_info.route.resource
    unmatched_shell = isinstance(
        request.match_info.http_exception, web.HTTPNotFound
    ) and _is_spa_shell_request(request)
    if unmatched_shell or (resource is not None and resource.canonical in DASHBOARD_RESOURCES):
        return web.json_response(
            {"error": "This gateway runs headless and serves no dashboard.", "code": "headless"},
            status=404,
        )
    return await handler(request)
