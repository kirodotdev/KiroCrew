"""Kiro control-plane bearer API — the one call IdC login needs.

An IAM Identity Center sign-in yields an SSO-OIDC access token, but KAS routes
enterprise traffic by ``profile ARN`` (the ``X-Kiro-Profile-Arn`` header), which the
token itself does not carry. kiro-cli resolves it by calling the Kiro control-plane
service's (CPS) ``ListAvailableProfiles`` with the fresh token; we do the same.
Contract mirrored from kiro-cli's ``list_available_profiles`` (its bearer client
pointed at ``Endpoint::cps_for_region``, AWS JSON 1.0 protocol, bearer auth):

  POST https://management.<region>.kiro.dev/
    Content-Type: application/x-amz-json-1.0
    X-Amz-Target: AmazonCodeWhispererService.ListAvailableProfiles
    Authorization: Bearer <accessToken>
    body: {"maxResults": ..., "nextToken": <from the previous page, if any>}
  -> {"profiles": [{"arn": ..., "profileName": ...}, ...], "nextToken": ...}

The host is the CPS deployment name under ``kiro.dev``, NOT the service id of the
vendored client (``KiroControlPlaneBearerService``): that id is only the Smithy
service name and has no DNS record, so deriving a hostname from it makes every IdC
poll die in the resolver right after the device code has been redeemed. The CPS
answers an invalid bearer with HTTP 400 ``AccessDeniedException`` rather than a
connection error, which is how a reachable-but-unauthorized call is told apart from
a wrong host. Every failure path here surfaces as a coded error rather than a
stored-but-unusable credential.

A page is rate-limited when its status line says 429, read before the body, or
when its error body's ``__type`` is ``ThrottlingException``, whatever the status
(the control plane has answered that type with HTTP 400). No page is asked again.
:func:`list_available_profiles` is the one place that names a failed listing
rate-limited: once a page was refused as rate-limited and no profile was read, it
raises :class:`ControlPlaneThrottled` whatever else failed.

A refusal's log line and exception text carry the HTTP status and the error type
only, never the body. :class:`ControlPlaneError` holds the same two as ``status``
and ``kind``, so the sign-in can show them; an answer that came as a 200 and could
not be read as a listing carries the status alone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

import aiohttp

from kiro_crew import __version__, kiro_cps_hosts
from kiro_crew.auth.login.endpoints import USER_AGENT
from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_TEXT, blocked_by_organization
from kiro_crew.http_proxy import resolve_proxy
from kiro_crew.relay_client.lease import error_type

logger = logging.getLogger(__name__)

# Page size per request. The listing follows ``nextToken`` to the last page: the
# service may answer a page with no profiles and a token, and a later page may list
# a profile the first did not.
_MAX_RESULTS = 10
# Bound on pages per listing, so a service that keeps handing out fresh tokens
# cannot hold a sign-in open. 20 pages of 10 is far beyond any real account.
_MAX_PAGES = 20
_TARGET = "AmazonCodeWhispererService.ListAvailableProfiles"
#: The effective settings of one profile (:func:`effective_settings_call`).
SETTINGS_TARGET = "KiroControlPlaneBearerService.GetEffectiveEnterpriseManagementResourceWithToken"
# The status of an answer that arrived as a success and could not be used as a
# listing: the failure names it, so the reader can tell it from a refusal.
_OK = 200

# Control-plane (CPS) endpoints per region, commercial and GovCloud, from the
# shared table (``kiro_cps_hosts``). A region without a CPS host of its own falls
# back to its partition's default (us-east-1, or us-gov-west-1 in GovCloud), never
# to another partition's host. Sign-in asks every host of the login region's
# partition, the login region's first.
_CPS_ENDPOINTS = kiro_cps_hosts.CPS_ENDPOINTS
#: The Regions a Crew may name for the built-in lease service (``tunnel.relay_lease_region``).
#: Commercial only: the relay has no GovCloud host.
CONTROL_PLANE_REGIONS = tuple(sorted(kiro_cps_hosts.COMMERCIAL_CPS_ENDPOINTS))

# A Kiro profile ARN; group 1 is the region, group 2 the AWS account.
_PROFILE_ARN_RE = re.compile(
    r"arn:[-a-z0-9]{1,63}:codewhisperer:([-a-z0-9]{1,63}):(\d{12}):profile/[A-Za-z0-9]{1,64}"
)


class ControlPlaneError(Exception):
    """Profile resolution against the Kiro control plane failed.

    ``status`` is the HTTP status of the answer that failed and ``kind`` its error
    type, a bare name (:func:`_error_type`). They are ``None`` and ``""`` when the
    failure had no answer to read them from. Nothing else of the answer is kept.
    """

    def __init__(self, message: str, *, status: int | None = None, kind: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind


class ControlPlaneThrottled(ControlPlaneError):
    """The control plane refused a call as rate-limited."""


class ControlPlaneBlocked(ControlPlaneError):
    """The organization's own key rule refused a call."""


