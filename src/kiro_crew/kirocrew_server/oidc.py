"""OpenID Connect sign-in: the authorization code flow with PKCE, state and nonce.

One :class:`OidcClient` per configured provider. It reads the provider's
discovery document (``<issuer>/.well-known/openid-configuration``) and key set,
caches both, builds the authorization URL, exchanges the code and verifies the ID
token itself, so no OIDC library is needed and nothing here trusts the network
more than the checks below say.

What an ID token must show (:meth:`OidcClient.verify_id_token`):

* a signature by a key in the provider's key set, ``RS256``, ``PS256`` or
  ``ES256`` (``none`` and the HMAC algorithms are refused, so a client secret can
  never sign a token);
* ``iss`` equal to the configured issuer, ``aud`` containing the client id, and
  ``azp`` equal to the client id when it is present or when ``aud`` names more
  than one audience;
* ``exp``, ``iat`` and ``nbf`` within :data:`CLOCK_SKEW_SECONDS` of now;
* the ``nonce`` this sign-in sent.

Which email the server trusts (:func:`identity_from_claims`): an ``email`` claim
counts for domain admission and for the ``admins`` list only when the provider
also asserts ``email_verified`` true. An address a person typed into their
profile and never proved is a label at most, never a key to the organization's
domain. A provider that never sends ``email_verified`` (Entra ID, for one) is
admitted by ``allowed_groups`` instead of ``allowed_domains``.

Issuers compare without a trailing ``/``: the config reader strips it, and some
providers publish their issuer with one.

Every HTTP call goes through :class:`HttpFetcher`: https only, a timeout, a body
cap, and no redirects. Tokens, codes and the client secret are never logged.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from kiro_crew.kirocrew_server.config import ConfigError, OidcProvider, Provider, resolve_secret
from kiro_crew.stream_capped_read import read_capped

logger = logging.getLogger(__name__)

DISCOVERY_PATH = "/.well-known/openid-configuration"
#: How long a discovery document and a key set are reused before a fresh read.
METADATA_TTL_SECONDS = 3600
#: An unknown ``kid`` refreshes the key set at most this often, so a stream of
#: forged tokens cannot make the server hammer the provider.
JWKS_REFRESH_MIN_SECONDS = 60
CLOCK_SKEW_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ID_TOKEN_CHARS = 16384
MAX_GROUPS = 256
MAX_GROUP_CHARS = 256
MAX_LABEL_CHARS = 256
ALGORITHMS = ("RS256", "PS256", "ES256")
_ES256_COORD_BYTES = 32


class OidcError(Exception):
    """A sign-in step that failed; ``code`` is a short reason safe to show and audit."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(part: str) -> bytes:
    if not isinstance(part, str) or "=" in part:
        raise OidcError("id_token_malformed")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except ValueError:
        raise OidcError("id_token_malformed") from None


