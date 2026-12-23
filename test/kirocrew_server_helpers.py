"""Shared fixtures for the Kiro Crew Server tests.

* :class:`Clock` -- the one clock a test sets (the store, sign-in and the fake
  identity provider all read it).
* :class:`FakeIdp` -- an OpenID Connect provider on a loopback listener (port 0)
  that signs ID tokens with a generated RSA and a P-256 key, and
  :class:`LoopbackFetcher`, which points its ``https://idp.test`` names at it.
* :class:`Browser` -- a client that keeps cookies itself and sends the ``Host``
  and ``Origin`` a test chooses, so ``__Host-`` cookies and a non-loopback public
  URL can be exercised over the test listener.
"""

from __future__ import annotations

import base64
import hashlib
import json
import weakref
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, AsyncIterator, Optional
from urllib.parse import parse_qs, urlsplit

from aiohttp import DummyCookieJar, web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from kiro_crew.kirocrew_server.config import parse_config
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.oidc import HttpFetcher
from kiro_crew.kirocrew_server.server import build_app, build_context
from kiro_crew.kirocrew_server.store import Member
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

NOW = 1_800_000_000.0
PUBLIC_URL = "http://127.0.0.1:8443"
IDP_ISSUER = "https://idp.test"
CLIENT_ID = "crews-client"


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def raw_config(**over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "public_url": PUBLIC_URL,
        "auth": {
            "providers": [
                {"id": "corp", "name": "Corp SSO", "issuer": IDP_ISSUER, "client_id": CLIENT_ID}
            ],
            "dev_login": True,
            "admins": ["boss@corp.example"],
        },
    }
    raw.update(over)
    return raw


def make_ctx(tmp_path: Path, clock: Optional[Clock] = None, **over: Any) -> ServerContext:
    """A server context on ``tmp_path``. Its store closes when the context is dropped,
    so a test that never closes it leaves no open database behind; closing it
    sooner (``ctx.store.close()``) is harmless."""
    config = parse_config(raw_config(**over), tmp_path)
    ctx = build_context(config, clock=clock or Clock())
    weakref.finalize(ctx, ctx.store.close)
    return ctx


def add_member(
    ctx: ServerContext,
    email: str,
    *,
    admin: bool = False,
    groups: tuple[str, ...] = (),
    name: str = "",
    verified: bool = True,
) -> Member:
    return ctx.store.upsert_member(
        provider="corp",
        issuer=IDP_ISSUER,
        subject="sub-" + email,
        email=email,
        email_verified=verified,
        name=name or email.partition("@")[0].title(),
        groups=groups,
        make_admin=admin,
    )


# -- the browser -----------------------------------------------------------------------


class Browser:
    """A client with its own cookie table and a fixed ``Host`` and ``Origin``."""

    def __init__(self, client: TestClient, *, host: str = "", origin: str = PUBLIC_URL) -> None:
        self.client = client
        self.host = host
        self.origin = origin
        self.cookies: dict[str, str] = {}
        self.csrf = ""
        self.token = ""
        self.last_set_cookies: list[SimpleCookie] = []

    def _headers(self, extra: Optional[dict[str, str]], write: bool) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.host:
            headers["Host"] = self.host
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if write and self.origin:
            headers["Origin"] = self.origin
        if write and self.csrf:
            headers["X-PCS-CSRF"] = self.csrf
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        headers.update(extra or {})
        return {k: v for k, v in headers.items() if v is not None}

    def _keep(self, response: Any) -> None:
        self.last_set_cookies = []
        for raw in response.headers.getall("Set-Cookie", []):
            jar: SimpleCookie = SimpleCookie()
            jar.load(raw)
            self.last_set_cookies.append(jar)
            for name, morsel in jar.items():
                if morsel["max-age"] == "0" or not morsel.value:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, str]] = None,
    ) -> tuple[int, Any, Any]:
        write = method not in ("GET", "HEAD")
        async with self.client.request(
            method,
            path,
            json=json_body,
            data=data,
            params=params,
            headers=self._headers(headers, write),
            allow_redirects=False,
        ) as response:
            self._keep(response)
            text = await response.text()
            try:
                payload = json.loads(text) if text else None
            except ValueError:
                payload = text
            return response.status, payload, response.headers

    async def get(self, path: str, **kw: Any) -> tuple[int, Any, Any]:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, body: Any = None, **kw: Any) -> tuple[int, Any, Any]:
        return await self.request("POST", path, json_body=body, **kw)

    async def dev_login(self, email: str, name: str = "") -> dict[str, Any]:
        status, payload, _ = await self.request(
            "POST",
            "/auth/dev-login",
            data={"email": email, "name": name},
            headers={"Accept": "application/json"},
        )
        assert status == 200, payload
        self.csrf = payload["csrf"]
        return dict(payload)


@asynccontextmanager
async def running(
    ctx: ServerContext, fetcher: Optional[HttpFetcher] = None
) -> AsyncIterator[TestClient]:
    """A started test client for the whole server; always closed."""
    # No client cookie jar: each Browser keeps its own cookies, so two browsers on
    # one client stay two people.
    client = TestClient(TestServer(build_app(ctx, fetcher=fetcher)), cookie_jar=DummyCookieJar())
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


# -- the identity provider -------------------------------------------------------------


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _int_b64(value: int, length: Optional[int] = None) -> str:
    size = length or (value.bit_length() + 7) // 8
    return b64url(value.to_bytes(size, "big"))


