"""Token refresh across the three identity endpoints, under a cross-process lock.

Refresh routing (kiro-cli parity):

  social / builder-id-social  ->  POST {service}/refreshToken   {refreshToken}
  identity_center             ->  SSO-OIDC /token grant refresh_token (needs client creds)
  external_idp                ->  the token's own tokenEndpoint, grant refresh_token

The single-flight lock (mirroring kiro-cli's refresh_coordinator) prevents concurrent
sessions from stampeding the refresh endpoint: the holder re-reads the store inside the
lock and skips the HTTP call if a peer already produced a fresh token.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import aiohttp

from kiro_crew.auth.login.endpoints import (
    DEFAULT_TOKEN_TTL_SECS,
    USER_AGENT,
    oidc_url,
    social_service_url,
)
from kiro_crew.auth.login.external_idp import granted_scope, with_offline_access
from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_TEXT, blocked_by_organization
from kiro_crew.auth.store import KasToken, TokenStore, renewal_blocked_by_organization
from kiro_crew.http_proxy import resolve_proxy
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.platform_compat import acquire_lock, release_lock

logger = logging.getLogger(__name__)

# Every request to the sign-in service is bounded. aiohttp's own default is five
# minutes, which on a black-holed route leaves a poll or a renewal hanging many
# times longer than the dashboard's poll cadence or the engine's wait for a token;
# 30s is longer than any healthy auth call and short enough that a dead route is
# visible inside one login.
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)

# Per-identity in-process locks, so concurrent coroutines in THIS process serialize
# on the asyncio lock (cooperative, no event-loop block) before contending the
# cross-process flock. LoopBoundLock (not a bare module-global asyncio.Lock, which
# binds to the import-time loop and breaks across loops/tests) is
# safe to declare at module scope; the per-identity registry is created lazily.
_identity_locks: dict[str, LoopBoundLock] = {}
_locks_guard = LoopBoundLock()


def _acquire_flock(fd: int) -> None:
    """Blocking cross-process lock acquire — call only in a worker thread."""
    acquire_lock(fd, exclusive=True)


def _release_flock(fd: int) -> None:
    """Cross-process lock release — call only via asyncio.to_thread."""
    release_lock(fd)


def _release_and_close(fd: int, taken: bool) -> None:
    """Release the refresh lock fd if it was taken, then close it — call only in a worker thread."""
    try:
        if taken:
            release_lock(fd)
    finally:
        os.close(fd)


def _close_after_acquire(fd: int, acquire: asyncio.Future[None]) -> None:
    """Release and close the fd of an acquire that did not enter, in a thread off the loop."""
    taken = not acquire.cancelled() and acquire.exception() is None
    # A plain thread, not the loop's executor: that one refuses work once asyncio.run
    # shuts it down, which would leave the lock held.
    threading.Thread(
        target=_release_and_close, args=(fd, taken), name="refresh-lock-close", daemon=True
    ).start()


async def _identity_lock(identity: str) -> LoopBoundLock:
    async with _locks_guard:
        lock = _identity_locks.get(identity)
        if lock is None:
            lock = LoopBoundLock()
            _identity_locks[identity] = lock
        return lock


_JSON_HEADERS = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
_AMZ_HEADERS = {"Content-Type": "application/x-amz-json-1.1", "User-Agent": USER_AGENT}


class RefreshError(Exception):
    """A token could not be refreshed.

    *status* is the issuer's HTTP status when it answered with one, else None
    (a local precondition, a network failure, a malformed 200). *codes* are the
    error names that answer carried (:func:`_error_codes`), empty when it named none.
    """

    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        codes: frozenset[str] = frozenset(),
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.codes = codes
        #: Seconds the issuer asked the client to wait (``Retry-After``), when it did.
        self.retry_after = retry_after
        #: Answered from memory (:func:`_held_failure`): the issuer was not asked.
        self.held = False


class RefreshRejected(RefreshError):
    """The issuer REFUSED the refresh grant.

    For SSO-OIDC and an external IdP that is a 4xx naming a dead grant
    (:data:`_REFUSAL_ERROR_CODES`); for the social service, any 400/401.

    Distinct from every other refresh failure because it is not transient: an
    unreachable or erroring issuer may honour the same refresh token a minute
    later, but a refusal means the grant itself is dead (revoked,
    expired, the client deregistered), so retrying cannot help and the user has
    to sign in again. The refresher records this on the store
    (:meth:`TokenStore.mark_refresh_rejected`) so the dashboard can say so; it
    does NOT change which auth owner a KAS spawn gets -- a lapsed Crew identity
    is reported to the user, never silently swapped for kiro-cli's login.
    """


class RefreshBlocked(RefreshError):
    """The refresh could not even be ATTEMPTED: a local precondition is missing.

    Raised from :meth:`KasToken.refresh_blocker` -- a refresh token with no
    stored client credentials, an external IdP entry with no token endpoint.
    Like :class:`RefreshRejected` it is permanent: nothing on this machine will
    change between polls, so a retry cannot help and only a new sign-in writes
    the missing input. Unlike it, no issuer was asked, so no marker is recorded
    on the store. Readers that choose between "sign in again" and "try later"
    treat both subclasses as the former.
    """


class RefreshBlockedByOrganization(RefreshError):
    """The organization's own network or key rule refused the renewal.

    The grant is not refused: the same refresh token works again once the rule allows
    Kiro, or the person is back on an allowed network. So no marker asks for a sign-in.
    """


# The social service's statuses that mean "this grant is refused" rather than
# "try later". It sends no OAuth error code, so the status is all there is. It
# answers 401 for a refresh token it does not know, so a 403 is not that verdict.
_REJECTED_STATUSES = frozenset({400, 401})

# OAuth error codes an issuer sends with a 400 that mean "try later", not "refused"
# (RFC 8628 3.5 ``slow_down``, RFC 6749 4.1.2.1 ``temporarily_unavailable``).
_TRANSIENT_ERROR_CODES = frozenset({"slow_down", "temporarily_unavailable"})

# The OAuth errors that mean the grant itself is dead, for an issuer that names
# its error (SSO-OIDC, an external IdP): the same five kiro-cli treats as a
# refused login. Any other 4xx -- a proxy's 403, ``invalid_request``,
# ``invalid_scope`` -- leaves the login in place. SSO-OIDC names them as
# ``AccessDeniedException`` (header or ``__type``) or as the snake-case ``error``.
_REFUSAL_ERROR_CODES = frozenset(
    {"access_denied", "unauthorized_client", "expired_token", "invalid_grant", "invalid_client"}
)


# The answers that asking with another scope cannot change: a request to wait, and a
# sign-in that has run out.
_SCOPE_BLIND_ERROR_CODES = _TRANSIENT_ERROR_CODES | {"expired_token"}


def _oauth_error_code(body: str) -> str:
    """The ``error`` field of a JSON error body, or ``""``."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return ""
    code = parsed.get("error") if isinstance(parsed, dict) else None
    return code if isinstance(code, str) else ""


