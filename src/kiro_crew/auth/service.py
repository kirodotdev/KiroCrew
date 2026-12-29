"""KasLoginService — orchestrates interactive KAS-mode login for the dashboard API.

Ties the token store, install-shape detection, and the device-code login flow into
the small state machine the HTTP handlers expose: status -> begin -> poll -> (token
saved) / logout. The service owns the pending-login table because the device flow is
inherently two requests apart (begin returns the user code, poll observes approval),
and the DeviceAuthorization codes must never leave the gateway process — the browser
only ever sees the verification URI.

Polling is single-shot by design: the dashboard drives the cadence, so a slow or
abandoned login never pins a server-side task. Expiry is enforced locally from the
authorization's own deadline, which also bounds how long an abandoned entry lives.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import aiohttp

from kiro_crew import kiro_cps_hosts
from kiro_crew.auth.login import builder_id, control_plane, device, external_idp, portal
from kiro_crew.auth.login.endpoints import (
    _REGION_RE,
    BUILDER_ID_REGION,
    BUILDER_ID_START_URL,
    USER_AGENT,
    idc_profile,
    oidc_scopes,
    social_service_url,
)
from kiro_crew.auth.refresh import (
    HTTP_TIMEOUT,
    IdentitySignedOut,
    RefreshBlocked,
    RefreshError,
    RefreshRejected,
    ensure_fresh,
)
from kiro_crew.auth.shape import Transport, select_transport
from kiro_crew.auth.store import (
    KNOWN_IDENTITIES,
    KasToken,
    SocialProvider,
    TokenStore,
    TokenStoreError,
)
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY, is_signed_in, recorded_start_url
from kiro_crew.connections.l0_probe import _https_url
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

_HEADERS = {"Content-Type": "application/json", "User-Agent": USER_AGENT}

# How many CONSECUTIVE connection-level poll failures one pending login absorbs before
# a poll reports the auth service unreachable. The poll is the longest-lived request in
# a login -- one every few seconds for as long as the user takes to approve in their
# browser -- so a closed keep-alive connection, a DNS blip or a few seconds offline is
# the expected case, not evidence the login failed. Any poll that gets an answer clears
# the count, so only a sustained outage crosses it.
MAX_POLL_TRANSPORT_FAILURES = 3

# The whole time a sign-out's revoke call may take. The local sign-out is already
# done by then, so this only bounds a shell command's or a shutdown's wait for it.
REVOKE_TIMEOUT = aiohttp.ClientTimeout(total=5)

# How long an approved company sign-in that lists several Kiro profiles waits for
# the user to pick one, capped by the approved token's own expiry.
PROFILE_CHOICE_WAIT = timedelta(minutes=10)

# The store slots whose Kiro profile is the user's company's own, so its Region and
# AWS account say where Kiro was set up (``status``'s ``profile``).
_COMPANY_IDENTITIES = frozenset({"identity_center", "external_idp"})


def _load_relay_viewer_cps_url() -> str:
    """``tunnel.relay_viewer_cps_url`` while ``tunnel.relay_viewer_enabled`` is on, else "".

    The config build keeps a URL that is not https:// (or loopback http://) as set,
    with a warning, so it is checked here: such a URL answers "" and sign-in never
    sends a token to it. A non-empty answer is one the viewer itself would call. An
    unreadable config answers "", which keeps the prod-only lookup.
    """
    tunnel = _load_tunnel()
    if getattr(tunnel, "relay_viewer_enabled", False) is not True:
        return ""
    url = getattr(tunnel, "relay_viewer_cps_url", "")
    url = url.strip() if isinstance(url, str) else ""
    if url:
        from kiro_crew.relay_client.lease import lease_url_problem

        if lease_url_problem(url) is not None:
            return ""
    return url


def _load_oidc_scope_prefix() -> str:
    """``tunnel.relay_viewer_oidc_scope_prefix`` (already validated), else ""."""
    prefix = getattr(_load_tunnel(), "relay_viewer_oidc_scope_prefix", "")
    return prefix if isinstance(prefix, str) else ""


def _load_tunnel() -> Any:
    """The ``tunnel`` config section, or None when the config cannot be read."""
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return KiroCrewConfig.load().tunnel
    except Exception as exc:  # noqa: BLE001 - any failure keeps the defaults
        logger.debug("tunnel settings unreadable for sign-in (%s)", type(exc).__name__)
        return None


async def _relay_viewer_cps_url() -> str:
    """:func:`_load_relay_viewer_cps_url`, off the event loop (the config read is file I/O)."""
    return await _off_loop(_load_relay_viewer_cps_url)


async def _oidc_scope_prefix() -> str:
    """:func:`_load_oidc_scope_prefix`, off the event loop."""
    return await _off_loop(_load_oidc_scope_prefix)


async def _off_loop(func: Callable[[], str]) -> str:
    from kiro_crew.executors import relay_viewer_executor

    return await asyncio.get_running_loop().run_in_executor(relay_viewer_executor(), func)


class UnknownLoginError(Exception):
    """The login_id does not match any pending device authorization."""


class UnknownProfileError(Exception):
    """A profile pick named an ARN the waiting sign-in did not offer."""


class ProfileChoiceUnavailable(Exception):
    """The stored sign-in cannot be offered its Kiro profiles again; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SignedOutDuringLoginError(Exception):
    """The user signed out while this begin was still talking to the issuer.

    The login is never registered (its poll would have re-filled the vault the
    user had just emptied), so the dashboard starts over from the signed-out
    chooser rather than polling a code that leads nowhere.
    """


class UnknownIdentityError(ValueError):
    """A caller named an identity slot (``replaces``) the store does not have.

    A ``ValueError`` so branchless callers keep treating it as a bad request; a
    distinct type so the handler can answer ``invalid_identity`` rather than
    blaming the provider.
    """


class MissingStartUrlError(Exception):
    """An IdC login was begun without the company start URL it requires."""


class LoopbackUnavailableError(Exception):
    """A loopback login cannot start here: wrong transport or no free callback port.

    The dashboard treats this as 'fall back to the device flow now', so it is a
    coded 409 rather than a failure.
    """


class _LoopbackExchangeError(Exception):
    """A loopback sign-in's code exchange failed after the browser came back."""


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


# The control-plane region an organization sign-in resolves its profile in when neither
# the user nor the portal's callback names one (the same default as the IdC flow).
_EXTERNAL_IDP_DEFAULT_REGION = BUILDER_ID_REGION

# login_option / provider name the dashboard sends for the organization sign-in.
EXTERNAL_IDP_PROVIDER = "external_idp"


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


@dataclass
class _PendingLogin:
    """A social device authorization awaiting user approval, keyed by login_id."""

    auth: device.DeviceAuthorization
    provider: SocialProvider
    # Consecutive polls that never reached the issuer. Lives on the entry so it
    # disappears with the login itself, and so two flows cannot share a budget.
    transport_failures: int = 0


@dataclass
class _PendingOidcLogin:
    """An SSO-OIDC device authorization (Builder ID / IdC) awaiting approval.

    Carries the dynamically-registered client because the token poll needs its
    credentials, and the identity/provider pair because they decide both the store
    entry and KAS's governance classification. ``resolve_profile`` marks the IdC
    path, whose token is unusable until a profile ARN is attached. ``held_token`` is
    set when that path lists several profiles: the approved token then waits here,
    with the ``profiles`` offered, until a poll picks one or ``choice_deadline``
    passes.
    """

    client: builder_id.RegisteredClient
    auth: builder_id.DeviceAuthorization
    region: str
    identity: str
    provider: str
    resolve_profile: bool
    # The start URL the authorization was begun against, recorded on the stored
    # token (``KasToken.extra["start_url"]``) so a later ``whoami`` can say WHICH
    # organisation an Identity Center sign-in belongs to. Configuration, not a
    # credential.
    start_url: str = ""
    # Same budget as _PendingLogin.transport_failures, for the SSO-OIDC poll.
    transport_failures: int = 0
    # True while one poll of this login is between the token call and its answer.
    # That poll may have redeemed the device code and be waiting on the profile
    # lookup; a second poll then would present the spent code, be refused, and
    # drop the login under the first.
    polling: bool = False
    # Out of the repr: KasToken's own repr prints the token.
    held_token: KasToken | None = field(default=None, repr=False)
    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    selected: str = ""
    choice_deadline: datetime | None = None
    # The store's sign-in generation when ``held_token`` was approved. The pick
    # saves only while it is unchanged, so a sign-in that finished during the wait
    # is not overwritten by this older approval.
    signin_gen: str = ""


@dataclass
class _PendingProfileChoice:
    """A stored company sign-in offered its Kiro profiles again, waiting for a pick.

    No device code exists: the profiles were listed with the stored sign-in's own
    token. ``signin_gen`` is the store's sign-in generation at that read; a pick is
    stored only while it still is (``_save_token``).
    """

    # Out of the repr: KasToken's own repr prints the token.
    held_token: KasToken = field(repr=False)
    profiles: list[control_plane.KiroProfile]
    selected: str
    choice_deadline: datetime
    signin_gen: str


