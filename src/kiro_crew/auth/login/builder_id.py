"""AWS Builder ID / IAM Identity Center login via SSO-OIDC (device-code).

Fully independent of any Kiro-controlled gate: we register our own public OAuth client
at runtime (``RegisterClient``) and run the standard AWS SSO-OIDC device-code flow, so
this works for Builder ID and for any customer IAM Identity Center ``start_url``. We hit
the SSO-OIDC REST endpoints directly over aiohttp (rather than the boto3 SDK) to keep the
auth module on one HTTP client and testable with the same fake session as the social
flow.

Endpoints (all under ``https://oidc.<region>.amazonaws.com``):
  POST /client/register          -> {clientId, clientSecret, clientSecretExpiresAt}
  POST /device_authorization     -> {deviceCode, userCode, verificationUri,
                                     verificationUriComplete, expiresIn, interval}
  POST /token (grant device_code) -> {accessToken, refreshToken, expiresIn, ...}

RegisterClient returns a client_id + client_secret; both are persisted with the token so
refresh (a separate CreateToken call) can reuse them, with the registration's expiry so a
refresh refused past it can be told apart from any other refusal. The next sign-in into
the same slot reuses that registration while it is in date (:func:`stored_client`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from kiro_crew.auth.login.endpoints import (
    BUILDER_ID_START_URL,
    OIDC_CLIENT_NAME,
    OIDC_SCOPES,
    OIDC_SCOPES_EXTRA_KEY,
    USER_AGENT,
    IdcProfile,
    oidc_url,
)
from kiro_crew.auth.organization_block import (
    ORGANIZATION_BLOCKED_SIGN_IN_TEXT,
    blocked_by_organization,
)
from kiro_crew.auth.store import KasToken
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

_HEADERS = {"Content-Type": "application/x-amz-json-1.1", "User-Agent": USER_AGENT}
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

# A reused registration should outlive the sign-in it starts, since every refresh
# past its lapse is refused. One with under a week left is replaced instead.
REUSE_MARGIN_SECS = 7 * 24 * 3600

_ERROR_NAME_RE = re.compile(r"[A-Za-z_]{1,64}")


class BuilderIdAuthError(Exception):
    """Builder ID / IdC SSO-OIDC login failed."""


class OrganizationBlockedError(BuilderIdAuthError):
    """The organization's own network or key rule refused the sign-in."""

    def __init__(self) -> None:
        super().__init__(ORGANIZATION_BLOCKED_SIGN_IN_TEXT)


class StartUrlRejectedError(BuilderIdAuthError):
    """SSO-OIDC refused an Identity Center start URL (HTTP 400 ``invalid_request``).

    The message says what to change, because AWS's own text ("Invalid start url
    provided", "Invalid request") names neither the expected URL shape nor the
    region the portal was looked up in. ``names_start_url`` is False for the bare
    "Invalid request", which leaves the start URL and the region both in doubt.
    """

    def __init__(self, message: str, *, names_start_url: bool = True) -> None:
        super().__init__(message)
        self.names_start_url = names_start_url


def _start_url_rejection(body: str, *, start_url: str, region: str) -> StartUrlRejectedError | None:
    """Map a StartDeviceAuthorization 400 about the start URL to a readable error."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("error") != "invalid_request":
        return None
    detail = str(data.get("error_description") or "")[:200]
    names_start_url = "start url" in detail.lower()
    if names_start_url:
        advice = (
            f"AWS did not accept the start URL {start_url!r}. Use your company's AWS "
            "access portal URL, which looks like https://your-company.awsapps.com/start."
        )
    else:
        # A portal that does not exist and one looked up in the wrong region get
        # this same bare answer, so the likelier slip, the start URL, comes first.
        advice = (
            f"AWS found no Identity Center for {start_url!r} in region {region}. "
            "Check the start URL for a typo; if it is right, set Region to the "
            "region your company's Identity Center is in."
        )
    return StartUrlRejectedError(
        f"{advice} (AWS: {detail or 'invalid_request'})", names_start_url=names_start_url
    )


async def _parse_json(resp: aiohttp.ClientResponse, step: str) -> dict:
    """Decode a 200 body into a dict, or raise BuilderIdAuthError.

    Every parsing failure — undecodable body, non-object JSON — must surface as
    the flow's own error type: anything else escapes the API handler as an
    uncoded HTTP 500.
    """
    try:
        data = await resp.json(content_type=None)
    except (aiohttp.ClientError, ValueError) as err:
        raise BuilderIdAuthError(f"{step} returned an undecodable body") from err
    if not isinstance(data, dict):
        raise BuilderIdAuthError(f"{step} returned a non-object body")
    return data


def _error_name(data: object) -> str:
    """AWS's name for a refusal (``invalid_grant``), or "". Its own text is never passed on."""
    name = data.get("error") if isinstance(data, dict) else None
    return name if isinstance(name, str) and _ERROR_NAME_RE.fullmatch(name) else ""


