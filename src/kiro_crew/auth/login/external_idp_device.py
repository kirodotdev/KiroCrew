"""Work account sign-in with a code: for a Kiro Crew the browser cannot come back to.

Three steps against services that need no Kiro token: find the organization's identity
provider from the work e-mail domain or the Kiro start URL (:func:`find_organization`), ask
that provider for a code (:func:`request_code`), and poll it once per call
(:func:`poll_once`), RFC 8628. The profile step and the save are the caller's, shared with
the other code sign-ins.

Every address comes from the organization's own discovery document and is HTTPS, and no
redirect is followed. A provider's answer is never logged or quoted: an error carries the
HTTP status and the OAuth error name only.
"""

from __future__ import annotations

import asyncio
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

from kiro_crew import kiro_cps_hosts
from kiro_crew.auth.login import external_idp
from kiro_crew.auth.login.builder_id import DeviceAuthorization
from kiro_crew.auth.login.endpoints import USER_AGENT
from kiro_crew.auth.sign_in_input import InvalidExternalIdpInputError
from kiro_crew.auth.store import KasToken
from kiro_crew.connections.l0_probe import _https_url, _origin
from kiro_crew.dashboard.upstream_read import read_capped_response
from kiro_crew.http_proxy import resolve_proxy

_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# Ask each CPS host in table order, using its own Region rather than an alias.
_LOOKUP_REGIONS = tuple(
    region for region, host in kiro_cps_hosts.CPS_ENDPOINTS.items() if f".{region}." in host
)
_MAX_ANSWER_BYTES = 1024 * 1024
_MAX_CODE_SECS = 3600
_MIN_INTERVAL_SECS, _MAX_INTERVAL_SECS, _DEFAULT_INTERVAL_SECS = 1.0, 60.0, 5.0
_SLOW_DOWN_SECS = 5.0
_KIRO_START_PATH_RE = re.compile(r"/start/(K-[A-Z0-9]+)/?", re.IGNORECASE)
# The OAuth error names an error text or a log line may carry; any other stays unsaid.
_KNOWN_ERRORS = frozenset(
    {
        "access_denied",
        "authorization_declined",
        "authorization_pending",
        "expired_token",
        "invalid_client",
        "invalid_grant",
        "invalid_request",
        "invalid_scope",
        "server_error",
        "slow_down",
        "temporarily_unavailable",
        "unauthorized_client",
        "unsupported_grant_type",
    }
)
# How a provider says that this app, or any, may not sign in with a code. Some say it only
# on the poll, after the person approved.
_NOT_ENABLED = frozenset({"unauthorized_client", "unsupported_grant_type"})


class CodeSignInError(external_idp.ExternalIdpAuthError):
    """A Work account cannot sign in with a code; ``code`` says why to every surface."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class CodeExpiredError(external_idp.ExternalIdpAuthError):
    """The provider says the code expired before it was approved."""


def _not_enabled(data: dict[str, Any] | None) -> CodeSignInError | None:
    name = _error_name(data)
    codes = (data or {}).get("error_codes")
    if name not in _NOT_ENABLED and not (
        name == "invalid_client"
        and isinstance(codes, list)
        and any(type(code) is int and code == 7000218 for code in codes)
    ):
        return None
    return CodeSignInError(
        "work_account_code_not_enabled",
        "Your company's sign-in service doesn't let Kiro sign in with a code. Ask your admin to "
        "turn on device code sign-in for the Kiro app. "
        'In Microsoft Entra, this setting is called "Allow public client flows".',
    )


def lookup_start_url(start_url: str) -> str:
    """*start_url* as the organization lookup takes it: no scheme, upper-case ``K-`` part."""
    parts = urllib.parse.urlsplit(start_url)
    slug = _KIRO_START_PATH_RE.fullmatch(parts.path)
    if slug is None or parts.query or parts.port:
        raise InvalidExternalIdpInputError("not a Kiro start URL")
    return f"{(parts.hostname or '').lower()}/start/{slug[1].upper()}"


async def _post(
    session: aiohttp.ClientSession, url: str, **body: Any
) -> tuple[int, dict[str, Any] | None]:
    """The status and the JSON object of one POST's answer; ``None`` when it is not one."""
    # Off the event loop: a system proxy is read from the OS (the registry on Windows).
    proxy = await asyncio.to_thread(resolve_proxy, url)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    async with session.post(
        url, headers=headers, proxy=proxy, allow_redirects=False, **body
    ) as resp:
        raw = await read_capped_response(resp, _MAX_ANSWER_BYTES)
        status = resp.status
    try:
        data = json.loads(raw) if len(raw) <= _MAX_ANSWER_BYTES else None
    except (ValueError, RecursionError):
        data = None
    return status, data if isinstance(data, dict) else None


def _error_name(data: dict[str, Any] | None) -> str:
    """The known OAuth error name of an answer, or ``""``; no other text of it is kept."""
    name = (data or {}).get("error")
    return name if isinstance(name, str) and name in _KNOWN_ERRORS else ""


