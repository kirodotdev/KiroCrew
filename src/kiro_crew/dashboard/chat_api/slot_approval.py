"""The approval-mode change (``POST /api/chat/mode`` and its core ``apply_approval_mode``),
and the caller gates and card readers it shares with the approve route (``slot_approve``);
and the turn-start sweep of approvals no turn waits on (``_sweep_stale_permissions``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.deny_override import is_deny_override_card

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _SLOT_SCOPED_TRUST_MODES,
        KNOWN_APPROVAL_MODES,
        DashboardState,
        _ChatSlot,
        _deny_app_yolo,
        _mark_permission_resolved,
        cron_creator_admission,
        cron_mode_refusal,
        cron_slot_creator,
        deny_app_session_control,
        deny_non_dashboard_caller,
        effective_session_key,
        end_approve_for_me,
        logger,
        native_resolution_target,
        read_bounded_json,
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
    from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

    # A teammate whose access is not live is outside every session.
    return not is_teammate_session(slot) or not still_admitted(sender_of(request))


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


async def _end_trust_scopes(
    slots: list[Any],
    audit_caller: Callable[[str], str],
    still: Callable[[], bool] | None = None,
) -> bool:
    """End the app-armed scoped grants these slots carry, when a person picks Normal or Reads.

    The header shows a live ``_trust_scope`` as Trust, so any choice narrower
    than Trust must end that grant too, or the slot keeps auto-approving writes
    under the narrower label: ``SafetyOverride.deactivate()`` only ends the
    process-wide override and never touches a scoped grant. The SEL record names
    the person's choice as the cause, apart from the grant's own
    ``deactivate_scope`` record.

    Only the grants: the caller clears every slot flag and stored policy after
    this returns, in one pass with no await, so a concurrent mode change cannot
    land between a slot's flags and its session's policy. *still*, the caller's fence
    (a teammate's admission among it), is asked in the worker right before each
    grant ends: a no ends none after it and returns False, and the caller refuses before
    any flag, since a cleared ``_trust_scope`` would leave a live grant no chat names.
    """
    for slot in slots:
        scope = str(getattr(slot, "_trust_scope", "") or "")
        if scope and not await _end_trust_scope(
            scope, audit_caller(f"dashboard:{slot.key}"), still
        ):
            return False
    return True


def _still_owning(state: Any, slots: list[Any], key: str) -> list[Any]:
    """The slots from ``slots`` that are still live in ``state`` and still address ``key``.

    A revoke resolves its slots before awaiting the grant ends; a slot closed and
    re-created on the same key during that await is a different slot that the
    request was never authorized for, so its flags and the session policy stay.
    """
    return [s for s in slots if state._slots.get(s.key) is s and effective_session_key(s) == key]


async def _end_trust_scope(
    scope: str, caller: str, still: Callable[[], bool] | None = None
) -> bool:
    """End *scope*'s grant unless *still* says no first. Returns whether it ended."""

    def _end_if_still() -> bool:
        if still is not None and not still():
            return False
        safety_override().deactivate_scope(scope)
        return True

    if not await asyncio.to_thread(_end_if_still):
        return False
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
    return True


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

    from kiro_crew.dashboard import tab_waits

    order: int | None = None
    if slot_key is None and mode != "yolo":
        # A pick for every chat that lets more run waits until every chat is back: one
        # that came back later would not have it. One that lets less run acts at once on
        # the chats that are back, and ends what the others kept (``note_mode_pick``).
        from kiro_crew.dashboard import late_press, mode_scope

        order = late_press.arrive()
        if mode in mode_scope.WIDENING_MODES:
            picks = dict(mode_scope._pick_gens(state))
            loading = await tab_waits.hold_for_every_chat(state)
            if loading is not None:
                return loading
            if picks != mode_scope._pick_gens(state) or late_press.every_chat_since(
                state, order, all_chats=True
            ):
                # A mode picked in a chat, or for all of them, while this one waited is newer.
                return mode_scope.superseded_response()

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
            # before any mutation. One still coming back after a restart is waited for.
            loading = await tab_waits.hold_for_chat(request, slot_key)
            if loading is not None:
                return loading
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

    if await mode_scope.overtaken(request, state, slot, mode):
        return mode_scope.superseded_response()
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
        if owner_set
        and not _shared_crew_teammate(request)
        and slot is not None
        and slot_is_owners(slot)
        else None
    )
    # Before this pick's first write: an All chats press in flight yields to it.
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting

    # A teammate's admission, apart from the pick order: asked before the pick takes its
    # place, and once more at the grant write (``apply_approval_mode``'s *admitted*). One
    # made in a session also ends once the chat closes or stops being one.
    still: Callable[[], bool] | None = None
    if _shared_crew_teammate(request):
        from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

        still = (
            (lambda: teammate_still_acting(request, slot))
            if owner_set
            else (lambda: still_admitted(sender_of(request)))
        )
    if still is not None and not still():
        return teammate_access_ended()
    undo_pick = mode_scope.begin_pick(state, slot, own=owner_set, order=order)
    answer = await mode_scope.before_pick(
        state,
        mode,
        slot,
        owner_set=owner_set,
        audit_caller=audit_caller,
        pick=undo_pick,
        admitted=still,
    )
    if answer is not None:
        if answer.status != 200:
            undo_pick()
            if still is not None and not still():
                return teammate_access_ended()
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
            admitted=still,
        )
    except BaseException:
        undo_pick()
        raise
    if answer.status == 200:
        await mode_scope.after_pick(state, slot, owner_set=owner_set, pick=undo_pick, mode=mode)
    else:
        undo_pick()
        if still is not None and not still():
            return teammate_access_ended()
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
    cascade: bool = True,
    owner_set: bool = False,
    clears_wake_mark: int | None = None,
    ends_yolo: bool = True,
    admitted: Callable[[], bool] | None = None,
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

    *cascade* False leaves the creator-mode cascade to the caller, which walks the
    descendants itself once the slot holds its final mode (an Approve for me pick, which
    writes Normal first). The descendants still lose a Trust that *slot* does not carry
    here, at once: only the Approve for me they are to take waits for that walk.

    *cascade_may_raise* False keeps the creator-mode cascade lower-only for a
    change that only takes a grant away from *slot* (a Slack Code channel
    lowering one of its workers): *slot*'s tie to the caller may be unverified,
    so its children are never raised on its behalf.

    *owner_set* marks ``_trust_owner_set`` for the machine owner's request or a
    teammate's pick in a session. It does not grant permission to clear wake marks.

    *admitted*, a teammate's admission, is asked with *still_live* at each grant write
    and in the worker that arms YOLO: False changes nothing and answers 403.

    *clears_wake_mark* is set only for the owner's own pick on this one chat, to the
    chat's foreign-write count when the pick began: a ``trust`` that took effect also
    clears *slot*'s job-wake mark, unless a foreign write came since.

    *ends_yolo* False leaves the gateway's YOLO on, for a mode chosen before it was turned
    on and written only now: the chat has that mode once YOLO ends.
    """
    if admitted is not None:
        fence, admitted_now = still_live, admitted
        still_live = lambda: admitted_now() and (fence is None or fence())  # noqa: E731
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

    note_mode_pick(state, slot, mode)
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
        ends_yolo
        and not request_app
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
        # re-indexing state._slots. A pick past its fence (a newer one, a teammate
        # whose access ended) ends nothing either.
        if still_live is not None and not still_live():
            return web.json_response(
                {
                    "ok": False,
                    "error": "the approval is no longer waiting",
                    "code": "approval_not_waiting",
                },
                status=409,
            )

        def _deactivate_if_still() -> bool:
            # Asked in the worker, right before the grant ends.
            if still_live is not None and not still_live():
                return False
            safety_override().deactivate("dashboard")
            return True

        from kiro_crew.dashboard.background_grant_end import ends_wait_for_pick

        with ends_wait_for_pick(mode):
            ended_yolo = await asyncio.to_thread(_deactivate_if_still)
        if not ended_yolo:
            return web.json_response(
                {
                    "ok": False,
                    "error": "the approval is no longer waiting",
                    "code": "approval_not_waiting",
                },
                status=409,
            )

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
    _deny_enabled: bool | None = None
    if mode == "yolo":
        # Each rule's stop as saved now, read in the same worker call that arms the
        # grant, so this request yields to the loop once, as before, and never
        # between the arm and the sweeps: a YOLO sweep answers an override card by
        # it (``_sweep_pending_approvals``).
        from kiro_crew.dashboard.deny_override import deny_override_enabled
        from kiro_crew.security import deny_scope as _deny_scope

        def _read_stops_then_arm() -> tuple[Callable[..., str], bool, Any]:
            stops, enabled = _deny_scope.rule_stops_now(), deny_override_enabled()
            if admitted is not None and not admitted():
                return stops, enabled, None
            return stops, enabled, safety_override().activate("dashboard")

        _stop_of, _deny_enabled, result = await asyncio.to_thread(_read_stops_then_arm)
        if result is None:
            from kiro_crew.dashboard.deny_override import teammate_access_ended

            return teammate_access_ended()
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
            ended = await _end_trust_scopes(_reads_sharing, audit_caller, still_live)
            # Asked again past that await: no yield between it and the writes
            # (the flags, the policy, then the creator-mode cascade).
            if not ended or (still_live is not None and not still_live()):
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
            ended = await _end_trust_scopes(list(state._slots.values()), audit_caller, still_live)
            if admitted is not None and not admitted():
                # After the last await, before every slot's flag.
                from kiro_crew.dashboard.deny_override import teammate_access_ended

                return teammate_access_ended()
            if not ended or (still_live is not None and not still_live()):
                # A grant it did not end keeps its slot's scope, so no flag moves.
                return web.json_response(
                    {
                        "ok": False,
                        "error": "the approval is no longer waiting",
                        "code": "approval_not_waiting",
                    },
                    status=409,
                )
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
            ended = await _end_trust_scopes(_revoked, audit_caller, still_live)
            # Asked again past that await, as the ``trust_reads`` branch does.
            if not ended or (still_live is not None and not still_live()):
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
            ended = await _end_trust_scopes(list(state._slots.values()), audit_caller, still_live)
            if admitted is not None and not admitted():
                # After the last await, before every slot's flag.
                from kiro_crew.dashboard.deny_override import teammate_access_ended

                return teammate_access_ended()
            if not ended or (still_live is not None and not still_live()):
                # A grant it did not end keeps its slot's scope, so no flag moves.
                return web.json_response(
                    {
                        "ok": False,
                        "error": "the approval is no longer waiting",
                        "code": "approval_not_waiting",
                    },
                    status=409,
                )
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
            may_raise=cascade and not request_app and not cron_creator and cascade_may_raise,
            audit_caller=audit_caller,
            root_carries_approve_for_me=False,
            only_from_trust=not cascade,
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
            from kiro_crew.dashboard.approval_posture import mode_answers_card, note_mode_answer
            from kiro_crew.dashboard.child_deny_override import sweep_yolo_override_cards
            from kiro_crew.dashboard.interaction_coordinator import is_override_record

            if mode == "yolo":
                # A sub-agent's deny-rule override card: a trust grant is not a
                # person's answer to it. Turning YOLO on answers it Allow once
                # when a live YOLO would have drawn no card for the call (the
                # decision on cards YOLO would not have drawn); the run judges it again.
                sweep_yolo_override_cards(
                    state,
                    lambda aid: _audit_yolo_override(audit_caller, aid),
                    stop_of=_stop_of,
                    enabled=_deny_enabled,
                )
            for aid in list(state._approval_futures):
                fut = state._approval_futures[aid]
                _record = state._pending_approvals.get(aid) or {}
                if is_override_record(_record):
                    continue
                if not mode_answers_card(_record, mode):
                    # A call only a person may approve (``person_ask``): a trust
                    # grant is not a person's answer to it.
                    continue
                if not fut.done():
                    note_mode_answer(state, aid, mode)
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
                            agent._approval_answered_by = mode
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
    # the slots it names, every slot for YOLO or an unnamed request. For YOLO that takes in
    # the chats a restart has not brought back: what they kept, and a press still on its way.
    if mode == "yolo":
        from kiro_crew.dashboard.chat_trust_restart import end_in_missing_chats

        end_in_missing_chats(state, frozenset({"approve_for_me"}))
    await end_approve_for_me(
        state,
        [slot] if slot is not None and mode != "yolo" else list(state._slots.values()),
        audit_caller("dashboard:mode"),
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
    written: set[str] = set()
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
        written.add(effective_session_key(slot))
    # A chat's session no slot holds now (one closing) stays unsynced: its stored "auto"
    # stays refused until its close revokes it (``yolo_lineage.note_closed``).
    chat_yolo.mark_synced(
        {key for key in ended if key in written or not key.startswith("dashboard:")}
    )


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
    from kiro_crew.aws_vend.state import note_answered_by
    from kiro_crew.dashboard.background_grant_end import note_denied_call
    from kiro_crew.dashboard.deny_override import (
        DENY_OVERRIDE_KEY_SHOWN_AS,
        DENY_OVERRIDE_META_KEY,
        DENY_OVERRIDE_ONCE,
        override_card_stop,
        slot_takes_chat_mode,
        turn_follows_chat_mode,
    )
    from kiro_crew.dashboard.grant_answers import (
        CARD_TURN_META_KEY,
        TRUST_ANSWERS_META_KEY,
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
            # A card YOLO would not have drawn: answered as YOLO would have, an
            # override card by Allow once (re-judged), and only while the turn still
            # follows the chat's mode (``grant_answering``).
            if _is_deny_override_card(slot, aid) and not (
                slot_takes_chat_mode(slot)
                and turn_follows_chat_mode(slot)
                and getattr(slot, "_turn_run_from_channel", False) is not True
            ):
                continue
            if _is_deny_override_card(slot, aid) and (
                stop_of is None
                or deny_scope.applies_in(
                    _stop := override_card_stop(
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
            if _is_deny_override_card(slot, aid):
                answer = DENY_OVERRIDE_ONCE
                _call = _get_pattern_from_pending(slot, aid, "tool_call_id")
                _rule = _get_pattern_from_pending(slot, aid, DENY_OVERRIDE_META_KEY)
                note_denied_call(slot, _call, _rule, _stop)
        elif (
            mode == "trust"
            and aid not in _elicitations
            and _get_pattern_from_pending(slot, aid, TRUST_ANSWERS_META_KEY)
        ):
            # A first use of an AWS identity, which Trust answers with no card.
            pass
        elif (
            aid in _elicitations
            or _is_deny_override_card(slot, aid)
            or _get_pattern_from_pending(slot, aid, web_ask_rule.CARD_META_KEY)
            or _get_pattern_from_pending(slot, aid, CARD_TURN_META_KEY)
        ):
            # A server's own question to the person, a security-rule override, a call
            # Trust asks about (a dangerous cloud command), a web call the
            # organisation asks a person about (``web_ask_rule``), or a call of a turn
            # that takes no auto-approval (a Dashboard card's turn): a trust tier is
            # not an answer to any of them, and the card stays open.
            continue
        if not fut.done():
            # Read while still pending: names the row the frame settles.
            _mid = slot.approval_instance(aid) or ""
            if _get_pattern_from_pending(slot, aid, "aws_first_use"):
                note_answered_by(_get_pattern_from_pending(slot, aid, "tool_call_id"), mode)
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
    only: frozenset[str] | None = None,
    only_from_trust: bool = False,
    root_carries_approve_for_me: bool = True,
) -> set[str]:
    """Hand *slot*'s new mode to the sessions it created, or to those *only* names.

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

    Approve for me goes by session key (``approve_for_me_lineage``): a lowering takes a
    worker's key out at once, and only an idle worker takes a raise, through its restart.
    *root_carries_approve_for_me* False is for a pick of another mode on *slot*, whose
    own key goes only after this walk.
    """
    from kiro_crew.dashboard import approve_for_me_lineage
    from kiro_crew.dashboard.approval_inheritance import plan_descendant_postures

    if only is None:
        from kiro_crew.dashboard import early_posture

        # A worker the startup restore has not built yet takes it at the end of the restore.
        early_posture.note_walk(state, slot.key, may_raise=may_raise, audit_caller=audit_caller)
    target_key = effective_session_key(slot)
    if may_raise:
        for _sharing in state._slots.values():
            if effective_session_key(_sharing) == target_key:
                _sharing._posture_inherited = False
    afm_keys = approve_for_me_lineage.walk_keys(
        state, slot, root_carries=root_carries_approve_for_me
    )
    plan = plan_descendant_postures(
        list(state._slots.values()), slot, may_raise=may_raise, approve_for_me=afm_keys
    )
    if only is not None:
        plan = [change for change in plan if change.slot.key in only]
    if only_from_trust:
        # Only the workers holding a Trust that *slot* does not carry, lowered now.
        plan = [change for change in plan if getattr(change.slot, "_trust", False) is True]
    trusted: set[str] = set()
    lowered = []
    # Approve for me: only an idle worker takes it, through its restart; a busy one, or one
    # whose creator did not take it here, keeps what it holds below Trust.
    raised: list[Any] = []
    kept: set[str] = set()
    written: list[str] = []
    cleared: set[str] = set()
    caller = audit_caller("dashboard:mode")
    # The latest walk from *slot* names who a raise still on its way lands under.
    slot._approve_for_me_walk_caller = caller
    for change in plan:
        key = effective_session_key(change.slot)
        targets = [s for s in state._slots.values() if effective_session_key(s) == key]
        afm = change.posture == "approve_for_me"
        keeps = afm and (
            str(getattr(change.slot, "_created_by", "") or "") in kept
            or approve_for_me_lineage.busy(state, change.slot)
        )
        if keeps:
            kept.add(change.slot.key)
        elif afm:
            raised.append(change.slot)
            if any(t._trust or t._trust_reads for t in targets):
                # Its Trust or Reads goes now: audited by the raise, landed or not.
                cleared.add(change.slot.key)
        elif approve_for_me_lineage.drop_key(state, change.slot):
            lowered.append(change.slot)
        lowers_trust = keeps and any(t._trust for t in targets)
        for _target in targets:
            _target._posture_inherited = True
            _target._trust_owner_set = False
            _target._trust_card_scoped = False
            if keeps:
                _target._trust = False  # a Trust above the mode still goes at once
                continue
            _target._trust = change.posture == "trust"
            _target._trust_reads = change.posture == "trust_reads"
        if change.posture == "trust":
            trusted.add(change.slot.key)
        if not afm:
            written.append(f"{change.slot.key}={change.posture}")
        elif lowers_trust:
            written.append(f"{change.slot.key}=normal")
    # A raise is audited when its restart lands (``approve_for_me_lineage.raise_idle``).
    approve_for_me_lineage.restart_soon(state, lowered, raised, slot, caller, cleared)
    if plan:
        # The stored policy a worker's sub-agents and channel cards read follows at once.
        sync_session_policies(state)
    if written:
        try:
            sel().log_api_access(
                caller=caller,
                operation="mode_change:inherited",
                outcome="changed",
                resources=",".join(written) + f"|from:{slot.key}",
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


def _is_deny_override_card(owner: Any, request_id: str) -> bool:
    """Whether *owner*'s pending card for *request_id* is a deny-rule override card."""
    return is_deny_override_card(owner.messages, request_id)


