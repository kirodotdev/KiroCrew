"""Per-app WebSocket event scope enforcement.

App tokens connected to /api/ws must only receive events they are authorised to
see, based on the ``permissions.events`` declarations in their ``app.json``.


## Event tiers

Tier 0 — always delivered to every connected client (no sensitive payload):
    ``dashboard``  — gateway status snapshot (version, cron count, etc.)

Tier 1 — slot-scoped: delivered only when the calling app is allowed to see the
    slot that the event belongs to.  All events carrying a ``slot`` field fall into
    this tier.  Visibility is controlled by the ``slots:*`` and ``subagent:*``
    declarations in ``permissions.events`` (see below).

Tier 2 — global events with no ``slot`` field.  An app must explicitly list the
    event name (or a wildcard scope) in ``permissions.events`` to receive it.

## Slot visibility scopes (``slots:*``)

Declaration             Slots visible
─────────────────────────────────────────────────────────
(default / slots:own)   Only slots where owner_app == self
slots:user              All slots where origin == SlotOrigin.USER
slots:app:<name>        Slots owned by ``<name>`` — requires ``<name>`` to
                        declare this app in its ``exposeToApps`` list
slots:all               All slots (broad -- see the note on self-declaration below)

The same scope also controls which slot-scoped subagent events are visible.
The ``subagent:*`` declarations are an independent, additive dimension:

Declaration             Subagent events visible (overrides slots:* for subagent events)
─────────────────────────────────────────────────────────────────────────────────────────
(default / subagent)    Own slots only (same as slots:own)
subagent:user           Subagents in user-initiated slots
subagent:app:<name>     Subagents in <name>'s slots (requires exposeToApps opt-in)
subagent:all            All subagent events (broad)

## Global event declarations (``permissions.events``)

notification            Own app's notifications (source_app == self) only.
                        Foreign and system-sourced notifications still denied.
notification:system     Gateway-internal pushes with no source_app -- cron
                        results, send_message, watchlist output. Separate from
                        ``notification`` because that stream is user content
                        rather than the app's own: bundling them would make
                        one declaration a broad grant, the very shape this
                        module exists to remove.
notification_ack / notification_unack / notification_dismiss carry only a
timestamp, so they cannot be attributed to a source at all and need
`notification:all`.
notifications_clear carries no payload at all -- it fires when the WHOLE log is
cleared, not one app's slice -- so it needs `notification:all` for the same reason.
notification_channel_settings IS attributable -- its channel is `<app>.<id>` or
`system.<kind>` -- so own-channel settings ride `notification`, system channels
ride `notification:system`, and foreign channels need `notification:all`.
notification:all        All notifications regardless of source (broad).
sessions                sessions_restarting, session_health_changed
                        (``session_health_changed`` is a bare ``{"ts": ...}``
                        refresh signal -- it reports THAT the health verdict
                        moved, never what it says)
yolo                    yolo_expired
artifacts               artifact_update ({slug, version, deleted}; metadata only)
lessons                 lessons.changed ({action, source, count}; global store
                        only, never the lesson text)
workflow_run_event      Declared by its own literal name -- already the correct
                        per-event Tier 2 shape, and the only events declaration
                        present in the tree today (the workflows app).
log                     Gateway log stream (broad)

## Scope declarations are SELF-declared

Every scope above is read from the app's own ``app.json``. A fresh install grants
what the manifest declares with no consent step, and only an update's added entries
wait for the owner (``staged_app_grants``), so an app can widen itself by shipping
``slots:all`` in its manifest -- which is consistent with the trust model
(installing an app already grants it in-process gateway privilege) but means the
tiers are a *structuring* mechanism plus an audit trail, not a barrier against a
hostile manifest. The one asymmetric check is ``exposeToApps``: cross-app
visibility requires consent from the app being observed, because there the
manifest being trusted is not the one being widened.

Gating the broad scopes through the install-time consent path
(``apps/admission.py``) is tracked separately.

## Dashboard users (empty app claim) are unaffected — they get the full stream.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

# circular import: apps.manager imports config helpers that transitively pull
# in ``kiro_crew.dashboard.state``; keeping ``get_app_manifest`` at module
# scope requires it to load after this module's own definitions are visible,
# which the current import order satisfies (state_parts/slots_push.py imports us lazily inside
# broadcast_ws, and ws.py imports us before apps.manager). Kept top-level per
# the top-level-imports guideline.
from kiro_crew.apps.manager import (
    app_token_cutoff,
    get_app_manifest,
    is_app_enabled,
    staged_app_grants,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SEL audit deduplication — WS broadcast is a hot path.  A misconfigured app
# spamming reconnects could otherwise emit tens of thousands of identical
# deny audits per minute and drown out real signal.  We instead guarantee
# *at least one* audit per (app, event_type, reason) tuple per window, which
# gives per-scenario observability with bounded volume.  Repeated denies of
# the same pair within the window are counted and the tally rides the NEXT
# emitted record (``suppressed=N``), so the trail keeps the volume signal a
# burst carries without one record per frame: this gate runs per event PER
# CONNECTED CLIENT on the broadcast hot path, so a streaming response alone is
# chunks x clients decisions.
# ---------------------------------------------------------------------------

_SEL_DEDUP_WINDOW_SECS = 300.0  # 5 minutes
#: (app, event_type, reason) -> (last emitted monotonic ts, denies suppressed since)
_sel_last_audit: dict[tuple[str, str, str], tuple[float, int]] = {}

#: SEL ``caller`` for a grant made to a socket authenticated as the dashboard
#: user. Such a socket carries an EMPTY app claim (``ws["_app"] == ""``), so
#: keyed by app its grants would land in the ``<unknown>`` bucket next to an
#: unnamed app token's and the operator could not tell the two apart -- which
#: is the one thing the record exists to tell them. Angle brackets keep the
#: label outside the app-id namespace (``manifest.KEBAB_RE`` admits only
#: ``[a-z0-9-]``), so no manifest can claim it. Also the dedup key, so all
#: dashboard sockets share one window per event type; the per-frame decision
#: is the highest-volume class in the trail and one record per window is what
#: ``_audit_decision``'s contract already promises for grants.
DASHBOARD_USER_AUDITEE = "<dashboard-user>"


def _audit_decision(app: str, event_type: str, outcome: str, dedup_reason: str) -> None:
    """Emit a deduplicated SEL audit event for one WS authorization decision.

    ``AUTOSDE.yaml`` (``backend-security-controls``) requires a SEL event for
    every permission decision, which includes the grants, not only the refusals.
    A WS decision is made per client per frame, so an un-deduplicated record per
    grant would be an unbounded write on the broadcast path — hence the same
    window that already collapses deny floods.

    Guaranteed to emit at least once per (app, event_type, *dedup_reason*) tuple
    per ``_SEL_DEDUP_WINDOW_SECS`` window, so a sustained pattern stays
    observable while bursts collapse into one record carrying the suppressed
    count. Grants and denials use different *dedup_reason* values, so one never
    starves the other out of the window.
    """
    key = (app, event_type, dedup_reason)
    now = time.monotonic()
    entry = _sel_last_audit.get(key)
    if entry is not None and (now - entry[0]) < _SEL_DEDUP_WINDOW_SECS:
        # Still inside the window: record that one more identical decision
        # happened so the next emitted audit can report the true volume.
        _sel_last_audit[key] = (entry[0], entry[1] + 1)
        return
    suppressed = entry[1] if entry is not None else 0
    _sel_last_audit[key] = (now, 0)
    try:
        # circular import: sel.py loads config that transitively pulls in
        # ``kiro_crew.dashboard`` submodules — import lazily.
        from kiro_crew.sel import sel as _sel

        _sel().log_api_access(
            caller=app,
            operation="ws_event_scope",
            outcome=outcome,
            source="ws_event_scope",
            resources=(f"{event_type} (suppressed={suppressed})" if suppressed else event_type),
        )
    except Exception as exc:
        logger.debug(
            "ws_event_scope: SEL audit for %s %s/%s failed: %s",
            outcome,
            app,
            event_type,
            exc,
        )


def _audit_deny(app: str, event_type: str, reason: str) -> None:
    """Record a denied WS event, keyed by the reason it was denied."""
    _audit_decision(app, event_type, f"denied:{reason}", reason)


def _audit_allow(app: str, event_type: str) -> None:
    """Record a granted WS event.

    The granting BRANCH is deliberately not part of the record. Threading it out
    of every ``return True`` would put the burden on each future branch to
    remember to report itself, which is the failure mode this module keeps
    designing away from — the decision is audited at the one chokepoint instead
    (see :func:`ws_event_allowed`). What an operator needs from this record is
    which app received which event; which declaration earned it is a manifest
    lookup away.
    """
    _audit_decision(app, event_type, "granted", "granted")


# ---------------------------------------------------------------------------
# Events that are always delivered regardless of app scope (no sensitive data)
# ---------------------------------------------------------------------------

_TIER0_ALWAYS = frozenset(
    {
        "dashboard",
        # Dashboard-wide progress signals with no user data.
        "refresh",
        "update_progress",
        # A harness's model list just filled; the payload is empty.
        "models_changed",
    }
)

#: Owner-only ``dashboard`` status fields (the checkout and a path in the operator's
#: home), removed for every app reader on the WebSocket and the SSE stream alike.
OWNER_ONLY_STATUS_FIELDS = ("branch", "commit", "update_policy_file")


def strip_owner_only_status(data: dict[str, Any]) -> dict[str, Any]:
    """Remove :data:`OWNER_ONLY_STATUS_FIELDS` from a status frame, in place."""
    for field in OWNER_ONLY_STATUS_FIELDS:
        data.pop(field, None)
    return data


# ---------------------------------------------------------------------------
# Slot-scoped event types: events that carry a ``slot`` key and are
# subject to slot-visibility filtering.  Subagent events are a subset.
# ---------------------------------------------------------------------------

_SLOT_SCOPED_EVENTS = frozenset(
    {
        # Chat content
        "chat_chunk",
        "chat_thinking",
        "chat_status",
        "chat_message",
        "chat_done",
        # One turn ended, with how (``turn_end_event``); ids only.
        "chat.turn.completed",
        "chat_segment",
        "chat_append",
        "chat_message_update",
        "chat_variant_switch",
        # Side-conversation channel (``broadcast_side_result``); carries ``slot``.
        "chat.side_result",
        # Reply-thread channel (``broadcast_thread_reply``); carries ``slot``.
        "chat.thread_reply",
        "heartbeat",
        "context_usage",
        # Tool / queue
        "tool_call",
        "tool_result",
        "queue_push",
        "queue_cancel",
        "queue_edit",
        "queue_pop",
        "queue_reorder",
        "steer_push",
        # Slot metadata / lifecycle
        "slot_title",
        "slot_clear",
        "slot_agent_switch",
        "todo_update",
        # The slot's own MCP session report. Slot-scoped like todo_update and for the
        # same reason: it carries ``slot`` and describes only that slot's session, so
        # a token already scoped to the slot learns nothing wider from it.
        "mcp_report_update",
        "activity_event",
        "session_summary",
        # A chat's background tasks (``dashboard.background_tasks``); carry ``slot``.
        "background_task_update",
        "background_tasks_reset",
        "background_wake_state",
        "background_wake_turn",
        "background_wake_turn_end",
        # Voice
        "voice_chunk",
        "voice_complete",
        "voice_error",
        # Approvals, question cards and an MCP elicitation answer (carry a slot field)
        "approval",
        "approval_resolved",
        "question_card",
        "elicitation_resolved",
        # Subagent lifecycle. Every one of these is fired through
        # ``SubagentManager._fire_event`` and reaches the wire via
        # ``broadcast_ws(etype, ...)`` with a VARIABLE etype (the ``_subagent_event``
        # closure in slack/gateway_runtime/subagent_wiring.py), so a guard that scans
        # broadcast call sites for string literals cannot see them --
        # ``test_fire_event_names_are_classified`` reads the
        # emitter's own literals instead. Each payload carries id + slot.
        "subagent_spawn",
        "subagent_done",
        "subagent_tool",
        "subagent_chunk",
        "subagent_thinking",
        "subagent_tool_result",
        "subagent_snapshot",
        "subagent_status",
        "subagent_queued",
        "subagent_stalled",
        "subagent_retrying",
        "subagent_recovering",
        "subagent_waiting",
        "subagent_resumed",
        "subagent_injection_failed",
        "subagent_computer_use",
        # Slack-gateway driven, slot-scoped
        "autonudge_state",
        "batch_finished",
        "spawn_batch_started",
        # Workflows / misc
        "workflow_result_injected",
        "refine",
    }
)

_SUBAGENT_EVENTS = frozenset(
    {
        "subagent_spawn",
        "subagent_done",
        "subagent_tool",
        "subagent_chunk",
        "subagent_thinking",
        "subagent_tool_result",
        "subagent_snapshot",
        "subagent_status",
        "subagent_queued",
        "subagent_stalled",
        "subagent_retrying",
        "subagent_recovering",
        "subagent_waiting",
        "subagent_resumed",
        "subagent_injection_failed",
        "subagent_computer_use",
    }
)

#: Coalesced subagent frames emitted above ``SubagentEventCoalescer`` threshold
#: (default 8 active subagents): ONE frame carries MANY subagents' rows, so
#: there is no single top-level ``slot`` to scope it by. Left OUT of
#: ``_SLOT_SCOPED_EVENTS`` deliberately — the gate admits the frame and
#: ``DashboardState._serialize_for_client`` drops the individual items the app
#: may not see (the same split already used for the ``slots`` re-push). The
#: classification is what keeps them out of the unknown-event deny, which would
#: cost an app all subagent status and output once the coalescer engages.
_SUBAGENT_BATCH_EVENTS = frozenset(
    {
        "subagent_batch_update",
        "subagent_batch_chunks",
    }
)

#: Payload key holding the per-item list, per batch event type.
_SUBAGENT_BATCH_ITEM_KEY = {
    "subagent_batch_update": "updates",
    "subagent_batch_chunks": "chunks",
}

# ---------------------------------------------------------------------------
# Owner-only event types: an app token never receives them. The per-member
# event log's frames (``MEMBER_LOG_EVENTS``) go further and reach only the
# OWNER's dashboard socket: a non-owner dashboard session is refused them in
# ``WebSocketHub._ws_client_allowed``, the same boundary the ``/api/members``
# reads apply. The per-member event log's frames belong here — they carry the operator's crew
# roster/activity/patrol state, which is not an app's business (the same
# posture the whole ``handlers/members.py`` surface takes: app tokens are
# denied outright). Classified here rather than left to the unknown-event
# floor so the denial is INTENTIONAL and audited with its own reason instead
# of reading as a misconfiguration, and so a future literal broadcast of one
# of these names cannot silently start reaching app tokens.
MEMBER_LOG_EVENTS = frozenset(
    {
        "member_projection",  # types.WS_MEMBER_PROJECTION
        "members_subscribed",  # types.WS_MEMBERS_SUBSCRIBED
    }
)

_OWNER_ONLY_EVENTS = MEMBER_LOG_EVENTS | frozenset(
    {
        # Per-row slot metadata edits. Sent only to dashboard-user sockets that
        # declared the capability; an app token gets its filtered full list.
        "slot_patch",
        # UI-guide state (``handlers/guide.py``, ``deliver_ws_owners``). The guide is
        # the operator's own dashboard being steered; no app token may watch it.
        "guide_update",
        # A live-observation request to one owner tab (``handlers/guide.py``): ids
        # only, but which controls the agent is asking about is the operator's own.
        "guide_observe",
        # One crewmate's dashboard field values
        # (``handlers/member_dashboard_fields.FIELD_FRAME``). Sent through
        # ``broadcast_ws_owners``, so an app token is already outside the socket set
        # it reaches, and the classification guard does not scan that fan-out --
        # classified anyway, for the reason the comment above this set gives: the
        # frame carries work-ledger and crew-log values, which is what the whole
        # ``/api/members`` surface withholds from an app, so the denial should be the
        # intentional one with its own audit reason rather than the unknown-event
        # floor, and a later literal broadcast of this name must not silently start
        # reaching an app token.
        "dashboard_fields",
        # The outcome of one bulk Resume run (``chat_resume_all.RESUME_ALL_DONE_FRAME``,
        # ``broadcast_ws_owners``): slot keys and refusal codes across every slot on
        # the install, for the owner who pressed the button and no one else.
        "resume_all_done",
        # The waits taken off the Smart notification inbox (``broadcast_ws_owners``): their
        # ids name chats, requests and replies across the install.
        "notification_inbox_dismissed",
        # A person's steer into a Crew Mode worker was delivered but its ledger record
        # failed in the background (``chat_api.crew_steer.CREW_STEER_UNRECORDED_FRAME``,
        # ``broadcast_ws_owners``). Only the owner's own sends are steers.
        "crew_steer_unrecorded",
        # The Kiro Workflows router's revision (``kas_workflow_triggers.KAS_REVISION_FRAME``),
        # sent through ``broadcast_ws_owners``. It carries only an integer, but it
        # signals runs on the owner-only ``/api/workflows/kas/*`` surface, so it is
        # classified for the same reason as ``dashboard_fields``: an app token's
        # denial is audited as ``owner_only``, and a later literal broadcast of the
        # name cannot silently start reaching an app token.
        "kas_workflow_revision",
        # A Kiro Workflows step's transcript changed (``KAS_STEP_TRANSCRIPT_FRAME``,
        # same module, same reason): a run and step id on the same owner-only surface.
        "kas_step_transcript_changed",
        # An answer on a Bot's note and a change to the rules those answers made
        # (``messaging_api/notifications.py``, ``broadcast_ws_owners``), classified
        # for the reason ``dashboard_fields`` is.
        "notification_feedback",
        "notification_bot_rules",
    }
)


# ---------------------------------------------------------------------------
# Global event type → required declaration mapping
# ---------------------------------------------------------------------------

# Notification events whose delivery depends on WHO sent them, not just on the
# declaration. ``notification_channel_settings`` is deliberately absent: it is
# channel config ({muted, priority}) with no source_app, so source filtering
# would deny it outright rather than scope it.
# Only events whose payload actually CARRIES a source. `notification_ack` /
# `notification_unack` broadcast a bare `{"ts": ...}` (see state.py), so they are
# absent here: filtering by a field the payload never has is not a filter, and a
# source-less frame would read as the system source. They are gated by their
# plain `notification` declaration via `_GLOBAL_EVENT_DECLARATIONS` instead,
# which is the strongest statement available for a payload that carries a
# timestamp and nothing else.
_SOURCE_FILTERED_EVENTS = frozenset(
    {
        "notification",
    }
)

# The canonical `source` values a note can carry, set server-side and not
# overridable from a request body:
#   "system"      -- payload_from_legacy() / _deliver_note() in notifications/bus.py
#   "app:<name>"  -- api_push_notification() in handlers/notifications_push.py
# Kept as constants here rather than imported (bus.py's is private) with
# `TestNotificationSourceParsing` pinning that the two agree.
# Mirrors apps/event_bus.APP_EVENT_WS_TYPE. Kept local rather than imported so
# the WS gate does not pull the app layer in at module scope;
# `TestAppEventFrames` pins that the two agree.
_APP_EVENT_WS_TYPE = "app_event"

_SYSTEM_SOURCE = "system"
_APP_SOURCE_PREFIX = "app:"


#: Notification metadata that carries NO attribution -- a bare ``{"ts": ...}``
#: (see state.py). Nothing in the payload says whose notification was acked, so
#: own-only ``notification`` cannot be honoured for them and they take the broad
#: scope. Allowing them on the plain declaration would grant an app the ack
#: stream for every OTHER app's and the system's notifications.
#: ``notifications_clear`` joins them for the same reason: it fires with an
#: empty payload when the WHOLE log is cleared, not just this app's slice, so
#: it cannot be judged "own" either.
_UNATTRIBUTED_NOTIFICATION_EVENTS = frozenset(
    {
        "notification_ack",
        "notification_unack",
        "notification_dismiss",
        # {ts, repeats, repeated_at}: a count and two times, and no source either.
        "notification_repeat",
        "notifications_clear",
    }
)

#: `<app>.<channel_id>` (handlers/notifications_push) or `system.<kind>`
#: (notifications/bus SYSTEM_CHANNELS) -- the prefix names the owner.
_CHANNEL_SETTINGS_EVENT = "notification_channel_settings"


def notification_channel_owner(channel: str) -> str:
    """The app (or "system") that owns a notification channel."""
    return channel.split(".", 1)[0] if "." in channel else ""


def notification_source_app(source: str) -> str:
    """The app that produced a notification, or "" if it was not an app push.

    The source is a CANONICAL, prefixed identity — `app:mochi`, never `mochi` —
    so comparing it against a bare app name silently never matches.
    """
    if source.startswith(_APP_SOURCE_PREFIX):
        return source[len(_APP_SOURCE_PREFIX) :]
    return ""


#: System channels whose notes describe the machine owner's own accounts, not this
#: Crew: ``system.relay`` names the Team Crews the owner's sign-in can open
#: (``relay_viewer/crew_notices.py``). Only the machine owner receives them, on
#: every transport; anyone else (a Shared Crew teammate, a non-owner dashboard
#: session, an app token) is withheld them, even where they pass the owner gate.
OWNER_ONLY_CHANNELS = frozenset({"system.relay"})


def owner_only_note(note: object) -> bool:
    """Whether *note* is on an owner-only channel (``OWNER_ONLY_CHANNELS``)."""
    fields = note if isinstance(note, dict) else {}
    return str(fields.get("channel", "")) in OWNER_ONLY_CHANNELS


#: Why a caller other than the machine owner was withheld an owner-only note.
OWNER_ONLY_NOTE = "owner_only_note"


def audit_owner_only_withheld(event_type: str) -> None:
    """Record, best-effort, that a non-owner was withheld an owner-only note."""
    try:
        _audit_deny(DASHBOARD_USER_AUDITEE, event_type, OWNER_ONLY_NOTE)
    except Exception:
        logger.debug("ws_event_scope: SEL audit for an owner-only withhold failed", exc_info=True)


_GLOBAL_EVENT_DECLARATIONS: dict[str, str] = {
    "notification": "notification",
    # Present so the completeness guard sees them classified -- the ACTUAL gate is
    # the stricter branch in ws_event_allowed, which these never reach.
    "notification_ack": "notification",
    "notification_unack": "notification",
    "notification_dismiss": "notification",
    "notification_repeat": "notification",
    "notifications_clear": "notification",
    # Channel mute/priority metadata only ({muted, priority}) -- same domain as
    # the notification events themselves, so it rides the same declaration.
    "notification_channel_settings": "notification",
    # The gateway's Do Not Disturb state ({until, manual}) -- settings, no note content.
    "notification_dnd": "notification",
    "sessions_restarting": "sessions",
    # A bare {"ts": ...} refresh signal -- no slot, no session key, no counts.
    # It says the session-health verdict moved and nothing about what it says, so
    # it rides the declaration that already governs the session domain rather
    # than inventing a scope. `events` and `api` are independent manifest fields,
    # so a holder of `sessions` is NOT thereby a reader of
    # `GET /api/sessions/health`; the frame discloses nothing that endpoint
    # would, and a holder of nothing still gets neither.
    "session_health_changed": "sessions",
    "yolo_expired": "yolo",
    # Artifact metadata only ({slug, version, deleted}) -- no content, no slot.
    "artifact_update": "artifacts",
    # Metadata only ({slug, kind, target}) -- but a pending skill's slug names
    # what the user is building, so it takes an explicit declaration rather
    # than riding Tier 0. Same treatment as artifact_update above.
    "skills.pending_changed": "skills",
    # A bare {"active": bool}, scoped with the queue it is read from.
    "skills.drafting_changed": "skills",
    # Metadata only ({action, source, count}): no rule text, no repo scope, no row
    # key, and only for the GLOBAL store an app token's read resolves to
    # (``kiro_crew.lesson_events``). Still an explicit declaration rather than Tier
    # 0, for the reason `skills.pending_changed` above gives: when the user is
    # teaching the agent is not every app's business. Holding `lessons` is not a
    # read grant either; the rows stay behind `permissions.api` and that route.
    "lessons.changed": "lessons",
    # Declared by its own literal name: this is already the correct Tier 2
    # shape (per-event opt-in), and it is the one declaration that exists in
    # the tree today (the workflows app), so the name must not change.
    "workflow_run_event": "workflow_run_event",
    # Metadata only ({slug}) and no slot -- but the slug NAMES a crew, which is
    # the same reason `skills.pending_changed` above takes an explicit
    # declaration rather than riding Tier 0: an app has no business learning the
    # roster from a refresh ping. The frame deliberately carries nothing else
    # (the ownership digest is withheld), and a client that acts on it re-reads
    # through the panel route, which re-applies the ownership check.
    "panel_published": "panels",
    # Metadata only ({slug}) and no slot, and it rides `panels` for exactly the
    # reason `panel_published` above does: the slug names a crewmate's own
    # dashboard, so an app has no business learning that roster from a refresh
    # ping. The frame says a value moved and nothing about the value; a client
    # that acts on it re-reads through the panel route, which re-applies the
    # ownership check.
    "dashboard_value_written": "panels",
    # Metadata only ({slug}) and no slot, on `panels` for its sibling's reasons
    # above. It says a crewmate's PAGE changed -- a template applied or a version
    # rolled back -- and nothing about which page or what is on it, so a client that
    # acts on it re-reads through the dashboard route, which is owner-gated and
    # re-applies that check. Declared rather than left to a tier for the same
    # reason: an app has no business learning the crewmate roster from a refresh
    # ping, and an unclassified event silently never reaches an app token at all.
    "dashboard_instance_changed": "panels",
    # Privileged
    "log": "log",
}


#: The ``slots`` frame is the one event whose ENVELOPE carries fields that are
#: not part of the thing being filtered. ``data`` is the slot list, and
#: ``_serialize_for_client`` re-filters that per app -- but the envelope also
#: carries two GLOBAL safety-posture booleans that no slot filter can narrow:
#:
#:   ``yolo``           -- is the blanket approval override active right now
#:   ``channelTrusted`` -- does any channel currently hold trust
#:
#: Both describe the operator's security posture, not the app's own slots, so
#: re-emitting them verbatim would give every app token an undeclared live read
#: of it on each re-push. ``yolo`` already HAS a scope in the
#: vocabulary (it gates ``yolo_expired``), so it reuses that one rather than
#: inventing a parallel name; ``channelTrusted`` has none and nothing in the app
#: SDK reads it, so it is withheld from app tokens outright instead of growing
#: the grant surface for a field with no consumer.
_YOLO_SCOPE = _GLOBAL_EVENT_DECLARATIONS["yolo_expired"]


def global_event_declared(event_type: str, allowed_events: frozenset[str]) -> bool:
    """Does *allowed_events* carry the declaration that governs *event_type*?

    A work-avoidance predicate, NOT the security gate: it lets a caller skip
    producing an event no connection can receive. The gate stays
    :func:`ws_event_allowed`, which every broadcast still passes through, so a
    True here never admits a frame on its own -- and it deliberately does not
    audit, because answering "would this connection ever want the event" is not a
    grant and recording it as one would bury the real decisions.

    Reads the same table and accepts the same ``<decl>`` / ``<decl>:all`` spelling
    as the global-declaration branch of :func:`_decide_ws_event`, so the two
    cannot drift. An unknown event is False, matching that branch's
    deny-by-default. A dashboard user is also False: its socket carries no
    declaration set at all (it is not gated by declarations), so a caller that
    means "someone asked for this" must not read an empty set as consent.
    """
    required_decl = _GLOBAL_EVENT_DECLARATIONS.get(event_type)
    if required_decl is None:
        return False
    return required_decl in allowed_events or f"{required_decl}:all" in allowed_events


def slots_envelope_extras(allowed_events: frozenset[str], *, yolo: bool) -> dict[str, bool]:
    """The envelope fields beyond ``data`` an app token may see on ``slots``.

    Returns only the permitted keys -- an omitted key must be left OUT of the
    envelope rather than sent as a falsy default: ``false`` is a factual claim
    ("the override is off") that a client acts on, and the shipped client
    already handles absence (it checks ``r.yolo !== undefined`` before it
    dispatches). ``channelTrusted`` is never returned. Callers build the
    envelope from this mapping instead of re-deriving the scope names, so the
    gate stays the single source of truth for what a declaration buys.
    """
    if _YOLO_SCOPE in allowed_events or f"{_YOLO_SCOPE}:all" in allowed_events:
        return {"yolo": yolo}
    return {}


# Everything the legacy ``"*"`` declaration grants. Derived from the tables
# above rather than hand-listed, so a declaration added later is covered by the
# wildcard automatically instead of being silently dropped from it.
_WILDCARD_SCOPES: frozenset[str] = frozenset(
    {"slots:all", "subagent:all", "notification:all", "notification:system"}
    | set(_GLOBAL_EVENT_DECLARATIONS.values())
    | {f"{d}:all" for d in _GLOBAL_EVENT_DECLARATIONS.values()}
)


# ---------------------------------------------------------------------------
# Allowed-event set computation (called once at WS connect time)
# ---------------------------------------------------------------------------


def build_allowed_event_set(events_declared: list[str]) -> frozenset[str]:
    """Convert a raw ``permissions.events`` list into a normalised frozenset.

    The returned set is stored on the WS connection object and passed to
    :func:`ws_event_allowed` on every broadcast.

    ``"*"`` is EXPANDED here, not carried through. It predates this scope
    vocabulary and meant "every event", but as an opaque set member no gate
    below recognises it — so a manifest that already declares ``["*"]`` would
    keep its subscription and silently receive nothing. Expanding at the one
    place that builds the set (instead of special-casing the wildcard in the
    event gate and again in each replay-subscription gate) keeps that decision
    in a single spot and cannot drift out of sync with them.
    """
    if "*" in events_declared:
        return _WILDCARD_SCOPES
    return frozenset(events_declared)


# ---------------------------------------------------------------------------
# Core filter: is this event allowed for this app token?
# ---------------------------------------------------------------------------


def ws_event_allowed(
    event_type: str,
    data: dict[str, Any],
    *,
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> bool:
    """Return True if an app token identified by *app* may receive this event.

    A thin wrapper over :func:`_decide_ws_event` whose only job is to make the
    SEL audit unmissable. The decision function has many ``return True`` paths
    (Tier 0, the always-admitted envelopes, each slot scope, each global scope),
    and auditing at each one would mean every future branch has to remember to
    report itself. Auditing the RESULT here means a branch added later is
    covered by construction.

    Denials are audited inside the decision function, where the reason is known.
    """
    allowed = _decide_ws_event(
        event_type, data, app=app, allowed_events=allowed_events, state=state
    )
    if allowed:
        _audit_allow(app, event_type)
    return allowed


def _decide_ws_event(
    event_type: str,
    data: dict[str, Any],
    *,
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> bool:
    """The authorization decision itself. Audits its own denials.

    ``data`` is the payload dict passed to ``broadcast_ws``.  This function is
    called **before** sending to each WS client; returning False suppresses the
    send.

    Dashboard-user tokens (empty *app*) always receive everything — callers
    should skip this function for them.  As a defense-in-depth measure this
    function still fails closed (returns False) if called with an empty app,
    since ``assert`` is compiled out under ``python -O``.
    """
    if not app:
        # Deny-by-default (CWE-269): a caller invoking this without an app
        # identity has no basis for authorisation.  Audit the denial so a
        # future refactor that reaches this branch (bypassing the caller's
        # dashboard-user pre-check) is observable in the trail.
        _audit_deny(app or "<empty>", event_type, "empty_app_denied")
        return False

    # Tier 0: always delivered
    if event_type in _TIER0_ALWAYS:
        return True

    # Revoked app: Tier 0 and nothing else. Checked here rather than left to the
    # declaration intersection because the branches below (``slots``, subagent
    # batches, and the own-slot default in ``_slot_visible``) deliberately admit
    # frames WITHOUT consulting ``allowed_events``, so an empty declaration set
    # does not reach them.
    if app_events_revoked(app):
        _audit_deny(app, event_type, "app_disabled")
        return False

    # Owner-only surfaces: the per-member event-log frames are the operator's
    # crew state, never an app's. A dashboard user already bypassed this gate;
    # an app token is denied with an explicit reason (not the unknown-event
    # floor) so the decision reads as intentional in the audit trail.
    if event_type in _OWNER_ONLY_EVENTS:
        _audit_deny(app, event_type, "owner_only")
        return False

    # ``slots`` is a full slot-list re-push.  The event itself is always
    # delivered — payload-level per-app filtering in
    # ``DashboardState._serialize_for_client`` enforces that an app only
    # sees the slots it's authorised for (own slots by default; foreign
    # slots require ``slots:user`` / ``slots:app:X`` / ``slots:all``).
    # Denying at the gate level would break the documented default that
    # every app sees updates to its OWN slots without an explicit
    # declaration, and would leave the app's sidebar stale after connect.
    if event_type == "slots":
        return True

    # Coalesced subagent batches carry per-item slots, not one frame slot —
    # admit here and let ``_serialize_for_client`` filter the items.
    if event_type in _SUBAGENT_BATCH_EVENTS:
        return True

    # Tier 1: slot-scoped events
    slot_key: str | None = data.get("slot")
    # ``slot_title`` and ``session_summary`` use ``key`` for the slot
    # identifier (rather than ``slot``) — normalise so we don't misclassify
    # them as no-slot-key.
    if slot_key is None and event_type in ("slot_title", "session_summary"):
        slot_key = data.get("key")
    # A GLOBALLY classified event must be judged by its own declaration, never
    # by a slot field that happens to appear in its payload. ``notify()`` meta
    # keys merge FLAT into the note (notifications/bus.py: "the frontend reads
    # note.job_id / note.slot / note.session_key directly"), and the notification
    # branch of ``DashboardState._broadcast`` hands that whole note to this gate
    # as ``data`` — so a real caller like the Slack heartbeat
    # (``notify("heartbeat", ..., meta={"slot": slot.key})``) puts a top-level
    # ``slot`` on a ``notification`` frame. Inferring slot-scoping from it would
    # route the frame into the slot branch below and return on slot visibility
    # ALONE, delivering the title/body to an app holding only ``slots:*`` and
    # never enforcing the ``notification`` scope this event actually requires.
    # The two tables are disjoint, so this only ever strips smuggled keys.
    if event_type in _GLOBAL_EVENT_DECLARATIONS:
        slot_key = None
    if event_type in _SLOT_SCOPED_EVENTS or slot_key is not None:
        if slot_key is None:
            # Unknown slot-scoped event shape — deny to be safe
            _audit_deny(app, event_type, "slot_scoped_no_slot_key")
            return False
        slot: _ChatSlot | None = state._slots.get(slot_key)
        if slot is None:
            # Slot no longer exists (race) — deny
            _audit_deny(app, event_type, "slot_missing")
            return False

        if event_type in _SUBAGENT_EVENTS:
            allowed = _subagent_visible(slot, app, allowed_events, state)
        else:
            allowed = _slot_visible(slot, app, allowed_events, state)
        if not allowed:
            _audit_deny(app, event_type, "slot_scope_denied")
        return allowed

    # Tier 2: global events
    # Unattributable notification metadata: only the broad scope covers it.
    if event_type in _UNATTRIBUTED_NOTIFICATION_EVENTS:
        if "notification:all" in allowed_events:
            return True
        _audit_deny(app, event_type, "notification_metadata_needs_all")
        return False

    # Channel settings ARE attributable, so do not force the broad scope on them:
    # an app learning its OWN channel was muted is exactly what `notification`
    # grants, while another app's channel is not.
    if event_type == _CHANNEL_SETTINGS_EVENT:
        owner = notification_channel_owner(str(data.get("channel", "")))
        if "notification:all" in allowed_events:
            return True
        if owner and owner == app and "notification" in allowed_events:
            return True
        if owner == _SYSTEM_SOURCE and "notification:system" in allowed_events:
            return True
        _audit_deny(app, event_type, "notification_channel_not_owned")
        return False

    # App-published events all ride ONE fixed WS type with the real event name
    # inside the envelope (see apps/event_bus.APP_EVENT_WS_TYPE), so the table
    # lookup above can never match them and this branch is what keeps them out
    # of the global deny -- without it an app receives none of its OWN events.
    #
    # Ownership decides it: the envelope names its publisher, and EventBus
    # already refused to publish anything outside that app's declared
    # `permissions.events`. So a publisher receiving its own event back needs no
    # second declaration check -- and re-checking would BREAK the apps that
    # declare `["*"]`, whose wildcard is expanded into core scopes that do not
    # contain their app-chosen event names. Frames from another app are denied:
    # app events have no cross-app opt-in (that is what exposeToApps does for
    # slots), and an unattributable envelope is denied too.
    if event_type == _APP_EVENT_WS_TYPE:
        publisher = str(data.get("app", ""))
        inner = str(data.get("event", ""))
        if publisher and inner and publisher == app:
            return True
        _audit_deny(app, event_type, "app_event_not_owned")
        return False

    required_decl = _GLOBAL_EVENT_DECLARATIONS.get(event_type)
    if required_decl is None:
        # Unknown event type — deny unknown events for app tokens
        logger.debug("ws_event_scope: unknown event %r denied for app %r", event_type, app)
        _audit_deny(app, event_type, "unknown_event")
        return False

    # notification: filtered by source_app.  An app must declare
    # ``notification`` to receive its OWN notifications and ``notification:all``
    # to receive foreign ones.  Deny-by-default (CWE-269): if neither is
    # declared, own-app notifications are also denied — apps that want push
    # notifications must opt in explicitly.
    #
    # System-sourced notifications (source == "system" or source == "") are
    # gateway-internal sends (send_message MCP tool, heartbeat, cron fallback).
    # They carry no ``source_app`` because they flow through state.notify(),
    # which has no per-app channel. They need their OWN declaration
    # (``notification:system``): that stream is user content, not the app's
    # own, so folding it into ``notification`` would make a single declaration
    # a broad grant -- the shape this module exists to remove.
    if event_type in _SOURCE_FILTERED_EVENTS:
        # The note's field is `source` and its app form is PREFIXED
        # (e.g. `app:mochi-pet`); `source_app` and `app` are not keys any emitter
        # writes. Parse the canonical value and let ONLY the literal "system"
        # mean system, so an unrecognised or absent source is denied rather than
        # treated as the shared stream that every `notification:system` holder
        # reads.
        source = str(data.get("source", ""))
        source_app = notification_source_app(source)
        if "notification:all" in allowed_events:
            return True
        if source_app and source_app == app and "notification" in allowed_events:
            return True
        if source == _SYSTEM_SOURCE and "notification:system" in allowed_events:
            # ``notification:all`` is handled above; the system stream has its
            # own opt-in because it carries user content, not the app's own.
            return True
        if source_app and source_app == app:
            _audit_deny(app, event_type, "notification_not_declared")
        elif source == _SYSTEM_SOURCE:
            _audit_deny(app, event_type, "notification_system_not_declared")
        else:
            _audit_deny(app, event_type, "notification_scope_denied")
        return False

    if required_decl in allowed_events or f"{required_decl}:all" in allowed_events:
        return True
    _audit_deny(app, event_type, "global_scope_denied")
    return False


# ---------------------------------------------------------------------------
# Slot visibility helpers
# ---------------------------------------------------------------------------


def _slot_visible(
    slot: _ChatSlot,
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> bool:
    """Return True if *app* may receive slot-scoped events for *slot*."""
    # circular import: state_parts/slots_push.py's broadcast_ws imports ws_event_allowed from
    # this module at runtime; importing SlotOrigin at module scope would
    # create a bootstrap cycle during state.py initialisation.
    from kiro_crew.dashboard.state import SlotOrigin

    # Own slot: visible unless the app has been revoked. ``filter_slots_for_app``
    # calls this directly, bypassing ``ws_event_allowed``'s revocation check, so
    # the guard has to repeat here or a disabled app still gets its own slots.
    if getattr(slot, "_app", "") == app:
        return not app_events_revoked(app)

    # slots:all -- broad, self-declared (see module docstring)
    if "slots:all" in allowed_events:
        return True

    # slots:user — user-initiated slots
    # slots:user — user-initiated slots only.  ``getattr`` defaults to ``""``
    # (a sentinel that matches NO scope declaration) so a slot with no recorded
    # origin, or a race that leaves ``_origin`` unset, remains INVISIBLE
    # rather than being silently classified as USER.  Deny-by-default (CWE-269).
    if getattr(slot, "_origin", "") == SlotOrigin.USER and "slots:user" in allowed_events:
        return True

    # slots:app:<name> — specific app's slots, requires target opt-in
    slot_owner = getattr(slot, "_app", "")
    if slot_owner and f"slots:app:{slot_owner}" in allowed_events:
        if _target_exposes_to(slot_owner, app, state):
            return True

    return False


def persisted_replay_denial_reason(state: Any, slot_key: str, record: dict) -> str:
    """``""`` when a persisted run may be replayed into *slot_key*, else the reason.

    Companion to :func:`_subagent_visible` below, and it lives here for that
    reason: that gate answers "may this app receive subagent events for this
    slot" from the slot's CURRENT owner, which is the right question for a live
    run and the wrong one for a run read back off disk. Slot keys are
    caller-supplied and are not namespaced by app, so the key an app's run was
    recorded under can later be created by a DIFFERENT app -- and the gate would
    then admit the old run to the new owner. The run's own recorded app is the
    missing half of the decision, so it is compared here.

    Two refusals, not one, because they mean different things and an operator
    reads the reason: ``slot_missing`` is the same reason the live gate gives when
    no slot answers the key, which on a lazily hydrated slot is ordinary rather
    than adversarial; ``persisted_owner_mismatch`` is a real cross-owner refusal.
    Collapsing them would file every cold-start reconnect as a security event and
    dilute the stream the real one has to be visible in.

    Equality both ways, and fail closed. A run no app owns carries ``""``, which
    matches only a slot no app owns, so an app never receives a person's run and
    a person never receives an app's. ``get_slot`` is deliberate over a raw
    ``_slots`` read: it also answers ``None`` for a slot still under
    construction, and an admission decision must not be made against a
    not-yet-finalized session.
    """
    if not slot_key:
        return "slot_missing"
    getter = getattr(state, "get_slot", None)
    if callable(getter):
        slot = getter(slot_key)
    else:
        slot = getattr(state, "_slots", {}).get(slot_key)
    if slot is None:
        return "slot_missing"
    if str(getattr(slot, "_app", "") or "") != str(record.get("app") or ""):
        return "persisted_owner_mismatch"
    return ""


def slot_owner_snapshot(state: object) -> dict[str, str]:
    """Every live slot's current owning app, as a plain mapping.

    Taken on the EVENT LOOP so an off-loop scan can size its row cap over the
    records a socket may actually see, without that scan reading live state from
    a worker thread. It is a snapshot and nothing more: the decision to deliver a
    record is taken again on the loop by ``persisted_replay_denial_reason``,
    because a slot's owner can be reclaimed while the scan runs.
    """
    slots = dict(getattr(state, "_slots", {}) or {})
    return {key: str(getattr(slot, "_app", "") or "") for key, slot in slots.items()}


def persisted_snapshot_denial_reason(
    snapshot: dict[str, str], slot_key: str, record: object
) -> str:
    """``""`` when a snapshot of slot owners would admit this record, else the reason.

    The same answer shape as :func:`persisted_replay_denial_reason`, deliberately:
    these are the two halves of ONE decision -- this one sizes the cap off-loop,
    that one decides delivery on the loop -- and a bool here could not name which
    refusal happened, so a caller would have to withhold the record silently.
    Withholding IS the permission decision, so it carries the same two reasons the
    authoritative half gives, and the same fail-closed default: a slot the
    snapshot does not hold is refused rather than assumed absent-and-harmless.

    Its answer governs only the cap: admitting a foreign record here would spend a
    slot the caller's own runs need, and counting one would disclose how many
    foreign runs exist.
    """
    if not slot_key or slot_key not in snapshot:
        return "slot_missing"
    getter = getattr(record, "get", None)
    if not callable(getter):
        return "slot_missing"
    if snapshot[slot_key] != str(getter("app") or ""):
        return "persisted_owner_mismatch"
    return ""


def visible_subagent_slot_keys(
    state: Any,
    app: str,
    allowed_events: frozenset[str],
    *,
    dashboard_user: bool,
) -> set[str]:
    """Slot keys this client may receive subagent events for, as a plain set.

    Taken on the EVENT LOOP for the same reason as :func:`slot_owner_snapshot`,
    and for the same consumer: an off-loop scan needs to size its row cap over
    the records this client may actually SEE, and visibility is a live-state
    question. Without it the cap is spent on records the per-frame gate will drop
    afterwards, so a burst of invisible newer runs hides the client's own older
    visible ones -- and the cut count, computed over the wrong set, reports
    nothing was lost.

    Ownership and visibility are INDEPENDENT bounds and both are needed: a record
    may name a slot this client owns yet carry an event the client never declared,
    and it may be visible under a declaration while belonging to another app. The
    authoritative per-frame gate still runs afterwards; this only decides the cap.

    Safe to use BEFORE the cap even though the answer can move between the two
    evaluations, because of which way it moves. ``app_events_revoked`` reports NOT
    revoked on a cold cache and schedules the refresh, so the cold answer is the
    OPEN one and warming can only narrow it -- pre-cap open then post-cap closed
    costs a cap slot, which the authoritative gate then correctly reclaims. The
    losing direction needs the opposite move, closed here and open there, which
    takes an app being re-enabled mid-scan; that costs one run one replay and the
    next reconnect carries it. A record whose slot is not live at all is not this
    predicate's case: the ownership half answers ``slot_missing`` for it.
    """
    slots = dict(getattr(state, "_slots", {}) or {})
    if dashboard_user:
        # The dashboard user passes the per-frame gate unconditionally, so every
        # live slot is visible and the cap is already sized over the right set.
        return set(slots)
    if not app:
        return set()
    return {
        key for key, slot in slots.items() if _subagent_visible(slot, app, allowed_events, state)
    }


def persisted_precap_readings(
    state: Any,
    app: str,
    allowed_events: frozenset[str],
    *,
    dashboard_user: bool,
) -> tuple[dict[str, str], set[str]]:
    """The two loop-taken readings :func:`persisted_precap_denial_reason` consumes.

    Built here, as one named unit, so the pairing is a tested thing rather than two
    inline calls at a call site no test can reach. The order matters to nobody but
    the type checker; what matters is that BOTH are taken, from the same state, at
    the same instant, before the off-loop scan starts.
    """
    return (
        slot_owner_snapshot(state),
        visible_subagent_slot_keys(state, app, allowed_events, dashboard_user=dashboard_user),
    )


def persisted_precap_denial_reason(
    owners: dict[str, str],
    visible_keys: set[str],
    slot_key: str,
    record: object,
) -> str:
    """``""`` when the pre-cap bounds admit this record, else the reason.

    The WHOLE pre-cap decision, in one place, because it has two independent
    halves and splitting them across a caller invites one of them to be forgotten
    on the next read path: visibility answers whether this client may receive the
    record at all, ownership answers whether the run belongs to the slot's present
    owner. Both are live-state questions, so both arrive as loop-taken readings --
    ``visible_subagent_slot_keys`` and ``slot_owner_snapshot`` -- and both decide
    the cap only, with the authoritative per-frame gate still running afterwards.

    Visibility is checked FIRST because it is the broader refusal: a record this
    client cannot see is not its business whoever owns the slot, and reporting it
    as an ownership mismatch would put a declaration gap into the stream an
    operator reads for cross-app breaches.
    """
    if slot_key not in visible_keys:
        return "persisted_not_visible"
    return persisted_snapshot_denial_reason(owners, slot_key, record)


def _subagent_visible(
    slot: _ChatSlot,
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> bool:
    """Return True if *app* may receive subagent events for *slot*.

    Subagent visibility is an independent dimension from slot content visibility:
    an app may declare ``subagent:user`` without needing ``slots:user``.
    Falls back to slot visibility if no subagent-specific declaration is present.
    """
    # circular import: see _slot_visible above.
    from kiro_crew.dashboard.state import SlotOrigin

    # Own slot: visible unless the app has been revoked — see _slot_visible.
    # ``filter_subagent_batch_for_app`` also reaches this without passing through
    # ``ws_event_allowed``.
    if getattr(slot, "_app", "") == app:
        return not app_events_revoked(app)

    if "subagent:all" in allowed_events:
        return True

    # subagent:user
    # subagent:user — same fail-closed default as _slot_visible above.
    if getattr(slot, "_origin", "") == SlotOrigin.USER and "subagent:user" in allowed_events:
        return True

    # subagent:app:<name>
    slot_owner = getattr(slot, "_app", "")
    if slot_owner and f"subagent:app:{slot_owner}" in allowed_events:
        if _target_exposes_to(slot_owner, app, state):
            return True

    # Fall back to general slot visibility (if you can see the slot, you can see its subagents)
    return _slot_visible(slot, app, allowed_events, state)


# ---------------------------------------------------------------------------
# Manifest exposure cache — ``get_app_manifest`` stats, reads and re-parses the
# JSON file on every call (no internal cache).  ``_target_exposes_to`` runs on
# the WS broadcast hot path (once per cross-app slot event via
# ``_slot_visible``/``_subagent_visible``), and ``ws_event_allowed`` is a
# SYNCHRONOUS function called from inside ``_send_ws_all``'s per-client loop —
# it cannot await, so it must never touch the disk itself.  Every load is
# therefore pushed off the loop and the cache is served
# stale-while-revalidate:
#
#   fresh entry    -> return it
#   stale entry    -> return the STALE value, schedule a refresh
#   no entry       -> return empty (fail closed), schedule a refresh
#
# A cold miss withholds one cross-app frame until the refresh lands, which is
# the safe direction and matches this module's fail-closed policy.  Serving a
# stale entry costs at most ``_MANIFEST_EXPOSE_TTL_SECS`` of staleness on a
# manifest edit — the same bound the previous blocking implementation had.
# ---------------------------------------------------------------------------

_MANIFEST_EXPOSE_TTL_SECS = 30.0
_exposeto_cache: dict[str, tuple[float, frozenset[str]]] = {}
#: Apps with a refresh already scheduled, so a broadcast burst on a cold or
#: stale entry queues ONE thread job instead of one per event per client.
_exposeto_refreshing: set[str] = set()


def _read_expose_to(target_app: str) -> frozenset[str]:
    """Blocking read of *target_app*'s ``exposeToApps`` set. Fail-closed.

    Synchronous by design — callers MUST run it off the event loop (see
    ``_schedule_expose_to_refresh``).

    A disabled *target_app* exposes to nobody, even if its manifest still
    declares ``exposeToApps``: disabling does not delete the manifest, so
    without this check an observing app's ``slots:app:<target_app>`` grant
    would outlive the disable — mirroring the check :func:`app_events_revoked`
    already applies to the target's OWN socket.
    """
    try:
        if not is_app_enabled(target_app):
            return frozenset()
        manifest = get_app_manifest(target_app)
        if manifest is None:
            return frozenset()
        return frozenset(manifest.permissions.exposeToApps)
    except Exception:
        logger.debug(
            "ws_event_scope: could not load manifest for %r, denying cross-app access",
            target_app,
        )
        return frozenset()


def _schedule_expose_to_refresh(target_app: str) -> None:
    """Refresh one cache entry off the event loop, at most one job in flight.

    Falls back to a synchronous read when there is no running loop (tests, CLI
    paths): blocking is only a problem on the loop thread, and refusing to load
    at all there would make the cache permanently cold.
    """
    if target_app in _exposeto_refreshing:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _exposeto_cache[target_app] = (time.monotonic(), _read_expose_to(target_app))
        return

    _exposeto_refreshing.add(target_app)

    try:
        future = loop.run_in_executor(None, _read_expose_to, target_app)
    except RuntimeError:
        # Loop shutting down / executor gone — drop the refresh; the entry stays
        # as-is and the next broadcast reschedules.
        _exposeto_refreshing.discard(target_app)
        return

    def _store(fut: Any) -> None:
        _exposeto_refreshing.discard(target_app)
        try:
            _exposeto_cache[target_app] = (time.monotonic(), fut.result())
        except BaseException:
            # BaseException, not Exception: a cancelled future raises
            # CancelledError, which does not derive from Exception, and letting
            # it escape a call_soon callback only produces loop-handler noise.
            # The entry is already released above, so a failed refresh just
            # leaves the previous value (or nothing) for the next broadcast to
            # retry against.
            logger.debug("ws_event_scope: exposeToApps refresh failed for %r", target_app)

    future.add_done_callback(_store)


def _load_expose_to(target_app: str) -> frozenset[str]:
    """Return the *target_app*'s ``permissions.exposeToApps`` set, cached.

    Never blocks: an empty frozenset means "expose to nobody", which is also
    what a not-yet-loaded entry returns (fail closed).
    """
    cached = _exposeto_cache.get(target_app)
    if cached is not None:
        if (time.monotonic() - cached[0]) < _MANIFEST_EXPOSE_TTL_SECS:
            return cached[1]
        _schedule_expose_to_refresh(target_app)
        return cached[1]
    _schedule_expose_to_refresh(target_app)
    return _exposeto_cache.get(target_app, (0.0, frozenset()))[1]


# ---------------------------------------------------------------------------
# Live declaration refresh — a socket's scope must be able to SHRINK
#
# ``_allowed_events`` is resolved once at connect. A manifest edit or an
# ``app disable`` (which rewrites the registry without closing sockets) would
# otherwise leave the revoked scopes usable on an already-open connection until
# it happens to drop.
#
# ``effective_allowed_events`` therefore INTERSECTS the connect-time snapshot
# with the currently declared set on every decision. Intersection, not
# replacement, is the whole design:
#
#   * a NARROWED or deleted manifest takes effect immediately (the point), and
#   * a WIDENED manifest does NOT retroactively grant an open socket new scopes
#     — that requires a reconnect, so the grant is always one the connection was
#     authenticated for, and a manifest edit can never escalate a live session.
#
# Closing the socket instead was rejected: it would cut a streaming turn
# mid-flight and turn a manifest save into a reconnect storm, while delivering
# no tighter guarantee than withholding the events does.
#
# The reload is the same shape as the ``exposeToApps`` cache above — never a
# disk read on the loop, refreshed off-loop, stale-while-revalidate — because
# this runs on the same synchronous broadcast path. The one difference is what a
# COLD miss returns: an unknown ``exposeToApps`` denies (a cross-app grant is
# opt-in), but an unknown declaration set must fall back to the CONNECT-TIME
# SNAPSHOT rather than to empty, or the first broadcast after a gateway restart
# would withhold every event from every app until the refresh lands. The
# snapshot is itself an authenticated read of the same file, so leaning on it
# for one refresh interval never widens anything.
# ---------------------------------------------------------------------------

# ``(read_at, enabled, events, unreadable, not_before)``: *events* is the WebSocket's mapping
# (an unreadable set stored as empty); *unreadable* is :func:`declared_events_unreadable`'s;
# *not_before* is the app's token cutoff, None when there is none to judge by.
_declared_cache: dict[str, tuple[float, bool, frozenset[str], bool, float | None]] = {}
_declared_refreshing: set[str] = set()


def _read_declared_events(app: str) -> tuple[bool, frozenset[str]]:
    """Blocking read of *app*'s ``enabled`` flag and ``permissions.events`` set.

    Synchronous by design — callers MUST run it off the event loop.

    ENABLEMENT is part of the answer, not a separate concern: ``disable_app``
    flips ``enabled`` in ``installed.json`` and leaves ``app.json`` untouched, so
    reading the manifest alone reports a disabled app's declarations unchanged and
    the intersection would keep honouring them.

    Both facts come back from ONE read, and are cached as one tuple, because they
    are only sound together: the empty declaration set of a disabled app is
    indistinguishable from that of an enabled app which declares no events, and
    those two must be treated differently (the latter still sees its OWN slots by
    documented default, the former must see nothing but Tier 0). A second cache
    keyed independently could report ``enabled`` for a set that was read while the
    app was disabled.

    An app that is disabled or uninstalled reports ``(False, frozenset())`` — no
    declarations AND revoked, so ``app_events_revoked`` also withholds the
    own-slot default. Revocation requires POSITIVE evidence of disablement: an
    unreadable or missing ``app.json`` on a still-enabled app reports ``(True,
    frozenset())`` instead, because a corrupt/transient manifest read is not a
    revocation and blanking the app's own chat over one would be a costly false
    positive. It still declares nothing, so every DECLARED scope is withheld.
    """
    enabled, events = _read_declared_events_checked(app)
    return (enabled, frozenset() if events is None else events)


def _read_declared_events_checked(app: str) -> tuple[bool, frozenset[str] | None]:
    """:func:`_read_declared_events`, with ``None`` for a set that could not be read.

    The WebSocket maps ``None`` to the empty set (own slots only, see above); the
    SSE doors, which have no socket to keep alive, send Tier 0 only on it instead.
    A successful read that declares nothing stays ``frozenset()``. The set counts
    as read only when ``read_declared`` returned the manifest's entries: a manifest
    that is missing or does not parse (``get_app_manifest`` returns ``None``), or
    ``staged_app_grants`` returning before it reads (an update moving the tree),
    is unreadable too, where the grants call alone would report approving nothing.
    """
    try:
        enabled = is_app_enabled(app)
    except Exception:
        # Indeterminate — not positive evidence of disablement.
        logger.debug("ws_event_scope: could not read enablement for %r", app)
        return (True, None)
    if not enabled:
        return (False, frozenset())
    try:
        read = False

        def _declared() -> list[str] | None:
            nonlocal read
            manifest = get_app_manifest(app)
            if manifest is None:
                return None
            declared = list(manifest.permissions.events)
            read = True
            return declared

        # An update's added entries stay out until the owner approves them.
        approved = staged_app_grants(app, "events", _declared)
        if not read:
            return (True, None)
        return (True, build_allowed_event_set(approved))
    except Exception:
        logger.debug("ws_event_scope: could not reload declarations for %r", app)
        return (True, None)


def _read_declared_entry(app: str) -> tuple[bool, frozenset[str] | None, float | None]:
    """:func:`_read_declared_events_checked` plus *app*'s token cutoff, for the cache.

    Enablement is read first: a re-enable that lands between the two reads then
    caches the app as still off (Tier 0) until the next refresh, never as on with no
    cutoff, which would hand a socket from before the disable the app's frames.
    """
    enabled, events = _read_declared_events_checked(app)
    try:
        not_before = app_token_cutoff(app)
    except Exception:
        logger.debug("ws_event_scope: could not read the token cutoff for %r", app)
        not_before = None
    return (enabled, events, not_before)


def _store_declared(
    app: str, enabled: bool, events: frozenset[str] | None, not_before: float | None
) -> None:
    """Cache one checked read: the WebSocket's mapping, the unreadable marker, the cutoff."""
    _declared_cache[app] = (
        time.monotonic(),
        enabled,
        frozenset() if events is None else events,
        events is None,
        not_before,
    )


