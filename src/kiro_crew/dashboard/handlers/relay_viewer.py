"""The relay viewer's gateway routes: the desktop app lists remote Crews and opens one.

On with no setting. A build that locks the ``tunnel`` control (LTS) keeps it
off: every route answers 404 ``RELAY_VIEWER_OFF`` there. None is reachable
through the relay (``kiro_relay.limits`` refuses everything under
``/api/relay-viewer``).

* ``GET /api/relay-viewer/crews``: the owner's dashboard reads the Crews this
  person can open, without the personal Crew this gateway itself hosts. The
  answer carries no token, and names the kind of account
  it was listed for only when the vault proves it unchanged across the call. A
  read that succeeded also rings the bell once for a team Crew new to this
  person (``relay_viewer.crew_notices``).
* ``POST /api/relay-viewer/crews/seen``: the owner's dashboard records that the
  person saw or opened those Crews, which clears their dot.
* ``POST /api/relay-viewer/redact``: the desktop app, in the owner's dashboard session,
  has what a relay Crew's inbox answered redacted before the page gets any of it.
* ``POST /api/relay-viewer/token``: the desktop app's main process gets an access
  token for one of them. Admitted like ``/api/token/local``: loopback (or the
  dashboard's unix socket from this user), the local secret, and a verified host
  process. A dashboard session alone is refused, so a page cannot call it.
* ``POST /api/relay-viewer/browser-open``: a browser tab's open. Owner-only and
  straight from this machine. The same mint as ``/token``, but the gateway keeps
  the grant (``relay_viewer.browser_origin``) and answers only the URL of the
  origin it relays that one open on.

Both calls to the control plane go through :mod:`kiro_crew.relay_viewer.cps`, to
the built-in control plane for the sign-in's region, with the person's Kiro
sign-in from the gateway's own vault. ``tunnel.relay_viewer_enabled`` is a dev
switch: only while it is on are ``tunnel.relay_viewer_cps_url``, the test
credential ``tunnel.relay_viewer_credential`` names and (with the URL)
``tunnel.relay_viewer_relay_domain`` used instead. No token, sign-in or
credential value is logged or put in an error. Every answer is
``Cache-Control: no-store``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from contextvars import copy_context
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional, TypeVar
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.core import _unix_peer_is_self
from kiro_crew.dashboard.origin import is_loopback
from kiro_crew.dashboard.token_auth import _ct_eq
from kiro_crew.edition_locks import local_enable_locked
from kiro_crew.executors import local_auth_executor, relay_viewer_executor

if TYPE_CHECKING:
    from kiro_crew.relay_viewer import cps

# The control plane client and the relay modules are imported inside the handlers,
# after the edition check, so a build with the viewer locked off loads none of them.

logger = logging.getLogger(__name__)

OFF_CODE = "RELAY_VIEWER_OFF"
#: The window's sign-in differs from the vault's (an account switch). A stop code.
SIGN_IN_CHANGED = "SIGN_IN_CHANGED"
_HEX = frozenset("0123456789abcdef")
_NO_STORE = {"Cache-Control": "no-store"}
#: The client's typed codes (``relay_viewer.cps``), spelled out so this module
#: needs no import of it at load time.
_STATUS = {
    "SIGNED_OUT": 409,
    "SIGN_IN_CHANGED": 409,
    "NOT_SET_UP": 409,
    "INVALID_REQUEST": 400,
    "THROTTLED": 429,
    "SERVICE_ERROR": 502,
    "UNREACHABLE": 502,
    "BAD_ANSWER": 502,
}  # every other code (the access refusals and CREW_OFFLINE) is 403
#: A CPS 401 forces a sign-in refresh at most once per identity in this window.
FORCE_COOLDOWN_SECONDS = 300.0
_FORCED_AT: dict[str, float] = {}  # identity -> time.monotonic() of its last forced refresh
#: identity -> the lock a 401 handler holds across its re-read and forced refresh, so a
#: second 401 on the same sign-in waits for that refresh instead of reporting signed out.
_FORCE_LOCKS: dict[str, asyncio.Lock] = {}
#: The last ``crews`` answer logged (a refusal code or "<n> listed"), see _log_crews.
_last_crews_outcome: Optional[str] = None
_T = TypeVar("_T")


def _ok(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers=_NO_STORE)


def _error(error: str, code: str, status: int, request_id: Optional[str] = None) -> web.Response:
    if request_id:
        # CPS's request ID (checked in ``relay_viewer.cps``), so a failure can be reported.
        return web.json_response(
            {"error": error, "code": code, "requestId": request_id},
            status=status,
            headers=_NO_STORE,
        )
    return web.json_response({"error": error, "code": code}, status=status, headers=_NO_STORE)


def _refused(exc: cps.CpsRefused) -> web.Response:
    if exc.code == "THROTTLED":
        retry = exc.retry_after
        headers = {**_NO_STORE, **({"Retry-After": str(int(retry))} if retry is not None else {})}
        if exc.request_id:
            return web.json_response(
                {
                    "error": str(exc),
                    "code": exc.code,
                    "retryAfter": retry,
                    "requestId": exc.request_id,
                },
                status=429,
                headers=headers,
            )
        return web.json_response(
            {"error": str(exc), "code": exc.code, "retryAfter": retry}, status=429, headers=headers
        )
    return _error(str(exc), exc.code, _STATUS.get(exc.code, 403), exc.request_id)


def _off() -> web.Response:
    return _error("The relay viewer is turned off.", OFF_CODE, 404)


def _load_tunnel() -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().tunnel


async def _off_loop(func: Callable[..., _T], /, *args: Any) -> _T:
    return await asyncio.get_running_loop().run_in_executor(
        relay_viewer_executor(), copy_context().run, func, *args
    )


async def _settings() -> Optional[tuple[str, str, str]]:
    """``(cps_url, credential_ref, crew_domain)``, or ``None`` in a build that locks ``tunnel``.

    The viewer needs no setting. The three values are dev settings, read only while
    ``tunnel.relay_viewer_enabled`` is the boolean ``True``, and the domain only
    with a control plane URL, so a leftover value cannot hide every Crew or send
    the sign-in somewhere else. Otherwise all three are "": the built-in control
    plane, the person's sign-in, and the relay host rule in ``relay_viewer.cps``.
    """
    if local_enable_locked("tunnel"):
        return None
    tunnel = await _off_loop(_load_tunnel)
    if getattr(tunnel, "relay_viewer_enabled", False) is not True:
        return "", "", ""
    url, ref, domain = (
        value.strip() if isinstance(value, str) else ""
        for value in (
            getattr(tunnel, "relay_viewer_cps_url", ""),
            getattr(tunnel, "relay_viewer_credential", ""),
            getattr(tunnel, "relay_viewer_relay_domain", ""),
        )
    )
    return url, ref, domain if url else ""


def _control_plane(cps_url: str, profile_arn: str, ref: str = "") -> str:
    """*cps_url* when it is set, else the built-in control plane for the sign-in's region.

    The built-in hosts are the ones sign-in already sends this bearer to. With no
    profile (the test credential, a Builder ID sign-in) or a value that is not a
    profile ARN, it is the table's us-east-1 host, as sign-in does. An override
    is used only when its host belongs to the profile's partition. An explicit
    credential with a refused override stops rather than reaching another host.
    """
    from kiro_crew import kiro_cps_hosts
    from kiro_crew.auth.login.control_plane import (
        ControlPlaneError,
        control_plane_url,
        profile_region,
    )

    try:
        region = profile_region(profile_arn) if profile_arn else ""
    except ControlPlaneError:
        region = ""
    if cps_url and kiro_cps_hosts.cps_url_matches_region(cps_url, region):
        return cps_url
    if cps_url and ref:
        from kiro_crew.relay_viewer import cps

        raise cps.CpsRefused(cps.NOT_SET_UP, "the control plane does not match the credential")
    return control_plane_url(region)


def _may_force(identity: str) -> bool:
    """One forced refresh per sign-in identity per process every cooldown, recorded here."""
    now = time.monotonic()
    last = _FORCED_AT.get(identity)
    if last is not None and now - last < FORCE_COOLDOWN_SECONDS:
        return False
    _FORCED_AT[identity] = now
    return True


async def _bearer(ref: str, rejected: str = "") -> tuple[str, str, str]:
    """``(credential, token_type, profile_arn)`` CPS is called with. Raises :class:`cps.CpsRefused`.

    *token_type* is ``EXTERNAL_IDP`` for an external IdP sign-in, else empty (the
    test credential and every other sign-in send no ``TokenType``). *profile_arn*
    is the profile the sign-in stored, else empty (the test credential, and a
    sign-in with no profile of its own such as Builder ID).

    *rejected* is a sign-in CPS just answered 401. The vault is read again, and if it
    still holds that sign-in it is refreshed, at most once per cooldown. Inside the
    cooldown the re-read is answered as is, so the caller sees the same sign-in. A
    second 401 on the same sign-in waits for a refresh in flight and gets its result.
    """
    from kiro_crew.relay_viewer import cps

    if ref:
        from kiro_crew.relay_client.lease import LeaseCredentialError, read_lease_credential

        try:
            return await _off_loop(read_lease_credential, ref), "", ""
        except LeaseCredentialError:
            raise cps.CpsRefused(cps.NOT_SET_UP, "the relay viewer credential can't be read")
    from kiro_crew import workload_identity

    if workload_identity.active():
        # A workload host never reads, renews or sends a person's sign-in, so it
        # lists no Crews of a person (``workload_identity``).
        raise cps.CpsRefused(cps.SIGNED_OUT, "this Crew runs on its workload identity")
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.provider import KasAuthProvider, NotAuthenticated
    from kiro_crew.auth.refresh import RefreshBlocked, RefreshRejected

    try:
        # Inside the try: a pool whose first worker cannot start raises from its getter.
        provider = KasAuthProvider(
            default_token_store(), allow_env_api_key=False, executor=relay_viewer_executor()
        )
        token = await provider.current()
        if rejected and token.access_token == rejected:
            lock = _FORCE_LOCKS.get(token.identity)
            if lock is None:
                lock = _FORCE_LOCKS[token.identity] = asyncio.Lock()
            # Held across the re-read and the refresh only, never a CPS call.
            async with lock:
                token = await provider.current()
                if token.access_token == rejected and _may_force(token.identity):
                    logger.info("relay viewer: CPS refused the sign-in; refreshing it once")
                    token = await provider.current(rejected_access_token=rejected)
    except (NotAuthenticated, RefreshRejected, RefreshBlocked):
        raise cps.CpsRefused(cps.SIGNED_OUT, "sign in to Kiro to see your remote Crews")
    except Exception as exc:  # noqa: BLE001 - a transient refresh failure; type only, no message
        logger.info("relay viewer: sign-in refresh failed (%s)", type(exc).__name__)
        raise cps.CpsRefused(cps.UNREACHABLE, "your Kiro sign-in couldn't be refreshed")
    token_type = "EXTERNAL_IDP" if token.auth_method == "external_idp" else ""
    return token.access_token, token_type, token.profile_arn or ""


async def _with_sign_in(ref: str, call: Callable[[str, str, str], Awaitable[_T]]) -> _T:
    """``call(bearer, token_type, profile_arn)``, sent again once when CPS answers it 401.

    Only a 401 from a CPS call does this, once per request: the sign-in is read again
    (refreshed if CPS refused the stored one, see :func:`_bearer`) and *call* resent
    when it changed. An unchanged sign-in, or a second 401, stays ``SIGNED_OUT``. The
    test credential is never refreshed, so its 401 is final.
    """
    from kiro_crew.relay_viewer import cps

    bearer, token_type, profile_arn = await _bearer(ref)
    try:
        return await call(bearer, token_type, profile_arn)
    except cps.CpsRefused as exc:
        if exc.status != 401 or ref:
            raise
        refused = exc
    fresh, token_type, profile_arn = await _bearer(ref, rejected=bearer)
    if fresh == bearer:
        raise refused
    return await call(fresh, token_type, profile_arn)


async def _sign_in_marker(ref: str) -> Optional[str]:
    """A short, non-secret marker naming the Kiro sign-in, or ``None``.

    The desktop app closes its relay Crew windows when it changes (an account
    switch). Built only from the vault's identity fingerprint (allowlisted account
    claims plus the sign-in generation, no token or secret), under a fixed prefix
    so it can't be matched against that fingerprint. ``None`` with the test
    credential or an empty fingerprint. Never logged.
    """
    if ref:
        return None
    from kiro_crew import workload_identity

    if workload_identity.active():
        return None
    from kiro_crew.auth.bridge import vault_identity_fingerprint

    fingerprint = await _off_loop(vault_identity_fingerprint)
    if not fingerprint:
        return None
    return hashlib.sha256(b"relay-viewer-sign-in\n" + fingerprint.encode()).hexdigest()[:16]


def _entry(crew: cps.CrewEndpoint, unseen: bool = False) -> dict[str, Optional[str | int | bool]]:
    seen = crew.last_seen_at
    return {
        "endpointId": crew.endpoint_id,
        "name": crew.name,
        "crewType": crew.crew_type,
        "presence": crew.presence,
        "relayConnectionStatus": crew.relay_connection_status,
        "crewUrl": crew.crew_url,
        "lastSeenAt": None if seen is None else int(seen),
        # A team Crew announced to this person that they have not opened or seen
        # listed yet (``relay_viewer.crew_notices``).
        "unseen": unseen,
    }


async def _announce(request: web.Request, crews: tuple[cps.CrewEndpoint, ...]) -> frozenset[str]:
    """Ring the bell for team Crews new to this person; the IDs still unseen.

    Only a list read that succeeded gets here. Never raises: the list answers
    either way, and a failure here only means no note and no dot.
    """
    state = request.app.get("state")
    if state is None:
        return frozenset()
    from kiro_crew.relay_viewer import crew_notices

    try:
        new, unseen = await _off_loop(crew_notices.reconcile, crews)
        crew_notices.publish(state, new)
    except Exception:  # noqa: BLE001 - the notice must never fail the list
        logger.warning("relay viewer: could not announce new Crews", exc_info=True)
        return frozenset()
    return unseen


def _account(before: str, after: str, fields: dict[str, object]) -> Optional[dict[str, str]]:
    """``{accountType, startUrl?}`` for the account the list was read for, or ``None``.

    *before* and *after* are the vault fingerprints read either side of the list
    call, *fields* the identity fields of the *after* read. Kept only when both
    fingerprints are the same non-empty value (the credits reading's guard), so it
    can't name an account a sign-in replaced mid-call. ``None`` for an unlabelled
    slot. ``startUrl`` only for Identity Center, already capped by the vault read.
    No token, ARN, e-mail or fingerprint. Never logged.
    """
    account_type = fields.get("account_type")
    if not before or after != before or not isinstance(account_type, str) or not account_type:
        return None
    account = {"accountType": account_type}
    start_url = fields.get("start_url")
    if account_type == "IamIdentityCenter" and isinstance(start_url, str) and start_url:
        account["startUrl"] = start_url
    return account


def _own_endpoint_id() -> str:
    """The endpoint ID this Crew itself hosts under on the Kiro relay, or "".

    "" on a Crew that does not host, under an edition's own tunnel, and until this
    run's first lease answer.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    def _read() -> str:
        own = getattr(current_context().tunnel, "own_endpoint_id", None)
        return own() if own is not None else ""

    return safe_context_call(
        _read,
        fallback="",
        log_message="relay viewer: this Crew's own endpoint ID could not be read",
    )


def _log_crews(outcome: str) -> None:
    """Log a ``crews`` answer at INFO when it differs from the last one, else at DEBUG.

    The dashboard polls the list, so an unchanged answer would add the same INFO
    line on every poll. A new count or a new refusal code still logs once at INFO.
    """
    global _last_crews_outcome
    level = logging.DEBUG if outcome == _last_crews_outcome else logging.INFO
    _last_crews_outcome = outcome
    logger.log(level, "relay viewer: crews -> %s", outcome)


async def api_relay_viewer_crews(request: web.Request) -> web.Response:
    """GET /api/relay-viewer/crews: the remote Crews this person can open, with no token.

    The personal Crew this gateway hosts is this machine, not a remote one, so it
    is left out. The list read on another machine still names it.
    """
    settings = await _settings()
    if settings is None:
        return _off()
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
    from kiro_crew.relay_viewer import cps

    if published_relay_caller(request) is not None:
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, "relay_viewer.crews")
    if denied is not None:
        denied.headers.update(_NO_STORE)
        return denied
    from kiro_crew.dashboard.handlers.kiro_vault_identity import vault_identity_snapshot

    cps_url, ref, crew_domain = settings
    # The test credential names no vault account, so it gets no account field.
    before = "" if ref else (await vault_identity_snapshot())[0]
    try:
        crews = await _with_sign_in(
            ref,
            lambda bearer, token_type, profile_arn: cps.list_crew_endpoints(
                _control_plane(cps_url, profile_arn, ref),
                bearer,
                crew_domain=crew_domain,
                token_type=token_type,
                profile_arn=profile_arn,
            ),
        )
    except cps.CpsRefused as exc:
        _log_crews(exc.code)
        return _refused(exc)
    # Matched by endpoint ID alone: two machines can share a name. A Shared Crew's
    # own row stays, as its host's list always showed it.
    # shortcut: a list read before this run's first lease answer still names this
    # Crew until the next read; keep the ID in the data home if that shows.
    own = _own_endpoint_id()
    if own:
        crews = cps.CrewList(
            (c for c in crews if c.endpoint_id != own or c.crew_type != "PERSONAL"),
            crews.off_domain,
        )
    _log_crews(f"{len(crews)} listed")
    after = await vault_identity_snapshot() if before else None
    unseen = await _announce(request, crews)
    body: dict[str, Any] = {"crews": [_entry(c, c.endpoint_id in unseen) for c in crews]}
    if crews.off_domain:
        # Listed Crews the dev relay domain setting alone left out: the setting is
        # wrong for this relay, and the dashboard says so rather than showing none.
        body["offDomain"] = crews.off_domain
    account = _account(before, *after) if after else None
    if account is not None:
        body["account"] = account
    return _ok(body)


