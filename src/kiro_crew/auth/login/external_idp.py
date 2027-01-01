"""External IdP (enterprise SSO) login via authorization-code against the customer IdP.

Where the browser cannot come back to Kiro Crew, :mod:`.external_idp_device` signs in with
a code instead, from the same metadata and to the same token.

The portal returns the customer's IdP metadata (issuer, client_id, scopes, etc.); we
run a standard authorization-code + PKCE flow directly against that IdP's endpoints and
exchange the code at its token endpoint. ``offline_access`` is ensured in scope so a
refresh token is issued (refresh itself lives in refresh.py).

The resulting token carries ``provider='ExternalIdp'`` and ``auth_method='external_idp'``
so KAS classifies it as enterprise governance and emits the EXTERNAL_IDP TokenType.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from kiro_crew import kiro_cps_hosts
from kiro_crew.auth.login.endpoints import _REGION_RE, DEFAULT_TOKEN_TTL_SECS, USER_AGENT
from kiro_crew.auth.store import KasToken
from kiro_crew.connections.l0_probe import _https_url, _validate_issuer, same_issuer
from kiro_crew.dashboard.upstream_read import read_capped_response
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)


class ExternalIdpAuthError(Exception):
    """External IdP authorization-code login failed."""


@dataclass
class ExternalIdpMetadata:
    """IdP details the portal hands back for the enterprise SSO flow."""

    issuer_url: str
    client_id: str
    scopes: str
    authorization_endpoint: str
    token_endpoint: str
    login_hint: str | None = None
    audience: str | None = None
    # "" when the provider names no usable one: it has no sign-in with a code.
    device_authorization_endpoint: str = ""

    def with_offline_access(self) -> str:
        """Return scopes guaranteed to include offline_access (for refresh tokens)."""
        return with_offline_access(self.scopes)


def with_offline_access(scopes: str) -> str:
    """*scopes* (space-separated) with ``offline_access`` among them."""
    parts = scopes.split()
    if "offline_access" not in parts:
        parts.append("offline_access")
    return " ".join(parts)


def build_authorization_url(
    meta: ExternalIdpMetadata,
    *,
    redirect_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    """Standard OIDC authorization-code + PKCE request URL against the customer IdP."""
    params = {
        "response_type": "code",
        "client_id": meta.client_id,
        "redirect_uri": redirect_uri,
        "scope": meta.with_offline_access(),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if meta.login_hint:
        params["login_hint"] = meta.login_hint
    if meta.audience:
        params["audience"] = meta.audience
    # The endpoint may carry its own query (a tenant or policy selector); the OAuth
    # parameters are appended to it, never glued on with a second '?'.
    separator = "&" if urllib.parse.urlsplit(meta.authorization_endpoint).query else "?"
    return f"{meta.authorization_endpoint}{separator}{urllib.parse.urlencode(params)}"


@dataclass
class PortalIdpHandoff:
    """What the Kiro portal's external_idp callback leg names: the org's IdP client.

    The leg carries no code and no endpoints. The endpoints come from the issuer's
    own discovery document (:func:`discover`), never from the redirect. ``region`` is
    the Region the portal found the organization in, kept when it has no control plane
    so its partition can still be checked, ``""`` when it names none.
    """

    issuer_url: str
    client_id: str
    scopes: str
    login_hint: str | None = None
    audience: str | None = None
    region: str = ""


# Upper bound on any URL or identifier taken from the portal leg or the discovery
# document: long enough for every real issuer, short enough that a hostile value
# cannot balloon the stored token or the authorization URL.
_MAX_URL_LEN = 2048
_MAX_FIELD_LEN = 1024
# A real discovery document is a few KiB; this only stops an endless body.
_MAX_DISCOVERY_BYTES = 1024 * 1024


def check_partition(typed_region: str, named_region: str) -> None:
    """Refuse a hand-off whose Region is in another AWS partition than the typed one.

    *typed_region* is the Region typed on the organization form ("" = none typed);
    *named_region* is the one the sign-in page answered with, "" counting as
    commercial, so a typed GovCloud Region needs the page to confirm it. A named
    value that is not a Region counts as none, and is never echoed.
    """
    if not _REGION_RE.fullmatch(named_region):
        named_region = ""
    if not typed_region or kiro_cps_hosts.is_govcloud(named_region) == kiro_cps_hosts.is_govcloud(
        typed_region
    ):
        return
    if not named_region:
        raise ExternalIdpAuthError(
            f"Kiro could not confirm that your organization is in {typed_region}. Check "
            "the Region and your work e-mail, then try again."
        )
    raise ExternalIdpAuthError(
        f"Your organization was found in {named_region}, but you typed "
        f"{typed_region}. Leave Region empty, or enter the Region your organization "
        "uses together with your work e-mail."
    )


def handoff_from_callback(query: Mapping[str, str]) -> PortalIdpHandoff:
    """Parse the portal's external_idp callback leg; raises on a missing or bad field."""
    raw_issuer = query.get("issuer_url")
    if not raw_issuer or len(raw_issuer) > _MAX_URL_LEN:
        raise ExternalIdpAuthError("issuer_url is missing or too long")
    try:
        issuer_url = _validate_issuer(raw_issuer, "issuer_url")
    except ValueError as err:
        raise ExternalIdpAuthError(str(err)) from err
    client_id = query.get("client_id") or ""
    if not client_id or len(client_id) > _MAX_FIELD_LEN:
        raise ExternalIdpAuthError("portal callback carried no usable client_id")
    scopes = query.get("scopes") or ""
    if len(scopes) > _MAX_FIELD_LEN:
        raise ExternalIdpAuthError("portal callback scopes are too long")
    # The portal sends the scope list comma- or space-separated; OAuth wants spaces.
    scope_list = " ".join(s for s in scopes.replace(",", " ").split() if s)
    login_hint = query.get("login_hint") or None
    audience = query.get("audience") or None
    for name, value in (("login_hint", login_hint), ("audience", audience)):
        if value is not None and len(value) > _MAX_FIELD_LEN:
            raise ExternalIdpAuthError(f"portal callback {name} is too long")
    region = (query.get("external_idp_region") or "").strip().lower()
    return PortalIdpHandoff(
        issuer_url=issuer_url,
        client_id=client_id,
        scopes=scope_list or "openid",
        login_hint=login_hint,
        audience=audience,
        region=region if _REGION_RE.fullmatch(region) else "",
    )