def _schedule_declared_refresh(app: str) -> None:
    """Refresh one declaration entry off the event loop, one job in flight."""
    if app in _declared_refreshing:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _store_declared(app, *_read_declared_entry(app))
        return

    _declared_refreshing.add(app)

    try:
        future = loop.run_in_executor(None, _read_declared_entry, app)
    except RuntimeError:
        _declared_refreshing.discard(app)
        return

    def _store(fut: Any) -> None:
        _declared_refreshing.discard(app)
        try:
            _store_declared(app, *fut.result())
        except BaseException:
            # BaseException: a cancelled future raises CancelledError, which is
            # not an Exception, and letting it escape a call_soon callback only
            # produces loop-handler noise.
            logger.debug("ws_event_scope: declaration refresh failed for %r", app)

    future.add_done_callback(_store)


def load_declared_events_for_connect(app: str) -> tuple[bool, frozenset[str]]:
    """Blocking connect-time read of *app*'s enablement + scopes, priming the cache.

    Synchronous by design — the WS connect path MUST run it off the event loop.

    Callers get the pair to act on directly (refuse the socket when disabled) AND
    the cache is primed as a side effect, which closes the cold-miss window that
    would otherwise open on every reconnect: ``app_events_revoked`` reports NOT
    revoked on a cold cache, so without this the initial slots push and the log
    replay would both be judged against an unverified snapshot before the first
    background refresh landed. Priming here means the first frame is already
    gated on an authoritative read.

    This is also the only place the connect snapshot is built, so the connect
    path cannot drift from what the live narrowing path reads.
    """
    enabled, events, not_before = _read_declared_entry(app)
    _store_declared(app, enabled, events, not_before)
    return (enabled, frozenset() if events is None else events)