async def _refusal(resp: aiohttp.ClientResponse) -> tuple[str, str]:
    """A refused call's body and error name, both "" when it cannot be read as text.

    A proxy's own error page can be in any encoding, and must not hide the status.
    """
    try:
        body = await resp.text()
        return body, _error_name(json.loads(body))
    except json.JSONDecodeError:
        return body, ""
    except (aiohttp.ClientError, ValueError, LookupError):
        return "", ""


def _require_str(data: dict, key: str, step: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise BuilderIdAuthError(f"{step} response is missing {key!r}")
    return value


@dataclass
class RegisteredClient:
    client_id: str
    client_secret: str
    client_secret_expires_at: int | None = None
    scopes: tuple[str, ...] = OIDC_SCOPES


def _token_scopes(token: KasToken) -> tuple[str, ...]:
    """The scopes ``token``'s registration was made with (unrecorded: OIDC_SCOPES)."""
    recorded = token.extra.get(OIDC_SCOPES_EXTRA_KEY)
    if isinstance(recorded, list) and all(isinstance(s, str) for s in recorded):
        return tuple(recorded)
    return OIDC_SCOPES


@dataclass
class DeviceAuthorization:
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_at: datetime
    interval_secs: float


async def register_client(
    region: str,
    *,
    session: aiohttp.ClientSession,
    scopes: tuple[str, ...] = OIDC_SCOPES,
    form: IdcProfile | None = None,
    redirect_uris: tuple[str, ...] = (),
) -> RegisteredClient:
    """Dynamic client registration — no Kiro-controlled gate, any app may do this.

    ``scopes`` is bound to the registration, so the device-code token and every
    refresh of it (which sends only the client credentials) carry the same ones.
    A start URL's registered ``form`` replaces ``scopes`` and adds its grant
    types and issuer URL. ``redirect_uris`` is for a browser sign-in.
    """
    if form is not None:
        scopes = form.scopes
    url = f"{oidc_url(region)}/client/register"
    payload = {
        "clientName": OIDC_CLIENT_NAME,
        "clientType": "public",
        "scopes": list(scopes),
    }
    if form is not None:
        payload.update(grantTypes=list(form.grant_types), issuerUrl=form.issuer_url)
    if redirect_uris:
        payload.update(redirectUris=list(redirect_uris))
    proxy = await asyncio.to_thread(resolve_proxy, url)  # on Windows it reads the registry
    async with session.post(url, json=payload, headers=_HEADERS, proxy=proxy) as resp:
        if resp.status not in (200, 201):
            body, name = await _refusal(resp)
            if blocked_by_organization(body):
                raise OrganizationBlockedError()
            raise BuilderIdAuthError(f"RegisterClient failed: HTTP {resp.status} {name}".rstrip())
        data = await _parse_json(resp, "RegisterClient")
    expires_at = data.get("clientSecretExpiresAt")
    return RegisteredClient(
        client_id=_require_str(data, "clientId", "RegisterClient"),
        client_secret=_require_str(data, "clientSecret", "RegisterClient"),
        client_secret_expires_at=expires_at if isinstance(expires_at, int) else None,
        scopes=tuple(scopes),
    )


def stored_client(
    token: KasToken | None, region: str, scopes: tuple[str, ...] = OIDC_SCOPES
) -> RegisteredClient | None:
    """The registration ``token`` carries, when a sign-in in ``region`` may reuse it.

    It must be from the same region, made with the same ``scopes``, and have a
    known expiry more than ``REUSE_MARGIN_SECS`` away. An entry stored before the
    expiry was kept has none, so its next sign-in registers anew.
    """
    if token is None or token.region != region:
        return None
    if _token_scopes(token) != tuple(scopes):
        return None
    if not (token.client_id and token.client_secret):
        return None
    lapses = token.client_secret_expires_at
    now = datetime.now(timezone.utc).timestamp()
    if not isinstance(lapses, int) or lapses <= now + REUSE_MARGIN_SECS:
        return None
    return RegisteredClient(token.client_id, token.client_secret, lapses, tuple(scopes))


async def start_device_authorization(
    client: RegisteredClient,
    *,
    region: str,
    start_url: str = BUILDER_ID_START_URL,
    session: aiohttp.ClientSession,
) -> DeviceAuthorization:
    url = f"{oidc_url(region)}/device_authorization"
    payload = {
        "clientId": client.client_id,
        "clientSecret": client.client_secret,
        "startUrl": start_url,
    }
    proxy = await asyncio.to_thread(resolve_proxy, url)  # on Windows it reads the registry
    async with session.post(url, json=payload, headers=_HEADERS, proxy=proxy) as resp:
        if resp.status != 200:
            body, name = await _refusal(resp)
            if blocked_by_organization(body):
                raise OrganizationBlockedError()
            if resp.status == 400 and start_url != BUILDER_ID_START_URL:
                rejected = _start_url_rejection(body, start_url=start_url, region=region)
                if rejected is not None:
                    raise rejected
            raise BuilderIdAuthError(
                f"StartDeviceAuthorization failed: HTTP {resp.status} {name}".rstrip()
            )
        data = await _parse_json(resp, "StartDeviceAuthorization")
    try:
        expires_in = int(data.get("expiresIn", 600))
        interval = float(data.get("interval", 5))
    except (TypeError, ValueError) as err:
        raise BuilderIdAuthError("StartDeviceAuthorization returned non-numeric timing") from err
    return DeviceAuthorization(
        device_code=_require_str(data, "deviceCode", "StartDeviceAuthorization"),
        user_code=_require_str(data, "userCode", "StartDeviceAuthorization"),
        verification_uri=_require_str(data, "verificationUri", "StartDeviceAuthorization"),
        verification_uri_complete=_require_str(
            data, "verificationUriComplete", "StartDeviceAuthorization"
        ),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        interval_secs=interval,
    )


async def poll_token_once(
    client: RegisteredClient,
    auth: DeviceAuthorization,
    *,
    region: str,
    identity: str = "builder_id",
    provider: str = "BuilderId",
    session: aiohttp.ClientSession,
) -> KasToken | None:
    """One non-blocking poll of the token endpoint.

    Returns the token when the user has approved, ``None`` while approval is still
    pending (``authorization_pending`` / ``slow_down`` — the caller owns the cadence,
    so slow_down is just "not yet" here), and raises BuilderIdAuthError for
    ``expired_token`` or any other terminal rejection.
    """
    url = f"{oidc_url(region)}/token"
    payload = {
        "clientId": client.client_id,
        "clientSecret": client.client_secret,
        "grantType": _DEVICE_GRANT,
        "deviceCode": auth.device_code,
    }
    proxy = await asyncio.to_thread(resolve_proxy, url)  # on Windows it reads the registry
    async with session.post(url, json=payload, headers=_HEADERS, proxy=proxy) as resp:
        try:
            data = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError, asyncio.TimeoutError):
            # Malformed, empty or unreadable body (e.g. a proxy or LB error page
            # during an outage): "not yet", mirroring the social poll's guard --
            # the issuer did answer, so the flow's own expiry bounds how long a
            # caller retries and no transport budget is charged.
            return None
        if resp.status == 200:
            if not isinstance(data, dict):
                raise BuilderIdAuthError("CreateToken returned a non-object body")
            return _token_from_create(data, client, region, identity, provider)
        err = data.get("error", "") if isinstance(data, dict) else ""
        if blocked_by_organization(data):
            raise OrganizationBlockedError()
    if err in ("authorization_pending", "slow_down"):
        return None
    if err == "expired_token":
        raise BuilderIdAuthError("device code expired before approval")
    raise BuilderIdAuthError(f"token poll failed: {err or 'unknown error'}")


