"""Approval decisions: the approval-mode change (``POST /api/chat/mode`` and its core
``apply_approval_mode``), the approve route, and the caller gates both run first.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.always_allow_tool import ACTION as _ALWAYS_ALLOW_TOOL
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ACTIONS, is_deny_override_card

if TYPE_CHECKING:
    import time

    from kiro_crew.dashboard.chat_handlers import (
        _SLOT_SCOPED_TRUST_MODES,
        KNOWN_APPROVAL_MODES,
        DashboardState,
        GrantDeadline,
        _ChatSlot,
        _deny_app_yolo,
        _mark_permission_resolved,
        base_consent_pattern,
        base_trust_patterns,
        cron_creator_admission,
        cron_mode_refusal,
        cron_slot_creator,
        deny_app_session_control,
        deny_non_dashboard_caller,
        effective_session_key,
        end_approve_for_me,
        grant_deadline,
        logger,
        native_resolution_target,
        parse_grant_ttl,
        read_bounded_json,
        record_trust_grant,
        row_mid,
        safety_override,
        sel,
        session_approval_refusal,
        session_grant,
        session_mode_permitted,
        slot_not_found,
        trust_reaches_subagents,
        yolo_policy_permits,
    )


async def _internal_session_approval_refusal(
    request: web.Request, operation: str
) -> "web.Response | None":
    """Deny bare internal-auth callers on the session-approval routes.

    ``X-Internal-Secret`` proves only that the caller runs on this loopback — not
    who it is.  Any process holding ``.local_secret`` can otherwise reach these
    routes and set approval mode for every session.

    The one admitted internal path is a cron script presenting its attested
    ``cron:<id>`` key on ``chat_mode``.  That caller's own ``cron_creator_admission``
    and ``cron_mode_refusal`` fences apply after this guard, so the cron still only
    touches sessions it created and only with the two modes its gate allows.

    Every other internal-auth caller — bare secret with no key, any key on
    ``chat_slot_approve`` or the ``/api/approvals/{id}/{action}`` route, even a
    verified ``dashboard:`` or ``subagent:`` key — is refused here like a non-owner.
    Self-approval (setting trust on one's own slot) is the same harm as setting it on
    any other slot, so it is not an exception.
    """
    from kiro_crew.dashboard.handlers._shared import (
        _owner_denial_response,
        member_request_scope,
    )

    scope = await member_request_scope(request)
    session = scope.session or ""
    if scope.verified and session.startswith("cron:") and operation == "chat_mode":
        return None
    try:
        sel().log_api_access(
            caller=session or "internal",
            operation=operation,
            outcome="denied",
            source="internal_auth",
            error="internal-auth caller is not admitted on session approval",
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("SEL audit failed for internal-auth session approval denial", exc_info=True)
    return _owner_denial_response(request, "forbidden")


async def deny_session_approval_caller(request: web.Request, operation: str) -> web.Response | None:
    """Allow the dashboard owner or an app with the live session approval grant.

    Internal-auth callers are handled by :func:`_internal_session_approval_refusal`:
    only a cron script with its attested key is admitted on ``chat_mode``; every
    other internal caller is refused like a non-owner.

    The grant verdict is this request's one read (:func:`session_grant`), shared
    with the per-slot checkpoint that already ran for a per-slot route.
    """
    if request.get("internal_auth") is True:
        return await _internal_session_approval_refusal(request, operation)
    request_app = str(request.get("app") or "")
    if not request_app:
        return deny_non_dashboard_caller(request, operation)

    if await session_grant(request, request_app):
        try:
            sel().log_api_access(
                caller=request_app,
                operation=operation,
                outcome="allowed",
                source="app_isolation",
                resources="permissions.sessionApproval",
            )
        except Exception:  # pragma: no cover - audit is best-effort
            logger.debug("SEL audit failed for %s grant", operation, exc_info=True)
        return None
    try:
        sel().log_api_access(
            caller=request_app,
            operation=operation,
            outcome="denied",
            source="app_isolation",
            error="session approval permission not granted",
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("SEL audit failed for %s denial", operation, exc_info=True)
    return await session_approval_refusal(request_app)


def _shared_crew_teammate(request: web.Request) -> bool:
    """Whether *request* is a Shared Crew teammate's session, not the machine owner's.

    A teammate passes the owner gate here as everywhere
    (``shared_crew.teammate_access``); this only keeps the decide-by-id form the
    owner's browser alone uses, since a teammate's card always names its request.
    """
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

    return is_shared_crew_teammate(request)


def _teammate_outside_session(request: web.Request, slot: Any) -> bool:
    """Whether *request* is a teammate's on a slot that is not a session (no slot, or a Bot's).

    In a session a teammate's pick is the owner's own, Trust's owner marker included
    (the decision record "a Shared Crew teammate gets the owner's permission settings and turn rights in a session");
    in a Bot's chat it stays a teammate's, as before.
    """
    if not _shared_crew_teammate(request):
        return False
    from kiro_crew.dashboard.deny_override import is_teammate_session

    return not is_teammate_session(slot)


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


def _pending_elicitation_ids(slot: Any) -> set[str]:
    """Request ids of this slot's elicitation rows that a person has not answered.

    An MCP server's elicitation shares the slot's approval registry with tool
    permissions so a Stop, Continue and the Board see one open question, but it
    is not a tool approval: only the dashboard owner answers it, through the
    elicitation route. The approve route and the trust/yolo sweep read this set to
    leave those futures alone -- an ``approved`` written into one would otherwise
    be read as a person's answer to a question nobody saw.
    """
    ids: set[str] = set()
    for message in slot.messages:
        if message.get("role") != "elicitation":
            continue
        try:
            meta = json.loads(message.get("cls") or "")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(meta, dict) and not meta.get("resolved"):
            rid = meta.get("request_id")
            if isinstance(rid, str) and rid:
                ids.add(rid)
    return ids


def _approval_target_required() -> web.Response:
    return web.json_response(
        {
            "error": "an owner-bound approval target is required",
            "code": "approval_target_required",
        },
        status=404,
    )


async def _end_trust_scopes(slots: list[Any], audit_caller: Callable[[str], str]) -> None:
    """End the app-armed scoped grants these slots carry, when a person picks Normal or Reads.

    The header shows a live ``_trust_scope`` as Trust, so any choice narrower
    than Trust must end that grant too, or the slot keeps auto-approving writes
    under the narrower label: ``SafetyOverride.deactivate()`` only ends the
    process-wide override and never touches a scoped grant. The SEL record names
    the person's choice as the cause, apart from the grant's own
    ``deactivate_scope`` record.

    Only the grants: the caller clears every slot flag and stored policy after
    this returns, in one pass with no await, so a concurrent mode change cannot
    land between a slot's flags and its session's policy.
    """
    for slot in slots:
        scope = str(getattr(slot, "_trust_scope", "") or "")
        if scope:
            await _end_trust_scope(scope, audit_caller(f"dashboard:{slot.key}"))


def _still_owning(state: Any, slots: list[Any], key: str) -> list[Any]:
    """The slots from ``slots`` that are still live in ``state`` and still address ``key``.

    A revoke resolves its slots before awaiting the grant ends; a slot closed and
    re-created on the same key during that await is a different slot that the
    request was never authorized for, so its flags and the session policy stay.
    """
    return [s for s in slots if state._slots.get(s.key) is s and effective_session_key(s) == key]


async def _end_trust_scope(scope: str, caller: str) -> None:
    await asyncio.to_thread(safety_override().deactivate_scope, scope)
    try:
        await asyncio.to_thread(
            sel().log_api_access,
            caller=caller,
            operation="approval_mode.scope_cleared_by_user",
            outcome="disabled",
            resources=f"scope:{scope}",
        )
    except Exception:
        logger.warning("SEL audit failed for scope clear on %s", scope, exc_info=True)


async def api_chat_mode(request: web.Request) -> web.Response:
    """POST /api/chat/mode — set tool approval mode.

    Modes:
      - ``normal``: reset to interactive (ask for each tool)
      - ``trust_reads``: auto-approve reads for active slot
      - ``trust``: auto-approve tools for active slot
      - ``yolo``: auto-approve all tools everywhere

    Unlike the per-tool approve endpoint, this doesn't require a
    pending approval — it preemptively sets the mode for future tools.

    A caller that presents an attested ``cron:<job id>`` key, which is what
    ``ScriptContext.set_session_mode`` does, is held to ``trust`` and
    ``trust_reads`` on one named slot that same cron created: the switch mirror
    in ``private_chat_route_refusal`` answers first while session control is
    off, ``cron_mode_refusal`` refuses every other mode and an unnamed slot, and
    ``cron_creator_admission`` refuses a slot another creator made. An admitted
    call is recorded as ``mode_change:<mode>`` under the cron's own key. Each
    refusal is recorded by ``_audit_cron_chat_denial`` as a ``chat.control``
    denial attributed to ``internal``, naming the route, the slot and the mode,
    the shape every cron-gate refusal on the chat routes shares.
    """
    state: DashboardState = request.app["state"]
    denied = await deny_session_approval_caller(request, "chat_mode")
    if denied is not None:
        return denied
    request_app = str(request.get("app") or "")
    # The attested ``cron:<job id>`` key of a script cron, or ``""``. A cron sets
    # one slot-scoped posture on a session it created and nothing else; the three
    # checks below are the cron gate the other two chat routes already apply, and
    # like those they key on the attested key the caller presents.
    cron_creator = await cron_slot_creator(request)

    def audit_caller(dashboard_label: str) -> str:
        """App tokens are attributed to the app, a cron to its own key; dashboard
        callers keep their original per-site labels (slot, background, mode) so
        SEL history stays comparable across releases."""
        if request_app:
            return f"app:{request_app}"
        if cron_creator:
            return cron_creator
        # A teammate's pick names them, so the record says who changed the chat.
        if _shared_crew_teammate(request):
            return ":".join((dashboard_label, str(request.get("user") or "teammate")))
        return dashboard_label

    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    mode = body.get("mode", "normal")
    # A cron is held to ``trust`` / ``trust_reads`` on one named slot, before the
    # mode reaches governance or the override: its ``yolo`` is refused as a cron's,
    # whatever the policy says, and its unnamed slot is never the all-slots request.
    cron_refused = await cron_mode_refusal(request, cron_creator, mode, body.get("slot"))
    if cron_refused is not None:
        return cron_refused
    # The grant is per-slot: Normal, Reads and Trust on ONE named user session.
    # YOLO is process-global and stays dashboard-only.
    if request_app and mode == "yolo":
        return _deny_app_yolo(request_app, "chat_mode:yolo")
    # Governance gate: the ``approval_modes`` policy scope (KGL ``permission_mode``)
    # governs ``yolo``, ``trust`` and ``trust_reads``; ``normal`` is the floor. Refuse
    # a denied mode here, before any mutation, so it is blocked regardless of the UI.
    # A mode id Crew does not know is refused as bad input, never passed on. Both
    # verdicts are PUSHED at ceiling install, so neither needs a thread.
    if mode not in KNOWN_APPROVAL_MODES:
        return web.json_response(
            {
                "ok": False,
                "error": f"unknown approval mode: {str(mode)[:40]!r}",
                "code": "unknown_approval_mode",
            },
            status=400,
        )
    if not (yolo_policy_permits() if mode == "yolo" else session_mode_permitted(mode)):
        return _deny_approval_mode(
            caller=audit_caller("dashboard:chat_mode"),
            operation=f"chat_mode:{mode}",
            mode=mode,
            resource=str(body.get("slot") or ""),
        )
    raw_slot = body.get("slot")
    slot_key = raw_slot or None
    # Test the NORMALIZED value: ``""`` (and any other falsy slot) collapses to
    # ``None`` below, which is the all-slots path -- so an app sending an empty
    # string must be refused exactly like one sending no slot at all.
    if request_app and slot_key is None:
        return web.json_response(
            {
                "ok": False,
                "error": "app mode changes require a slot",
                "code": "slot_required",
            },
            status=400,
        )

    # Refuse an unresolvable slot key BEFORE anything mutates: a slot-scoped
    # request that names a slot which does not exist — or which is not a string
    # at all — must neither widen to every slot nor revoke the global
    # grant, and its refusal must leave grant and slots exactly as they were.
    # Falsy non-strings (``[]``, ``{}``, ``0``, ``False``) are refused on the
    # raw value here, before ``raw_slot or None`` can erase them into the
    # documented all-slots request. The resolved slot reference is what every
    # branch writes through — nothing below re-indexes state._slots[slot_key]
    # after the offloaded deactivate await, so a concurrent slot deletion
    # cannot open a check/use gap. ``yolo`` is global and ignores ``slot``
    # entirely (a stale key must not refuse it).
    slot, denied = None, None
    from kiro_crew.dashboard import chat_yolo

    # A per-chat YOLO names its chat, as every other mode does.
    if mode != "yolo" or chat_yolo.scope() == chat_yolo.SCOPE_CHAT:
        if raw_slot is not None and not isinstance(raw_slot, str):
            denied = web.json_response({"ok": False, "error": "unknown slot"}, status=400)
        elif slot_key is not None:
            # An absent key is the documented "all slots" request; a present
            # key must name a live slot or the whole request is refused here,
            # before any mutation.
            slot = state._slots.get(slot_key)
            if slot is None:
                denied = web.json_response({"ok": False, "error": "unknown slot"}, status=400)
    if denied is not None:
        # An app gets the 404 a slot it may not control gets, so this answer
        # cannot tell it which session names are live.
        return slot_not_found() if request_app else denied

    if cron_creator:
        # The mode rule above refused an unnamed slot and the resolution above
        # refused a dead one, so a cron reaches here with ONE live slot. Judge
        # its creator now, with no await between that resolution and this read,
        # so the fence judges the same slot object every branch below writes
        # through. A slot the cron did not create answers 403 ``not_creator``.
        assert slot is not None  # a cron names a slot, and it resolved above
        refusal, _, _ = await cron_creator_admission(request, state, slot_key, cron_creator)
        if refusal is not None:
            return refusal

    if request_app:
        assert slot is not None  # app requests require and resolve a slot above
        # A FRESH grant read: the body upload and the governance check above
        # can outlast a removal of the flag since the caller check read it.
        denied = await deny_app_session_control(
            request, request_app, slot, str(slot_key), "chat_mode", fresh=True
        )
        if denied is not None:
            return denied

    owner_set = (
        not request_app and not cron_creator and not _teammate_outside_session(request, slot)
    )
    from kiro_crew.dashboard import mode_scope

    # No await before ``begin_pick``: it fixes this pick's place in the order.
    # The slot check above already read the scope on the loop.
    if mode == "yolo" and chat_yolo.pick_refused_off():
        # A picker opened before YOLO was turned off: only Settings turns it on.
        # Refused before ``begin_pick``, so it supersedes no other chat's pick.
        return await mode_scope.refuse_yolo_off(
            audit_caller("dashboard:chat_mode"),
            "mode_change:yolo",
            slot_key if isinstance(slot_key, str) else "",
        )
    from kiro_crew.dashboard.deny_override import slot_is_owners, wake_foreign_writes

    # The owner's pick on a chat they drive vouches for it as of now: a foreign write
    # after this read keeps its job-wake mark (``deny_override.clear_wake_foreign``).
    wake_since = (
        wake_foreign_writes(slot)
        if owner_set and slot is not None and slot_is_owners(slot)
        else None
    )
    # Before this pick's first write: an All chats press in flight yields to it.
    undo_pick = mode_scope.begin_pick(state, slot, own=owner_set)
    answer = await mode_scope.before_pick(
        state, mode, slot, owner_set=owner_set, audit_caller=audit_caller, pick=undo_pick
    )
    if answer is not None:
        if answer.status != 200:
            undo_pick()
        return answer
    try:
        answer = await apply_approval_mode(
            state,
            mode=mode,
            slot=slot,
            slot_key=slot_key,
            request_app=request_app,
            cron_creator=cron_creator,
            audit_caller=audit_caller,
            owner_set=owner_set,
            still_live=mode_scope.apply_fence(undo_pick, slot, mode),
            clears_wake_mark=wake_since,
        )
    except BaseException:
        undo_pick()
        raise
    if answer.status == 200:
        await mode_scope.after_pick(state, slot, owner_set=owner_set, pick=undo_pick)
    else:
        undo_pick()
    return answer


async def apply_approval_mode(
    state: DashboardState,
    *,
    mode: str,
    slot: _ChatSlot | None,
    slot_key: str | None,
    request_app: str,
    cron_creator: str,
    audit_caller: Callable[[str], str],
    still_live: Callable[[], bool] | None = None,
    cascade_may_raise: bool = True,
    owner_set: bool = False,
    clears_wake_mark: int | None = None,
) -> web.Response:
    """Apply an approval mode to ONE resolved slot (or every slot when ``slot`` is None).

    The mutation half of ``POST /api/chat/mode``, after every caller check has
    passed. Shared with the crewmate profile write (``PUT /api/agents/{name}``),
    which applies the stored permission to the crewmate's live DM slot through
    this same path rather than a copy of it.

    *still_live* ties the change to one approval prompt (a Slack Code channel's
    "Trust this channel"): it is asked after the override deactivation (this
    function's only await before a ``trust`` grant) and before any mode flag or
    policy is written -- for ``trust`` with no yield between, and for
    ``trust_reads`` on one slot again after its trust-scope ending -- and a
    prompt that has stopped waiting gets a 409 and no mode change.

    *cascade_may_raise* False keeps the creator-mode cascade lower-only for a
    change that only takes a grant away from *slot* (a Slack Code channel
    lowering one of its workers): *slot*'s tie to the caller may be unverified,
    so its children are never raised on its behalf.

    *owner_set* is True only for the machine owner's own dashboard request: a
    ``trust`` it sets marks ``_trust_owner_set``; every other caller's leaves it
    False.

    *clears_wake_mark* is set only for the owner's own pick on this one chat, to the
    chat's foreign-write count when the pick began: a ``trust`` that took effect also
    clears *slot*'s job-wake mark, unless a foreign write came since.
    """
    # Every caller reaches the mutation through here, so the session-mode policy is
    # checked here too, not only in ``api_chat_mode``.
    if mode in ("trust", "trust_reads") and not session_mode_permitted(mode):
        return _deny_approval_mode(
            caller=audit_caller("dashboard:chat_mode"),
            operation=f"mode_change:{mode}",
            mode=mode,
            resource=slot_key or "",
        )
    # An explicit pick wins over a kept mode the boot restore has not applied yet.
    from kiro_crew.dashboard.chat_trust_restart import note_mode_pick

    note_mode_pick(state, slot)
    #: Channels this request turned trusted, so a late refusal can undo just those.
    _granted_channels: list[object] = []
    # The safety override (YOLO) is PROCESS-GLOBAL while an approval mode is
    # per-slot, so revoking it on behalf of a request that named ONE slot drops
    # every OTHER slot out of YOLO too. That is how a programmatic per-slot
    # `trust` — the call an automation makes when it creates a session — silently
    # ends an operator's live grant minutes after they enabled it.
    #
    # A slot-scoped `trust`/`trust_reads` therefore leaves the grant alone: it
    # asks for auto-approval on one slot and cannot be answered by withdrawing
    # authority elsewhere. Everything else still revokes, so `normal` remains the
    # off-switch at any scope and the dashboard picker (which always names its own
    # slot) keeps working.
    #
    # A grant DECLARED in owner-only config is exempt from the narrowing: it has
    # no TTL, and selecting another approval mode is the one action documented to
    # end it. Identity is the grant's source, never its permanence — an
    # `until_shutdown` ad-hoc pick is equally permanent and must stay protected.
    #
    # An app token never touches the global override: its ``normal`` on one
    # slot must not end the operator's YOLO grant on every other slot.
    #
    # Nor does a ``cron:`` caller. The mode rule above already holds it to a
    # slot-scoped ``trust`` or ``trust_reads``, and ``set_session_mode`` promises
    # that both leave the global override alone, declared or not: a scheduled run
    # asking for auto-approval on the one session it opened is never the
    # documented action that ends the operator's grant everywhere else.
    slot_scoped_trust = slot_key is not None and mode in _SLOT_SCOPED_TRUST_MODES
    if (
        not request_app
        and not cron_creator
        and mode != "yolo"
        and (
            not slot_scoped_trust
            or safety_override().is_declared
            # ``gateway --approval yolo``'s grant is declared at launch too.
            or safety_override().is_cli_launch is True
        )
    ):
        # deactivate() writes a SEL event, so it is offloaded exactly like the
        # sibling activate() — never run on the gateway loop. Safe after
        # the resolution above: every branch mutates the captured slot, never
        # re-indexing state._slots.
        await asyncio.to_thread(safety_override().deactivate, "dashboard")

    if still_live is not None and mode != "yolo" and not still_live():
        return web.json_response(
            {
                "ok": False,
                "error": "the approval is no longer waiting",
                "code": "approval_not_waiting",
            },
            status=409,
        )

    _stop_of: Callable[..., str] | None = None
    if mode == "yolo":
        # Each rule's stop as saved now, read in the same worker call that arms the
        # grant, so this request yields to the loop once, as before, and never
        # between the arm and the sweeps: a YOLO sweep answers an override card by
        # it (``_sweep_pending_approvals``).
        from kiro_crew.security import deny_scope as _deny_scope

        def _read_stops_then_arm() -> tuple[Callable[..., str], Any]:
            stops = _deny_scope.rule_stops_now()
            return stops, safety_override().activate("dashboard")

        _stop_of, result = await asyncio.to_thread(_read_stops_then_arm)
        if not result.active:
            # Arming can be refused for two reasons and the client needs to tell
            # them apart: an ``approval_modes`` deny of ``yolo`` is a permanent
            # policy answer (403, same code the picker already understands),
            # while anything else is a transient activation failure (503).
            if not yolo_policy_permits():
                return _deny_approval_mode(
                    caller=audit_caller("dashboard:chat_mode"),
                    operation="mode_change:yolo",
                    mode="yolo",
                    resource=slot_key or "",
                )
            return web.json_response(
                {"ok": False, "error": "safety override activation refused"},
                status=503,
            )
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:yolo",
                outcome="enabled",
                resources=",".join(s.key for s in state._slots.values()),
            )
        except Exception:
            logger.warning("SEL audit failed for YOLO mode activation", exc_info=True)
    elif mode == "trust_reads":
        if slot is not None:
            _reads_key = effective_session_key(slot)
            _reads_sharing = [
                s for s in list(state._slots.values()) if effective_session_key(s) == _reads_key
            ]
            await _end_trust_scopes(_reads_sharing, audit_caller)
            # Asked again past that await: no yield between it and the writes
            # (the flags, the policy, then the creator-mode cascade).
            if still_live is not None and not still_live():
                return web.json_response(
                    {
                        "ok": False,
                        "error": "the approval is no longer waiting",
                        "code": "approval_not_waiting",
                    },
                    status=409,
                )
            _reads_live = _still_owning(state, _reads_sharing, _reads_key)
            for _sharing in _reads_live:
                _sharing._trust = False
                _sharing._trust_reads = True
                _sharing._trust_scope = ""
            if _reads_live:
                state.sessions.set_approval_policy(_reads_key, "")
        else:
            await _end_trust_scopes(list(state._slots.values()), audit_caller)
            for s in state._slots.values():
                s._trust = False
                s._trust_reads = True
                s._trust_scope = ""
                state.sessions.set_approval_policy(effective_session_key(s), "")
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:trust_reads",
                outcome="enabled",
                resources=slot_key or ",".join(s.key for s in state._slots.values()),
            )
        except Exception:
            logger.warning("SEL audit failed for trust_reads mode activation", exc_info=True)
    elif mode == "trust":
        mgr = getattr(state, "channel_manager", None)
        if slot is not None:
            # Every slot that SHARES the session, matching the revoke below. The
            # policy is per session while the flag is per slot, so setting one of
            # two sharing slots leaves them disagreeing about a session they both
            # address, and the propagation pass would then be decided by slot
            # iteration order rather than by what the operator asked for.
            _granted_key = effective_session_key(slot)
            for _sharing in state._slots.values():
                if effective_session_key(_sharing) == _granted_key:
                    _sharing._trust = True
                    _sharing._trust_owner_set = owner_set
                    _sharing._trust_card_scoped = False
            state.sessions.set_approval_policy(_granted_key, "auto")
            linked_ch = getattr(slot, "_slack_channel", None)
            if (
                not request_app
                and not cron_creator
                and mgr
                and linked_ch
                and linked_ch in mgr._channels
            ):
                if not mgr._channels[linked_ch].trusted:
                    _granted_channels.append(mgr._channels[linked_ch])
                mgr._channels[linked_ch].trusted = True
                mgr._channels[linked_ch]._save()
        else:
            for s in state._slots.values():
                s._trust = True
                s._trust_owner_set = owner_set
                s._trust_card_scoped = False
                state.sessions.set_approval_policy(effective_session_key(s), "auto")
            if mgr:
                for ch in mgr._channels.values():
                    if not ch.trusted:
                        _granted_channels.append(ch)
                    ch.trusted = True
                    ch._save()
        _trusted_chs = (
            [cid for cid, ch in mgr._channels.items() if ch.trusted]
            if mgr and not request_app and not cron_creator
            else []
        )
        try:
            _res = slot_key or ",".join(s.key for s in state._slots.values())
            if _trusted_chs:
                _res += "|channels:" + ",".join(_trusted_chs)
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:trust",
                outcome="enabled",
                resources=_res,
            )
        except Exception:
            logger.warning("SEL audit failed for trust mode activation", exc_info=True)
    else:  # normal
        mgr = getattr(state, "channel_manager", None)
        if slot is not None:
            # Several slots can address ONE session (a rehydrated owner slot and
            # the alias its turns run under both resolve to the same effective
            # key), so revoking the selected slot alone leaves the others holding
            # a stale `_trust`, and the propagation below then rewrites the shared
            # session back to "auto" from it. The policy is per SESSION; the flag
            # is per slot; so the revoke has to clear every slot that shares it.
            _revoked_key = effective_session_key(slot)
            _revoked = [
                s for s in list(state._slots.values()) if effective_session_key(s) == _revoked_key
            ]
            await _end_trust_scopes(_revoked, audit_caller)
            # Asked again past that await, as the ``trust_reads`` branch does.
            if still_live is not None and not still_live():
                return web.json_response(
                    {
                        "ok": False,
                        "error": "the approval is no longer waiting",
                        "code": "approval_not_waiting",
                    },
                    status=409,
                )
            _revoked_live = _still_owning(state, _revoked, _revoked_key)
            for _sharing in _revoked_live:
                _sharing._trust = False
                _sharing._trust_reads = False
                _sharing._trust_scope = ""
            if _revoked_live:
                state.sessions.set_approval_policy(_revoked_key, "")
            linked_ch = getattr(slot, "_slack_channel", None)
            if (
                slot in _revoked_live
                and not request_app
                and mgr
                and linked_ch
                and linked_ch in mgr._channels
            ):
                mgr._channels[linked_ch].trusted = False
                mgr._channels[linked_ch]._save()
        else:
            await _end_trust_scopes(list(state._slots.values()), audit_caller)
            for s in state._slots.values():
                s._trust = False
                s._trust_reads = False
                s._trust_scope = ""
                state.sessions.set_approval_policy(effective_session_key(s), "")
            if mgr:
                for ch in mgr._channels.values():
                    ch.trusted = False
                    ch._save()
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:normal",
                outcome="disabled",
                resources=slot_key or ",".join(s.key for s in state._slots.values()),
            )
        except Exception:
            logger.warning("SEL audit failed for normal mode activation", exc_info=True)

    # A ``permission_mode`` deny can land during the awaits above, after its own
    # teardown ran: drop what this request just wrote, and sweep nothing on it.
    if mode in ("trust", "trust_reads") and not session_mode_permitted(mode):
        # The slots this request wrote: the named slot's sharing set, or every slot.
        # Keyed on that, not on the held flag: the setters refuse a denied grant, so a
        # write that landed after the deny holds nothing yet left its stored ``"auto"``.
        written_key = effective_session_key(slot) if slot is not None else None
        yolo_live = safety_override().has_grant()
        # The channels this request turned trusted; one trusted before it keeps its grant.
        # Cleared in memory first, so no await leaves them trusted; saved off the loop.
        for ch in _granted_channels:
            ch.trusted = False  # type: ignore[attr-defined]
        for s in list(state._slots.values()):
            if written_key is not None and effective_session_key(s) != written_key:
                continue
            if mode == "trust":
                s._trust = False
                s._trust_card_scoped = False
                if not (yolo_live and state.yolo_reaches(s)):
                    state.sessions.set_approval_policy(effective_session_key(s), "")
            else:
                s._trust_reads = False
        # Every grant is cleared in memory above, so the saves may yield.
        for ch in _granted_channels:
            await asyncio.to_thread(ch._save)  # type: ignore[attr-defined]
        return _deny_approval_mode(
            caller=audit_caller("dashboard:chat_mode"),
            operation=f"mode_change:{mode}",
            mode=mode,
            resource=slot_key or "",
        )
    if mode == "trust" and slot is not None and clears_wake_mark is not None:
        # The owner's Trust pick on this chat took effect: its job wakes follow it
        # again, unless a foreign write came since the pick began.
        from kiro_crew.dashboard.deny_override import clear_wake_foreign

        if slot._trust is True:
            clear_wake_foreign(slot, since=clears_wake_mark)
    # The sessions this slot created follow its new mode, capped at it.
    inherited_slots: set[str] = set()
    # Only from the slot the branch above wrote: one closed or replaced during its
    # awaits holds a posture this request never set.
    if (
        slot is not None
        and state._slots.get(slot.key) is slot
        and mode in ("trust", "trust_reads", "normal")
    ):
        inherited_slots = _apply_inherited_postures(
            state,
            slot,
            may_raise=not request_app and not cron_creator and cascade_may_raise,
            audit_caller=audit_caller,
        )

    # The slots whose held calls the sweep below approves; their held Kiro
    # Workflows steps follow them (``recheck_step_approvals``).
    swept: set[str] = set()
    # If any slot has a pending approval and mode is trust/yolo, auto-approve it
    if mode in ("trust", "yolo"):
        # A slot-scoped ``trust`` grants auto-approval to ONE session only (the
        # target slot and any slot sharing its effective key). The pending-approval
        # sweep MUST honour that scope: sweeping every slot's pending prompt would
        # clear the approval card in unrelated chats — making them LOOK approved —
        # while their ``_trust`` flag stays False, so their very next tool call
        # prompts again. ``yolo`` is process-global and an unscoped ``trust`` (no
        # slot named = the documented all-slots request) still sweeps everything,
        # including background and channel approvals. Only a slot-scoped ``trust``
        # narrows.
        scoped = mode == "trust" and slot is not None
        _target_key = effective_session_key(slot) if slot is not None and scoped else None
        # The workers just raised to Trust (``inherited_slots``, by slot key) are in
        # scope too: the person trusted the conductor that dispatched them.
        for _slot in state._slots.values():
            if (
                scoped
                and effective_session_key(_slot) != _target_key
                and _slot.key not in inherited_slots
            ):
                continue
            _sweep_pending_approvals(state, _slot, mode, audit_caller, _stop_of)
            swept.add(_slot.key)
        # Background (cron/subagent/taskrunner) and channel approvals are NOT
        # slot-scoped, so a slot-scoped ``trust`` must leave them pending — it
        # asked for auto-approval on one session and cannot answer for unrelated
        # background work. Only ``yolo`` and an all-slots ``trust`` sweep them.
        if not scoped:
            # Imported here: this body runs on the handlers module's globals.
            from kiro_crew.dashboard.child_deny_override import sweep_yolo_override_cards
            from kiro_crew.dashboard.interaction_coordinator import is_override_record

            if mode == "yolo":
                # A sub-agent's deny-rule override card: a trust grant is not a
                # person's answer to it. Turning YOLO on answers it Allow once
                # when a live YOLO would have drawn no card for the call (the
                # decision on cards YOLO would not have drawn); the run judges it again.
                sweep_yolo_override_cards(
                    state, lambda aid: _audit_yolo_override(audit_caller, aid), stop_of=_stop_of
                )
            for aid in list(state._approval_futures):
                fut = state._approval_futures[aid]
                _record = state._pending_approvals.get(aid) or {}
                if is_override_record(_record):
                    continue
                if _record.get("person_only"):
                    # A call only a person may approve (``person_ask``): a trust
                    # grant is not a person's answer to it.
                    continue
                if not fut.done():
                    state.resolve_approval(aid, True)
                    try:
                        sel().log_api_access(
                            caller=audit_caller("dashboard:background"),
                            operation=f"tool_approval:bulk_{mode}",
                            outcome="approved",
                            resources=aid,
                        )
                    except Exception:
                        logger.warning("SEL audit failed for bulk approval %s", aid, exc_info=True)
            # Auto-approve pending channel approvals
            mgr = getattr(state, "channel_manager", None)
            if mgr:
                for ch in mgr._channels.values():
                    for agent in ch.members.values():
                        fut = agent._approval_future
                        if getattr(agent, "_pending_approval_person_only", False):
                            # A call only a person may approve (``person_ask``):
                            # not a trust grant's to answer.
                            continue
                        if fut and not fut.done():
                            fut.set_result("approved")
                            try:
                                sel().log_api_access(
                                    caller=f"channel:{ch.id}:{agent.agent_name}",
                                    operation=f"tool_approval:bulk_{mode}",
                                    outcome="approved",
                                    resources=getattr(fut, "_approval_id", "unknown"),
                                )
                            except Exception:
                                logger.warning(
                                    "SEL audit failed for channel bulk approval",
                                    exc_info=True,
                                )

    # Any mode set through here, from every entry point (the dashboard picker, a
    # Slack code channel, a crewmate profile, a workflow), ends approve-for-me on
    # the slots it names, every slot for YOLO or an unnamed request.
    await end_approve_for_me(
        state, [slot] if slot is not None and mode != "yolo" else list(state._slots.values())
    )

    await finish_approval_change(state)
    # A Kiro Workflows step that asked under a chat's previous mode is judged
    # again, and approved only in a chat whose own held calls the sweep above
    # approved.
    from kiro_crew.dashboard.kas_workflow_triggers import recheck_step_approvals

    await recheck_step_approvals(swept)
    return web.json_response({"ok": True, "mode": mode})


async def finish_approval_change(state: DashboardState) -> None:
    """The closing steps every approval change runs once its grants are written.

    Re-derives each session's approval policy from what its slots hold, waits
    for the kept-grant records to reach the disk (a refusal raises the not-saved
    safety notice), then pushes the slot list. Shared by :func:`apply_approval_mode`
    and the YOLO card's turn-off (``handlers/yolo_off.py``).
    """
    sync_session_policies(state)

    from kiro_crew import kept_grants

    if not await kept_grants.settle():  # the answer waits for the disk
        state.notify(
            "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
        )
    state.push_slots_update()


def _audit_yolo_override(audit_caller: Callable[[str], str], aid: str) -> None:
    """The audit row of one override card turning YOLO on answered Allow once."""
    try:
        sel().log_api_access(
            caller=audit_caller("dashboard:background"),
            operation="tool_approval:bulk_yolo_deny_override",
            outcome="approved",
            resources=aid,
        )
    except Exception:
        logger.warning("SEL audit failed for bulk approval %s", aid, exc_info=True)


def sync_session_policies(state: DashboardState) -> None:
    """Re-derive each session's stored approval policy from what its slots hold now.

    Run by :func:`finish_approval_change` and after any per-chat YOLO change
    (``chat_yolo``: an arm, an end, an expiry, a policy deny), so a chat whose own
    YOLO ended does not keep the ``"auto"`` its sub-agents inherit. Any thread:
    it touches the slot dict (snapshotted) and the session store only.
    """
    # Propagate trust/yolo to session approval policies so subagents inherit.
    #
    # Keyed by ``effective_session_key`` — the SAME derivation every grant a mode change
    # writes and the approval-card grants in ``api_chat_slot_approve`` use — because a
    # grant and its revoke must address one key. A channel-surfaced or cron-born
    # slot runs its turns under ``linked_session_key``, which is what
    # ``messaging.approval.TextApprovalDecider.trusted()`` reads, so keying by
    # the slot name writes a session nobody consults and leaves the live one
    # holding whatever it was last granted: an un-revokable auto-approve.
    # Safe as a per-slot write ONLY because every caller applies its change to
    # every slot sharing a session, so two slots addressing one key always agree
    # by the time this runs and iteration order cannot pick a winner.
    if state.sessions is None:
        return
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

    ended = chat_yolo.take_unsynced()
    for slot in list(state._slots.values()):
        # A chat's own YOLO reaches its sub-agents too (``chat_yolo``), also while a
        # ceiling install masks it: the mask is no withdrawal, and a "" here would
        # stamp a revocation the unmask never clears. Every reader refuses that
        # "auto" until the grant reads live again (``chat_yolo.refuses_auto``).
        yolo = (state.is_yolo_active() and state.yolo_reaches(slot)) or chat_yolo_reaches(
            slot, held=True
        )
        policy = "auto" if trust_reaches_subagents(slot) or yolo else ""
        state.sessions.set_approval_policy(effective_session_key(slot), policy)
    chat_yolo.mark_synced(ended)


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


def _sweep_pending_approvals(
    state: DashboardState,
    slot: _ChatSlot,
    mode: str,
    audit_caller: Callable[[str], str],
    stop_of: Callable[..., str] | None = None,
) -> None:
    """Approve *slot*'s pending tool prompts after a ``trust`` / ``yolo`` grant.

    *stop_of* is each deny rule's stop as saved now (``deny_scope.rule_stops_now``,
    read off the loop by the caller). A YOLO sweep answers an override card by the
    stop as saved now of the rule that drew it (``deny_override.override_card_stop``),
    not as it was when the card was drawn: below YOLO answers it Allow once, YOLO
    (or no *stop_of*) leaves it for a person. The answer's own re-check of the saved
    stop still runs (``permission_prompt``).
    """
    if not slot._approval_futures:
        # Nothing is waiting, so there is no row to read. A card is appended to
        # the window before its future is registered, so a slot with no futures
        # has no pending card. Reading its rows anyway would load a restored
        # row's window on the event loop (``load_window_off_loop`` is what a
        # reader awaits first), once per such slot on every all-slots grant.
        return
    from kiro_crew import web_ask_rule
    from kiro_crew.dashboard.deny_override import (
        DENY_OVERRIDE_KEY_SHOWN_AS,
        DENY_OVERRIDE_META_KEY,
        DENY_OVERRIDE_ONCE,
        override_card_stop,
        slot_is_owners,
        turn_is_owners,
    )
    from kiro_crew.dashboard.grant_answers import (
        CARD_TURN_META_KEY,
        YOLO_ANSWERS_META_KEY,
        note_yolo_swept,
    )
    from kiro_crew.security import deny_scope

    _elicitations = _pending_elicitation_ids(slot)
    # Read live: a YOLO turned off while this request awaited answers nothing.
    _yolo = mode == "yolo" and state.is_yolo_active() and state.yolo_reaches(slot)
    for aid, fut in list(slot._approval_futures.items()):
        answer = "approved"
        _swept = False
        if (
            _yolo
            and aid not in _elicitations
            and _get_pattern_from_pending(slot, aid, YOLO_ANSWERS_META_KEY)
        ):
            # A soft-confirm or override card YOLO would not have drawn: answered
            # as YOLO would have, an override card by Allow once (re-judged), and
            # only while the turn is still the owner's (``grant_answering``).
            if _is_deny_override_card(slot, aid) and not (
                slot_is_owners(slot)
                and turn_is_owners(slot)
                and getattr(slot, "_turn_run_from_channel", False) is not True
            ):
                continue
            if _is_deny_override_card(slot, aid) and (
                stop_of is None
                or deny_scope.applies_in(
                    override_card_stop(
                        stop_of,
                        fut,
                        _get_pattern_from_pending(slot, aid, DENY_OVERRIDE_META_KEY),
                        shown=bool(
                            _get_pattern_from_pending(slot, aid, DENY_OVERRIDE_KEY_SHOWN_AS)
                        ),
                    ),
                    deny_scope.STOP_YOLO,
                )
            ):
                # The stop as saved now of the rule that drew the card is YOLO, or
                # was not read: the card stays open for a person.
                continue
            _swept = True
            answer = DENY_OVERRIDE_ONCE if _is_deny_override_card(slot, aid) else "approved"
        elif (
            aid in _elicitations
            or _is_deny_override_card(slot, aid)
            or _get_pattern_from_pending(slot, aid, web_ask_rule.CARD_META_KEY)
            or _get_pattern_from_pending(slot, aid, CARD_TURN_META_KEY)
        ):
            # A server's own question to the person, a security-rule override,
            # a web call the organisation asks a person about (``web_ask_rule``),
            # or a call of a turn that takes no auto-approval (a Dashboard card's
            # turn): a trust tier is not an answer to any of them, and the card
            # stays open.
            continue
        if not fut.done():
            # Read while still pending: names the row the frame settles.
            _mid = slot.approval_instance(aid) or ""
            fut.set_result(answer)
            if _swept:
                # No person clicked: the card's path pins nothing and audits YOLO.
                note_yolo_swept(slot.messages, aid)
            # Persist resolved state into the permission message. The
            # periodic flush skips non-dirty slots, so the mark must
            # flag the slot or the write can be lost on restart.
            if _mark_permission_resolved(slot.messages, aid, mode):
                slot._dirty = True
            # ``slot`` keys the frame for the slot-scoped WS gate.
            state.broadcast_ws(
                "approval_resolved",
                {
                    "id": aid,
                    "approved": True,
                    "slot": slot.key,
                    **native_resolution_target(_mid),
                },
            )
            try:
                sel().log_api_access(
                    caller=audit_caller(f"dashboard:{slot.key}"),
                    operation=f"tool_approval:bulk_{mode}",
                    outcome="approved",
                    resources=aid,
                )
            except Exception:
                logger.warning("SEL audit failed for bulk approval %s", aid, exc_info=True)


def _apply_inherited_postures(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    may_raise: bool,
    audit_caller: Callable[[str], str],
) -> set[str]:
    """Hand *slot*'s new mode to the sessions it created.

    *slot* just had its own mode set, which is an explicit choice, so it stops
    following its own creator. Its inheriting descendants then take its carried
    posture (``approval_inheritance``): never more than it carries, never across a
    worker whose own mode a person set, and a raise only along a gateway-authored
    creation edge, only to a descendant alone on its session, and only for a caller
    allowed to raise (*may_raise*). Written to every slot sharing a descendant's
    session, as the branches above write the target, so the per-slot policy sync
    below cannot pick a winner. Returns the slot keys raised to Trust.

    Only a person's own change (*may_raise*) marks *slot* explicit: a mode an app
    or cron set on it must still give way to its creator's next lowering.
    """
    from kiro_crew.dashboard.approval_inheritance import plan_descendant_postures

    target_key = effective_session_key(slot)
    if may_raise:
        for _sharing in state._slots.values():
            if effective_session_key(_sharing) == target_key:
                _sharing._posture_inherited = False
    plan = plan_descendant_postures(list(state._slots.values()), slot, may_raise=may_raise)
    trusted: set[str] = set()
    for change in plan:
        key = effective_session_key(change.slot)
        targets = [s for s in state._slots.values() if effective_session_key(s) == key]
        for _target in targets:
            _target._trust = change.posture == "trust"
            _target._trust_owner_set = False
            _target._trust_card_scoped = False
            _target._trust_reads = change.posture == "trust_reads"
            _target._posture_inherited = True
        if change.posture == "trust":
            trusted.add(change.slot.key)
    if plan:
        try:
            sel().log_api_access(
                caller=audit_caller("dashboard:mode"),
                operation="mode_change:inherited",
                outcome="changed",
                resources=",".join(f"{c.slot.key}={c.posture}" for c in plan) + f"|from:{slot.key}",
            )
        except Exception:
            logger.warning("SEL audit failed for inherited mode change", exc_info=True)
    return trusted


def _get_pattern_from_pending(slot: _ChatSlot, request_id: str, field: str) -> str:
    """Extract a pattern field from the permission message matching request_id."""
    if not request_id:
        return ""
    for msg in reversed(slot.messages):
        if msg.get("role") == "permission" and msg.get("cls"):
            try:
                meta = json.loads(msg["cls"])
                if not isinstance(meta, dict):
                    continue
                if meta.get("request_id") == request_id:
                    return meta.get(field, "")
            except (json.JSONDecodeError, TypeError):
                continue
    return ""


def _deny_approval_mode(
    *,
    caller: str,
    operation: str,
    mode: str,
    resource: str = "",
) -> web.Response:
    """Refuse a policy-denied approval mode, audited, WITHOUT any mutation.

    One helper for every surface that can arm an auto-approve mode, so a refusal
    always lands in the security event log. A governance refusal that leaves no
    trace is indistinguishable from the request never having been made, which is
    exactly the record an operator needs after an attempted escalation. The audit
    is best-effort: an SEL write failure must not turn a refusal into a grant.
    """
    try:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="approval_mode_denied_by_policy",
            resources=resource or mode,
            error="mode_disabled_by_policy",
        )
    except Exception:
        logger.warning("SEL audit failed for policy-refused approval mode %s", mode, exc_info=True)
    return web.json_response(
        {
            "ok": False,
            "error": f"approval mode {mode!r} is disabled by your organization's policy",
            "code": "mode_disabled_by_policy",
            "mode": mode,
        },
        status=403,
    )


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
    }
    return web.json_response({"error": errors[code], "code": code}, status=400)


def _is_deny_override_card(owner: Any, request_id: str) -> bool:
    """Whether *owner*'s pending card for *request_id* is a deny-rule override card."""
    return is_deny_override_card(owner.messages, request_id)


