"""Authenticated dashboard handlers for KAS-mode interactive login."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp
from aiohttp import web

from kiro_crew.auth.login.builder_id import (
    BuilderIdAuthError,
    OrganizationBlockedError,
    StartUrlRejectedError,
)
from kiro_crew.auth.login.device import DeviceAuthError
from kiro_crew.auth.login.external_idp import ExternalIdpAuthError
from kiro_crew.auth.login.external_idp_device import CodeSignInError
from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_CODE
from kiro_crew.auth.service import (
    InvalidExternalIdpInputError,
    InvalidRegionError,
    InvalidStartUrlError,
    KasLoginService,
    LoopbackUnavailableError,
    MissingStartUrlError,
    ProfileChoiceUnavailable,
    RegionNotServedError,
    SignedOutDuringLoginError,
    UnknownIdentityError,
    UnknownLoginError,
    UnknownProfileError,
)
from kiro_crew.auth.store import TokenStore, TokenStoreError
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import (
    is_host_owner_dashboard_request,
    is_owner_dashboard_request,
)
from kiro_crew.http_proxy import ProxyUnavailable
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _service(request: web.Request) -> KasLoginService | None:
    """Resolve the KAS login service, creating it lazily on first use.

    Deliberately NOT constructed at gateway boot: KAS mode is pre-integration, so
    an API-only launch must not pay its init on the socket-readiness path (the
    ``no-new-work-on-gateway-boot-path`` rule). The first KAS request builds it and
    stashes it on the app so later requests reuse it and shutdown can close it.
    A pre-seeded instance (e.g. a test) is honored as-is.
    """
    service = request.app.get("kas_login_service")
    if isinstance(service, KasLoginService):
        return service
    try:
        service = KasLoginService(TokenStore(data_home()))
    except Exception:
        logger.warning("could not construct KasLoginService", exc_info=True)
        return None
    request.app["kas_login_service"] = service
    return service


def _transport_failure(err: Exception) -> web.Response:
    """The coded 502 for a sign-in request that got no answer, naming an unusable proxy."""
    if isinstance(err, ProxyUnavailable):
        # ``proxy`` lets the card say it in the user's language: scheme, host and port only.
        return web.json_response(
            {"error": str(err), "code": "proxy_unsupported", "proxy": err.proxy}, status=502
        )
    return web.json_response(
        {"error": "Kiro auth service is unreachable.", "code": "auth_service_unreachable"},
        status=502,
    )


def _invalid_external_idp() -> web.Response:
    return web.json_response(
        {
            "error": "Enter a work e-mail domain or a Kiro start URL (https://...).",
            "code": "invalid_external_idp",
        },
        status=400,
    )


def _unavailable() -> web.Response:
    return web.json_response(
        {"error": "KAS login service unavailable.", "code": "kas_login_unavailable"},
        status=503,
    )


async def _require_owner(request: web.Request, operation: str) -> web.Response | None:
    """Refuse a non-owner caller on a Kiro sign-in route, mutation or status read.

    The KAS token store is a single machine-global Kiro credential, so a device
    login or logout replaces/deletes it for the whole gateway. Only the dashboard
    owner may drive those; anyone else gets an audited, coded refusal.
    Returns the refusal to short-circuit with, or None when the caller is owner.
    """
    if is_owner_dashboard_request(request):
        return None
    await _audit(request, operation, "denied", error="non-owner caller")
    # The caller is refused above. The shared tail only picks the label: 401
    # ``stale_session_reauth`` for a session signed before the owner was
    # configured, 403 ``owner_only`` for everyone else.
    return _owner_denial_response(request, "Only the dashboard owner can manage Kiro sign-in.")


async def _refuse_not_machine_owner(
    request: web.Request, operation: str, message: str
) -> web.Response:
    """The audited refusal of a caller who passed :func:`_require_owner` but is not the machine owner."""
    await _audit(request, operation, "denied", error="not the machine owner")
    return _owner_denial_response(request, message)


async def _refuse_profile_change(request: web.Request, operation: str) -> web.Response:
    """The audited refusal of a profile change by anyone but the machine owner.

    A Shared Crew teammate passes :func:`_require_owner`. Moving the owner's sign-in
    to another credit pool or Region stays the machine owner's, so the listing and
    the stored pick ask ``is_host_owner_dashboard_request`` as well.
    """
    return await _refuse_not_machine_owner(
        request, operation, "Only the machine owner can change the Kiro profile."
    )


async def _require_machine_owner(request: web.Request, operation: str) -> web.Response | None:
    """:func:`_require_owner`, then the machine owner alone, for a sign-in start or sign-out.

    Which account the Crew runs as, and so which credit pool and Region every
    session uses, is the machine owner's choice, as the profile change is: a
    Shared Crew teammate gets the audited ``403 owner_only`` before anything is
    started, read or removed.
    """
    denied = await _require_owner(request, operation)
    if denied is not None or is_host_owner_dashboard_request(request):
        return denied
    return await _refuse_not_machine_owner(
        request, operation, "Only the Crew's owner can sign this Crew in to Kiro or out of it."
    )


def _caller(request: web.Request) -> str:
    user = request.get("user", "")
    return str(user) if user else "dashboard-user"


async def _read_json(request: web.Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def _audit(request: web.Request, operation: str, outcome: str, error: str = "") -> None:
    """SEL-audit a login mutation; a broken audit sink must not break login itself."""

    def _log() -> None:
        sel().log_api_access(
            caller=_caller(request),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=request.path,
            error=error,
        )

    try:
        await asyncio.to_thread(_log)
    except Exception:
        logger.debug("Could not audit KAS login operation %s", operation, exc_info=True)


def _load_agent_config() -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().agent


def _company_sign_in() -> dict[str, str]:
    """What the company sign-in form starts filled in with (auth/company_sign_in.py)."""
    from kiro_crew.auth.company_sign_in import company_sign_in_default

    try:
        agent = _load_agent_config()
    except Exception:
        # An unreadable config still lets the edition default fill the form.
        logger.debug("could not read config for the company sign-in default", exc_info=True)
        agent = None
    return company_sign_in_default(agent)


def _local_agent_off_start_urls() -> list[str]:
    """Start URLs whose sign-in turns the local agent off (``crew_client`` preview)."""
    from kiro_crew.auth.login.endpoints import edition_idc_profiles

    return sorted(edition_idc_profiles())


def _sign_in_policy() -> Any:
    """The edition's sign-in policy (``lts_sign_in.LTS`` or ``OSS``)."""
    from kiro_crew import edition, lts_sign_in

    return lts_sign_in.LTS if edition.is_lts() else lts_sign_in.OSS


