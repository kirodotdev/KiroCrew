"""Who is calling: sign-in, sign-out, the session cookie, API tokens and CSRF.

Routes (all on the public host):

* ``GET /auth/login?provider=<id>&next=<path>`` starts an OpenID Connect sign-in
  (:mod:`~kiro_crew.kirocrew_server.oidc`). The state, nonce and PKCE verifier stay
  on the server in :class:`PendingLogins` (bounded, ten minutes), keyed by a random
  id the browser holds in a short-lived cookie, so the callback only completes in
  the browser that started it.
* ``GET /auth/callback`` finishes it: admission, the member record, a new session.
* A SAML 2.0 provider starts at the same ``/auth/login`` and returns through
  ``POST /auth/saml/<id>/acs`` and ``GET /auth/saml/<id>/finish``
  (:mod:`~kiro_crew.kirocrew_server.web_auth_saml`, imported the first time a SAML
  provider is configured, at start or by a settings save). The ACS takes a
  cross-site form post from the IdP, so it is outside the CSRF and ``Origin``
  check below on purpose; that module says what protects it.
* ``POST /auth/password`` and ``POST /auth/password/set`` sign in a local account
  (:mod:`~kiro_crew.kirocrew_server.web_auth_local`).

The sign-in clients follow the live config: a settings save that adds, changes
or removes a provider rebuilds its client (:meth:`WebAuth.reconfigure`), keeping
the cached discovery of every provider it did not change.
* ``POST /auth/logout`` ends the session.
* ``POST /auth/dev-login`` (form fields ``email``, ``name``, optional ``next``)
  signs in any typed email as provider ``dev``. It exists only when
  ``auth.dev_login`` is on, which the config allows only for a loopback
  ``public_url``, and it also refuses a caller that is not on loopback.

The session cookie is ``__Host-pcs_session``: ``Secure``, ``HttpOnly``,
``SameSite=Lax``, ``Path=/`` and no ``Domain``, so no other host can read or
plant it. A server whose ``public_url`` is plain
``http://`` on loopback uses ``pcs_session`` without ``Secure`` instead: browsers
refuse a ``__Host-`` cookie that is not ``Secure``, and not every browser keeps a
``Secure`` cookie set over ``http://``, so the prefixed name would sign nobody in
on a local trial. Such a server is reachable from the same machine only.

:func:`auth_middleware` publishes the caller at ``request[MEMBER_KEY]`` and how
they authenticated at ``request[AUTH_KIND_KEY]`` (``session`` or ``api_token``).
Under ``/api/v1`` it requires a member (:data:`PUBLIC_API_PATHS` are
public), refuses a disabled one, and for a session-authenticated write requires
both ``X-PCS-CSRF`` equal to the session's CSRF value and ``Origin`` equal to
``public_url``. A bearer ``pcs_pat_...`` token needs neither: a browser never
sends one on its own. Every sign-in, sign-out and refusal is an audit row.
"""

from __future__ import annotations

import html
import ipaddress
import logging
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, Optional, Protocol, TypeVar
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    API_PREFIX,
    ApiError,
    Handler,
    call,
    error_response,
)
from kiro_crew.kirocrew_server.config import DEV_PROVIDER_ID, OidcProvider, ServerConfig
from kiro_crew.kirocrew_server.context import AUTH_KIND_KEY, MEMBER_KEY, ServerContext, context_of
from kiro_crew.kirocrew_server.oidc import (
    HttpFetcher,
    Identity,
    OidcClient,
    OidcError,
    admit,
)
from kiro_crew.kirocrew_server.passwords import address_key
from kiro_crew.kirocrew_server.store import Member, WebSession

logger = logging.getLogger(__name__)

