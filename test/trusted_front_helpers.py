"""A gateway on two loopback ports for the ``test_trusted_front_*`` family.

``serve`` builds the front of the dashboard chain (the relay-path rule, the relay-header
strip, the entry gate, the trusted-front layer, a recording layer, then token auth) over
a few plain routes, and opens the gateway's own port and a trusted-front port on one
runner. Each test sends the same request to one or both.

The front's credential is checked by a test double, ``FakeVerifier``: plain text,
``pass/<subject>/<seconds left>``, in a test-only header (``front_pass``).
"""

from __future__ import annotations

import asyncio
import math
import time
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from kiro_crew.dashboard import entry_gate, server, trusted_front
from kiro_crew.dashboard.kiro_relay.ingress import relay_ingress_middleware
from kiro_crew.dashboard.origin import (
    check_ws_origin,
    is_direct_local_request,
    is_https_request,
    is_proxied_request,
    is_trusted_front_request,
)
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.platform import context as platform_context
from kiro_crew.platform.interfaces import VerifiedFront
from kiro_crew.shared_crew.identity import actor_of

OWNER = "owner"
#: What the front calls the owner. Any opaque string; the front's own namespace.
SUBJECT = "front-subject-0001"
#: The header the test verifier reads its credential from.
PASS_HEADER = "X-Test-Pass"
#: The refusal of a request the port does not admit.
REFUSED = (403, "trusted_front_refused")
INTERNAL_SECRET = "internal-secret-for-tests"
STRICT = "/api/strict"
PROBE = "/api/probe"
SOCKET = "/api/socket"
STREAM = "/api/stream"
#: How long :data:`STREAM` stays open on its own, past any deadline a test sets.
STREAM_HOLD_SECS = 30.0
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


def front_pass(subject: str = SUBJECT, left: float | None = 600.0) -> dict[str, str]:
    """The header that carries a credential for *subject*, in date for *left* seconds.

    ``None`` for *left* is a credential that names no expiry.
    """
    return {PASS_HEADER: f"pass/{subject}/{'' if left is None else left}"}


class FakeVerifier:
    """Reads ``pass/<subject>/<seconds left>``; *behaviour* forces a failure."""

    def __init__(self, behaviour: str = "", headers: tuple[str, ...] = (PASS_HEADER,)) -> None:
        self.behaviour = behaviour
        self.headers = headers
        self.seen: list[dict[str, str]] = []
        #: The ``entry`` each ``verify`` call named.
        self.entries: list[str] = []
        #: Lets a verifier that holds on to a cancelled call go, at the test's end.
        self.release = asyncio.Event()

    def credential_headers(self) -> tuple[str, ...]:
        if self.behaviour == "headers_raise":
            raise RuntimeError("cannot tell")
        return self.headers

    async def verify(self, headers, *, entry=""):
        self.seen.append(dict(headers))
        self.entries.append(entry)
        if self.behaviour == "raises":
            raise ValueError("bad credential")
        if self.behaviour == "slow":
            await asyncio.Event().wait()
        if self.behaviour in ("late_owner", "stalls_in_cleanup"):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if self.behaviour == "stalls_in_cleanup":
                    await self.release.wait()
            return VerifiedFront(subject=SUBJECT, expires_at=None)
        if self.behaviour == "none":
            return None
        if self.behaviour == "wrong_type":
            return {"subject": SUBJECT, "expires_at": None}
        if self.behaviour == "no_subject_field":
            return SimpleNamespace(expires_at=None)
        if self.behaviour == "no_expiry_field":
            return SimpleNamespace(subject=SUBJECT)
        if self.behaviour == "bytes_subject":
            return VerifiedFront(subject=SUBJECT.encode(), expires_at=None)
        kind, _, rest = headers.get(PASS_HEADER, "").partition("/")
        if kind != "pass":
            return None
        subject, _, left = rest.rpartition("/")
        if self.behaviour == "empty_subject":
            subject = ""
        if self.behaviour == "nan":
            return VerifiedFront(subject=subject, expires_at=math.nan)
        if self.behaviour == "bool":
            return VerifiedFront(subject=subject, expires_at=True)
        if self.behaviour == "beyond_float":
            return VerifiedFront(subject=subject, expires_at=10**400)
        if self.behaviour == "issued":
            return VerifiedFront(subject=subject, expires_at=None, issued_at=time.time())
        return VerifiedFront(
            subject=subject, expires_at=time.time() + float(left) if left else None
        )