def _same_issuer(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


# -- HTTP ------------------------------------------------------------------------------


class HttpFetcher:
    """The one way this module reaches a provider: https, bounded, no redirects.

    :meth:`target` maps a URL to the one actually dialled. The server uses this
    class as is, which refuses anything but ``https``; a test subclasses it to
    point a provider's ``https`` names at a loopback listener, a seam no config
    value can reach.
    """

    def __init__(self, *, timeout: float = HTTP_TIMEOUT_SECONDS) -> None:
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: Optional[aiohttp.ClientSession] = None

    def target(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise OidcError("provider_url_refused", "provider URLs must be https://")
        return url

    def _client(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _json(self, response: aiohttp.ClientResponse) -> tuple[int, Any]:
        body = await read_capped(response.content, MAX_RESPONSE_BYTES)
        if len(body) > MAX_RESPONSE_BYTES:
            raise OidcError("provider_response_too_large")
        try:
            return response.status, json.loads(body.decode("utf-8"))
        except ValueError:
            return response.status, None

    async def get_json(self, url: str) -> Any:
        try:
            async with self._client().get(
                self.target(url),
                allow_redirects=False,
                headers={"Accept": "application/json"},
            ) as response:
                status, payload = await self._json(response)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise OidcError("provider_unreachable", type(exc).__name__) from None
        if status != 200 or not isinstance(payload, dict):
            raise OidcError("provider_bad_response", f"HTTP {status}")
        return payload

    async def get_bytes(self, url: str, *, accept: str) -> bytes:
        """The body at ``url`` (status 200 only), capped like every other read."""
        try:
            async with self._client().get(
                self.target(url), allow_redirects=False, headers={"Accept": accept}
            ) as response:
                body = await read_capped(response.content, MAX_RESPONSE_BYTES)
                status = response.status
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise OidcError("provider_unreachable", type(exc).__name__) from None
        if len(body) > MAX_RESPONSE_BYTES:
            raise OidcError("provider_response_too_large")
        if status != 200:
            raise OidcError("provider_bad_response", f"HTTP {status}")
        return bytes(body)

    async def post_form(
        self, url: str, form: Mapping[str, str], headers: Mapping[str, str]
    ) -> tuple[int, Any]:
        try:
            async with self._client().post(
                self.target(url),
                data=dict(form),
                headers={"Accept": "application/json", **headers},
                allow_redirects=False,
            ) as response:
                return await self._json(response)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise OidcError("provider_unreachable", type(exc).__name__) from None


# -- metadata --------------------------------------------------------------------------


@dataclass(frozen=True)
class Discovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    token_auth_methods: tuple[str, ...]


@dataclass(frozen=True)
class Identity:
    """What a verified ID token says about a person, after the trust rules."""

    subject: str = field(repr=False)
    email: str
    email_verified: bool
    name: str
    groups: tuple[str, ...]


@dataclass(frozen=True)
class Admission:
    admitted: bool
    admin: bool
    reason: str = ""


@dataclass(frozen=True)
class LoginStart:
    """What one sign-in must remember until the callback; held server side only."""

    url: str
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)


def pkce_challenge(verifier: str) -> str:
    """The S256 code challenge for ``verifier`` (RFC 7636 section 4.2)."""
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def _https_field(doc: Mapping[str, Any], key: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or urlsplit(value).scheme != "https":
        raise OidcError("discovery_invalid", f"{key} must be an https URL")
    return value


def _rsa_key(jwk: Mapping[str, Any]) -> rsa.RSAPublicKey:
    n = int.from_bytes(_b64url_decode(str(jwk.get("n", ""))), "big")
    e = int.from_bytes(_b64url_decode(str(jwk.get("e", ""))), "big")
    if n.bit_length() < 2048 or e < 3:
        raise OidcError("id_token_key_weak")
    return rsa.RSAPublicNumbers(e, n).public_key()


def _ec_key(jwk: Mapping[str, Any]) -> ec.EllipticCurvePublicKey:
    if jwk.get("crv") != "P-256":
        raise OidcError("id_token_key_unsupported")
    x = int.from_bytes(_b64url_decode(str(jwk.get("x", ""))), "big")
    y = int.from_bytes(_b64url_decode(str(jwk.get("y", ""))), "big")
    try:
        return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    except ValueError:
        raise OidcError("id_token_key_unsupported") from None


def _kty_for(alg: str) -> str:
    return "EC" if alg == "ES256" else "RSA"


def _verify_signature(alg: str, jwk: Mapping[str, Any], signing_input: bytes, sig: bytes) -> None:
    try:
        if alg == "ES256":
            if len(sig) != 2 * _ES256_COORD_BYTES:
                raise OidcError("id_token_signature")
            r = int.from_bytes(sig[:_ES256_COORD_BYTES], "big")
            s = int.from_bytes(sig[_ES256_COORD_BYTES:], "big")
            _ec_key(jwk).verify(
                encode_dss_signature(r, s), signing_input, ec.ECDSA(hashes.SHA256())
            )
        elif alg == "RS256":
            _rsa_key(jwk).verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
        elif alg == "PS256":
            _rsa_key(jwk).verify(
                sig,
                signing_input,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
                hashes.SHA256(),
            )
        else:  # pragma: no cover - the caller admits ALGORITHMS only
            raise OidcError("id_token_alg")
    except InvalidSignature:
        raise OidcError("id_token_signature") from None


def _number(claims: Mapping[str, Any], key: str, *, required: bool) -> Optional[float]:
    value = claims.get(key)
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OidcError(f"id_token_{key}")
    return float(value)


def clean_label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(c for c in value.strip() if ord(c) >= 32 and ord(c) != 127)
    return cleaned[:MAX_LABEL_CHARS]


def clean_groups(value: Any) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    out: list[str] = []
    for item in items:
        label = clean_label(item)
        if label and len(label) <= MAX_GROUP_CHARS and label not in out:
            out.append(label)
        if len(out) >= MAX_GROUPS:
            break
    return tuple(out)


def _verified(value: Any) -> bool:
    # Some providers (Amazon Cognito among them) send the boolean as a string.
    return value is True or (isinstance(value, str) and value.lower() == "true")


def identity_from_claims(claims: Mapping[str, Any], groups_claim: str) -> Identity:
    """The person a verified ID token names; see the module docstring for the email rule."""
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise OidcError("id_token_sub")
    raw_email = clean_label(claims.get("email")).lower()
    email = raw_email if "@" in raw_email else ""
    name = (
        clean_label(claims.get("name"))
        or " ".join(
            p
            for p in (clean_label(claims.get("given_name")), clean_label(claims.get("family_name")))
            if p
        )
        or clean_label(claims.get("preferred_username"))
        or email
    )
    return Identity(
        subject=subject,
        email=email,
        email_verified=bool(email) and _verified(claims.get("email_verified")),
        name=name,
        groups=clean_groups(claims.get(groups_claim)),
    )


def email_domain(email: str) -> str:
    return email.rpartition("@")[2].lower() if "@" in email else ""


def admit(provider: Provider, identity: Identity, admins: tuple[str, ...]) -> Admission:
    """Whether ``identity`` may be a member, and whether they sign in as an admin.

    ``allowed_domains`` reads the verified email's domain only; ``allowed_groups``
    needs one shared group. Both apply when both are set; an empty list admits
    anyone the provider signs in. Admission is checked at every sign-in, so a
    person the provider moved out of an allowed group stops getting in.
    """
    verified_email = identity.email if identity.email_verified else ""
    if provider.allowed_domains:
        if not verified_email:
            return Admission(False, False, "email_unverified")
        if email_domain(verified_email) not in provider.allowed_domains:
            return Admission(False, False, "domain_not_allowed")
    if provider.allowed_groups and not set(provider.allowed_groups) & set(identity.groups):
        return Admission(False, False, "group_not_allowed")
    admin = bool(verified_email and verified_email in admins) or bool(
        set(provider.admin_groups) & set(identity.groups)
    )
    return Admission(True, admin)


# -- the client ------------------------------------------------------------------------


class OidcClient:
    """Sign-in against one configured provider."""

    def __init__(
        self,
        provider: OidcProvider,
        *,
        redirect_uri: str,
        fetcher: HttpFetcher,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.provider = provider
        self.redirect_uri = redirect_uri
        self._fetcher = fetcher
        self._clock = clock
        self._discovery: Optional[Discovery] = None
        self._discovery_at = 0.0
        self._jwks: list[dict[str, Any]] = []
        self._jwks_at = 0.0

    def __repr__(self) -> str:
        return f"OidcClient(provider={self.provider.id!r}, issuer={self.provider.issuer!r})"

    async def discovery(self) -> Discovery:
        now = self._clock()
        if self._discovery is not None and now - self._discovery_at < METADATA_TTL_SECONDS:
            return self._discovery
        doc = await self._fetcher.get_json(self.provider.issuer + DISCOVERY_PATH)
        issuer = doc.get("issuer")
        if not isinstance(issuer, str) or not _same_issuer(issuer, self.provider.issuer):
            raise OidcError("discovery_issuer_mismatch")
        methods = doc.get("token_endpoint_auth_methods_supported")
        self._discovery = Discovery(
            issuer=issuer,
            authorization_endpoint=_https_field(doc, "authorization_endpoint"),
            token_endpoint=_https_field(doc, "token_endpoint"),
            jwks_uri=_https_field(doc, "jwks_uri"),
            token_auth_methods=(
                tuple(m for m in methods if isinstance(m, str)) if isinstance(methods, list) else ()
            ),
        )
        self._discovery_at = now
        return self._discovery

    async def _keys(self, *, refresh: bool) -> list[dict[str, Any]]:
        now = self._clock()
        stale = now - self._jwks_at >= METADATA_TTL_SECONDS
        may_refresh = now - self._jwks_at >= JWKS_REFRESH_MIN_SECONDS
        if not self._jwks or stale or (refresh and may_refresh):
            doc = await self._fetcher.get_json((await self.discovery()).jwks_uri)
            keys = doc.get("keys")
            if not isinstance(keys, list):
                raise OidcError("jwks_invalid")
            self._jwks = [k for k in keys if isinstance(k, dict)]
            self._jwks_at = now
        return self._jwks

    async def start(self) -> LoginStart:
        """A fresh state, nonce and PKCE verifier, and the URL that starts sign-in."""
        discovery = await self.discovery()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        params = {
            "response_type": "code",
            "client_id": self.provider.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.provider.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        parts = urlsplit(discovery.authorization_endpoint)
        query = (parts.query + "&" if parts.query else "") + urlencode(params)
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
        return LoginStart(url=url, state=state, nonce=nonce, verifier=verifier)

    def _client_auth(
        self, discovery: Discovery, form: dict[str, str]
    ) -> tuple[dict[str, str], dict[str, str]]:
        form = {**form, "client_id": self.provider.client_id}
        if not self.provider.client_secret:
            return form, {}
        try:
            secret = resolve_secret(self.provider.client_secret)
        except ConfigError:
            raise OidcError("client_secret_unavailable") from None
        methods = discovery.token_auth_methods
        # client_secret_basic is the default RFC 8414 names when the list is absent.
        if not methods or "client_secret_basic" in methods:
            pair = f"{_form_quote(self.provider.client_id)}:{_form_quote(secret)}"
            basic = base64.b64encode(pair.encode("utf-8")).decode("ascii")
            return form, {"Authorization": f"Basic {basic}"}
        if "client_secret_post" in methods:
            return {**form, "client_secret": secret}, {}
        raise OidcError("token_auth_unsupported")

    async def exchange(self, code: str, verifier: str) -> str:
        """Trade the authorization code for an ID token (not yet verified)."""
        discovery = await self.discovery()
        form, headers = self._client_auth(
            discovery,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": verifier,
            },
        )
        status, payload = await self._fetcher.post_form(discovery.token_endpoint, form, headers)
        if status != 200 or not isinstance(payload, dict):
            error = payload.get("error") if isinstance(payload, dict) else None
            logger.info(
                "Kiro Crew Server: token exchange refused by %s (HTTP %s, %s)",
                self.provider.id,
                status,
                error if isinstance(error, str) and len(error) < 64 else "no error code",
            )
            raise OidcError("token_exchange_failed")
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("token_exchange_no_id_token")
        return id_token

    async def verify_id_token(self, token: str, *, nonce: str) -> dict[str, Any]:
        """The claims of ``token`` after every check in the module docstring."""
        if len(token) > MAX_ID_TOKEN_CHARS or token.count(".") != 2:
            raise OidcError("id_token_malformed")
        head_b64, body_b64, sig_b64 = token.split(".")
        try:
            header = json.loads(_b64url_decode(head_b64))
            claims = json.loads(_b64url_decode(body_b64))
        except ValueError:
            raise OidcError("id_token_malformed") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise OidcError("id_token_malformed")
        alg = header.get("alg")
        if alg not in ALGORITHMS:
            raise OidcError("id_token_alg")
        signature = _b64url_decode(sig_b64)
        jwk = await self._key_for(str(alg), header.get("kid"))
        _verify_signature(str(alg), jwk, f"{head_b64}.{body_b64}".encode("ascii"), signature)
        self._check_claims(claims, nonce)
        return claims

    async def _key_for(self, alg: str, kid: Any) -> dict[str, Any]:
        kty = _kty_for(alg)
        for refresh in (False, True):
            keys = [
                k
                for k in await self._keys(refresh=refresh)
                if k.get("kty") == kty and k.get("use", "sig") == "sig" and k.get("alg", alg) == alg
            ]
            if isinstance(kid, str):
                match = [k for k in keys if k.get("kid") == kid]
            else:
                match = keys if len(keys) == 1 else []
            if match:
                return match[0]
        raise OidcError("id_token_unknown_key")

    def _check_claims(self, claims: Mapping[str, Any], nonce: str) -> None:
        now = self._clock()
        issuer = claims.get("iss")
        if not isinstance(issuer, str) or not _same_issuer(issuer, self.provider.issuer):
            raise OidcError("id_token_iss")
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.provider.client_id not in audiences:
            raise OidcError("id_token_aud")
        azp = claims.get("azp")
        if (len(audiences) > 1 or azp is not None) and azp != self.provider.client_id:
            raise OidcError("id_token_azp")
        exp = _number(claims, "exp", required=True)
        iat = _number(claims, "iat", required=True)
        nbf = _number(claims, "nbf", required=False)
        assert exp is not None and iat is not None
        if exp <= now - CLOCK_SKEW_SECONDS:
            raise OidcError("id_token_expired")
        if iat > now + CLOCK_SKEW_SECONDS or (nbf is not None and nbf > now + CLOCK_SKEW_SECONDS):
            raise OidcError("id_token_not_yet_valid")
        sent = claims.get("nonce")
        if not isinstance(sent, str) or not secrets.compare_digest(
            sent.encode("utf-8"), nonce.encode("utf-8")
        ):
            raise OidcError("id_token_nonce")

    async def complete(self, code: str, *, verifier: str, nonce: str) -> Identity:
        """Exchange, verify and read: the person this sign-in names."""
        id_token = await self.exchange(code, verifier)
        claims = await self.verify_id_token(id_token, nonce=nonce)
        return identity_from_claims(claims, self.provider.groups_claim)


def _form_quote(value: str) -> str:
    """``application/x-www-form-urlencoded`` encoding, as RFC 6749 section 2.3.1 asks."""
    return urlencode({"": value})[1:]
