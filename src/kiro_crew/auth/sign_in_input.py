"""Checks on what a person types to start a sign-in, and the errors they raise.

Start URLs, work e-mail domains and Regions end up in hostnames and query strings, so
each is held to a strict shape here. ``auth.service`` imports every name back.
"""

from __future__ import annotations

import re

from kiro_crew import kiro_cps_hosts
from kiro_crew.auth.login.endpoints import _REGION_RE, BUILDER_ID_REGION
from kiro_crew.connections.l0_probe import _https_url


class MissingStartUrlError(Exception):
    """An IdC login was begun without the company start URL it requires."""


class InvalidRegionError(Exception):
    """A caller-supplied region is outside the AWS region-name grammar.

    The region is interpolated into the SSO-OIDC and control-plane hostnames
    (``https://oidc.<region>.amazonaws.com``), so anything beyond the strict
    grammar would let a crafted value (e.g. ``evil.com/``) redirect client
    registration, device codes, and token exchange to an attacker host.
    """


class RegionNotServedError(InvalidRegionError):
    """A caller-supplied region is in an AWS partition Kiro does not run in."""


class InvalidStartUrlError(Exception):
    """A caller-supplied Identity Center start URL is not one SSO-OIDC can take.

    ``reason`` is the broken rule's name from ``LoginTargetError``.
    """

    def __init__(self, message: str, *, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


def _canonical_start_url(raw: str) -> str:
    """The start URL in the canonical form the cloud login target also stores.

    Adds a missing ``https://``, and a missing ``/start`` on an
    ``<org>.awsapps.com`` or ``<org>.awsapps.cn`` host only (SSO-OIDC refuses
    ``https://<org>.awsapps.com`` with "Invalid start url provided", and refuses
    a ``ssoins-<id>`` portal host the same way once ``/start`` is added). Drops
    the ``#/...`` fragment the portal's own address bar shows: a fragment never
    leaves the browser, so it names the same portal. ``""`` for blank input.
    """
    value = (raw or "").strip().split("#", 1)[0]
    if not value:
        return ""
    # Imported here: kiro_crew.cloud pulls in the sandbox and deploy modules,
    # which the auth service has no other use for.
    from kiro_crew.cloud.login_target import LoginTargetError, normalize_start_url

    try:
        return normalize_start_url(value)
    except LoginTargetError as exc:
        reason = str(exc)
        raise InvalidStartUrlError(
            f"{reason[:1].upper()}{reason[1:]}. Use your company's AWS access portal "
            "URL, which looks like https://your-company.awsapps.com/start.",
            reason=exc.reason,
        ) from exc


class InvalidExternalIdpInputError(Exception):
    """An organization sign-in was begun with a domain or start URL that is malformed.

    Both values travel to the Kiro portal as lookup hints, so they are checked
    against a strict shape before the URL is built.
    """


_DOMAIN_LABEL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_DOMAIN_TLD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz")
_MAX_START_URL_LEN = 2048
# The only start URL that may be pasted without its scheme: Kiro's own.
_KIRO_START_URL_PREFIX = "kiro.dev/start/"


def _is_domain(name: str) -> bool:
    """A DNS domain name: dot-joined labels of letters, digits and inner hyphens,
    ending in an alphabetic TLD. Nothing that could close or extend the query
    parameter."""
    if not 1 <= len(name) <= 253:
        return False
    *hosts, tld = name.split(".")
    if not hosts or not 2 <= len(tld) <= 63 or not set(tld) <= _DOMAIN_TLD_CHARS:
        return False
    return all(
        1 <= len(label) <= 63
        and set(label) <= _DOMAIN_LABEL_CHARS
        and label[0] != "-"
        and label[-1] != "-"
        for label in hosts
    )


def _clean_external_idp_domain(value: str) -> str:
    """Normalise a work e-mail address or domain to the bare domain, or refuse it."""
    cleaned = (value or "").strip().lower()
    if not cleaned:
        return ""
    if "@" in cleaned:
        cleaned = cleaned.rsplit("@", 1)[1]
    if not _is_domain(cleaned):
        raise InvalidExternalIdpInputError("not a work e-mail domain")
    return cleaned


def _clean_external_idp_start_url(value: str) -> str:
    """Require an absolute, credential-free HTTPS Kiro start URL, or refuse it.

    A ``kiro.dev/start/<slug>`` value with no scheme and no ``@``, the form
    Kiro's profile page copies, gets its ``https://`` from the Identity Center
    start-URL normaliser. Anything else must still be typed with ``https://``.
    """
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) > _MAX_START_URL_LEN or any(c.isspace() for c in cleaned):
        raise InvalidExternalIdpInputError("not a Kiro start URL")
    if "://" not in cleaned:
        if "@" in cleaned or not cleaned.lower().startswith(_KIRO_START_URL_PREFIX):
            raise InvalidExternalIdpInputError("not a Kiro start URL")
        from kiro_crew.cloud.login_target import LoginTargetError, normalize_start_url

        try:
            cleaned = normalize_start_url(cleaned)
        except LoginTargetError as err:
            raise InvalidExternalIdpInputError("not a Kiro start URL") from err
    try:
        return _https_url(cleaned, "start URL")
    except ValueError as err:
        raise InvalidExternalIdpInputError("not a Kiro start URL") from err


# Access portal hosts that name their Identity Center's Region, in group 1, 2 or 3. A
# GovCloud ``us-gov-home`` host may name none: ``us-gov-west-1``, never a commercial Region.
_PORTAL_HOST_RE = re.compile(
    r"https://(?:ssoins-[0-9a-z]+\."
    r"(?:([a-z0-9-]+)\.portal\.amazonaws\.com|portal\.([a-z0-9-]+)\.app\.aws)"
    r"|start\.(?:(us-gov-[a-z0-9-]+)\.)?us-gov-home\.awsapps\.com)(?:/.*)?"
)


# The China partition's access portal hosts, which name no Region.
_CHINA_PORTAL_HOST_RE = re.compile(r"https://[^/]+\.(?:awsapps|amazonaws\.com)\.cn(?:/.*)?")


def _clean_region(raw: str) -> str:
    """A typed Region, or ``""``; refuses one Kiro does not serve or not a Region name."""
    region = (raw or "").strip()
    if not kiro_cps_hosts.is_served(region):
        raise RegionNotServedError(f"Kiro isn't available in the AWS Region {region[:64]!r}.")
    if region and not _REGION_RE.fullmatch(region):
        raise InvalidRegionError(f"not an AWS region name: {region[:64]!r}")
    return region


def _portal_region(start_url: str) -> str:
    """The Region a canonical *start_url*'s own host names, or ``""``."""
    match = _PORTAL_HOST_RE.fullmatch(start_url)
    region = (match[1] or match[2] or match[3] or "us-gov-west-1") if match else ""
    return region if _REGION_RE.fullmatch(region) else ""


def _company_portal(start_url: str, region: str) -> tuple[str, str]:
    """The canonical start URL and the SSO Region of a Company SSO begin.

    Raises the error that names what is wrong with either.
    """
    region = _clean_region(region)
    cleaned = _canonical_start_url(start_url)
    if not cleaned:
        raise MissingStartUrlError("idc login requires the company start URL")
    portal_region = _portal_region(cleaned)
    if _CHINA_PORTAL_HOST_RE.fullmatch(cleaned) or not kiro_cps_hosts.is_served(portal_region):
        raise InvalidStartUrlError(
            "Kiro isn't available in this start URL's AWS Region.",
            reason="region_not_served",
        )
    return cleaned, region or portal_region or BUILDER_ID_REGION