def install_verifier(monkeypatch) -> FakeVerifier:
    """Make a :class:`FakeVerifier` the verifier ``current_context()`` answers with."""
    fake = FakeVerifier()
    # A composed context always names its profile; the stock one is standalone.
    context = SimpleNamespace(front_verifier=fake, profile=platform_context.PROFILE_STANDALONE)
    monkeypatch.setattr(platform_context, "current_context", lambda: context)
    return fake


async def _probe(request: web.Request) -> web.Response:
    principal = actor_of(request).principal
    return web.json_response(
        {
            "user": request.get("user", ""),
            "app": request.get("app"),
            "auth_token": request.get("auth_token"),
            "internal_auth": request.get("internal_auth") is True,
            "remote": request.remote,
            "direct_local": is_direct_local_request(request),
            "forwarded": is_proxied_request(request),
            "https": is_https_request(request),
            "headers": sorted(name.lower() for name in request.headers),
            "state": sorted(str(key) for key in request.keys()),
            "provenance": principal.provenance.value,
            "principal": principal.id,
        }
    )


async def _reached(request: web.Request) -> web.Response:
    return web.Response(text="reached")


async def _stream(request: web.Request) -> web.StreamResponse:
    """An event stream that stays open until the client or the server ends it."""
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await resp.prepare(request)
    await resp.write(b"data: open\n\n")
    await asyncio.sleep(STREAM_HOLD_SECS)
    await resp.write(b"data: still-open\n\n")
    return resp


async def _socket(request: web.Request) -> web.StreamResponse:
    """A WebSocket route that checks its origin the way the dashboard's own do."""
    check_ws_origin(request)
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.send_str(str(request.get("user", "")))
    await ws.close()
    return ws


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
        #: What the layer between the trusted-front layer and token auth saw, and
        #: the header names each of those requests carried.
        self.seen: list[dict] = []
        self.headers: list[list[str]] = []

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
    routes=(),
    owner_id: str = OWNER,
):
    """Yield a :class:`Fronted` whose trusted-front port runs under *settings*.

    ``None`` opens no trusted-front port and leaves the holder empty, as a gateway
    with the feature off does; ``front_port`` is then ``0``. *inner* holds layers a
    test puts inside token auth. *barriers* adds the host canonicalization, the
    ``Host`` barrier and the CSRF barrier where the dashboard chain has them, and
    *policy* the chain's own response header policy layer between the last two.
    *routes* are ``(method, path, handler)`` rows served beside the fixture's own.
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
        served[0].headers.append(sorted(name.lower() for name in request.headers))
        return await handler(request)

    between = [
        *(
            [
                server.build_host_canonical_redirect("localhost"),
                server._make_host_validation_middleware("dashboard_user"),
            ]
            if barriers
            else []
        ),
        *([header_policy_layer()] if policy else []),
        *([server._make_csrf_middleware("dashboard_user")] if barriers else []),
    ]
    app = web.Application(
        middlewares=[
            relay_ingress_middleware(strict_internal_paths=strict),
            relay_header_strip_middleware,
            entry_gate.entry_gate_middleware,
            trusted_front.trusted_front_middleware(strict_internal_paths=strict),
            _record,
            *between,
            token_auth_middleware(
                internal_paths=strict,
                internal_secret=INTERNAL_SECRET,
                trusted_front=ref,
            ),
            *inner,
        ]
    )
    app["state"] = SimpleNamespace(owner_id=owner_id)
    #: The gateway's own origins; filled in once its port is known.
    app["allowed_origins"] = set()
    app[entry_gate.ENTRY_GATE_APP_KEY] = entry_gate.GateRef()
    app[trusted_front.TRUSTED_FRONT_APP_KEY] = ref
    app.on_response_prepare.append(trusted_front.note_socket)
    for method in ("GET", "POST"):
        app.router.add_route(method, PROBE, _probe)
        for path in ROUTES:
            app.router.add_route(method, path, _reached)
    for method, path, handler in routes:
        app.router.add_route(method, path, handler)
    app.router.add_get(SOCKET, _socket)
    app.router.add_get(STREAM, _stream)
    client = TestClient(TestServer(app, host="127.0.0.1"))
    try:
        await client.start_server()
        app["allowed_origins"].update(
            {f"http://127.0.0.1:{client.port}", f"http://localhost:{client.port}"}
        )
        front_port = 0
        if settings is not None:
            runner = client.server.runner
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            front_port = next(addr[1] for addr in runner.addresses if addr[1] != client.port)
            ref.settings = settings
            ref.gate = trusted_front.TrustedFrontGate(port=front_port)
        served.append(Fronted(client, front_port, ref))
        yield served[0]
    finally:
        await client.close()


async def refusal(resp) -> tuple[int, str]:
    """The status and ``code`` of a refusal this feature answers."""
    return resp.status, (await resp.json())["code"]
