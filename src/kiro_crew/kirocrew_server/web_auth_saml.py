"""SAML 2.0 sign-in routes: start, assertion consumer service, finish, SP metadata.

Imported by :mod:`kiro_crew.kirocrew_server.web_auth` once a SAML provider is
configured (at start, or by a settings save); its routes answer 404 until then.
Routes, for provider ``<id>``:

* ``GET /auth/login?provider=<id>&next=<path>`` (the shared entry point) sends
  the browser to the IdP with an ``AuthnRequest`` (:mod:`~kiro_crew.kirocrew_server.saml`).
  The request id, the provider and ``next`` stay on the server, keyed by the
  ``RelayState``; the browser gets the same short-lived login cookie an OpenID
  Connect sign-in sets, whose digest the pending entry records.
* ``POST /auth/saml/<id>/acs`` is the assertion consumer service (HTTP-POST
  binding). It verifies the response against the pending request the
  ``RelayState`` names, admits the person, and answers ``303`` to the finish route
  with a one-time handle. It creates no session.
* ``GET /auth/saml/<id>/finish?done=<handle>`` creates the member and the session,
  but only in the browser whose login cookie started this sign-in.
* ``GET /auth/saml/<id>/metadata`` is this server's SP metadata for the IdP admin.

Why the ACS has no CSRF or Origin check, and why the session starts one hop
later: the IdP's page posts the form, so the request is cross-site by design. Its
``Origin`` is the IdP's (or ``null``), and a ``SameSite=Lax`` cookie (both the
login and the session cookie are ``Lax``, and ``__Host-`` names need ``Secure``,
which a loopback ``http://`` trial cannot set) is not sent on a cross-site POST.
What protects the ACS is the response itself: signed by the configured IdP, naming
this server as audience and recipient, and answering a request id this server
issued, once, within ten minutes. What binds the sign-in to the browser that
started it is the finish hop: a top-level ``GET`` after a ``303`` carries ``Lax``
cookies, so the finish route can compare the login cookie with the one recorded
when the sign-in began. A response captured from one person's sign-in and posted
from another browser completes nothing there.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.config import SamlProvider, ServerConfig
from kiro_crew.kirocrew_server.context import ServerContext, context_of
from kiro_crew.kirocrew_server.oidc import (
    METADATA_TTL_SECONDS,
    HttpFetcher,
    Identity,
    OidcError,
    admit,
)
from kiro_crew.kirocrew_server.passwords import address_key
from kiro_crew.kirocrew_server.saml import (
    Expected,
    ReplayCache,
    authn_request_url,
    identity_from_assertion,
    new_request_id,
    verify_response,
)
from kiro_crew.kirocrew_server.saml_metadata import (
    IdpMetadata,
    SamlError,
    parse_idp_metadata,
    sp_metadata,
)
from kiro_crew.kirocrew_server.web_auth import (
    LOGIN_TTL_SECONDS,
    PendingLogins,
    WebAuth,
    _audit,
    _page,
    _redirect,
    _refuse,
    _set_cookie,
    _sign_in,
    login_cookie_name,
    safe_next,
    web_auth_of,
)

logger = logging.getLogger(__name__)

#: How long the handle between the ACS and the finish route lives.
FINISH_TTL_SECONDS = 120
METADATA_ACCEPT = "application/samlmetadata+xml, application/xml;q=0.9, text/xml;q=0.8"


def acs_path(provider_id: str) -> str:
    return f"/auth/saml/{provider_id}/acs"


def metadata_path(provider_id: str) -> str:
    return f"/auth/saml/{provider_id}/metadata"


class SamlClient:
    """One SAML provider: this server's names for it, and the IdP's metadata."""

    def __init__(self, provider: SamlProvider, ctx: ServerContext, fetcher: HttpFetcher) -> None:
        self.provider = provider
        self._ctx = ctx
        self._fetcher = fetcher
        public_url = ctx.config.public_url
        self.acs_url = public_url + acs_path(provider.id)
        self.sp_entity_id = provider.sp_entity_id or public_url + metadata_path(provider.id)
        self._metadata: Optional[IdpMetadata] = None
        self._metadata_at = 0.0
        if not provider.metadata_url:
            self._metadata = IdpMetadata(
                entity_id=provider.idp_entity_id,
                sso_url=provider.sso_url,
                certificates=provider.idp_certificates,
            )

    def __repr__(self) -> str:
        return f"SamlClient(provider={self.provider.id!r})"

    async def metadata(self) -> IdpMetadata:
        """The IdP's metadata: fixed from the config, or read from ``metadata_url`` hourly."""
        now = self._ctx.clock()
        cached = self._metadata
        if cached is not None and (
            not self.provider.metadata_url or now - self._metadata_at < METADATA_TTL_SECONDS
        ):
            return cached
        raw = await self._fetcher.get_bytes(self.provider.metadata_url, accept=METADATA_ACCEPT)
        self._metadata = parse_idp_metadata(raw, entity_id=self.provider.idp_entity_id)
        self._metadata_at = now
        return self._metadata


@dataclass(frozen=True)
class SamlPending:
    """A sign-in between the redirect to the IdP and the ACS, keyed by its RelayState."""

    provider: str
    request_id: str = field(repr=False)
    login_digest: str = field(repr=False)
    next_path: str
    expires_at: float


@dataclass(frozen=True)
class SamlDone:
    """A verified, admitted sign-in waiting for its browser at the finish route."""

    provider: str
    issuer: str
    identity: Identity
    make_admin: bool
    login_digest: str = field(repr=False)
    next_path: str
    expires_at: float


