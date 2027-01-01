"""Paid-AWS-service consent REST API — the confirmation surface.

``GET    /api/aws/consent?service=<id>``  what would be billed, and whether confirmed
``POST   /api/aws/consent``               record the operator's confirmation
``DELETE /api/aws/consent?service=<id>``  withdraw it

This handler is the operator's own out-of-band control surface, and being the
only writer of the grant is what makes "the agent cannot consent to spending the
operator's money" true: the grant lives on the keystone floor, which the agent
can neither read nor write, and this handler opens that path directly rather than
through the agent tool gate. There is no CLI verb that records a grant.

The GET is deliberately the side that performs the ``sts:GetCallerIdentity``
probe. It is free, non-mutating, and it is the whole point of the surface --
showing the operator the account, region and credential source BEFORE they
agree. It is also where account drift is caught: if a grant was recorded for one
account and the profile now resolves to another, the probe revokes the stale
grant here, so the next synthesis refuses and the operator is asked again.

Blocking work is offloaded. The keystone read/write touches the filesystem and
the identity probe spawns the AWS CLI, so neither may run on the event loop. Nor
may the refusal audit: its security-event-log write also initialises the log on
first use, so a large or corrupt tail would make one refused request stall the
requests behind it and the heartbeat.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import threading

from aiohttp import web

from kiro_crew import aws_consent
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import (
    is_owner_dashboard_request,
)

logger = logging.getLogger(__name__)

#: Machine-readable error codes, per the dashboard error-code contract
#: (``test/test_error_code_contract.py``): a client must be able to branch on the
#: failure without parsing English prose.
_CODE_UNKNOWN_SERVICE = "unknown_aws_service"
_CODE_INVALID_JSON = "invalid_json"
_CODE_IDENTITY_UNRESOLVED = "aws_identity_unresolved"
_CODE_STALE_CONFIRMATION = "aws_consent_stale_confirmation"
_CODE_OWNER_REQUIRED = "dashboard_owner_required"
_CODE_INVALID_TARGET = "aws_consent_invalid_target"


async def _deny_non_owner(request: web.Request, operation: str) -> web.Response | None:
    """Refuse anyone but the dashboard OWNER on every consent endpoint.

    Confirming a charge spends the owner's money, so it is an owner action --
    narrower than "authenticated" and narrower than "not an app". Two callers had
    to be shut out, and only the second is obvious:

    * an APP token: an app declaring the ``/api/aws/consent`` permission would
      otherwise mint a grant with no human in the loop -- the keystone stops the
      agent WRITING the file and the CLI verb was removed, so this was the same
      door's third key.
    * an allowed MESSAGING user: a Slack allow-listed non-owner who runs
      ``!dashboard`` authenticates with ``app == ""``, so an app-only check let
      them through to authorize spending in the OWNER's AWS account.

    ``is_owner_dashboard_request`` already encodes exactly that rule (app must be
    present and empty, caller must equal ``owner_id`` or be a local-owner
    subject), so it is reused rather than re-derived -- the same reason
    ``ask_question`` and ``mcp_apps`` reuse it. Reads are refused too: the GET
    names the account id and caller ARN that a keystone read is fenced from.
    """
    if is_owner_dashboard_request(request):
        return None
    claim = request.get("app")
    # Names the calling APP, never a credential -- worded to say so plainly, since
    # "token" in a logger literal reads as a possible secret to the SAST rule.
    logger.warning(
        "refused %s: confirming AWS charges is a dashboard owner action (app=%s)",
        operation,
        claim,
    )
    # Off the event loop. ``audit_decision`` writes the security event log, and
    # the first write on a fresh gateway also initialises it, so a large or
    # corrupt log tail would make one refused request stall the requests behind
    # it and the heartbeat. The app claim lands as the row's ``metadata.app``, so
    # a refused app's row names it, as the shared owner gate's row does; a
    # dashboard session's ``""`` and an internal caller's absent claim add no key.
    await asyncio.to_thread(
        aws_consent.audit_decision,
        "*",
        outcome="denied",
        detail=f"{operation}: non-owner caller refused",
        app=claim if isinstance(claim, str) else "",
    )
    # Deny decision made above; only the response label changes for a signed
    # pre-owner bootstrap subject (see stale_owner_session_response).
    return _owner_denial_response(request, "dashboard owner required", _CODE_OWNER_REQUIRED)


def _requested_service(request: web.Request) -> str | None:
    """The ``service`` query parameter, or None when it is not a gated one."""
    service = (request.rel_url.query.get("service") or "").strip()
    return service if service in aws_consent.GATED_SERVICES else None


async def _effective_target(
    service: str, requested: tuple[str, str] | None = None
) -> tuple[str, str]:
    """The (profile, region) that ``service`` would actually use right now.

    Read from live config rather than taken from the request, so a confirmation
    can only ever be recorded against the settings the code will really use. A
    client-supplied profile/region would let the confirmation and the request
    disagree -- the operator would be shown one account and bill another.

    ``SERVICE_BEDROCK_KB`` is the one exception, and it inverts the reasoning
    rather than weakening it: a Bedrock KB source's target exists only in the
    add-source form until the source is saved, and saving REQUIRES the grant
    (validate_config refuses first), so there is no config to read yet. The
    requested target is therefore accepted -- but the account shown is probed
    fresh from THAT target, the POST 409s unless the echo matches, and
    ``is_granted`` demands exact (profile, region) equality at every gated
    call, so a grant recorded for a target no source uses can never authorize
    anything. Shown-vs-billed cannot diverge; a wrong grant is merely inert.
    With no requested target there is nothing to confirm: the empty target
    resolves to an unusable probe and the card renders nothing grantable.
    """
    if service == aws_consent.SERVICE_BEDROCK_KB:
        return requested if requested is not None else ("", "")

    if service == aws_consent.SERVICE_BEDROCK_VOICE:
        # Its target is the grant's own, and the one shown while there is none starts from the
        # profile the person already uses for Amazon Transcribe.
        if requested is not None:
            return requested
        grant = await asyncio.to_thread(aws_consent.read_grant, service)
        if grant is not None:
            return grant.profile, grant.region
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.duplex_nova import REGIONS

        stt = (await asyncio.to_thread(KiroCrewConfig.load)).stt
        region = stt.transcribe_region
        return stt.transcribe_profile, region if region in REGIONS else REGIONS[0]

    if service == aws_consent.SERVICE_POLLY:
        from kiro_crew.slack.handler import _vc

        return _vc.aws_profile, _vc.region

    if service in (aws_consent.SERVICE_S3, aws_consent.SERVICE_COST_EXPLORER):
        # An app's paid services run against a HEALTHY key of the account the
        # deploy profile registry's default entry names, chosen by the app's
        # account policy — the same resolution the app uses for
        # the call itself, so the confirmation names the key that would really
        # bill. That resolver also owns the degraded answer (name the registry
        # default so the card can say why nothing is authorizable) and the
        # redaction both branches need, which is why this handler reads the
        # registry through it rather than beside it.
        #
        # Reading the registry default DIRECTLY is not equivalent, though it
        # looks it: the operation filters to healthy keys and prefers the
        # default only AMONG those. A default key that does not resolve would
        # bind the card to a key with no account while every operation runs fine
        # under the account's healthy sibling — and since ``Confirm and enable``
        # requires a resolved account, that state cannot be confirmed at all: a
        # working account with no way to grant it consent. Going through the one
        # policy function is what keeps the card and the call from drifting.
        #
        # Cost: that resolution reads the app's account snapshot, which probes
        # every registered key when cold. It is amortized rather than added --
        # the snapshot is five-minute cached and the only surface rendering these
        # two cards loads it first anyway -- and paying it is the point, since
        # health is exactly what a registry-only read cannot see.
        #
        # That policy is an app's, asked through the
        # ``aws_account_policy`` seam so core never imports the app. With no app
        # providing it the answer is the empty profile below, the same one a
        # failed resolution degrades to.
        from kiro_crew.apps import seams
        from kiro_crew.deploy import profiles as deploy_profiles

        policy = seams.aws_account_policy()
        try:
            resolved = await policy.resolve_consent_target() if policy is not None else None
        except Exception:
            # That resolution probes the whole registry through the AWS CLI. A
            # failure there must not take the consent surface down with it, so
            # it degrades to the empty profile below.
            logger.warning(
                "could not resolve a key for %s; naming the provider default chain",
                service,
                exc_info=True,
            )
            resolved = None
        if resolved is not None:
            return resolved
        # No registered profile resolves to the empty profile (the CLI default
        # chain), which the card labels explicitly rather than hiding. Both
        # values here are constants, so nothing agent-authored reaches the
        # response on this branch.
        return "", deploy_profiles.DEFAULT_REGION

    from kiro_crew.config.loader import KiroCrewConfig

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return cfg.stt.transcribe_profile, cfg.stt.transcribe_region


class _TargetConflict(Exception):
    """Internal: carries the held-target rendering out of the locked write."""

    def __init__(self, held: str) -> None:
        super().__init__(held)
        self.held = held


class _Superseded(Exception):
    """Internal: the live conversation's account was confirmed or withdrawn once more meanwhile."""