def _refuse_ineligible_provider(provider: str) -> web.Response | None:
    """A coded 400 when this edition's sign-in checks would refuse *provider*, else None.

    In an LTS build a Builder ID or social sign-in stored in the vault closes the
    gate (``lts_sign_in.provider_eligible``), so it is refused before it starts,
    as the sign-in-only gateway refuses it.
    """
    from kiro_crew import lts_sign_in

    if lts_sign_in.provider_eligible(provider, _sign_in_policy()):
        return None
    return web.json_response(
        {
            "error": "Sign in with your organisation's Company SSO.",
            "code": "organisation_sign_in_required",
        },
        status=400,
    )


async def api_kas_login_status(request: web.Request) -> web.Response:
    """GET /api/kas-login — auth state + the transport this install shape supports.

    ``company_sign_in`` carries the start URL and region the company SSO form
    starts with (both ``""`` when nothing supplies one). ``local_agent_off_start_urls``
    lists the start URLs an edition gives its own sign-in profile, so the form can
    say before sign-in that no local agent runs on them (``[]`` while the
    ``crew_client`` preview is off). Owner-gated like the poll and the cancel;
    starting a sign-in and signing out are the machine owner's.
    """
    denied = await _require_owner(request, "kas_login_status")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    try:
        body = await service.status()
        # The profile change is the machine owner's: a teammate's card offers none.
        if not is_host_owner_dashboard_request(request):
            body["can_change_profile"] = False
        body["company_sign_in"] = await asyncio.to_thread(_company_sign_in)
        body["local_agent_off_start_urls"] = await asyncio.to_thread(_local_agent_off_start_urls)
        body["organisation_only"] = _sign_in_policy().require_profile
        return web.json_response(body)
    except TokenStoreError as err:
        # A refused (e.g. linked) token-store directory is a coded storage
        # failure, not an anonymous 500.
        await _audit(request, "kas_login_status", "failed", error=str(err))
        return web.json_response(
            {"error": "Could not read the stored sign-in.", "code": "token_store_failed"},
            status=500,
        )