class IdpKeys:
    def __init__(self) -> None:
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())

    def jwks(self) -> dict[str, Any]:
        rn = self.rsa.public_key().public_numbers()
        en = self.ec.public_key().public_numbers()
        return {
            "keys": [
                {
                    "kty": "RSA",
                    "kid": "rsa-1",
                    "use": "sig",
                    "n": _int_b64(rn.n),
                    "e": _int_b64(rn.e),
                },
                {
                    "kty": "EC",
                    "kid": "ec-1",
                    "use": "sig",
                    "crv": "P-256",
                    "x": _int_b64(en.x, 32),
                    "y": _int_b64(en.y, 32),
                },
            ]
        }

    def sign(self, claims: dict[str, Any], *, alg: str = "RS256", kid: Optional[str] = None) -> str:
        header = {"alg": alg, "typ": "JWT", "kid": kid or ("ec-1" if alg == "ES256" else "rsa-1")}
        signing_input = (
            b64url(json.dumps(header).encode()) + "." + b64url(json.dumps(claims).encode())
        ).encode("ascii")
        if alg == "ES256":
            der = self.ec.sign(signing_input, ec.ECDSA(hashes.SHA256()))
            r, s = decode_dss_signature(der)
            sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        elif alg == "PS256":
            sig = self.rsa.sign(
                signing_input,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
                hashes.SHA256(),
            )
        else:
            sig = self.rsa.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return signing_input.decode("ascii") + "." + b64url(sig)


class FakeIdp:
    """A provider at ``https://idp.test`` (served on loopback) issuing codes on demand."""

    def __init__(self, clock: Clock, *, secret: str = "") -> None:
        self.clock = clock
        self.keys = IdpKeys()
        self.secret = secret
        self.issuer = IDP_ISSUER
        self.auth_methods: Optional[list[str]] = None
        self.codes: dict[str, dict[str, Any]] = {}
        self.token_requests: list[dict[str, Any]] = []
        self.discovery_hits = 0
        self.jwks_hits = 0
        self.client: Optional[TestClient] = None

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/.well-known/openid-configuration", self._discovery)
        app.router.add_get("/jwks", self._jwks)
        app.router.add_post("/token", self._token)
        return app

    async def _discovery(self, request: web.Request) -> web.Response:
        self.discovery_hits += 1
        doc: dict[str, Any] = {
            "issuer": self.issuer,
            "authorization_endpoint": IDP_ISSUER + "/authorize",
            "token_endpoint": IDP_ISSUER + "/token",
            "jwks_uri": IDP_ISSUER + "/jwks",
        }
        if self.auth_methods is not None:
            doc["token_endpoint_auth_methods_supported"] = self.auth_methods
        return web.json_response(doc)

    async def _jwks(self, request: web.Request) -> web.Response:
        self.jwks_hits += 1
        return web.json_response(self.keys.jwks())

    async def _token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.token_requests.append(
            {"form": form, "authorization": request.headers.get("Authorization", "")}
        )
        grant = self.codes.pop(str(form.get("code", "")), None)
        if grant is None:
            return web.json_response({"error": "invalid_grant"}, status=400)
        verifier = str(form.get("code_verifier", ""))
        challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        if (
            challenge != grant["code_challenge"]
            or form.get("redirect_uri") != grant["redirect_uri"]
        ):
            return web.json_response({"error": "invalid_grant"}, status=400)
        return web.json_response({"id_token": grant["id_token"], "token_type": "Bearer"})

    def claims(self, nonce: str, **over: Any) -> dict[str, Any]:
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "person-1",
            "email": "ada@corp.example",
            "email_verified": True,
            "name": "Ada Lovelace",
            "groups": ["engineering"],
            "iat": int(self.clock()),
            "exp": int(self.clock()) + 300,
            "nonce": nonce,
        }
        claims.update(over)
        return {k: v for k, v in claims.items() if v is not None}

    def authorize(
        self, auth_url: str, *, alg: str = "RS256", id_token: str = "", **claims: Any
    ) -> tuple[str, str]:
        """Approve the sign-in ``auth_url`` starts: ``(code, state)`` for the callback."""
        params = {k: v[0] for k, v in parse_qs(urlsplit(auth_url).query).items()}
        token = id_token or self.keys.sign(self.claims(params["nonce"], **claims), alg=alg)
        code = "code-" + str(len(self.codes) + len(self.token_requests))
        self.codes[code] = {
            "code_challenge": params["code_challenge"],
            "redirect_uri": params["redirect_uri"],
            "id_token": token,
        }
        return code, params["state"]


class LoopbackFetcher(HttpFetcher):
    """Dials ``https://idp.test`` at the fake provider's loopback listener.

    Any other host lands on a path the fake provider does not serve, so a test
    naming an unknown issuer sees a 404 and never a real name lookup.
    """

    def __init__(self, idp_client: TestClient) -> None:
        super().__init__(timeout=FALLBACK_TIMEOUT_SECS)
        self._base = str(idp_client.make_url("")).rstrip("/")

    def target(self, url: str) -> str:
        if url.startswith(IDP_ISSUER + "/"):
            return self._base + url[len(IDP_ISSUER) :]
        return self._base + "/__not_this_provider__"


@asynccontextmanager
async def idp_running(clock: Clock) -> AsyncIterator[tuple[FakeIdp, LoopbackFetcher]]:
    idp = FakeIdp(clock)
    client = TestClient(TestServer(idp.app()))
    await client.start_server()
    idp.client = client
    fetcher = LoopbackFetcher(client)
    try:
        yield idp, fetcher
    finally:
        await fetcher.close()
        await client.close()
