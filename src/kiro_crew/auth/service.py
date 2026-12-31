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
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import aiohttp

from kiro_crew import kiro_cps_hosts
from kiro_crew.auth.login import (
    builder_id,
    control_plane,
    device,
    external_idp,
    oidc_browser,
    portal,
)
from kiro_crew.auth.login.device_code_setting import (
    CODE_SIGN_IN_EXTRA_KEY,
    CODE_SIGN_IN_OFF_CHANGE_TEXT,
    CODE_SIGN_IN_OFF_CODE,
    usable_profiles,
)
from kiro_crew.auth.login.endpoints import (
    BUILDER_ID_REGION,
    BUILDER_ID_START_URL,
    USER_AGENT,
    idc_profile,
    oidc_scopes,
    social_service_url,
)
from kiro_crew.auth.login.profile_listing import (
    ProfileListed,
    choice_answer,
    choice_expired,
    lookup_context,
    lookup_failure,
)
from kiro_crew.auth.login.reach import ReachCheck
from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED, ORGANIZATION_BLOCKED_CODE
from kiro_crew.auth.refresh import (
    HTTP_TIMEOUT,
    IdentitySignedOut,
    RefreshBlocked,
    RefreshBlockedByOrganization,
    RefreshError,
    RefreshRejected,
    ensure_fresh,
)
from kiro_crew.auth.shape import Transport, select_transport
from kiro_crew.auth.sign_in_input import (  # noqa: F401 - callers import these from here
    _CHINA_PORTAL_HOST_RE,
    _REGION_RE,
    InvalidExternalIdpInputError,
    InvalidRegionError,
    InvalidStartUrlError,
    MissingStartUrlError,
    RegionNotServedError,
    _canonical_start_url,
    _clean_external_idp_domain,
    _clean_external_idp_start_url,
    _clean_region,
    _company_portal,
    _portal_region,
)
from kiro_crew.auth.store import (
    KNOWN_IDENTITIES,
    KasToken,
    SocialProvider,
    TokenStore,
    TokenStoreError,
)
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY, recorded_start_url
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

# How long an approved company sign-in that lists several Kiro profiles waits for
# the user to pick one, capped by the approved token's own expiry.
PROFILE_CHOICE_WAIT = timedelta(minutes=10)

# The store slots whose Kiro profile is the user's company's own, so its Region and
# AWS account say where Kiro was set up (``status``'s ``profile``).
_COMPANY_IDENTITIES = frozenset({"identity_center", "external_idp"})


def _tab_words(listed: ProfileListed | None, token: KasToken) -> str:
    """A browser sign-in tab's words: a company one says how its profile went."""
    return listed.signed_in_page(token) if listed and token.identity in _COMPANY_IDENTITIES else ""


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


