"""Authenticated dashboard handlers for Kiro CLI first-run setup."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.kiro_readiness import workload_turns_ready
from kiro_crew.dashboard.lts_gate_middleware import login_screen_required
from kiro_crew.kiro_prerequisite import (
    KIRO_CLI_LOGIN_COMMAND,
    KIRO_CLI_SSO_LOGIN_COMMAND,
    KIRO_CLI_UPDATE_COMMAND,
    OFFICIAL_INSTALL_DOCS_URL,
    KiroPrerequisiteService,
    PrerequisiteStatus,
    legacy_idle_operation,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _not_ready_snapshot(
    initial_setup_complete: bool = False, probe_error: str = "", cli_too_old: bool = False
) -> dict[str, Any]:
    """A retryable not-ready snapshot for when a status probe cannot run.

    Shaped exactly like ``KiroPrerequisiteService.snapshot()`` (built from the
    same dataclasses so it cannot drift), it reports the CLI as installed but
    not signed in so the dashboard shows a retry path rather than a 500 flash.

    ``initial_setup_complete`` is carried through from the service so a failed
    probe does not demote a returning user to first-run — reporting ``False``
    here makes the SPA restore the full-screen first-run setup gate for someone
    who finished setup long ago.

    ``probe_error`` names why the probe could not run, so the gate has a
    diagnostic to show instead of a bare not-ready with nothing behind it.

    ``cli_too_old`` carries the service's spawn-proven too-old verdict, so a
    probe that raised does not drop the Update Kiro CLI card.
    """

    result: dict[str, Any] = asdict(
        PrerequisiteStatus(
            platform="gateway",
            installed=True,
            initial_setup_complete=initial_setup_complete,
            probe_error=probe_error,
            acp_supported=not cli_too_old,
        )
    )
    # See _LEGACY_IDLE_OPERATION: a pre-upgrade tab crashes without this key.
    result["operation"] = legacy_idle_operation()
    return result


def _setup_left_only_kiro_cli(snapshot: dict[str, Any]) -> bool:
    """Whether *snapshot* is not ready and nothing but kiro-cli's own sign-in is missing.

    A missing or rejected agent spec, a CLI too old for ``acp`` or a sandbox that
    refuses the spawn also stops a KAS turn, so those keep the setup screen. The
    sandbox half is the setup finish's own check
    (``KiroPrerequisiteService.record_independent_backend_setup``): a backend, or
    the operator's unsandboxed opt-in, and KAS not among the blocked backends.
    """
    return not (
        snapshot.get("ready")
        or snapshot.get("repair_required")
        or snapshot.get("missing_agent_specs")
        or snapshot.get("rejected_agent_specs")
        or snapshot.get("acp_supported") is False
        or snapshot.get("sandbox_unavailable")
        or not (
            snapshot.get("sandbox_backend_available") or snapshot.get("unsandboxed_exec_permitted")
        )
        or "kas" in (snapshot.get("sandbox_blocked_backends") or ())
        # A policy that denies every harness refuses every KAS spawn too.
        or snapshot.get("policy_denies_every_harness")
    )


def _container_boundary_hint() -> bool:
    """Whether the setup page may name ``agent.sandbox_allow_unsandboxed_exec``.

    Only on a workload pod (``KIROCREW_WORKLOAD_IDENTITY``), and only when setting
    it would grant unsandboxed exec: the edition's floor
    (``edition_locks.unsandboxed_exec_floor``, which an LTS build uses to read a
    declared ``true`` as the platform default) and a governance
    ``sandbox.min_level`` floor both win over it, as in ``sandbox_facts``. Blocking
    (the config and governance reads); call off the loop.
    """
    from kiro_crew import sandbox, workload_identity
    from kiro_crew.config.loader import unsandboxed_exec_platform_default
    from kiro_crew.edition_locks import unsandboxed_exec_floor

    if not workload_identity.active():
        return False
    if not unsandboxed_exec_floor(True, unsandboxed_exec_platform_default()):
        return False
    return not sandbox._floor_mandates_sandbox(sandbox._governance_sandbox_floor())


def _service(request: web.Request) -> KiroPrerequisiteService:
    service = request.app.get("kiro_prerequisite_service")
    if not isinstance(service, KiroPrerequisiteService):
        raise web.HTTPServiceUnavailable(
            text="Kiro prerequisite service unavailable.",
            content_type="text/plain",
        )
    return service


async def _with_gate_state(request: web.Request, snapshot: dict[str, Any]) -> dict[str, Any]:
    """*snapshot* marked locked while an LTS login gate is closed.

    Every handler here that answers a status snapshot goes through this, since
    the dashboard replaces its cached status with each one. Locked, it reports
    ``lts_login_required`` and setup as not complete, so the setup gate
    shows its sign-in path instead of handing over an app whose every API is
    refused; the on-disk marker is untouched. Unchanged in an oss build, which
    installs no gate.
    """
    if not login_screen_required(request.app):
        return snapshot
    # The LTS gate reads Crew's vault sign-in, not kiro-cli's, so the
    # remedy the sign-in screen and relock notice name is the vault command.
    from kiro_crew.lts_sign_in import sign_in_command

    # The vault's recorded start URL fills the command in, so it runs as copied;
    # without one the screen says where the start URL comes from. The vault read
    # decrypts a file, so it runs off the event loop.
    command, complete = await asyncio.to_thread(sign_in_command)
    return {
        **snapshot,
        "initial_setup_complete": False,
        "lts_login_required": True,
        "lts_sign_in_command": command,
        "lts_sign_in_needs_start_url": not complete,
    }


def _caller(request: web.Request) -> str:
    user = request.get("user", "")
    return str(user) if user else "dashboard-user"


def _is_dashboard_owner(request: web.Request) -> bool:
    """Return whether a signed dashboard identity may operate host setup.

    Delegates to the shared predicate rather than re-deriving it: the rule (a
    configured owner matched exactly, or a signed machine-local bootstrap subject
    when none is configured) belongs in one place, and a second copy is how the
    two drift apart.
    """
    return is_owner_dashboard_request(request)


async def _dashboard_owner_only(request: web.Request) -> web.Response | None:
    """Require the configured owner or a signed standalone-local identity."""

    if _is_dashboard_owner(request):
        return None

    caller = str(request.get("user") or "")
    audit_caller = str(request.get("app") or caller or "unknown")

    def _audit() -> None:
        sel().log_api_access(
            caller=audit_caller,
            operation="kiro_prerequisite_access",
            outcome="denied",
            source="dashboard",
            resources=request.path,
            error="dashboard owner required",
        )

    try:
        await asyncio.to_thread(_audit)
    except Exception:
        logger.debug("Could not audit denied Kiro prerequisite access", exc_info=True)
    return web.json_response({"error": "dashboard owner required"}, status=403)


async def api_kiro_prerequisite_status(request: web.Request) -> web.Response:
    """GET /api/kiro-prerequisite — current install/login readiness.

    Reads LATCHED state by default: readiness is probed at gateway start and
    then only on explicit request, so the SPA's background poll costs no
    ``kiro-cli`` subprocess. Two query modes force a real probe, and they are
    deliberately distinct: ``?refresh=explicit`` (also ``1``/``true``) is the
    HUMAN action (the gate's Check again) and always probes, while
    ``?refresh=auto`` is the blocking gate's machine poll, which is coalesced
    behind a short floor so several open tabs cannot multiply the spawns.
    """

    if request.get("app") != "":
        denied = await _dashboard_owner_only(request)
        assert denied is not None
        return denied

    # Only an owner may force a host probe; a non-owner's refresh reads latched
    # state like any other poll (they receive the redacted payload regardless).
    refresh = request.query.get("refresh")
    is_owner = _is_dashboard_owner(request)
    explicit = refresh in ("1", "true", "explicit") and is_owner
    auto = refresh == "auto" and is_owner

    # Resolve the service OUTSIDE the guard: a genuinely unwired service is a
    # real misconfiguration that must stay a 503, not be masked as a 200
    # not-ready. Only the probe itself is guarded.
    service = _service(request)
    try:
        snapshot = await service.snapshot(force=explicit or auto, coalesce=auto)
    except asyncio.CancelledError:
        raise
    except web.HTTPException:
        raise
    except Exception as exc:
        # A transient probe failure must not surface as a 500 that flashes the
        # full-screen "could not check Kiro CLI" gate. Report a retryable
        # not-ready snapshot so the dashboard keeps polling. (The probe layer
        # already degrades most failures; this is the last-resort backstop.)
        # The first-run bit is read from the data home, not the probe, so it
        # survives this path and keeps a returning user out of first-run setup.
        # The exception is named in ``probe_error`` (owner-only payload) so the
        # screen can say WHY rather than only that it could not check.
        logger.warning("Kiro prerequisite status probe failed", exc_info=True)
        snapshot = _not_ready_snapshot(
            bool(service.initial_setup_complete),
            probe_error=f"{type(exc).__name__}: {exc}"[:400],
            cli_too_old=service.cli_too_old,
        )
        snapshot_failed = True
    else:
        snapshot_failed = False
    from kiro_crew.edition import is_lts

    if is_lts() and "kas_bundle_route" not in snapshot:
        from kiro_crew.agent_sdk import kas_bundle

        # The fallback snapshot above has no LTS facts and no sandbox facts: say
        # the check failed, so the gate shows that before reading the rest, and
        # names no kiro-cli step. Off-loop: the route reads config.
        snapshot = {
            **snapshot,
            "kiro_cli_offered": False,
            "kas_bundle_route": await asyncio.to_thread(kas_bundle.kas_bundle_route),
            "status_check_failed": snapshot_failed,
        }
    from kiro_crew.agent_sdk.backends import FLOOR_DENIED_REFUSAL, floor_denied_by_policy

    if floor_denied_by_policy() and "policy_denies_every_harness" not in snapshot:
        # The fallback snapshot above too: no setup screen may read success while
        # a policy denies every harness. Set at boot; no IO.
        snapshot = {
            **snapshot,
            "policy_denies_every_harness": True,
            "policy_refusal": FLOOR_DENIED_REFUSAL,
        }
    if _setup_left_only_kiro_cli(snapshot) and await workload_turns_ready():
        # A workload host's chat runs on KAS with its JWT-SVID, which kiro-cli's
        # probe cannot see; ``authenticated`` stays kiro-cli's own answer.
        snapshot = {**snapshot, "ready": True}
    snapshot = await _with_gate_state(request, snapshot)
    if _is_dashboard_owner(request):
        hint = {"container_boundary_hint": await asyncio.to_thread(_container_boundary_hint)}
        return web.json_response({**snapshot, **hint, "setup_allowed": True})

    # Authorized non-owner dashboard users need the readiness bit so the
    # application gate does not lock them out after the owner completes setup.
    # Do not expose the host platform, candidate state, operation output, URLs,
    # or mutations to those users.
    from kiro_crew.lts_sign_in import BARE_SIGN_IN_COMMAND

    return web.json_response(
        {
            "platform": "gateway",
            "installed": False,
            "authenticated": False,
            "ready": bool(snapshot.get("ready")),
            "initial_setup_complete": bool(snapshot.get("initial_setup_complete")),
            **(
                {
                    "lts_login_required": True,
                    # The bare command, never the owner's start URL: it picks the
                    # sign-in screen, which tells a non-owner to ask the owner and
                    # shows no command.
                    "lts_sign_in_command": BARE_SIGN_IN_COMMAND,
                }
                if snapshot.get("lts_login_required")
                else {}
            ),
            # Copied from the owner's snapshot when it carries them: whether KAS
            # runs on Crew's own engine, whether nothing runs kiro-cli, and (LTS)
            # that Kiro CLI is not offered, so the "ask the owner" screen does not
            # name a kiro-cli install. Each names a route, not host state.
            **{
                key: bool(snapshot[key])
                for key in (
                    "kiro_cli_offered",
                    "kiro_cli_unused",
                    "kas_bundle_route",
                    "policy_denies_every_harness",
                )
                if key in snapshot
            },
            # The refusal names the policy, not host state, so a non-owner reads it
            # too: their screen says why no agent starts rather than "ask the owner".
            **(
                {"policy_refusal": str(snapshot.get("policy_refusal") or "")}
                if snapshot.get("policy_denies_every_harness")
                else {}
            ),
            "repair_required": False,
            "docs_url": OFFICIAL_INSTALL_DOCS_URL,
            "login_command": KIRO_CLI_LOGIN_COMMAND,
            "sso_login_command": KIRO_CLI_SSO_LOGIN_COMMAND,
            # Redacted and present for shape stability: non-owners never learn
            # which executable the gateway host resolved.
            "bundled_cli": False,
            "setup_allowed": False,
            # Redacted like the rest of this block: the failure kind and probe
            # detail describe the HOST's sandbox posture (kernel knobs, errnos),
            # which is exactly the candidate/host state a non-owner must not see.
            # Kept present so the payload shape never varies by caller — a
            # non-owner already routes to the "owner must finish setup" screen.
            "sandbox_unavailable": False,
            "sandbox_failure_kind": "",
            "sandbox_detail": "",
            "sandbox_remedy": "",
            # Same redaction, same shape-stability reason: whether the probe timed out
            # is a statement about how slow the HOST is, and only the owner can act on
            # it. Present rather than omitted because a consumer that reads
            # ``undefined`` branches on it as though the absence meant something.
            "probe_timed_out": False,
            # Same redaction, same shape-stability reason: whether the gateway host
            # has ``unzip`` is host state, and only the owner installs it.
            "unzip_missing": False,
            # Same redaction and shape reason: how the host is deployed is host state.
            "container_boundary_hint": False,
            # Redacted for the same reason as the block above, and kept present
            # for the same shape-stability reason: only the owner can act on a
            # missing spec (the repair is an owner-gated POST). A non-owner on an
            # established install still gets the app -- the gate returns children
            # on ``initial_setup_complete`` before it consults these keys -- so
            # withholding them costs them nothing.
            "missing_agent_specs": [],
            "agent_spec_repair_error": "",
            # Same shape-stability reason: a non-owner cannot act on an outdated
            # CLI (the update is an owner-gated POST), so acp_supported is
            # reported healthy, update_command carries the standard command
            # string, and cli_update_error is blank. Present rather than omitted
            # so a consumer reading these keys never branches on ``undefined``.
            "acp_supported": True,
            "update_command": KIRO_CLI_UPDATE_COMMAND,
            "cli_update_error": "",
            # See _LEGACY_IDLE_OPERATION: a pre-upgrade tab crashes without this,
            # and the payload shape must not vary by caller either way.
            "operation": legacy_idle_operation(),
        }
    )


async def api_kiro_prerequisite_repair_specs(request: web.Request) -> web.Response:
    """POST /api/kiro-prerequisite/repair-specs — rewrite the managed agent specs.

    A POST rather than a flag on the status GET, because the write must be
    origin-checked and audited: ``csrf_middleware`` skips ``check_origin`` for
    ``{GET, HEAD, OPTIONS}`` and ``sel_audit_middleware`` logs only
    ``{POST, PUT, DELETE, PATCH}``, so hanging this off the status read would make
    a spec rewrite cross-site triggerable and invisible to the audit log.

    Returns 200 with the post-repair snapshot (unlike install/login's 202) because
    the repair runs to completion within the request — it is one bounded file
    write, not a long-lived background operation with progress to poll.
    """

    denied = await _dashboard_owner_only(request)
    if denied is not None:
        return denied
    snapshot = await _service(request).repair_agent_specs(_caller(request))
    return web.json_response({**(await _with_gate_state(request, snapshot)), "setup_allowed": True})


async def api_kiro_prerequisite_update_cli(request: web.Request) -> web.Response:
    """POST /api/kiro-prerequisite/update-cli — run the CLI's in-place self-update.

    A POST for the same reason as repair-specs: the spawn must be origin-checked
    and audited, and both barriers are method-scoped. Offered only to remedy a
    too-old kiro-cli that lacks the ``acp`` subcommand Kiro Crew launches every
    session through. Unlike the install/sign-in steps (which Kiro Crew only
    names), this one runs ``kiro-cli update`` FOR the owner — the CLI's own
    self-update, the same command the auto-update path already runs.

    Returns 200 with the post-update snapshot (``cli_update_error`` empty on
    success): it runs to completion within the request, like repair-specs.
    """

    denied = await _dashboard_owner_only(request)
    if denied is not None:
        return denied
    snapshot = await _service(request).update_cli(_caller(request))
    return web.json_response({**(await _with_gate_state(request, snapshot)), "setup_allowed": True})
