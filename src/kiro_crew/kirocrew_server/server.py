"""The Kiro Crew Server web app: assembly, the front middlewares and the lifecycle.

:func:`build_context` opens the records and the signing key for a config;
:func:`build_app` assembles the parts; :func:`serve` runs it.

How the parts are assembled (the seam each part codes against):

1. The app starts with one middleware, :func:`front_middleware`. It answers
   ``/healthz``, applies the trusted proxy rules (``X-Forwarded-For`` and
   ``X-Forwarded-Proto`` are read only from a peer in ``trusted_proxies``) and
   refuses a ``Host`` that is not the public host (421).
2. This module then appends :func:`~api_common.api_errors`,
   :func:`~setup.setup_middleware` (a server with no admin answers only its
   setup) and :func:`~web_auth.auth_middleware`, and the sign-in routes, the API
   and the client connect pages (:mod:`.connect_page`) register.
3. ``sandboxes.install`` (the runner API and the pools' services) and
   ``portal.install`` run last; a middleware either appends runs inside sign-in,
   with the member already on the request.

Every ``install`` is ``install(app, ctx) -> None`` and may append middlewares,
add routes, and hang startup or cleanup work on the app. The middleware list is
frozen when the app starts.

Response headers come from one place, :data:`CONTENT_SECURITY_POLICY`, set on every
response unless a handler already chose its own. No other site may frame the
portal (``frame-ancestors 'self'``).

The access log names the method, the path without its query, the status and the
time: a query can hold an authorization code or a one-time ticket.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import ipaddress
import logging
import ssl
import time
from typing import AsyncIterator, Callable, Optional

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from kiro_crew.kirocrew_server import api, settings, setup, web_auth
from kiro_crew.kirocrew_server.api_common import Handler
from kiro_crew.kirocrew_server.config import ServerConfig
from kiro_crew.kirocrew_server.context import CONTEXT_KEY, ServerContext, context_of
from kiro_crew.kirocrew_server.oidc import HttpFetcher
from kiro_crew.kirocrew_server.store import SERVING_BUSY_SECONDS, Store

logger = logging.getLogger(__name__)

HEALTH_PATH = "/healthz"
#: The largest body any part reads whole.
MAX_REQUEST_BYTES = 1024 * 1024
PRUNE_INTERVAL_SECONDS = 300
SHUTDOWN_TIMEOUT_SECONDS = 10
HSTS_MAX_AGE_SECONDS = 365 * 86400
#: Connections the kernel queues before the server accepts them. aiohttp's 128
#: overflows when every runner polls again at once after a restart, and a runner
#: whose dial is dropped waits out its backoff before it tries again.
LISTEN_BACKLOG = 4096
#: The collector's generation thresholds while serving (see ``tune_gc``).
GC_THRESHOLDS = (10_000, 10, 100)


# -- hosts and proxies ----------------------------------------------------------------


def _hostname(host: str) -> str:
    """The name in a ``Host`` header, lower-cased, without its port or a final dot."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1] if "]" in host else ""
    return host.rpartition(":")[0].rstrip(".") if ":" in host else host.rstrip(".")


def is_public_host(config: ServerConfig, host: str) -> bool:
    """Whether ``host`` (a ``Host`` header) names this server's public host."""
    name = _hostname(host)
    return bool(name) and name == config.public_host.lower()


def _networks(config: ServerConfig) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(entry, strict=False) for entry in config.trusted_proxies]


def _is_trusted(
    address: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in networks)


def forwarded_client(
    peer: str,
    forwarded_for: list[str],
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> str:
    """The client address behind a trusted proxy chain; ``peer`` when not trusted.

    ``X-Forwarded-For`` is read right to left: each trusted proxy appends the
    address it saw, so the first address from the right that is not a trusted
    proxy is the client. Anything left of it was written by the client itself.
    """
    if not _is_trusted(peer, networks):
        return peer
    hops = [h.strip() for value in forwarded_for for h in value.split(",") if h.strip()]
    client = peer
    for hop in reversed(hops):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            break
        client = hop
        if not _is_trusted(hop, networks):
            break
    return client


# -- headers ---------------------------------------------------------------------------


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'self'; "
    "frame-ancestors 'self'"
)


async def _security_headers(request: web.Request, response: web.StreamResponse) -> None:
    config = context_of(request.app).config
    headers = response.headers
    headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if config.public_url.startswith("https://"):
        headers.setdefault("Strict-Transport-Security", f"max-age={HSTS_MAX_AGE_SECONDS}")


# -- middlewares -----------------------------------------------------------------------


@web.middleware
async def front_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.path == HEALTH_PATH and request.method in ("GET", "HEAD"):
        return web.Response(text="ok", headers={"Cache-Control": "no-store"})
    config = context_of(request.app).config
    if not is_public_host(config, request.host):
        return web.Response(status=421, text="Unknown host.")
    networks = _networks(config)
    peer = request.remote or ""
    if networks and _is_trusted(peer, networks):
        client = forwarded_client(peer, request.headers.getall("X-Forwarded-For", []), networks)
        proto = request.headers.get("X-Forwarded-Proto", "").rpartition(",")[2].strip().lower()
        if proto in ("http", "https"):
            request = request.clone(remote=client, scheme=proto)
        else:
            request = request.clone(remote=client)
    return await handler(request)


