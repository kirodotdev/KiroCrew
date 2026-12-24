"""A gateway on two loopback ports for the ``test_trusted_front_*`` family.

``serve`` builds the front of the dashboard chain (the relay-path rule, the relay-header
strip, the entry gate, the trusted-front layer, a recording layer, then token auth) over
a few plain routes, and opens the gateway's own port and a trusted-front port on one
runner. Each test sends the same request to one or both.
"""

from __future__ import annotations

from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from kiro_crew.dashboard import entry_gate, server, trusted_front
from kiro_crew.dashboard.kiro_relay.ingress import relay_ingress_middleware
from kiro_crew.dashboard.origin import (
    is_direct_local_request,
    is_proxied_request,
    is_trusted_front_request,
)
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware
from kiro_crew.dashboard.token_auth import token_auth_middleware

OWNER = "owner"
INTERNAL_SECRET = "internal-secret-for-tests"
STRICT = "/api/strict"
PROBE = "/api/probe"
#: Routes the fixture serves beside :data:`PROBE`; each answers ``reached``.
ROUTES = (
    "/api/health",
    STRICT,
    f"{STRICT}/child",
    "/api/instances",
    "/api/instances/one",
    "/api/token/local",
    "/api/auth/refresh",
    "/api/secrets",
    "/api/shutdown",
)


async def _probe(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "user": request.get("user", ""),
            "remote": request.remote,
            "direct_local": is_direct_local_request(request),
            "forwarded": is_proxied_request(request),
            "headers": sorted(name.lower() for name in request.headers),
        }
    )


async def _reached(request: web.Request) -> web.Response:
    return web.Response(text="reached")


@web.middleware
async def _through(request: web.Request, handler):
    return await handler(request)


def header_policy_layer():
    """The dashboard chain's own ``no_cache_middleware``, built by its installer."""
    chain = web.Application()
    server._install_dashboard_middlewares(
        chain,
        deny_audit_middleware=_through,
        host_canonical_redirect=_through,
        host_validation_middleware=_through,
        csrf_middleware=_through,
        internal_secret=INTERNAL_SECRET,
        port=25300,
        local_only=True,
        tailnet_trust=None,
        tailnet_host="",
        configured_host="127.0.0.1",
        dashboard_url="",
    )
    return next(mw for mw in chain.middlewares if mw.__name__ == "no_cache_middleware")


class Fronted:
    """A client that sends to the gateway's own port or to the trusted-front port."""

    def __init__(self, client: TestClient, front_port: int, ref: trusted_front.GateRef) -> None:
        self.client = client
        self.front_port = front_port
        self.ref = ref
        #: What the layer between the trusted-front layer and token auth saw.
        self.seen: list[dict] = []

    def url(self, path: str, *, front: bool) -> str:
        port = self.front_port if front else self.client.port
        return f"http://127.0.0.1:{port}{path}"

    async def send(
        self,
        path: str,
        *,
        front: bool,
        method: str = "GET",
        headers=None,
        encoded: bool = False,
        **kwargs,
    ):
        """Send *path*; *encoded* sends it as written, with no normalization."""
        return await self.client.session.request(
            method,
            URL(self.url(path, front=front), encoded=encoded),
            headers=headers,
            allow_redirects=False,
            **kwargs,
        )


async def serve(
    settings: trusted_front.Settings | None,
    *,
    inner=(),
    barriers: bool = False,
    policy: bool = False,
):
    """Yield a :class:`Fronted` whose trusted-front port runs under *settings*.

    ``None`` opens no trusted-front port and leaves the holder empty, as a gateway
    with the feature off does; ``front_port`` is then ``0``. *inner* holds layers a
    test puts inside token auth. *barriers* adds the host canonicalization where the
    dashboard chain has it. *policy* adds the dashboard chain's own response header
    policy layer where that chain has it, just outside token auth.
    """
    ref = trusted_front.GateRef()
    strict = frozenset({STRICT})
    served: list[Fronted] = []

    @web.middleware
    async def _record(request: web.Request, handler):
        served[0].seen.append(
            {
                "path": request.path,
                "remote": request.remote,
                "marked": is_trusted_front_request(request),
                "direct_local": is_direct_local_request(request),
                "forwarded": is_proxied_request(request),
            }
        )
        return await handler(request)

    app = web.Application(
        middlewares=[
            relay_ingress_middleware(strict_internal_paths=strict),
            relay_header_strip_middleware,
            entry_gate.entry_gate_middleware,
            trusted_front.trusted_front_middleware(strict_internal_paths=strict),
            _record,
            *([server.build_host_canonical_redirect("localhost")] if barriers else []),
            *([header_policy_layer()] if policy else []),
            token_auth_middleware(
                internal_paths=strict,
                internal_secret=INTERNAL_SECRET,
                trusted_front=ref,
            ),
            *inner,
        ]
    )
    app["state"] = SimpleNamespace(owner_id=OWNER)
    app[entry_gate.ENTRY_GATE_APP_KEY] = entry_gate.GateRef()
    app[trusted_front.TRUSTED_FRONT_APP_KEY] = ref
    for method in ("GET", "POST"):
        app.router.add_route(method, PROBE, _probe)
        for path in ROUTES:
            app.router.add_route(method, path, _reached)
    client = TestClient(TestServer(app, host="127.0.0.1"))
    try:
        await client.start_server()
        front_port = 0
        if settings is not None:
            runner = client.server.runner
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            front_port = next(addr[1] for addr in runner.addresses if addr[1] != client.port)
            ref.gate = trusted_front.TrustedFrontGate(port=front_port)
        served.append(Fronted(client, front_port, ref))
        yield served[0]
    finally:
        await client.close()


async def refusal(resp) -> tuple[int, str]:
    """The status and ``code`` of a refusal this feature answers."""
    return resp.status, (await resp.json())["code"]