def _error_type(text: str) -> str:
    """The exception name in an awsJson error body's ``__type``, or ``""``.

    The relay client's :func:`~kiro_crew.relay_client.lease.error_type` cuts the
    namespace and URL off and reads anything that is not a bare name as none, so no
    other text of the body can reach a log line through it.
    """
    try:
        body = json.loads(text)
    except (ValueError, RecursionError):
        return ""
    return (error_type(body.get("__type")) if isinstance(body, dict) else None) or ""


@dataclass
class KiroProfile:
    arn: str
    profile_name: str
    # The list's own mark that the organization turned off sign-in with a code.
    code_sign_in_off: bool = False


@dataclass
class ProfileListing:
    """Every profile one listing returned, plus where and how it was read.

    ``url`` and ``pages`` exist for diagnostics: an empty listing is reported with
    the host that answered and how many pages it took to say so. ``incomplete``
    says a host failed or stopped early, so a profile may be missing; ``blocked`` that the
    organization's own rule was one such failure.
    """

    profiles: list[KiroProfile]
    url: str
    pages: int
    incomplete: bool = False
    blocked: bool = False
    # Set only when the validated viewer host supplied the returned profiles.
    viewer_cps_url: str = ""


def control_plane_url(region: str) -> str:
    """CPS base URL for ``region``, falling back to its partition's default Region."""
    return kiro_cps_hosts.cps_url(region)


def known_control_plane_url(region: str) -> str:
    """The relay lease service's CPS URL for ``region``, or ``""``: never another Region's.

    Only the :data:`CONTROL_PLANE_REGIONS` have one; a GovCloud Region answers ``""``.
    """
    return kiro_cps_hosts.COMMERCIAL_CPS_ENDPOINTS.get(region, "")


def control_plane_urls(region: str) -> list[str]:
    """Every CPS host sign-in asks for *region*'s profiles, in the order it asks them.

    Only *region*'s own partition: a GovCloud token never reaches a commercial host.
    """
    return kiro_cps_hosts.partition_cps_urls(region)


def profile_region(profile_arn: str) -> str:
    """The region of a Kiro profile ARN (``arn:<partition>:codewhisperer:<region>:...``).

    Raises ``ControlPlaneError`` when *profile_arn* is not one. The answer only picks
    an entry of :data:`_CPS_ENDPOINTS` through :func:`control_plane_url`, so an
    unknown region still lands on a host from that table.
    """
    match = _PROFILE_ARN_RE.fullmatch(profile_arn or "")
    if match is None:
        raise ControlPlaneError("the signed-in profile is not a Kiro profile ARN")
    return match.group(1)


def profile_location(profile_arn: str | None) -> dict[str, str] | None:
    """The Region and AWS account a Kiro profile ARN lives in, or ``None``.

    ``{"region": ..., "account": ...}`` for a well-formed profile ARN; ``None`` for
    anything else, so a caller that only displays it never has to catch.
    """
    match = _PROFILE_ARN_RE.fullmatch(profile_arn or "")
    if match is None:
        return None
    return {"region": match.group(1), "account": match.group(2)}


def cps_headers(target: str, access_token: str, *, token_type: str = "") -> dict[str, str]:
    """The headers of one AWS JSON 1.0 bearer call to the control plane.

    *token_type* is ``EXTERNAL_IDP`` for an External IdP token (kiro-cli sends the
    ``TokenType`` header on those so CPS picks the right authenticator), else empty.
    """
    headers = {
        "Content-Type": "application/x-amz-json-1.0",
        "X-Amz-Target": target,
        "Authorization": f"Bearer {access_token}",
        "User-Agent": USER_AGENT,
    }
    if token_type:
        headers["TokenType"] = token_type
    return headers