def discovery_url(issuer_url: str) -> str:
    """``{issuer}/.well-known/openid-configuration`` (one trailing slash dropped)."""
    return issuer_url.rstrip("/") + "/.well-known/openid-configuration"


async def discover(
    handoff: PortalIdpHandoff, *, session: aiohttp.ClientSession
) -> ExternalIdpMetadata:
    """Read the issuer's OIDC discovery document and return the full IdP metadata.

    The document must name the same issuer the portal named (OIDC Discovery 1.0
    §4.3) and HTTPS authorization and token endpoints; anything else is refused, so
    a redirect that names one issuer cannot send the code exchange to another host.
    """
    url = discovery_url(handoff.issuer_url)
    # No redirect: the issuer host cannot bounce this GET to an internal address.
    async with session.get(
        url,
        headers={"User-Agent": USER_AGENT},
        proxy=await asyncio.to_thread(resolve_proxy, url),
        allow_redirects=False,
    ) as resp:
        if resp.status != 200:
            raise ExternalIdpAuthError(f"OIDC discovery failed: HTTP {resp.status}")
        try:
            body = await read_capped_response(resp, _MAX_DISCOVERY_BYTES)
        except aiohttp.ClientError as err:
            raise ExternalIdpAuthError("OIDC discovery returned an undecodable body") from err
    if len(body) > _MAX_DISCOVERY_BYTES:
        raise ExternalIdpAuthError("OIDC discovery document is too large")
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise ExternalIdpAuthError("OIDC discovery returned an undecodable body") from err
    if not isinstance(doc, dict):
        raise ExternalIdpAuthError("OIDC discovery returned a non-object body")
    issuer = doc.get("issuer")
    if not isinstance(issuer, str) or not same_issuer(issuer, handoff.issuer_url):
        raise ExternalIdpAuthError("OIDC discovery names a different issuer")
    endpoints: list[str] = []
    for field in ("authorization_endpoint", "token_endpoint"):
        value = doc.get(field)
        if not isinstance(value, str) or not value or len(value) > _MAX_URL_LEN:
            raise ExternalIdpAuthError(f"{field} is missing or too long")
        try:
            endpoints.append(_https_url(value, field))
        except ValueError as err:
            raise ExternalIdpAuthError(str(err)) from err
    authorization_endpoint, token_endpoint = endpoints
    device_endpoint = doc.get("device_authorization_endpoint")
    try:
        device_endpoint = _https_url(device_endpoint, "device_authorization_endpoint")
    except ValueError:
        device_endpoint = ""  # Only the sign-in with a code needs it.
    return ExternalIdpMetadata(
        issuer_url=handoff.issuer_url,
        client_id=handoff.client_id,
        scopes=handoff.scopes,
        authorization_endpoint=authorization_endpoint,
        token_endpoint=token_endpoint,
        login_hint=handoff.login_hint,
        audience=handoff.audience,
        device_authorization_endpoint=(
            device_endpoint if len(device_endpoint) <= _MAX_URL_LEN else ""
        ),
    )