async def poll_token(
    client: RegisteredClient,
    auth: DeviceAuthorization,
    *,
    region: str,
    identity: str = "builder_id",
    provider: str = "BuilderId",
    session: aiohttp.ClientSession,
) -> KasToken:
    """Poll the token endpoint until the user approves the device code."""
    url = f"{oidc_url(region)}/token"
    payload = {
        "clientId": client.client_id,
        "clientSecret": client.client_secret,
        "grantType": _DEVICE_GRANT,
        "deviceCode": auth.device_code,
    }
    while datetime.now(timezone.utc) < auth.expires_at:
        proxy = await asyncio.to_thread(resolve_proxy, url)
        async with session.post(url, json=payload, headers=_HEADERS, proxy=proxy) as resp:
            data = await resp.json()
            if resp.status == 200:
                return _token_from_create(data, client, region, identity, provider)
            # SSO-OIDC signals pending/slow-down via an error code with non-200.
            err = (data or {}).get("error", "")
        if err in ("authorization_pending", "slow_down"):
            await asyncio.sleep(auth.interval_secs + (5 if err == "slow_down" else 0))
            continue
        if err == "expired_token":
            raise BuilderIdAuthError("device code expired before approval")
        raise BuilderIdAuthError(f"token poll failed: {err or 'unknown error'}")

    raise BuilderIdAuthError("timed out waiting for device approval")


def _token_from_create(
    data: dict, client: RegisteredClient, region: str, identity: str, provider: str
) -> KasToken:
    access_token = data.get("accessToken")
    if not access_token:
        raise BuilderIdAuthError("CreateToken returned no access token")
    try:
        expires_in = int(data.get("expiresIn") or 3600)
    except (TypeError, ValueError) as err:
        raise BuilderIdAuthError("CreateToken returned a non-numeric expiry") from err
    return KasToken(
        access_token=access_token,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        provider=provider,
        identity=identity,
        refresh_token=data.get("refreshToken"),
        region=region,
        client_id=client.client_id,
        client_secret=client.client_secret,
        client_secret_expires_at=client.client_secret_expires_at,
        # Recorded only when not the default, so a prod token is stored as before.
        extra=(
            {} if client.scopes == OIDC_SCOPES else {OIDC_SCOPES_EXTRA_KEY: list(client.scopes)}
        ),
    )