def load_declared_events_checked(app: str) -> tuple[bool, frozenset[str] | None]:
    """:func:`load_declared_events_for_connect`, reporting an unreadable set as ``None``.

    The cache is primed as a WebSocket connect primes it, with the marker kept in
    its own field for :func:`declared_events_unreadable`.
    """
    enabled, events, not_before = _read_declared_entry(app)
    _store_declared(app, enabled, events, not_before)
    return (enabled, events)


def declared_events_unreadable(app: str) -> bool:
    """Whether *app*'s cached declarations were last found unreadable. Never blocks.

    The SSE doors check it before each live decision and send Tier 0 only on it,
    as they do on an unreadable connect read; the WebSocket keeps the own-slot
    default. A cold miss schedules the refresh and reports readable: the stream's
    connect read primed the cache and carries its own marker.
    """
    cached = _declared_cache.get(app)
    if cached is None:
        _schedule_declared_refresh(app)
        return False
    if (time.monotonic() - cached[0]) >= _MANIFEST_EXPOSE_TTL_SECS:
        _schedule_declared_refresh(app)
    return cached[3]


def effective_allowed_events(app: str, connect_snapshot: frozenset[str]) -> frozenset[str]:
    """The scopes *app* may use RIGHT NOW on a socket opened with *connect_snapshot*.

    Never blocks. Returns the intersection with the currently declared set, so a
    revoked scope stops being honoured within one refresh interval without the
    socket being closed.
    """
    cached = _declared_cache.get(app)
    if cached is not None:
        if (time.monotonic() - cached[0]) >= _MANIFEST_EXPOSE_TTL_SECS:
            _schedule_declared_refresh(app)
        return connect_snapshot & cached[2]
    _schedule_declared_refresh(app)
    return connect_snapshot