SESSION_COOKIE = "__Host-pcs_session"
LOOPBACK_SESSION_COOKIE = "pcs_session"
LOGIN_COOKIE = "__Host-pcs_login"
LOOPBACK_LOGIN_COOKIE = "pcs_login"
CSRF_HEADER = "X-PCS-CSRF"
LOGIN_TTL_SECONDS = 600
MAX_PENDING_LOGINS = 2000
#: Sign-ins one client address (an IPv6 /64) may have started and not finished.
MAX_PENDING_PER_ADDRESS = 20
MAX_NEXT_CHARS = 2048
DEV_PROVIDER = DEV_PROVIDER_ID
AUTH_SESSION = "session"
AUTH_API_TOKEN = "api_token"
#: ``/api/v1`` paths anyone may call.
PUBLIC_API_PATHS = frozenset(
    {
        API_PREFIX + "/info",
        API_PREFIX + "/openapi.json",
        API_PREFIX + "/setup",
        # A client's connect exchange carries its own proof: a one-time code and
        # its PKCE verifier (``connect``).
        API_PREFIX + "/connect/token",
    }
)
#: Where a session lives on the request, for handlers that need its CSRF value.
SESSION_KEY = "kirocrew_server_web_session"
EXTRA_KEY = "web_auth"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# -- cookies and origins ---------------------------------------------------------------


def uses_insecure_cookies(config: ServerConfig) -> bool:
    return config.is_loopback and config.public_url.startswith("http://")


def session_cookie_name(config: ServerConfig) -> str:
    return LOOPBACK_SESSION_COOKIE if uses_insecure_cookies(config) else SESSION_COOKIE


def login_cookie_name(config: ServerConfig) -> str:
    return LOOPBACK_LOGIN_COOKIE if uses_insecure_cookies(config) else LOGIN_COOKIE


def _set_cookie(
    response: web.StreamResponse, config: ServerConfig, name: str, value: str, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=not uses_insecure_cookies(config),
        httponly=True,
        samesite="Lax",
    )


def _clear_cookie(response: web.StreamResponse, config: ServerConfig, name: str) -> None:
    _set_cookie(response, config, name, "", 0)


