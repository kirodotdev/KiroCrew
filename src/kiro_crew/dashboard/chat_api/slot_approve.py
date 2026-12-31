"""The approve route (``POST /api/chat/slots/{slot}/approve``): one answer to one pending
tool approval, with the target, override and timed-grant checks only it runs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.always_allow_tool import ACTION as _ALWAYS_ALLOW_TOOL
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ACTIONS

if TYPE_CHECKING:
    import time

    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        GrantDeadline,
        _ChatSlot,
        _deny_app_yolo,
        _deny_approval_mode,
        _get_pattern_from_pending,
        _is_deny_override_card,
        _mark_permission_resolved,
        _pending_elicitation_ids,
        _shared_crew_teammate,
        _teammate_outside_session,
        base_consent_pattern,
        base_trust_patterns,
        deny_app_session_control,
        deny_session_approval_caller,
        effective_session_key,
        grant_deadline,
        logger,
        native_resolution_target,
        parse_grant_ttl,
        read_bounded_json,
        record_trust_grant,
        row_mid,
        safety_override,
        sel,
        session_mode_permitted,
        slot_not_found,
        trust_reaches_subagents,
        yolo_policy_permits,
    )


def bare_approval_decide_allowed(request: web.Request) -> bool:
    """Whether *request* may decide a tool approval by its request id alone.

    A request id is minted by the caller that raised the approval and can recur,
    so a decide that names only the id resolves whichever request holds it at
    that moment. The owner-bound targets (``origin=coordinator`` with the exact
    slot and instance, or ``origin: "native"`` with the row's ``request_mid``)
    name the request a card actually showed and are accepted from every caller.

    The bare form is accepted only from the dashboard user's own browser
    session: the auth middleware sets a PRESENT, empty ``app`` claim for a
    validated dashboard session token (the same positive proof
    ``is_owner_dashboard_request`` reads), and ``internal_auth`` marks a loopback
    ``X-Internal-Secret`` caller (an agent, MCP tool or cron), which is not a
    person looking at a card. Every other caller (internal secret, or any
    request the middleware left without a dashboard-user claim) must send an
    owner-bound target. App callers are judged by their own grant path before
    this check and never reach it.
    """
    if request.get("internal_auth") is True:
        return False
    return request.get("app", None) == ""


def _approval_target_required() -> web.Response:
    return web.json_response(
        {
            "error": "an owner-bound approval target is required",
            "code": "approval_target_required",
        },
        status=404,
    )


def _strict_native_owner(
    state: DashboardState, slot: _ChatSlot, request_id: str, request_mid: str
) -> _ChatSlot | None:
    """The slot holding the live native request *request_id* stamped *request_mid*.

    That is *slot* itself or a slot sharing its session identity (the owner scan
    the decide uses), and only while its future under the id is pending and
    still carries that mid. ``None`` means the card's request is gone.
    """
    want_session = effective_session_key(slot)
    for cand in (slot, *state._slots.values()):
        if cand is not slot and effective_session_key(cand) != want_session:
            continue
        fut = cand._approval_futures.get(request_id)
        if fut is not None and not fut.done() and cand.approval_instance(request_id) == request_mid:
            return cand
    return None


def _grant_deadline(ttl: int | None) -> GrantDeadline | None:
    """Return a timed grant's deadline from now, ``None`` for a chat-long grant."""
    if ttl is None:
        return None
    return grant_deadline(ttl, wall=time.time(), mono=time.monotonic())


def _deny_trust_pattern(name: str, request_id: str, action: str, code: str) -> web.Response:
    """Refuse and audit a command-scoped trust grant without resolving it."""
    try:
        sel().log_api_access(
            caller=f"dashboard:{name}",
            operation=f"tool_approval:{action}",
            outcome="trust_pattern_denied",
            resources=request_id,
            error=code,
        )
    except Exception:
        logger.warning("SEL audit failed for refused trust grant %s", request_id, exc_info=True)
    errors = {
        "pattern_required": "pattern required for command-scoped trust",
        "pattern_underivable": "the pending tool has no grantable command scope",
        "approval_superseded": "pattern does not match the pending command",
        "approval_not_slot_owned": "command-scoped trust requires a live slot approval",
        "ttl_unsupported": "only a command or command-family grant can be timed",
        "ttl_invalid": "ttl_seconds must be a whole number of seconds from 1 to 86400",
        "reads_not_offered": "a call the safety check flagged is answered on its own",
    }
    return web.json_response({"error": errors[code], "code": code}, status=400)


def _deny_override_answer_refusal(
    request: web.Request,
    owner: Any,
    request_id: Any,
    fut: Any,
    action: Any,
    *,
    from_app: bool,
    strict_native: bool,
) -> web.Response | None:
    """Refuse an answer a deny-rule override card may not take, else ``None``.

    An override card is answered by :data:`DENY_OVERRIDE_ACTIONS` or a rejection,
    and its allow decisions come only from the owner's own dashboard, a teammate's
    included (``session_approvals.owners_press``). The two decisions answer no other
    card.

    An allow decision must also name the card instance it was clicked on
    (``origin: "native"`` with the row's ``request_mid``, checked against the
    slot's live instance before this runs): request ids recur when a session's
    connection is replaced, and a stale card must not approve the command a
    newer card under the same id shows.
    """
    from kiro_crew.dashboard.session_approvals import owners_press

    live = isinstance(request_id, str) and bool(request_id) and fut is not None and not fut.done()
    override_card = live and _is_deny_override_card(owner, request_id)
    wants_override = isinstance(action, str) and action in DENY_OVERRIDE_ACTIONS
    if not (override_card or wants_override):
        return None
    code = ""
    if wants_override and not override_card:
        code = "deny_override_not_offered"
    elif override_card and not wants_override and action not in ("rejected", "rejected_once"):
        code = "deny_override_card_answer"
    elif wants_override and (from_app or not owners_press(request, teammates=True)):
        code = "deny_override_owner_only"
    elif wants_override and not strict_native:
        code = "deny_override_instance_required"
    if not code:
        return None
    try:
        sel().log_api_access(
            caller=f"dashboard:{owner.key}",
            operation=f"tool_approval:{action}",
            outcome="denied",
            resources=str(request_id or ""),
            error=code,
        )
    except Exception:
        logger.warning("SEL audit failed for refused deny override %s", request_id, exc_info=True)
    errors = {
        "deny_override_not_offered": "this approval does not offer a deny-rule override",
        "deny_override_card_answer": (
            "a security-rule override card is answered with allow once, "
            "allow for this session, or reject"
        ),
        "deny_override_owner_only": "only the dashboard owner can override a security rule",
        "deny_override_instance_required": (
            "a security-rule override must name the card it answers (origin and request_mid)"
        ),
    }
    return web.json_response(
        {"error": errors[code], "code": code},
        status=403 if code == "deny_override_owner_only" else 400,
    )


def _elicitation_not_an_approval() -> web.Response:
    """Not a tool approval: the question is the MCP server's and only the
    dashboard owner answers it, through the elicitation route."""
    return web.json_response(
        {
            "error": "this request is an MCP elicitation; answer it through "
            "/api/chat/slots/{slot}/elicitation",
            "code": "elicitation_not_an_approval",
        },
        status=409,
    )


# What a strict native decide may carry. Trust verbs are included so a pending
# card's standing grant is bound to the exact request (``request_mid``) the card
# showed; ``yolo`` widens the whole session rather than one request and stays
# off the strict path.
_STRICT_NATIVE_ACTIONS = frozenset(
    {"approved", "rejected", "rejected_once", "trust", "trust_reads", "trust_command", "trust_base"}
    | {_ALWAYS_ALLOW_TOOL}
)


def _state_approval_pending(state: DashboardState, request_id: Any) -> bool:
    """Whether *request_id* names a background approval that is still open."""
    state_fut = state._approval_futures.get(request_id) if request_id else None
    return state_fut is not None and not state_fut.done()


async def api_chat_slot_approve(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/approve — resolve a pending tool approval.

    The owner (a Shared Crew teammate passes the owner gate,
    ``shared_crew.teammate_access``), or an app with the session approval grant.
    """
    state: DashboardState = request.app["state"]
    denied = await deny_session_approval_caller(request, "chat_slot_approve")
    if denied is not None:
        return denied
    request_app = str(request.get("app") or "")
    # A Crew Mode conductor's approval card decides a WORKER's request through this
    # same route (``crew_workers.api_crew_worker_approve``): that route gates the
    # owner, refuses app tokens and other roots' workers, reads and narrows the
    # body, and hands over ``(worker slot key, body)``. Nothing else sets it.
    delegated = request.get("kirocrew_crew_worker_approve")
    name = delegated[0] if delegated else request.match_info["slot"]

    def audit_caller() -> str:
        if request_app:
            return f"app:{request_app}"
        # A teammate's card answer names them, so the record says who decided it.
        if _shared_crew_teammate(request):
            return ":".join((f"dashboard:{name}", str(request.get("user") or "teammate")))
        return f"dashboard:{name}"

    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    from kiro_crew.dashboard.deny_override import wake_foreign_writes

    # The chat's foreign-write count when the press arrived (the Crew card's own route
    # reads it first): a Trust press clears the job-wake mark only if none came since.
    wake_since = request.get("kirocrew_crew_worker_wake_writes")
    if not isinstance(wake_since, int):
        wake_since = wake_foreign_writes(slot)
    body: dict[str, Any] | None
    body_err: web.Response | None
    if delegated:
        body, body_err = dict(delegated[1]), None
    else:
        body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    action = body.get("action", "rejected")
    original_action = action
    request_id = body.get("request_id", "")
    # A relayed pane answers one call at a time: a standing grant would outlive
    # its capability (instance_pane_marker.refuses_standing_approval).
    from kiro_crew.dashboard.instance_pane_marker import (
        STANDING_APPROVAL_REFUSED,
        refuses_standing_approval,
    )

    if refuses_standing_approval(request, original_action):
        return web.json_response(
            {
                "error": "a relayed pane can only approve or reject this one call",
                "code": STANDING_APPROVAL_REFUSED,
            },
            status=403,
        )
    # ``response_id`` names this one click, so a retry of it replays the same
    # outcome and a different collaborator's late click gets the winner back.
    # Imported here: owner functions run on the handlers module's globals.
    from kiro_crew.shared_crew import decisions as shared_decisions

    response_id, response_id_ok = shared_decisions.read_response_id(body)
    if not response_id_ok:
        return web.json_response(
            {"error": "invalid response_id", "code": "invalid_response_id"}, status=400
        )
    if request_app and original_action == "yolo":
        return _deny_app_yolo(request_app, "tool_approval:yolo")
    # A FRESH grant read: the body upload above can take long enough for the
    # flag to have been removed from the manifest since the checkpoint read it.
    denied = await deny_app_session_control(
        request, request_app, slot, name, "chat_slot_approve", fresh=True
    )
    if denied is not None:
        return denied
    if isinstance(request_id, str) and request_id in _pending_elicitation_ids(slot):
        return _elicitation_not_an_approval()
    if action == "approved_trust_reads":
        # What this route makes of a Reads press once that was checked: no caller sends it.
        return web.json_response(
            {"error": "invalid approval target", "code": "invalid_approval_target"}, status=400
        )
    strict_native = "origin" in body
    # The one owner a strict native decide resolves on (``_strict_native_owner``).
    strict_owner: _ChatSlot | None = None
    if (
        not strict_native
        and not request_app
        and (_shared_crew_teammate(request) or not bare_approval_decide_allowed(request))
    ):
        # A decide by request id alone, from a caller that is not the dashboard
        # owner's browser session: refuse it rather than resolve whichever
        # request now holds the id. A teammate always names the card it was
        # clicked on, so the strict check below confines them to a live card in
        # this slot's session.
        return _approval_target_required()
    if strict_native:
        request_mid = body.get("request_mid")
        if (
            body["origin"] != "native"
            or not isinstance(request_id, str)
            or not request_id
            or not isinstance(request_mid, str)
            or not request_mid
            # A non-string action (a list, an object) is unhashable: test the
            # type first so it is refused as a bad target, not raised as a 500.
            or not isinstance(action, str)
            # A security-rule override's two decisions are instance-bound by
            # design (``_deny_override_answer_refusal`` requires it).
            or (action not in _STRICT_NATIVE_ACTIONS and action not in DENY_OVERRIDE_ACTIONS)
        ):
            return web.json_response(
                {"error": "invalid approval target", "code": "invalid_approval_target"}, status=400
            )
        # This caller displayed a native request from this slot or one sharing
        # its session identity. A stale card must not select a same-id
        # coordinator approval or an unrelated slot's future.
        strict_owner = _strict_native_owner(state, slot, request_id, request_mid)
        if strict_owner is None:
            settled = shared_decisions.settled_reply(
                state,
                slot.key,
                request_id,
                response_id,
                shared_decisions.request_principal(request),
            )
            if settled is not None:
                return shared_decisions.respond(settled)
            return web.json_response(
                {"error": "no pending approval", "code": "approval_not_pending"}, status=404
            )
    # ``reason``: what the person typed with a rejection, for the model to read.
    # Taken only with a one-shot rejection of this slot's own card (the native
    # route above), and refused, before any side effect, when it is not text or
    # is too long, rather than cut. The runner passes it on only to a backend
    # whose request takes one (``AcpEvent.takes_rejection_reason``).
    rejection_reason = ""
    if "reason" in body:
        from kiro_crew.rejection_reason import rejection_reason_text

        cleaned = rejection_reason_text(body["reason"])
        if not strict_native or action not in ("rejected", "rejected_once") or cleaned is None:
            return web.json_response(
                {"error": "invalid rejection reason", "code": "invalid_rejection_reason"},
                status=400,
            )
        rejection_reason = cleaned
    # A timed grant names its lifetime in ``ttl_seconds``. Only the two
    # command-scoped tiers carry one, and an unreadable lifetime refuses the
    # whole decision BEFORE any side effect: it never falls back to a grant
    # that lasts for the chat, and never to an approval with no grant.
    grant_ttl: int | None = None
    if "ttl_seconds" in body:
        if original_action not in ("trust_command", "trust_base"):
            return _deny_trust_pattern(name, request_id, original_action, "ttl_unsupported")
        grant_ttl = parse_grant_ttl(body["ttl_seconds"])
        if grant_ttl is None:
            return _deny_trust_pattern(name, request_id, original_action, "ttl_invalid")
    # Locate the slot that OWNS the pending approval future. It is usually the
    # addressed slot, but under session-sharing or a rehydrated/replaced slot the
    # future can live on a different slot object under a different key. All
    # slot-scoped side-effects (trust flags, trusted patterns, approval policy)
    # and the resolved outcome MUST land on the OWNER slot — the one whose
    # session loop consumes the future and gates subsequent tools — or the trust
    # opt-in silently fails on the running session while the UI reports success.
    if request_id and isinstance(request_id, (list, dict)):
        # A non-empty one is unhashable and would raise in the lookups below; an
        # empty one stays the implicit single-pending pick it has always been.
        return web.json_response(
            {"error": "invalid approval target", "code": "invalid_approval_target"}, status=400
        )
    owner = slot
    if strict_owner is not None:
        # The strict check above already chose the owner by the card's mid:
        # the generic scan below picks by id alone and could land elsewhere.
        owner = strict_owner
        fut = owner._approval_futures.get(request_id)
    elif request_id:
        fut = slot._approval_futures.get(request_id)
        if not fut or fut.done():
            # The future can live on a DIFFERENT slot object only under
            # session-sharing / rehydration — i.e. a slot that resolves to the
            # SAME session identity as the addressed one. ACP request_ids are
            # connection-scoped and can collide across unrelated sessions, so a
            # bare id-match scan could approve (and, for trust, auto-approve) an
            # unrelated slot's pending tool. Guard the scan on session identity:
            # only a candidate whose effective session key equals the addressed
            # slot's is a legitimate owner.
            want_session = effective_session_key(slot)
            for s in state._slots.values():
                cand = s._approval_futures.get(request_id)
                if not cand or cand.done():
                    continue
                cand_session = effective_session_key(s)
                if cand_session != want_session:
                    continue
                owner, fut = s, cand
                break
    else:
        # The implicit pick never lands on an elicitation: a bare approve with
        # no id is a decision about the agent's tool, and the only open
        # question being the MCP server's does not make it that.
        elicitations = _pending_elicitation_ids(slot)
        pending = [
            (k, f)
            for k, f in slot._approval_futures.items()
            if not f.done() and k not in elicitations
        ]
        if len(pending) == 1:
            request_id, fut = pending[0]
        else:
            fut = None
    if fut is not None and not fut.done() and request_id in _pending_elicitation_ids(owner):
        # Checked on the RESOLVED (owner, request_id), not only the addressed
        # slot: under session-sharing the future the scan found lives on
        # another slot, and the early guard above never read that slot's rows.
        return _elicitation_not_an_approval()
    if request_app and owner is not slot:
        denied = await deny_app_session_control(
            request, request_app, owner, owner.key, "chat_slot_approve"
        )
        if denied is not None:
            return denied
    if strict_native and (not fut or fut.done()):
        # The card's request settled while this decide was being read (the
        # ttl and pattern checks above can await).
        return web.json_response(
            {"error": "no pending approval", "code": "approval_not_pending"}, status=404
        )
    if request_app and (not fut or fut.done()):
        # No slot-level future means the id names (at most) a STATE-level
        # approval. Those are raised only by background sources -- cron,
        # autonudge, subagent, taskrunner -- and merely parked in the user's
        # tab, so the grant, which reaches the user's own session only, never
        # resolves one. The user's own tool prompts live on the slot future
        # handled above. Same 404 as any other out-of-scope target.
        return slot_not_found()
    # A state-level approval carries only a boolean decision and has no owning
    # slot, canonical command card, or scoped-pattern store.  Do not let a
    # durable-trust action fall through to ``resolve_state_approval`` as ``True``:
    # that would approve the tool after skipping every scope check.  Truly
    # missing IDs retain the 404 from the common fallback below; this explicit
    # denial covers a live state owner.
    if original_action in ("trust", "trust_command", "trust_base") and (not fut or fut.done()):
        state_fut = state._approval_futures.get(request_id) if request_id else None
        if state_fut and not state_fut.done():
            return _deny_trust_pattern(name, request_id, original_action, "approval_not_slot_owned")
    # A deny-rule override card (``kiro_crew.dashboard.deny_override``) takes only
    # its own two allow decisions, from the owner's dashboard alone, or a
    # rejection; and those two decisions answer no other card. Checked before any
    # side effect, so a refused answer changes nothing.
    _override_refusal = _deny_override_answer_refusal(
        request,
        owner,
        request_id,
        fut,
        original_action,
        from_app=bool(request_app),
        strict_native=strict_native,
    )
    if _override_refusal is not None:
        return _override_refusal
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting

    def _refused_now() -> web.Response | None:
        # A card's Trust / Trust-reads press sets a session mode, so the policy that
        # governs ``api_chat_mode`` governs it too.
        if original_action in ("trust", "trust_reads") and not session_mode_permitted(
            original_action
        ):
            return _deny_approval_mode(
                caller=audit_caller(),
                operation=f"tool_approval:{original_action}",
                mode=original_action,
                resource=request_id,
            )
        # The caller gate ran before the body read and the waits above: a teammate whose
        # access ended meanwhile settles nothing (asked again before the answer below).
        return None if teammate_still_acting(request) else teammate_access_ended()

    # Before any side effect.
    refused_now = _refused_now()
    if refused_now is not None:
        return refused_now
    # Trust: auto-approve remaining tools for this slot. The approval policy MUST
    # be keyed by the OWNER's EFFECTIVE session key — a linked cron/workflow or
    # channel-surfaced slot runs under ``linked_session_key``, not
    # ``dashboard:{key}``, so writing the raw slot key would leave the running
    # session on its old policy and the trust decision would silently not take.
    # ``effective_session_key`` is the one derivation shared with ``api_chat_mode``'s
    # grants AND revokes, so an off-switch always addresses the key a grant wrote.
    #
    # A card's Trust or Reads is a mode pick, as a picker pick is (``api_chat_mode``):
    # it starts a pick before its first write, so an All chats press in flight
    # yields to it, and only the owner's press makes it the chat's own pick
    # (``mode_scope.begin_pick``); a later All chats press still reaches it. In the first
    # moments of a start it then waits, as that one does (``mode_scope.until_kept_is_read``).
    card_owner_set = (
        not request_app
        and request.get("internal_auth") is not True
        and not _teammate_outside_session(request, owner)
    )
    # A pending-card trust decision may widen the slot only when this exact
    # live card carries the server's durable-grant proof.  This check MUST
    # precede every side effect: a forged/expired/state-owned request id
    # must not leave _trust or the session policy enabled before the common
    # resolver eventually returns 400/404.  Explicit session-mode changes
    # use api_chat_mode and remain independent of this card-bound proof.
    grantable = (
        _get_pattern_from_pending(owner, request_id, "trust_grantable") if action == "trust" else ""
    )
    if action == "trust_reads" and _get_pattern_from_pending(owner, request_id, "safety_flagged"):
        # Its card offers no Reads, which would take the chat off the check that flagged it.
        return _deny_trust_pattern(name, request_id, action, "reads_not_offered")
    # A standing grant for a command is not saved from a card whose script has
    # changed since it was read: the yes goes on alone, and the card asks again.
    script_moved = False
    if (
        action in ("trust_command", "trust_base")
        and fut
        and not fut.done()
        and _get_pattern_from_pending(owner, request_id, "runs_script")
    ):
        from kiro_crew.approval_reading.gateway import watched

        watch = watched(_get_pattern_from_pending(owner, request_id, "reading_id"))
        script_moved = watch is None or bool(await watch.changed())
        # A teammate's access can end during that read.
        refused_now = _refused_now()
        if refused_now is not None:
            return refused_now
    #: The pick of this press, undone below if the press does not settle the card.
    card_pick: Callable[[], None] | None = None
    if fut and not fut.done() and (action == "trust_reads" or grantable == "1"):
        from kiro_crew.dashboard import mode_scope, tab_waits

        pick = card_pick = mode_scope.begin_pick(state, owner, own=card_owner_set)
        known = await mode_scope.until_kept_is_read(state)
        refused_now = _refused_now()
        if refused_now is None and not pick.is_newest():
            refused_now = mode_scope.superseded_response()
        if refused_now is None and not known:
            refused_now = tab_waits.sessions_loading()
        if refused_now is not None:
            pick()
            return refused_now
        if fut.done():
            pick()
            card_pick = None
    if action == "trust":
        if not fut or fut.done():
            # No state-level fallback for a trust grant.  The early state-owner
            # guard above returns 400; a genuinely missing/expired id keeps the
            # endpoint's existing 404 below without mutating anything.
            action = "trust"
        elif grantable != "1":
            return _deny_trust_pattern(name, request_id, original_action, "pattern_underivable")
        else:
            from kiro_crew.dashboard import chat_trust_restart, mode_scope

            # The card's Trust takes effect here: its own-pick mark is final.
            card_pick = None
            # An older mode the chat kept over a restart does not come back over the press.
            chat_trust_restart.note_mode_pick(state, owner, "trust")
            if card_owner_set:
                mode_scope.note_own_pick(state, owner, True)
            owner._trust = True
            owner._trust_owner_set = card_owner_set
            if card_owner_set and not delegated:
                mode_scope.keep_own_mode(state, owner, "trust")
            # A person chose this slot's mode: its creator's changes stop reaching it.
            owner._posture_inherited = False
            # A conductor card's "Trust this worker" is marked: it is not kept across a
            # restart as a mode the owner picked in the slot's own pane is.
            owner._trust_card_scoped = bool(delegated)
            # The owner's Trust in the chat's own pane, or on the Crew card of its
            # clean, verified creator: its job wakes follow it again.
            from kiro_crew.dashboard.background_tasks import creator_vouches
            from kiro_crew.dashboard.deny_override import clear_wake_foreign, slot_is_owners

            card_root = str(request.get("kirocrew_crew_worker_root") or "")
            if (
                card_owner_set
                and not _shared_crew_teammate(request)
                and owner is slot
                and slot_is_owners(owner)
                and (not delegated or creator_vouches(state, owner, card_root))
            ):
                clear_wake_foreign(owner, since=wake_since)
            state.sessions.set_approval_policy(
                effective_session_key(owner), "auto" if trust_reaches_subagents(owner) else ""
            )
            action = "approved"
    # Trust-reads: auto-approve read-only bash commands for this slot
    # Defer setting _trust_reads until after the approval future is consumed
    # to prevent the frontend from seeing trust_reads=true while still pending.
    elif action == "trust_reads":
        action = "approved_trust_reads"
    # Trust-command: bind the grant to the SERVER-DERIVED pending command.  The
    # client pattern is only proof that the card the user clicked describes the
    # same command; it never supplies authority.
    elif action == "trust_command":
        if fut and not fut.done():
            pattern = body.get("pattern", "")
            expected = _get_pattern_from_pending(owner, request_id, "full_command")
            trust_key = _get_pattern_from_pending(owner, request_id, "trust_command_key")
            grantable = _get_pattern_from_pending(owner, request_id, "trust_command_grantable")
            if not isinstance(pattern, str) or not pattern:
                return _deny_trust_pattern(name, request_id, original_action, "pattern_required")
            if grantable != "1" or not expected or not trust_key:
                return _deny_trust_pattern(name, request_id, original_action, "pattern_underivable")
            if pattern != expected:
                return _deny_trust_pattern(name, request_id, original_action, "approval_superseded")
            from kiro_crew.browser_host_trust import grant_pattern, is_host_key

            if grant_ttl is not None and is_host_key(trust_key):  # a site grant has no lifetime
                return _deny_trust_pattern(name, request_id, original_action, "ttl_unsupported")
            # ``_trusted_patterns`` is the existing fnmatch store.  Escape every
            # metacharacter so an exact grant for ``rm *.tmp`` cannot authorize
            # ``rm secret.tmp``; a browser host ``act`` key alone also covers reads
            # on its host (``browser_host_trust.grant_pattern``).
            if not script_moved:
                record_trust_grant(
                    owner._trusted_patterns,
                    owner._trusted_pattern_deadlines,
                    (grant_pattern(trust_key),),
                    _grant_deadline(grant_ttl),
                )
        action = "approved"
    # Trust-base: derive bases from the same canonical pending command, never
    # from the client pattern or model-authored title.
    elif action == "trust_base":
        if fut and not fut.done():
            pattern = body.get("pattern", "")
            base = _get_pattern_from_pending(owner, request_id, "base_command")
            grantable = _get_pattern_from_pending(owner, request_id, "trust_base_grantable")
            if not isinstance(pattern, str) or not pattern:
                return _deny_trust_pattern(name, request_id, original_action, "pattern_required")
            if grantable != "1" or not base:
                return _deny_trust_pattern(name, request_id, original_action, "pattern_underivable")
            if pattern != base_consent_pattern(base):
                return _deny_trust_pattern(name, request_id, original_action, "approval_superseded")
            if not script_moved:
                record_trust_grant(
                    owner._trusted_patterns,
                    owner._trusted_pattern_deadlines,
                    base_trust_patterns(base),
                    _grant_deadline(grant_ttl),
                )
        action = "approved"
    # YOLO on a card whose request is pending nowhere (settled, expired, or never
    # this id): the reply below is unchanged, but a stale card must not switch on
    # global auto-approval.
    elif (
        action == "yolo"
        and (not fut or fut.done())
        and not _state_approval_pending(state, request_id)
    ):
        if not yolo_policy_permits():
            # A policy that denies yolo still answers, and audits, the denial: the
            # same two entries main writes (the override's own refusal, then this
            # route's), without the activation attempt itself.
            await asyncio.to_thread(safety_override()._log_policy_refusal, "dashboard", scope="")
            return _deny_approval_mode(
                caller=audit_caller(),
                operation="tool_approval:yolo",
                mode="yolo",
                resource=request_id,
            )
        action = "approved"
    # Always allow this tool: the verified ``@server/tool`` the pending card
    # carries, written before this call is approved (``always_allow_tool``).
    elif action == "always_allow_tool":
        # Imported here: this body runs on the chat handlers facade's globals.
        from kiro_crew.dashboard import always_allow_tool as _always_allow

        refused = await _always_allow.grant_from_card(
            request,
            fut=fut,
            card=lambda field: _get_pattern_from_pending(owner, request_id, field),
            body=body,
            from_app=bool(request_app),
            delegated=bool(delegated),
            strict_native=strict_native,
        )
        if refused is not None:
            return refused
        action = "approved"
    # YOLO: auto-approve all tools globally (all slots)
    elif action == "yolo":
        from kiro_crew.dashboard import chat_yolo, mode_scope

        # On the loop, as every scope read is: a lapsed timed grant's expiry
        # callback stops background jobs through this loop.
        yolo_scope = chat_yolo.scope()
        if chat_yolo.pick_refused_off(yolo_scope):
            # A card drawn before YOLO was turned off: only Settings turns it on.
            return await mode_scope.refuse_yolo_off(
                audit_caller(), "tool_approval:yolo", str(request_id or "")
            )
        if yolo_scope == chat_yolo.SCOPE_OFF:
            # A policy deny, or a verdict still resolving, also reads as Off: the
            # policy's refusal, never an arm that could commit once it permits again.
            return await asyncio.to_thread(
                _deny_approval_mode,
                caller=audit_caller(),
                operation="tool_approval:yolo",
                mode="yolo",
                resource=str(request_id or ""),
            )
        result = await asyncio.to_thread(safety_override().activate, "dashboard")
        if not result.active:
            # Same two-reason split as ``api_chat_mode``: an ``approval_modes``
            # deny of ``yolo`` is a permanent policy answer the client can render
            # (403 + the code the picker already understands), while anything else
            # is a transient activation failure worth retrying (503).
            if not yolo_policy_permits():
                return _deny_approval_mode(
                    caller=audit_caller(),
                    operation="tool_approval:yolo",
                    mode="yolo",
                    resource=request_id,
                )
            return web.json_response(
                {"ok": False, "error": "safety override activation refused"},
                status=503,
            )
        for s in state._slots.values():
            # Same effective-session-key rule as the single-slot trust above: a
            # linked cron/workflow or channel-surfaced slot runs under its
            # linked_session_key.
            state.sessions.set_approval_policy(effective_session_key(s), "auto")
        # Reconcile against a policy deny that landed while this was writing.
        #
        # This write is the grant's inherited half -- ``admission.parent_trusted``
        # reads the slot's approval policy directly rather than any flag in
        # ``safety_override`` -- and it happens OUTSIDE the lock the revocation takes.
        # So a denying ceiling installed after the arm returned can revoke the grant
        # and run its ``_on_expired`` cleanup, and this loop then puts the inherited
        # trust straight back with nothing left to clear it: a subagent spawned under
        # it is auto-approved, and is not un-spawned by the next event either.
        #
        # The two halves are complete together: a write that lands BEFORE the
        # cleanup is cleared by the cleanup, and one that lands after -- or
        # interleaved with it -- is cleared here. Standing trust is preserved on the
        # same rule ``_on_override_expired`` uses, since a Trust press is a separate,
        # longer-lived decision that no yolo deny expires.
        if not yolo_policy_permits():
            for s in state._slots.values():
                # Held grants: the trust mask is on while a ceiling installs.
                if not (s._trust_held or s._trust_reads_held):
                    state.sessions.set_approval_policy(effective_session_key(s), "")
            state.push_slots_update()
        action = "approved"
    if not teammate_still_acting(request):
        # A YOLO or grant branch above awaited: the answer is not given for them.
        if card_pick is not None:
            card_pick()
        return teammate_access_ended()
    resolved = (
        action
        if action in ("approved", "approved_trust_reads", "rejected_once")
        or (isinstance(action, str) and action in DENY_OVERRIDE_ACTIONS)
        else "rejected"
    )
    approved = resolved in ("approved", "approved_trust_reads") or resolved in DENY_OVERRIDE_ACTIONS
    if not fut or fut.done():
        # Distinguish ambiguous (multiple pending) from truly empty
        if not request_id and slot._approval_futures:
            pending_ids = [k for k, f in slot._approval_futures.items() if not f.done()]
            if len(pending_ids) > 1:
                return web.json_response(
                    {
                        "error": "multiple approvals pending, specify request_id",
                        "pending": pending_ids,
                    },
                    status=400,
                )
        # No slot owns this future — fall back to the STATE-LEVEL-ONLY resolver so
        # a background approval (cron/subagent/gateway) is still dismissed instead
        # of 404-ing. MUST be resolve_state_approval, NOT resolve_approval: the
        # latter re-scans every slot's futures by bare id-match, which would let a
        # request-id collision resolve an unrelated slot's pending tool — exactly
        # the cross-slot approval the session-identity owner scan above prevents.
        # State-level futures have no per-slot trust semantics, so the bool
        # coercion loses nothing.
        if not strict_native and request_id:
            state_reply = shared_decisions.resolve_state_approval(
                state, request, request_id, approved, resolved, response_id
            )
            if state_reply is not None:
                return shared_decisions.respond(state_reply)
        settled = shared_decisions.settled_reply(
            state,
            slot.key,
            request_id,
            response_id,
            shared_decisions.request_principal(request),
        )
        if settled is not None:
            return shared_decisions.respond(settled)
        return web.json_response({"error": "no pending approval"}, status=404)
    # Read while still pending: names the row the frame below settles.
    resolved_mid = (owner.approval_instance(request_id) or "") if request_id else ""
    if request_id:
        if (request_app or _shared_crew_teammate(request)) and (
            request_id in owner._deferred_approvals
        ):
            # The agent went on from this card, so the words would reach it on a turn
            # that has the owner's approval settings. Only the owner's may.
            rejection_reason = ""
        if rejection_reason:
            # Kept before the future settles (nothing awaits in between), so the
            # runner the settlement wakes finds it; dropped again if this click
            # did not settle the request.
            owner.set_rejection_reason(request_id, fut, rejection_reason)
        from kiro_crew.dashboard import session_approvals

        if original_action == "approved" and session_approvals.says_session(request, body):
            session_approvals.note_session_yes(fut)
        resolution = shared_decisions.resolve_slot_approval(
            state, request, owner, request_id, fut, resolved, response_id
        )
        if rejection_reason and not resolution.applied:
            owner.take_rejection_reason(request_id, fut)
        if not resolution.applied:
            if card_pick is not None:
                card_pick()
            lost = shared_decisions.lost_race_reply(resolution, response_id)
            if lost is not None:
                return shared_decisions.respond(lost)
            return web.json_response(
                {"error": "no pending approval", "code": "approval_not_pending"}, status=404
            )
    else:
        fut.set_result(resolved)
        resolution = None
    if card_pick is not None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        # The card's Reads settled the card: an older mode the chat kept over a restart does
        # not come back over it, and its own-pick mark is final.
        chat_trust_restart.note_mode_pick(state, owner, "trust_reads")
        if card_owner_set:
            mode_scope.note_own_pick(state, owner, True)
            if not delegated:
                # The turn turns Reads on once it takes the answer.
                mode_scope.keep_own_mode(state, owner, "trust_reads")
    # Persist resolved state into the permission message so it survives tab
    # switches — on the owner slot, whose messages hold the permission card.
    # Flagging the slot dirty is required for it to survive a RESTART too: the
    # periodic flush skips non-dirty slots.
    if request_id:
        if _mark_permission_resolved(
            (
                [message for message in owner.messages if row_mid(message) == request_mid]
                if strict_native
                else owner.messages
            ),
            request_id,
            (
                original_action
                if original_action in ("trust", "trust_reads", "yolo")
                else "approved" if resolved in DENY_OVERRIDE_ACTIONS else resolved
            ),
        ):
            owner._dirty = True
    # Broadcast first to ensure frontend is unblocked
    if request_id:
        state.broadcast_ws(
            "approval_resolved",
            {
                "id": request_id,
                "approved": approved,
                # Keys the frame for the slot-scoped WS gate (see
                # ws_event_scope._SLOT_SCOPED_EVENTS).
                "slot": owner.key,
                **native_resolution_target(resolved_mid),
            },
        )
    if resolution is not None and resolution.decision is not None:
        shared_decisions.broadcast_decision(state, resolution.decision)
    state.push_slots_update()
    if original_action == "trust":
        from kiro_crew.dashboard import mode_scope

        # On disk before the press is answered, as a picker pick is.
        await mode_scope.record_or_notify(state)
    if original_action in ("trust", "yolo"):
        # A Kiro Workflows step that asked under this chat's previous mode is
        # judged again. The press answered one request and approves no other
        # held call, the chat's own or a step's.
        from kiro_crew.dashboard.kas_workflow_triggers import recheck_step_approvals

        await recheck_step_approvals()
    # SEL audit (best-effort — must not block the UI-unblocking path above)
    try:
        sel().log_api_access(
            caller=audit_caller(),
            operation=f"tool_approval:{original_action}",
            outcome=resolved,
            resources=request_id,
        )
    except Exception:
        logger.warning("SEL audit failed for approval %s", request_id, exc_info=True)
    if resolution is not None and resolution.decision is not None:
        return web.json_response({"ok": True, "decision": resolution.decision.to_public_dict()})
    return web.json_response({"ok": True})