def _snake_error_name(name: str) -> str:
    """``com.amazon#InvalidGrantException:http://...`` -> ``invalid_grant``."""
    name = name.split(":", 1)[0].rsplit("#", 1)[-1].strip()
    if name.endswith("Exception"):
        name = name[: -len("Exception")]
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in name).lstrip("_")


def _error_codes(body: str | None, error_type: str) -> set[str]:
    """Every error name the answer carries: the ``x-amzn-ErrorType`` header, the
    body's ``__type`` and its OAuth ``error``, all in snake case."""
    codes = {_snake_error_name(error_type)} if error_type else set()
    if body is None:
        return codes
    codes.add(_oauth_error_code(body))
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("__type"), str):
        codes.add(_snake_error_name(parsed["__type"]))
    codes.discard("")
    return codes


def _http_failure(
    what: str,
    status: int,
    body: str | None,
    *,
    named_refusals: bool = False,
    error_type: str = "",
) -> RefreshError:
    """Build the right RefreshError subclass for a non-200 issuer answer.

    With *named_refusals* only a 4xx naming one of :data:`_REFUSAL_ERROR_CODES`
    is a refusal; without it (the social service) any of
    :data:`_REJECTED_STATUSES` is, unless the body is unreadable or asks the client to wait.
    """
    message = f"{what} refresh failed: HTTP {status} {body if body is not None else '<unread>'}"
    codes = frozenset(_error_codes(body, error_type))
    if named_refusals:
        # 429 is a throttle whatever its body says: it always means "try later".
        refused = 400 <= status < 500 and status != 429 and bool(codes & _REFUSAL_ERROR_CODES)
    else:
        refused = (
            body is not None
            and status in _REJECTED_STATUSES
            and _oauth_error_code(body) not in _TRANSIENT_ERROR_CODES
        )
    if refused:
        return RefreshRejected(message, status=status, codes=codes)
    return RefreshError(message, status=status, codes=codes)


