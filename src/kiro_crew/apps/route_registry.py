"""Route Registry — middleware-based soft routing for app-provided HTTP handlers.

Uses an internal routing table instead of aiohttp's UrlDispatcher to support
dynamic enable/disable without gateway restart. A single catch-all route
dispatches to the internal table.

Supports both exact paths and path parameters (e.g. /tasks/{task_id}/comments).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.apps.context import AppContext
from kiro_crew.apps.manifest import CORE_APP_ROUTE_SEGMENTS
from kiro_crew.apps.module_loader import load_app_module, unload_app_modules
from kiro_crew.executors import APP_ROUTE_SCOPE, prepare_app_pool
from kiro_crew.sel import sel

#: The code of the 502 that answers for an app route handler that raised.
ROUTE_FAILED = "app_route_failed"


class RouteFailed(web.Response):
    """Core's own 502 for an app route handler that raised (:data:`ROUTE_FAILED`).

    Its type, never its body, tells it from an app's own answer: an app may answer the
    same code itself (``apps.owner_action_calls`` reads a raised ``perform`` handler as an
    end nobody knows, and an app's own answer as the app's)."""


logger = logging.getLogger(__name__)


@dataclass
class AppRoute:
    """A route declared by an app's route registration function."""

    method: str  # HTTP method (uppercase): GET, POST, PUT, DELETE, PATCH
    path: str  # relative path starting with / (e.g. "/status", "/tasks/{task_id}")
    handler: Callable[[web.Request, AppContext], Awaitable[web.Response]]
    #: Seconds the handler may run before its response starts, in place of
    #: :data:`_APP_ROUTE_TIMEOUT_SECS`: a whole number from 1 to
    #: :data:`_MAX_ROUTE_TIMEOUT_SECS`, for a route such as a large upload.
    timeout_secs: int | None = None


#: Methods a route may declare. The catch-all dispatches on these and nothing else.
_ROUTE_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH"})
#: Longest route path accepted from an app (relative to its namespace).
_MAX_ROUTE_PATH = 512

#: Seconds an app's route handler may run before the first bytes of its response go
#: out. A handler still silent then is cancelled and the client gets a 504, before a
#: remote tunnel gives up on the request at about 100 s and leaves the handler
#: running. A response already started (a stream, a long download) is not cut. The
#: relay to an app's own backend process bounds a request the same way
#: (``routes_proxy._PROXY_TIMEOUT``).
_APP_ROUTE_TIMEOUT_SECS: float = 45.0
#: The highest ``timeout_secs`` a route may ask for.
_MAX_ROUTE_TIMEOUT_SECS = 3600
#: Seconds between checks of a GET handler's connection for a client that left.
_DISCONNECT_POLL_SECS = 1.0
#: Request key a core route that hands its request to :meth:`RouteRegistry.dispatch`
#: sets to the seconds its own caller waits (an agent tool's ``timeoutSeconds``). The
#: handler's bound is then at least that long.
APP_ROUTE_BOUND_KEY = "kiro_crew.app_route_bound_secs"


def _route_fields(route: object) -> tuple[str, str, Callable[..., Any]] | None:
    """``(method, path, handler)`` for one item a ``routes`` hook returned, or None.

    Structural on purpose: an installed app returns its OWN dataclass with these
    three attributes instead of importing :class:`AppRoute`, because a
    ``kiro_crew`` import pins the app to one wheel's private layout. An
    :class:`AppRoute` is read as before. Any other object is accepted only when
    ``method`` is a str naming one of :data:`_ROUTE_METHODS` (any case),
    ``path`` is a str of at most :data:`_MAX_ROUTE_PATH` characters, and
    ``handler`` is callable; anything else is None and the caller skips it.
    The method comes back uppercased; the path is returned as given.
    """
    if isinstance(route, AppRoute):
        return route.method.upper(), route.path, route.handler
    method = getattr(route, "method", None)
    path = getattr(route, "path", None)
    handler = getattr(route, "handler", None)
    if not isinstance(method, str) or method.upper() not in _ROUTE_METHODS:
        return None
    if not isinstance(path, str) or len(path) > _MAX_ROUTE_PATH:
        return None
    if not callable(handler):
        return None
    return method.upper(), path, handler