async def api_kas_login_begin_device(request: web.Request) -> web.Response:
    """POST /api/kas-login/device {provider, start_url?, region?} — start a device login.

    ``start_url`` and ``region`` apply to the ``idc`` provider (the company's IAM
    Identity Center portal). ``external_idp`` (a Work account) takes
    ``external_idp_domain`` or ``external_idp_start_url``, one of them required, and
    the optional ``region``. Other providers ignore them.
    """
    denied = await _require_machine_owner(request, "kas_login_begin_device")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    body = await _read_json(request)
    provider = str((body or {}).get("provider") or "")
    start_url = str((body or {}).get("start_url") or "")
    region = str((body or {}).get("region") or "")
    # The identity slot a signed-in user is switching away from; removed by the
    # service once THIS login's credential has landed, never before.
    replaces = str((body or {}).get("replaces") or "")
    if not provider:
        return web.json_response(
            {"error": "Missing 'provider'.", "code": "invalid_provider"}, status=400
        )
    refused = _refuse_ineligible_provider(provider)
    if refused is not None:
        return refused
    work_account = (
        {
            key: str((body or {}).get(key) or "")
            for key in ("external_idp_domain", "external_idp_start_url")
        }
        if provider == "external_idp"
        else {}
    )
    try:
        result = await service.begin_device(
            provider,
            start_url=start_url,
            region=region,
            replaces=replaces,
            **work_account,
        )
    except InvalidExternalIdpInputError:
        return _invalid_external_idp()
    except CodeSignInError as err:
        await _audit(request, "kas_login_begin_device", "failed", error=str(err))
        return web.json_response({"error": str(err), "code": err.code}, status=400)
    except UnknownIdentityError:
        return web.json_response(
            {"error": f"Unknown identity: {replaces}", "code": "invalid_identity"},
            status=400,
        )
    except SignedOutDuringLoginError:
        # The user signed out while this begin was in flight; the login was never
        # registered, so the card should start over from the signed-out chooser.
        return web.json_response(
            {
                "error": "Signed out while the sign-in was starting.",
                "code": "signed_out_during_login",
            },
            status=409,
        )
    except ValueError:
        return web.json_response(
            {"error": f"Unknown provider: {provider}", "code": "invalid_provider"},
            status=400,
        )
    except MissingStartUrlError:
        return web.json_response(
            {"error": "Company SSO requires a start URL.", "code": "missing_start_url"},
            status=400,
        )
    except RegionNotServedError as err:
        return web.json_response({"error": str(err), "code": "region_not_served"}, status=400)
    except InvalidRegionError:
        return web.json_response(
            {"error": "Not a valid AWS region name.", "code": "invalid_region"},
            status=400,
        )
    except InvalidStartUrlError as err:
        # `reason` names the broken rule so the form can say it in the user's language.
        return web.json_response(
            {"error": str(err), "code": "invalid_start_url", "reason": err.reason}, status=400
        )
    except OrganizationBlockedError as err:
        await _audit(request, "kas_login_begin_device", "failed", error=str(err))
        return web.json_response({"error": str(err), "code": ORGANIZATION_BLOCKED_CODE}, status=400)
    except StartUrlRejectedError as err:
        # AWS refused what the user typed (the URL or the region): a 400 the form
        # can fix, not an auth-service failure. A bare answer names neither field.
        await _audit(request, "kas_login_begin_device", "failed", error=str(err))
        if err.names_start_url:
            return web.json_response(
                {"error": str(err), "code": "invalid_start_url", "reason": "aws_rejected"},
                status=400,
            )
        return web.json_response(
            {"error": str(err), "code": "start_url_or_region_rejected"}, status=400
        )
    except (DeviceAuthError, BuilderIdAuthError, ExternalIdpAuthError) as err:
        await _audit(request, "kas_login_begin_device", "failed", error=str(err))
        return web.json_response(
            {"error": str(err), "code": "device_authorization_failed"}, status=502
        )
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        # Auth service offline / slow: return a coded 502, not an uncoded 500.
        await _audit(request, "kas_login_begin_device", "failed", error=str(err))
        return _transport_failure(err)
    await _audit(request, "kas_login_begin_device", "success")
    return web.json_response(result)