def effective_settings_call(
    access_token: str, profile_arn: str, *, token_type: str = "", version_id: str = ""
) -> tuple[dict[str, str], dict[str, str]]:
    """The JSON body and headers that ask for one profile's effective settings.

    *version_id* is the answer the caller already holds, if any. The LTS policy fetch
    and the sign-in with a code (:mod:`.device_code_setting`) both send this.
    """
    body = {"profileArn": profile_arn, "clientSurface": "CREW", "clientVersion": __version__}
    if version_id:
        body["manifestVersionId"] = version_id
    return body, cps_headers(SETTINGS_TARGET, access_token, token_type=token_type)


def _code_sign_in_off(entry: dict) -> bool:
    """Whether a listed profile's own mark says sign-in with a code is off."""
    features = entry.get("optInFeatures")
    setting = features.get("deviceCodeSignIn") if isinstance(features, dict) else None
    return isinstance(setting, dict) and setting.get("toggle") == "OFF"


async def _profiles_page(
    url: str, body: dict[str, object], headers: dict[str, str], session: aiohttp.ClientSession
) -> tuple[list[KiroProfile], str | None]:
    """One ``ListAvailableProfiles`` page: its profiles and the next page's token.

    The token is ``None`` when the listing is complete. Raises ControlPlaneError on
    a non-200, an undecodable or malformed body, or a ``nextToken`` that is not a
    string; a rate-limited answer raises its subclass ControlPlaneThrottled.
    """
    # Off the event loop: a system proxy is read from the OS (the registry on Windows).
    proxy = await asyncio.to_thread(resolve_proxy, url)
    async with session.post(url, json=body, headers=headers, proxy=proxy) as resp:
        if resp.status != 200:
            throttled = resp.status == 429
            kind = ""
            if not throttled:
                # A 429 says rate-limited in its status line, so its body is not
                # read. Any other body only names the error type. A mislabelled or
                # unknown charset makes decoding raise, and that must still end as
                # ControlPlaneError so the caller can move on to the next host.
                try:
                    text = await resp.text()
                except (ValueError, LookupError):
                    text = ""
                kind = _error_type(text)
                if blocked_by_organization(text):
                    raise ControlPlaneBlocked(
                        ORGANIZATION_BLOCKED_TEXT, status=resp.status, kind=kind
                    )
                throttled = kind == "ThrottlingException"
            message = f"ListAvailableProfiles failed: HTTP {resp.status} {kind}".rstrip()
            if throttled:
                raise ControlPlaneThrottled(message, status=resp.status, kind=kind)
            raise ControlPlaneError(message, status=resp.status, kind=kind)
        try:
            # content_type=None: AWS JSON 1.0 replies carry
            # `application/x-amz-json-1.0`, which aiohttp's default
            # application/json gate would reject as ContentTypeError.
            data = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise ControlPlaneError(
                "ListAvailableProfiles returned an undecodable body", status=_OK
            ) from err
    if not isinstance(data, dict):
        raise ControlPlaneError("ListAvailableProfiles returned a non-object body", status=_OK)
    raw = data.get("profiles")
    if not isinstance(raw, list):
        raise ControlPlaneError("ListAvailableProfiles response has no 'profiles' list", status=_OK)
    next_token = data.get("nextToken")
    if next_token is not None and not isinstance(next_token, str):
        raise ControlPlaneError(
            "ListAvailableProfiles response has a non-string 'nextToken'", status=_OK
        )
    profiles: list[KiroProfile] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        arn = entry.get("arn")
        if isinstance(arn, str) and arn:
            profiles.append(
                KiroProfile(
                    arn=arn,
                    profile_name=str(entry.get("profileName") or ""),
                    code_sign_in_off=_code_sign_in_off(entry),
                )
            )
    return profiles, next_token or None