#: How often that was asked for, counted on the event loop. AWS can answer an older confirmation
#: last, and it must not bring the account back that the person left.
_voice_asks = 0
#: Held by the worker over that comparison and its write, and over a withdrawal: one is through
#: before the other begins.
_VOICE_WRITE_LOCK = threading.Lock()


def _ask_for_voice() -> int:
    global _voice_asks
    _voice_asks += 1
    return _voice_asks


def _withdraw(service: str) -> bool:
    with _VOICE_WRITE_LOCK:
        return aws_consent.revoke(service)


class _TargetLookupFailed(Exception):
    """Internal: the one-account lookup itself failed inside the locked write.

    The connector's ``TargetLookupError`` is translated into this in the worker
    thread, so the handler never names the connector module on the event loop:
    that module imports boto3 at the top level, several hundred milliseconds of
    synchronous import on a process that has not used Bedrock yet, and it would
    be paid by every consent POST, Polly and Transcribe included.
    """


def _registered_bedrock_kb_target_mismatch(
    request: web.Request, profile: str, region: str
) -> str | None:
    """Delegates to the connector's shared one-account compare.

    Sync -- callers run it under the target-change lock via
    ``asyncio.to_thread``. An ABSENT store (knowledge subsystem off) means no
    sources can exist, so None; a FAILING lookup propagates
    ``TargetLookupError`` and the caller refuses (fail closed).
    """
    from kiro_crew.knowledge.connectors.bedrock_kb import registered_target_mismatch

    state = request.app.get("state")
    store = getattr(state, "knowledge_store", None) if state is not None else None
    if store is None:
        return None
    return registered_target_mismatch(store, profile, region)