def app_events_revoked(app: str) -> bool:
    """Return True if *app* is currently disabled/uninstalled, so it gets Tier 0 only.

    Never blocks. This is the companion to :func:`effective_allowed_events`: the
    intersection there withholds every DECLARED scope from a disabled app, but the
    own-slot default in :func:`_slot_visible` / :func:`_subagent_visible` grants an
    app its own slots WITHOUT consulting declarations at all, so narrowing the
    declaration set cannot reach it. ``disable_app`` does not revoke the app token
    (``token_auth`` has no enablement check, and every app backend route gates on
    ``is_app_enabled`` itself), so a disabled app can still hold an open
    ``/api/ws`` socket — without this, its own slots' chat content keeps streaming.

    A COLD miss reports NOT revoked (and schedules the refresh) for the same
    reason the declaration cache falls back to the connect snapshot: reporting
    "revoked" for an unknown app would blank every app's own slots on the first
    broadcast after a gateway restart. One refresh interval of unrevoked
    visibility is the conservative side here; the socket was authenticated
    against the same file at connect.
    """
    cached = _declared_cache.get(app)
    if cached is None:
        _schedule_declared_refresh(app)
        return False
    if (time.monotonic() - cached[0]) >= _MANIFEST_EXPOSE_TTL_SECS:
        _schedule_declared_refresh(app)
    return not cached[1]