async def list_available_profiles(
    access_token: str,
    *,
    region: str,
    session: aiohttp.ClientSession,
    viewer_cps_url: str = "",
    token_type: str = "",
) -> ProfileListing:
    """Return every Kiro profile the caller can use, deduped by ARN in first-seen order.

    Every CPS host of *region*'s partition is asked, one after another, *region*'s
    own first (:func:`control_plane_urls`), because the
    Identity Center region does not name the control plane serving the profile (a
    us-east-1 instance can hold an eu-central-1 profile), and one account can hold
    profiles on several. Each host's listing reads every page
    (:func:`_list_profiles_at`). A host that refuses, answers malformed or cannot be
    reached is logged and skipped, so it never ends a sign-in whose profile another
    host lists. A non-empty result is returned whatever failed, marked ``incomplete``
    when a host did. An empty one raises the first failure as it was, one by the
    organization's own rule ahead of any other (a transport
    error stays one; one at the viewer host below comes last), since the failed host
    may hold the profile and an empty list would wrongly say there is none; when every host
    answered and listed none, the empty result names those hosts and the pages
    they took, for the diagnostic log.
    When a page was refused as rate-limited and the listing then fails, for any
    reason at any host, the failure raised is the first such ControlPlaneThrottled:
    this function is the only place that decides it.

    *viewer_cps_url* is the relay viewer's own control plane
    (``tunnel.relay_viewer_cps_url``, held to https:// or a loopback http:// when the
    config is read), passed only while the viewer is on. It is asked before the hosts
    above, because a non-prod control plane (gamma) holds profiles the prod hosts do
    not list, and a listing there with any profile is final. The viewer already sends
    this sign-in to that host, so asking it here shares the token with no new party.
    Any failure there, a transport error included, counts as a refusal and the prod
    hosts are asked next. The viewer host is asked only in the token Region's partition.
    A profile whose ARN is in the other partition is dropped from every host's answer,
    so a viewer that lists only such profiles counts as listing none.

    *token_type* is passed to :func:`cps_headers` (``EXTERNAL_IDP`` for an
    External IdP token).
    """
    if not kiro_cps_hosts.cps_url_matches_region(viewer_cps_url, region):
        viewer_cps_url = ""
    limited: list[ControlPlaneThrottled] = []
    try:
        return await _profiles_of_every_host(
            access_token, region, session, viewer_cps_url, limited, token_type
        )
    except (ControlPlaneError, aiohttp.ClientError, asyncio.TimeoutError) as err:
        if not limited or limited[0] is err:
            raise
        raise limited[0] from err


async def _profiles_of_every_host(
    access_token: str,
    region: str,
    session: aiohttp.ClientSession,
    viewer_cps_url: str,
    limited: list[ControlPlaneThrottled],
    token_type: str = "",
) -> ProfileListing:
    """The listing :func:`list_available_profiles` documents, host by host.

    Every page refused as rate-limited is added to *limited*.
    """
    errors: list[Exception] = []
    viewer_down: list[Exception] = []
    empty: list[ProfileListing] = []
    if viewer_cps_url:
        try:
            listing = await _list_profiles_at(
                viewer_cps_url, access_token, session, limited, region=region, token_type=token_type
            )
        except (ControlPlaneError, aiohttp.ClientError, asyncio.TimeoutError) as err:
            detail = _failure_detail(err)
            logger.warning("ListAvailableProfiles at %s failed: %s", viewer_cps_url, detail)
            failures = errors if isinstance(err, ControlPlaneError) else viewer_down
            # A block stays one: the pick below looks for the type. A throttle is kept in *limited*.
            kept = (
                ControlPlaneBlocked if isinstance(err, ControlPlaneBlocked) else ControlPlaneError
            )
            failures.append(
                kept(
                    f"the relay viewer control plane failed: {detail}",
                    status=getattr(err, "status", None),
                    kind=getattr(err, "kind", ""),
                )
            )
        else:
            if listing.profiles:
                result = _deduped(listing.profiles, [listing])
                result.viewer_cps_url = viewer_cps_url
                return result
            empty.append(listing)
    found: list[KiroProfile] = []
    listed: list[ProfileListing] = []
    for url in control_plane_urls(region):
        if url.rstrip("/") == viewer_cps_url.rstrip("/"):
            continue  # already asked above
        try:
            listing = await _list_profiles_at(
                url,
                access_token,
                session,
                limited,
                region=region,
                listed=bool(found),
                token_type=token_type,
            )
        except (ControlPlaneError, aiohttp.ClientError, asyncio.TimeoutError) as err:
            logger.warning("ListAvailableProfiles at %s failed: %s", url, _failure_detail(err))
            errors.append(err)
            continue
        if listing.profiles:
            found.extend(listing.profiles)
            listed.append(listing)
        else:
            empty.append(listing)
    errors += viewer_down
    if found:
        failed = bool(errors) or any(listing.incomplete for listing in empty)
        blocked = any(isinstance(err, ControlPlaneBlocked) for err in errors) or any(
            listing.blocked for listing in empty
        )
        return _deduped(found, listed, incomplete=failed, blocked=blocked)
    if errors:
        raise next((err for err in errors if isinstance(err, ControlPlaneBlocked)), errors[0])
    return ProfileListing(
        profiles=[],
        url=", ".join(listing.url for listing in empty),
        pages=sum(listing.pages for listing in empty),
    )