def _deny_override_answer_refusal(
    request: web.Request,
    owner: Any,
    request_id: Any,
    fut: Any,
    action: Any,
    *,
    from_app: bool,
    delegated: bool,
    strict_native: bool,
) -> web.Response | None:
    """Refuse an answer a deny-rule override card may not take, else ``None``.

    An override card is answered by :data:`DENY_OVERRIDE_ACTIONS` or a rejection,
    and its allow decisions come only from the owner's own dashboard session: not
    an app's session grant, not a Crew Mode conductor's card, not an invited
    person and not a loopback caller. The two decisions answer no other card.

    An allow decision must also name the card instance it was clicked on
    (``origin: "native"`` with the row's ``request_mid``, checked against the
    slot's live instance before this runs): request ids recur when a session's
    connection is replaced, and a stale card must not approve the command a
    newer card under the same id shows.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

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
    elif wants_override and (
        from_app
        or delegated
        or request.get("internal_auth") is True
        or not is_owner_dashboard_request(request)
    ):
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
        delegated=bool(delegated),
        strict_native=strict_native,
    )
    if _override_refusal is not None:
        return _override_refusal
    # A card's Trust / Trust-reads press sets a session mode, so the policy that
    # governs ``api_chat_mode`` governs it too. Checked before any side effect.
    if action in ("trust", "trust_reads") and not session_mode_permitted(action):
        return _deny_approval_mode(
            caller=audit_caller(),
            operation=f"tool_approval:{action}",
            mode=action,
            resource=request_id,
        )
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
    # (``mode_scope.begin_pick``); a later All chats press still reaches it.
    card_owner_set = (
        not request_app
        and request.get("internal_auth") is not True
        and not _teammate_outside_session(request, owner)
    )
    card_pick: Callable[[], None] | None = None
    if action == "trust":
        # A pending-card trust decision may widen the slot only when this exact
        # live card carries the server's durable-grant proof.  This check MUST
        # precede every side effect: a forged/expired/state-owned request id
        # must not leave _trust or the session policy enabled before the common
        # resolver eventually returns 400/404.  Explicit session-mode changes
        # use api_chat_mode and remain independent of this card-bound proof.
        grantable = _get_pattern_from_pending(owner, request_id, "trust_grantable")
        if not fut or fut.done():
            # No state-level fallback for a trust grant.  The early state-owner
            # guard above returns 400; a genuinely missing/expired id keeps the
            # endpoint's existing 404 below without mutating anything.
            action = "trust"
        elif grantable != "1":
            return _deny_trust_pattern(name, request_id, original_action, "pattern_underivable")
        else:
            from kiro_crew.dashboard import mode_scope

            mode_scope.begin_pick(state, owner, own=card_owner_set)
            if card_owner_set:
                # The card's Trust takes effect here: its own-pick mark is final.
                mode_scope.note_own_pick(state, owner, True)
            owner._trust = True
            owner._trust_owner_set = card_owner_set
            # A person chose this slot's mode: its creator's changes stop reaching it.
            owner._posture_inherited = False
            # A conductor card's "Trust this worker" trusts that worker and the
            # subagents it spawns, not the sessions it creates; a trust pressed in
            # the slot's own pane keeps the usual inheritance to those too.
            owner._trust_card_scoped = bool(delegated)
            # The owner's Trust in the chat's own pane, or on the Crew card of its
            # clean, verified creator: its job wakes follow it again.
            from kiro_crew.dashboard.background_tasks import creator_vouches
            from kiro_crew.dashboard.deny_override import clear_wake_foreign, slot_is_owners

            card_root = str(request.get("kirocrew_crew_worker_root") or "")
            if (
                card_owner_set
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
        if fut and not fut.done():
            from kiro_crew.dashboard import mode_scope

            # Undone below if this click does not settle the card.
            card_pick = mode_scope.begin_pick(state, owner, own=card_owner_set)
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
        if rejection_reason:
            # Kept before the future settles (nothing awaits in between), so the
            # runner the settlement wakes finds it; dropped again if this click
            # did not settle the request.
            owner.set_rejection_reason(request_id, fut, rejection_reason)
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
    if card_pick is not None and card_owner_set:
        from kiro_crew.dashboard import mode_scope

        # The card's Reads settled the card: its own-pick mark is final.
        mode_scope.note_own_pick(state, owner, True)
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
                if original_action in ("trust", "trust_reads")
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