def _route_timeout_secs(app_name: str, route: object) -> int | None:
    """The ``timeout_secs`` one route item asks for, or None for the default bound.

    Read structurally, as :func:`_route_fields` reads the rest, so an app's own route
    class may carry it. Anything but a whole number from 1 to
    :data:`_MAX_ROUTE_TIMEOUT_SECS` (a ``bool`` included) logs one warning and keeps
    the default: the route still registers.
    """
    value = getattr(route, "timeout_secs", None)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        shown = type(value).__name__
    elif 1 <= value <= _MAX_ROUTE_TIMEOUT_SECS:
        return value
    else:
        shown = str(value)
    logger.warning(
        "App %s route: timeout_secs must be a whole number of seconds from 1 to %d, "
        "not %s; the %g s default applies",
        app_name,
        _MAX_ROUTE_TIMEOUT_SECS,
        shown,
        _APP_ROUTE_TIMEOUT_SECS,
    )
    return None


# ---------------------------------------------------------------------------
# Path pattern matching
# ---------------------------------------------------------------------------

# Matches {param_name} segments in route paths
_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _compile_pattern(path: str) -> tuple[re.Pattern[str], list[str]]:
    """Compile a route path with {params} into a regex pattern.

    Returns (compiled_regex, list_of_param_names).
    """
    params: list[str] = []
    regex_parts: list[str] = []
    last_end = 0

    for match in _PARAM_RE.finditer(path):
        # Literal segment before this param
        literal = path[last_end : match.start()]
        regex_parts.append(re.escape(literal))
        # Param segment — match anything except /
        params.append(match.group(1))
        regex_parts.append(r"([^/]+)")
        last_end = match.end()

    # Trailing literal
    regex_parts.append(re.escape(path[last_end:]))
    pattern = re.compile("^" + "".join(regex_parts) + "$")
    return pattern, params


class _HandlerWatch:
    """Ends one app handler at its bound, or when its GET client has left.

    Both end it the same way, by expiring the ``asyncio.timeout`` the handler runs
    under, so the cancel and its ``uncancel`` stay the standard library's. At the
    deadline a handler whose response has already started is left to run.
    """

    def __init__(
        self,
        request: web.Request,
        bound: asyncio.Timeout,
        limit: float,
        *,
        watch_client: bool,
    ) -> None:
        self._request = request
        self._bound = bound
        self._loop = asyncio.get_running_loop()
        self.client_gone = False
        self._fired = False
        self._deadline: asyncio.TimerHandle | None = self._loop.call_later(limit, self._at_deadline)
        self._poll: asyncio.TimerHandle | None = None
        if watch_client:
            self._poll = self._loop.call_later(_DISCONNECT_POLL_SECS, self._check_client)

    def _fire(self) -> None:
        self._fired = True
        self.stop()
        self._bound.reschedule(self._loop.time())

    def _at_deadline(self) -> None:
        self._deadline = None
        if self._fired:
            return
        if self._request.writer.output_size > 0:
            return  # the response has started: a stream or a long download runs on
        self._fire()

    def _check_client(self) -> None:
        self._poll = None
        if self._fired:
            return
        transport = self._request.transport
        if transport is None or transport.is_closing():
            self.client_gone = True
            self._fire()
            return
        self._poll = self._loop.call_later(_DISCONNECT_POLL_SECS, self._check_client)

    def stop(self) -> None:
        for handle in (self._deadline, self._poll):
            if handle is not None:
                handle.cancel()
        self._deadline = self._poll = None


def _ended_by_watch(
    app_name: str, route_name: str, limit: float, watch: _HandlerWatch
) -> web.Response:
    """The answer for a handler :class:`_HandlerWatch` ended."""
    if watch.client_gone:
        # Nobody reads this answer; aiohttp drops it on the closed connection.
        logger.debug("App %s route %s: client left, handler cancelled", app_name, route_name)
        return web.Response(status=499, reason="Client Closed Request")
    logger.warning("App %s route %s timed out: no response after %g s", app_name, route_name, limit)
    return web.json_response(
        {
            "error": "app route timed out",
            "code": "app_route_timeout",
            "app": app_name,
            "route": route_name,
        },
        status=504,
    )