async def find_organization(
    *, domain: str, start_url: str, region: str, session: aiohttp.ClientSession
) -> external_idp.PortalIdpHandoff:
    """The identity provider of the organization *domain* or *start_url* belongs to.

    Asked in the typed *region*, else in each of :data:`_LOOKUP_REGIONS` until one knows it.
    A 4xx means "not here"; a 429, a 5xx or an unusable answer ends the lookup, because the
    organization may be there. Only the domain is sent, never the e-mail address.
    """
    lookup = {"startUrl": lookup_start_url(start_url)} if start_url else {"domainName": domain}
    for asked in [kiro_cps_hosts.cps_region(region)] if region else _LOOKUP_REGIONS:
        status, data = await _post(
            session, f"{kiro_cps_hosts.cps_url(asked)}GetLoginMetadata", json=lookup
        )
        if 400 <= status < 500 and status != 429:
            continue
        scopes = (data or {}).get("scopes") or []
        fields = {
            "issuer_url": (data or {}).get("issuerUrl"),
            "client_id": (data or {}).get("clientId"),
            "audience": (data or {}).get("audience") or "",
        }
        if (
            status != 200
            or not isinstance(scopes, list)
            or not all(isinstance(value, str) for value in [*fields.values(), *scopes])
        ):
            raise CodeSignInError(
                "organization_lookup_failed",
                f"Kiro couldn't look up your organization (HTTP {status}). Try again in a minute.",
            )
        return external_idp.handoff_from_callback(
            {**fields, "scopes": " ".join(scopes), "external_idp_region": asked}  # type: ignore[dict-item]
        )
    raise CodeSignInError(
        "organization_not_found",
        "Kiro couldn't find your organization. Check your work email or start URL, and the "
        "Region if you entered one.",
    )


def _seconds(value: Any, default: float) -> float:
    """A length of time from an answer, *default* when it names none; positive, or refused."""
    seconds = default if value is None else float(value)
    if not seconds > 0:
        raise ValueError("not a length of time")
    return seconds


async def request_code(
    meta: external_idp.ExternalIdpMetadata, *, session: aiohttp.ClientSession
) -> DeviceAuthorization:
    """Ask the organization's identity provider for a code to show."""
    if not meta.device_authorization_endpoint:
        raise CodeSignInError(
            "work_account_code_not_offered",
            "Your company's sign-in service doesn't offer sign-in with a code. Choose another way "
            "to sign in.",
        )
    form = {"client_id": meta.client_id, "scope": meta.with_offline_access()}
    if meta.audience:
        form["audience"] = meta.audience
    status, data = await _post(session, meta.device_authorization_endpoint, data=form)
    if status != 200 or data is None:
        name = _error_name(data)
        if refusal := _not_enabled(data):
            raise refusal
        raise external_idp.ExternalIdpAuthError(
            f"the company's sign-in service gave no code: HTTP {status} {name}".rstrip()
        )
    device_code, user_code = data.get("device_code"), data.get("user_code")
    try:
        if not (isinstance(device_code, str) and device_code and isinstance(user_code, str)):
            raise ValueError("no code")
        if not (0 < len(user_code) <= 64 and user_code.isprintable()):
            raise ValueError("a code that cannot be shown")
        page = _https_url(data.get("verification_uri"), "verification_uri")
        complete = data.get("verification_uri_complete")
        # Shown as the company's page, so it must be on the same site as the plain one.
        if complete and _origin(_https_url(complete, "verification_uri_complete")) == _origin(page):
            shown = complete
        else:
            shown = page
        if not shown.isprintable():
            raise ValueError("an address that cannot be shown")
        expires_in = _seconds(data.get("expires_in"), _MAX_CODE_SECS)
        interval = (
            _DEFAULT_INTERVAL_SECS if data.get("interval") is None else float(data["interval"])
        )
        if not interval >= 0:
            raise ValueError("not a length of time")
    except (TypeError, ValueError, OverflowError) as err:
        raise external_idp.ExternalIdpAuthError(
            "the company's sign-in service gave a code that cannot be used"
        ) from err
    return DeviceAuthorization(
        device_code=device_code,
        user_code=user_code,
        verification_uri=page,
        verification_uri_complete=shown,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=min(expires_in, _MAX_CODE_SECS)),
        interval_secs=min(max(interval, _MIN_INTERVAL_SECS), _MAX_INTERVAL_SECS),
    )


async def poll_once(
    meta: external_idp.ExternalIdpMetadata,
    auth: DeviceAuthorization,
    *,
    session: aiohttp.ClientSession,
) -> KasToken | None:
    """One poll: the token once the person approved, ``None`` while that is open.

    ``slow_down`` lengthens *auth*'s interval, which the caller keeps to.
    """
    form = {
        "grant_type": _DEVICE_GRANT,
        "client_id": meta.client_id,
        "device_code": auth.device_code,
    }
    status, data = await _post(session, meta.token_endpoint, data=form)
    if status == 200:
        return external_idp.token_from_answer(data, meta)
    name = _error_name(data)
    if name == "slow_down":
        auth.interval_secs = min(auth.interval_secs + _SLOW_DOWN_SECS, _MAX_INTERVAL_SECS)
        return None
    if name == "expired_token":
        raise CodeExpiredError("the code expired before it was approved")
    if refusal := _not_enabled(data):
        raise refusal
    if name == "authorization_pending" or status == 429 or status >= 500:
        # The code's own expiry bounds how long an outage is waited out.
        return None
    raise external_idp.ExternalIdpAuthError(f"token poll failed: HTTP {status} {name}".rstrip())