async def api_kas_login_begin_profile_choice(request: web.Request) -> web.Response:
    """POST /api/kas-login/profiles — offer the stored company sign-in its Kiro profiles again.

    Answers the poll's ``choose_profile`` body plus the ``login_id`` whose poll takes
    the pick (``profile_arn``) and whose cancel drops it. No device code is issued
    and nothing is stored here. A coded 409 says why no choice is offered.
    """
    denied = await _require_owner(request, "kas_login_begin_profile_choice")
    if denied is not None:
        return denied
    if not is_host_owner_dashboard_request(request):
        return await _refuse_profile_change(request, "kas_login_begin_profile_choice")
    service = _service(request)
    if service is None:
        return _unavailable()
    try:
        result = await service.begin_profile_choice()
    except ProfileChoiceUnavailable as err:
        return web.json_response({"error": str(err), "code": err.code}, status=409)
    except SignedOutDuringLoginError:
        return web.json_response(
            {
                "error": "Signed out while the profiles were being listed.",
                "code": "signed_out_during_login",
            },
            status=409,
        )
    except TokenStoreError as err:
        await _audit(request, "kas_login_begin_profile_choice", "failed", error=str(err))
        return web.json_response(
            {"error": "Could not read the stored sign-in.", "code": "token_store_failed"},
            status=500,
        )
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        await _audit(request, "kas_login_begin_profile_choice", "failed", error=str(err))
        return _transport_failure(err)
    await _audit(request, "kas_login_begin_profile_choice", "success")
    return web.json_response(result)


async def api_kas_login_poll(request: web.Request) -> web.Response:
    """POST /api/kas-login/poll {login_id, profile_arn?} — one non-blocking poll of a pending login.

    ``profile_arn`` picks a profile for a company sign-in that answered ``choose_profile``.
    """
    denied = await _require_owner(request, "kas_login_poll")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    body = await _read_json(request)
    login_id = str((body or {}).get("login_id") or "")
    if not login_id:
        return web.json_response(
            {"error": "Missing 'login_id'.", "code": "missing_login_id"}, status=400
        )
    profile_arn = (body or {}).get("profile_arn")
    # A profile change of the stored sign-in is saved by this poll, so it asks for
    # the machine owner as its listing does. A sign-in's own poll is not narrowed.
    if not is_host_owner_dashboard_request(request) and service.is_profile_change(login_id):
        return await _refuse_profile_change(request, "kas_login_poll")
    try:
        result = await service.poll_device(
            login_id, profile_arn if isinstance(profile_arn, str) else None
        )
    except UnknownLoginError:
        return web.json_response(
            {"error": "No pending login with that id.", "code": "unknown_login_id"},
            status=404,
        )
    except UnknownProfileError:
        return web.json_response(
            {"error": "That profile is not one this sign-in offered.", "code": "unknown_profile"},
            status=400,
        )
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        # Auth service offline / slow during a poll: coded 502, not an uncoded 500.
        await _audit(request, "kas_login_poll", "failed", error=str(err))
        return _transport_failure(err)
    if result.get("code") == "signed_out_during_login":
        # A sign-out landed (in this gateway or from `kirocrew kas logout` in a
        # shell) while this login was pending, so its credential was not
        # persisted. The same 409 the begin handlers answer for the in-flight
        # case: the card ends this sign-in and offers Start over, and never
        # restarts the provider on another transport as it would for a plain
        # terminal poll answer.
        return web.json_response(
            {
                "error": "Signed out while the sign-in was pending.",
                "code": "signed_out_during_login",
            },
            status=409,
        )
    if result.get("code") == "signed_in_during_login":
        # A profile pick, or the save of a browser sign-in, came after another sign-in
        # finished: that one is kept, and the card ends this sign-in the same way.
        return web.json_response(
            {
                "error": "Another sign-in finished while this one was waiting.",
                "code": "signed_in_during_login",
            },
            status=409,
        )
    # Only the authorized transition persists a credential — that is the state
    # change worth an audit line; a pending tick is just a read.
    if result.get("status") == "authorized":
        await _audit(request, "kas_login_authorized", "success")
        _close_browser_relay_crews()
    return web.json_response(result)