async def exchange_code(
    meta: ExternalIdpMetadata,
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    session: aiohttp.ClientSession,
) -> KasToken:
    """Exchange the authorization code at the IdP token endpoint (form-encoded)."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": meta.client_id,
        "code_verifier": code_verifier,
    }
    async with session.post(
        meta.token_endpoint,
        data=form,
        headers={"User-Agent": USER_AGENT},
        proxy=resolve_proxy(meta.token_endpoint),
    ) as resp:
        if resp.status != 200:
            body = await resp.text()
            raise ExternalIdpAuthError(f"token exchange failed: HTTP {resp.status} {body[:500]}")
        try:
            data = await resp.json()
        except (aiohttp.ClientError, ValueError) as err:
            raise ExternalIdpAuthError("token exchange returned an undecodable body") from err
    return token_from_answer(data, meta)


def token_from_answer(data: object, meta: ExternalIdpMetadata) -> KasToken:
    """The token of a token endpoint's successful answer, however the sign-in was made."""
    if not isinstance(data, dict):
        raise ExternalIdpAuthError("token exchange returned a non-object body")
    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise ExternalIdpAuthError("token exchange returned no access token")
    try:
        expires_in = int(data.get("expires_in") or DEFAULT_TOKEN_TTL_SECS)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    except (TypeError, ValueError, OverflowError) as err:
        raise ExternalIdpAuthError("token exchange returned a non-numeric expiry") from err
    refresh_token = data.get("refresh_token")
    if refresh_token is not None and not isinstance(refresh_token, str):
        raise ExternalIdpAuthError("token exchange returned a refresh token that is not text")
    return KasToken(
        access_token=access_token,
        expires_at=expires_at,
        provider="ExternalIdp",
        identity="external_idp",
        refresh_token=refresh_token,
        auth_method="external_idp",
        client_id=meta.client_id,
        token_endpoint=meta.token_endpoint,
        scopes=granted_scope(data, meta.with_offline_access()),
        audience=meta.audience,
    )


def granted_scope(data: Mapping[str, object], requested: str) -> str:
    """The scope a token response GRANTED (RFC 6749 §5.1), else *requested*.

    An IdP may grant less than was asked for and refuse a refresh that asks for
    more, so the stored scope is the granted one whenever the response names it.
    """
    scope = data.get("scope")
    if isinstance(scope, str) and scope.strip():
        return " ".join(scope.split())
    return requested