#: The most endpoint IDs one seen request may name, well above any real list.
_MAX_SEEN_IDS = 200


async def api_relay_viewer_crews_seen(request: web.Request) -> web.Response:
    """POST /api/relay-viewer/crews/seen: the person saw these Crews, so drop their dot.

    Body ``{"endpointIds": [...]}``. Owner-only like the list; an ID the state
    file does not hold is ignored, so the answer says nothing about which exist.
    """
    settings = await _settings()
    if settings is None:
        return _off()
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
    from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE
    from kiro_crew.relay_viewer import crew_notices

    if published_relay_caller(request) is not None:
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, "relay_viewer.crews_seen")
    if denied is not None:
        denied.headers.update(_NO_STORE)
        return denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    ids = body.get("endpointIds") if isinstance(body, dict) else None
    if (
        not isinstance(ids, list)
        or len(ids) > _MAX_SEEN_IDS
        or not all(isinstance(i, str) and ENDPOINT_ID_RE.match(i) for i in ids)
    ):
        return _error("endpointIds must be a list of Crew endpoint IDs.", "INVALID_REQUEST", 400)
    if not await _off_loop(crew_notices.mark_seen, ids):
        return _error("Couldn't save that these Crews were seen.", "NOT_SAVED", 503)
    return _ok({"ok": True})