def _close_browser_relay_crews() -> None:
    """End every relay Crew open in a browser tab: they ran as the account that just left.

    Loaded only if an open was ever made, so a gateway that never relayed one in a
    browser imports nothing here.
    """
    import sys

    module = sys.modules.get("kiro_crew.relay_viewer.browser_origin")
    if module is not None:
        module.close_all()


async def api_kas_login_logout(request: web.Request) -> web.Response:
    """POST /api/kas-login/logout {identity} — sign out: delete that slot and every other stored one."""
    denied = await _require_machine_owner(request, "kas_login_logout")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    body = await _read_json(request)
    identity = str((body or {}).get("identity") or "")
    try:
        await service.logout(identity)
    except ValueError:
        return web.json_response(
            {"error": f"Unknown identity: {identity}", "code": "invalid_identity"},
            status=400,
        )
    except TokenStoreError as err:
        # Unwritable/corrupt vault store: coded 500, not a false success.
        await _audit(request, "kas_login_logout", "failed", error=str(err))
        return web.json_response(
            {"error": "Could not remove the stored sign-in.", "code": "logout_failed"},
            status=500,
        )
    await _audit(request, "kas_login_logout", "success")
    _close_browser_relay_crews()
    await _retire_runtimes_after_sign_out(request)
    return web.json_response({"ok": True})


async def _retire_runtimes_after_sign_out(
    request: web.Request,
    *,
    fingerprint: str = "",
    spare_children: bool = False,
    defer_sessions: bool = False,
) -> None:
    """Recycle running agents after sign-out or an effective sign-in change.

    Key saves pass the live fingerprint and spare children: no credential was
    removed, so in-flight work can finish. Kind switches defer sessions to their
    next turn even when their stamp matches. Sign-out and key removal keep the
    default sweep, which cancels children using the removed credential.

    A KAS process spawned with Crew as its auth owner holds the access token it was
    last handed in memory and keeps serving turns on it until the engine's next
    refresh -- up to the token's remaining lifetime -- even though the vault it came
    from is now empty. Deleting the entry alone therefore leaves the account live for
    that long. This is the same shape as an external ``kiro-cli logout`` against a
    running kiro-backed child, and it takes the same remedy: the identity-change
    sweep, which retires every idle member of ``backends_retired_by_host_logout()``
    (KAS included) and marks busy ones for retirement at their next turn. The
    replacement processes re-probe the vault and, finding nothing, spawn kiro-cli-
    owned. Kiro-backed children are recycled too: they never read the vault, so for
    them this is one idle respawn, which is the conservative side of the trade.

    Best-effort HERE, complete overall. This call is the prompt retirement of idle
    processes; it is not the only line of defence. The Crew vault participates in the
    gateway's identity fingerprint (``kiro_prerequisite._combine_identity_fingerprints``),
    so after the delete the fingerprint differs from the one the running children were
    reconciled against, and the pre-turn identity-change check
    (``chat_runner._retire_sessions_on_identity_change``) re-runs this same sweep
    before a child takes its next turn -- and keeps doing so until a sweep completes,
    because the baseline advances only on a complete one. A busy session marked
    ``retire_on_identity_change`` is evicted at its next turn boundary; a sweep that
    raised or came back incomplete is therefore retried, not forgotten. A failure here
    must not turn a true logout into a reported failure: the credential is already
    gone, so it is logged and left to that retry.
    """
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    retire = getattr(sessions, "retire_kiro_identity_sessions", None)
    if retire is None:
        return
    try:
        options = {"defer_sessions": True} if defer_sessions else {}
        retired, complete = await retire(
            fingerprint=fingerprint, spare_children=spare_children, **options
        )
    except Exception:
        logger.warning("post-sign-out runtime retirement failed", exc_info=True)
        return
    logger.info("post-sign-out runtime retirement: retired=%d complete=%s", len(retired), complete)