def _target_exposes_to(target_app: str, requesting_app: str, state: DashboardState) -> bool:
    """Return True if *target_app*'s manifest allows *requesting_app* to observe it.

    Reads ``permissions.exposeToApps`` from the target app's installed
    manifest.  Uses a 30-second local TTL cache (``_exposeto_cache``) to
    bound WS broadcast hot-path disk I/O — ``get_app_manifest`` itself
    re-reads and re-parses the JSON on every call, so without this cache a
    busy multi-app dashboard would hit the filesystem on every cross-app
    slot event.
    """
    expose = _load_expose_to(target_app)
    return "*" in expose or requesting_app in expose


# ---------------------------------------------------------------------------
# slots initial-push filter (applied when a new WS client connects)
# ---------------------------------------------------------------------------


def filter_subagent_batch_for_app(
    items: list[dict[str, Any]],
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
    *,
    msg_type: str = "subagent_batch_update",
) -> list[dict[str, Any]]:
    """Filter one coalesced subagent batch frame down to the permitted items.

    Each item carries its own ``slot`` (``SubagentEventCoalescer`` seeds every
    buffered entry with one), so the frame is filtered per row rather than
    accepted or denied whole. Reuses :func:`_subagent_visible` — the same
    predicate the per-event path uses — so batched and unbatched delivery
    cannot drift apart. An item with no resolvable slot is dropped (fail
    closed), matching the per-event gate's ``slot_missing`` denial.

    The frame ITSELF is already audited once by :func:`ws_event_allowed` (it is
    admitted unconditionally at the gate, per-item filtering happens here
    instead). Each item decision gets its own deduplicated record too — a
    ``_item`` reason suffix keeps it out of the frame-level dedup key — since a
    per-item CWE-269 decision is exactly the kind of permission decision
    ``AUTOSDE.yaml`` requires an SEL event for, hot-path volume notwithstanding:
    the existing dedup window bounds it the same way it bounds every other
    decision here.
    """
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        slot = state._slots.get(str(item.get("slot", "")))
        if slot is None:
            continue
        if _subagent_visible(slot, app, allowed_events, state):
            out.append(item)
            _audit_allow(app, f"{msg_type}_item")
        else:
            _audit_deny(app, f"{msg_type}_item", "slot_scope_denied")
    return out