def _profile_changeable(token: KasToken | None) -> bool:
    """Whether *token*'s Kiro profile can be changed without a new sign-in.

    Only a company sign-in (IAM Identity Center or External IdP) lists profiles to
    choose from. Not one whose start URL an edition pins a profile for, and not on
    an LTS build, where the account lock holds the profile the gateway started
    with. Blocking (reads config).
    """
    if token is None or token.identity not in _COMPANY_IDENTITIES:
        return False
    from kiro_crew import edition

    if edition.is_lts():
        return False
    pinned = idc_profile(recorded_start_url(token))
    return pinned is None or not pinned.profile_arn


#: What a company sign-in with no Kiro profile is told: the organization assigns
#: profiles, so only its administrator can fix it.
_NO_PROFILE_TEXT = (
    "Ask your administrator to give this sign-in a Kiro profile. Without one, it can't run "
    "chats."
)


def _choice_answer(
    pending: _PendingOidcLogin | _PendingProfileChoice | _PendingLoopbackLogin,
) -> dict[str, Any]:
    """The ``choose_profile`` poll answer: the profiles offered, token-free."""
    return {
        "status": "choose_profile",
        "profiles": [
            {"arn": p.arn, "name": p.profile_name, "region": _profile_region(p.arn)}
            for p in pending.profiles
        ],
        "selected": pending.selected,
    }


def _profile_region(arn: str) -> str:
    try:
        return control_plane.profile_region(arn)
    except control_plane.ControlPlaneError:
        return ""


def _idc_lookup_context(pending: _PendingOidcLogin) -> str:
    """The start URL, region and control planes behind one IdC profile lookup, for logs.

    All three are configuration, not credentials; the token never appears here.
    """
    hosts = ", ".join(control_plane.control_plane_urls(pending.region))
    return (
        f"start URL {pending.start_url or '(none)'}, region {pending.region}, "
        f"control planes asked: {hosts}"
    )


# How long the loopback listener waits for the portal to redirect back. Long enough
# for a full Google/GitHub sign-in with 2FA; short enough that a browser that can
# never reach this machine's loopback (tunnel, tailnet, phone) degrades to the
# device flow within one sitting instead of holding an allowlisted port all day.
LOOPBACK_TIMEOUT_SECS = 300.0


@dataclass
class _PendingLoopbackLogin:
    """A loopback (PKCE) social login whose listener task is running in-process.

    ``task`` owns the bound callback port until it resolves: it serves the redirect
    and exchanges the code. Polling only inspects the task; cancelling it is what
    releases the port early. After a sign-in the listener alone stays, answering a
    later tab until the attempt's deadline or the next sign-in.
    """

    task: asyncio.Task[KasToken]
    # The social provider the user clicked, or None for the organization
    # (external IdP) sign-in, which has no device-flow fallback.
    provider: SocialProvider | None
    expires_at: datetime
    # The organization sign-in's listing, filled by its task when it lists several
    # profiles (the token then carries none). The poll that finds the task done
    # holds its token here, as ``_PendingOidcLogin`` does, until a pick or
    # ``choice_deadline``.
    listed: _ProfileListed | None = None
    held_token: KasToken | None = field(default=None, repr=False)
    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    selected: str = ""
    choice_deadline: datetime | None = None
    signin_gen: str = ""


@dataclass
class _ProfileListed:
    """What an organization sign-in's task read when it listed several profiles."""

    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    # The store's sign-in generation read at approval, before the lookup.
    signin_gen: str = ""
    # The pick's deadline, counted from approval as an IdC wait is.
    choice_deadline: datetime | None = None
    # The listing answered and held no profile: nothing is stored.
    no_profile: bool = False


def _parse_provider(provider_str: str) -> SocialProvider:
    """Map a caller-supplied provider name to the wire enum (case-insensitive)."""
    normalized = (provider_str or "").strip().lower()
    for member in SocialProvider:
        if member.value.lower() == normalized or member.name.lower() == normalized:
            return member
    raise ValueError(f"unknown social provider: {provider_str!r}")


def _validate_replaces(replaces: str) -> str:
    """Normalise the optional identity slot a re-authentication replaces.

    Empty means "no replacement"; anything else must be one of the store's
    identity kinds. The store's own guard (``TokenStore._entry``) is what would
    refuse a bad slot at delete time, but that is after the NEW credential has
    landed -- too late to tell the caller their request was malformed -- so the
    same check runs here, at begin, where it is a plain 400.
    """
    cleaned = (replaces or "").strip()
    if not cleaned:
        return ""
    if cleaned not in KNOWN_IDENTITIES:
        raise UnknownIdentityError(f"unknown identity kind: {cleaned!r}")
    return cleaned


_PendingKind = _PendingLogin | _PendingOidcLogin | _PendingLoopbackLogin | _PendingProfileChoice


def _social_from_login_option(login_option: str) -> SocialProvider | None:
    """Map the portal callback's ``login_option`` (``google``/``github``) to the enum.

    ``None`` for an empty or unrecognised value, so the caller can fall back to the
    provider the user clicked rather than fail an otherwise-valid callback.
    """
    try:
        return _parse_provider(login_option)
    except ValueError:
        return None


def _choice_deadline(token: KasToken) -> datetime:
    """When a wait for a profile pick of *token*, approved now, ends."""
    return min(datetime.now(timezone.utc) + PROFILE_CHOICE_WAIT, token.expires_at)


def _expires_at(entry: _PendingKind) -> datetime:
    if isinstance(entry, _PendingLoopbackLogin):
        listed = entry.listed.choice_deadline if entry.listed else None
        return entry.choice_deadline or listed or entry.expires_at
    if isinstance(entry, _PendingProfileChoice):
        return entry.choice_deadline
    if isinstance(entry, _PendingOidcLogin) and entry.choice_deadline is not None:
        return entry.choice_deadline
    return entry.auth.expires_at


def _poll_in_flight(entry: _PendingKind) -> bool:
    """Whether a poll of this SSO-OIDC login is running (``_PendingOidcLogin.polling``).

    Such a login is neither polled again nor dropped as expired: the poll owns it
    until it answers.
    """
    return isinstance(entry, _PendingOidcLogin) and entry.polling


def _release(entry: _PendingKind) -> None:
    """Drop an entry's live resources; only a loopback login holds any (its port)."""
    if isinstance(entry, _PendingLoopbackLogin) and not entry.task.done():
        entry.task.cancel()


async def _release_and_wait(entries: list[_PendingKind]) -> None:
    """Release each entry, then wait until its listener task has unwound.

    Cancelling only asks the listener to stop; its socket closes when the task
    runs its cleanup. Waiting here means the port is free once the caller returns.
    """
    for entry in entries:
        _release(entry)
    tasks = [entry.task for entry in entries if isinstance(entry, _PendingLoopbackLogin)]
    if tasks:
        await asyncio.wait(tasks)