#: The longest ``Retry-After`` honoured; a larger one is read as this.
RETRY_AFTER_CAP_SECS = 300.0


def _retry_after(resp: aiohttp.ClientResponse) -> float | None:
    """The ``Retry-After`` delay in seconds, when it is a plain number of them.

    shortcut: the HTTP-date form is ignored (no issuer here sends it); parse it
    if one does.
    """
    raw = resp.headers.get("Retry-After", "").strip()
    # ASCII only: str.isdigit() also admits digits float() cannot read ("²").
    if not (raw.isascii() and raw.isdigit()):
        return None
    return min(float(raw), RETRY_AFTER_CAP_SECS)


def _with_retry_after(exc: RefreshError, resp: aiohttp.ClientResponse) -> RefreshError:
    exc.retry_after = _retry_after(resp)
    return exc


async def _error_body(resp: aiohttp.ClientResponse) -> str | None:
    """Return None for an unreadable body, distinct from an empty response."""
    try:
        return await resp.text()
    except (UnicodeDecodeError, aiohttp.ClientPayloadError):
        return None


#: How long a 4xx that kept the login is answered from memory: the KAS engine
#: asks about twice a second while it has no token, and asking the issuer again
#: within this window gets the same answer. The KAS callback keeps a 5xx or 429
#: the same way once its own retries are spent (``kas_host_auth._hold_outage``).
KEPT_FAILURE_HOLD_SECS = 30.0

#: The same for an organization's own rule (:class:`RefreshBlockedByOrganization`): the
#: person is told to connect to its network and try again, so the next try must ask.
BLOCKED_HOLD_SECS = 2.0

# identity -> (refresh-token digest, when, HTTP status). Only the status is kept,
# never the exception (its traceback holds the request and its credentials), and
# one entry per identity, so a new failure replaces the last. Keyed on the refresh
# token, so a new sign-in is never answered with an older login's failure.
_held_failures: dict[str, tuple[str, float, int, float]] = {}


def _refresh_digest(token: KasToken) -> str:
    return hashlib.sha256((token.refresh_token or "").encode("utf-8")).hexdigest()


def _hold_failure(token: KasToken, status: int, hold_secs: float = KEPT_FAILURE_HOLD_SECS) -> None:
    _held_failures[token.identity] = (
        _refresh_digest(token),
        time.monotonic(),
        status,
        hold_secs,
    )


def _held_failure(token: KasToken) -> RefreshError | None:
    held = _held_failures.get(token.identity)
    if held is None or held[0] != _refresh_digest(token):
        return None
    if time.monotonic() - held[1] >= held[3]:
        _held_failures.pop(token.identity, None)
        return None
    # Noted with the hold, and forgotten at the issuer's next answer.
    kind = RefreshBlockedByOrganization if renewal_blocked_by_organization() else RefreshError
    failure = kind(f"{token.identity} refresh failed: HTTP {held[2]} (held)", status=held[2])
    failure.held = True
    return failure


def _is_kept_status(status: int | None) -> bool:
    """A 4xx that is not a throttle: asking again soon gets the same answer."""
    return status is not None and 400 <= status < 500 and status != 429


