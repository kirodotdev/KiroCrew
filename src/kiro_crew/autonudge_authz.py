"""Transport-agnostic AutoNudge authorization — the security chokepoint.

``authorize_and_add_nudge`` is the SINGLE enforcement point for arming a nudge
loop: dashboard slot ownership, Slack routability, the Discord deny-by-default
allowlist + current-session match, the message-length limit, sensitive
``stop_sentinel_path`` refusal, and the audit-or-deny SEL policy. Every caller
— the ``POST /api/autonudge`` REST handler AND the workflow ``ctx.nudge``
bridge (``dashboard/server.py``) — MUST route through it; none may call
``AutoNudgeService.add`` directly with caller-influenced input.

This lives OUTSIDE ``dashboard/handlers/`` deliberately: the logic is
security-critical and transport-agnostic, so its home is next to the AutoNudge
service (like ``autonudge.binding_key_for``), not inside an HTTP-mapping
module where edits get reviewed as handler cleanup. ``state`` is typed as a
narrow structural Protocol so non-HTTP callers don't need a hard
``DashboardState`` import.

Spec: the AutoNudge section of ``docs/system-specs/modules/learn-cron-dashboard.md``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Literal, NamedTuple, Protocol, runtime_checkable

from kiro_crew import autonudge_provider_trust
from kiro_crew.autonudge import (
    MAX_BANNER_CHARS,
    AutoNudgeStaleBaseline,
    MonitorUpdateConflict,
    NudgeAdmissionReason,
    NudgeAdmissionRefused,
    is_channel_key,
    scrub_loop_text,
)
from kiro_crew.autonudge_selfarm import WAKE_RESET_AGENTS, forget_self_arm, record_self_arm
from kiro_crew.autonudge_service.model import (
    SERVICE_SHUTTING_DOWN_MESSAGE,
    MonitorCredentialFollowUpFailed,
    MonitorCredentialRollbackFailed,
)
from kiro_crew.autonudge_service.monitor_records import (
    _monitor_update_post_commit,
    _rollback_monitor_update_locked,
)
from kiro_crew.config.loader import workspace_dir_for
from kiro_crew.monitoring.limits import validate_runtime_secs
from kiro_crew.monitoring.models import (
    MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS,
    MONITOR_REPLACE_IN_FLIGHT,
    MONITOR_STATE_VERSION,
    MonitorCreationSurface,
    MonitorState,
)
from kiro_crew.platform import PlatformCompositionError
from kiro_crew.remote_turn import is_turn
from kiro_crew.security import (
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The refusal ``authorize_and_update_nudge`` answers when the caller's goal baseline
#: differs from the stored one. Named so the HTTP route can attach a machine code
#: to exactly this 409. It must not claim another window: the token is re-minted on
#: every load, so the first save after a gateway restart is refused with no other
#: writer anywhere.
STALE_GOAL_BASELINE_ERROR = (
    "Not saved: the goal was changed or reloaded since you opened it. Your text is kept. "
    "Send the same save again to replace the stored goal with your text."
)

#: The refusal ``authorize_and_update_nudge`` answers when an edit would change what
#: a crewmate thread's gateway default patrol says. The remedy is the path that
#: already replaces a default patrol.
DEFAULT_PATROL_EDIT_REFUSAL = (
    "This loop is the gateway's default patrol, so its message, banner, judge and "
    "watch are fixed. Call monitor_start with your own loop to replace it; "
    "interval, cycle and runtime limits and pause or resume still work here."
)

# Dashboard slot modes that refuse automation turns armed from OUTSIDE the
# session. A crew-mode slot is driven by its orchestrator and a member-mode
# slot is a named member's own thread; neither may have work injected by a
# cron, another session or an app through a nudge loop. The refusal is NOT
# about the mode being unable to run a loop -- a member is a self-directed
# resident agent, and its own ``monitor_start`` is the normal way it keeps
# itself awake -- so the admitted exception is a SELF-ARM: the arming
# request came from a turn of the bound session itself. See
# :func:`is_self_arm`. A ``member`` slot also admits the gateway's fixed
# default ledger patrol on its own thread, and nothing else from outside
# (:func:`admits_member_default_patrol`).
_EXTERNAL_ARM_REFUSED_MODES = frozenset({"crew", "member"})


def is_self_arm(slot_key: str, initiator_slot_key: str) -> bool:
    """Return whether the arm request originated from the target session's own turn.

    ``initiator_slot_key`` is the binding key of the session whose TURN issued
    the request, as established by the caller that owns that identity -- the
    session-directive consumer (``dashboard/session_directive_apply_monitor.py``)
    applies a directive to the exact session that produced it, so it passes
    that session's binding. Surfaces with no such provenance (REST, workflow
    ``ctx.nudge``, app handlers) pass nothing, and nothing never matches: the
    default is external. Blank never equals blank, so a caller that forgot to
    resolve the target key cannot self-arm by accident.
    """
    initiator = (initiator_slot_key or "").strip()
    return bool(initiator) and initiator == (slot_key or "").strip()


def admits_member_default_patrol(
    *,
    slot_mode: str,
    slot_key: str,
    attested_caller_slot_key: str,
    caller: str,
    default_patrol: bool,
    watch: str,
    message: str,
    idle_secs: int,
    max_cycles: int,
    max_runtime_secs: int,
    gate: bool,
    monitor: Any,
    judge: Any,
    banner: str,
    stop_sentinel_path: str,
) -> bool:
    """Whether an outside arm on a ``member`` slot is the gateway's own ledger patrol.

    The one outside arm a crewmate's thread admits. ``conductor_patrol.ensure_patrol``
    arms it after the crewmate's own ledger ``bind`` (or a ``session_create`` while it
    holds a ledger), so the crewmate's workers are read without a full model turn on
    every quiet cycle. Every field must be the gateway's fixed patrol, so the arm
    carries no agent input:

    * the slot is ``member`` mode -- a ``crew`` slot is never admitted;
    * ``caller`` is ``conductor-patrol`` and the loop is tagged ``default_patrol``;
    * the loop is a plain prompt loop (no structured monitor, judge, banner or stop
      file) that watches ``work-ledger``, gated, with the fixed message and bounds;
    * the target is the attested caller's OWN thread: *attested_caller_slot_key* is
      the binding key ``conductor_patrol.attested_caller_slot`` resolved from the
      dispatch request's transport attestation and execution record, never from the
      ``X-Session-Key`` header alone. Blank never matches (``is_self_arm``).
    """
    from kiro_crew import conductor_patrol

    return (
        slot_mode == "member"
        and caller == conductor_patrol.PATROL_CALLER
        and default_patrol is True
        and monitor is None
        and not judge
        and not banner
        and not (stop_sentinel_path or "").strip()
        and gate is True
        and watch == conductor_patrol.PATROL_WATCH
        and message == conductor_patrol.PATROL_MESSAGE
        and idle_secs == conductor_patrol.PATROL_INTERVAL_SECS
        and max_cycles == conductor_patrol.PATROL_MAX_CYCLES
        and max_runtime_secs == conductor_patrol.patrol_max_runtime_secs()
        and is_self_arm(slot_key, attested_caller_slot_key)
    )


def external_arm_refusal(mode: str) -> str:
    """The user-facing reason a crew/member slot refuses an outside arm."""
    return (
        f"{mode}-mode sessions do not accept direct automation turns armed from "
        "outside the session (only the session's own turn may arm a loop on itself)"
    )


#: Why a dashboard slot in a non-persistent memory mode, or a Slack thread in
#: Temporary or Incognito (:func:`slack_thread_hosting_refusal`), cannot host a loop. The
#: authorizer denies with this text, and the arming MCP tools quote it back in
#: band (through :func:`loop_hosting_refusal` on the session-monitor reading), so
#: the agent sees the same reason in its arming turn that the turn boundary uses.
LOOP_HOSTING_REFUSED_ERROR = "incognito and temporary sessions cannot host automation loops"


def loop_hosting_refusal(slot: Any) -> str:
    """Return why ``slot`` cannot host an automation loop, or ``""`` if it can.

    The ONE predicate for the memory-mode rule. Every authorizer path and the
    in-band preflight call it, so the check that refuses an arm and the reading
    that warns about the refusal cannot disagree.

    The session of a remote credential's turn hosts none either: a later wake would
    run in the Bot's own mode, and a revoke of the credential would not stop it.
    """
    if str(getattr(slot, "memory_mode", "persistent")) != "persistent":
        return LOOP_HOSTING_REFUSED_ERROR
    if is_turn(getattr(slot, "key", "")):
        return "a remote credential's turn cannot start an automation loop"
    return ""


@runtime_checkable
class NudgeAuthzState(Protocol):
    """The narrow slice of gateway state the authorizer needs.

    Satisfied structurally by ``DashboardState`` (and by test fakes) without
    importing it — keeping this module free of dashboard dependencies.
    """

    _slots: dict
    sessions: Any
    channel_transports: Any


def admission_refusal_status(exc: NudgeAdmissionRefused) -> int:
    """Map only caller-facing admission causes; internal lease misuse still raises."""
    if exc.reason is NudgeAdmissionReason.SERVICE_SHUTTING_DOWN:
        return 503
    if exc.reason is NudgeAdmissionReason.SESSION_CHANGED:
        return 409
    raise exc


async def slack_thread_hosting_refusal(sessions: Any, slot_key: str) -> str:
    """Return why the Slack thread ``slot_key`` cannot host a loop, or ``""`` if it can.

    The channel twin of :func:`loop_hosting_refusal`: a Temporary or Incognito
    thread hosts no loop, as a dashboard slot in those modes hosts none. Both
    durable records of the mode are restored first, because after a restart the
    trackers start empty and an arm can land before any message restores them.
    Scoped to ``slack:`` keys: every other key answers ``""``.
    """
    if not slot_key.startswith("slack:"):
        return ""
    from kiro_crew.messaging import privacy_mode

    await privacy_mode.hydrate_inbound(sessions, slot_key)
    return LOOP_HOSTING_REFUSED_ERROR if privacy_mode.is_restricted(slot_key) else ""


async def authorize_and_update_monitor(
    *,
    svc: Any,
    state: NudgeAuthzState,
    loop_id: str,
    session_key: str,
    patch: dict[str, Any],
    source: str,
    caller: str = "",
    initiator_slot_key: str = "",
    grant_owner_provider_credentials: bool = False,
) -> tuple[Any | None, str | None, int]:
    """Audit-or-deny one ownership-resolved structured monitor patch.

    ``initiator_slot_key`` names the session whose own turn issued the patch
    (see :func:`is_self_arm`); a crew/member slot admits only such a self-patch.
    """
    safe_patch = dict(patch)
    wake_instructions = safe_patch.get("wake_instructions")
    if isinstance(wake_instructions, str):
        wake_instructions, _ = redact_exfiltration_urls(wake_instructions)
        wake_instructions, _ = redact_credentials(wake_instructions)
        safe_patch["wake_instructions"] = wake_instructions

    async def _audit(outcome: str, error: str = "") -> bool:
        try:
            await asyncio.to_thread(
                lambda: sel().log_tool_invocation(
                    session_key=session_key,
                    source=source,
                    tool_name="monitor_update",
                    outcome=outcome,
                    error=error,
                    critical=True,
                    metadata={"fields": sorted(safe_patch), "caller": caller},
                )
            )
        except Exception:
            logger.error("monitor update SEL audit unavailable", exc_info=True)
            return False
        return True

    async def _deny(reason: str, status: int) -> tuple[None, str, int]:
        await _audit("denied", reason)
        return None, reason, status

    if (
        isinstance(wake_instructions, str)
        and len(wake_instructions) > MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS
    ):
        error = (
            "wake_instructions too long after redaction "
            f"(max {MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS} chars)"
        )
        await _audit("denied", error)
        return None, error, 400

    if not await _audit("invoked"):
        return None, "audit log unavailable — monitor not updated", 503
    if not is_channel_key(session_key):
        current = state._slots.get(session_key)
        if current is None:
            error = "owning dashboard session is no longer available"
            await _audit("denied", error)
            return None, error, 404
        mode = str(getattr(current, "mode", ""))
        if mode in _EXTERNAL_ARM_REFUSED_MODES:
            if not is_self_arm(session_key, initiator_slot_key):
                error = external_arm_refusal(mode)
                await _audit("denied", error)
                return None, error, 409
            # The grant audit is audit-or-deny like ``invoked`` above: a
            # self-arm admitted on a crew/member slot with no SEL record of the
            # grant would be an unaudited relaxation of the ceiling.
            if not await _audit("self_armed"):
                return None, "audit log unavailable — monitor not updated", 503
        hosting_refusal = loop_hosting_refusal(current)
        if hosting_refusal:
            await _audit("denied", hosting_refusal)
            return None, hosting_refusal, 403
    else:
        hosting_refusal = await slack_thread_hosting_refusal(
            getattr(state, "sessions", None), session_key
        )
        if hosting_refusal:
            await _audit("denied", hosting_refusal)
            return None, hosting_refusal, 403
    update_kwargs = dict(safe_patch)
    if session_key.startswith("slack:"):
        from kiro_crew.messaging.privacy_mode import is_restricted

        # Asked again under the store lock, as the arm's admission check is.
        update_kwargs["admission_check"] = lambda: not is_restricted(session_key)
    prior_loop = None
    credential_update_needs_rollback = grant_owner_provider_credentials or "target" in safe_patch

    if credential_update_needs_rollback:
        rollback_update = getattr(svc, "rollback_monitor_update", None)
        if not callable(rollback_update):
            error = "monitor authorization requires a rollback-capable loop store"
            await _audit("denied", error)
            return None, error, 503
    credential_kind: Literal["grant", "revoke"] = (
        "grant" if grant_owner_provider_credentials else "revoke"
    )

    async def _update_owner_credentials(
        updated_loop: Any,
        prior_loop: Any,
        admission: Any,
    ) -> None:
        failed_update = deepcopy(updated_loop)
        failed_monitor = getattr(failed_update, "monitor", None)
        prior_monitor = getattr(prior_loop, "monitor", None)
        if (
            isinstance(failed_monitor, MonitorState)
            and isinstance(prior_monitor, MonitorState)
            and (failed_monitor.kind, failed_monitor.target)
            == (prior_monitor.kind, prior_monitor.target)
        ):
            # The normalized target did not change (a cadence or budget edit), so
            # the grant the watch holds, or does not hold, still names it: nothing
            # to rebind or revoke, and the edit never depends on the grant store.
            return
        try:
            had_exact_grant = False
            if grant_owner_provider_credentials:
                had_exact_grant = (
                    isinstance(failed_monitor, MonitorState)
                    and isinstance(prior_monitor, MonitorState)
                    and await asyncio.to_thread(
                        autonudge_provider_trust.is_monitor_owner_credentials_recorded,
                        prior_loop.id,
                        prior_loop.slot_key,
                        prior_monitor.kind,
                        prior_monitor.target,
                    )
                )
            # The identity recheck and the trust write share one ``_lock`` hold. A
            # removal revokes the row's trust only once it holds the lock, so it
            # either lands first (the recheck sees the row gone and writes nothing)
            # or after this write completed, and never between the two.
            async with svc._lock:
                if svc._loops.get(updated_loop.id) is not updated_loop:
                    return
                if had_exact_grant:
                    assert isinstance(failed_monitor, MonitorState)
                    await asyncio.to_thread(
                        autonudge_provider_trust.record_monitor_owner_credentials,
                        failed_update.id,
                        failed_update.slot_key,
                        failed_monitor.kind,
                        failed_monitor.target,
                    )
                else:
                    await asyncio.to_thread(
                        autonudge_provider_trust.forget_monitor_owner_credentials,
                        updated_loop.id,
                    )
        except Exception as follow_up_error:
            logger.error(
                (
                    "monitor credential provenance unavailable after update"
                    if credential_kind == "grant"
                    else "monitor credential revocation unavailable after update"
                ),
                exc_info=True,
            )
            try:
                async with svc._lock:
                    rolled_back = await _rollback_monitor_update_locked(
                        svc,
                        updated_loop.id,
                        prior_loop,
                        failed_update,
                        admission=admission,
                    )
            except Exception as rollback_error:
                logger.error(
                    (
                        "monitor rollback failed after credential update failure"
                        if credential_kind == "grant"
                        else "monitor rollback failed after credential revocation failure"
                    ),
                    exc_info=True,
                )
                raise MonitorCredentialRollbackFailed(
                    updated_loop,
                    kind=credential_kind,
                ) from rollback_error
            raise MonitorCredentialFollowUpFailed(
                updated_loop,
                kind=credential_kind,
                rolled_back=rolled_back,
            ) from follow_up_error

    post_commit = _update_owner_credentials if credential_update_needs_rollback else None
    prior_snapshots: list[Any] = []
    unacknowledged_update: Any | None = None
    try:
        with _monitor_update_post_commit(post_commit) as post_commit_scope:
            if credential_update_needs_rollback:
                loop = await svc.update_monitor(
                    loop_id,
                    _prior_snapshot_out=prior_snapshots,
                    **update_kwargs,
                )
            else:
                loop = await svc.update_monitor(loop_id, **update_kwargs)
            if credential_update_needs_rollback and not post_commit_scope.ran and loop is not None:
                unacknowledged_update = deepcopy(loop)
    except NudgeAdmissionRefused as exc:
        return await _deny(str(exc), admission_refusal_status(exc))
    except MonitorUpdateConflict as exc:
        return await _deny(str(exc), 409)
    except MonitorCredentialFollowUpFailed as exc:
        if not exc.rolled_back:
            if exc.kind == "grant":
                return None, "monitor changed while credential authorization failed", 409
            return None, "monitor changed while credential revocation failed", 409
        if exc.kind == "grant":
            return (
                None,
                "monitor credential authorization unavailable — prior monitor restored",
                503,
            )
        return (
            None,
            "monitor credential revocation unavailable — prior monitor restored",
            503,
        )
    except MonitorCredentialRollbackFailed as exc:
        if exc.kind == "grant":
            return exc.loop, "monitor credential authorization and rollback unavailable", 503
        return exc.loop, "monitor credential revocation and rollback unavailable", 503
    except ValueError as exc:
        # The store's own bounds (the runtime ceiling checked against a budget
        # the patch supplies, an unknown budget field) are a client error with
        # the refusing range in its text, matching the legacy update path.
        error = str(exc)
        await _audit("denied", error)
        return None, error, 400
    if loop is None:
        error = "structured monitor not found or already terminal"
        await _audit("denied", error)
        return None, error, 404
    if credential_update_needs_rollback and not post_commit_scope.ran:
        audit_error = "monitor authorization requires a rollback-capable loop store"
        prior_loop = prior_snapshots[0] if prior_snapshots else None
        assert unacknowledged_update is not None
        assert callable(rollback_update)
        if prior_loop is None:
            logger.error(
                "monitor rollback failed after credential update failure: no prior snapshot"
            )
            response = (
                loop,
                (
                    "monitor credential authorization and rollback unavailable"
                    if credential_kind == "grant"
                    else "monitor credential revocation and rollback unavailable"
                ),
                503,
            )
        else:
            try:
                rolled_back = await rollback_update(
                    loop.id,
                    prior_loop,
                    unacknowledged_update,
                )
            except Exception:
                logger.error(
                    (
                        "monitor rollback failed after credential update failure"
                        if credential_kind == "grant"
                        else "monitor rollback failed after credential revocation failure"
                    ),
                    exc_info=True,
                )
                response = (
                    loop,
                    (
                        "monitor credential authorization and rollback unavailable"
                        if credential_kind == "grant"
                        else "monitor credential revocation and rollback unavailable"
                    ),
                    503,
                )
            else:
                if not rolled_back:
                    response = (
                        None,
                        (
                            "monitor changed while credential authorization failed"
                            if credential_kind == "grant"
                            else "monitor changed while credential revocation failed"
                        ),
                        409,
                    )
                else:
                    response = (
                        None,
                        (
                            "monitor credential authorization unavailable — prior monitor restored"
                            if credential_kind == "grant"
                            else "monitor credential revocation unavailable — prior monitor restored"
                        ),
                        503,
                    )
        await _audit("denied", audit_error)
        return response
    return loop, None, 200


async def authorize_and_stop_monitor(
    *,
    svc: Any,
    loop_id: str,
    session_key: str,
    source: str,
    caller: str = "",
    user_reason: str = "",
    by_agent: bool = False,
) -> tuple[Any | None, str | None, int]:
    """Audit before retaining one ownership-resolved user-stop outcome.

    *by_agent* is True only for the session's own stop tool, so the record says
    the agent stopped it (``agent_stop``) rather than a person.
    """

    async def _audit(outcome: str, error: str = "", *, critical: bool = False) -> bool:
        try:
            await asyncio.to_thread(
                lambda: sel().log_tool_invocation(
                    session_key=session_key,
                    source=source,
                    tool_name="monitor_stop",
                    outcome=outcome,
                    error=error,
                    critical=critical,
                    metadata={"caller": caller},
                )
            )
        except Exception:
            logger.error("monitor stop SEL audit unavailable", exc_info=True)
            return False
        return True

    async def _deny(reason: str, status: int) -> tuple[None, str, int]:
        await _audit("denied", reason)
        return None, reason, status

    if not await _audit("invoked", critical=True):
        return None, "audit log unavailable — monitor not stopped", 503
    try:
        if by_agent:
            loop = await svc.stop_monitor(loop_id, user_reason=user_reason, by_agent=True)
        else:
            loop = await svc.stop_monitor(loop_id, user_reason=user_reason)
    except NudgeAdmissionRefused as exc:
        return await _deny(str(exc), admission_refusal_status(exc))
    if loop is None:
        return await _deny("structured monitor not found", 404)
    return loop, None, 200


async def authorize_and_clear_monitor(
    *,
    svc: Any,
    loop_id: str,
    session_key: str,
    source: str,
    caller: str = "",
) -> tuple[bool, str | None, int]:
    """Audit before the owner CLEARS one already-terminal monitor record.

    ``monitor_stop`` deliberately retains its outcome, and
    ``_stopped_row_is_replaceable`` refuses to let a re-arm displace a
    consumer-recorded stop. That refusal names the way out — *its owner must
    clear it first* — and this is that path: it REMOVES a row whose outcome is
    already set, so the slot can arm a monitor for a different subject.

    Without it the retained row is permanent. ``stop_monitor`` returns an
    already-terminal loop unchanged, so the delete route reported success and
    removed nothing, and ``POST /api/monitors/{id}/restart`` only ever revives
    the SAME target. A session that stopped a watch on one pull request could
    never watch another one.

    Terminal-only by design. A LIVE monitor still goes through
    ``authorize_and_stop_monitor``, which is what writes the evidence: this
    function may not be a way to delete a running watch without a record of it
    having existed.
    """
    loop = svc.get_by_id(loop_id)
    monitor = getattr(loop, "monitor", None) if loop is not None else None

    async def _audit(outcome: str, error: str = "") -> bool:
        try:
            await asyncio.to_thread(
                lambda: sel().log_tool_invocation(
                    session_key=session_key,
                    source=source,
                    tool_name="monitor_clear",
                    outcome=outcome,
                    error=error,
                    critical=True,
                    metadata={"loop_id": loop_id, "caller": caller},
                )
            )
        except Exception:
            logger.error("monitor clear denied: SEL audit unavailable", exc_info=True)
            return False
        return True

    if loop is None or monitor is None:
        error = "structured monitor not found"
        await _audit("denied", error)
        return False, error, 404
    if monitor.version != MONITOR_STATE_VERSION:
        # Same rule the arm path applies to a future-version row: it is a newer
        # gateway's state, retained across a downgrade on purpose. An older
        # gateway cannot judge what it holds, so it may not delete it either.
        error = "monitor was written by a newer gateway and cannot be cleared by this one"
        await _audit("denied", error)
        return False, error, 409
    if monitor.outcome is None:
        error = "only a stopped monitor can be cleared"
        await _audit("denied", error)
        return False, error, 409
    if monitor.wake_in_flight:
        # Mirrors the arm path's guard: a terminal record can still own an
        # accepted wake that has not completed, and the completion has nowhere
        # to land once the row is gone. Worded for the popover, which renders
        # this string verbatim in its error notice: "wake" is internal vocabulary
        # a user has never seen.
        error = "this goal is still finishing a run, so try again in a moment"
        await _audit("denied", error)
        return False, error, 409
    if not await _audit("invoked"):
        return False, "audit log unavailable — monitor not cleared", 503
    # The checks above were taken BEFORE the audit's ``to_thread`` yielded, so
    # they are re-taken atomically inside the removal's own lock hold: a
    # concurrent close-rollback restore in that window must not be deleted.
    try:
        cleared = await svc.clear_terminal_monitor(loop_id)
    except NudgeAdmissionRefused as exc:
        error = str(exc)
        await _audit("denied", error)
        return False, error, admission_refusal_status(exc)
    if not cleared:
        error = "monitor changed before the clear committed"
        await _audit("denied", error)
        return False, error, 409
    return True, None, 200


def resolve_stop_sentinel(slot_key: str, workspace: str = "default") -> str:
    """Compute the per-slot sentinel path."""
    ws_dir = workspace_dir_for(workspace)
    safe_key = slot_key.replace("/", "_").replace(":", "_")
    return str(ws_dir / f".stop-{safe_key}")


def normalize_banner(
    banner: Any, *, absent_ok: bool, truncate: bool = False
) -> tuple[str, str | None]:
    """strip -> cap -> redact -> re-cap, in ONE place, called per site.

    Returns ``(value, error)``. The error is a plain string rather than a
    ``_deny`` result because ``_deny`` is nested per authorizer, closing over
    that path's ``_audit`` -- so each caller routes the refusal through its OWN
    ``_deny`` and the rejection still lands in that path's SEL audit.

    ``absent_ok`` is the one genuine difference between the two callers: on the
    arm path ``None`` means "no banner supplied", while on the update path it
    means "leave unchanged" and is filtered out before we get here, so a ``None``
    reaching this function on that path IS a type error.

    A non-blank banner is credential-scrubbed with the SAME two write-path passes
    the sibling ``message`` field already gets in both authorizers
    (``redact_exfiltration_urls`` then ``redact_credentials``): a banner is
    caller-supplied, PERSISTED to the loop store, and served by
    ``GET /api/autonudge``, so being short does not make it a safe place to park a
    credential. The cap is re-checked AFTER redaction because redaction can GROW
    the string -- ``[REDACTED: credential]`` is 22 chars replacing a 20-char AWS
    key id -- so the first check bounds what we RECEIVE and the second bounds what
    we STORE, keeping the loader from having to blank an over-cap banner later.

    ``truncate`` is for the ONE producer whose banner is derived from arbitrarily
    long text it does not control: ``/goal`` uses the objective as the row. The
    API/MCP callers keep ``truncate=False`` and REJECT an over-cap banner (a user
    typed it and can shorten it). With ``truncate=True`` the over-cap value is not
    rejected but cut to the cap — critically AFTER redaction, never before, so a
    credential straddling the cap boundary is masked while the whole string is
    still present. Slicing first (the caller doing ``objective[:cap]``) would feed
    a truncated token to the scanner, defeat full-token detection, and persist a
    raw credential prefix; redacting the full text first means the cut can only
    land inside plain text or a ``[REDACTED: …]`` placeholder, never a live secret.
    """
    if absent_ok:
        if banner is not None and not isinstance(banner, str):
            return "", "banner must be a string"
        banner = banner or ""
    elif not isinstance(banner, str):
        return "", "banner must be a string"
    # Whitespace-only means "clear it": "   " must not become a blank display row
    # that hides the cycle body while showing nothing in its place.
    banner = banner.strip()
    if len(banner) > MAX_BANNER_CHARS and not truncate:
        return "", f"banner too long (max {MAX_BANNER_CHARS} chars)"
    if banner:
        banner, _ = redact_exfiltration_urls(banner)
        banner, _ = redact_credentials(banner)
        if len(banner) > MAX_BANNER_CHARS:
            if truncate:
                # Cut AFTER redaction: every full credential is already a
                # placeholder, so the cut can only fall in plain text or inside
                # ``[REDACTED: …]`` — never mid-secret.
                banner = banner[:MAX_BANNER_CHARS]
            else:
                return "", (
                    f"banner exceeds {MAX_BANNER_CHARS} chars once credentials are "
                    "masked — masking can lengthen the text, so shorten the banner"
                )
    return banner, None


def banner_unsupported_for(slot_key: str, banner: Any) -> str | None:
    """Refuse a banner on a channel-bound loop; ``None`` when it is fine.

    ``banner`` shortens the DASHBOARD transcript row, and nothing else. ``_fire``
    routes a channel key to ``_fire_slack_nudge`` / ``_fire_discord_nudge`` /
    ``_fire_webex_nudge``, none of which reads ``loop.banner`` -- both read sites
    live inside ``_fire_dashboard_nudge``. Accepting the field there stored a
    setting the runtime can never honour, and the caller got a 200, so the only
    way to discover it was to notice the row never changed.

    Blank is not "setting a banner" -- ``banner=""`` is the default every
    channel-bound caller already passes, so treating absence as a refusal would
    break all of them. A non-``str`` truthy value still counts as an attempt to
    set one, and is reported as the channel problem it is.
    """
    if not is_channel_key(slot_key):
        return None
    if isinstance(banner, str) and not banner.strip():
        return None
    if banner is None or banner is False:
        return None
    return (
        "banner is not supported for a channel-bound loop "
        f"({slot_key.split(':', 1)[0]}:): the nudge IS the turn's input there, so "
        "there is no separate transcript row to shorten"
    )


def banner_is_echoed_projection(current: Any, banner: Any) -> bool:
    """True when *banner* re-sends a stored banner that scrubbing would SHORTEN.

    The banner twin of :func:`message_is_echoed_projection`, and it answers for the
    same two shapes: the projection a client was served, and the raw stored text a
    client that did not edit sends back. Both destroy operator text, because applying
    either stores the redaction over the original.

    Gated on the scrub actually changing the stored value, which is the part the message
    guard does not need: a banner the scrub leaves ALONE projects to itself, so an equal
    incoming value stores the identical bytes -- an idempotent set, not data loss, and
    the only way PATCH can quiet a running loop.

    Raises ``PlatformCompositionError`` when the policy cannot compose; the caller
    answers with a 503.
    """
    stored = getattr(current, "banner", None)
    if current is None or banner is None or not isinstance(stored, str):
        return False
    served = scrub_loop_text(stored)
    if served == stored:
        return False
    return banner == served or banner == stored


def message_is_echoed_projection(current: Any, message: Any) -> bool:
    """True when *message* is the stored one, either raw or as its scrubbed projection.

    THE single spelling of this predicate, and it has exactly ONE caller.
    ``authorize_and_update_nudge`` evaluates it once against the row it is about to
    write, so the decision rests on the same read the write uses rather than on a
    second read an intervening update could have moved.

    Both arms answer the same question -- did the operator edit anything? -- and the
    RAW arm is the load-bearing one, because ``GET`` serves the stored message
    verbatim: a client that saves without editing sends back text that is not its own
    projection, so matching only the projection let the inbound redaction rewrite a
    stored instruction the operator never touched, with no way back to the original.

    Raises ``PlatformCompositionError`` on a host that cannot compose its policy; the
    caller answers for that with a 503.
    """
    if current is None or message is None:
        return False
    stored = getattr(current, "message", None)
    return message == stored or message == scrub_loop_text(stored)


async def authorize_and_update_nudge(
    *,
    svc: Any,
    loop_id: str,
    message: Any = None,
    idle_secs: Any = None,
    max_cycles: Any = None,
    active: Any = None,
    fresh_run: bool = False,
    max_runtime_secs: Any = None,
    banner: Any = None,
    judge: Any = None,
    #: The subject to start observing, or ``None`` to leave the loop's own alone. There is
    #: no clear spelling, for the reason the tool surface gives: a loop that silently lost
    #: its watch through a metadata edit would look armed and observe nothing.
    watch: Any = None,
    expect_fingerprint: Any = None,
    #: Why a pause stops the loop, recorded as its ``stopped_reason``; only with
    #: ``active=False``. ``None`` lets the service record ``manual``. An app reaches this
    #: only through ``AppNudges.update``, which prefixes its marker with its own name.
    stopped_reason: str | None = None,
    #: Re-taken by the service on the live row under its lock (``svc.update``); when
    #: it fails there nothing is written and the update is refused 409.
    precondition: Callable[[Any], bool] | None = None,
    source: str,
    caller: str = "",
) -> tuple[Any | None, str | None, int]:
    """Validate + audit + apply a loop update; return ``(loop, error, status)``.

    ``fresh_run`` is the caller's statement that a revival here is the user's
    own resume (the dashboard route passes it); the service then resets only the
    counter behind a spent bound -- a spent cycle cap zeroes the count, a spent
    time budget re-anchors the clock -- and keeps the rest, so a paused loop
    resumes from its breakpoint. The ``monitor_update`` applier leaves it unset,
    so an agent raising its own bound buys the increment it asked for.

    The update-side twin of :func:`authorize_and_add_nudge`, and for the same
    reason it lives here rather than in the HTTP handler: ``message`` is the
    field that gets PERSISTED and re-injected into chat (or posted to a
    messaging channel) on every fire, so its redaction must sit at a
    transport-agnostic chokepoint. Redacting only on the arm path would make an
    update a trivial bypass of the arm-time guard, and putting the guard in the
    HTTP layer would leave any future non-HTTP caller uncovered.

    Enforces, in order: type/length validation of ``message`` (a non-string
    yields 400 rather than a ``len()`` TypeError 500), integer coercion of
    ``idle_secs``/``max_cycles`` (matching the arm handler, so ``"abc"``/``[]``
    is a 400 and not a 500), credential + exfiltration-URL redaction, then an
    AUDIT-OR-DENY critical ``invoked`` event BEFORE the mutation — if that write
    fails the update is DENIED with 503, because a recurring instruction that
    drives unattended turns must never be rewritten unaudited.

    Ownership is NOT checked here: ``loop_id`` is opaque and this module has no
    session identity. Callers that have one (the ``monitor_update`` MCP tool)
    resolve the id from their own binding key so a cross-session update is
    unrepresentable; the REST route is user-token gated for the dashboard UI.
    """
    loop_id = (loop_id or "").strip()

    def _audit(outcome: str, err: str | None = None, **extra: Any) -> None:
        try:
            sel().log_tool_invocation(
                session_key=str(extra.pop("session_key", "")),
                source=source,
                tool_name="autonudge_update",
                outcome=outcome,
                error=err or "",
                metadata={"loop_id": loop_id, "caller": caller, **extra},
            )
        except Exception:  # noqa: BLE001 - auditing must never break the flow
            logger.warning("autonudge update audit failed", exc_info=True)

    def _deny(reason: str, status: int) -> tuple[None, str, int]:
        _audit("denied", reason)
        return None, reason, status

    if svc is None:
        _audit("error", "autonudge disabled")
        return None, "auto-nudge disabled (KIROCREW_AUTONUDGE is 0/false/no)", 503
    if not loop_id:
        return _deny("loop_id required", 400)
    # ONE read serving BOTH consumers below. Called directly, NOT behind a ``hasattr``
    # probe, which would fail open and hide an attribute-name error at runtime.
    row = svc.get_by_id(loop_id)
    if message is not None:
        if not isinstance(message, str):
            return _deny("message must be a string", 400)
        if len(message) > 8000:
            return _deny("message too long (max 8000 chars)", 400)
        # A client that RE-SUBMITS the served projection has not edited the message, so
        # applying it would destroy the stored instruction with no error and no warning.
        try:
            resubmitted_projection = message_is_echoed_projection(row, message)
        except PlatformCompositionError:
            return _deny(
                "Safety checks are temporarily unavailable, so this goal cannot "
                "be saved. If this keeps happening, restart Kiro Crew.",
                503,
            )
        if resubmitted_projection:
            message = None
            # NOT silent: a caller that really did mean this exact text can see why it
            # had no effect, since the popover sends `message` only when it was edited.
            logger.info(
                "autonudge update: dropped a `message` identical to the stored one "
                "(raw or scrubbed) (loop=%s, source=%s); the stored message "
                "is unchanged.",
                scrub_loop_text(loop_id),
                source,
            )
    if message is not None:
        message, _ = redact_exfiltration_urls(message)
        message, _ = redact_credentials(message)
    if banner is not None:
        # The same overwrite the message guard above prevents, on the field it did not
        # cover: nulling means "leave unchanged" on this path, so the stored text stands.
        try:
            if banner_is_echoed_projection(row, banner):
                logger.info(
                    "autonudge update: dropped a `banner` identical to the stored one "
                    "(raw or scrubbed) (loop=%s, source=%s); the stored "
                    "banner is unchanged.",
                    scrub_loop_text(loop_id),
                    source,
                )
                banner = None
        except PlatformCompositionError:
            return _deny(
                "Safety checks are temporarily unavailable, so this goal cannot "
                "be saved. If this keeps happening, restart Kiro Crew.",
                503,
            )
    if (
        getattr(row, "default_patrol", False) is True
        and getattr(row, "self_armed", False) is True
        and any(field is not None for field in (message, banner, judge, watch))
    ):
        # A crewmate thread's gateway default patrol fires only while it carries the
        # fixed patrol (``conductor_patrol.is_fixed_patrol_payload``). An edit of what
        # its wake says would leave it active and never waking, so it is refused
        # before anything is written; bounds and pause/resume still apply.
        return _deny(DEFAULT_PATROL_EDIT_REFUSAL, 409)
    if banner is not None:
        # Optional and display-only; ``None`` reached here means "leave
        # unchanged" and was filtered by the caller, so a value present now is a
        # set-or-clear request. The sequence lives in ``normalize_banner``,
        # shared with the arm path; the refusal routes through THIS path's
        # ``_deny`` so it lands in this path's SEL audit.
        banner, banner_error = normalize_banner(banner, absent_ok=False)
        if banner_error:
            return _deny(banner_error, 400)
        if banner:
            # An OPAQUE ``loop_id`` with no slot key, so the refusal needs the stored
            # row -- taken from the single read above, which the write also uses.
            bound = row
            if bound is not None:
                banner_channel_error = banner_unsupported_for(
                    getattr(bound, "slot_key", ""), banner
                )
                if banner_channel_error:
                    return _deny(banner_channel_error, 400)
    try:
        # Reject non-integral values rather than silently truncating: idle_secs
        # 59.9 must not become 59, and `Infinity` (legal JSON in many parsers)
        # raises OverflowError from int(), which would surface as a 500.
        for _name, _val in (
            ("idle_secs", idle_secs),
            ("max_cycles", max_cycles),
            ("max_runtime_secs", max_runtime_secs),
        ):
            if _val is None or isinstance(_val, bool):
                continue
            if isinstance(_val, float) and not _val.is_integer():
                return _deny(f"{_name} must be a whole number", 400)
        idle_secs = None if idle_secs is None else int(idle_secs)
        max_cycles = None if max_cycles is None else int(max_cycles)
    except (TypeError, ValueError, OverflowError):
        return _deny("idle_secs, max_cycles and max_runtime_secs must be integers", 400)
    if max_runtime_secs is not None:
        try:
            max_runtime_secs = validate_runtime_secs(max_runtime_secs, allow_unbounded=True)
        except ValueError as exc:
            return _deny(str(exc), 400)
    # ``active`` must be a real boolean. bool("false") is True, so accepting a
    # JSON string would turn an explicit pause request into a RESUME — the
    # opposite of what the caller asked for on a loop that runs tools
    # unattended.
    if active is not None and not isinstance(active, bool):
        return _deny("active must be a boolean", 400)
    if stopped_reason is not None and (
        active is not False or not isinstance(stopped_reason, str) or not stopped_reason
    ):
        return _deny("stopped_reason is recorded only on a pause (active false)", 400)

    def _critical_invoked_audit() -> None:
        sel().log_tool_invocation(
            session_key=loop_id,
            source=source,
            tool_name="autonudge_update",
            outcome="invoked",
            critical=True,
            metadata={
                "loop_id": loop_id,
                "fields": sorted(
                    k
                    for k, v in (
                        ("message", message),
                        ("idle_secs", idle_secs),
                        ("max_cycles", max_cycles),
                        ("max_runtime_secs", max_runtime_secs),
                        ("active", active),
                        ("banner", banner),
                        ("watch", watch),
                        ("stopped_reason", stopped_reason),
                    )
                    if v is not None
                ),
                "caller": caller,
            },
        )

    try:
        await asyncio.get_running_loop().run_in_executor(None, _critical_invoked_audit)
    except Exception:  # noqa: BLE001 - fail closed: no audit ⇒ no mutation
        logger.error("autonudge update denied: SEL audit unavailable", exc_info=True)
        return None, "audit log unavailable — nudge loop not updated", 503
    try:
        loop = await svc.update(
            loop_id,
            message=message,
            idle_secs=idle_secs,
            max_cycles=max_cycles,
            active=active,
            fresh_run=fresh_run,
            max_runtime_secs=max_runtime_secs,
            banner=banner,
            judge=judge,
            watch=watch,
            expect_fingerprint=expect_fingerprint,
            stopped_reason=stopped_reason,
            precondition=precondition,
        )
    except AutoNudgeStaleBaseline:
        # Refused under the store's own lock, so the newer goal is still there. 409 rather
        # than a silent success: last-write-wins would destroy a change never seen.
        _audit("denied", "stale baseline — nudge loop not updated")
        return None, STALE_GOAL_BASELINE_ERROR, 409
    except NudgeAdmissionRefused as exc:
        return _deny(str(exc), admission_refusal_status(exc))
    except ValueError as exc:
        return _deny(str(exc), 400)
    except Exception as exc:  # noqa: BLE001 - audit the failure, then propagate
        _audit("error", f"svc.update failed: {type(exc).__name__}")
        raise
    if loop is None:
        if precondition is not None:
            return _deny("the loop changed before the update; nothing was applied", 409)
        return _deny("loop not found", 404)
    _audit("success", session_key=loop.slot_key)
    return loop, None, 200


# A monitor write whose caller was cancelled keeps running to its own end
# (activation or rollback); the reference keeps the task alive until then.
_DETACHED_ARMS: set[asyncio.Future[Any]] = set()


def _settle_detached_arm(task: asyncio.Future[Any]) -> None:
    _DETACHED_ARMS.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("monitor arm failed after its caller was cancelled", exc_info=task.exception())


class _ArmDenied(Exception):
    """An arm the binding checks refuse: *reason* and its HTTP *status*."""

    def __init__(self, reason: str, status: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


class _ArmBinding(NamedTuple):
    """What the binding checks of an arm found (:func:`_authorize_arm_binding`)."""

    admission_check: Callable[[], bool]
    self_armed: bool
    self_recorded: bool
    patrol_granted: bool


def _authorize_arm_binding(
    state: NudgeAuthzState,
    slot_key: str,
    *,
    initiator_slot_key: str,
    audit: Callable[[str], None],
    patrol: dict[str, Any],
) -> _ArmBinding:
    """Who may arm on *slot_key*: the session must be routable or the dashboard slot must
    exist, a crew or member slot admits only its own turn (or the default patrol, with
    *patrol* the arguments ``admits_member_default_patrol`` reads), and the slot must
    host a loop (:func:`loop_hosting_refusal`). Raises :class:`_ArmDenied`. Shared by
    :func:`authorize_and_add_nudge` and :func:`authorize_arm`.
    """
    admission_check: Callable[[], bool]
    # Set only on the dashboard branch, when a crew/member slot is armed by its
    # own turn; channel-bound loops have no slot mode and stay False.
    self_armed = False
    # Whether the keystone-gated self-arm record is written for this loop: a
    # crew/member self-arm, or a conductor slot armed by its own turn -- the
    # record is what lets that loop's wake reset the conversation
    # (``session_directive_apply``). The ``self_armed`` bit's meaning is unchanged.
    self_recorded = False
    # Set when a member slot admits the gateway's fixed default patrol from outside
    # (``admits_member_default_patrol``): its trust entry is a default-patrol grant.
    patrol_granted = False
    if is_channel_key(slot_key):
        # Channel-bound loop (Slack / Discord ...). Validate the session is
        # routable so a nudge fired later has somewhere to reply.
        if slot_key.startswith("slack:"):
            sessions = getattr(state, "sessions", None)
            if sessions is None:
                raise _ArmDenied(f"unknown slack session {slot_key}", 404)
            channel = sessions.get_channel(slot_key)
            if channel is None:
                raise _ArmDenied(f"unknown slack session {slot_key}", 404)

            def _slack_admission() -> bool:
                return sessions.get_channel(slot_key) is channel

            admission_check = _slack_admission
        elif slot_key.startswith("discord:"):
            # Deny-by-default (mirrors the Discord inbound allowlist): only DM
            # sessions of ALLOWLISTED users, and only the user's CURRENT
            # session key exactly as the dispatcher derives it. Anything else
            # would let an authenticated caller mint loops that DM arbitrary
            # Discord users through the agent.
            transports = getattr(state, "channel_transports", None) or {}
            transport = transports.get("discord")
            dispatcher = transport.dispatcher if transport is not None else None
            if transport is None or dispatcher is None:
                raise _ArmDenied("discord transport not running", 404)
            parts = slot_key.split(":")
            if len(parts) < 4 or parts[2] != "direct":
                raise _ArmDenied(f"unsupported discord session {slot_key} (DM sessions only)", 400)
            user_id = parts[3]
            if not dispatcher.is_authorized(user_id):
                raise _ArmDenied("discord user is not in the allowed_user_ids allowlist", 403)
            try:
                current_key = dispatcher.current_session_key(user_id)
            except Exception:
                current_key = ""
            if slot_key != current_key:
                raise _ArmDenied(
                    "discord session key does not match the user's current session", 404
                )
            authorized_transport = transport
            authorized_dispatcher = dispatcher

            def _discord_admission() -> bool:
                try:
                    return (
                        (getattr(state, "channel_transports", None) or {}).get("discord")
                        is authorized_transport
                        and authorized_dispatcher.is_authorized(user_id)
                        and authorized_dispatcher.current_session_key(user_id) == slot_key
                    )
                except Exception:
                    return False

            admission_check = _discord_admission
        elif slot_key.startswith("webex:"):
            # Deny-by-default, mirroring the Discord branch and for the same
            # reason: an authenticated caller must not be able to mint a loop that
            # DMs an arbitrary Webex user through the agent. DM sessions of
            # allow-listed people only, and only the user's CURRENT key exactly as
            # the dispatcher derives it.
            transports = getattr(state, "channel_transports", None) or {}
            transport = transports.get("webex")
            dispatcher = transport.dispatcher if transport is not None else None
            if transport is None or dispatcher is None:
                raise _ArmDenied("webex transport not running", 404)
            parts = slot_key.split(":")
            if len(parts) < 4 or parts[2] != "direct":
                raise _ArmDenied(f"unsupported webex session {slot_key} (DM sessions only)", 400)
            email = parts[3]
            if not transport.is_authorized(email):
                raise _ArmDenied("webex user is not in the allowed_emails allowlist", 403)
            try:
                current_key = dispatcher.current_session_key(email)
            except Exception:
                current_key = ""
            if slot_key != current_key:
                raise _ArmDenied("webex session key does not match the user's current session", 404)
            authorized_transport = transport
            authorized_dispatcher = dispatcher

            def _webex_admission() -> bool:
                try:
                    return (
                        (getattr(state, "channel_transports", None) or {}).get("webex")
                        is authorized_transport
                        and authorized_transport.is_authorized(email)
                        and authorized_dispatcher.current_session_key(email) == slot_key
                    )
                except Exception:
                    return False

            admission_check = _webex_admission
        else:
            raise _ArmDenied(f"unsupported channel session {slot_key}", 400)
    else:
        if slot_key not in state._slots:
            raise _ArmDenied(f"unknown slot {slot_key}", 404)
        authorized_slot = state._slots.get(slot_key)
        if authorized_slot is None:
            raise _ArmDenied(f"unknown slot {slot_key}", 404)
        slot_mode = str(getattr(authorized_slot, "mode", ""))
        if slot_mode in _EXTERNAL_ARM_REFUSED_MODES:
            # Crew/member slots refuse an arm from OUTSIDE the session (a cron,
            # another session, an app) -- nothing may inject work into a
            # member's thread. The session's OWN turn arming a loop on itself is
            # the one admitted case, because a member that cannot schedule its
            # own wake is a resident agent that never wakes: the conductor
            # member thread went silent for a night exactly this way, with the
            # MCP tool reporting the arm as "requested" and the store holding no
            # loop. Audited under its own outcome so the trail distinguishes
            # "member armed itself" from an ordinary success.
            if is_self_arm(slot_key, initiator_slot_key):
                audit("self_armed")
            elif admits_member_default_patrol(slot_mode=slot_mode, slot_key=slot_key, **patrol):
                # The gateway's fixed ledger patrol on the attested caller's own
                # member thread. Its trust entry is a DEFAULT-PATROL grant, not a
                # self-arm: the fire-time guard admits its wakes only while the
                # stored loop still carries the fixed patrol, and it vouches for no
                # conversation reset. The thread's own ``monitor_start`` replaces it.
                patrol_granted = True
                audit("default_patrol_admitted")
            else:
                raise _ArmDenied(external_arm_refusal(slot_mode), 409)
            self_armed = True
        self_recorded = self_armed or (
            str(getattr(authorized_slot, "agent", "") or "") in WAKE_RESET_AGENTS
            and is_self_arm(slot_key, initiator_slot_key)
        )
        hosting_refusal = loop_hosting_refusal(authorized_slot)
        if hosting_refusal:
            raise _ArmDenied(hosting_refusal, 403)

        def _dashboard_admission() -> bool:
            current = state._slots.get(slot_key)
            current_mode = str(getattr(current, "mode", ""))
            # A self-armed loop keeps its slot's crew/member mode by
            # construction; what it must NOT do is follow the slot into a
            # DIFFERENT mode between authorization and commit. An externally
            # armed loop keeps the original rule: never into crew/member.
            mode_ok = (
                current_mode == slot_mode
                if self_armed
                else current_mode not in _EXTERNAL_ARM_REFUSED_MODES
            )
            return (
                current is authorized_slot
                and mode_ok
                and not bool(getattr(authorized_slot, "is_closing", False))
                and not loop_hosting_refusal(current)
            )

        admission_check = _dashboard_admission
    return _ArmBinding(admission_check, self_armed, self_recorded, patrol_granted)


def authorize_arm(
    state: NudgeAuthzState,
    slot_key: str,
    *,
    initiator_slot_key: str,
    source: str,
    caller: str,
    tool_name: str,
) -> tuple[Callable[[], bool] | None, str, int]:
    """The binding checks :func:`authorize_and_add_nudge` makes, for an arm that adds no
    loop (a ``monitor_watch`` delivered on MCP events). Answers ``(admission_check, "",
    200)``, the check to ask again just before the arm lands, or ``(None, reason,
    status)``; every outcome is audited under *tool_name*, a refusal as ``denied``."""

    def _audit(outcome: str, err: str = "") -> None:
        try:
            sel().log_tool_invocation(
                session_key=slot_key,
                source=source,
                tool_name=tool_name,
                outcome=outcome,
                error=err,
                metadata={"slot_key": slot_key, "caller": caller},
            )
        except Exception:  # noqa: BLE001 - auditing must never break the flow
            logger.warning("arm audit failed", exc_info=True)

    if not slot_key:
        _audit("denied", "session_key (or slot_key) required")
        return None, "session_key (or slot_key) required", 400
    try:
        found = _authorize_arm_binding(
            state,
            slot_key,
            initiator_slot_key=initiator_slot_key,
            audit=_audit,
            # No default patrol: that one is a prompt loop of the gateway's own.
            patrol={
                "attested_caller_slot_key": "",
                "caller": caller,
                "default_patrol": False,
                "watch": "",
                "message": "",
                "idle_secs": 0,
                "max_cycles": 0,
                "max_runtime_secs": 0,
                "gate": False,
                "monitor": None,
                "judge": None,
                "banner": "",
                "stop_sentinel_path": "",
            },
        )
    except _ArmDenied as denied:
        _audit("denied", denied.reason)
        return None, denied.reason, denied.status
    return found.admission_check, "", 200


async def audit_arm(
    slot_key: str, *, source: str, caller: str, tool_name: str, metadata: dict[str, Any]
) -> str:
    """The critical ``invoked`` audit of an arm :func:`authorize_arm` admitted, written as
    :func:`authorize_and_add_nudge` writes its own before anything is armed: synchronously,
    off the event loop. ``""`` once written; the refusal when it cannot be (fail closed:
    no audit, no arm)."""

    def _critical_invoked_audit() -> None:
        sel().log_tool_invocation(
            session_key=slot_key,
            source=source,
            tool_name=tool_name,
            outcome="invoked",
            critical=True,
            metadata={"slot_key": slot_key, "caller": caller, **metadata},
        )

    try:
        await asyncio.get_running_loop().run_in_executor(None, _critical_invoked_audit)
    except Exception:  # noqa: BLE001 - fail closed: no audit means no arm
        logger.error("%s arm denied: SEL audit unavailable", tool_name, exc_info=True)
        return "audit log unavailable — watch not set up"
    return ""


async def authorize_and_add_nudge(
    *,
    svc: Any,
    state: NudgeAuthzState,
    slot_key: str,
    message: str,
    idle_secs: int = 60,
    max_cycles: int = 0,
    stop_sentinel_path: str = "",
    max_runtime_secs: int = 0,
    banner: str = "",
    source: str,
    caller: str = "",
    # UNGATED by default: this chokepoint is shared with callers whose work is not
    # a pull request (an app's own timer, a goal loop), and inferring a monitor from
    # a message that merely mentions one PR throttles those and can deactivate them
    # outright. The monitor_start surfaces pass ``gate=True`` themselves.
    gate: bool = False,
    #: The wake judge's brief, passed through to the loop record unchanged. This
    #: chokepoint owns the banner cap and both redaction passes, but not this: the
    #: brief is bounded by ``validate_judge_spec`` at the tool surface the owner
    #: typed it at, which is where a refusal can name a field they can fix.
    judge: dict | None = None,
    #: The subject to observe, for the one subject an instruction cannot name. Passed
    #: straight through to the service, which owns both what it means and the fold that
    #: makes a named watch gate on its own. Bounded at the tool surface by the schema's
    #: allowed set, for the reason the judge brief is bounded there: a refusal should name
    #: a field the caller can fix.
    watch: str = "",
    monitor: MonitorState | None = None,
    replace_existing: bool = True,
    # Opt-in for the session-directive re-arm path ONLY: with
    # ``replace_existing=False`` it permits displacing a retained row whose
    # stop the SYSTEM imposed (an approval stall, a spent cap or budget, a
    # finished or vanished subject — the ``_stopped_row_is_replaceable``
    # allowlist), so such a row cannot deadlock the re-arm that
    # monitor_update's own refusal message prescribes. Consumer-recorded
    # stops (manual pauses, user stops, session-close retention, research
    # tombstones, quarantined records) stay refused as retained evidence.
    # Dashboard REST creates never set it: their documented contract is
    # any-record 409, preserving retained inspection records.
    replace_stopped: bool = False,
    expected_existing_monitor_id: str | None = None,
    expected_existing_config_generation: int | None = None,
    # Binding key of the session whose OWN TURN issued this arm request, or ""
    # when the caller has no such provenance (REST, workflow ctx.nudge, apps).
    # Decides the crew/member self-arm exception -- see ``is_self_arm``.
    initiator_slot_key: str = "",
    creation_surface: MonitorCreationSurface = MonitorCreationSurface.DASHBOARD,
    grant_owner_provider_credentials: bool = False,
    #: Arm the gateway's default conductor patrol (``NudgeLoop.default_patrol``):
    #: set by ``conductor_patrol`` alone, and only on a prompt loop.
    default_patrol: bool = False,
    #: Binding key of the session a dispatch route ATTESTED as its caller (transport
    #: attestation plus execution record), or "". Set by ``conductor_patrol`` alone;
    #: it admits nothing but the fixed default patrol on that caller's own member
    #: thread (``admits_member_default_patrol``).
    attested_caller_slot_key: str = "",
) -> tuple[Any | None, str | None, int]:
    """Validate + authorize + arm a nudge loop; return ``(loop, error, status)``.

    The single chokepoint shared by the ``POST /api/autonudge`` REST handler and
    the workflow ``ctx.nudge`` bridge, so BOTH enforce identical slot/channel
    ownership checks (dashboard slot must exist; Slack session must be routable;
    Discord DM must be an allowlisted user's CURRENT session — deny-by-default),
    the 8000-char message limit, and sensitive-``stop_sentinel_path`` refusal.
    ``slot_key`` must already be the resolved binding key (bare ``chat-N-TS`` for
    dashboard, ``slack:``/``discord:`` for channels) — callers that hold a
    namespaced session key map it first (``autonudge.binding_key_for``).
    ``source`` tags the SEL audit (``"dashboard"`` for REST, ``"workflow"`` for
    ctx.nudge).

    SEL AUDIT: emits an event for EVERY outcome — ``denied`` for each
    validation/authorization rejection, ``error`` for a disabled service or an
    ``svc.add`` failure, ``success`` for an armed loop — so an attempted
    cross-session or disallowed nudge always leaves a security audit trail
    (backend-security-controls rule). Never raises for a validation/authz
    failure — returns the ``(error, status)`` so the REST handler can map it to
    an HTTP response and the workflow bridge can log-and-skip.
    """
    slot_key = (slot_key or "").strip()
    message = (message or "").strip()
    # The nudge message is LLM-influenced (workflow-authored ctx.nudge and
    # agent-issued monitor_start alike), gets PERSISTED to the loop store, and
    # is later re-injected into chat / posted to messaging channels on every
    # fire. Redact credential patterns and exfiltration URLs at this single
    # chokepoint so no delivery surface can leak them (same guard as other
    # LLM-influenced output paths; backend-security-controls).
    if message:
        message, _ = redact_exfiltration_urls(message)
        message, _ = redact_credentials(message)
    audit_tool = "monitor_watch" if monitor is not None else "autonudge_start"

    def _audit(outcome: str, err: str | None = None) -> None:
        try:
            sel().log_tool_invocation(
                session_key=slot_key,
                source=source,
                tool_name=audit_tool,
                outcome=outcome,
                error=err or "",
                metadata={
                    "slot_key": slot_key,
                    "idle_secs": idle_secs,
                    "max_cycles": max_cycles,
                    "max_runtime_secs": max_runtime_secs,
                    "caller": caller,
                },
            )
        except Exception:  # noqa: BLE001 - auditing must never break the flow
            logger.warning("autonudge audit failed", exc_info=True)

    def _deny(reason: str, status: int) -> tuple[None, str, int]:
        _audit("denied", reason)
        return None, reason, status

    if svc is None:
        _audit("error", "autonudge disabled")
        return None, "auto-nudge disabled (KIROCREW_AUTONUDGE is 0/false/no)", 503
    if not getattr(svc, "accepting_mutations", True):
        return _deny(SERVICE_SHUTTING_DOWN_MESSAGE, 503)
    monitor_wake_instructions = ""
    if monitor is not None:
        monitor_wake_instructions = monitor.wake_instructions
        if len(monitor_wake_instructions) > MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS:
            return _deny(
                "wake_instructions too long " f"(max {MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS} chars)",
                400,
            )
        monitor_wake_instructions, _ = redact_exfiltration_urls(monitor_wake_instructions)
        monitor_wake_instructions, _ = redact_credentials(monitor_wake_instructions)
        if len(monitor_wake_instructions) > MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS:
            return _deny(
                "wake_instructions too long after redaction "
                f"(max {MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS} chars)",
                400,
            )
    if not slot_key or not message:
        return _deny("session_key (or slot_key) and message required", 400)
    try:
        max_runtime_secs = validate_runtime_secs(max_runtime_secs, allow_unbounded=True)
    except ValueError as exc:
        return _deny(str(exc), 400)
    # Decidable from the ARGUMENTS alone (slot_key is in hand here), so it sits
    # with the other cheap shape guards rather than beside the banner
    # normalization further down: reaching that point first requires passing
    # channel-session validation, which would answer an unroutable channel +
    # banner request with a 404 about the session and leave the banner problem
    # undiagnosed. The full reasoning is in ``banner_unsupported_for``.
    banner_channel_error = banner_unsupported_for(slot_key, banner)
    if banner_channel_error:
        return _deny(banner_channel_error, 400)
    try:
        admission_check, self_armed, self_recorded, patrol_granted = _authorize_arm_binding(
            state,
            slot_key,
            initiator_slot_key=initiator_slot_key,
            audit=_audit,
            patrol={
                "attested_caller_slot_key": attested_caller_slot_key,
                "caller": caller,
                "default_patrol": default_patrol,
                "watch": watch,
                "message": message,
                "idle_secs": idle_secs,
                "max_cycles": max_cycles,
                "max_runtime_secs": max_runtime_secs,
                "gate": gate,
                "monitor": monitor,
                "judge": judge,
                "banner": banner,
                "stop_sentinel_path": stop_sentinel_path,
            },
        )
    except _ArmDenied as denied:
        return _deny(denied.reason, denied.status)
    # Asked after the binding checks, so an unroutable session still answers 404.
    slack_hosting_refusal = await slack_thread_hosting_refusal(
        getattr(state, "sessions", None), slot_key
    )
    if slack_hosting_refusal:
        return _deny(slack_hosting_refusal, 403)
    if slot_key.startswith("slack:"):
        from kiro_crew.messaging.privacy_mode import is_restricted

        _slack_routable = admission_check

        def _slack_admission() -> bool:
            # The mode is read again as the arm commits: a thread switched to
            # Temporary or Incognito after the check above arms nothing.
            return _slack_routable() and not is_restricted(slot_key)

        admission_check = _slack_admission
    if len(message) > 8000:
        return _deny("message too long (max 8000 chars)", 400)
    if monitor is None:
        get_by_slot = getattr(svc, "get_by_slot", None)
        existing = get_by_slot(slot_key) if callable(get_by_slot) else None
        existing_monitor = getattr(existing, "monitor", None)
        # The service lets a non-default arm replace an ACTIVE default patrol even
        # mid-wake (``mutations._add_unserialized``); refusing here first would
        # turn that replacement back into a 409.
        displaces_default = bool(
            getattr(existing, "default_patrol", False) is True
            and getattr(existing, "active", False)
            and not default_patrol
        )
        if (
            isinstance(existing_monitor, MonitorState)
            and existing_monitor.wake_in_flight
            and not displaces_default
        ):
            return _deny(
                MONITOR_REPLACE_IN_FLIGHT,
                409,
            )
    stale_default_sentinel: Path | None = None
    if monitor is None:
        # ``banner`` is optional and display-only, so absent/blank is not an error —
        # it means "show the message, as always". Validated HERE rather than beside
        # the message redaction at the top so a rejection routes through ``_deny``
        # and lands in the SEL audit like every other refusal on this path. The
        # sequence itself lives in ``normalize_banner``, shared with the update path.
        # A monitor loop shows its wake row, not a banner, so this only applies to
        # message loops (the ``monitor is None`` arm).
        banner, banner_error = normalize_banner(banner, absent_ok=True)
        if banner_error:
            return _deny(banner_error, 400)
        stop_sentinel_path = (stop_sentinel_path or "").strip()
        if stop_sentinel_path and is_sensitive_path(stop_sentinel_path):
            return _deny("stop_sentinel_path points to a sensitive location", 400)
        # Auto-default: one per-session sentinel so multiple loops do not clash.
        # Keep the path only: ``add`` removes the stale file inside its admitted
        # transaction once the new row is durable, so an admission refusal or a
        # failed write cannot erase an existing loop's stop, and a cancelled caller
        # cannot leave the file behind.
        if not stop_sentinel_path:
            if is_channel_key(slot_key):
                stop_sentinel_path = resolve_stop_sentinel(slot_key)
            else:
                slot = state._slots.get(slot_key)
                if slot:
                    stop_sentinel_path = resolve_stop_sentinel(
                        slot_key, getattr(slot, "workspace", "default")
                    )
            if stop_sentinel_path:
                stale_default_sentinel = Path(stop_sentinel_path)

    # AUDIT-OR-DENY: the loop must never be armed unaudited. Emit a CRITICAL
    # ``invoked`` event BEFORE svc.add — ``critical=True`` writes synchronously
    # and re-raises on failure, so an unauditable arm is DENIED rather than
    # armed silently. The write is OFFLOADED to the default executor and
    # awaited (no-blocking-call-on-event-loop rule: a slow/wedged disk must not
    # freeze the gateway loop) — awaiting it preserves the audit-before-action
    # ordering and exception propagation. The terminal success event below is
    # then best-effort: if it fails, the armed loop is still covered by this
    # invoked record.
    def _audit_metadata() -> dict[str, Any]:
        if monitor is not None:
            return {
                "slot_key": slot_key,
                "kind": monitor.kind,
                "objective": monitor.objective,
                "cadence_secs": monitor.cadence_secs,
                "max_runtime_secs": monitor.budgets.max_runtime_secs,
                "max_agent_turns": monitor.budgets.max_agent_turns,
                "max_tokens": monitor.budgets.max_tokens,
                "max_provider_errors": monitor.budgets.max_provider_errors,
                "caller": caller,
                "self_armed": self_armed,
            }
        return {
            "slot_key": slot_key,
            "idle_secs": int(idle_secs),
            "max_cycles": int(max_cycles),
            "max_runtime_secs": int(max_runtime_secs),
            "caller": caller,
            "self_armed": self_armed,
        }

    def _critical_invoked_audit() -> None:
        sel().log_tool_invocation(
            session_key=slot_key,
            source=source,
            tool_name=audit_tool,
            outcome="invoked",
            critical=True,
            metadata=_audit_metadata(),
        )

    try:
        await asyncio.get_running_loop().run_in_executor(None, _critical_invoked_audit)
    except Exception:  # noqa: BLE001 - fail closed: no audit ⇒ no loop
        logger.error("autonudge arm denied: SEL audit unavailable", exc_info=True)
        return None, "audit log unavailable — nudge loop not armed", 503
    # AUTHENTICATED PROVENANCE, fail closed, and BEFORE the store is touched.
    # The persisted ``self_armed`` bit lives in an agent-writable store, so on
    # its own it authorizes nothing; the fire-time guard also requires the
    # keystone-gated record (``autonudge_selfarm``), which only gateway code
    # writes. The record needs the loop's id, so the id is minted HERE and
    # handed to the service rather than read back after the add. Writing the
    # record first is what makes the failure mode safe: a failed trust write
    # denies with the store untouched -- in particular a stopped loop this arm
    # would have displaced is still there -- instead of arming, failing to
    # record, and removing a loop to roll back (which took the displaced loop
    # with it). It also closes the ordering race a post-add write had: a
    # concurrent removal of the new loop now runs AFTER the entry exists, so its
    # revoke (``remove_sync``) finds and drops the entry. If the add itself
    # fails, the orphaned entry is forgotten best-effort below.
    # A kind the controller already lets use the owner's credentials on every
    # creation surface (GitHub, GitLab, a plugin that opts in) reads no recorded
    # grant, so its watch never touches the grant store.
    from kiro_crew.monitoring.controller import _channel_owner_credentials

    owner_credentials_grant = bool(
        monitor is not None
        and grant_owner_provider_credentials
        and creation_surface is MonitorCreationSurface.DASHBOARD
        and not _channel_owner_credentials(monitor.kind)
    )
    if owner_credentials_grant and expected_existing_monitor_id is not None:
        assert monitor is not None
        owner_credentials_grant = await asyncio.to_thread(
            autonudge_provider_trust.is_monitor_owner_credentials_recorded,
            expected_existing_monitor_id,
            slot_key,
            monitor.kind,
            monitor.target,
        )
    if owner_credentials_grant and (
        not callable(getattr(svc, "commit_monitor_replacement", None))
        or not callable(getattr(svc, "rollback_monitor_replacement", None))
    ):
        return _deny("monitor authorization requires a rollback-capable loop store", 503)
    reserved_loop_id: str | None = None
    if self_recorded or owner_credentials_grant:
        # Reserve a COLLISION-FREE id before touching the trust record. The
        # record is an upsert keyed by loop id, so an id already held by a live
        # loop would overwrite that loop's entry -- and the add's conflict
        # refusal would then forget it, revoking a loop this arm never owned.
        # Eight hex chars make that a 2^-32 event per arm; the check makes it
        # impossible rather than unlikely, and a service that cannot answer
        # the question (no ``get_by_id``) is a caller bug, not a reason to
        # guess, so the arm is denied.
        get_by_id = getattr(svc, "get_by_id", None)
        if not callable(get_by_id):
            return _deny("monitor authorization requires a loop store that can resolve ids", 503)
        for _attempt in range(8):
            candidate = uuid.uuid4().hex[:8]
            if get_by_id(candidate) is None:
                reserved_loop_id = candidate
                break
        if reserved_loop_id is None:
            return _deny("could not reserve a loop id — loop not armed", 503)
    if self_recorded:
        try:
            assert reserved_loop_id is not None
            if patrol_granted:
                await asyncio.to_thread(
                    record_self_arm, reserved_loop_id, slot_key, default_patrol=True
                )
            else:
                await asyncio.to_thread(record_self_arm, reserved_loop_id, slot_key)
        except OSError:
            if self_armed:
                logger.error("self-arm record unavailable; loop not armed", exc_info=True)
                return _deny("self-arm record unavailable — loop not armed", 503)
            # An ordinary slot needs no record to be armed: without one, its
            # wakes are simply refused a conversation reset (fail closed there).
            logger.warning("self-arm record unavailable; loop armed unrecorded", exc_info=True)
            self_recorded = False

    if owner_credentials_grant:
        assert monitor is not None and reserved_loop_id is not None
        try:
            await asyncio.to_thread(
                autonudge_provider_trust.prepare_monitor_owner_credentials,
                reserved_loop_id,
                slot_key,
                monitor.kind,
                monitor.target,
            )
        except OSError:
            if self_recorded:
                await asyncio.to_thread(forget_self_arm, reserved_loop_id)
            logger.error("monitor credential provenance unavailable; loop not armed", exc_info=True)
            return _deny("monitor credential authorization unavailable — loop not armed", 503)

    def _forget_orphaned_trust() -> None:
        if reserved_loop_id is None:
            return
        if self_recorded:
            forget_self_arm(reserved_loop_id)  # never raises
        if owner_credentials_grant:
            autonudge_provider_trust.forget_monitor_owner_credentials(reserved_loop_id)

    async def _write_and_activate() -> tuple[Any, str | None, int]:
        # The write, its grant activation and their rollback run as one unit: a
        # Stop that cancels the caller mid-write must not skip the activation
        # or the rollback, which would leave a watch with a prepared grant that
        # never activates, or a replaced watch that is never restored.
        try:
            if monitor is None:
                add_kwargs: dict[str, Any] = {
                    "slot_key": slot_key,
                    "message": message,
                    "idle_secs": int(idle_secs),
                    "max_cycles": int(max_cycles),
                    "stop_sentinel_path": stop_sentinel_path,
                    "max_runtime_secs": int(max_runtime_secs),
                    "banner": banner,
                    "admission_check": admission_check,
                    "gate": gate,
                    "creation_surface": creation_surface,
                }
                if stale_default_sentinel is not None:
                    # Conditional, like ``judge`` below: an arm with no default
                    # sentinel produces the kwargs it produced before this field existed.
                    add_kwargs["retire_stale_stop_sentinel"] = stale_default_sentinel
                if not replace_existing:
                    add_kwargs["replace_existing"] = False
                if judge:
                    # Only when there IS one, so a caller that armed no judge produces the
                    # same call it produced before this field existed.
                    add_kwargs["judge"] = dict(judge)
                if watch:
                    # Conditional for the reason ``judge`` is: the contract tests compare
                    # this dict by equality, so a caller that named no watch must produce
                    # the kwargs it produced before the field existed.
                    add_kwargs["watch"] = watch
                if replace_stopped:
                    add_kwargs["replace_stopped"] = True
                if self_armed:
                    # Conditional so the kwargs shape an external arm produces is
                    # unchanged (contract tests compare the dict by equality).
                    add_kwargs["self_armed"] = True
                if reserved_loop_id is not None:
                    add_kwargs["loop_id"] = reserved_loop_id
                if default_patrol:
                    # Conditional, like ``self_armed``: the contract tests compare this
                    # dict by equality, so every other caller's kwargs stay as they were.
                    add_kwargs["default_patrol"] = True
                loop = await svc.add(
                    **add_kwargs,
                )
            else:
                add_monitor_kwargs: dict[str, Any] = {
                    "slot_key": slot_key,
                    "kind": monitor.kind,
                    "target": monitor.target,
                    "objective": monitor.objective,
                    "cadence_secs": monitor.cadence_secs,
                    "budgets": monitor.budgets,
                    "wake_instructions": monitor_wake_instructions,
                    "wake_on_terminal": monitor.wake_on_terminal,
                    "admission_check": admission_check,
                    "creation_surface": creation_surface,
                }
                if monitor.also_wake_on:
                    add_monitor_kwargs["also_wake_on"] = list(monitor.also_wake_on)
                if not replace_existing:
                    add_monitor_kwargs["replace_existing"] = False
                if replace_stopped:
                    add_monitor_kwargs["replace_stopped"] = True
                if self_armed:
                    add_monitor_kwargs["self_armed"] = True
                if reserved_loop_id is not None:
                    add_monitor_kwargs["loop_id"] = reserved_loop_id
                if owner_credentials_grant:
                    add_monitor_kwargs["defer_replaced_trust_revocation"] = True
                if expected_existing_monitor_id is not None:
                    add_monitor_kwargs["expected_existing_monitor_id"] = (
                        expected_existing_monitor_id
                    )
                    add_monitor_kwargs["expected_existing_config_generation"] = (
                        expected_existing_config_generation
                    )
                loop = await svc.add_monitor(
                    **add_monitor_kwargs,
                )
        except NudgeAdmissionRefused as exc:
            await asyncio.to_thread(_forget_orphaned_trust)
            status = admission_refusal_status(exc)
            error = (
                "session changed before nudge arm committed"
                if exc.reason is NudgeAdmissionReason.SESSION_CHANGED
                else str(exc)
            )
            return _deny(error, status)
        except MonitorUpdateConflict as exc:
            await asyncio.to_thread(_forget_orphaned_trust)
            return _deny(str(exc), 409)
        except Exception as exc:  # noqa: BLE001 - audit the failure, then propagate
            await asyncio.to_thread(_forget_orphaned_trust)
            _audit("error", f"svc.add failed: {type(exc).__name__}")
            raise
        if owner_credentials_grant:
            try:
                await asyncio.to_thread(
                    autonudge_provider_trust.activate_monitor_owner_credentials,
                    loop.id,
                )
            except OSError:
                logger.error(
                    "monitor credential provenance unavailable after arm",
                    exc_info=True,
                )
                try:
                    rolled_back = await svc.rollback_monitor_replacement(loop.id)
                except Exception:  # noqa: BLE001 - report the committed state honestly
                    logger.error(
                        "monitor rollback failed after credential activation failure",
                        exc_info=True,
                    )
                    return loop, "monitor credential authorization and rollback unavailable", 503
                await asyncio.to_thread(_forget_orphaned_trust)
                if not rolled_back:
                    return None, "monitor changed while credential authorization failed", 409
                restored = (
                    "prior monitor restored"
                    if expected_existing_monitor_id is not None
                    else "monitor not armed"
                )
                return None, f"monitor credential authorization unavailable — {restored}", 503
            svc.commit_monitor_replacement(loop.id)
        try:
            success_metadata = (
                {"loop_id": loop.id, **_audit_metadata()}
                if monitor is not None
                else {
                    "loop_id": loop.id,
                    "idle_secs": loop.idle_secs,
                    "max_cycles": loop.max_cycles,
                    "caller": caller,
                }
            )
            sel().log_tool_invocation(
                session_key=slot_key,
                source=source,
                tool_name=audit_tool,
                outcome="success",
                metadata=success_metadata,
            )
        except Exception:  # noqa: BLE001 - armed loop already covered by ``invoked``
            logger.warning(
                "autonudge success audit failed (invoked event covers the arm)", exc_info=True
            )
        return loop, None, 200

    write = asyncio.ensure_future(_write_and_activate())
    # Gateway shutdown drains ``_inflight_adds``, so it waits for the grant's
    # activation or rollback too, not only for the store write inside it. Only
    # the real service has that drain; a stand-in without it skips this.
    inflight = getattr(svc, "_inflight_adds", None)
    if isinstance(inflight, set):
        inflight.add(write)
        write.add_done_callback(inflight.discard)
    try:
        loop, error, status = await asyncio.shield(write)
    except asyncio.CancelledError:
        _DETACHED_ARMS.add(write)
        write.add_done_callback(_settle_detached_arm)
        raise
    return loop, error, status