def _has_params(path: str) -> bool:
    """Check if a path contains {param} segments."""
    return bool(_PARAM_RE.search(path))


def _match_path_pattern(route_pattern: str, actual_path: str) -> dict[str, str] | None:
    """Try to match actual_path against a route pattern with {params}.

    Returns dict of matched params or None if no match.
    """
    compiled, param_names = _compile_pattern(route_pattern)
    m = compiled.match(actual_path)
    if not m:
        return None
    return dict(zip(param_names, m.groups()))


# ---------------------------------------------------------------------------
# Route Registry
# ---------------------------------------------------------------------------


@dataclass
class _RegisteredRoute:
    """Internal representation of a registered route."""

    method: str
    path: str  # original path pattern (e.g. "/tasks/{task_id}")
    handler: Callable[[web.Request, AppContext], Awaitable[web.Response]]
    has_params: bool
    compiled: re.Pattern[str] | None = None
    param_names: list[str] | None = None
    timeout_secs: int | None = None  # None: _APP_ROUTE_TIMEOUT_SECS


class RouteRegistry:
    """Middleware-based soft routing for app-provided HTTP handlers.

    Instead of registering routes directly with aiohttp's UrlDispatcher
    (which doesn't support removal), this maintains an internal routing
    table and dispatches via a catch-all handler.
    """

    def __init__(self, app: web.Application) -> None:
        self._app = app
        self._routes: dict[str, list[_RegisteredRoute]] = {}  # app_name -> routes
        self._contexts: dict[str, AppContext] = {}  # app_name -> context
        self._catch_all: web.AbstractResource | None = None

    @property
    def http_app(self) -> web.Application:
        """The aiohttp Application this registry dispatches on.

        Read by the hooks wiring to fill ``AppContext.http_app``. Exposed as a
        property so that wiring does not reach into ``_app``: the registry is the
        one component the gateway already hands the Application to, so it is the
        honest place to ask, and a read-only property keeps it from being
        reassigned by a caller that only meant to look.
        """
        return self._app

    def ensure_catch_all(self) -> None:
        """Register the catch-all route on the aiohttp app (idempotent)."""
        if self._catch_all is not None:
            return
        route = self._app.router.add_route("*", "/api/apps/{app_name}/{path:.*}", self.dispatch)
        self._catch_all = route.resource
        logger.info("Route Registry catch-all registered")

    async def register_app_routes(
        self,
        app_name: str,
        app_dir: Path,
        hook_path: str,
        ctx: AppContext,
    ) -> list[str]:
        """Load route module and add routes to internal table.

        Returns list of registered route descriptions (for logging).
        Sets health_status to degraded on failure.
        """
        try:
            register_fn = load_app_module(app_name, app_dir, hook_path)
        except (ImportError, ValueError) as exc:
            logger.error("Failed to load route module for app %s: %s", app_name, exc)
            ctx.health.mark_degraded(f"Route module load failed: {exc}")
            return []

        try:
            routes = register_fn(ctx)
        except Exception as exc:
            logger.error(
                "Route registration function failed for app %s: %s",
                app_name,
                exc,
                exc_info=True,
            )
            ctx.health.mark_degraded(f"Route registration failed: {exc}")
            return []

        if not isinstance(routes, list):
            logger.error(
                "App %s route function returned %s, expected a list of routes",
                app_name,
                type(routes).__name__,
            )
            ctx.health.mark_degraded("Route function returned non-list")
            return []

        registered: list[_RegisteredRoute] = []
        descriptions: list[str] = []

        for route in routes:
            fields = _route_fields(route)
            if fields is None:
                logger.warning("App %s: skipping non-route item: %s", app_name, type(route))
                continue

            method, raw_path, handler = fields
            path = raw_path if raw_path.startswith("/") else f"/{raw_path}"

            rr = _RegisteredRoute(
                method=method,
                path=path,
                handler=handler,
                has_params=_has_params(path),
                timeout_secs=_route_timeout_secs(app_name, route),
            )
            if rr.has_params:
                rr.compiled, rr.param_names = _compile_pattern(path)

            core_route = self._core_route_answering(app_name, method, path)
            if core_route:
                logger.warning(
                    "App %s route %s /api/apps/%s%s is answered by the gateway's own route %s "
                    "first, so the app's handler is not reached at that path",
                    app_name,
                    method,
                    app_name,
                    path,
                    core_route,
                )

            registered.append(rr)
            descriptions.append(f"{method} /api/apps/{app_name}{path}")

        self._routes[app_name] = registered
        self._contexts[app_name] = ctx
        self.ensure_catch_all()

        logger.info(
            "Registered %d route(s) for app %s: %s",
            len(registered),
            app_name,
            descriptions,
        )
        return descriptions

    def _core_route_answering(self, app_name: str, method: str, path: str) -> str | None:
        """The core route aiohttp answers ``method`` on this app route with, if any.

        Core mounts its own routes in an app's namespace before the catch-all
        (``manifest.CORE_APP_ROUTE_SEGMENTS``) and aiohttp tries them in that order, so
        an app route one of them also matches is not reached at its path for that method.
        Only a path under a reserved first segment can be one; a ``{param}`` stands for
        one segment.
        """
        if path.split("/", 2)[1] not in CORE_APP_ROUTE_SEGMENTS:
            return None
        target = f"/api/apps/{app_name}" + _PARAM_RE.sub("x", path)
        for resource in self._app.router.resources():
            if resource is self._catch_all:
                break
            info = resource.get_info()
            pattern = info.get("pattern")
            matched = pattern.fullmatch(target) if pattern else info.get("path") == target
            if matched and any(route.method in (method, "*") for route in resource):
                return resource.canonical
        return None

    def deregister_app_routes(self, app_name: str) -> None:
        """Remove all routes for an app from internal table + unload modules."""
        removed = self._routes.pop(app_name, None)
        self._contexts.pop(app_name, None)
        unload_app_modules(app_name)
        if removed:
            logger.info("Deregistered %d route(s) for app %s", len(removed), app_name)

    def get_registered_apps(self) -> list[str]:
        """Return list of app names with registered routes."""
        return list(self._routes.keys())

    def serves(self, app_name: str, method: str, path: str) -> bool:
        """Whether *app_name* registered a route with exactly this method and path.

        Exact only, as :meth:`dispatch` tries first: a parameterised pattern is never
        read as serving a fixed path.
        """
        path = path if path.startswith("/") else f"/{path}"
        return any(
            r.method == method and r.path == path and not r.has_params
            for r in self._routes.get(app_name, ())
        )

    async def call_owner_action(self, app_name: str, path: str, request: Any) -> web.Response:
        """Run *app_name*'s exact ``POST`` route at *path* for core's owner action call.

        *request* is core's own call object (``apps.owner_action_calls.OwnerActionCall``),
        never a network request. Only the app's own registered route answers, behind the
        same exception boundary as :meth:`dispatch`.
        """
        path = path if path.startswith("/") else f"/{path}"
        ctx = self._contexts.get(app_name)
        route = next(
            (
                r
                for r in self._routes.get(app_name, ())
                if r.method == "POST" and r.path == path and not r.has_params
            ),
            None,
        )
        if route is None or ctx is None:
            return web.json_response({"error": "not found", "code": "not_found"}, status=404)
        return await self._call_handler(app_name, route, request, ctx)

    async def _call_handler(
        self,
        app_name: str,
        route: _RegisteredRoute,
        request: web.Request,
        ctx: AppContext,
    ) -> web.Response:
        """Run an app's route handler behind core's exception boundary and bounds.

        An app handler that raises is the app's bug, but without this boundary
        aiohttp writes a full ``Error handling request`` traceback per request and
        the dashboard gets an opaque 500. Here it becomes one WARNING naming the
        app and route and a 502 JSON body. ``HTTPException``
        is a handler's deliberate response and ``CancelledError`` is a shutdown,
        or a disconnect on a server that cancels handlers itself: both propagate
        unchanged.

        The handler runs under three bounds. One that has not started its response
        within its limit (``timeout_secs``, else :data:`_APP_ROUTE_TIMEOUT_SECS`, and
        never below :data:`APP_ROUTE_BOUND_KEY`) is cancelled, with one WARNING and
        a 504 JSON body. A GET handler is cancelled
        when its client disconnects, since the gateway's server does not cancel
        handlers itself; other methods run on, as their work may change state. And
        the default-executor calls it makes run on the ``mc-app`` pool
        (``executors.APP_ROUTE_SCOPE``).
        """
        route_name = f"{route.method} {route.path}"
        limit = max(
            route.timeout_secs or _APP_ROUTE_TIMEOUT_SECS, request.get(APP_ROUTE_BOUND_KEY) or 0
        )
        watch: _HandlerWatch | None = None
        # Off the loop and before the scope is set, so it runs on the shared pool.
        await prepare_app_pool()
        scope = APP_ROUTE_SCOPE.set(app_name)
        try:
            async with asyncio.timeout(None) as bound:
                watch = _HandlerWatch(request, bound, limit, watch_client=route.method == "GET")
                try:
                    return await route.handler(request, ctx)
                finally:
                    watch.stop()
        except (web.HTTPException, asyncio.CancelledError):
            raise
        except Exception as exc:
            if isinstance(exc, TimeoutError) and watch is not None and bound.expired():
                return _ended_by_watch(app_name, route_name, limit, watch)
            logger.warning(
                "App %s route %s failed: %s: %s",
                app_name,
                route_name,
                type(exc).__name__,
                exc,
            )
            logger.debug("App %s route %s traceback", app_name, route_name, exc_info=True)
            return RouteFailed(
                text=json.dumps(
                    {
                        "error": "app route failed",
                        "code": ROUTE_FAILED,
                        "app": app_name,
                        "route": route_name,
                    }
                ),
                status=502,
                content_type="application/json",
            )
        finally:
            APP_ROUTE_SCOPE.reset(scope)

    async def dispatch(self, request: web.Request) -> web.Response:
        """Catch-all handler that dispatches to registered app routes.

        Supports both exact paths and path parameters.
        Matching priority: exact match first, then pattern match.
        """
        app_name = request.match_info.get("app_name", "")
        path = "/" + request.match_info.get("path", "")
        method = request.method

        app_routes = self._routes.get(app_name)
        if not app_routes:
            sel().log_api_access(
                caller=f"app:{app_name}",
                operation="app_route_dispatch",
                outcome="not_found",
                resources=f"{method} {path}",
            )
            return web.json_response({"error": "not found"}, status=404)

        ctx = self._contexts.get(app_name)
        if not ctx:
            return web.json_response({"error": "app context not found"}, status=500)

        # Try exact match first (faster for most routes)
        for route in app_routes:
            if route.method == method and route.path == path and not route.has_params:
                sel().log_api_access(
                    caller=f"app:{app_name}",
                    operation="app_route_dispatch",
                    outcome="ok",
                    resources=f"{method} {path}",
                )
                return await self._call_handler(app_name, route, request, ctx)

        # Try pattern match (path params like {task_id})
        for route in app_routes:
            if route.method != method or not route.has_params:
                continue
            if route.compiled is None:
                continue
            m = route.compiled.match(path)
            if m and route.param_names:
                # Inject matched path params into match_info
                for name, value in zip(route.param_names, m.groups()):
                    request.match_info[name] = value
                sel().log_api_access(
                    caller=f"app:{app_name}",
                    operation="app_route_dispatch",
                    outcome="ok",
                    resources=f"{method} {path}",
                )
                return await self._call_handler(app_name, route, request, ctx)

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation="app_route_dispatch",
            outcome="not_found",
            resources=f"{method} {path}",
        )
        return web.json_response({"error": "not found"}, status=404)