# -- the app ---------------------------------------------------------------------------


def build_context(config: ServerConfig, *, clock: Callable[[], float] = time.time) -> ServerContext:
    """Open the records the config names.

    ``config`` is what ``server.json`` says; the context runs with it merged with
    the settings saved in the portal (:mod:`.settings`), which raises
    :class:`~kiro_crew.kirocrew_server.config.ConfigError` when the two do not
    agree.
    """
    store = Store.open(config.home, clock=clock, busy_timeout=SERVING_BUSY_SECONDS)
    ctx = ServerContext(config=config, store=store, clock=clock)
    try:
        # Every hand-registered runner serves the static runners' pool.
        store.ensure_static_pool()
        # Compute is shared through groups; the first start shares it all as Default.
        store.ensure_default_compute_group()
        ctx.config = settings.build(ctx, config)
    except BaseException:
        store.close()
        raise
    return ctx


async def _prune_forever(ctx: ServerContext, interval: float) -> None:
    while True:
        try:
            # One batch per call, so a large backlog never holds the event loop.
            while await ctx.store.call(ctx.store.prune):
                await asyncio.sleep(0)
            for member_id in await ctx.store.call(ctx.store.forget_disabled_members):
                await ctx.store.call(ctx.audit, "upkeep", "member.secrets_deleted", member_id)
        except Exception:  # noqa: BLE001 - upkeep must outlive one failed pass
            logger.exception("Kiro Crew Server: pruning expired records failed")
        await asyncio.sleep(interval)


def _upkeep(
    ctx: ServerContext, interval: float
) -> Callable[[web.Application], AsyncIterator[None]]:
    async def upkeep(_app: web.Application) -> AsyncIterator[None]:
        ctx.store.start_checkpointer()
        task = asyncio.create_task(_prune_forever(ctx, interval), name="kirocrew-server-prune")
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        ctx.store.stop_checkpointer()

    return upkeep


def build_app(
    ctx: ServerContext,
    *,
    fetcher: Optional[HttpFetcher] = None,
    prune_interval: float = PRUNE_INTERVAL_SECONDS,
) -> web.Application:
    """The whole server for ``ctx``; see the module docstring for the order of parts."""
    from kiro_crew.kirocrew_server import connect_page, portal, sandboxes

    app = web.Application(client_max_size=MAX_REQUEST_BYTES, middlewares=[front_middleware])
    app[CONTEXT_KEY] = ctx
    app.middlewares.append(api.api_errors)
    app.middlewares.append(setup.setup_middleware)
    app.middlewares.append(web_auth.auth_middleware)
    setup.install(app, ctx)
    web_auth.install(app, ctx, fetcher)
    api.install(app, ctx)
    connect_page.install(app, ctx)
    sandboxes.install(app, ctx)
    portal.install(app, ctx)
    app.on_response_prepare.append(_security_headers)
    app.cleanup_ctx.append(_upkeep(ctx, prune_interval))
    return app


class AccessLogger(AbstractAccessLogger):
    """One line per request with the path only: a query may carry a code or a ticket."""

    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        self.logger.info(
            '%s "%s %s" %s %.3fs',
            request.remote or "-",
            request.method,
            request.path,
            response.status,
            time,
        )


def tls_context(config: ServerConfig) -> Optional[ssl.SSLContext]:
    if not config.tls_cert:
        return None
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(config.tls_cert, config.tls_key)
    return context


def tune_gc() -> None:
    """Keep the collector's pauses off the event loop: fewer, cheaper full collections.

    With thousands of runner polls held, a full collection walks every object they
    own and holds the event loop for as long, stalling every request at once. Freezing what exists at start takes the
    imported modules out of every later walk, and a larger first-generation
    threshold lets a request's short-lived objects die young instead of being
    promoted into the generation a full collection walks.
    """
    gc.collect()
    gc.freeze()
    gc.set_threshold(*GC_THRESHOLDS)


def serve(config: ServerConfig) -> None:
    """Run the server until interrupted; a signal stops it gracefully."""
    ctx = build_context(config)
    app = build_app(ctx)
    tune_gc()
    setup.announce(ctx)
    tls = tls_context(config)
    scheme = "https" if tls else "http"
    logger.info(
        "Kiro Crew Server: listening on %s://%s:%s for %s",
        scheme,
        config.listen_host,
        config.listen_port,
        config.public_url,
    )
    try:
        web.run_app(
            app,
            host=config.listen_host,
            port=config.listen_port,
            ssl_context=tls,
            shutdown_timeout=SHUTDOWN_TIMEOUT_SECONDS,
            backlog=LISTEN_BACKLOG,
            access_log_class=AccessLogger,
            print=None,
        )
    finally:
        ctx.store.close()