class IdentitySignedOut(RefreshError):
    """The identity was removed from the store while a refresh was pending.

    Raised from inside the refresh lock when the re-read finds no token: a logout
    (``TokenStore.delete``, which takes the same lock) landed first. The token the
    caller was handed is stale by definition and must not be refreshed or saved --
    doing so would resurrect a credential the user just removed.
    """


async def ensure_fresh(
    store: TokenStore,
    token: KasToken,
    *,
    session: aiohttp.ClientSession,
    rejected_access_token: str | None = None,
    record_refusal: bool = True,
) -> KasToken:
    """Return a token satisfying the KAS refresh margin, refreshing under lock if needed.

    If ``token`` is still outside the refresh buffer it is returned unchanged. Otherwise
    the cross-process lock is taken; the store is re-read inside the lock and, if a peer
    already refreshed, that fresher token is returned without an HTTP call.

    *rejected_access_token* is an access token a service refused before its expiry. It
    forces a refresh only while the stored token is still that one. A stored token that
    differs is treated as usual: a peer already replaced the refused one.

    *record_refusal* False is for a renewal tried while the token is still good: a
    failure raises as usual but leaves no refusal mark and no hold, so the stored
    sign-in stays signed in and its usual renewal asks the issuer.
    """

    def _keep(stored: KasToken) -> bool:
        if rejected_access_token is not None and stored.access_token == rejected_access_token:
            return False
        return not stored.is_expired()

    if rejected_access_token is None and not token.is_expired():
        return token

    # Two-layer serialization so a contended refresh never blocks the event loop:
    #  1. a per-identity asyncio.Lock cooperatively serializes coroutines in THIS
    #     process, so same-process callers await rather than racing the flock;
    #  2. the cross-process flock — whose acquire blocks on ANOTHER process's HTTP
    #     refresh — is waited for in a worker thread, so a peer process holding
    #     it parks the thread, not the loop.
    identity_lock = await _identity_lock(token.identity)
    async with identity_lock:
        # Re-check after awaiting the in-process lock: a sibling coroutine may have
        # refreshed while we waited, making both the flock and the HTTP call moot.
        # Vault reads do file IO (plus owner-only key checks) — off-loop.
        current = await asyncio.to_thread(store.load, token.identity)
        if current is not None and _keep(current):
            return current

        def _open_refresh_lock() -> int:
            # lock_path runs make_owner_only_dir (blocking filesystem work; the
            # Windows DACL is applied in-process) and os.open is blocking IO — the
            # whole lock-file setup stays off the event loop.
            lock_path = store.lock_path(token.identity)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            from kiro_crew.platform_compat import open_create_or_existing

            return open_create_or_existing(str(lock_path), os.O_RDWR, 0o600)

        fd = await asyncio.to_thread(_open_refresh_lock)
        # Blocking flock acquire runs off-loop. A cancel cannot stop that worker and a closed
        # fd's number is reused, so a wait that does not enter closes it when the worker returns.
        acquire = asyncio.get_running_loop().run_in_executor(None, _acquire_flock, fd)
        try:
            await asyncio.shield(acquire)
        except BaseException:
            acquire.add_done_callback(functools.partial(_close_after_acquire, fd))
            raise
        try:
            try:
                # Re-read inside the cross-process lock: a peer process may have
                # refreshed while we waited on the flock -- or a logout may have
                # deleted the identity, in which case the token in hand is the
                # one the user just removed and must not come back.
                current = await asyncio.to_thread(store.load, token.identity)
                if current is None:
                    raise IdentitySignedOut(f"identity {token.identity} was signed out")
                if _keep(current):
                    return current
                # The issuer already refused this very refresh token in this
                # process: asking again cannot change the answer, and a KAS engine
                # asks about twice a second while signed out, so each ask would be
                # one more issuer call. A new sign-in saves another refresh token,
                # which this check does not match.
                if store.refused_in_process(current):
                    raise RefreshRejected(
                        f"{current.identity} refresh token was already refused by the issuer"
                    )
                held = _held_failure(current)
                if held is not None:
                    raise held
                try:
                    refreshed = await _refresh(current, session=session)
                except RefreshRejected:
                    # Still under the identity's lock, so the marker lands beside
                    # the token it describes and cannot be interleaved with a
                    # sign-in that replaces that token (save clears it in the
                    # same lock). Recorded, then re-raised unchanged: callers see
                    # the same failure they always did.
                    if record_refusal:
                        await asyncio.to_thread(
                            store.mark_refresh_rejected, token.identity, current.refresh_token
                        )
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    # No answer names no rule: a line that drops while the person connects.
                    if record_refusal:
                        store.forget_organization_block(token.identity)
                    raise
                except RefreshError as exc:
                    if record_refusal and exc.status is not None and _is_kept_status(exc.status):
                        blocked = isinstance(exc, RefreshBlockedByOrganization)
                        hold = BLOCKED_HOLD_SECS if blocked else KEPT_FAILURE_HOLD_SECS
                        _hold_failure(current, exc.status, hold)
                        # A stale marker would keep this kept slot reading as signed out.
                        await asyncio.to_thread(store.clear_refresh_rejected, token.identity)
                    # A renewal that must leave no trace says nothing about a block either.
                    if record_refusal:
                        store.forget_organization_block(token.identity)
                    if record_refusal and isinstance(exc, RefreshBlockedByOrganization):
                        # After the clear above, which also forgets an earlier block.
                        store.note_organization_block(token.identity)
                    raise
                # store.save does blocking file IO (owner-only lockdown included) — off-loop.
                # This coroutine already holds the identity's refresh lock on `fd`;
                # a second acquire on another descriptor would deadlock against it.
                await asyncio.to_thread(
                    functools.partial(store.save, refreshed, hold_refresh_lock=False)
                )
                return refreshed
            finally:
                await asyncio.to_thread(_release_flock, fd)
        finally:
            await asyncio.to_thread(os.close, fd)