def canonical_origin(url: str) -> str:
    """``scheme://host[:port]``, lower-cased, without the scheme's default port."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    if not parts.scheme or not parts.hostname:
        return ""
    default = {"https": 443, "http": 80}.get(parts.scheme)
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    suffix = f":{port}" if port is not None and port != default else ""
    return f"{parts.scheme.lower()}://{host}{suffix}"


def same_origin(request: web.Request, config: ServerConfig) -> bool:
    origin = request.headers.get("Origin", "")
    return bool(origin) and canonical_origin(origin) == canonical_origin(config.public_url)


def safe_next(value: Optional[str]) -> str:
    """A post-sign-in destination that stays on this server, else ``/``."""
    if (
        not value
        or len(value) > MAX_NEXT_CHARS
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(c) < 33 or ord(c) == 127 for c in value)
    ):
        return "/"
    return value


def _redirect(location: str, status: int) -> web.Response:
    return web.Response(status=status, headers={"Location": location, "Cache-Control": "no-store"})


def wants_json(request: web.Request) -> bool:
    return "application/json" in request.headers.get("Accept", "")


def _page(status: int, title: str, message: str) -> web.Response:
    body = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        f"<title>{html.escape(title)}</title></head><body><main>"
        f"<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>"
        '<p><a href="/">Back to the start</a></p></main></body></html>'
    )
    return web.Response(
        status=status,
        text=body,
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


_REFUSAL_TEXT = {
    "login_expired": "This sign-in expired or was started in another browser. Try again.",
    "state_mismatch": "This sign-in could not be matched to the one you started. Try again.",
    "provider_error": "Your identity provider did not complete the sign-in.",
    "email_unverified": "Your identity provider did not confirm your email address.",
    "domain_not_allowed": "Your account's domain is not admitted to this server.",
    "group_not_allowed": "Your account is not in a group admitted to this server.",
    "member_disabled": "Your account on this server is disabled. Ask an admin.",
    "encrypted_assertion_unsupported": (
        "Your identity provider encrypted the SAML assertion, which this server does not"
        " read. Ask an admin to turn off assertion encryption for this application."
    ),
    "signature_invalid": "The sign-in response was not signed by your identity provider.",
    "idp_certificate_expired": "Your identity provider's signing certificate has expired.",
    "unsigned": "The sign-in response was not signed by your identity provider.",
    "assertion_unsigned": "Your identity provider did not sign the SAML assertion.",
    "assertion_expired": "This sign-in response has expired. Try again.",
    "assertion_replayed": "This sign-in response was already used. Try again.",
    "audience_mismatch": "This sign-in response was meant for another application.",
    "nameid_transient": (
        "Your identity provider sends a one-time name for you. Ask an admin to send a"
        " persistent NameID or an email address instead."
    ),
}


# -- pending sign-ins ------------------------------------------------------------------


@dataclass(frozen=True)
class PendingLogin:
    provider: str
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)
    next_path: str
    expires_at: float


class _Expiring(Protocol):
    @property
    def expires_at(self) -> float: ...


_T = TypeVar("_T", bound=_Expiring)


class PendingLogins(Generic[_T]):
    """Sign-ins between ``/auth/login`` and their return: bounded and expiring.

    Each entry is found by the random key :meth:`add` returns, stored only as its
    digest, and belongs to the client address that started it. One address holds
    at most ``per_owner`` entries and its own oldest goes first; when the whole
    table is full, the oldest entry of the address holding the most goes. A flood
    of started sign-ins therefore displaces the flood, never the one sign-in a
    person started from their own address.
    """

    def __init__(
        self,
        clock: Callable[[], float],
        *,
        limit: int = MAX_PENDING_LOGINS,
        per_owner: int = MAX_PENDING_PER_ADDRESS,
    ) -> None:
        self._clock = clock
        self._limit = limit
        self._per_owner = per_owner
        self._items: OrderedDict[str, tuple[str, _T]] = OrderedDict()
        self._owners: dict[str, OrderedDict[str, None]] = {}

    def __len__(self) -> int:
        return len(self._items)

    def add(self, login: _T, owner: str = "") -> str:
        """Hold ``login`` for ``owner`` (a client address key); the key that finds it."""
        self._drop_expired()
        held = self._owners.get(owner)
        while held and len(held) >= self._per_owner:
            self._discard(next(iter(held)))
        while len(self._items) >= self._limit:
            biggest = max(self._owners.values(), key=len)
            self._discard(next(iter(biggest)))
        key = secrets.token_urlsafe(32)
        digest = ids.secret_digest(key)
        self._items[digest] = (owner, login)
        self._owners.setdefault(owner, OrderedDict())[digest] = None
        return key

    def pop(self, key: str) -> Optional[_T]:
        """The sign-in ``key`` names, once; ``None`` when unknown or expired."""
        entry = self._discard(ids.secret_digest(key)) if key else None
        if entry is None or entry.expires_at <= self._clock():
            return None
        return entry

    def _discard(self, digest: str) -> Optional[_T]:
        found = self._items.pop(digest, None)
        if found is None:
            return None
        owner, login = found
        held = self._owners.get(owner)
        if held is not None:
            held.pop(digest, None)
            if not held:
                del self._owners[owner]
        return login

    def _drop_expired(self) -> None:
        now = self._clock()
        for digest in [k for k, (_o, v) in self._items.items() if v.expires_at <= now]:
            self._discard(digest)


class WebAuth:
    """Per-server sign-in state: one OIDC client per provider and the pending sign-ins."""

    def __init__(self, ctx: ServerContext, fetcher: Optional[HttpFetcher] = None) -> None:
        self.ctx = ctx
        self.fetcher = fetcher or HttpFetcher()
        self.pending: PendingLogins[PendingLogin] = PendingLogins(ctx.clock)
        self.clients: dict[str, OidcClient] = {}
        #: The SAML half (``web_auth_saml.SamlState``), once a SAML provider exists.
        self.saml: Any = None
        self.reconfigure(ctx.config, ctx.config)

    def reconfigure(self, old: ServerConfig, new: ServerConfig) -> None:
        """Match the clients to ``new``'s providers; an unchanged provider keeps its own."""
        del old
        redirect_uri = new.public_url + "/auth/callback"
        clients: dict[str, OidcClient] = {}
        for provider in new.auth.providers:
            if not isinstance(provider, OidcProvider):
                continue
            existing = self.clients.get(provider.id)
            if existing is not None and existing.provider == provider:
                clients[provider.id] = existing
            else:
                clients[provider.id] = OidcClient(
                    provider, redirect_uri=redirect_uri, fetcher=self.fetcher, clock=self.ctx.clock
                )
        self.clients = clients
        if self.saml is not None or any(p.type == "saml" for p in new.auth.providers):
            # Imported only once needed, so an OIDC-only server never loads the XML stack.
            from kiro_crew.kirocrew_server import web_auth_saml

            if self.saml is None:
                self.saml = web_auth_saml.SamlState(self.ctx, self)
            self.saml.reconfigure(new)

    async def close(self) -> None:
        await self.fetcher.close()


