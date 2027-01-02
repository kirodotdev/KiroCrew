"""Auto-nudge HTTP API — list / start / stop / update loops for chat slots."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from dataclasses import asdict, fields
from typing import Any

from aiohttp import web

from kiro_crew.apps.permissions import (
    CHAT_SLOTS_NOT_DECLARED,
    SESSION_APPROVAL_DISABLED,
    SESSION_APPROVAL_UNAVAILABLE,
    chat_slots_denial_cause,
)
from kiro_crew.autonudge import (
    NudgeAdmissionReason,
    NudgeAdmissionRefused,
    binding_key_for,
)
from kiro_crew.autonudge import enabled as _autonudge_enabled
from kiro_crew.autonudge import get_instance as _autonudge_get
from kiro_crew.autonudge import (
    is_channel_key,
    is_structured_monitor_loop,
)

# The security chokepoint lives in the transport-agnostic module (see its
# docstring); re-exported here so existing importers keep working. This file
# is intentionally a THIN HTTP mapping over it.
from kiro_crew.autonudge_authz import (  # noqa: F401 - re-exported
    STALE_GOAL_BASELINE_ERROR,
    admission_refusal_status,
    authorize_and_add_nudge,
    authorize_and_clear_monitor,
    authorize_and_stop_monitor,
    authorize_and_update_monitor,
    authorize_and_update_nudge,
    loop_hosting_refusal,
    resolve_stop_sentinel,
    slack_thread_hosting_refusal,
)
from kiro_crew.autonudge_service import event_bridge
from kiro_crew.autonudge_service.model import SERVICE_SHUTTING_DOWN_MESSAGE
from kiro_crew.autonudge_service.store_loader import ADDRESSING_FIELDS
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.dashboard.handlers.source_providers import (
    is_owner_dashboard_request,
    stale_owner_session_response,
)
from kiro_crew.dashboard.slot_ownership import (
    deny_app_slot_session_access,
    hold_for_chats,
    slot_not_found,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.monitoring.limits import runtime_ceiling_secs, validate_runtime_secs
from kiro_crew.monitoring.models import (
    DEFAULT_MONITOR_AGENT_TURNS,
    DEFAULT_MONITOR_CADENCE_SECS,
    DEFAULT_MONITOR_PROVIDER_ERRORS,
    DEFAULT_MONITOR_RUNTIME_SECS,
    DEFAULT_MONITOR_TOKENS,
    MAX_MONITOR_AGENT_TURNS,
    MAX_MONITOR_CADENCE_SECS,
    MAX_MONITOR_PROVIDER_ERRORS,
    MAX_MONITOR_TOKENS,
    MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS,
    MIN_MONITOR_CADENCE_SECS,
    MONITOR_STATE_VERSION,
    MONITOR_STOP_UNSUPPORTED_VERSION,
    MonitorBudgets,
    MonitorOutcome,
    MonitorState,
    monitor_frontend_contract,
    monitor_state_public_dict,
)
from kiro_crew.monitoring.registry import (
    REVIEW_READY,
    kind_supports_objective,
    publicly_armable_kinds,
)
from kiro_crew.platform import PlatformCompositionError, redact_via_context
from kiro_crew.sel import sel
from kiro_crew.session_ledger import ledger_key, render_snapshot
from kiro_crew.validation import ValidationError, validate_judge_spec

logger = logging.getLogger(__name__)

_CODE_DASHBOARD_OWNER_REQUIRED = "dashboard_owner_required"
_CODE_INTERNAL_SECRET_REQUIRED = "internal_secret_required"


async def ensure_gitlab_hosts_loaded() -> frozenset[str]:
    """Load provider host policy only when a monitor mutation needs it."""
    return await source_providers.ensure_gitlab_hosts_loaded()


def render_nudge_message(message: str, stop_sentinel_path: str | None) -> str:
    """Replace {{STOP_FILE}} template with the resolved sentinel path."""
    return message.replace("{{STOP_FILE}}", stop_sentinel_path or "")


async def compose_nudge_body(
    message: str, stop_sentinel_path: str | None, slot_key: str | None
) -> str:
    """Compose one nudge cycle's full body text — the shared fire-path composer.

    Applies :func:`render_nudge_message`'s template substitution and, when the
    loop's session has a non-empty, non-terminal work ledger, prefixes a
    compact snapshot of it so every cycle starts from the durable state
    instead of from transcript memory. Derived server-side at fire time;
    sessions without a ledger render exactly as before.

    The ledger read is filesystem I/O, so it runs in a worker thread — a slow
    or wedged filesystem costs this loop's snapshot, never the event loop.
    Best-effort throughout: a snapshot failure must not cost the nudge itself.
    """
    body = render_nudge_message(message, stop_sentinel_path)
    if slot_key:
        try:
            snapshot = await asyncio.to_thread(render_snapshot, ledger_key(slot_key))
        except Exception:
            logger.debug("nudge: ledger snapshot failed for %s", slot_key, exc_info=True)
            snapshot = ""
        if snapshot:
            return f"{snapshot}\n\n{body}"
    return body


def _redact_monitor_value(value: Any) -> Any:
    """Redact every string in provider-controlled monitor evidence."""
    if isinstance(value, str):
        return redact_via_context(value)
    if isinstance(value, dict):
        return {
            _redact_monitor_value(key): _redact_monitor_value(item) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_monitor_value(item) for item in value]
    return value


def _scrub_serialized_field(key: str, value: Any) -> Any:
    """The ONE per-field projection rule, shared by every reader of a loop.

    Three arms project a loop: ``_serialize``, the reducing arm of
    ``_serialize_for_legacy_reader``, and the gateway's ``autonudge_state``
    broadcast. All call HERE rather than assembling a payload of their own,
    because a second independent assembly serves raw whatever this rule scrubs --
    and ``stopped_reason`` is the field that exposes: agent-supplied free text,
    neither withheld nor mapped out of the reduced row, on a route with no owner
    gate.

    ``_redact_monitor_value`` carries the walk, and two of its properties are
    load-bearing here rather than incidental: a dict or list is WALKED instead of
    scrubbed as a unit, so ``judge`` and ``judge_last_verdict`` reach the popover
    as the objects it reads; and nested keys are walked WITHOUT the exemption
    below, because a nested key sharing one of those names addresses nothing.

    ``ADDRESSING_FIELDS`` is the loader's own set rather than a local copy,
    because two copies could drift the hole open, and a scrubbed id addresses
    nothing. ``goal_token`` is random hex the popover sends back as
    ``expect_fingerprint``, so a scrubbed token would refuse every save as a
    stale baseline. ``monitor`` is settled by the caller from the typed record
    through the same walk.
    """
    if key in ADDRESSING_FIELDS or key in ("goal_token", "monitor"):
        return value
    return _redact_monitor_value(value)


#: Served in place of a field ``_scrub_serialized_field`` could not scrub.
REDACTION_UNAVAILABLE_PLACEHOLDER = "[redaction unavailable]"


def _withhold_serialized_field(key: str, value: Any) -> Any:
    """The fallback for ``_scrub_serialized_field`` when the policy cannot compose.

    Exempt fields and numbers, booleans and None pass unchanged, so the frame still
    addresses its row. Every other value is replaced, because it is exactly what the
    scrub would have rewritten and nothing has scanned it.
    """
    if key in ADDRESSING_FIELDS or key in ("goal_token", "monitor"):
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return REDACTION_UNAVAILABLE_PLACEHOLDER


def _project_field(key: str, value: Any) -> Any:
    """``_scrub_serialized_field``, or its placeholder when the policy cannot compose.

    The REST readers render a loop after its mutation committed, so raising here
    answers 500 for an arm that happened. Each field is either scrubbed or replaced.
    """
    try:
        return _scrub_serialized_field(key, value)
    except PlatformCompositionError:
        return _withhold_serialized_field(key, value)


def _serialize(loop: Any) -> dict[str, Any]:
    """Serialize a loop for the REST surface, credential-scrubbing its text.

    DENYLIST, not allowlist: every field is scrubbed unless exempted by
    ``_scrub_serialized_field``, so a free-text field added to ``NudgeLoop`` later
    is covered without a scrub of its own. Non-string values are NOT skipped -- an
    agent-written store has no type discipline, so an ``isinstance(value, str)``
    early-out would serve a list of credentials verbatim. Redaction is shape-based
    and idempotent, so ordinary text round-trips unchanged.
    """
    payload = asdict(loop)
    # Read positions, dropped on EVERY projection rather than only the structured
    # one. A cursor is bookkeeping with no surface: it says nothing a reader could
    # act on, and it names each watched target, so publishing it discloses the
    # subject list without any reader being better off. ``asdict`` copies whatever
    # the dataclass holds, so a judge field joins these reads by existing -- which
    # is how this one did -- and the drop has to be here rather than in the
    # structured-monitor filter, which a plain loop never reaches.
    payload.pop("judge_cursors", None)
    payload.pop("judge_recent_verdicts", None)
    # Same class as a cursor, and dropped everywhere for the same reason: the
    # baseline names the identifiers of the remarks the loop has already been shown,
    # which is the watched subject's discussion by another name. No surface renders
    # it, so no reader is worse off without it.
    payload.pop("judge_pr_seen", None)
    for key, value in payload.items():
        payload[key] = _project_field(key, value)
    if loop.monitor is None:
        # Legacy clients predate structured monitors and require their exact shape.
        payload.pop("monitor", None)
    else:
        payload["monitor"] = _redact_monitor_value(monitor_state_public_dict(loop.monitor))
    return payload


def _serialize_monitor(loop: Any) -> dict[str, Any]:
    return _serialize(loop)


#: Legacy loop fields WITHHELD from a structured monitor's legacy projection.
#:
#: The legacy reads carry no owner gate, so what they may publish is decided by
#: ENTITLEMENT, not by convenience: a caller already reaching them is entitled to
#: know that something is monitoring this session, roughly how often, how far in
#: and in what state. It is not entitled to know WHAT is being watched. Each name
#: below is withheld for one of two reasons, and no withheld field is replaced by
#: a null, an empty string or a plausible default -- an absent field reads as
#: "this surface does not carry that", where a faked one reads as fact.
#:
#: OWNER-SCOPED, because it describes the subject or the evidence:
#:
#: * ``monitor`` -- the whole ``monitor_state_public_dict``: target URL,
#:   objective, kind, budgets, wake instructions, the provider-controlled
#:   observation payload and every fingerprint. Published only by
#:   ``/api/monitors`` and its per-slot sibling, both behind
#:   ``_require_monitor_owner``, and to owners only on the ``autonudge_state``
#:   websocket frame via ``broadcast_ws_owners``.
#: * ``message`` -- for a structured monitor this IS the wake instructions.
#:   Both arming paths set ``message=monitor.wake_instructions or "structured
#:   monitor"``, so returning the legacy field verbatim would publish
#:   owner-scoped text through a field that looks innocuous.
#: * ``banner`` -- the same class of agent-authored display text, and a monitor
#:   has no banner to describe.
#: * ``stop_sentinel_path`` -- a filesystem path, and the structured branch of
#:   ``_timer`` returns before the sentinel is ever tested.
#:
#: UNMAINTAINED on the structured path -- but two of these three have a TRUTHFUL
#: equivalent in the monitor's own state, so they are MAPPED (below) rather than
#: withheld. Withholding them was worse than an imprecise truth: the component
#: defaults an absent ``max_cycles`` to 0, whose label reads "0 = infinity", so
#: the panel asserted that a budget-bounded monitor runs forever. A default that
#: lies is a stronger falsehood than a slightly coarse number.
#:
#: ``stop_sentinel_path`` has no equivalent and stays withheld: the structured
#: branch of ``_timer`` returns before the sentinel is ever tested, and a
#: filesystem path is owner-scoped regardless.
#:
#: ``config_generation`` is internal fence bookkeeping -- the token the
#: structural-terminal stop compares against to refuse a stale completion. It is
#: the automation's own private counter, carries no legacy-panel meaning, and has
#: no truthful structured equivalent to MAP, so it is withheld like
#: ``stop_sentinel_path`` rather than published or faked.
#:
#: A GATED prompt loop is in NEITHER case: it carries probe state but still
#: delivers down the legacy path, so its message and its cycle accounting are
#: real, and ``is_structured_monitor_loop`` already excludes it.
#:
#: ``goal_token`` is an authorisation a client sends back, not a fact about the subject.
_MONITOR_WITHHELD_LEGACY_FIELDS = frozenset(
    {
        "monitor",
        "message",
        "banner",
        "stop_sentinel_path",
        "config_generation",
        "goal_token",
        "max_cycles",
        "cycle_count",
        "last_fire_ts",
        # The wake judge's own state. Withheld from a STRUCTURED monitor's legacy
        # projection, and each for its own reason rather than as a block. A plain
        # loop -- which is where a judge actually lives -- does not pass through
        # this filter at all: it goes through ``_serialize``, which publishes
        # ``judge``, ``judge_quiet_streak`` and ``judge_last_verdict`` and drops
        # only ``judge_cursors``. That asymmetry is deliberate and was ruled on: the
        # popover has to render the brief and the last reading for the owner, and the
        # brief is the owner's own sentences about their own loop. A structured
        # monitor is held to the stricter line because its record is owner-scoped
        # everywhere else it is published.
        #
        # * ``judge`` is the owner's brief, carrying their ``wake_when`` /
        #   ``quiet_when`` prose. Withheld HERE because a structured monitor's
        #   subject is exactly what this route may not disclose.
        # * ``judge_cursors`` is bookkeeping with no surface, and it names every
        #   watched target: withheld on every projection, not just this one.
        # * ``judge_pr_seen`` is the same: a digest plus the ids of the remarks the
        #   loop was already shown, which names the subject's discussion. Also
        #   withheld on every projection.
        # * ``judge_quiet_streak`` and ``judge_last_verdict`` are the automation's
        #   own accounting, the same class as ``cycle_count``. The verdict is
        #   text-free by construction -- an outcome, an item COUNT and a timestamp --
        #   so it can be published without carrying anything the judge read.
        # * ``judge_wake_pending`` is a bare boolean -- one owed turn, or none -- and
        #   names nothing at all. Withheld anyway, for the reason ``judge_quiet_streak``
        #   is: this route holds a structured monitor to the stricter line, and the
        #   plain loop that has a popover to render gets it from ``_serialize``.
        # * ``judge_recent_verdicts`` is the automation's own calibration accounting,
        #   like ``judge_quiet_streak``, and no surface renders it.
        "judge",
        "judge_cursors",
        "judge_pr_seen",
        "judge_quiet_streak",
        "judge_last_verdict",
        "judge_wake_pending",
        "judge_recent_verdicts",
    }
)

#: Legacy field -> the monitor attribute path carrying its truthful value.
#:
#: Each is the automation's OWN accounting, not a fact about its subject, so none
#: crosses the entitlement boundary -- and this route already publishes
#: ``max_runtime_secs`` straight from ``budgets``, so a second budget is the same
#: class rather than a new one.
#:
#: * ``max_cycles`` <- ``budgets.max_agent_turns``. A legacy "cycle" IS a
#:   delivered turn, which is exactly what that budget bounds.
#: * ``cycle_count`` <- ``agent_turns``, the numerator of the same reading.
#:   Carrying the bound alone would render "0 of 8" for a monitor that has spent
#:   turns, replacing one falsehood with another.
#: * ``last_fire_ts`` <- ``last_completed_at``, which ``autonudge.py`` writes in
#:   the same step as ``wake_count += 1``, so it is when this automation last
#:   delivered; 0.0 means none has, which renders "never" truthfully. NOT
#:   ``last_probe_at`` -- a probe that woke nothing is not a fire, and mapping it
#:   would invent an event.
_MONITOR_MAPPED_LEGACY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("max_cycles", ("budgets", "max_agent_turns")),
    ("cycle_count", ("agent_turns",)),
    ("last_fire_ts", ("last_completed_at",)),
)

#: The ONE thing a reduced row does NOT carry that a reader may want: how far in
#: the monitor is. `cycle_count` is withheld above because for a monitor it is
#: false, and nothing replaces it here.
#:
#: A `monitor_presence` object (`probe_count`, `wake_count`, `outcome`) was
#: prepared for exactly that and is deliberately NOT shipped on this route. It
#: would have had no reader: the popover rendering that would display it is
#: sequenced separately, and this route's one unproven claim is precisely whether
#: a consumer handles what it is sent. A field whose arrival AND display can be
#: tested in one change belongs in that change. So the liveness gap is REAL and
#: recorded, not silently filled.
#:
#: Consequence a reader must know: a reduced row carries no positive marker
#: saying "this is a monitor". It is told apart by the ABSENCE of the withheld
#: fields, which is weaker than a marker and is the other half of what the
#: rendering change should add.


def _serialize_for_legacy_reader(loop: Any) -> dict[str, Any]:
    """Project ANY loop, structured monitor included, into the legacy shape.

    A structured monitor belongs on these reads: the goal popover is the only
    place a person can see what is armed on a session, so withholding the record
    leaves it reporting nothing armed while a monitor is probing, and hides that
    from a caller entitled to know it.

    Returning the record verbatim is the opposite and worse fault: these routes
    have no owner gate, and the structured record is owner-scoped everywhere else
    it is published. So a structured monitor is reduced HERE, by what the caller
    is entitled to, and the reduction is enforced by never assembling the
    withheld fields rather than by assembling them and deleting them -- no
    intermediate payload holds the monitor for a later edit to leak.

    A plain or gated loop is untouched and still goes through ``_serialize``.
    """
    if not is_structured_monitor_loop(loop):
        return _serialize(loop)
    # Every field that survives the filter is a scalar, which is what keeps this
    # projection JSON-safe without ``asdict``'s recursive copy -- the only nested
    # field on the dataclass is ``monitor``, and it is withheld. A test pins the
    # surviving key set so a new field cannot silently join or skip this route.
    payload = {
        field.name: _project_field(field.name, getattr(loop, field.name))
        for field in fields(loop)
        if field.name not in _MONITOR_WITHHELD_LEGACY_FIELDS
    }
    monitor = loop.monitor
    for name, path in _MONITOR_MAPPED_LEGACY_FIELDS:
        value: Any = monitor
        for attr in path:
            value = getattr(value, attr)
        payload[name] = _project_field(name, value)
    return payload


def _autonudge_loop_reading(loop: Any) -> dict[str, Any]:
    """Project a plain auto-nudge loop into a bounded, agent-oriented status.

    The reading answers "is a loop armed on this session, and is it firing" from
    inside the session, which the structured-monitor projection cannot: it
    describes only the structured monitor, so an armed auto-nudge loop and no loop
    at all both read as ``monitor: None`` there.

    It also carries the loop's current ``message`` and, for a gated loop, the
    subject it watches, so a session can confirm a ``monitor_update`` landed. The
    reader is the session that owns the loop, which already receives the same
    text as every wake prompt; both pass through the scrub every other loop
    reader applies.
    """
    watched = loop.monitor
    return {
        "id": loop.id,
        "active": bool(loop.active),
        "idle_secs": loop.idle_secs,
        "max_cycles": loop.max_cycles,
        "cycle_count": loop.cycle_count,
        "max_runtime_secs": loop.max_runtime_secs,
        "gate": bool(loop.gate),
        "last_fire_ts": loop.last_fire_ts,
        "created_ts": loop.created_ts,
        "next_due_ts": loop.next_due_ts,
        "stopped_reason": _project_field("stopped_reason", loop.stopped_reason),
        # Active but holding: a cycle's approval went unanswered and it fires
        # nothing until a person answers one, sends a message or fires it.
        "paused_for_approval": bool(loop.approval_stalled) and not is_structured_monitor_loop(loop),
        # Active but holding: every open work-ledger item waits on a person, and it
        # fires nothing until the ledger moves.
        "waiting_on_person": bool(getattr(loop, "waiting_on_person", False)),
        "has_banner": bool(loop.banner),
        "message": _project_field("message", loop.message),
        "watch": (
            None
            if watched is None
            else _project_field(
                "watch",
                {
                    "kind": watched.kind,
                    "target": watched.target,
                    # What a re-arm is judged by (``_stopped_row_is_replaceable``).
                    "outcome": None if watched.outcome is None else watched.outcome.value,
                    "stopped_reason": watched.stopped_reason,
                },
            )
        ),
    }


def _monitor_error(message: str, code: str, *, status: int = 400) -> web.Response:
    response = web.json_response({"error": message, "code": code})
    response.set_status(status)
    return response


async def _audit_monitor_access(
    request: web.Request,
    operation: str,
    outcome: str,
    *,
    error: str = "",
) -> None:
    """Record a monitor authorization decision (best-effort).

    A bare enqueue: the SEL singleton is warmed at gateway startup
    (``sel.warm_sel_singleton``), so no per-site thread hop is needed.
    Guarded because a FAILED warm leaves construction to retry here.
    """
    try:
        sel().log_api_access(
            caller=str(
                request.get("user")
                or request.headers.get("X-Session-Key")
                or request.remote
                or "unknown"
            ),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=request.path,
            error=error,
        )
    except Exception:
        logger.debug("Could not audit %s monitor access", operation, exc_info=True)


async def _require_monitor_owner(
    request: web.Request,
    operation: str,
) -> web.Response | None:
    """Require the configured dashboard owner before reading monitor state."""
    if is_owner_dashboard_request(request):
        await _audit_monitor_access(request, operation, "allowed")
        return None
    await _audit_monitor_access(
        request,
        operation,
        "denied",
        error="dashboard owner required",
    )
    stale = stale_owner_session_response(request)
    if stale is not None:
        return stale
    return _monitor_error(
        "dashboard owner required",
        _CODE_DASHBOARD_OWNER_REQUIRED,
        status=403,
    )


#: Who clears each refusal of an app's goal-loop call, by its ``cause``.
_APP_LOOP_REFUSALS = {
    CHAT_SLOTS_NOT_DECLARED: "app goal loops need permissions.chatSlots in the app's manifest",
    SESSION_APPROVAL_DISABLED: "app goal loops need the app enabled by the owner",
    SESSION_APPROVAL_UNAVAILABLE: "app goal loops are unavailable: the app's grant could not be read",
}


def _request_app(request: web.Request) -> str:
    app = request.get("app", "")
    return app if isinstance(app, str) else ""


async def _require_owner_or_own_app_slot(
    request: web.Request, operation: str, slot_key: str
) -> web.Response | None:
    """The owner gate, or for an app token: ``chatSlots`` granted and *slot_key* its own slot.

    A slot the app does not own reads as missing (``deny_app_slot_session_access``).
    """
    app = _request_app(request)
    if not app:
        return await _require_monitor_owner(request, operation)
    cause = await asyncio.to_thread(chat_slots_denial_cause, app)
    if cause:
        await _audit_monitor_access(request, operation, "denied", error=f"app:{app} {cause}")
        return web.json_response(
            {
                "error": _APP_LOOP_REFUSALS.get(
                    cause, _APP_LOOP_REFUSALS[SESSION_APPROVAL_UNAVAILABLE]
                ),
                "code": _CODE_DASHBOARD_OWNER_REQUIRED,
                "cause": cause,
            },
            status=403,
        )
    state: DashboardState = request.app["state"]
    slot = state.get_slot(slot_key) if slot_key else None
    denied = deny_app_slot_session_access(app, slot, slot_key, operation)
    if denied is not None:
        await _audit_monitor_access(request, operation, "denied", error=f"app:{app} not its slot")
        return denied
    await _audit_monitor_access(request, operation, "allowed")
    return None


def _loop_source(request: web.Request) -> str:
    """The audit source of a goal-loop call: ``app:<name>`` for an app token."""
    app = _request_app(request)
    return f"app:{app}" if app else "dashboard"


async def _require_monitor_internal(request: web.Request) -> web.Response | None:
    """Require proven internal-secret authentication for session-key reads."""
    if request.get("internal_auth") is True:
        await _audit_monitor_access(request, "session_monitor_get", "allowed")
        return None
    await _audit_monitor_access(
        request,
        "session_monitor_get",
        "denied",
        error="internal secret required",
    )
    return _monitor_error(
        "internal secret required",
        _CODE_INTERNAL_SECRET_REQUIRED,
        status=403,
    )


def _bounded_int(body: dict[str, Any], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = body.get(name, default)
    # A whole-number float (``60.0``, as a JSON body may spell an integer) is
    # taken as the integer; a bool, a fractional float and a non-finite float
    # are refused, the same rule ``validate_runtime_secs`` applies.
    if type(raw) is float and raw.is_integer():
        raw = int(raw)
    if type(raw) is not int or not minimum <= raw <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return raw


def _monitor_config(
    body: dict[str, Any],
    *,
    gitlab_hosts: frozenset[str],
    normalize_target: bool = True,
) -> MonitorState:
    # Target parsing imports provider runtime; disabled gateways must not load it.
    from kiro_crew.monitoring.targets import (
        GitLabHostNotAllowed,
        InvalidPullRequestTarget,
        infer_pull_request_kind,
        normalize_pull_request_target,
    )

    raw_target = body.get("target", "")
    kind = body.get("kind")
    allowed_gitlab_hosts = tuple(gitlab_hosts)
    if kind is None:
        try:
            kind = infer_pull_request_kind(
                raw_target,
                gitlab_hosts=allowed_gitlab_hosts,
            )
        except GitLabHostNotAllowed:
            raise
        except ValueError as exc:
            raise InvalidPullRequestTarget(str(exc)) from exc
    objective = body.get("objective", REVIEW_READY)
    # Both halves: a caller may only name a PUBLICLY ARMABLE kind, and that kind must
    # itself declare the objective. The flat allowlists upstream cannot express the
    # pairing, so this is where it is checked.
    if kind not in publicly_armable_kinds() or not kind_supports_objective(kind, objective):
        raise ValueError(f"no monitored kind {kind!r} supports objective {objective!r}")
    target = raw_target
    if normalize_target:
        try:
            target = normalize_pull_request_target(
                kind,
                raw_target,
                gitlab_hosts=allowed_gitlab_hosts,
            )
        except GitLabHostNotAllowed:
            raise
        except ValueError as exc:
            raise InvalidPullRequestTarget(str(exc)) from exc
    wake = body.get("wake_instructions", "")
    if not isinstance(wake, str) or len(wake) > MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS:
        raise ValueError(
            f"wake_instructions must be a string of at most "
            f"{MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS} characters"
        )
    # The operator ceiling bounds only a budget the caller SUPPLIED. The shipped
    # default is itself capped to the ceiling, so a request that omits the field
    # is accepted under any ceiling instead of failing on a number nobody sent.
    runtime_ceiling = runtime_ceiling_secs()
    return MonitorState(
        kind=kind,
        target=target,
        objective=objective,
        created_ts=0.0,
        cadence_secs=_bounded_int(
            body,
            "cadence_secs",
            DEFAULT_MONITOR_CADENCE_SECS,
            MIN_MONITOR_CADENCE_SECS,
            MAX_MONITOR_CADENCE_SECS,
        ),
        budgets=MonitorBudgets(
            max_runtime_secs=_bounded_int(
                body,
                "max_runtime_secs",
                min(DEFAULT_MONITOR_RUNTIME_SECS, runtime_ceiling),
                1,
                runtime_ceiling,
            ),
            # Floor 0, not 1: zero is this budget's unlimited sentinel, and
            # ``_bounded_int`` reads the body by key rather than by truthiness, so
            # an explicit 0 survives instead of collapsing to the default.
            max_agent_turns=_bounded_int(
                body,
                "max_agent_turns",
                DEFAULT_MONITOR_AGENT_TURNS,
                0,
                MAX_MONITOR_AGENT_TURNS,
            ),
            max_tokens=_bounded_int(
                body, "max_tokens", DEFAULT_MONITOR_TOKENS, 1, MAX_MONITOR_TOKENS
            ),
            max_provider_errors=_bounded_int(
                body,
                "max_provider_errors",
                DEFAULT_MONITOR_PROVIDER_ERRORS,
                1,
                MAX_MONITOR_PROVIDER_ERRORS,
            ),
        ),
        wake_instructions=wake.strip(),
    )


async def api_monitor_contract(request: web.Request) -> web.Response:
    """GET /api/monitor-contract — the monitor data contract, built at runtime.

    The dashboard bundle ships a checked-in snapshot of this contract
    (``website/src/monitoring/contract.json``) and treats a monitor whose kind is
    absent from it as an unsupported, non-actionable record. An edition can
    contribute its own pull-request-shaped kind at boot (``register_monitor_kind``),
    and the backend probes it, so the snapshot's ``pullRequestMonitorKinds`` can
    lag the kinds the gateway actually serves. This route returns the live
    contract (``monitor_frontend_contract()``), and the dashboard prefers it over
    the bundled copy, so a contributed kind shows its real state rather than
    "blocked".

    A read with no secret: it is the same vocabulary the bundle already carries,
    carries no per-session or owner data, and is served under the browser's cookie
    auth like the neighbouring ``GET /api/autonudge`` (deliberately NOT on
    ``_STRICT_INTERNAL_API_PATHS``). An older gateway has no such route, so the
    dashboard falls back to the bundled snapshot on 404.
    """
    return web.json_response(monitor_frontend_contract())


def _starting(svc: object) -> dict[str, bool]:
    """``{"starting": True}`` while the service is on but has not loaded its store.

    The gateway answers before ``AutoNudgeService.start`` publishes the service, and
    an install with the service turned off has no service either. Only this field
    tells the two apart, so a reader does not take "not loaded yet" for "nothing is
    armed". Additive: the off answer and ``enabled`` stay as they were.
    """
    return {"starting": True} if svc is None and _autonudge_enabled() else {}


async def api_autonudge_list(request: web.Request) -> web.Response:
    """GET /api/autonudge — list every loop, structured monitors included.

    A structured monitor appears as an armed row, so a reader of this list cannot
    mistake a running monitor for nothing armed. It is REDUCED rather than
    returned verbatim -- this route has no owner gate, so it publishes presence,
    cadence, liveness and state, and never what is being watched. See
    ``_serialize_for_legacy_reader`` for the field-by-field reasoning, and
    ``/api/monitors`` for the owner-gated full record.
    """
    svc = _autonudge_get()
    if svc is None:
        return web.json_response({"enabled": False, "loops": [], **_starting(svc)})
    loops = [_serialize_for_legacy_reader(lp) for lp in event_bridge.with_watches(svc)]
    return web.json_response({"enabled": True, "loops": loops})


async def api_autonudge_get(request: web.Request) -> web.Response:
    """GET /api/autonudge/slot/{slot_key} — loop bound to this slot (or null).

    ``null`` means exactly one thing: nothing is armed on this slot. A structured
    monitor bound here is returned, under the same entitlement-scoped reduction as
    the list route above, so "armed but withheld" is not a second reading of the
    same answer.
    """
    svc = _autonudge_get()
    slot_key = request.match_info["slot_key"]
    if svc is None:
        return web.json_response({"enabled": False, "loop": None, **_starting(svc)})
    loop = event_bridge.slot_or_watch(svc, slot_key)
    return web.json_response(
        {
            "enabled": True,
            "loop": _serialize_for_legacy_reader(loop) if loop is not None else None,
        }
    )


async def api_session_monitor_get(request: web.Request) -> web.Response:
    """Return the monitor owned by the authenticated session, whatever its shape.

    Resolves the GENERAL binding so a legacy timer loop (including a Webex
    session, which hosts one but no structured monitor) reports too. A structured
    monitor comes back under ``monitor``; a legacy loop comes back under
    ``autonudge_loop`` as a presence and cadence reading. The full structured
    record still lives behind the owner-gated ``/api/monitors`` routes.
    """
    denied = await _require_monitor_internal(request)
    if denied is not None:
        return denied
    session_key = request.headers.get("X-Session-Key", "")
    binding = binding_key_for(session_key)
    if not binding:
        await _audit_monitor_access(
            request,
            "session_monitor_get",
            "denied",
            error="authenticated session binding required",
        )
        return web.json_response(
            {"error": "authenticated session binding required", "code": "session_required"},
            status=401,
        )
    svc = _autonudge_get()
    if svc is None:
        return web.json_response({"enabled": False, "monitor": None})
    # Why the authorizer will refuse ANY arm on this session, judged by its own
    # predicate on the live slot, so the arming tools can say so in band instead
    # of acknowledging a request the turn boundary is certain to deny. A
    # dashboard slot carries a memory mode and a Slack thread a privacy mode; the
    # key is added only when it refuses, so every other reading keeps its exact
    # shape.
    hosting_refusal = ""
    if not is_channel_key(binding):
        slots = getattr(request.app.get("state"), "_slots", None)
        slot = slots.get(binding) if isinstance(slots, dict) else None
        if slot is not None:
            hosting_refusal = loop_hosting_refusal(slot)
    else:
        hosting_refusal = await slack_thread_hosting_refusal(
            getattr(request.app.get("state"), "sessions", None), binding
        )

    loop = event_bridge.slot_or_watch(svc, binding)

    def _reading(payload: dict[str, Any]) -> web.Response:
        if hosting_refusal:
            payload["hosting_refusal"] = hosting_refusal
        # A watch on MCP events beside the chat's own loop, which is the one read: named,
        # so the caller knows it is there. Each key is added only when it says something,
        # so every other reading keeps its exact shape.
        beside = event_bridge.other_summary(svc, binding)
        if beside is not None:
            payload["event_watch"] = beside
        note = event_bridge.loading_note(svc) if loop is None else ""
        if note == event_bridge.LOADING_NOTE:
            payload["event_watches_loading"] = True
        elif note:
            # Not running: no read will come by itself, so "loading" would never end.
            payload["event_watches_unavailable"] = True
        if loop is not None and event_bridge.is_watch(svc, loop.id):
            # The reading is the chat's watch on MCP events, which holds no place: an
            # old-engine arm reads it as nothing armed (``_arming_preflight_refusal``).
            payload["on_events"] = True
        return web.json_response(payload)

    if loop is None:
        # Nothing is armed on this session. This is the ONLY case that reads as
        # "not armed", and it is DISTINCT from an armed auto-nudge loop below.
        # Collapsing the two into an identical ``monitor: None`` would leave a
        # caller unable to tell an accepted-and-armed loop from an
        # accepted-and-dropped request.
        return _reading({"enabled": True, "monitor": None, "autonudge_loop": None})
    if not is_structured_monitor_loop(loop):
        # A plain auto-nudge loop IS armed. ``monitor`` stays None because a
        # structured monitor genuinely does not exist, but ``autonudge_loop``
        # now carries a truthful presence/cadence/progress reading so the caller
        # can verify arming instead of being told "do not assume" with no
        # instrument.
        return _reading(
            {"enabled": True, "monitor": None, "autonudge_loop": _autonudge_loop_reading(loop)}
        )
    monitor = loop.monitor
    assert monitor is not None
    return _reading(
        {
            "enabled": True,
            "active": bool(loop.active),
            "monitor_id": loop.id,
            "monitor": _redact_monitor_value(monitor_state_public_dict(monitor)),
            "autonudge_loop": None,
        }
    )


async def api_monitors_list(request: web.Request) -> web.Response:
    """GET /api/monitors — structured records, including terminal outcomes."""
    denied = await _require_monitor_owner(request, "monitors_list")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    monitors = (
        []
        if svc is None
        else [
            _serialize_monitor(lp)
            for lp in event_bridge.with_watches(svc)
            if is_structured_monitor_loop(lp)
        ]
    )
    return web.json_response({"enabled": svc is not None, "monitors": monitors, **_starting(svc)})


async def api_monitor_slot_get(request: web.Request) -> web.Response:
    """GET /api/monitors/slot/{slot_key} — one dashboard-owned record."""
    denied = await _require_monitor_owner(request, "monitor_slot_get")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    loop = (
        event_bridge.slot_or_watch(svc, request.match_info["slot_key"]) if svc is not None else None
    )
    return web.json_response(
        {
            "enabled": svc is not None,
            "monitor": (
                _serialize_monitor(loop)
                if loop is not None and is_structured_monitor_loop(loop)
                else None
            ),
            # The LIVE operator ceiling (``monitoring.max_runtime_secs``), so the
            # popover can bound its runtime input where the create/update
            # handlers will actually accept it. The static contract carries only
            # the absolute maximum any install may configure; a form validated
            # against the contract alone can only fail as a post-submit 400.
            "max_runtime_ceiling_secs": runtime_ceiling_secs(),
            **_starting(svc),
        }
    )


async def api_monitor_create(request: web.Request) -> web.Response:
    """POST /api/monitors — create one bounded structured monitor."""
    denied = await _require_monitor_owner(request, "monitor_create")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    if svc is None:
        return _monitor_error("monitoring disabled", "monitoring_disabled", status=503)
    from kiro_crew.monitoring.targets import GitLabHostNotAllowed, InvalidPullRequestTarget

    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("request body must be an object")
        gitlab_hosts = await ensure_gitlab_hosts_loaded()
        config = _monitor_config(body, gitlab_hosts=gitlab_hosts)
    except GitLabHostNotAllowed as exc:
        return _monitor_error(str(exc), "gitlab_host_not_allowed")
    except InvalidPullRequestTarget as exc:
        return _monitor_error(str(exc), "invalid_pull_request_url")
    except Exception as exc:
        return _monitor_error(str(exc), "invalid_monitor")
    slot_key = str(body.get("slot_key") or "")
    if slot_key.startswith("webex:"):
        return _monitor_error(
            "structured monitoring is not supported for Webex sessions",
            "monitor_session_unsupported",
        )
    if (held := await hold_for_chats(request, slot_key)) is not None:
        return held
    loop, error, status = await authorize_and_add_nudge(
        svc=svc,
        state=request.app["state"],
        slot_key=slot_key,
        message=config.wake_instructions or "structured monitor",
        idle_secs=config.cadence_secs,
        max_cycles=0,
        max_runtime_secs=config.budgets.max_runtime_secs,
        source="dashboard",
        caller=request.remote or "",
        monitor=config,
        replace_existing=False,
        grant_owner_provider_credentials=True,
    )
    if error is not None:
        return _monitor_error(error, "monitor_create_denied", status=status)
    return web.json_response({"ok": True, "monitor": _serialize_monitor(loop)})


async def api_monitor_update(request: web.Request) -> web.Response:
    """PATCH /api/monitors/{id} — patch a nonterminal structured record."""
    denied = await _require_monitor_owner(request, "monitor_update")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    loop = svc.get_by_id(request.match_info["monitor_id"]) if svc is not None else None
    if loop is None or not is_structured_monitor_loop(loop):
        return _monitor_error("structured monitor not found", "monitor_not_found", status=404)
    from kiro_crew.monitoring.targets import GitLabHostNotAllowed, InvalidPullRequestTarget

    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("request body must be an object")
        current = loop.monitor
        assert current is not None
        merged = {
            "kind": current.kind,
            "target": body.get("target", current.target),
            "objective": body.get("objective", current.objective),
            "cadence_secs": body.get("cadence_secs", current.cadence_secs),
            "max_agent_turns": body.get("max_agent_turns", current.budgets.max_agent_turns),
            "max_tokens": body.get("max_tokens", current.budgets.max_tokens),
            "max_provider_errors": body.get(
                "max_provider_errors", current.budgets.max_provider_errors
            ),
            "wake_instructions": body.get("wake_instructions", current.wake_instructions),
        }
        # Only a supplied budget is re-checked against the ceiling. The stored
        # one is not merged in: it was accepted when written and is validated
        # again only when it is next written.
        if "max_runtime_secs" in body:
            merged["max_runtime_secs"] = body["max_runtime_secs"]
        gitlab_hosts = await ensure_gitlab_hosts_loaded()
        config = _monitor_config(
            merged,
            gitlab_hosts=gitlab_hosts,
            normalize_target="target" in body,
        )
    except GitLabHostNotAllowed as exc:
        return _monitor_error(str(exc), "gitlab_host_not_allowed")
    except InvalidPullRequestTarget as exc:
        return _monitor_error(str(exc), "invalid_pull_request_url")
    except Exception as exc:
        return _monitor_error(str(exc), "invalid_monitor")
    patch: dict[str, Any] = {}
    for name in ("target", "objective", "cadence_secs", "wake_instructions"):
        if name in body:
            patch[name] = getattr(config, name)
    budget_fields = {
        "max_runtime_secs",
        "max_agent_turns",
        "max_tokens",
        "max_provider_errors",
    }
    if budget_fields & set(body):
        patch["budget_patch"] = {
            field: getattr(config.budgets, field) for field in budget_fields if field in body
        }
    if not patch:
        return _monitor_error("no monitor fields to update", "monitor_update_empty")
    updated, error, status = await authorize_and_update_monitor(
        svc=svc,
        state=request.app["state"],
        loop_id=loop.id,
        session_key=loop.slot_key,
        patch=patch,
        source="dashboard",
        caller=request.remote or "",
        grant_owner_provider_credentials=True,
    )
    if error is not None:
        return _monitor_error(error, "monitor_update_denied", status=status)
    return web.json_response({"ok": True, "monitor": _serialize_monitor(updated)})


async def api_monitor_stop(request: web.Request) -> web.Response:
    """POST /api/monitors/{id}/stop — retain a durable user-stop outcome."""
    denied = await _require_monitor_owner(request, "monitor_stop")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    if svc is None:
        return _monitor_error("monitoring disabled", "monitoring_disabled", status=503)
    loop = svc.get_by_id(request.match_info["monitor_id"])
    if loop is None or not is_structured_monitor_loop(loop):
        return _monitor_error("structured monitor not found", "monitor_not_found", status=404)
    stopped, error, status = await authorize_and_stop_monitor(
        svc=svc,
        loop_id=loop.id,
        session_key=loop.slot_key,
        source="dashboard",
        caller=request.remote or "",
    )
    if error is not None:
        return _monitor_error(error, "monitor_stop_denied", status=status)
    return web.json_response({"ok": True, "monitor": _serialize_monitor(stopped)})


async def api_monitor_clear(request: web.Request) -> web.Response:
    """POST /api/monitors/{id}/clear — remove an already-stopped record.

    The sibling of ``/stop``, and the only exit a stopped monitor has. ``/stop``
    RETAINS its outcome for inspection, and a retained stop refuses a re-arm, so
    without this the session's slot is spent for good: ``/restart`` only revives
    the SAME subject, which cannot free the session to watch another one.

    Terminal-only. A live monitor is refused, because stopping is what writes the
    evidence and this must not become a way to delete a running watch with no
    record it existed.
    """
    denied = await _require_monitor_owner(request, "monitor_clear")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    if svc is None:
        return _monitor_error("monitoring disabled", "monitoring_disabled", status=503)
    loop = svc.get_by_id(request.match_info["monitor_id"])
    if loop is None or not is_structured_monitor_loop(loop):
        return _monitor_error("structured monitor not found", "monitor_not_found", status=404)
    _cleared, error, status = await authorize_and_clear_monitor(
        svc=svc,
        loop_id=loop.id,
        session_key=loop.slot_key,
        source="dashboard",
        caller=request.remote or "",
    )
    if error is not None:
        return _monitor_error(error, "monitor_clear_denied", status=status)
    # No record to return: the row is gone, and ``monitor: None`` is exactly how
    # every read on this surface spells "nothing is armed on this session".
    return web.json_response({"ok": True, "monitor": None})


async def api_monitor_restart(request: web.Request) -> web.Response:
    """POST /api/monitors/{id}/restart — the sole browser revival route."""
    denied = await _require_monitor_owner(request, "monitor_restart")
    if denied is not None:
        return denied
    svc = _autonudge_get()
    loop = svc.get_by_id(request.match_info["monitor_id"]) if svc is not None else None
    if loop is None or not is_structured_monitor_loop(loop):
        return _monitor_error("structured monitor not found", "monitor_not_found", status=404)
    monitor = loop.monitor
    assert monitor is not None
    if monitor.version != MONITOR_STATE_VERSION:
        return _monitor_error(
            "monitor version is unsupported",
            MONITOR_STOP_UNSUPPORTED_VERSION,
            status=409,
        )
    if monitor.outcome is MonitorOutcome.SESSION_CLOSE:
        return _monitor_error(
            "session-close monitors cannot be restarted",
            "monitor_not_restartable",
            status=409,
        )
    if monitor.outcome is None:
        return _monitor_error("only terminal monitors can restart", "monitor_not_terminal")
    state: DashboardState = request.app["state"]
    # The stored budget was validated against the ceiling in force when the
    # record was armed; a lowered ceiling must not turn the restart into a
    # refusal naming a number the user never typed. The clamp lands on the
    # record itself: the store re-validates ``budgets.max_runtime_secs`` on
    # add, so a monitor forwarded with its stored budget would still be refused.
    restart_runtime_secs = min(monitor.budgets.max_runtime_secs, runtime_ceiling_secs())
    # A restart re-arms the watch alone: its extras, their records and any extra
    # claim go together, as the session that named them is not the one asking.
    restart_monitor = dataclasses.replace(
        monitor,
        budgets=dataclasses.replace(monitor.budgets, max_runtime_secs=restart_runtime_secs),
        also_wake_on=[],
        also_wake_state={},
        also_wake_claim={},
    )
    on_events = await event_bridge.restart(svc, state, loop.id, restart_monitor)
    # A watch armed under channel_servers.watches_on_events while that path is off here:
    # today's engine arms it again, and its stopped row then goes.
    to_todays = on_events == event_bridge.TO_TODAYS_ENGINE
    if on_events is not None and not to_todays:
        watch, why, code_status = on_events
        if watch is None:
            code = "monitor_not_found" if code_status == 404 else "monitor_restart_denied"
            return _monitor_error(why, code, status=code_status)
        return web.json_response({"ok": True, "monitor": _serialize_monitor(watch)})
    try:
        restarted, error, status = await authorize_and_add_nudge(
            svc=svc,
            state=state,
            slot_key=loop.slot_key,
            message=monitor.wake_instructions or "structured monitor",
            idle_secs=monitor.cadence_secs,
            max_cycles=0,
            max_runtime_secs=restart_runtime_secs,
            source="dashboard",
            caller=request.remote or "",
            monitor=restart_monitor,
            expected_existing_monitor_id=None if to_todays else loop.id,
            expected_existing_config_generation=None if to_todays else monitor.config_generation,
            # Onto today's engine, it takes only an empty chat: a loop there stays, and the
            # restart is refused with nothing changed.
            replace_existing=not to_todays,
            creation_surface=monitor.creation_surface,
            grant_owner_provider_credentials=True,
        )
    except ValueError as exc:
        # The authorizer audits the failed add before re-raising; the store's
        # bound refusal is a client-side condition, answered with its range.
        return _monitor_error(str(exc), "monitor_restart_denied", status=400)
    if error is not None:
        return _monitor_error(error, "monitor_restart_denied", status=status)
    if to_todays:
        await event_bridge.removed_after_restart(svc, loop.id)
    return web.json_response({"ok": True, "monitor": _serialize_monitor(restarted)})


#: Every body key ``api_autonudge_start`` reads. Closed: anything else is refused.
_AUTONUDGE_START_FIELDS = frozenset(
    {
        "slot_key",
        "session_key",
        "message",
        "idle_secs",
        "max_cycles",
        "max_runtime_secs",
        "stop_sentinel_path",
        "gate",
        "banner",
        "judge",
    }
)
#: What an app token may send: ``gate`` and ``judge`` stay the owner's.
_APP_AUTONUDGE_START_FIELDS = _AUTONUDGE_START_FIELDS - {"gate", "judge"}


async def api_autonudge_start(request: web.Request) -> web.Response:
    """POST /api/autonudge — start or replace a loop on a slot.

    Body: { slot_key, message, idle_secs?, max_cycles?, max_runtime_secs?,
            stop_sentinel_path?, gate?, banner?, judge? }

    ``session_key`` is accepted in place of ``slot_key``. Any other key is a 400
    ``unknown_field``, matching the monitor tools' refusal.

    ``gate`` defaults to FALSE here: this route arms whatever the goal popover was
    given, and only ``monitor_start`` has the evidence to gate by default. Pass
    ``gate: true`` to probe-gate a loop armed through this route.

    ``banner`` is the optional short stand-in shown in the transcript row
    instead of ``message``; the model still receives ``message`` in full every
    cycle. Omitting it keeps the row exactly as it has always been.
    """
    # Same owner gate as every ``api_monitor_*`` route: a loop's message becomes
    # the owner session's next turn, so arming one is an owner decision. An app
    # token passes only for its own slot (``_require_owner_or_own_app_slot``).
    app = _request_app(request)
    if not app:
        denied = await _require_monitor_owner(request, "autonudge_start")
        if denied is not None:
            return denied
    svc = _autonudge_get()
    if svc is None:
        return web.json_response(
            {
                "error": "auto-nudge disabled (KIROCREW_AUTONUDGE is 0/false/no)",
                "code": "autonudge_disabled",
            },
            status=503,
        )
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    from kiro_crew.dashboard.handlers._shared import body_not_object_error

    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    if app:
        slot_key = body.get("session_key") or body.get("slot_key") or ""
        denied = await _require_owner_or_own_app_slot(
            request, "autonudge_start", slot_key if isinstance(slot_key, str) else ""
        )
        if denied is not None:
            return denied
    # An unknown key is REFUSED, as the monitor_start / monitor_watch tools refuse
    # it (``validate_tool_args``): the first one in body order is named in the same
    # ``<field>: unknown field ...`` shape. Ignoring it would arm a loop that looks
    # like it honoured a setting it never read.
    allowed_fields = _APP_AUTONUDGE_START_FIELDS if app else _AUTONUDGE_START_FIELDS
    for _key in body:
        if _key not in allowed_fields:
            return web.json_response(
                {
                    "error": f"{_key}: unknown field for POST /api/autonudge",
                    "code": "unknown_field",
                },
                status=400,
            )
    # idle_secs/max_cycles/max_runtime_secs come straight from the request
    # body: body_int raises ValueError on "abc" and on float("inf") (1e309 is
    # legal JSON in aiohttp's parser) and TypeError on null/list, any of which
    # would surface as a 500 instead of a 400 if uncaught. Non-integral
    # floats are rejected rather than silently truncated (int(1.5) -> 1 would
    # store a value the caller never asked for). Coerce up front and reject
    # bad input, matching the sibling handlers_instances.api_instances_add
    # guard on the same pattern.
    try:
        for _name in ("idle_secs", "max_cycles", "max_runtime_secs"):
            _val = body.get(_name)
            if isinstance(_val, float) and not _val.is_integer():
                return web.json_response(
                    {"error": f"{_name} must be a whole number", "code": "not_a_whole_number"},
                    status=400,
                )
        idle_secs = body_int(body.get("idle_secs", 60))
        max_cycles = body_int(body.get("max_cycles", 0))
    except (TypeError, ValueError):
        return web.json_response(
            {"error": "idle_secs, max_cycles and max_runtime_secs must be integers"}, status=400
        )
    # Bound-checked separately so an out-of-range integer is answered with the
    # range that refused it, not with the type message above.
    try:
        if app:
            # Every app loop ends: 1 up to the owner's ceiling, the ceiling when absent.
            raw_runtime = body.get("max_runtime_secs")
            max_runtime_secs = (
                runtime_ceiling_secs()
                if raw_runtime is None
                else validate_runtime_secs(raw_runtime, allow_unbounded=False)
            )
        else:
            max_runtime_secs = validate_runtime_secs(
                body.get("max_runtime_secs", 0), allow_unbounded=True
            )
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_runtime_budget"}, status=400)
    # The gating opt-out has to exist HERE too, not only on the MCP tool: this is
    # ABSENT MEANS UNGATED on this route, unlike the monitor_start tool. This is a
    # GENERIC arming route: its only caller is the goal popover, where a person
    # types a recurring instruction whose work is usually NOT a pull request. Such
    # an instruction routinely mentions one anyway ("keep driving PR #42"), and
    # gating on that mention throttles the task to the quiet-streak floor and, when
    # that PR is closed or merged, DEACTIVATES a recurring task that had nothing to
    # do with it. Gating by default belongs to monitor_start, whose directive sets
    # `gate: true` itself; it does not extend to this route.
    #
    # A non-boolean is still refused rather than coerced: `"false"` is truthy and
    # would silently gate a loop that asked not to be.
    raw_gate = body.get("gate")
    if raw_gate is not None and not isinstance(raw_gate, bool):
        return web.json_response(
            {"error": "gate must be a boolean", "code": "not_a_boolean"}, status=400
        )
    gate = False if raw_gate is None else raw_gate
    # Validated HERE, not at the chokepoint. `authorize_and_add_nudge` takes the
    # brief through unchanged and says so: it owns the banner cap and the redaction
    # passes but deliberately not this, because a refusal has to name the field the
    # owner can fix and only the surface they typed it at can do that. This route is
    # such a surface, so it runs the same `validate_judge_spec` the monitor_start
    # tool runs rather than forwarding an unchecked object -- an unvalidated brief
    # reaching the loop record would be the way around that bound.
    #
    # And it is ACCEPTED rather than refused, because silently dropping it is the one
    # outcome that leaves a caller believing a judge is armed when none is.
    try:
        judge_spec = validate_judge_spec(body.get("judge"))
    except ValidationError as exc:
        return web.json_response(
            {"error": f"{exc.field}: {exc.message}", "code": "invalid_judge_spec"}, status=400
        )
    named = body.get("session_key") or body.get("slot_key") or ""
    if (held := await hold_for_chats(request, named)) is not None:
        return held
    loop, error, status = await authorize_and_add_nudge(
        svc=svc,
        state=state,
        slot_key=named,
        message=(body.get("message") or ""),
        idle_secs=idle_secs,
        max_cycles=max_cycles,
        stop_sentinel_path=(body.get("stop_sentinel_path") or ""),
        max_runtime_secs=max_runtime_secs,
        # Passed through UNCOERCED: the chokepoint owns the type check, the cap
        # and the channel refusal, so a non-string is a 400 from there rather
        # than a silent str() here that would persist "None" as a banner.
        banner=body.get("banner"),
        judge=judge_spec,
        source=_loop_source(request),
        caller=request.remote or "",
        gate=gate,
        replace_existing=False,
    )
    if error is not None:
        return web.json_response({"error": error, "code": "autonudge_not_armed"}, status=status)
    return web.json_response({"ok": True, "loop": _serialize(loop)})


async def api_autonudge_update(request: web.Request) -> web.Response:
    """PATCH /api/autonudge/{loop_id} — update message / idle_secs / active / banner.

    Accepting ``banner`` here is what lets a RUNNING loop be quieted without
    re-registering it: re-arming would reset ``cycle_count`` and the wall-clock
    budget anchor, so a loop discovered to be noisy mid-run could not be fixed
    without discarding its accounting.

    Thin HTTP mapping over ``authorize_and_update_nudge``, which owns the
    message redaction, the integer coercion, and the audit-or-deny policy — see
    its docstring for why those live in the transport-agnostic module and not
    here.
    """
    app = _request_app(request)
    if not app:
        denied = await _require_monitor_owner(request, "autonudge_update")
        if denied is not None:
            return denied
    svc = _autonudge_get()
    if svc is None:
        return web.json_response(
            {
                "error": "auto-nudge disabled",
                "code": "autonudge_disabled",
            },
            status=503,
        )
    loop_id = request.match_info["loop_id"]
    existing = svc.get_by_id(loop_id)
    if app:
        if existing is None:
            return slot_not_found()
        denied = await _require_owner_or_own_app_slot(
            request, "autonudge_update", existing.slot_key
        )
        if denied is not None:
            return denied
    if existing is not None and is_structured_monitor_loop(existing):
        return _monitor_error(
            "structured monitors must use the monitor update API",
            "structured_monitor_requires_monitor_api",
            status=409,
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    from kiro_crew.dashboard.handlers._shared import body_not_object_error

    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    # The goal baseline the popover read when it opened (``goal_token``). Absent skips
    # the store's stale check; a present one is compared under the store's
    # lock, so a goal another writer saved meanwhile is refused instead of overwritten.
    # A non-string is refused rather than coerced: ``str(123)`` would always mismatch
    # and read as a concurrent edit that never happened.
    expect_fingerprint = body.get("expect_fingerprint")
    if expect_fingerprint is not None and not isinstance(expect_fingerprint, str):
        return web.json_response(
            {"error": "expect_fingerprint must be a string", "code": "not_a_string"},
            status=400,
        )
    if app and body.get("max_runtime_secs") is not None:
        try:
            validate_runtime_secs(body["max_runtime_secs"], allow_unbounded=False)
        except ValueError as exc:
            return web.json_response(
                {"error": str(exc), "code": "invalid_runtime_budget"}, status=400
            )
    loop, error, status = await authorize_and_update_nudge(
        svc=svc,
        loop_id=loop_id,
        message=body.get("message"),
        idle_secs=body.get("idle_secs"),
        max_cycles=body.get("max_cycles"),
        active=body.get("active"),
        # This route is the user's own press (the goal popover's Play), so a
        # revival through it is a resume: the service resets only the counter
        # behind a spent bound (a spent cycle cap zeroes the count, a spent time
        # budget re-anchors the clock, read from the stored stop reason and the
        # bounds at the press) and keeps the rest, so the loop resumes from its
        # breakpoint; a save on a running loop carries ``active: true`` too and
        # the flag is inert there.
        fresh_run=True,
        max_runtime_secs=body.get("max_runtime_secs"),
        banner=body.get("banner"),
        expect_fingerprint=expect_fingerprint,
        source=_loop_source(request),
        caller=request.remote or "",
    )
    if error is not None:
        if status == 409 and error == STALE_GOAL_BASELINE_ERROR:
            # Coded so the popover can tell this refusal from every other 409, re-read
            # the baseline and word it in the reader's language.
            return web.json_response({"error": error, "code": "goal_stale_baseline"}, status=status)
        if error.startswith(event_bridge.LINK_KEPT_PREFIX):
            # Coded too: the popover words it with its own field and button names.
            url = error[len(event_bridge.LINK_KEPT_PREFIX) :].split(". ", 1)[0]
            return web.json_response(
                {"error": error, "code": "watch_link_kept", "url": url}, status=status
            )
        return web.json_response({"error": error}, status=status)
    return web.json_response({"ok": True, "loop": _serialize(loop)})


async def api_autonudge_delete(request: web.Request) -> web.Response:
    """DELETE /api/autonudge/{loop_id} — stop and remove a loop.

    For a structured monitor the verb splits by state: a LIVE monitor is
    stopped (its outcome retained as evidence), an already-stopped one is
    cleared (the row removed) so the slot can watch a different subject.
    """
    svc = _autonudge_get()
    if svc is None:
        return web.json_response(
            {
                "error": "auto-nudge disabled",
                "code": "autonudge_disabled",
            },
            status=503,
        )
    loop_id = request.match_info["loop_id"]
    # Capture slot_key for audit before removal (loop is gone after remove()).
    # Resolved through the shared ``svc.get_by_id`` -- the same accessor the
    # update-path channel refusal uses -- rather than a second inline id-scan.
    existing = svc.get_by_id(loop_id)
    if existing is not None and is_structured_monitor_loop(existing):
        monitor = existing.monitor
        # Two different operations share this verb, split by whether the record
        # is already terminal. A LIVE monitor is STOPPED, which retains its
        # outcome as evidence. An already-stopped one is CLEARED, which removes
        # the row: that is the "its owner must clear it first" the re-arm
        # refusal names, and without it the retained row is permanent, because
        # ``stop_monitor`` returns an already-terminal loop unchanged and this
        # route answered ``ok`` having removed nothing.
        terminal = monitor is not None and monitor.outcome is not None
        # Which of the two operations this verb performs comes from the label the
        # user pressed, never from the record's state at arrival time. State
        # alone would let a press meant as "stop the loop" silently ERASE a
        # record that reached a terminal state in between -- destroying
        # deliberately retained evidence, with no rebuild path and an ``ok`` in
        # the response.
        intent = request.query.get("intent", "")
        if intent not in ("", "stop", "clear"):
            return _monitor_error(
                "intent must be 'stop' or 'clear'", "monitor_intent_invalid", status=400
            )
        # An ABSENT intent is an older bundle, which had no clear control at all,
        # so it can only have meant stop. Treating it as a clear on a terminal
        # record is the same hazard by another route: a still-open pre-upgrade
        # tab, plus the ordinary race, and the evidence is gone.
        clearing = intent == "clear"
        if intent and terminal is not clearing:
            return _monitor_error(
                # The popover renders this verbatim, and every string it shows
                # calls the thing a goal.
                "This goal changed after the dialog opened. Close it and open it again.",
                "monitor_intent_mismatch",
                status=409,
            )
        operation = "monitor_clear" if clearing else "monitor_stop"
        denied = await _require_owner_or_own_app_slot(request, operation, existing.slot_key)
        if denied is not None:
            return denied
        if clearing:
            _cleared, error, status = await authorize_and_clear_monitor(
                svc=svc,
                loop_id=loop_id,
                session_key=existing.slot_key,
                source=_loop_source(request),
                caller=request.remote or "",
            )
            if error is not None:
                return _monitor_error(error, "monitor_clear_denied", status=status)
            return web.json_response({"ok": True})
        _stopped, error, status = await authorize_and_stop_monitor(
            svc=svc,
            loop_id=loop_id,
            session_key=existing.slot_key,
            source=_loop_source(request),
            caller=request.remote or "",
        )
        if error is not None:
            return _monitor_error(error, "monitor_stop_denied", status=status)
        return web.json_response({"ok": True})
    # The structured branch above gates itself; this is the legacy row's gate.
    if _request_app(request) and existing is None:
        return slot_not_found()
    denied = await _require_owner_or_own_app_slot(
        request, "autonudge_delete", existing.slot_key if existing else ""
    )
    if denied is not None:
        return denied

    def _audit_denial(error: str) -> None:
        try:
            sel().log_tool_invocation(
                session_key=existing.slot_key if existing else "",
                source=_loop_source(request),
                tool_name="autonudge_delete",
                outcome="denied",
                error=error,
                metadata={"loop_id": loop_id, "caller": request.remote or ""},
            )
        except Exception:  # noqa: BLE001 - a denial audit must not mask the refusal
            logger.warning("autonudge delete denial audit failed", exc_info=True)

    try:
        await svc.remove(loop_id, stop_reason="dashboard_delete")
    except NudgeAdmissionRefused as exc:
        error = str(exc)
        _audit_denial(error)
        return web.json_response(
            {"error": error, "code": "autonudge_delete_denied"},
            status=admission_refusal_status(exc),
        )
    sel().log_tool_invocation(
        session_key=existing.slot_key if existing else "",
        source=_loop_source(request),
        tool_name="autonudge_delete",
        outcome="success" if existing else "noop",
        metadata={"loop_id": loop_id, "caller": request.remote or ""},
    )
    return web.json_response({"ok": True})


async def api_autonudge_fire(request: web.Request) -> web.Response:
    """POST /api/autonudge/{loop_id}/fire — run this loop's next cycle now.

    The manual counterpart of the idle timer, for the case the loop's interval
    cannot serve: the operator already knows the thing being waited on has
    changed, so the remaining gap buys nothing. Spelled ``fire`` rather than the
    cron sibling's ``run`` because ``fire`` is this subsystem's own verb
    (``_on_fire``, ``_run_fire_cycle``, ``last_fire_ts``, the ``fired`` event).

    Thin HTTP mapping, as everywhere else in this file: ``svc.fire_now`` owns the
    schedule semantics and the not-registered / not-active / mid-fire refusals,
    and documents why each is load-bearing. Two refusals belong here instead,
    because they are about the transport's own subject rather than the loop:

    * A **structured monitor** is refused with the same 409 code ``PATCH`` uses.
      Those records are driven by ``_on_monitor_tick`` and owned by the monitor
      API, so a manual cycle here would deliver a legacy prompt for a record that
      never takes that path. The goal popover DOES see one -- the read routes
      above return it -- which is why this refusal has to be stated rather than
      left to the reader being unable to reach it.
    * A **busy session** is refused rather than queued, and that is not a fresh
      product decision — the fire path this route arms already made it, with its
      reason written down at the site: queueing "would stack identical 3KB+
      nudges and blow up the context window" (``_fire_dashboard_nudge``). The
      predicate is the repository's canonical one, ``slot.running``, read here
      exactly as the cron-injection handler reads it
      (``handlers/messaging.py``). Note the two consumers of that predicate
      diverge deliberately: the cron path QUEUES, this one REFUSES,
      and the nudge path's stated reason is the one that applies here.

      This check is an AFFORDANCE, not a guarantee: a turn that starts between
      it and the fire is still refused by the fire path, which then re-arms with
      backoff. Its whole job is to turn that silence into a 409 the popover can
      show. A loop bound to a channel key has no dashboard slot, so the check
      is skipped and that transport's own busy guard answers.

    Authentication is the same as its ``POST`` / ``PATCH`` / ``DELETE`` siblings
    on this path, deliberately: no new trust boundary, and this route is
    strictly LESS powerful than the ``POST`` beside it, which arms a loop that
    can spend turns until a bound stops it.

    **Every outcome is audited, and the FIRE is audit-or-deny.** The split is the
    one this repository already draws, not a new policy:

    * The **fire** is gated on a ``critical=True`` write that lands BEFORE
      ``fire_now`` arms anything. The default path only ENQUEUES, and on the
      event loop an enqueue failure drops the event with a warning
      (``sel.py``), so a best-effort pre-audit would still let a model turn run
      unrecorded -- the audit would be a hope, not a gate. ``critical`` writes
      synchronously and re-raises, and the write is awaited through
      ``asyncio.to_thread`` because a synchronous flush on the loop would freeze
      every session's turn (``no-blocking-call-on-event-loop``). This is the same
      shape this subsystem's own ``autonudge_authz`` uses for ``monitor_update``
      and ``monitor_stop``, and the 503 mirrors ``handlers/cron_shared.py``'s
      ``audit_unavailable`` refusal for a grant it could not record.
    * The **refusals** stay best-effort, but they are audited BEFORE
      ``fire_now`` returns: a guard below that denied a request and left no SEL
      event at all would be a real hole. Making them critical would trade an
      audit-sink problem for a different failure while preventing nothing: the
      request is refused either way, so availability must not hinge on SEL disk
      health. That is the disposition
      ``messaging/identity`` states for a deny and ``azure_client`` states for a
      post-action outcome.
    * The **terminal** event after ``fire_now`` is best-effort for the same
      reason: by then the timer is armed and the ``invoked`` record has landed,
      so raising would replace a real result with a logging error.

    Routing every exit through these two helpers is what makes the property
    structural rather than a habit: a guard added later cannot silently skip the
    record, because there is no un-audited way out.
    """
    app = _request_app(request)
    if not app:
        denied = await _require_monitor_owner(request, "autonudge_fire")
        if denied is not None:
            return denied
    # Read before the service check so the audit helpers can name the subject
    # even on the disabled path. Pure ``match_info`` read; no service needed.
    loop_id = request.match_info["loop_id"]

    async def _audit(outcome: str, session_key: str, error: str) -> None:
        """Best-effort record for an outcome that did NOT start a turn.

        OFF THE LOOP and failure-swallowing, both for stated reasons. The default
        SEL path only enqueues, which is cheap -- but ``sel()`` itself may lazily
        initialize the log, and on a degraded sink that initialization is
        filesystem work that would run on the gateway's event loop and stall
        every session (``no-blocking-call-on-event-loop``). And because this
        record accompanies a request that is being REFUSED, its own failure must
        not turn a clean 409 into a 500: the caller already learns the outcome
        from the status, so the audit is best-effort by contract here, exactly as
        the post-action outcome events are elsewhere in the codebase. The
        write-ahead ``invoked`` record is the one that fails closed.
        """
        try:
            await asyncio.to_thread(
                lambda: sel().log_tool_invocation(
                    session_key=session_key,
                    source=_loop_source(request),
                    tool_name="autonudge_fire",
                    outcome=outcome,
                    metadata={
                        "loop_id": loop_id,
                        "caller": request.remote or "",
                        "error": error,
                    },
                )
            )
        except Exception:
            logger.warning(
                "autonudge fire: refusal audit unavailable (outcome=%s)",
                outcome,
                exc_info=True,
            )

    async def _audit_or_deny(session_key: str) -> bool:
        """Write-ahead audit for the fire. False = do not fire.

        ``sel()`` is resolved INSIDE the worker: on a fresh gateway the lookup
        lazily initializes the log, which is itself filesystem work that must not
        run on the event loop.
        """
        try:
            await asyncio.to_thread(
                lambda: sel().log_tool_invocation(
                    session_key=session_key,
                    source=_loop_source(request),
                    tool_name="autonudge_fire",
                    outcome="invoked",
                    critical=True,
                    metadata={"loop_id": loop_id, "caller": request.remote or ""},
                )
            )
        except Exception:
            logger.error("autonudge fire denied: SEL audit unavailable", exc_info=True)
            return False
        return True

    svc = _autonudge_get()
    if svc is None:
        await _audit("denied", "", "autonudge_disabled")
        return web.json_response(
            {"error": "auto-nudge disabled", "code": "autonudge_disabled"},
            status=503,
        )
    existing = svc.get_by_id(loop_id)
    if existing is None:
        await _audit("denied", "", "autonudge_not_found")
        if app:
            return slot_not_found()
        return web.json_response(
            {"error": "loop not found", "code": "autonudge_not_found"}, status=404
        )
    if app:
        denied = await _require_owner_or_own_app_slot(request, "autonudge_fire", existing.slot_key)
        if denied is not None:
            return denied
    if is_structured_monitor_loop(existing):
        await _audit("denied", existing.slot_key, "structured_monitor_requires_monitor_api")
        return _monitor_error(
            "structured monitors must use the monitor update API",
            "structured_monitor_requires_monitor_api",
            status=409,
        )
    state: DashboardState = request.app["state"]
    slot = state.get_slot(existing.slot_key)
    if slot is not None and slot.running:
        # Names the OUTCOME and the NEXT STEP, not just the condition. "a turn is
        # in flight" leaves a reader unable to tell a refusal from a delay, and
        # the distinction is the whole point here: the press was refused, not
        # queued, so trying again later is the action. "still working" rather
        # than "mid-turn": a usability reader could only guess at the latter,
        # which is jargon from this codebase's vocabulary and not the user's.
        # Lowercase-first because all 13 error messages in this file are, and
        # this body is rendered verbatim beside them.
        await _audit("denied", existing.slot_key, "session_busy")
        return web.json_response(
            {
                "error": "The agent is still working. Try again when it finishes.",
                "code": "session_busy",
            },
            status=409,
        )
    if not await _audit_or_deny(existing.slot_key):
        # Fail closed, with nothing armed: the deadline has not moved and no
        # timer was re-armed, so the loop is exactly as the operator left it.
        return web.json_response(
            {
                "error": ("The audit log is unavailable. Fix the audit store, then try again."),
                "code": "audit_unavailable",
            },
            status=503,
        )
    # A person pressed fire: that ends an approval hold first, or the armed tick
    # would find the loop still paused and the press would do nothing. Unarmed,
    # because fire_now arms the tick itself.
    try:
        await svc.release_approval_hold(existing.slot_key, why="fired by hand", arm=False)
    except Exception as exc:
        if (
            isinstance(exc, NudgeAdmissionRefused)
            and exc.reason is NudgeAdmissionReason.SERVICE_SHUTTING_DOWN
        ):
            await _audit("denied", existing.slot_key, SERVICE_SHUTTING_DOWN_MESSAGE)
            return web.json_response(
                {
                    "error": SERVICE_SHUTTING_DOWN_MESSAGE,
                    "code": "shutting_down",
                },
                status=503,
            )
        # The hold stays as the store has it, so a fire now would only hold
        # again: refuse it out loud rather than report a press that did nothing.
        logger.warning("autonudge: releasing the approval hold failed", exc_info=True)
        await _audit("denied", existing.slot_key, "approval_hold_release_failed")
        return web.json_response(
            {
                "error": ("The loop is paused for approval and could not be resumed. Try again."),
                "code": "approval_hold_release_failed",
            },
            status=503,
        )
    loop, error, status = await svc.fire_now(loop_id)
    await _audit("success" if error == "" else "denied", existing.slot_key, error)
    if error:
        # Each arm carries a LITERAL status beside its code, rather than passing
        # ``status=status`` through. The error-code contract caps dynamic
        # statuses for a stated reason — computing one is how the coded-response
        # ratchet gets defeated while looking like ordinary refactoring — so the
        # pairing is written out where a reader and a static check can both see
        # it. All arms are kept even though this route answers ``not found``
        # itself above: relying on the 404 being unreachable would make a later
        # edit to that guard silently change this response's status. The 503
        # uses the dashboard's existing shutdown code so clients do not need a
        # second identity for the same gateway state.
        if status == 404:
            return web.json_response({"error": error, "code": "autonudge_not_found"}, status=404)
        if status == 503:
            return web.json_response({"error": error, "code": "shutting_down"}, status=503)
        return web.json_response({"error": error, "code": "autonudge_not_fired"}, status=409)
    return web.json_response({"ok": True, "loop": _serialize(loop)})