async def api_relay_viewer_redact(request: web.Request) -> web.Response:
    """POST /api/relay-viewer/redact: a relay Crew's inbox reply, redacted as a peer's.

    The desktop app reads that Crew itself, so the reply never met the instance proxy's
    redactor. The body is ``{"reply": ...}`` and the answer is the same JSON through the
    same pass. Owner-only, and it stores nothing.
    """
    if await _settings() is None:
        return _off()
    from kiro_crew.dashboard.handlers_instances_peer import (
        ProxyReplyUnredactable,
        _redact_peer_payload,
    )
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    if published_relay_caller(request) is not None:
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, "relay_viewer.redact")
    if denied is not None:
        denied.headers.update(_NO_STORE)
        return denied
    raw = (await request.read()).decode("utf-8", "replace")
    try:
        text = await asyncio.to_thread(lambda: _redact_peer_payload(raw))
    except ProxyReplyUnredactable:
        return _error("The Crew's reply could not be read.", "INVALID_REQUEST", 400)
    return web.Response(text=text, content_type="application/json", headers=_NO_STORE)


def _audit(
    request: web.Request,
    outcome: str,
    resources: str,
    operation: str = "relay_viewer.token",
    source: str = "local-bootstrap",
) -> None:
    try:
        from kiro_crew.sel import sel as _sel

        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation=operation,
            outcome=outcome,
            source=source,
            resources=resources,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _audit_browser_open(request: web.Request, outcome: str, resources: str) -> None:
    """One SEL row per browser-open decision; it names the Crew, never a ``sid``."""
    _audit(request, outcome, resources, "relay_viewer.browser_open", "dashboard")