class LoopbackUnavailableError(Exception):
    """A loopback login cannot start here: wrong transport or no free callback port.

    The dashboard treats this as 'fall back to the device flow now', so it is a
    coded 409 rather than a failure. ``reason`` is ``code_only`` for a sign-in that
    always takes a code, so the code screen explains no switch.
    """

    def __init__(self, message: str, *, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


class _LoopbackExchangeError(Exception):
    """A loopback sign-in's code exchange failed after the browser came back."""


# The control-plane region an organization sign-in resolves its profile in when neither
# the user nor the portal's callback names one (the same default as the IdC flow).
_EXTERNAL_IDP_DEFAULT_REGION = BUILDER_ID_REGION

# login_option / provider name the dashboard sends for the organization sign-in.
EXTERNAL_IDP_PROVIDER = "external_idp"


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
    # Listed profiles left out of ``profiles`` (:func:`usable_profiles`).
    hidden: int = 0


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
    hidden: int = 0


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


# How long the loopback listener waits for the portal to redirect back. Long enough
# for a full Google/GitHub sign-in with 2FA; short enough that a browser that can
# never reach this machine's loopback (tunnel, tailnet, phone) degrades to the
# device flow within one sitting instead of holding an allowlisted port all day.
LOOPBACK_TIMEOUT_SECS = 300.0
# The same wait for a Work account, which has no device flow to degrade to: a
# company's own sign-in page and approval step get the time a device code gives.
EXTERNAL_IDP_TIMEOUT_SECS = 600.0


@dataclass
class _PendingLoopbackLogin:
    """A loopback (PKCE) social login whose listener task is running in-process.

    ``task`` owns the bound callback port until it resolves: it serves the redirect
    and exchanges the code. Polling only inspects the task; cancelling it is what
    releases the port early. After a sign-in the listener alone stays, answering a
    later tab until the attempt's deadline or the next sign-in.
    """

    # Answers the token and the store's sign-in generation read as it was approved: the
    # poll that saves it can come much later (a hidden tab), after a newer sign-in.
    task: asyncio.Task[tuple[KasToken, str]]
    # The social provider the user clicked, or None for the AWS sign-ins and for the
    # organization (external IdP) sign-in, which has no device-flow fallback.
    provider: SocialProvider | None
    expires_at: datetime
    # A company or organization sign-in's listing, filled by its task when it lists several
    # profiles (the token then carries none). The poll that finds the task done
    # holds its token here, as ``_PendingOidcLogin`` does, until a pick or
    # ``choice_deadline``.
    listed: ProfileListed | None = None
    # The AWS sign-in the person picked on the Kiro page, filled by the task (_aws_choice).
    aws_choice: dict[str, Any] = field(default_factory=dict, repr=False)
    held_token: KasToken | None = field(default=None, repr=False)
    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    selected: str = ""
    choice_deadline: datetime | None = None
    signin_gen: str = ""
    # Always 0: a browser sign-in is never filtered.
    hidden: int = 0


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
        if normalized == "builder_id":
            return await self._begin_oidc(
                start_url=BUILDER_ID_START_URL,
                region=_clean_region(region) or BUILDER_ID_REGION,
                identity="builder_id",
                provider="BuilderId",
                resolve_profile=False,
                replaces=replaces,
                epoch=epoch,
                signout_gen=signout_gen,
            )
        if normalized == "idc":
            portal_url, sso_region = _company_portal(start_url, region)
            return await self._begin_oidc(
                start_url=portal_url,
                region=sso_region,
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
            except (builder_id.StartUrlRejectedError, builder_id.OrganizationBlockedError):
                raise
            except builder_id.BuilderIdAuthError as err:
                logger.info("stored SSO-OIDC client refused, registering a new one: %s", err)
        if client is None or auth is None:
            extra: dict[str, Any] = {"form": form} if form is not None else {}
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
                answer = await self._poll_loopback(login_id, pending)
                if pending.aws_choice.get("picked") and answer["status"] in ("error", "expired"):
                    # A code for the button the person first pressed would not finish
                    # the AWS account they picked on the Kiro page: no code is offered.
                    answer["aws_choice"] = True
                return answer
            if datetime.now(timezone.utc) >= _expires_at(pending):
                await self._forget(login_id)
                return choice_expired()
            return await self._pick_profile(login_id, pending, held_loopback, profile_arn)

        if _poll_in_flight(pending):
            # Ahead of the expiry check: the poll in flight may have redeemed the
            # code just before it expired, and its token is still good.
            return {"status": "pending"}

        if datetime.now(timezone.utc) >= _expires_at(pending):
            await self._forget(login_id)
            # A held token was approved in time: only the pick came too late.
            held_token = None if isinstance(pending, _PendingLogin) else pending.held_token
            return choice_expired() if held_token else {"status": "expired"}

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
            proxy = await asyncio.to_thread(resolve_proxy, url)
            async with session.post(url, json=payload, headers=_HEADERS, proxy=proxy) as resp:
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
            result = await self._persist_and_finish(login_id, token)
            if result["status"] == "authorized" and not data.get("expiresIn"):
                await self._learn_lifetime(token, session)
            return result
        # invalid_token and anything unrecognized: unrecoverable for this login_id.
        logger.warning("device poll returned status %r", status)
        await self._forget(login_id)
        return {"status": "error"}

    async def _learn_lifetime(self, token: KasToken, session: aiohttp.ClientSession) -> None:
        """Renew a saved code sign-in once, because its answer named no lifetime.

        Until then its expiry is a guess (``DEFAULT_TOKEN_TTL_SECS``); a renewal's
        answer names the real one. The sign-in is already saved and good, so any
        failure keeps it as it is and leaves no "refused" mark.
        """
        try:
            await ensure_fresh(
                self._store,
                token,
                session=session,
                rejected_access_token=token.access_token,
                record_refusal=False,
            )
        except Exception as err:  # noqa: BLE001 - the saved sign-in stands whatever failed
            logger.warning("could not learn the sign-in's lifetime: %s", type(err).__name__)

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
        except builder_id.OrganizationBlockedError as err:
            logger.warning("oidc device poll failed: %s", err)
            await self._forget(login_id)
            return {"status": "error", "code": ORGANIZATION_BLOCKED_CODE}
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
        # Read as the token arrives: a sign-in that finishes during the profile lookup
        # or the wait for a pick is newer, and the save below then gives way to it.
        signin_gen = await asyncio.to_thread(self._store.signin_generation)
        if pending.start_url:
            token.extra[START_URL_EXTRA_KEY] = pending.start_url
        if pending.resolve_profile:
            token.extra[CODE_SIGN_IN_EXTRA_KEY] = True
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
                    "could not resolve IdC profile ARN (%s): %s", lookup_context(token), err
                )
                await self._forget(login_id)
                return lookup_failure(err)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                # The code is spent: a later poll would present it again and hide
                # this cause behind the issuer's refusal.
                await self._forget(login_id)
                raise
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
            profiles = await usable_profiles(token, listing, session=session)
            if not profiles:
                await self._forget(login_id)
                if listing.incomplete:
                    # A control plane failed, and it may hold a profile that allows a code.
                    if listing.blocked:
                        return {"status": "error", "code": ORGANIZATION_BLOCKED_CODE}
                    return {"status": "error", "code": "profile_lookup_failed"}
                return {"status": "error", "code": CODE_SIGN_IN_OFF_CODE}
            pending.hidden = len(listing.profiles) - len(profiles)
            if len(profiles) > 1:
                return await self._wait_for_pick(login_id, pending, token, profiles, signin_gen)
            token.profile_arn = profiles[0].arn
        answer = await self._persist_and_finish(login_id, token, signin_gen=signin_gen)
        if answer["status"] == "authorized" and pending.hidden:
            answer["hidden_profiles"] = pending.hidden
        return answer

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
            return choice_expired()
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
        return choice_answer(pending.profiles, pending.selected, pending.hidden)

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
            return choice_answer(pending.profiles, pending.selected, pending.hidden)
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

        A sign-in made with a code is not offered a profile whose organization turned
        that off (:func:`usable_profiles`); ``hidden_profiles`` says how many were left out.

        Raises ProfileChoiceUnavailable when the sign-in's profile cannot be changed
        (:func:`_profile_changeable`), it cannot be renewed, the lookup is refused
        or it leaves no profile to offer; SignedOutDuringLoginError when a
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
        except RefreshBlockedByOrganization:
            raise ProfileChoiceUnavailable(*ORGANIZATION_BLOCKED) from None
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
        except control_plane.ControlPlaneBlocked:
            raise ProfileChoiceUnavailable(*ORGANIZATION_BLOCKED) from None
        except control_plane.ControlPlaneError as err:
            logger.warning("could not list the stored sign-in's Kiro profiles: %s", err)
            raise ProfileChoiceUnavailable(
                "profile_lookup_failed", "Could not look up your Kiro profiles. Try again."
            ) from None
        profiles = await usable_profiles(token, listing, session=session)
        hidden = len(listing.profiles) - len(profiles)
        if (
            len(profiles) < 2
            and listing.incomplete
            and not (hidden and profiles and profiles[0].arn != token.profile_arn)
        ):
            # A control plane failed, and no different usable profile survived filtering.
            if listing.blocked:
                raise ProfileChoiceUnavailable(*ORGANIZATION_BLOCKED)
            raise ProfileChoiceUnavailable(
                "profile_lookup_failed", "Could not look up your Kiro profiles. Try again."
            )
        if not listing.profiles:
            raise ProfileChoiceUnavailable("no_kiro_profile", _NO_PROFILE_TEXT)
        if not profiles:
            raise ProfileChoiceUnavailable(CODE_SIGN_IN_OFF_CODE, CODE_SIGN_IN_OFF_CHANGE_TEXT)
        arns = [profile.arn for profile in profiles]
        current = token.profile_arn or ""
        pending = _PendingProfileChoice(
            held_token=token,
            profiles=profiles,
            selected=current if current in arns else arns[0],
            choice_deadline=datetime.now(timezone.utc) + PROFILE_CHOICE_WAIT,
            signin_gen=signin_gen,
            hidden=hidden,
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
            **choice_answer(pending.profiles, pending.selected, pending.hidden),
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
        Without *replaces*, every slot that outranks the new one is removed the same
        way: another sign-in can finish while this one waits for its approval, and
        the older of the two must never be the one in use.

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
                for other in KNOWN_IDENTITIES:
                    if other == token.identity:
                        if not replaces:
                            break  # a slot below the new one hides nothing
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
        start_url: str = "",
        external_idp_domain: str = "",
        external_idp_start_url: str = "",
        region: str = "",
        page_origin: str = "",
    ) -> dict[str, Any]:
        """Start a loopback (PKCE) login through Kiro's portal; returns the URL to open.

        Google/GitHub run the portal's social sign-in; ``external_idp`` runs the
        organization sign-in (the portal looks up the org's own OIDC IdP, from the
        optional work e-mail domain or Kiro start URL, and the code exchange happens
        at that IdP; see :meth:`_run_external_idp_loopback`). ``builder_id`` and
        ``idc`` (with the company's ``start_url`` and an optional SSO ``region``) go
        straight to AWS (:mod:`.login.oidc_browser`). The organization sign-in has no
        device flow at all, so a non-loopback install cannot run it; its ``region`` is
        the control-plane region the profile is resolved in.

        ``reach_check`` in the answer is what the listener tells the page at
        *page_origin*, which asks before it opens the URL (:mod:`.login.reach`).

        Binding one of the Cognito-allowlisted ports happens HERE, synchronously, so
        an all-ports-busy host fails the begin with a coded error the dashboard can
        turn into an immediate device-flow fallback — rather than a listener that
        never answers.

        Raises ValueError for any other provider, InvalidExternalIdpInputError or
        InvalidRegionError for a malformed organization hint, LoopbackUnavailableError
        when the transport is not loopback for this install shape, no callback port
        can be bound or AWS does not take the company's start URL, Region or our client
        (the device flow then names what is wrong), and SignedOutDuringLoginError when
        a sign-out landed between this call's start and its registration.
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
                page_origin=page_origin,
                epoch=epoch,
                signout_gen=signout_gen,
            )
        name = (provider_str or "").strip().lower()
        social = None if name in ("builder_id", "idc") else _parse_provider(provider_str)
        if await asyncio.to_thread(select_transport) is not Transport.LOOPBACK:
            raise LoopbackUnavailableError("loopback transport not available on this install")
        # Before a port is held. The device flow tries AWS again, and names what is wrong.
        sign_in = (
            portal.SocialSignIn(social)
            if social
            else await self._register_aws_client(
                name == "idc", *self._aws_destination(name == "idc", start_url, region)
            )
        )
        # A Google or GitHub listener may end in a company sign-in too (_aws_choice).
        listed = ProfileListed() if name == "idc" or social else None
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
        auth_url = sign_in.auth_url(port, state, portal.generate_code_challenge(verifier))
        reach = ReachCheck(page_origin)
        chosen: dict[str, Any] = {}
        task = asyncio.create_task(
            self._run_loopback(sock, port, sign_in, state, verifier, reach, listed, chosen),
            name=f"kas-loopback-{port}",
        )

        def _close_socket(done: asyncio.Task[tuple[KasToken, str]]) -> None:
            # Also after a cancel before the first step; a second close is a no-op.
            # A signed-in listener keeps it until that listener closes.
            if done.cancelled() or done.exception() is not None:
                sock.close()

        task.add_done_callback(_close_socket)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=LOOPBACK_TIMEOUT_SECS)
        result = await self._register_pending(
            _PendingLoopbackLogin(
                task=task, provider=social, expires_at=expires_at, listed=listed, aws_choice=chosen
            ),
            user_code="",
            verification_uri_complete=auth_url,
            expires_at=expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )
        # The dashboard opens this URL itself: the browser is the user's, not ours.
        result.update(auth_url=auth_url, port=port)
        host = "localhost" if social else oidc_browser.CALLBACK_HOST
        result.update(reach_url=reach.url(port, host), reach_check=reach.value)
        return result

    @staticmethod
    def _aws_destination(company: bool, start_url: str, region: str) -> tuple[str, str]:
        """The start URL and SSO Region an AWS browser sign-in registers and signs in at.

        Resolved once; everything after it (the partition check, the registration and
        its device request, the sign-in address) reads this pair, never the raw input.
        """
        if not company:
            return BUILDER_ID_START_URL, BUILDER_ID_REGION
        try:
            return _company_portal(start_url, region)
        except (MissingStartUrlError, InvalidStartUrlError, InvalidRegionError) as err:
            raise LoopbackUnavailableError(f"AWS sign-in cannot open here: {err}") from err

    async def _register_aws_client(
        self, company: bool, portal_url: str, sso_region: str
    ) -> oidc_browser.AwsSignIn:
        """The AWS client of one Company SSO or Builder ID browser sign-in.

        *portal_url* and *sso_region* are a destination :meth:`_aws_destination` resolved.
        """
        try:
            if company and await asyncio.to_thread(idc_profile, portal_url) is not None:
                # The profile fixes the grants its client is registered with.
                raise LoopbackUnavailableError(
                    "this start URL has its own sign-in profile", reason="code_only"
                )
            return await oidc_browser.register(
                region=sso_region,
                start_url=portal_url,
                scopes=oidc_scopes(await _oidc_scope_prefix()),
                identity="identity_center" if company else "builder_id",
                provider="Enterprise" if company else "BuilderId",
                session=await self._http(),
            )
        except builder_id.OrganizationBlockedError:
            raise  # A code would meet the same rule.
        except (builder_id.BuilderIdAuthError, aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise LoopbackUnavailableError(f"AWS sign-in cannot open here: {err}") from err

    async def _begin_external_idp_loopback(
        self,
        *,
        replaces: str,
        domain: str,
        start_url: str,
        region: str,
        page_origin: str,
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
        listed = ProfileListed()
        reach = ReachCheck(page_origin)
        chosen: dict[str, Any] = {}
        task = asyncio.create_task(
            self._run_external_idp_loopback(
                sock, port, state, region=cleaned_region, listed=listed, reach=reach, chosen=chosen
            ),
            name=f"kas-loopback-external-idp-{port}",
        )

        def _close_socket(done: asyncio.Task[tuple[KasToken, str]]) -> None:
            # As in begin_loopback: a signed-in listener keeps it until it closes.
            if done.cancelled() or done.exception() is not None:
                sock.close()

        task.add_done_callback(_close_socket)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=EXTERNAL_IDP_TIMEOUT_SECS)
        result = await self._register_pending(
            _PendingLoopbackLogin(
                task=task, provider=None, expires_at=expires_at, listed=listed, aws_choice=chosen
            ),
            user_code="",
            verification_uri_complete=auth_url,
            expires_at=expires_at,
            replaces=replaces,
            epoch=epoch,
            signout_gen=signout_gen,
        )
        result.update(auth_url=auth_url, port=port)
        result.update(reach_url=reach.url(port), reach_check=reach.value)
        return result

    async def _run_external_idp_loopback(
        self,
        sock: Any,
        port: int,
        state: str,
        *,
        region: str,
        listed: ProfileListed,
        reach: ReachCheck,
        chosen: dict[str, Any] | None = None,
    ) -> tuple[KasToken, str]:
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
            external_idp.check_partition(region, handoff.region)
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

        chosen = {} if chosen is None else chosen
        aws_handoff = self._aws_choice(port, chosen, typed_region=region)

        async def _finish(callback: dict) -> tuple[KasToken, str]:
            if "sign_in" in chosen and callback["login_option"] in portal.AWS_LOGIN_OPTIONS:
                return await self._exchange_in_browser(
                    chosen["sign_in"], callback, chosen["verifier"], port, listed
                )
            session = await self._http()
            token = await external_idp.exchange_code(
                resolved["meta"],
                code=callback["code"],
                code_verifier=verifier,
                redirect_uri=redirect_uri,
                session=session,
            )
            token.region = region
            return token, await self._list_profiles(listed, token, region, "EXTERNAL_IDP")

        # The tab's page waits for the exchange and the profile, as on the social path.
        return await portal.wait_for_callback(
            sock,
            port,
            state,
            _finish,
            timeout_secs=EXTERNAL_IDP_TIMEOUT_SECS,
            on_idp_handoff=_handoff,
            on_aws_choice=aws_handoff,
            reach=reach,
            signed_in_page=lambda done: _tab_words(listed, done[0]),
        )

    async def _list_profiles(
        self, listed: ProfileListed, token: KasToken, region: str, token_type: str = ""
    ) -> str:
        """Read an approved *token*'s profiles into *listed*; returns the sign-in generation.

        Both that and the deadline are read at approval, before the lookup: a sign-in that
        finishes during it or during a wait for a pick is newer.
        """
        listed.choice_deadline = _choice_deadline(token)
        listed.signin_gen = await asyncio.to_thread(self._store.signin_generation)
        await listed.read(
            token,
            region=region,
            session=await self._http(),
            viewer_cps_url=await _relay_viewer_cps_url(),
            token_type=token_type,
        )
        return listed.signin_gen

    async def _run_loopback(
        self,
        sock: Any,
        port: int,
        sign_in: portal.SocialSignIn | oidc_browser.AwsSignIn,
        state: str,
        verifier: str,
        reach: ReachCheck,
        listed: ProfileListed | None = None,
        chosen: dict[str, Any] | None = None,
    ) -> tuple[KasToken, str]:
        """Serve the callback and exchange the code.

        With *listed* (Company SSO) the approved token also gets its Kiro profile.

        The socket is closed by the task's done callback when the task fails (see
        ``begin_loopback``), not here: a task cancelled before its first step never
        runs this body. After a sign-in the listener closes it.

        Returns the token WITHOUT persisting it: the poll persists through
        ``_save_token`` under the pending lock, only while the login is still
        registered, so a cancelled login ("use a code instead", start over) can
        never leave a credential behind that the user did not see land.
        """
        social = isinstance(sign_in, portal.SocialSignIn)
        chosen = {} if chosen is None else chosen
        aws_handoff = self._aws_choice(port, chosen)

        async def _exchange(callback: dict) -> tuple[KasToken, str]:
            # Only once the hand-off ran: a Kiro code that names an AWS choice is not one.
            if "sign_in" in chosen and callback["login_option"] in portal.AWS_LOGIN_OPTIONS:
                return await self._exchange_in_browser(
                    chosen["sign_in"], callback, chosen["verifier"], port, listed
                )
            return await self._exchange_in_browser(sign_in, callback, verifier, port, listed)

        # The tab's page waits for the exchange, so it never says "Login complete"
        # for a sign-in the exchange then fails.
        return await portal.wait_for_callback(
            sock,
            port,
            state,
            _exchange,
            timeout_secs=LOOPBACK_TIMEOUT_SECS,
            # The Kiro page may answer a Google or GitHub sign-in with an AWS one.
            on_aws_choice=aws_handoff if social else None,
            reach=reach,
            signed_in_page=lambda done: _tab_words(listed, done[0]),
        )

    def _aws_choice(
        self, port: int, chosen: dict[str, Any], *, typed_region: str = ""
    ) -> portal.IdpHandoff:
        """The hand-off for an AWS sign-in picked on the Kiro page; *chosen* keeps it.

        The Kiro page's Continue, for a person it knows by an AWS Builder ID or IAM
        Identity Center session, answers with that choice and leaves the sign-in to the
        client. The start URL and Region the answer names pass the Company SSO begin's
        checks (:meth:`_aws_destination`) before AWS or the browser sees them, and
        the AWS leg gets a state and PKCE pair of its own. *chosen* says the person
        picked one (``picked``), and holds that sign-in and its verifier for the
        exchange once the hand-off ran. A Region typed on the organization form
        (*typed_region*) must be in the partition of the resolved destination, as on
        the organization's own leg, before any client is registered. The destination
        counts as confirmed when the answer names a Region or its start URL's host does.
        """

        async def _handoff(query: Any) -> tuple[str, str]:
            chosen["picked"] = True
            company = query.get("login_option") != "builderid"
            raw_region = (query.get("idc_region") or "") if company else ""
            portal_url, sso_region = self._aws_destination(
                company, query.get("issuer_url", "") if company else "", raw_region
            )
            confirmed = not company or bool(raw_region.strip() or _portal_region(portal_url))
            external_idp.check_partition(typed_region, sso_region if confirmed else "")
            sign_in = await self._register_aws_client(company, portal_url, sso_region)
            verifier = portal.generate_code_verifier()
            state = portal.generate_state(32)
            chosen.update(sign_in=sign_in, verifier=verifier)
            return sign_in.auth_url(port, state, portal.generate_code_challenge(verifier)), state

        return _handoff

    async def _exchange_in_browser(
        self,
        sign_in: portal.SocialSignIn | oidc_browser.AwsSignIn,
        callback: dict,
        verifier: str,
        port: int,
        listed: ProfileListed | None,
    ) -> tuple[KasToken, str]:
        """Swap a browser sign-in's code; a company one also gets its Kiro profile."""
        try:
            token = await sign_in.exchange(callback, verifier, port, session=await self._http())
        except (portal.AccountRefusedError, builder_id.OrganizationBlockedError):
            raise
        except (
            portal.PortalAuthError,
            builder_id.BuilderIdAuthError,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ) as err:
            # The browser came back; the auth service, reached or not, did not finish.
            raise _LoopbackExchangeError(str(err)) from err
        if listed is None or token.identity != "identity_center":
            return token, await asyncio.to_thread(self._store.signin_generation)
        try:
            return token, await self._list_profiles(listed, token, token.region or "")
        except (
            control_plane.ControlPlaneError,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ) as err:
            # A host that never answered names no status: only its kind is told.
            if not isinstance(err, control_plane.ControlPlaneError):
                err = control_plane.ControlPlaneError(type(err).__name__)
            logger.warning("could not resolve IdC profile ARN (%s): %s", lookup_context(token), err)
            listed.failure = err
            return token, ""

    async def _poll_loopback(self, login_id: str, pending: _PendingLoopbackLogin) -> dict[str, Any]:
        """Report the listener task's state; terminal outcomes drop the entry.

        A timeout (``loopback_timeout``) or a listener failure lets the dashboard
        degrade to the device flow for the same provider without a detour through
        an error screen. A failure's code names its cause so the code screen can say
        why: ``loopback_wrong_address``, ``loopback_exchange_failed``, else
        ``loopback_failed``. A failed profile lookup, or no profile, answers as on the device
        flow; the dashboard goes on to a code after the first only.
        """
        if not pending.task.done():
            # An approved company or organization sign-in still listing its profiles lives by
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
            token, signin_gen = pending.task.result()
            listed = pending.listed
            if listed is not None and listed.failure is not None:
                await self._forget(login_id)
                return lookup_failure(listed.failure)
            if listed is not None and listed.no_profile:
                logger.warning(
                    "%s login has no available Kiro profiles (%s)",
                    token.identity,
                    lookup_context(token),
                )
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
            return await self._persist_and_finish(login_id, token, signin_gen=signin_gen)
        if isinstance(err, portal.PortalTimeoutError):
            return {"status": "expired", "code": "loopback_timeout"}
        logger.warning("loopback login failed: %s", err)
        # Without a status nothing answered, and the text below names what did not.
        if isinstance(err, control_plane.ControlPlaneError) and err.status is not None:
            return lookup_failure(err)
        if isinstance(err, builder_id.OrganizationBlockedError):
            return {"status": "error", "code": ORGANIZATION_BLOCKED_CODE}
        if isinstance(err, portal.AccountRefusedError):
            # The dashboard offers a code as usual, with the way to Support beside it.
            return {"status": "error", "code": "account_refused"}
        if isinstance(err, portal.PortalAddressError):
            code = "loopback_wrong_address"
        elif isinstance(err, _LoopbackExchangeError):
            code = "loopback_exchange_failed"
        else:
            code = "loopback_failed"
        # A timeout has no text of its own.
        detail = str(err) or "The sign-in service did not answer in time."
        return {"status": "error", "code": code, "error": detail}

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
        sign-in service (:func:`portal.revoke_sign_in`), in a task this does not wait for;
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
                    session = await self._http()
                    task = asyncio.create_task(portal.revoke_sign_in(session, social.refresh_token))
                    self._revokes.add(task)
                    task.add_done_callback(self._revokes.discard)
            # Nothing may resolve after a sign-out. A slot that survived is a
            # failure to sign out, not a detail.
            if await asyncio.to_thread(self._store.resolve) is not None:
                raise TokenStoreError("a stored Kiro identity survived sign-out")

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