def _requested_target_from_query(request: web.Request, service: str) -> tuple[str, str] | None:
    """Explicit (profile, region) query params -- honored for the form-targeted services only."""
    if service not in aws_consent.REQUEST_TARGET_SERVICES:
        return None
    profile = (request.rel_url.query.get("profile") or "").strip()
    region = (request.rel_url.query.get("region") or "").strip()
    if not region:
        return None
    return profile, region


def _requested_target_from_body(body: dict, service: str) -> tuple[str, str] | None:
    """Explicit (profile, region) body fields -- honored for the form-targeted services only."""
    if service not in aws_consent.REQUEST_TARGET_SERVICES:
        return None
    profile = str(body.get("targetProfile") or "").strip()
    region = str(body.get("targetRegion") or "").strip()
    if not region:
        return None
    return profile, region


def _grant_payload(grant: aws_consent.Grant | None) -> dict[str, object] | None:
    return grant.to_dict() if grant is not None else None


async def api_aws_consent_get(request: web.Request) -> web.Response:
    """GET /api/aws/consent — what this service would bill, and its consent."""
    denied = await _deny_non_owner(request, "aws_consent.read")
    if denied:
        return denied
    service = _requested_service(request)
    if service is None:
        return web.json_response(
            {"error": "unknown service", "code": _CODE_UNKNOWN_SERVICE}, status=400
        )

    profile, region = await _effective_target(
        service, requested=_requested_target_from_query(request, service)
    )
    # Form-targeted services: capture the grant BEFORE the probe. Its target comes
    # from the request, so the owner can record a replacement grant while the
    # probe (a multi-second suspension) runs, and drift evidence gathered
    # during it is about the grant that existed when it started.
    # reconcile_drift is pinned to this grant's id, so a replacement recorded
    # mid-probe -- even one for the SAME target -- is never judged by its
    # predecessor's evidence. The other services' targets come from live
    # config, so their drift check is not pinned to a grant.
    pre_probe = None
    if service in aws_consent.REQUEST_TARGET_SERVICES:
        pre_probe = await asyncio.to_thread(aws_consent.read_grant, service)
    # ``fresh``: the person pressed Retry, after a sign-in say, and the last answer is what they
    # retry. Only the owner gets this far, and only the one free call is made.
    fresh = request.rel_url.query.get("fresh") == "1"
    if service == aws_consent.SERVICE_BEDROCK_VOICE and not profile:
        # It never runs on the ambient sign-in, so whose that is is not asked.
        identity = aws_consent.Identity(ok=False)
    else:
        identity = await aws_consent.probe_identity(profile, region, use_cache=not fresh)

    # Drift check BEFORE reading the grant back, so a revoked-as-stale grant is
    # reported as absent in this same response instead of one request later.
    if service in (aws_consent.SERVICE_S3, aws_consent.SERVICE_COST_EXPLORER):
        # With no app to name the account's key the target is the default credential
        # chain, whose account says nothing about a grant for a named profile.
        drifted = await asyncio.to_thread(
            aws_consent.reconcile_drift,
            service,
            identity,
            probed_profile=profile,
            probed_region=region,
        )
    elif service not in aws_consent.REQUEST_TARGET_SERVICES:
        drifted = await asyncio.to_thread(aws_consent.reconcile_drift, service, identity)
    elif pre_probe is not None:
        # The probed target is passed through so reconcile_drift only judges a
        # grant for THAT target -- checked inside reconcile's own read, because
        # a handler-side pre-check and reconcile's read are two reads with a
        # gap a concurrent grant POST can land in.
        drifted = await asyncio.to_thread(
            aws_consent.reconcile_drift,
            service,
            identity,
            probed_profile=profile,
            probed_region=region,
            expected_grant_id=pre_probe.grant_id,
        )
    else:
        drifted = False
    grant = await asyncio.to_thread(aws_consent.read_grant, service)
    granted, reason = await asyncio.to_thread(
        aws_consent.is_granted, service, profile=profile, region=region
    )

    return web.json_response(
        {
            "service": service,
            "serviceLabel": aws_consent.SERVICE_LABELS[service],
            "profile": profile,
            "credentialSource": aws_consent.credential_source(profile),
            "region": region,
            "account": identity.account,
            "arn": identity.arn,
            "identityResolved": identity.ok,
            "identityDetail": identity.detail,
            "signIn": identity.sign_in,
            "granted": granted,
            "reason": reason,
            "revokedOnAccountChange": drifted,
            "grant": _grant_payload(grant),
        }
    )