async def _local_main_refusal(request: web.Request) -> Optional[web.Response]:
    """The ``/api/token/local`` admission, minus app backends. ``None`` admits."""
    if not is_loopback(request.remote or "") and not _unix_peer_is_self(request):
        _audit(request, "denied", "non-loopback")
        return _error("loopback only", "loopback_only", 403)
    expected = request.app.get("local_secret", "")
    if not expected:
        return _error("not available", "not_available", 503)
    provided = request.headers.get("X-Local-Secret", "")
    if not provided or not _ct_eq(expected, provided):
        _audit(request, "denied", "invalid-secret")
        return _error("invalid secret", "invalid_secret", 403)
    from kiro_crew.member_memory_auth import local_owner_bootstrap_provenance

    provenance = await asyncio.get_running_loop().run_in_executor(
        local_auth_executor(), local_owner_bootstrap_provenance, request
    )
    # Only the desktop app's own main process needs this, never an app backend.
    if provenance is None or provenance.app:
        _audit(request, "denied", "unverified-owner-process")
        return _error("This process isn't the desktop app.", "member_owner_token_refused", 403)
    return None


async def _mint_checked(
    settings: tuple[str, str, str], endpoint_id: str, expected: Optional[str]
) -> tuple[cps.CrewEndpoint, cps.CrewAccessToken, Optional[str]]:
    """List, then mint a token for *endpoint_id*, under the sign-in *expected* names.

    Answers ``(crew, grant, marker)``; raises :class:`cps.CpsRefused`. *expected* is
    the marker a page was opened under (``None`` for a first open). Shared by the
    desktop's token route and the browser's open route, so both refuse the same.
    """
    from kiro_crew.relay_viewer import cps

    cps_url, ref, crew_domain = settings

    async def _list_then_mint(
        bearer: str, token_type: str, profile_arn: str
    ) -> tuple[cps.CrewEndpoint, cps.CrewAccessToken]:
        # Listed again on each call because the list is the only source of the
        # Crew's URL (and its domain check), so the URL is the one CPS gives now.
        url = _control_plane(cps_url, profile_arn, ref)
        crew = next(
            (
                c
                for c in await cps.list_crew_endpoints(
                    url,
                    bearer,
                    crew_domain=crew_domain,
                    token_type=token_type,
                    profile_arn=profile_arn,
                )
                if c.endpoint_id == endpoint_id
            ),
            None,
        )
        if crew is None:
            raise cps.CpsRefused(cps.CREW_ACCESS_NOT_GRANTED, "this Crew isn't in your list")
        # CPS needs the sign-in's profile to tell which account is asking, for a team
        # Crew as much as a personal one: a mint that names no profile is refused with
        # ValidationException "profileArn is required for this operation when signed in
        # as a person". ListCrewEndpoints sends it for the same reason. A sign-in with
        # no profile of its own (Builder ID) has none to send.
        if not profile_arn:
            logger.info("relay viewer: the sign-in has no profile; CPS may refuse this mint")
        grant = await cps.create_crew_access_token(
            url, bearer, endpoint_id, token_type=token_type, profile_arn=profile_arn
        )
        return crew, grant

    # The marker is read before and after the whole sign-in and mint (the 401
    # resend included). Every sign-in writes a new generation, so a switch at any
    # point in between changes it, and a grant minted under an account the marker
    # can't name is never sent. A window's own marker is checked before CPS is
    # called, so a switch to an account without this Crew is SIGN_IN_CHANGED, not
    # CREW_ACCESS_NOT_GRANTED.
    def _changed() -> cps.CpsRefused:
        return cps.CpsRefused(
            SIGN_IN_CHANGED, "your Kiro sign-in changed since this Crew window opened"
        )

    def _straddled() -> cps.CpsRefused:
        return cps.CpsRefused(
            cps.UNREACHABLE, "your Kiro sign-in changed while this Crew was opening, try again"
        )

    before = await _sign_in_marker(ref)
    # (a) An empty read can't tell, so it skips this (b): a sign-out then
    # answers SIGNED_OUT from the bearer read.
    if expected and before is not None and before != expected:
        raise _changed()
    try:
        crew, grant = await _with_sign_in(ref, _list_then_mint)
    except cps.CpsRefused as exc:
        # (c) A switch that landed after the first read, refused by the new
        # account's CPS answer.
        if expected and exc.code != cps.SIGNED_OUT:
            now = await _sign_in_marker(ref)
            if now is not None and now != expected:
                raise _changed() from None
        raise
    marker = await _sign_in_marker(ref)
    # (d) A window's renewal needs its own marker back; a first open needs
    # the two reads to agree.
    if expected:
        if marker is None:
            raise _straddled()
        if marker != expected:
            raise _changed()
    elif marker != before:
        raise _straddled()
    return crew, grant, marker