class KasLoginService:
    """Login orchestration for the KAS-mode auth subsystem.

    Handlers stay stateless; all mutable login state (the pending-authorization
    table and the shared HTTP session) lives here, guarded by one asyncio.Lock so
    concurrent dashboard tabs cannot corrupt the table.
    """

    def __init__(
        self,
        store: TokenStore,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._store = store
        self._session = session
        self._pending: dict[str, _PendingKind] = {}
        # login_id -> the identity slot a re-authentication replaces once its own
        # credential lands (see _persist_and_finish). Kept beside, not inside, the
        # pending entries: it is a property of the request, not of the flow.
        self._replaces: dict[str, str] = {}
        # login_id -> the store's sign-out generation when that login began. Checked
        # again before the credential is persisted: a different value means a
        # sign-out landed meanwhile in SOME process on this host (this gateway or a
        # `kirocrew kas logout` in a shell), and the credential must not re-fill
        # the vault that sign-out emptied. The epoch below is the same guard for
        # this process alone, read without a file.
        self._signout_gen: dict[str, str] = {}
        # Bumped by every sign-out. A begin reads it before its first await and
        # hands it to _register_pending, which refuses to register a login that
        # was started before a sign-out: otherwise a begin already talking to the
        # issuer when the user signed out would register afterwards, and its poll
        # would put a credential back into a vault the user had just emptied.
        self._epoch = 0
        self._lock = asyncio.Lock()
        # Revoke calls of finished sign-outs, held so they are not collected.
        self._revokes: set[asyncio.Task[None]] = set()

    async def _http(self) -> aiohttp.ClientSession:
        # Lazy: constructing the session at gateway boot would bind it to a loop the
        # service may never run on; first use always happens on the serving loop.
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
        return self._session

    async def close(self) -> None:
        # Release every held callback port first: a listener that outlives the
        # service would keep an allowlisted port bound with nobody to poll it.
        async with self._lock:
            entries = list(self._pending.values())
            self._pending.clear()
        await _release_and_wait(entries)
        await portal.close_finished_listeners()
        if self._revokes:
            await asyncio.wait(set(self._revokes))
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def status(self) -> dict[str, Any]:
        """Current auth state + which login transport this install shape should use.

        Beyond ``authenticated`` the answer carries what the dashboard's sign-in card
        needs to say WHICH state the stored identity is in, all of it token-free:
        ``expires_at`` (ISO-8601 UTC) and ``expired`` (inside the engine's refresh
        margin), ``has_refresh_token``, ``refresh_rejected`` (the issuer refused the
        last refresh -- recorded by the refresher, cleared by any new credential),
        and ``usable``, which is :meth:`KasToken.is_usable` -- the same predicate the
        spawn-time owner decision and ``kirocrew doctor`` read, so the three cannot
        disagree. A rejected refresh does NOT flip ``usable``: that is a report for
        the user to act on, not a reason to hand the spawn back to kiro-cli's login.

        ``profile`` is ``{"region", "account"}`` of the Kiro profile a company
        sign-in (IAM Identity Center or External IdP) runs in, read from its profile
        ARN, so the card can say where the company configured Kiro. ``None`` for
        every other sign-in: a social or Builder ID profile belongs to Kiro, not
        to the user, so its account says nothing about where they set Kiro up.
        ``can_change_profile`` says whether :meth:`begin_profile_choice` would
        offer this sign-in its profiles (:func:`_profile_changeable`).
        """

        def _read() -> tuple[KasToken | None, datetime | None, Transport, bool]:
            token = self._store.resolve()
            rejected = self._store.refresh_rejected(token.identity) if token else None
            return token, rejected, select_transport(), _profile_changeable(token)

        # File reads happen off-loop: the store is tiny but sits on whatever disk the
        # data home lives on, and status is polled by the dashboard. The transport
        # too: its Session Manager check reads the process ancestry from /proc.
        token, rejected, transport, changeable = await asyncio.to_thread(_read)
        return {
            "authenticated": token is not None,
            "provider": token.provider if token else "",
            "identity": token.identity if token else "",
            "transport": transport.value,
            "expires_at": token.expires_at.astimezone(timezone.utc).isoformat() if token else None,
            "expired": token.is_expired() if token else False,
            "has_refresh_token": bool(token.refresh_token) if token else False,
            "refresh_rejected": rejected is not None,
            "usable": token.is_usable() if token else False,
            "profile": (
                control_plane.profile_location(token.profile_arn)
                if token and token.identity in _COMPANY_IDENTITIES
                else None
            ),
            "can_change_profile": changeable,
        }

    async def begin_device(
        self, provider_str: str, *, start_url: str = "", region: str = "", replaces: str = ""
    ) -> dict[str, Any]:
        """Start a device-code login; returns what the user needs to approve it.

        ``google``/``github`` run the Kiro-proxied social flow; ``builder_id`` and
        ``idc`` run the standard AWS SSO-OIDC device flow (``idc`` additionally
        requires the company's ``start_url`` and takes an optional ``region``).
        ``replaces`` names the identity slot a signed-in user is switching away
        from; it is removed once this login's credential has landed (see
        ``_persist_and_finish``). Raises ValueError for an unrecognized provider or
        an unknown ``replaces`` slot, MissingStartUrlError for an IdC begin without
        a start URL, InvalidStartUrlError for one that cannot be made canonical
        (StartUrlRejectedError, a BuilderIdAuthError, when SSO-OIDC refuses it),
        and DeviceAuthError / BuilderIdAuthError when the auth service
        rejects the authorization request, and SignedOutDuringLoginError when a
        sign-out landed between this call's start and its registration.
        """
        # Before the first await: a sign-out that lands anywhere after this line
        # invalidates this begin (see _register_pending).
        epoch = self._epoch
        signout_gen = await asyncio.to_thread(self._store.signout_generation)
        replaces = _validate_replaces(replaces)
        normalized = (provider_str or "").strip().lower()
        if normalized in ("builder_id", "idc"):
            region = _clean_region(region)
        if normalized == "builder_id":
            return await self._begin_oidc(
                start_url=BUILDER_ID_START_URL,
                region=region or BUILDER_ID_REGION,
                identity="builder_id",
                provider="BuilderId",
                resolve_profile=False,
                replaces=replaces,
                epoch=epoch,
                signout_gen=signout_gen,
            )
        if normalized == "idc":
            cleaned = _canonical_start_url(start_url)
            if not cleaned:
                raise MissingStartUrlError("idc login requires the company start URL")
            portal_region = _portal_region(cleaned)
            if _CHINA_PORTAL_HOST_RE.fullmatch(cleaned) or not kiro_cps_hosts.is_served(
                portal_region
            ):
                raise InvalidStartUrlError(
                    "Kiro isn't available in this start URL's AWS Region.",
                    reason="region_not_served",
                )
            return await self._begin_oidc(
                start_url=cleaned,
                region=region or portal_region or BUILDER_ID_REGION,
                identity="identity_center",
                provider="Enterprise",
                resolve_profile=True,
                replaces=replaces,
                epoch=epoch,
                signout_gen=signout_gen,
            )
        provider = _parse_provider(provider_str)
        session = await self._http()
        auth = await device.initiate_device_authorization(provider, session=session)
        return await self._register_pending(
            _PendingLogin(auth=auth, provider=provider),
            user_code=auth.user_code,
            verification_uri_complete=auth.verification_uri_complete,
            expires_at=auth.expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )

    async def _begin_oidc(
        self,
        *,
        start_url: str,
        region: str,
        identity: str,
        provider: str,
        resolve_profile: bool,
        replaces: str = "",
        epoch: int,
        signout_gen: str = "",
    ) -> dict[str, Any]:
        """Start an SSO-OIDC device authorization for the ``identity`` slot.

        The client registration the slot's stored sign-in carries is reused while
        it is in date (:func:`builder_id.stored_client`), as kiro-cli does. A new
        client is registered otherwise, and also when StartDeviceAuthorization
        answers the stored one with any error but a start-URL refusal, so a
        registration AWS refuses can never stop the user signing in again.
        """
        session = await self._http()
        # Only an explicit scope prefix changes the scopes (kiro-cli's
        # api.oidc.scopePrefix); unset keeps the public ones for every sign-in.
        scopes = oidc_scopes(await _oidc_scope_prefix())
        # Only a start URL with a registered profile changes the call; it always
        # registers its own client, so no stored registration of another form is reused.
        form = (
            await asyncio.to_thread(idc_profile, start_url)
            if identity == "identity_center"
            else None
        )
        client = None
        if form is None:
            stored = await asyncio.to_thread(self._store.load, identity)
            client = builder_id.stored_client(stored, region, scopes)
        auth = None
        if client is not None:
            try:
                auth = await builder_id.start_device_authorization(
                    client, region=region, start_url=start_url, session=session
                )
            except builder_id.StartUrlRejectedError:
                raise
            except builder_id.BuilderIdAuthError as err:
                logger.info("stored SSO-OIDC client refused, registering a new one: %s", err)
        if client is None or auth is None:
            extra = {"form": form} if form is not None else {}
            client = await builder_id.register_client(
                region, session=session, scopes=scopes, **extra
            )
            auth = await builder_id.start_device_authorization(
                client, region=region, start_url=start_url, session=session
            )
        return await self._register_pending(
            _PendingOidcLogin(
                client=client,
                auth=auth,
                region=region,
                identity=identity,
                provider=provider,
                resolve_profile=resolve_profile,
                start_url=start_url,
            ),
            user_code=auth.user_code,
            verification_uri_complete=auth.verification_uri_complete,
            expires_at=auth.expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )

    async def _register_pending(
        self,
        pending: _PendingKind,
        *,
        user_code: str,
        verification_uri_complete: str,
        expires_at: datetime,
        replaces: str = "",
        epoch: int,
        signout_gen: str = "",
    ) -> dict[str, Any]:
        # Opaque handle so the deviceCode (the secret half of the flow) never
        # travels back to the browser; the poll endpoint accepts only this id.
        login_id = secrets.token_urlsafe(16)
        async with self._lock:
            if epoch != self._epoch:
                # A sign-out landed while this begin was in flight. Registering
                # now would let its poll re-fill the vault the user just emptied.
                _release(pending)
                raise SignedOutDuringLoginError()
            # Evict pending logins whose device code already expired: an abandoned
            # login (UI cancel / "start over" resets client state without telling
            # the server) is otherwise never polled again, so repeated
            # start-and-abandon would grow this process-lifetime dict without bound.
            now = datetime.now(timezone.utc)
            expired = [
                lid
                for lid, entry in self._pending.items()
                if _expires_at(entry) <= now and not _poll_in_flight(entry)
            ]
            for lid in expired:
                entry = self._drop_records(lid)
                if entry is not None:
                    _release(entry)
            self._pending[login_id] = pending
            self._signout_gen[login_id] = signout_gen
            if replaces:
                self._replaces[login_id] = replaces
        return {
            "login_id": login_id,
            "user_code": user_code,
            "verification_uri_complete": verification_uri_complete,
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
        }

    async def poll_device(self, login_id: str, profile_arn: str | None = None) -> dict[str, Any]:
        """One non-blocking poll of a pending login.

        The caller loops, not us: {status: pending|authorized|expired|error},
        plus provider on authorized. Raises UnknownLoginError for a stale/foreign id.
        A company sign-in that lists several profiles answers ``choose_profile``
        and waits; a poll naming one of them as *profile_arn* stores it, and one
        naming any other raises UnknownProfileError. *profile_arn* is ignored for
        a login that is not waiting for a pick. A profile choice of the stored
        sign-in (:meth:`begin_profile_choice`) waits the same way, with no device
        code to poll.
        """
        async with self._lock:
            pending = self._pending.get(login_id)
        if pending is None:
            raise UnknownLoginError(login_id)

        if isinstance(pending, _PendingLoopbackLogin):
            held_loopback = pending.held_token
            if held_loopback is None:
                return await self._poll_loopback(login_id, pending)
            if datetime.now(timezone.utc) >= _expires_at(pending):
                await self._forget(login_id)
                return {"status": "expired"}
            return await self._pick_profile(login_id, pending, held_loopback, profile_arn)

        if _poll_in_flight(pending):
            # Ahead of the expiry check: the poll in flight may have redeemed the
            # code just before it expired, and its token is still good.
            return {"status": "pending"}

        if datetime.now(timezone.utc) >= _expires_at(pending):
            await self._forget(login_id)
            return {"status": "expired"}

        if isinstance(pending, _PendingProfileChoice):
            return await self._pick_profile(login_id, pending, pending.held_token, profile_arn)

        if isinstance(pending, _PendingOidcLogin):
            held = pending.held_token
            if held is not None:
                # The device code is already redeemed: never poll it again.
                return await self._pick_profile(login_id, pending, held, profile_arn)
            pending.polling = True
            try:
                return await self._poll_oidc(login_id, pending)
            finally:
                pending.polling = False

        session = await self._http()
        url = f"{social_service_url()}/oauth/device/poll"
        payload = {"deviceCode": pending.auth.device_code, "clientId": USER_AGENT}
        answered = False
        try:
            async with session.post(
                url, json=payload, headers=_HEADERS, proxy=resolve_proxy(url)
            ) as resp:
                # The issuer answered, so whatever went wrong on earlier polls of this
                # login was transient: the budget starts over.
                answered = True
                await self._clear_transport_failures(login_id)
                if resp.status != 200:
                    # Transient service hiccup: the flow's own expiry bounds retries,
                    # so report pending rather than killing an approvable login. The
                    # body is only log material, and a mislabelled charset makes
                    # decoding it raise, so its failure must not decide the poll.
                    try:
                        body = await resp.text()
                    except (aiohttp.ClientError, ValueError, asyncio.TimeoutError):
                        body = "<body could not be read>"
                    logger.warning("device poll HTTP %s: %s", resp.status, body)
                    return {"status": "pending"}
                try:
                    data = await resp.json()
                except (aiohttp.ClientError, ValueError):
                    # Malformed 200 body: treat as a transient hiccup, not a crash;
                    # the flow's expiry still bounds the caller's retries.
                    logger.warning("device poll returned undecodable body", exc_info=True)
                    return {"status": "pending"}
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            if answered:
                # The issuer answered and only reading its body failed, so this is the
                # same class as a 5xx or an undecodable body: pending, and no failure
                # counted. Charging the budget here would shorten the next outage's
                # tolerance for a poll that proved the service is up.
                logger.warning("device poll answer could not be read: %s", err)
                return {"status": "pending"}
            if not await self._absorb_transport_failure(login_id, err):
                raise
            return {"status": "pending"}
        if not isinstance(data, dict):
            logger.warning("device poll returned non-object body: %r", type(data).__name__)
            return {"status": "pending"}

        status = data.get("status", "")
        if status == "authorization_pending":
            return {"status": "pending"}
        if status == "expired_token":
            await self._forget(login_id)
            return {"status": "expired"}
        if status == "authorized":
            try:
                token = device._token_from_poll(data, pending.provider)
            except device.DeviceAuthError as err:
                # Approved but unusable (e.g. no profile ARN) — surface as error,
                # and drop the entry so the dashboard restarts cleanly.
                logger.warning("authorized device poll rejected: %s", err)
                await self._forget(login_id)
                return {"status": "error"}
            return await self._persist_and_finish(login_id, token)
        # invalid_token and anything unrecognized: unrecoverable for this login_id.
        logger.warning("device poll returned status %r", status)
        await self._forget(login_id)
        return {"status": "error"}

    async def _absorb_transport_failure(self, login_id: str, err: BaseException) -> bool:
        """Count one poll that never reached the issuer; True to answer ``pending``.

        A dropped keep-alive connection, a DNS blip or a few seconds offline says
        nothing about the login: the user is still approving it in their browser and
        the device authorization is still valid at the issuer. The dashboard treats a
        502 as terminal and offers only "start over", so surfacing one dropped packet
        would destroy a live login. Absorb up to MAX_POLL_TRANSPORT_FAILURES in a row;
        past that the outage is real and the caller re-raises for its coded 502.

        False also for a login that is not registered -- there is nothing left to
        protect, so the error is the honest answer.
        """
        async with self._lock:
            pending = self._pending.get(login_id)
            if not isinstance(pending, (_PendingLogin, _PendingOidcLogin)):
                return False
            pending.transport_failures += 1
            absorbed = pending.transport_failures <= MAX_POLL_TRANSPORT_FAILURES
            failures = pending.transport_failures
        if absorbed:
            logger.warning(
                "device poll did not reach the auth service (%d/%d): %s",
                failures,
                MAX_POLL_TRANSPORT_FAILURES,
                err,
            )
        else:
            logger.warning("device poll unreachable %d times in a row: %s", failures, err)
        return absorbed

    async def _clear_transport_failures(self, login_id: str) -> None:
        """Forget earlier failures: this poll reached the issuer and got an answer."""
        async with self._lock:
            pending = self._pending.get(login_id)
            if isinstance(pending, (_PendingLogin, _PendingOidcLogin)):
                pending.transport_failures = 0

    async def _poll_oidc(self, login_id: str, pending: _PendingOidcLogin) -> dict[str, Any]:
        """One non-blocking poll of an SSO-OIDC (Builder ID / IdC) pending login."""
        session = await self._http()
        try:
            token = await builder_id.poll_token_once(
                pending.client,
                pending.auth,
                region=pending.region,
                identity=pending.identity,
                provider=pending.provider,
                session=session,
            )
        except builder_id.BuilderIdAuthError as err:
            # expired_token and terminal rejections: unrecoverable for this login_id.
            logger.warning("oidc device poll failed: %s", err)
            await self._forget(login_id)
            expired = "expired" in str(err)
            return {"status": "expired" if expired else "error"}
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            if not await self._absorb_transport_failure(login_id, err):
                raise
            return {"status": "pending"}
        await self._clear_transport_failures(login_id)
        if token is None:
            return {"status": "pending"}
        # Read at approval, before the profile lookup, for a wait for a pick.
        signin_gen = (
            await asyncio.to_thread(self._store.signin_generation)
            if pending.resolve_profile
            else ""
        )
        if pending.start_url:
            token.extra[START_URL_EXTRA_KEY] = pending.start_url
        pinned = (
            await asyncio.to_thread(idc_profile, pending.start_url)
            if pending.resolve_profile
            else None
        )
        if pinned is not None and pinned.profile_arn:
            # The start URL's registered profile ARN: no control plane is asked.
            token.profile_arn = pinned.profile_arn
        elif pending.resolve_profile:
            # An IdC token is unusable without a profile ARN (the store itself drops
            # it), so resolution failures must end the login loudly, not save junk.
            # This leg deliberately gets no transport budget: the device code is
            # already redeemed, so a later poll cannot re-obtain the token, and
            # answering "pending" would only loop the dashboard until expiry.
            # The code tells the two apart, so the card can say "no Kiro profile"
            # only when the lookup answered and the list was empty. A lookup that
            # failed after a page was refused as rate-limited has its own code, so
            # the card can name Kiro's request limit; no page is asked again.
            try:
                listing = await control_plane.list_available_profiles(
                    token.access_token,
                    region=pending.region,
                    session=session,
                    viewer_cps_url=await _relay_viewer_cps_url(),
                )
            except control_plane.ControlPlaneError as err:
                logger.warning(
                    "could not resolve IdC profile ARN (%s): %s", _idc_lookup_context(pending), err
                )
                await self._forget(login_id)
                throttled = isinstance(err, control_plane.ControlPlaneThrottled)
                answer: dict[str, Any] = {
                    "status": "error",
                    "code": "profile_lookup_throttled" if throttled else "profile_lookup_failed",
                }
                if err.status is not None:
                    # What Kiro answered, for the card and the CLI to show: the HTTP
                    # status and the error type, a bare name. Never the body.
                    answer["refusal"] = {"status": err.status}
                    if err.kind:
                        answer["refusal"]["type"] = err.kind
                return answer
            profiles = listing.profiles
            if not profiles:
                # Everything needed to tell a wrong host or region from a real
                # provisioning gap. None of it is a credential.
                logger.warning(
                    "IdC login has no available Kiro profiles "
                    "(IdC region %s, control plane %s, %d page(s) read, start URL %s)",
                    pending.region,
                    listing.url,
                    listing.pages,
                    pending.start_url,
                )
                await self._forget(login_id)
                return {"status": "error", "code": "no_kiro_profile"}
            if len(profiles) > 1:
                return await self._wait_for_pick(login_id, pending, token, profiles, signin_gen)
            token.profile_arn = profiles[0].arn
        return await self._persist_and_finish(login_id, token)

    async def _wait_for_pick(
        self,
        login_id: str,
        pending: _PendingOidcLogin | _PendingLoopbackLogin,
        token: KasToken,
        profiles: list[control_plane.KiroProfile],
        signin_gen: str,
        deadline: datetime | None = None,
    ) -> dict[str, Any]:
        """Hold an approved token that lists several profiles until the user picks one.

        ``selected`` is the profile this sign-in slot is signed in with now when it
        is offered, else the first. Nothing is stored here.
        """
        current = await asyncio.to_thread(self._stored_profile_arn, token.identity)
        arns = [profile.arn for profile in profiles]
        deadline = deadline or _choice_deadline(token)
        if datetime.now(timezone.utc) >= deadline:
            # A first poll after the wait already ran out: nothing is offered.
            await self._forget(login_id)
            return {"status": "expired"}
        async with self._lock:
            # A cancel or sign-out during the listing wins: nothing is held.
            if self._pending.get(login_id) is not pending:
                raise UnknownLoginError(login_id)
            pending.held_token = token
            pending.profiles = profiles
            pending.selected = current if current in arns else arns[0]
            pending.choice_deadline = deadline
            pending.signin_gen = signin_gen
        logger.info(
            "%s login lists %d Kiro profiles; asking which to use", token.identity, len(profiles)
        )
        return _choice_answer(pending)

    def _stored_profile_arn(self, identity: str) -> str:
        """The profile ARN *identity*'s stored sign-in carries; ``""`` when none or unreadable."""
        try:
            stored = self._store.load(identity)
        except TokenStoreError:
            return ""
        return (stored.profile_arn if stored else None) or ""

    async def _pick_profile(
        self,
        login_id: str,
        pending: _PendingOidcLogin | _PendingProfileChoice | _PendingLoopbackLogin,
        held: KasToken,
        profile_arn: str | None,
    ) -> dict[str, Any]:
        """Answer a poll of a login waiting for a profile pick; store the pick if named."""
        if not profile_arn:
            return _choice_answer(pending)
        if all(profile.arn != profile_arn for profile in pending.profiles):
            raise UnknownProfileError(profile_arn)
        return await self._persist_and_finish(
            login_id, replace(held, profile_arn=profile_arn), signin_gen=pending.signin_gen
        )

    def is_profile_change(self, login_id: str) -> bool:
        """Whether *login_id* is a waiting profile change of the stored sign-in."""
        return isinstance(self._pending.get(login_id), _PendingProfileChoice)

    async def begin_profile_choice(self) -> dict[str, Any]:
        """Offer the stored company sign-in its Kiro profiles again, with no new approval.

        Lists the profiles with the stored sign-in's own token, refreshed if due,
        and registers a login that waits for a pick as a sign-in that listed
        several does. One listed profile is offered too, as a list of one. The answer is that ``choose_profile`` answer plus its
        ``login_id`` and ``current``, the profile in use. :meth:`poll_device`
        naming one of the profiles stores it through ``_persist_and_finish``, and
        ``cancel`` drops it. Nothing is stored here, and no device code exists to
        poll.

        Raises ProfileChoiceUnavailable when the sign-in's profile cannot be changed
        (:func:`_profile_changeable`), it cannot be renewed, the lookup is refused
        or it lists no profile; SignedOutDuringLoginError when a
        sign-out landed meanwhile; and a transport error as a begin does.
        """
        epoch = self._epoch  # before the first await; see _register_pending
        stored, signout_gen, signin_gen = await asyncio.to_thread(self._stored_sign_in)
        if stored is None or not await asyncio.to_thread(_profile_changeable, stored):
            raise ProfileChoiceUnavailable(
                "profile_not_changeable", "This sign-in's Kiro profile cannot be changed here."
            )
        session = await self._http()
        try:
            token = await ensure_fresh(self._store, stored, session=session)
        except (RefreshRejected, RefreshBlocked, IdentitySignedOut):
            raise ProfileChoiceUnavailable(
                "sign_in_expired", "This sign-in has expired. Sign in again."
            ) from None
        except RefreshError as err:
            # The type only: the message quotes the issuer's answer.
            logger.warning("could not renew the stored sign-in (%s)", type(err).__name__)
            raise ProfileChoiceUnavailable(
                "profile_lookup_failed", "Could not look up your Kiro profiles. Try again."
            ) from None
        try:
            listing = await control_plane.list_available_profiles(
                token.access_token,
                region=token.region or BUILDER_ID_REGION,
                session=session,
                viewer_cps_url=await _relay_viewer_cps_url(),
                token_type="EXTERNAL_IDP" if token.identity == "external_idp" else "",
            )
        except control_plane.ControlPlaneError as err:
            logger.warning("could not list the stored sign-in's Kiro profiles: %s", err)
            raise ProfileChoiceUnavailable(
                "profile_lookup_failed", "Could not look up your Kiro profiles. Try again."
            ) from None
        profiles = listing.profiles
        if len(profiles) < 2 and listing.incomplete:
            # A control plane failed, so another profile may only be unlisted.
            raise ProfileChoiceUnavailable(
                "profile_lookup_failed", "Could not look up your Kiro profiles. Try again."
            )
        if not profiles:
            raise ProfileChoiceUnavailable("no_kiro_profile", _NO_PROFILE_TEXT)
        arns = [profile.arn for profile in profiles]
        current = token.profile_arn or ""
        pending = _PendingProfileChoice(
            held_token=token,
            profiles=profiles,
            selected=current if current in arns else arns[0],
            choice_deadline=datetime.now(timezone.utc) + PROFILE_CHOICE_WAIT,
            signin_gen=signin_gen,
        )
        begun = await self._register_pending(
            pending,
            user_code="",
            verification_uri_complete="",
            expires_at=pending.choice_deadline,
            epoch=epoch,
            signout_gen=signout_gen,
        )
        return {
            **_choice_answer(pending),
            "login_id": begun["login_id"],
            # The profile in use, "" when it is not one of those listed: ``selected``
            # is then only the first, which can still be picked.
            "current": current if current in arns else "",
        }

    def _stored_sign_in(self) -> tuple[KasToken | None, str, str]:
        """The resolved stored token with the sign-out and sign-in generations it was read under.

        Read under the sign-out lock a sign-in holds from its marker bump to its
        save, so the token and the markers describe one sign-in. Blocking.
        """
        read: list[tuple[KasToken | None, str, str]] = []

        def _read() -> None:
            read.append(
                (
                    self._store.resolve(),
                    self._store.signout_generation(),
                    self._store.signin_generation(),
                )
            )

        self._store.with_signout_lock(_read)
        return read[0]

    async def _persist_and_finish(
        self, login_id: str, token: KasToken, *, signin_gen: str | None = None
    ) -> dict[str, Any]:
        """Save an approved token; the shared terminal step of every poll flavor.

        Runs under the pending lock, save included, and only while the login is
        still registered. ``cancel`` takes the same lock, so it either runs first
        (the entry is gone and nothing is ever written — the poll answers
        ``UnknownLoginError``) or after the write has landed. A cancel can never
        return while a credential the user abandoned is still on its way to disk,
        and two polls of one approved login persist once. The write is one small
        file, so other logins wait milliseconds.
        """
        async with self._lock:
            pending = self._pending.get(login_id)
            if pending is None:
                raise UnknownLoginError(login_id)
            # A sign-out in ANOTHER process (`kirocrew kas logout`, or a second
            # gateway on this data home) cannot bump this process's epoch, so the
            # store's own sign-out generation is compared before the write -- and
            # the compare and the write run under the store-wide sign-out flock,
            # the same one every sign-out holds across its deletes and its bump,
            # so a sign-out cannot land between the two. A login begun before that
            # sign-out does not re-fill the vault it emptied. Terminal for this
            # login, as an in-process sign-out is; the poll handler answers it as
            # the same 409 a begin does, so the card ends the sign-in rather than
            # retrying it on another transport.
            result = await self._save_token(
                token,
                begun_gen=self._signout_gen.get(login_id, ""),
                replaces=self._replaces.get(login_id, ""),
                signin_gen=signin_gen,
                profile_only=isinstance(pending, _PendingProfileChoice),
            )
            if result.get("code") == "signed_out_during_login":
                entry = self._drop_records(login_id)
                if entry is not None:
                    _release(entry)
                logger.info(
                    "login %s not persisted: a sign-out landed while it was pending", login_id
                )
                return result
            self._drop_records(login_id)
        return result

    async def _save_token(
        self,
        token: KasToken,
        *,
        begun_gen: str | None = None,
        replaces: str = "",
        signin_gen: str | None = None,
        profile_only: bool = False,
    ) -> dict[str, Any]:
        """Write an approved token to the store and shape the poll's terminal answer.

        Takes no asyncio lock, so ``_persist_and_finish`` can run it while holding
        ``self._lock`` to keep the login cancellable until the write lands. With
        *begun_gen* (the sign-out generation the login began under) the write runs
        under the store's sign-out flock and is skipped -- answering
        ``signed_out_during_login`` -- when the generation has moved: that is the
        cross-process half of the sign-out guard (``TokenStore.signout_generation``).
        *signin_gen* (the sign-in generation a held approval was read under) is
        compared the same way, answering ``signed_in_during_login``.

        *replaces* names an explicit account switch. The store resolves by fixed
        slot priority (external_idp > builder_id > identity_center > social), not
        by recency, so ANY other stored slot that outranks the new one -- the one
        the user named, or one they had forgotten about -- would leave the agents
        on a different account while the card claimed the switch happened. A
        switch therefore means "this is the one account": every other slot is
        removed, only after the new credential is on disk (so a failed sign-in
        never leaves the vault empty) and INSIDE the same flock as the save, so a
        second login finishing in another process (the shell verb beside the
        dashboard) cannot interleave its own save and deletes with these and
        leave the vault holding neither credential. The delete is unconditional
        (a no-op on an empty slot): ``load`` only decides what to REPORT as
        replaced, never whether to delete, because a slot whose read failed
        transiently is exactly the one that would otherwise survive and resolve
        later. A removal that fails is reported, not hidden: the re-read status
        will still show the account that won, and Sign out clears it by hand.
        Without *replaces*, only an outranking slot that does not count as signed
        in (:func:`kiro_crew.auth.whoami.is_signed_in`), or is expired with a
        ``refresh_blocker``, is removed, the same way, so a dead slot cannot shadow
        the new sign-in for any caller; an outranking slot that stays is reported.

        *profile_only* (a profile choice of the stored sign-in,
        :meth:`begin_profile_choice`) makes this a change to that sign-in, not a new
        credential: only *token*'s profile ARN is written, onto whatever token the
        slot holds now, so a refresh that landed during the choice is kept. A moved
        *signin_gen* then answers ``sign_in_changed``: another sign-in, or another
        profile choice, landed first, and the profiles offered were not listed for it.
        """

        def _locked_save() -> tuple[str, list[str], bool]:
            refused = ""
            removed: list[str] = []
            failed = False

            def _drop_dead_shadows() -> None:
                # A sign-in that names no slot to replace (the dashboard
                # card at the "sign in" banner) still lands under any slot that
                # outranks it, so a lapsed or refresh-refused entry there would
                # keep the user signed out. Such a slot is removed; a slot that
                # still counts as signed in, or whose state cannot be read, stays.
                # Judged under the slot's refresh lock (``delete_if``), so a refresh
                # in another process cannot renew it between the check and the delete.
                nonlocal failed

                shadowing = False

                def _dead(held: KasToken) -> bool:
                    nonlocal shadowing
                    # Dead is what every reader already calls signed out
                    # (``is_signed_in``), plus an expired token that cannot even
                    # attempt a refresh (``refresh_blocker``), which those readers
                    # still count as usable. Any slot kept here outranks the new
                    # sign-in, so the poll says the previous one may still win.
                    # A lapsed client registration is already signed out
                    # (``KasToken.is_usable``).
                    unrenewable = bool(held.refresh_blocker())
                    if not is_signed_in(self._store, held) or (held.is_expired() and unrenewable):
                        return True
                    shadowing = True
                    return False

                for other in KNOWN_IDENTITIES:
                    if other == token.identity:
                        break  # only slots that outrank the new one shadow it
                    try:
                        shadowing = False
                        if self._store.delete_if(other, _dead):
                            removed.append(other)
                        elif shadowing:
                            failed = True
                    except TokenStoreError as err:
                        logger.warning("could not remove lapsed KAS identity %s: %s", other, err)
                        failed = True
                    except (OSError, ValueError) as err:
                        # An unreadable refused-refresh marker: keep the slot, and say
                        # the new sign-in may still be shadowed.
                        logger.warning(
                            "kept KAS identity %s, its state is unreadable: %s", other, err
                        )
                        failed = True

            def _compare_save_replace() -> None:
                nonlocal refused, failed
                if begun_gen is not None and self._store.signout_generation() != begun_gen:
                    refused = "signed_out_during_login"
                    return
                if signin_gen is not None and self._store.signin_generation() != signin_gen:
                    refused = "sign_in_changed" if profile_only else "signed_in_during_login"
                    return
                if profile_only:
                    # The marker moves first, as below: the fingerprint must read
                    # the new profile as an account change.
                    self._store.bump_signin_generation()
                    if not self._store.set_profile_arn(token.identity, token.profile_arn or ""):
                        refused = "signed_out_during_login"
                    return
                # A new sign-in is an account change to the fingerprint even when
                # every claim matches (two same-kind accounts, one profileArn), so
                # the marker moves FIRST: a marker that cannot be written raises
                # before the credential is saved, and the login reports
                # token_store_failed rather than signing in a new account the
                # fingerprint cannot see. A save that then fails leaves only a
                # moved marker, which reads as an account change -- the safe side.
                self._store.bump_signin_generation()
                self._store.save(token)
                if not replaces:
                    _drop_dead_shadows()
                    return
                for other in KNOWN_IDENTITIES:
                    if other == token.identity:
                        continue
                    try:
                        held = self._store.load(other) is not None
                        self._store.delete(other)
                        if held:
                            removed.append(other)
                    except TokenStoreError as err:
                        logger.warning("could not remove replaced KAS identity %s: %s", other, err)
                        failed = True

            self._store.with_signout_lock(_compare_save_replace)
            return refused, removed, failed

        try:
            refused, removed, failed = await asyncio.to_thread(_locked_save)
            if refused:
                return {"status": "error", "code": refused}
        except TokenStoreError as err:
            # Disk full / read-only store: the login was approved but we cannot
            # persist it. Report error (not authorized); the caller drops the
            # pending entry so a retry starts a fresh flow rather than looping.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the OSError only, never the token value
            logger.warning("could not persist approved KAS token: %s", err)
            # The one poll error a dashboard must NOT retry on another transport:
            # the store itself is unwritable, so every flavor would fail the same way.
            return {"status": "error", "code": "token_store_failed"}
        result: dict[str, Any] = {"status": "authorized", "provider": token.provider}
        if removed:
            result["replaced"] = removed
        if failed:
            result["code"] = "previous_identity_not_removed"
        return result

    async def begin_loopback(
        self,
        provider_str: str,
        *,
        replaces: str = "",
        external_idp_domain: str = "",
        external_idp_start_url: str = "",
        region: str = "",
    ) -> dict[str, Any]:
        """Start a loopback (PKCE) login through Kiro's portal; returns the URL to open.

        Google/GitHub run the portal's social sign-in; ``external_idp`` runs the
        organization sign-in (the portal looks up the org's own OIDC IdP, from the
        optional work e-mail domain or Kiro start URL, and the code exchange happens
        at that IdP; see :meth:`_run_external_idp_loopback`). Builder ID / IdC stay
        on the device flow (as in kiro-cli). The organization sign-in has no device
        flow at all, so a non-loopback install cannot run it. ``region`` (external
        IdP only) is the control-plane region the profile is resolved in.

        Binding one of the Cognito-allowlisted ports happens HERE, synchronously, so
        an all-ports-busy host fails the begin with a coded error the dashboard can
        turn into an immediate device-flow fallback — rather than a listener that
        never answers.

        Raises ValueError for any other provider, InvalidExternalIdpInputError or
        InvalidRegionError for a malformed organization hint, LoopbackUnavailableError
        when the transport is not loopback for this install shape or no callback port
        can be bound, and SignedOutDuringLoginError when a sign-out landed between
        this call's start and its registration.
        """
        epoch = self._epoch  # before the first await; see _register_pending
        signout_gen = await asyncio.to_thread(self._store.signout_generation)
        replaces = _validate_replaces(replaces)
        if (provider_str or "").strip().lower() == EXTERNAL_IDP_PROVIDER:
            return await self._begin_external_idp_loopback(
                replaces=replaces,
                domain=_clean_external_idp_domain(external_idp_domain),
                start_url=_clean_external_idp_start_url(external_idp_start_url),
                region=region,
                epoch=epoch,
                signout_gen=signout_gen,
            )
        provider = _parse_provider(provider_str)
        if await asyncio.to_thread(select_transport) is not Transport.LOOPBACK:
            raise LoopbackUnavailableError("loopback transport not available on this install")
        # A signed-in listener still answering late tabs is retired like an older
        # sign-in, so this one can take its port (a container maps only a few).
        await portal.close_finished_listeners()
        try:
            # bind() is a syscall on the serving loop; tiny for loopback, but the
            # gateway's no-blocking-call rule holds regardless of expected cost.
            sock, port = await asyncio.to_thread(portal.bind_allowed_port)
        except portal.PortalAuthError as err:
            raise LoopbackUnavailableError(str(err)) from err
        verifier = portal.generate_code_verifier()
        state = portal.generate_state()
        auth_url = portal.build_auth_url(
            port,
            state,
            portal.generate_code_challenge(verifier),
            # This sign-in is built for Google and GitHub; offer the one clicked.
            signin_methods=provider.value.lower(),
        )
        task = asyncio.create_task(
            self._run_loopback(sock, port, provider, state, verifier),
            name=f"kas-loopback-{port}",
        )

        def _close_socket(done: asyncio.Task[KasToken]) -> None:
            # Also after a cancel before the first step; a second close is a no-op.
            # A signed-in listener keeps it until that listener closes.
            if done.cancelled() or done.exception() is not None:
                sock.close()

        task.add_done_callback(_close_socket)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=LOOPBACK_TIMEOUT_SECS)
        result = await self._register_pending(
            _PendingLoopbackLogin(task=task, provider=provider, expires_at=expires_at),
            user_code="",
            verification_uri_complete=auth_url,
            expires_at=expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )
        # The dashboard opens this URL itself: the browser is the user's, not ours.
        result["auth_url"] = auth_url
        result["port"] = port
        return result

    async def _begin_external_idp_loopback(
        self,
        *,
        replaces: str,
        domain: str,
        start_url: str,
        region: str,
        epoch: int,
        signout_gen: str,
    ) -> dict[str, Any]:
        """The organization branch of :meth:`begin_loopback` (arguments already clean)."""
        cleaned_region = _clean_region(region)
        if await asyncio.to_thread(select_transport) is not Transport.LOOPBACK:
            raise LoopbackUnavailableError("loopback transport not available on this install")
        await portal.close_finished_listeners()
        try:
            sock, port = await asyncio.to_thread(portal.bind_allowed_port)
        except portal.PortalAuthError as err:
            raise LoopbackUnavailableError(str(err)) from err
        hints = {
            "external_idp_domain": domain,
            "external_idp_start_url": start_url,
            "external_idp_region": cleaned_region,
        }
        portal_verifier = portal.generate_code_verifier()
        state = portal.generate_state()
        auth_url = portal.build_auth_url(
            port,
            state,
            portal.generate_code_challenge(portal_verifier),
            signin_methods=EXTERNAL_IDP_PROVIDER,
            external_idp=hints,
            # The device ID opt-in is for Google and GitHub; this leg never returns one.
            ask_device_id=False,
        )
        listed = _ProfileListed()
        task = asyncio.create_task(
            self._run_external_idp_loopback(
                sock, port, state, region=cleaned_region, listed=listed
            ),
            name=f"kas-loopback-external-idp-{port}",
        )

        def _close_socket(done: asyncio.Task[KasToken]) -> None:
            # As in begin_loopback: a signed-in listener keeps it until it closes.
            if done.cancelled() or done.exception() is not None:
                sock.close()

        task.add_done_callback(_close_socket)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=LOOPBACK_TIMEOUT_SECS)
        result = await self._register_pending(
            _PendingLoopbackLogin(task=task, provider=None, expires_at=expires_at, listed=listed),
            user_code="",
            verification_uri_complete=auth_url,
            expires_at=expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )
        result["auth_url"] = auth_url
        result["port"] = port
        return result

    async def _run_external_idp_loopback(
        self, sock: Any, port: int, state: str, *, region: str, listed: _ProfileListed
    ) -> KasToken:
        """Serve both legs of the organization sign-in and return its token.

        Leg one is the portal naming the org's IdP client (issuer, client id,
        scopes); the listener answers it with a 302 to the IdP's authorization
        endpoint, read from the issuer's own discovery document, carrying a fresh
        PKCE pair and a fresh state. Leg two is the IdP's redirect with the code,
        which is exchanged at the discovered token endpoint (public client, no
        secret). The profile ARN is then resolved as the IdC path does, with the
        ``EXTERNAL_IDP`` token type. Several profiles fill *listed* and leave the
        token without one, for the poll to ask which. Like :meth:`_run_loopback`
        nothing is persisted here. An empty *region* becomes the one leg one names (its
        partition's default when that one has no control plane), else the default. A typed
        one wins, except over a leg-one Region in the other AWS partition: that ends the
        sign-in before discovery. A typed GovCloud Region also ends it when leg one names
        no Region.
        """
        redirect_uri = f"http://localhost:{port}{portal.IDP_CALLBACK_PATH}"
        verifier = portal.generate_code_verifier()
        resolved: dict[str, external_idp.ExternalIdpMetadata] = {}

        async def _handoff(query: Any) -> tuple[str, str]:
            nonlocal region
            handoff = external_idp.handoff_from_callback(query)
            # No code is exchanged yet, so stopping here leaves no token to misroute.
            # A callback without a Region counts as commercial: a typed GovCloud Region
            # needs the page to confirm it.
            if region and kiro_cps_hosts.is_govcloud(handoff.region) != kiro_cps_hosts.is_govcloud(
                region
            ):
                if not handoff.region:
                    raise external_idp.ExternalIdpAuthError(
                        f"Kiro could not confirm that your organization is in {region}. Check "
                        "the Region and your work e-mail, then try again."
                    )
                raise external_idp.ExternalIdpAuthError(
                    f"Your organization was found in {handoff.region}, but you typed "
                    f"{region}. Leave Region empty, or enter the Region your organization "
                    "uses together with your work e-mail."
                )
            region = region or (
                kiro_cps_hosts.cps_region(handoff.region)
                if handoff.region
                else _EXTERNAL_IDP_DEFAULT_REGION
            )
            meta = await external_idp.discover(handoff, session=await self._http())
            resolved["meta"] = meta
            idp_state = portal.generate_state(32)
            url = external_idp.build_authorization_url(
                meta,
                redirect_uri=redirect_uri,
                state=idp_state,
                code_challenge=portal.generate_code_challenge(verifier),
            )
            return url, idp_state

        async def _finish(callback: dict) -> KasToken:
            session = await self._http()
            token = await external_idp.exchange_code(
                resolved["meta"],
                code=callback["code"],
                code_verifier=verifier,
                redirect_uri=redirect_uri,
                session=session,
            )
            token.region = region
            # Both read at approval, before the lookup, for a wait for a pick.
            listed.choice_deadline = _choice_deadline(token)
            signin_gen = await asyncio.to_thread(self._store.signin_generation)
            listing = await control_plane.list_available_profiles(
                token.access_token,
                region=region,
                session=session,
                viewer_cps_url=await _relay_viewer_cps_url(),
                token_type="EXTERNAL_IDP",
            )
            profiles = listing.profiles
            if not profiles:
                # The token carries no profile, and the poll stores nothing.
                listed.no_profile = True
                return token
            if len(profiles) > 1:
                # The poll asks which one; the token carries none until then.
                listed.profiles = profiles
                listed.signin_gen = signin_gen
                return token
            token.profile_arn = profiles[0].arn
            return token

        # The tab's page waits for the exchange and the profile, as on the social path.
        return await portal.wait_for_callback(
            sock,
            port,
            state,
            _finish,
            timeout_secs=LOOPBACK_TIMEOUT_SECS,
            on_idp_handoff=_handoff,
            # Several profiles: the dashboard still asks which one.
            signed_in_page=lambda token: (
                ""
                if token.profile_arn
                else portal.NO_PROFILE_PAGE if listed.no_profile else portal.CHOOSE_PROFILE_PAGE
            ),
        )

    async def _run_loopback(
        self,
        sock: Any,
        port: int,
        provider: SocialProvider,
        state: str,
        verifier: str,
    ) -> KasToken:
        """Serve the callback and exchange the code.

        The socket is closed by the task's done callback when the task fails (see
        ``begin_loopback``), not here: a task cancelled before its first step never
        runs this body. After a sign-in the listener closes it.

        Returns the token WITHOUT persisting it: the poll persists through
        ``_save_token`` under the pending lock, only while the login is still
        registered, so a cancelled login ("use a code instead", start over) can
        never leave a credential behind that the user did not see land.
        """

        async def _exchange(callback: dict) -> KasToken:
            redirect_uri = portal.rebuild_redirect_uri(
                port, callback["path"], callback["login_option"]
            )
            # The page is asked to offer only the clicked provider, but the sign-in
            # happens there. Trust the callback's login_option so the stored provider
            # matches the account.
            chosen = _social_from_login_option(callback["login_option"]) or provider
            session = await self._http()
            try:
                return await portal.exchange_code(
                    chosen, callback["code"], verifier, redirect_uri, session=session
                )
            except (portal.PortalAuthError, aiohttp.ClientError, asyncio.TimeoutError) as err:
                # The browser came back; the auth service, reached or not, did not finish.
                raise _LoopbackExchangeError(str(err)) from err

        # The tab's page waits for the exchange, so it never says "Login complete"
        # for a sign-in the exchange then fails.
        return await portal.wait_for_callback(
            sock, port, state, _exchange, timeout_secs=LOOPBACK_TIMEOUT_SECS
        )

    async def _poll_loopback(self, login_id: str, pending: _PendingLoopbackLogin) -> dict[str, Any]:
        """Report the listener task's state; terminal outcomes drop the entry.

        A timeout (``loopback_timeout``) or a listener failure lets the dashboard
        degrade to the device flow for the same provider without a detour through
        an error screen. A failure's code names its cause so the code screen can say
        why: ``loopback_wrong_address``, ``loopback_exchange_failed``, else
        ``loopback_failed``.
        """
        if not pending.task.done():
            # An approved organization sign-in still listing its profiles lives by
            # the pick's deadline, not the callback's.
            if datetime.now(timezone.utc) < _expires_at(pending):
                return {"status": "pending"}
            # Deadline passed but the listener has not unwound yet: same outcome as
            # its own timeout, reported now rather than one poll later.
            await self._forget(login_id)
            return {"status": "expired", "code": "loopback_timeout"}
        # Classify the terminal answer under the pending lock so two polls of one
        # finished task agree on who owns it; the success path then hands off to
        # ``_persist_and_finish``, which re-checks registration under the same
        # lock before writing, so a cancel landing in between wins and nothing
        # is persisted.
        async with self._lock:
            if self._pending.get(login_id) is not pending:
                raise UnknownLoginError(login_id)
            if pending.task.cancelled():
                self._drop_records(login_id)
                return {"status": "error", "code": "loopback_cancelled"}
            err = pending.task.exception()
            if err is not None:
                self._drop_records(login_id)
        if err is None:
            token = pending.task.result()
            listed = pending.listed
            if listed is not None and listed.no_profile:
                logger.warning("external IdP login has no available Kiro profiles")
                await self._forget(login_id)
                return {"status": "error", "code": "no_kiro_profile"}
            if listed is not None and listed.profiles and not token.profile_arn:
                return await self._wait_for_pick(
                    login_id,
                    pending,
                    token,
                    listed.profiles,
                    listed.signin_gen,
                    listed.choice_deadline,
                )
            return await self._persist_and_finish(login_id, token)
        if isinstance(err, portal.PortalTimeoutError):
            return {"status": "expired", "code": "loopback_timeout"}
        logger.warning("loopback login failed: %s", err)
        if isinstance(err, portal.PortalAddressError):
            code = "loopback_wrong_address"
        elif isinstance(err, _LoopbackExchangeError):
            code = "loopback_exchange_failed"
        else:
            code = "loopback_failed"
        return {"status": "error", "code": code, "error": str(err)}

    async def cancel(self, login_id: str) -> None:
        """Abandon a pending login, releasing its callback port if it holds one.

        Idempotent: an unknown or already-finished id is a no-op, because the
        dashboard cancels on every 'start over' / 'use a code instead' click.
        """
        await self._forget(login_id)

    async def logout(self, identity: str) -> None:
        """Sign out of Crew's Kiro identity: delete ``identity`` AND every other slot.

        The dashboard shows ONE identity (the slot ``resolve()`` picks), so a
        sign-out that removed only that slot would let the next slot down the
        priority order take over -- the recycled agents would come back running
        as an account the user did not know was stored and never saw on the
        card. Sign-out therefore means "no Crew identity remains": the named slot
        goes first (so an unknown kind still raises ``ValueError`` before any
        write, the store's own path guard), then every other stored slot, and a
        slot that cannot be removed raises ``TokenStoreError`` so the handler
        reports a failed sign-out rather than a false success with a live
        credential still in the vault.

        Runs under the pending lock, the same one ``_persist_and_finish`` holds
        across its save, and drops every pending login first. Without that, a
        poll whose approval was already in flight could land its credential
        AFTER this returned success -- the user would read "signed out" while a
        Kiro identity sat active in the vault. Ordered this way, an in-flight
        poll either persists before we run (and its slot is then deleted here)
        or finds its login gone and answers ``UnknownLoginError``; nothing is
        written after a sign-out reports success. A begin still talking to the
        issuer is covered by the epoch bump: it registers into the new epoch
        and is refused (``SignedOutDuringLoginError``).

        A Google or GitHub sign-in made in the browser is then also revoked at the
        sign-in service (:meth:`_revoke_social`), in a task this does not wait for;
        :meth:`close` does. One made with a code, or stored before the mark existed, is
        only deleted (:data:`portal.BROWSER_SIGN_IN_EXTRA_KEY`).
        """
        social: KasToken | None = None
        async with self._lock:
            self._epoch += 1
            entries = list(self._pending.values())
            self._pending.clear()
            self._replaces.clear()
            self._signout_gen.clear()
            # Released BEFORE the store is touched: a delete that raises must not
            # leave a loopback listener holding its port with no entry left to
            # find it by.
            for entry in entries:
                _release(entry)
            # An unknown kind raises before any write -- checked here against the
            # store's own list, with no filesystem call on the serving loop.
            if identity not in KNOWN_IDENTITIES:
                raise ValueError(f"unknown identity kind: {identity!r}")

            def _delete_all_and_bump() -> None:
                nonlocal social
                for slot in (identity, *(o for o in KNOWN_IDENTITIES if o != identity)):
                    removed = self._store.delete(slot)
                    if slot == "social":
                        social = removed
                # Then tell every OTHER process on this host: a login pending in
                # the gateway while this runs in a shell (or the reverse) compares
                # this before it persists, and refuses. Deletes and bump sit under
                # one sign-out flock with that compare-and-save, so no login can
                # slip a write between them.
                self._store.bump_signout_generation()

            try:
                await asyncio.to_thread(self._store.with_signout_lock, _delete_all_and_bump)
            finally:
                # Also when a later step failed: this token is gone from here for good.
                if (
                    social is not None
                    and social.refresh_token
                    and isinstance(social.extra, dict)
                    and social.extra.get(portal.BROWSER_SIGN_IN_EXTRA_KEY) is True
                ):
                    task = asyncio.create_task(self._revoke_social(social.refresh_token))
                    self._revokes.add(task)
                    task.add_done_callback(self._revokes.discard)
            # Nothing may resolve after a sign-out. A slot that survived is a
            # failure to sign out, not a detail.
            if await asyncio.to_thread(self._store.resolve) is not None:
                raise TokenStoreError("a stored Kiro identity survived sign-out")

    async def _revoke_social(self, refresh_token: str) -> None:
        """Ask the sign-in service to revoke a signed-out browser sign-in.

        Best effort: the local sign-out is done, so a failure is only logged, and
        never with the token.
        """
        url = f"{social_service_url()}/logout"
        try:
            session = await self._http()
            # Off the loop: on Windows it reads the registry.
            proxy = await asyncio.to_thread(resolve_proxy, url)
            async with session.post(
                url,
                json={"refreshToken": refresh_token},
                headers=_HEADERS,
                proxy=proxy,
                timeout=REVOKE_TIMEOUT,
                allow_redirects=False,  # the token goes to this host only
            ) as resp:
                if not 200 <= resp.status < 300:
                    logger.warning("sign-out revoke answered HTTP %s", resp.status)
        except Exception as err:  # noqa: BLE001 - signed out already, whatever failed
            logger.warning("sign-out revoke failed: %s", type(err).__name__)

    def _drop_records(self, login_id: str) -> _PendingKind | None:
        """Remove every per-login record (caller holds ``self._lock``); returns the entry.

        The three tables are keyed by one id and must leave together: a login that
        drops out of ``_pending`` but keeps its ``_signout_gen`` row is never swept
        again (the eviction in ``_register_pending`` walks ``_pending`` only) and
        the table grows by one row per abandoned login.
        """
        entry = self._pending.pop(login_id, None)
        self._replaces.pop(login_id, None)
        self._signout_gen.pop(login_id, None)
        return entry

    async def _forget(self, login_id: str) -> None:
        async with self._lock:
            entry = self._drop_records(login_id)
        if entry is not None:
            await _release_and_wait([entry])