def web_auth_of(app: web.Application) -> WebAuth:
    auth: WebAuth = context_of(app).extras[EXTRA_KEY]
    return auth


# -- signing in and out ----------------------------------------------------------------


async def _audit(ctx: ServerContext, actor: Member | str, action: str, **detail: Any) -> None:
    target = actor.id if isinstance(actor, Member) else ""
    await call(ctx, ctx.audit, actor, action, target, **detail)


async def _refuse(
    request: web.Request, reason: str, *, provider: str, status: int = 403, **detail: Any
) -> web.Response:
    ctx = context_of(request.app)
    await _audit(ctx, "auth", "auth.refused", reason=reason, provider=provider, **detail)
    response = _page(
        status, "Sign-in refused", _REFUSAL_TEXT.get(reason, f"Sign-in failed ({reason}).")
    )
    _clear_cookie(response, ctx.config, login_cookie_name(ctx.config))
    return response


async def start_session(request: web.Request, member: Member) -> tuple[str, WebSession]:
    """A fresh session for ``member``; the one the browser held ends, so none is fixed."""
    ctx = context_of(request.app)
    old = request.cookies.get(session_cookie_name(ctx.config))
    if old:
        await call(ctx, ctx.store.end_web_session, old)
    ttl = ctx.config.auth.session_seconds
    session_id, session = await call(ctx, ctx.store.create_web_session, member.id, ttl)
    return session_id, session


def set_session_cookie(response: web.StreamResponse, config: ServerConfig, session_id: str) -> None:
    _set_cookie(
        response, config, session_cookie_name(config), session_id, config.auth.session_seconds
    )


async def _sign_in(
    request: web.Request,
    *,
    provider: str,
    issuer: str,
    identity: Identity,
    make_admin: bool,
    next_path: str,
) -> web.StreamResponse:
    ctx = context_of(request.app)
    member: Member = await call(
        ctx,
        ctx.store.upsert_member,
        provider=provider,
        issuer=issuer,
        subject=identity.subject,
        email=identity.email,
        email_verified=identity.email_verified,
        name=identity.name,
        groups=identity.groups,
        make_admin=make_admin,
    )
    return await complete_sign_in(request, member, provider=provider, next_path=next_path)


async def complete_sign_in(
    request: web.Request, member: Member, *, provider: str, next_path: str
) -> web.StreamResponse:
    """A new session for a verified ``member``: JSON for a script, else a redirect."""
    ctx = context_of(request.app)
    if not member.is_active:
        await _audit(ctx, member, "auth.refused", reason="member_disabled", provider=provider)
        if wants_json(request):
            return error_response(403, "member_disabled", _REFUSAL_TEXT["member_disabled"])
        return _page(403, "Sign-in refused", _REFUSAL_TEXT["member_disabled"])
    await call(ctx, ctx.store.touch_member, member.id)
    session_id, session = await start_session(request, member)
    response: web.StreamResponse
    if wants_json(request):
        response = web.json_response(
            {"member": member.to_public(), "csrf": session.csrf},
            headers={"Cache-Control": "no-store"},
        )
    else:
        response = _redirect(next_path, 303)
    set_session_cookie(response, ctx.config, session_id)
    _clear_cookie(response, ctx.config, login_cookie_name(ctx.config))
    await _audit(ctx, member, "auth.sign_in", provider=provider, admin=member.is_admin)
    return response