def filter_slots_for_app(
    slots: list[dict[str, Any]],
    app: str,
    allowed_events: frozenset[str],
    state: DashboardState,
) -> list[dict[str, Any]]:
    """Filter the slots list sent on initial WS connect for an app token.

    ``slots`` is the raw list from ``[s.to_dict() for s in state._slots.values()]``.
    Returns only the slots the app is allowed to see.

    The ``slots`` frame itself is already audited once by :func:`ws_event_allowed`
    (it is admitted unconditionally at the gate; per-item filtering happens
    here). Each item decision gets its own deduplicated ``slots_item`` record
    too, for the same reason :func:`filter_subagent_batch_for_app` audits its
    items: this is a per-slot CWE-269 decision, not a detail of the frame-level
    one already logged.
    """
    result = []
    for slot_dict in slots:
        slot_key = slot_dict.get("key", "")
        slot = state._slots.get(slot_key)
        if slot is None:
            continue
        if _slot_visible(slot, app, allowed_events, state):
            result.append(
                _strip_pin_rank(_strip_source_link_status(_withhold_from_apps(slot_dict)))
            )
            _audit_allow(app, "slots_item")
        else:
            _audit_deny(app, "slots_item", "slot_scope_denied")
    return result


#: Slot-row fields for a person's dashboard only. The WS app frame is built from
#: the dashboard-user list, so they are removed here as well as never being put
#: on the bare list (``slack/code_channels/dashboard_view.py``). ``person_asks`` is on the
#: bare list, and holds the words of a work ledger no app may read (``crew_work``).
#: ``run_yourself`` is the owner's alone (``run_yourself_fence``).
_PERSON_ONLY_SLOT_KEYS = ("code_channel", "code_channel_pending", "person_asks", "run_yourself")