async def api_relay_viewer_token(request: web.Request) -> web.Response:
    """POST /api/relay-viewer/token: an access token for one Crew, for main only."""
    refusal = await _local_main_refusal(request)
    if refusal is not None:
        return refusal
    settings = await _settings()
    if settings is None:
        return _off()
    from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE
    from kiro_crew.relay_viewer import cps

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any unreadable body is the same bad request
        body = None
    endpoint_id = body.get("endpointId") if isinstance(body, dict) else None
    if not isinstance(endpoint_id, str) or not ENDPOINT_ID_RE.match(endpoint_id):
        return _refused(cps.CpsRefused(cps.INVALID_REQUEST, "not a Crew endpoint ID"))
    # The sign-in marker the window was opened under; none on a first open.
    expected = body.get("signInMarker")
    if expected is not None and not (
        isinstance(expected, str) and len(expected) == 16 and set(expected) <= _HEX
    ):
        return _refused(cps.CpsRefused(cps.INVALID_REQUEST, "not a sign-in marker"))
    try:
        crew, grant, marker = await _mint_checked(settings, endpoint_id, expected)
    except cps.CpsRefused as exc:
        logger.info("relay viewer: mint %s -> %s", endpoint_id, exc.code)
        _audit(request, "denied", f"{endpoint_id} {exc.code}")
        return _refused(exc)
    logger.info("relay viewer: mint %s -> done", endpoint_id)
    _audit(request, "success", endpoint_id)
    # No dev relay domain: pin the window to the exact host the control plane listed for
    # this Crew. The list kept only https://<endpointId>.<host> with no port.
    crew_domain = settings[2]
    relay_domain = crew_domain or (urlsplit(crew.crew_url).hostname or "")[len(endpoint_id) + 1 :]
    return _ok(
        {
            "accessToken": grant.access_token,
            "expiresAt": grant.expires_at,
            "renewInSeconds": grant.renew_in_seconds,
            "serverDate": grant.server_date,
            "crewUrl": crew.crew_url,
            # The desktop app sends the token only to exactly
            # https://<endpointId>.<relayDomain>.
            "relayDomain": relay_domain,
            "name": crew.name,
            "signInMarker": marker,
        }
    )