def _sweep_stale_permissions(slot: "_ChatSlot") -> None:
    """Mark unresolved permissions from prior turns as stale.

    Called once at turn-start, before the new user message is appended.
    Safe: if we're starting a new turn, any prior unresolved permission
    is definitionally orphaned — the LLM that requested it is gone.

    Note: if the same slot is open in multiple tabs, an in-flight pending
    approval in tab A may be marked stale by a turn-start in tab B. The
    failure mode is benign (user re-clicks approve); single-tab use is
    unaffected.
    """
    for msg in slot.messages:
        if msg.get("role") != "permission":
            continue
        try:
            cls = json.loads(msg.get("cls", "{}"))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(cls, dict):
            # Valid JSON but not an object (e.g. [], "x", 123, null) — cannot
            # carry a "resolved" key; skip rather than raise TypeError and
            # abort the whole sweep. Mirrors parse_cls_meta() in state_parts/transcript_rows.py.
            continue
        if "resolved" in cls:
            continue
        if slot.approval_instance(str(cls.get("request_id") or ""), msg):
            # Still open: its turn went on without the answer (``deferred_approvals``).
            continue
        cls["resolved"] = "stale"
        msg["cls"] = json.dumps(cls)
        slot._dirty = True
        sel().log_api_access(
            caller="gateway",
            operation="permission.resolve_stale",
            outcome="allowed",
            source="turn_start_sweep",
            resources=cls.get("request_id", ""),
        )