class SamlState:
    def __init__(self, ctx: ServerContext, auth: WebAuth) -> None:
        self._ctx = ctx
        self._fetcher = auth.fetcher
        self.clients: dict[str, SamlClient] = {}
        self.pending: PendingLogins[SamlPending] = PendingLogins(ctx.clock)
        self.done: PendingLogins[SamlDone] = PendingLogins(ctx.clock)
        self.replays = ReplayCache(ctx.clock)

    def reconfigure(self, config: ServerConfig) -> None:
        """Match the clients to ``config``; an unchanged provider keeps its cached metadata."""
        clients: dict[str, SamlClient] = {}
        for provider in config.auth.providers:
            if not isinstance(provider, SamlProvider):
                continue
            existing = self.clients.get(provider.id)
            same = existing is not None and existing.provider == provider
            clients[provider.id] = (
                existing if same and existing else SamlClient(provider, self._ctx, self._fetcher)
            )
        self.clients = clients


def _state(app: web.Application) -> SamlState:
    state: SamlState = web_auth_of(app).saml
    return state


def _client(request: web.Request) -> Optional[SamlClient]:
    return _state(request.app).clients.get(request.match_info.get("provider", ""))


async def _unavailable(ctx: ServerContext, provider_id: str, code: str) -> web.Response:
    logger.warning("Kiro Crew Server: SAML sign-in with %s unavailable (%s)", provider_id, code)
    await _audit(ctx, "auth", "auth.refused", reason=code, provider=provider_id)
    return _page(502, "Sign-in unavailable", "The identity provider could not be reached.")


async def start_login(request: web.Request, client: SamlClient) -> web.StreamResponse:
    ctx = context_of(request.app)
    try:
        metadata = await client.metadata()
    except (OidcError, SamlError) as exc:
        return await _unavailable(ctx, client.provider.id, exc.code)
    login_key = secrets.token_urlsafe(32)
    request_id = new_request_id()
    now = ctx.clock()
    relay_state = _state(request.app).pending.add(
        SamlPending(
            provider=client.provider.id,
            request_id=request_id,
            login_digest=ids.secret_digest(login_key),
            next_path=safe_next(request.query.get("next")),
            expires_at=now + LOGIN_TTL_SECONDS,
        ),
        owner=address_key(request.remote or ""),
    )
    url = authn_request_url(
        metadata.sso_url,
        sp_entity_id=client.sp_entity_id,
        acs_url=client.acs_url,
        request_id=request_id,
        relay_state=relay_state,
        now=now,
    )
    response = _redirect(url, 302)
    _set_cookie(response, ctx.config, login_cookie_name(ctx.config), login_key, LOGIN_TTL_SECONDS)
    return response


async def acs(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    state = _state(request.app)
    client = _client(request)
    if client is None:
        return _page(404, "Unknown sign-in", "This server has no such identity provider.")
    provider_id = client.provider.id
    form = await request.post()
    pending = state.pending.pop(str(form.get("RelayState", "")))
    if pending is None or pending.provider != provider_id:
        return await _refuse(request, "login_expired", provider=provider_id, status=400)
    try:
        metadata = await client.metadata()
    except (OidcError, SamlError) as exc:
        return await _unavailable(ctx, provider_id, exc.code)
    expected = Expected(
        idp=metadata,
        sp_entity_id=client.sp_entity_id,
        acs_url=client.acs_url,
        request_id=pending.request_id,
        want_assertions_signed=client.provider.want_assertions_signed,
        skew=float(client.provider.clock_skew_seconds),
    )
    try:
        assertion = verify_response(
            str(form.get("SAMLResponse", "")),
            expected,
            now=ctx.clock(),
            replays=state.replays,
        )
    except SamlError as exc:
        logger.info("Kiro Crew Server: SAML response from %s refused (%s)", provider_id, exc)
        return await _refuse(request, exc.code, provider=provider_id, status=401)
    identity = identity_from_assertion(assertion, client.provider)
    admission = admit(client.provider, identity, ctx.config.auth.admins)
    if not admission.admitted:
        return await _refuse(
            request,
            admission.reason,
            provider=provider_id,
            email_domain=identity.email.rpartition("@")[2],
        )
    handle = state.done.add(
        SamlDone(
            provider=provider_id,
            issuer=assertion.issuer,
            identity=identity,
            make_admin=admission.admin,
            login_digest=pending.login_digest,
            next_path=pending.next_path,
            expires_at=ctx.clock() + FINISH_TTL_SECONDS,
        )
    )
    return _redirect(f"/auth/saml/{quote(provider_id)}/finish?done={quote(handle)}", 303)


async def finish(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    client = _client(request)
    if client is None:
        return _page(404, "Unknown sign-in", "This server has no such identity provider.")
    done = _state(request.app).done.pop(request.query.get("done", ""))
    login_key = request.cookies.get(login_cookie_name(ctx.config), "")
    if (
        done is None
        or done.provider != client.provider.id
        or not login_key
        or not secrets.compare_digest(ids.secret_digest(login_key), done.login_digest)
    ):
        return await _refuse(request, "login_expired", provider=client.provider.id, status=400)
    return await _sign_in(
        request,
        provider=done.provider,
        issuer=done.issuer,
        identity=done.identity,
        make_admin=done.make_admin,
        next_path=done.next_path,
    )


async def metadata(request: web.Request) -> web.StreamResponse:
    client = _client(request)
    if client is None:
        raise web.HTTPNotFound()
    body = sp_metadata(
        client.sp_entity_id,
        client.acs_url,
        want_assertions_signed=client.provider.want_assertions_signed,
    )
    return web.Response(
        body=body,
        content_type="application/samlmetadata+xml",
        headers={"Cache-Control": "no-cache"},
    )