def _withhold_from_apps(slot_dict: dict[str, Any]) -> dict[str, Any]:
    """A copy of *slot_dict* without :data:`_PERSON_ONLY_SLOT_KEYS` (or itself)."""
    if not any(k in slot_dict for k in _PERSON_ONLY_SLOT_KEYS):
        return slot_dict
    return {k: v for k, v in slot_dict.items() if k not in _PERSON_ONLY_SLOT_KEYS}


# Credential-backed chip fields attached by ``state._project_source_links``.
# The general broadcast carries them for a dashboard user (public repos), but
# an app token must never receive provider status — its scope is slot metadata,
# not the operator's credential-backed view of a repository. Stripped here so
# widening the general list for dashboard users cannot leak into an app frame.
_SOURCE_LINK_STATUS_KEYS = ("ci", "ciPending", "state", "mergeable", "mergeStateStatus")


def _strip_pin_rank(slot_dict: dict[str, Any]) -> dict[str, Any]:
    """Return *slot_dict* without its pinned-order fields.

    A rank is a position in the person's whole pinned order, so in a filtered
    view the gaps between the ranks left would count the pinned sessions the
    caller cannot see. The order is the person's; scoped callers get none of it.
    """
    from kiro_crew.dashboard.pinned_session_order import PIN_ORDER_FIELDS

    if PIN_ORDER_FIELDS.isdisjoint(slot_dict):
        return slot_dict
    return {k: v for k, v in slot_dict.items() if k not in PIN_ORDER_FIELDS}


def _strip_source_link_status(slot_dict: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of *slot_dict* with chip status removed from source links.

    Only touches slots that carry source links with status; otherwise returns
    the input unchanged (no needless copy on the hot path).
    """
    links = slot_dict.get("source_links")
    if not links or not any(any(k in link for k in _SOURCE_LINK_STATUS_KEYS) for link in links):
        return slot_dict
    cleaned = dict(slot_dict)
    cleaned["source_links"] = [
        {k: v for k, v in link.items() if k not in _SOURCE_LINK_STATUS_KEYS} for link in links
    ]
    return cleaned