async def login(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    auth = web_auth_of(request.app)
    provider_id = request.query.get("provider", "")
    providers = ctx.config.auth.providers
    if not provider_id and len(providers) == 1:
        provider_id = providers[0].id
    if auth.saml is not None and provider_id in auth.saml.clients:
        from kiro_crew.kirocrew_server import web_auth_saml

        return await web_auth_saml.start_login(request, auth.saml.clients[provider_id])
    client = auth.clients.get(provider_id)
    if client is None:
        return _page(404, "Unknown sign-in", "This server has no such identity provider.")
    try:
        started = await client.start()
    except OidcError as exc:
        logger.warning("Kiro Crew Server: sign-in with %s unavailable (%s)", provider_id, exc.code)
        await _audit(ctx, "auth", "auth.refused", reason=exc.code, provider=provider_id)
        return _page(502, "Sign-in unavailable", "The identity provider could not be reached.")
    key = auth.pending.add(
        PendingLogin(
            provider=provider_id,
            state=started.state,
            nonce=started.nonce,
            verifier=started.verifier,
            next_path=safe_next(request.query.get("next")),
            expires_at=ctx.clock() + LOGIN_TTL_SECONDS,
        ),
        owner=address_key(request.remote or ""),
    )
    response = _redirect(started.url, 302)
    _set_cookie(response, ctx.config, login_cookie_name(ctx.config), key, LOGIN_TTL_SECONDS)
    return response


async def callback(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    auth = web_auth_of(request.app)
    pending = auth.pending.pop(request.cookies.get(login_cookie_name(ctx.config), ""))
    if pending is None:
        return await _refuse(request, "login_expired", provider="", status=400)
    if "error" in request.query:
        error = request.query.get("error", "")[:64]
        return await _refuse(
            request, "provider_error", provider=pending.provider, error=error, status=400
        )
    state = request.query.get("state", "")
    if not secrets.compare_digest(state.encode("utf-8"), pending.state.encode("utf-8")):
        return await _refuse(request, "state_mismatch", provider=pending.provider, status=400)
    code = request.query.get("code", "")
    client = auth.clients.get(pending.provider)
    if not code or client is None:
        return await _refuse(request, "provider_error", provider=pending.provider, status=400)
    try:
        identity = await client.complete(code, verifier=pending.verifier, nonce=pending.nonce)
    except OidcError as exc:
        return await _refuse(request, exc.code, provider=pending.provider, status=401)
    admission = admit(client.provider, identity, ctx.config.auth.admins)
    if not admission.admitted:
        return await _refuse(
            request,
            admission.reason,
            provider=pending.provider,
            email_domain=identity.email.rpartition("@")[2],
        )
    return await _sign_in(
        request,
        provider=client.provider.id,
        issuer=client.provider.issuer,
        identity=identity,
        make_admin=admission.admin,
        next_path=pending.next_path,
    )


def is_loopback_peer(request: web.Request) -> bool:
    try:
        return ipaddress.ip_address(request.remote or "").is_loopback
    except ValueError:
        return False


async def dev_login(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    if not ctx.config.auth.dev_login:
        raise web.HTTPNotFound()
    if not is_loopback_peer(request) or not same_origin(request, ctx.config):
        await _audit(ctx, "auth", "auth.refused", reason="dev_login_refused", provider=DEV_PROVIDER)
        return _page(403, "Sign-in refused", "Developer sign-in works from this computer only.")
    form = await request.post()
    email = str(form.get("email", "")).strip().lower()
    name = str(form.get("name", "")).strip()
    if (
        not 3 <= len(email) <= 254
        or email.count("@") != 1
        or any(ord(c) <= 32 or ord(c) == 127 for c in email)
        or len(name) > 64
        or any(ord(c) < 32 for c in name)
    ):
        return _page(
            400, "Sign-in refused", "Type an email address and a name of up to 64 characters."
        )
    identity = Identity(
        subject=email,
        email=email,
        email_verified=True,
        name=name or email.partition("@")[0],
        groups=(),
    )
    return await _sign_in(
        request,
        provider=DEV_PROVIDER,
        issuer=ctx.config.public_url,
        identity=identity,
        # A trial that names no admins makes its first one at setup, which
        # runs before any sign-in route answers (kirocrew_server.setup).
        make_admin=email in ctx.config.auth.admins,
        next_path=safe_next(str(form.get("next", "")) or None),
    )


async def logout(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    if not same_origin(request, ctx.config):
        return _page(403, "Sign-out refused", "Sign out from this server's own page.")
    name = session_cookie_name(ctx.config)
    session_id = request.cookies.get(name, "")
    member_id = await call(ctx, ctx.store.end_web_session, session_id) if session_id else None
    if member_id:
        await call(ctx, ctx.audit, member_id, "auth.sign_out", member_id)
    response: web.StreamResponse
    if wants_json(request):
        response = web.json_response({"signed_out": bool(member_id)})
    else:
        response = _redirect("/", 303)
    _clear_cookie(response, ctx.config, name)
    return response


# -- the middleware --------------------------------------------------------------------


def _bearer(request: web.Request) -> Optional[str]:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip()


async def _identify(
    request: web.Request, ctx: ServerContext
) -> tuple[Optional[Member], str, Optional[WebSession]]:
    """The member a request carries, how, and its session; refuses a bad bearer."""
    bearer = _bearer(request)
    on_api = request.path.startswith(API_PREFIX + "/")
    if bearer is not None and (bearer.startswith(ids.API_TOKEN_PREFIX) or on_api):
        member = (
            await call(ctx, ctx.store.member_for_api_token, bearer)
            if bearer.startswith(ids.API_TOKEN_PREFIX)
            else None
        )
        if member is None:
            raise ApiError(401, "invalid_token", "The API token is not valid.")
        return member, AUTH_API_TOKEN, None
    session_id = request.cookies.get(session_cookie_name(ctx.config))
    if not session_id:
        return None, "", None
    session: Optional[WebSession] = await call(ctx, ctx.store.web_session, session_id)
    if session is None:
        return None, "", None
    member = await call(ctx, ctx.store.member, session.member_id)
    return member, AUTH_SESSION, session


@web.middleware
async def auth_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    ctx = context_of(request.app)
    on_api = request.path.startswith(API_PREFIX + "/")
    try:
        member, kind, session = await _identify(request, ctx)
    except ApiError:
        if on_api:
            raise
        member, kind, session = None, "", None
    if member is not None and not member.is_active:
        if on_api and request.path not in PUBLIC_API_PATHS:
            await call(ctx, ctx.audit, member, "auth.refused", member.id, reason="member_disabled")
            raise ApiError(403, "member_disabled", "Your account on this server is disabled.")
        member, kind, session = None, "", None
    if member is not None:
        request[MEMBER_KEY] = member
        request[AUTH_KIND_KEY] = kind
        if session is not None:
            request[SESSION_KEY] = session
    if on_api and request.path not in PUBLIC_API_PATHS:
        if member is None:
            raise ApiError(401, "unauthenticated", "Sign in first.")
        if kind == AUTH_SESSION and request.method not in _SAFE_METHODS:
            _check_csrf(request, ctx, session)
    return await handler(request)


def _check_csrf(request: web.Request, ctx: ServerContext, session: Optional[WebSession]) -> None:
    if not same_origin(request, ctx.config):
        raise ApiError(403, "origin_mismatch", "The request did not come from this server's page.")
    sent = request.headers.get(CSRF_HEADER, "")
    if (
        session is None
        or not sent
        or not secrets.compare_digest(sent.encode("utf-8"), session.csrf.encode("utf-8"))
    ):
        raise ApiError(403, "csrf_failed", f"Send the {CSRF_HEADER} header GET /api/v1/me returns.")


def _saml_route(name: str) -> Handler:
    """A SAML route that answers 404 until a SAML provider is configured."""

    async def handler(request: web.Request) -> web.StreamResponse:
        if web_auth_of(request.app).saml is None:
            return _page(404, "Unknown sign-in", "This server has no such identity provider.")
        from kiro_crew.kirocrew_server import web_auth_saml

        route: Handler = getattr(web_auth_saml, name)
        return await route(request)

    return handler


def install(
    app: web.Application, ctx: ServerContext, fetcher: Optional[HttpFetcher] = None
) -> None:
    """Register the sign-in routes and the per-server sign-in state."""
    from kiro_crew.kirocrew_server import web_auth_local

    auth = WebAuth(ctx, fetcher)
    ctx.extras[EXTRA_KEY] = auth
    ctx.config_listeners.append(auth.reconfigure)
    app.router.add_post("/auth/saml/{provider}/acs", _saml_route("acs"))
    app.router.add_get("/auth/saml/{provider}/finish", _saml_route("finish"))
    app.router.add_get("/auth/saml/{provider}/metadata", _saml_route("metadata"))
    web_auth_local.install(app, ctx)
    app.router.add_get("/auth/login", login)
    app.router.add_get("/auth/callback", callback)
    app.router.add_post("/auth/logout", logout)
    app.router.add_post("/auth/dev-login", dev_login)

    async def _close(_app: web.Application) -> None:
        await auth.close()

    app.on_cleanup.append(_close)