async def _refresh(token: KasToken, *, session: aiohttp.ClientSession) -> KasToken:
    # One gate for every local precondition, shared with whoever must REFUSE a token
    # rather than refresh it (the crew container's vault seed). Spelling these out per
    # branch is how the refuser and the refresher drift into disagreeing about which
    # tokens are renewable.
    blocker = token.refresh_blocker()
    if blocker:
        raise RefreshBlocked(blocker)
    try:
        if token.identity == "social":
            return await _refresh_social(token, session=session)
        if token.identity == "external_idp":
            return await _refresh_work_account(token, session=session)
        return await _refresh_sso_oidc(token, session=session)
    except aiohttp.ClientHttpProxyError as exc:
        # The proxy answered, not the issuer: its status says whether to try
        # again, never that the grant is dead.
        raise RefreshError(
            f"{token.identity} refresh failed: proxy answered HTTP {exc.status}", status=exc.status
        ) from exc


async def _refresh_social(token: KasToken, *, session: aiohttp.ClientSession) -> KasToken:
    url = f"{social_service_url()}/refreshToken"
    async with session.post(
        url,
        json={"refreshToken": token.refresh_token},
        headers=_JSON_HEADERS,
        proxy=resolve_proxy(url),
    ) as resp:
        if resp.status != 200:
            body = await _error_body(resp)
            raise _with_retry_after(_http_failure("social", resp.status, body), resp)
        data = await resp.json()
    # An answer with no token must never be saved over the sign-in it was meant to renew.
    access_token = data.get("accessToken") if isinstance(data, dict) else None
    if not isinstance(access_token, str) or not access_token:
        raise RefreshError("social refresh returned no access token")
    profile_arn = data.get("profileArn") or token.profile_arn
    if not profile_arn:
        raise RefreshError("social refresh returned no profile ARN")
    return KasToken(
        access_token=access_token,
        expires_at=_expiry(data.get("expiresIn")),
        provider=token.provider,
        identity=token.identity,
        refresh_token=data.get("refreshToken") or token.refresh_token,
        profile_arn=profile_arn,
        region=token.region,
        extra=dict(token.extra),
    )