def _expires_in(grant: cps.CrewAccessToken) -> float:
    """Seconds until *grant* ends, on the control plane's clock when it sent one."""
    now = grant.server_date if grant.server_date is not None else time.time()
    return max(0.0, grant.expires_at - now)


def _renew_in(grant: cps.CrewAccessToken) -> float:
    """Seconds until *grant* should be renewed: the control plane's, else a minute before it ends."""
    if grant.renew_in_seconds is not None and grant.renew_in_seconds > 0:
        return float(grant.renew_in_seconds)
    now = grant.server_date if grant.server_date is not None else time.time()
    return max(0.0, grant.expires_at - now - 60.0)


async def api_relay_viewer_browser_open(request: web.Request) -> web.Response:
    """POST /api/relay-viewer/browser-open: open one Crew in a browser tab.

    For a dashboard with no desktop shell. Owner-only, straight from this machine,
    never through the relay. Mints as ``/token`` does, keeps the grant in the
    gateway (``relay_viewer.browser_origin``) and answers only the tab's URL, an
    origin of its own for this one open. No token or marker is in the answer.
    """
    settings = await _settings()
    if settings is None:
        _audit_browser_open(request, "denied", OFF_CODE)
        return _off()
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
    from kiro_crew.dashboard.origin import _split_authority, is_direct_local_request
    from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE
    from kiro_crew.relay_viewer import browser_origin, cps

    if published_relay_caller(request) is not None:
        _audit_browser_open(request, "denied", "relay_local_credential")
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, "relay_viewer.browser_open")
    if denied is not None:
        denied.headers.update(_NO_STORE)
        return denied
    # The tab's name resolves to the browser's own loopback, so only a browser on
    # this machine reaches it (an ssh -L forward on a served port included).
    if not is_direct_local_request(request):
        _audit_browser_open(request, "denied", "BROWSER_NOT_LOCAL")
        return _error(
            "Open this Crew from a browser on the machine that runs this Crew.",
            "BROWSER_NOT_LOCAL",
            403,
        )
    from kiro_crew.apps.app_web_origin import _served_ports, dashboard_loopback_origins

    # The tab is served only on a dashboard port, so refuse a forward on another
    # one here, before any mint, rather than open a tab that cannot load.
    parts = _split_authority(request.headers.get("Host", ""))
    port = parts[1] if parts is not None else ""
    served = _served_ports(dashboard_loopback_origins(request.app.get("allowed_origins") or ()))
    if (port[1:] or "80") not in served:
        _audit_browser_open(request, "denied", "BROWSER_PORT_NOT_SERVED")
        return _error(
            "This port is not one the dashboard serves: forward the dashboard's own port,"
            " or list this one in KIROCREW_ALLOWED_LOOPBACK_PORTS.",
            "BROWSER_PORT_NOT_SERVED",
            403,
        )
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any unreadable body is the same bad request
        body = None
    endpoint_id = body.get("endpointId") if isinstance(body, dict) else None
    if not isinstance(endpoint_id, str) or not ENDPOINT_ID_RE.match(endpoint_id):
        _audit_browser_open(request, "denied", cps.INVALID_REQUEST)
        return _refused(cps.CpsRefused(cps.INVALID_REQUEST, "not a Crew endpoint ID"))
    at = browser_origin.epoch()
    try:
        crew, grant, marker = await _mint_checked(settings, endpoint_id, None)
    except cps.CpsRefused as exc:
        logger.info("relay viewer: browser open %s -> %s", endpoint_id, exc.code)
        _audit_browser_open(request, "denied", f"{endpoint_id} {exc.code}")
        return _refused(exc)
    ref = settings[1]

    async def renew(expected: Optional[str]) -> tuple[str, float, float, Optional[str]]:
        # Read again: the viewer turned off since the open ends it.
        current = await _settings()
        if current is None:
            raise cps.CpsRefused(cps.NOT_SET_UP, "the relay viewer is turned off")
        _crew, fresh, now = await _mint_checked(current, endpoint_id, expected)
        return fresh.access_token, _renew_in(fresh), _expires_in(fresh), now

    async def marker_now() -> Optional[str]:
        return await _sign_in_marker(ref)

    sid = browser_origin.register(
        at,
        endpoint_id,
        crew.crew_url,
        grant.access_token,
        _renew_in(grant),
        _expires_in(grant),
        marker,
        renew,
        marker_now,
    )
    if sid is None:
        logger.info("relay viewer: browser open %s -> closed while minting", endpoint_id)
        _audit_browser_open(request, "denied", f"{endpoint_id} {cps.SIGNED_OUT}")
        return _refused(cps.CpsRefused(cps.SIGNED_OUT, "your Kiro sign-in changed, open it again"))
    logger.info("relay viewer: browser open %s -> done", endpoint_id)
    _audit_browser_open(request, "success", endpoint_id)
    return _ok({"url": f"http://{browser_origin.relay_host(sid)}{port}/"})