async def api_kas_login_begin_loopback(request: web.Request) -> web.Response:
    """POST /api/kas-login/loopback {provider, ...} — start a loopback (PKCE) sign-in.

    Returns the portal URL for the dashboard to open plus the polling handle. A
    coded 409 ``loopback_unavailable`` means "start the device flow instead": the
    install shape does not support loopback, every allowlisted port is busy, or AWS did
    not take what ``provider: idc`` sent (``start_url`` and an optional ``region``); its
    ``reason`` is ``code_only`` when that sign-in always takes a code. For
    ``provider: external_idp`` (the organization sign-in)
    the optional ``external_idp_domain``, ``external_idp_start_url`` and ``region``
    are the portal's lookup hints; the device flow needs one of the first two. The page asks the new listener for ``reach_check`` before it
    opens the URL, and takes the device flow when it gets no such answer.
    """
    denied = await _require_machine_owner(request, "kas_login_begin_loopback")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    body = await _read_json(request)
    provider = str((body or {}).get("provider") or "")
    replaces = str((body or {}).get("replaces") or "")
    domain = str((body or {}).get("external_idp_domain") or "")
    start_url = str((body or {}).get("external_idp_start_url") or "")
    region = str((body or {}).get("region") or "")
    if not provider:
        return web.json_response(
            {"error": "Missing 'provider'.", "code": "invalid_provider"}, status=400
        )
    refused = _refuse_ineligible_provider(provider)
    if refused is not None:
        return refused
    try:
        result = await service.begin_loopback(
            provider,
            replaces=replaces,
            start_url=str((body or {}).get("start_url") or ""),
            external_idp_domain=domain,
            external_idp_start_url=start_url,
            region=region,
            page_origin=request.headers.get("Origin", ""),
        )
    except InvalidExternalIdpInputError:
        return _invalid_external_idp()
    except RegionNotServedError as err:
        return web.json_response({"error": str(err), "code": "region_not_served"}, status=400)
    except InvalidRegionError:
        return web.json_response(
            {"error": "Not a valid AWS region name.", "code": "invalid_region"},
            status=400,
        )
    except UnknownIdentityError:
        return web.json_response(
            {"error": f"Unknown identity: {replaces}", "code": "invalid_identity"},
            status=400,
        )
    except SignedOutDuringLoginError:
        # The user signed out while this begin was in flight; the login was never
        # registered, so the card should start over from the signed-out chooser.
        return web.json_response(
            {
                "error": "Signed out while the sign-in was starting.",
                "code": "signed_out_during_login",
            },
            status=409,
        )
    except ValueError:
        return web.json_response(
            {"error": f"Unknown provider: {provider}", "code": "invalid_provider"},
            status=400,
        )
    except OrganizationBlockedError as err:
        await _audit(request, "kas_login_begin_loopback", "failed", error=str(err))
        return web.json_response({"error": str(err), "code": ORGANIZATION_BLOCKED_CODE}, status=400)
    except LoopbackUnavailableError as err:
        await _audit(request, "kas_login_begin_loopback", "failed", error=str(err))
        return web.json_response(
            {
                "error": "Loopback sign-in is not available here.",
                "code": "loopback_unavailable",
                "reason": err.reason,
            },
            status=409,
        )
    await _audit(request, "kas_login_begin_loopback", "success")
    return web.json_response(result)


async def api_kas_login_cancel(request: web.Request) -> web.Response:
    """POST /api/kas-login/cancel {login_id} — abandon a pending sign-in.

    Releases a loopback listener's callback port immediately instead of at its
    deadline. Idempotent, so the dashboard can call it on every start-over path.
    """
    denied = await _require_owner(request, "kas_login_cancel")
    if denied is not None:
        return denied
    service = _service(request)
    if service is None:
        return _unavailable()
    body = await _read_json(request)
    login_id = str((body or {}).get("login_id") or "")
    if not login_id:
        return web.json_response(
            {"error": "Missing 'login_id'.", "code": "missing_login_id"}, status=400
        )
    await service.cancel(login_id)
    return web.json_response({"ok": True})