async def api_aws_consent_post(request: web.Request) -> web.Response:
    """POST /api/aws/consent — record the operator's confirmation.

    The body must echo the profile, region and account the UI DISPLAYED, and all
    three must still match. Reading them from live config alone was not enough:
    the consent card and the provider fields are separate queries, so an operator
    could be shown account A, change the profile, and then confirm -- recording
    account B while A was still on screen. Confirming what you were shown is the
    whole point of this surface, so a mismatch is a 409 and the operator re-reads
    it (found in review).

    Also refuses when the account cannot be resolved. That is the issue's "if
    confirmation is unavailable, no request should be made" clause taken
    literally at the only place it can be honoured: a confirmation that cannot
    name the account it is confirming is not informed consent, so it is not
    recorded and the feature stays refused.
    """
    denied = await _deny_non_owner(request, "aws_consent.grant")
    if denied:
        return denied

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": _CODE_INVALID_JSON}, status=400)

    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": _CODE_INVALID_JSON}, status=400
        )
    raw_service = body.get("service")
    if not isinstance(raw_service, str):
        # ``{"service": []}`` would otherwise reach ``list.strip()`` and 500.
        return web.json_response(
            {"error": "unknown service", "code": _CODE_UNKNOWN_SERVICE}, status=400
        )
    service = raw_service.strip()
    if service not in aws_consent.GATED_SERVICES:
        return web.json_response(
            {"error": "unknown service", "code": _CODE_UNKNOWN_SERVICE}, status=400
        )
    # Before any wait below, so that a withdrawal made during one counts as the newer.
    voice_ask = _ask_for_voice() if service == aws_consent.SERVICE_BEDROCK_VOICE else None

    profile, region = await _effective_target(
        service, requested=_requested_target_from_body(body, service)
    )
    if service == aws_consent.SERVICE_BEDROCK_VOICE:
        from kiro_crew.duplex_nova import REGIONS

        # Named, never the ambient account; and only where the model is.
        if not profile or region not in REGIONS:
            return web.json_response(
                {
                    "error": "name an AWS profile and a region that has the model",
                    "code": _CODE_INVALID_TARGET,
                },
                status=400,
            )
    # Fresh probe, cache bypassed: the operator is agreeing to THIS account, so
    # the value recorded must not be one read from a window that opened earlier.
    identity = await aws_consent.probe_identity(profile, region, use_cache=False)
    if not identity.ok:
        return web.json_response(
            {
                "error": "The AWS account could not be resolved. Check the AWS CLI, profile and credentials on the machine running this gateway, then confirm again.",
                "code": _CODE_IDENTITY_UNRESOLVED,
                "identityDetail": identity.detail,
            },
            status=409,
        )

    shown = {
        "profile": str(body.get("expectedProfile", "")),
        "region": str(body.get("expectedRegion", "")),
        "account": str(body.get("expectedAccount", "")),
    }
    current = {"profile": profile, "region": region, "account": identity.account}
    if shown != current:
        return web.json_response(
            {
                "error": (
                    (
                        "The settings changed after they were shown. Review the account and "
                        "confirm again."
                    )
                ),
                "code": _CODE_STALE_CONFIRMATION,
                "shown": shown,
                "current": current,
            },
            status=409,
        )

    granted_at = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")

    def _record() -> "aws_consent.Grant":
        # bedrock-kb: the one-account compare and the grant write form ONE
        # critical section under the connector's target-change lock -- the
        # same lock add_source holds across its recheck + insert -- so a
        # concurrent add cannot land between this check and this write and
        # then lose its authorization. The slow identity
        # probe stayed OUTSIDE the lock above. Lookup failures propagate:
        # a broken store must refuse, not read as "no conflict".
        #
        # The connector is imported HERE, in the worker, and only on the
        # bedrock-kb branch: its module imports boto3 at the top level, so
        # naming it on the loop would freeze every task for the length of
        # that import on a process that has not used Bedrock yet.
        if service == aws_consent.SERVICE_BEDROCK_KB:
            from kiro_crew.knowledge.connectors.bedrock_kb import (
                TargetLookupError,
                target_change_lock,
            )

            with target_change_lock:
                try:
                    held = _registered_bedrock_kb_target_mismatch(request, profile, region)
                except TargetLookupError as e:
                    raise _TargetLookupFailed(str(e)) from e
                if held is not None:
                    raise _TargetConflict(held)
                return aws_consent.record_grant(
                    service,
                    profile=profile,
                    region=region,
                    account=identity.account,
                    arn=identity.arn,
                    granted_at=granted_at,
                )
        with _VOICE_WRITE_LOCK:
            if voice_ask is not None and voice_ask != _voice_asks:
                raise _Superseded
            return aws_consent.record_grant(
                service,
                profile=profile,
                region=region,
                account=identity.account,
                arn=identity.arn,
                granted_at=granted_at,
            )

    try:
        grant = await asyncio.to_thread(_record)
    except _Superseded:
        return web.json_response(
            {
                "error": "A newer choice was made meanwhile. Review the account and confirm again.",
                "code": _CODE_STALE_CONFIRMATION,
            },
            status=409,
        )
    except _TargetConflict as tc:
        return web.json_response(
            {
                "error": (
                    "a registered Bedrock Knowledge Base source already uses "
                    f"{tc.held}; confirming a different account would disable it. "
                    "Remove that source first."
                ),
                "code": "bedrock_kb_target_conflict",
            },
            status=409,
        )
    except _TargetLookupFailed as e:
        # The compare could not run, so the confirmation is refused rather
        # than recorded unverified. Only that failure carries this code: a
        # grant WRITE that fails, for this or any other service, propagates
        # as the unhandled error it is, the same as every other consent
        # write, instead of reading as a Bedrock source check. The exception
        # text goes to the log, never to the form.
        logger.warning("bedrock_kb one-account check failed at confirm: %s", e)
        return web.json_response(
            {
                "error": (
                    (
                        "The existing Bedrock Knowledge Base source could not be checked. Try "
                        "again."
                    )
                ),
                "code": "bedrock_kb_conflict_check_failed",
            },
            status=503,
        )
    _end_voice_sessions(request, service)
    logger.info(
        "operator confirmed %s use for account %s via %s",
        aws_consent.SERVICE_LABELS[service],
        identity.account,
        aws_consent.credential_source(profile),
    )
    return web.json_response({"ok": True, "grant": grant.to_dict()})


def _end_voice_sessions(request: web.Request, service: str) -> None:
    """A changed confirmation of the live conversation service ends what listens under the old one,
    and what was asked for under it."""
    if service == aws_consent.SERVICE_BEDROCK_VOICE:
        from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
        from kiro_crew.dashboard.handlers.desktop_agent_voice import end_nova_sessions

        end_nova_sessions(panel.desktop_agent_for(request.app))


async def api_aws_consent_delete(request: web.Request) -> web.Response:
    """DELETE /api/aws/consent — withdraw a recorded confirmation."""
    denied = await _deny_non_owner(request, "aws_consent.revoke")
    if denied:
        return denied
    service = _requested_service(request)
    if service is None:
        return web.json_response(
            {"error": "unknown service", "code": _CODE_UNKNOWN_SERVICE}, status=400
        )
    if service == aws_consent.SERVICE_BEDROCK_VOICE:
        _ask_for_voice()
    removed = await asyncio.to_thread(_withdraw, service)
    _end_voice_sessions(request, service)
    return web.json_response({"ok": True, "removed": removed})