def _in_partition(profiles: list[KiroProfile], region: str, url: str) -> list[KiroProfile]:
    """*profiles* without those whose ARN is outside *region*'s AWS partition."""
    kept = [p for p in profiles if kiro_cps_hosts.arn_matches_region(p.arn, region)]
    if len(kept) < len(profiles):
        logger.warning(
            "ListAvailableProfiles at %s: dropped %d profile(s) of another AWS partition",
            url,
            len(profiles) - len(kept),
        )
    return kept


def _deduped(
    profiles: list[KiroProfile],
    listings: list[ProfileListing],
    *,
    incomplete: bool = False,
    blocked: bool = False,
) -> ProfileListing:
    """*profiles* with each ARN once, first-seen order, read from *listings*' hosts.

    A mark that sign-in with a code is off stays, whichever copy carried it.
    """
    by_arn: dict[str, KiroProfile] = {}
    for profile in profiles:
        if by_arn.setdefault(profile.arn, profile) is not profile and profile.code_sign_in_off:
            by_arn[profile.arn].code_sign_in_off = True
    return ProfileListing(
        profiles=list(by_arn.values()),
        url=", ".join(listing.url for listing in listings),
        pages=sum(listing.pages for listing in listings),
        incomplete=incomplete or any(listing.incomplete for listing in listings),
        blocked=blocked or any(listing.blocked for listing in listings),
    )


def _failure_detail(err: Exception) -> object:
    """What a listing failure logs: type only for a transport error, whose message
    can carry the resolver's text."""
    return err if isinstance(err, ControlPlaneError) else type(err).__name__


async def _list_profiles_at(
    url: str,
    access_token: str,
    session: aiohttp.ClientSession,
    limited: list[ControlPlaneThrottled],
    *,
    region: str,
    listed: bool = False,
    token_type: str = "",
) -> ProfileListing:
    """Every profile of *region*'s partition CPS host *url* lists, to the last page.

    A page fails on a non-200 or malformed body, on a token the service already
    handed out (a loop), and past :data:`_MAX_PAGES` pages. Such a failure, or a
    transport error, raises while no profile has been read, here or by an earlier
    host (*listed*); after that it is logged and ends this host's listing with the
    profiles already read. A page refused as rate-limited is added to *limited*
    either way.
    """
    headers = cps_headers(_TARGET, access_token, token_type=token_type)
    seen_tokens: set[str] = set()
    next_token: str | None = None
    profiles: list[KiroProfile] = []
    page = 0
    try:
        for page in range(1, _MAX_PAGES + 1):
            body: dict[str, object] = {"maxResults": _MAX_RESULTS}
            if next_token is not None:
                body["nextToken"] = next_token
            try:
                page_profiles, next_token = await _profiles_page(url, body, headers, session)
            except ControlPlaneThrottled as err:
                limited.append(err)
                raise
            profiles.extend(_in_partition(page_profiles, region, url))
            if next_token is None:
                return ProfileListing(profiles=profiles, url=url, pages=page)
            if next_token in seen_tokens:
                raise ControlPlaneError(
                    f"ListAvailableProfiles repeated a page token after {page} page(s)",
                    status=_OK,
                )
            seen_tokens.add(next_token)
        raise ControlPlaneError(
            f"ListAvailableProfiles did not finish within {_MAX_PAGES} pages", status=_OK
        )
    except (ControlPlaneError, aiohttp.ClientError, asyncio.TimeoutError) as err:
        if not (profiles or listed):
            raise
        logger.warning(
            "ListAvailableProfiles at %s stopped after page %d, keeping %d profile(s): %s",
            url,
            page,
            len(profiles),
            _failure_detail(err),
        )
        return ProfileListing(
            profiles=profiles,
            url=url,
            pages=page,
            incomplete=True,
            blocked=isinstance(err, ControlPlaneBlocked),
        )