async def _refresh_sso_oidc(token: KasToken, *, session: aiohttp.ClientSession) -> KasToken:
    region = token.region or "us-east-1"
    url = f"{oidc_url(region)}/token"
    payload = {
        "clientId": token.client_id,
        "clientSecret": token.client_secret,
        "grantType": "refresh_token",
        "refreshToken": token.refresh_token,
    }
    async with session.post(
        url, json=payload, headers=_AMZ_HEADERS, proxy=resolve_proxy(url)
    ) as resp:
        if resp.status != 200:
            body = await _error_body(resp)
            if body is not None and blocked_by_organization(body):
                raise RefreshBlockedByOrganization(ORGANIZATION_BLOCKED_TEXT, status=resp.status)
            failure = _http_failure(
                "SSO-OIDC",
                resp.status,
                body,
                named_refusals=True,
                error_type=resp.headers.get("x-amzn-ErrorType", ""),
            )
            raise _with_retry_after(failure, resp)
        data = await resp.json()
    return KasToken(
        access_token=data["accessToken"],
        expires_at=_expiry(data.get("expiresIn")),
        provider=token.provider,
        identity=token.identity,
        refresh_token=data.get("refreshToken") or token.refresh_token,
        profile_arn=token.profile_arn,
        region=region,
        client_id=token.client_id,
        client_secret=token.client_secret,
        client_secret_expires_at=token.client_secret_expires_at,
        extra=dict(token.extra),
    )


async def _refresh_work_account(token: KasToken, *, session: aiohttp.ClientSession) -> KasToken:
    # Every Work account sign-in asks for offline_access, but a provider may leave it out
    # of the scope it names. A renewal asks for it still: without it a provider may send no
    # new refresh token, and the sign-in then ends early.
    named = token.scopes or ""
    asked = with_offline_access(named) if named else ""
    try:
        return await _refresh_external_idp(token, scope=asked, session=session)
    except RefreshError as exc:
        if (
            asked == named
            or not _is_kept_status(exc.status)
            or exc.codes & _SCOPE_BLIND_ERROR_CODES
        ):
            raise
    # A provider may refuse a scope it did not name: ask for exactly what it did. Inside
    # `_refresh`, so `ensure_fresh` records and holds only this second answer.
    return await _refresh_external_idp(token, scope=named, session=session)


async def _refresh_external_idp(
    token: KasToken, *, scope: str, session: aiohttp.ClientSession
) -> KasToken:
    # Bound for the type checker, which cannot see that `refresh_blocker()` in `_refresh`
    # already required it. Not a second precondition: the reason string lives there.
    endpoint = token.token_endpoint
    assert endpoint, "refresh_blocker() admits no external_idp token without an endpoint"
    form = {
        "grant_type": "refresh_token",
        "refresh_token": token.refresh_token or "",
    }
    if token.client_id:
        form["client_id"] = token.client_id
    if scope:
        form["scope"] = scope
    if token.audience:
        form["audience"] = token.audience
    async with session.post(
        endpoint,
        data=form,
        headers={"User-Agent": USER_AGENT},
        proxy=resolve_proxy(endpoint),
    ) as resp:
        if resp.status != 200:
            body = await _error_body(resp)
            failure = _http_failure(
                "external IdP",
                resp.status,
                body,
                named_refusals=True,
                error_type=resp.headers.get("x-amzn-ErrorType", ""),
            )
            raise _with_retry_after(failure, resp)
        data = await resp.json()
    return KasToken(
        access_token=data["access_token"],
        expires_at=_expiry(data.get("expires_in")),
        provider=token.provider,
        identity=token.identity,
        refresh_token=data.get("refresh_token") or token.refresh_token,
        profile_arn=token.profile_arn,
        region=token.region,
        auth_method="external_idp",
        client_id=token.client_id,
        token_endpoint=token.token_endpoint,
        scopes=granted_scope(data, scope),
        audience=token.audience,
        extra=dict(token.extra),
    )


def _expiry(expires_in: object) -> datetime:
    try:
        secs = int(expires_in)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        secs = DEFAULT_TOKEN_TTL_SECS
    return datetime.now(timezone.utc) + timedelta(seconds=secs)
