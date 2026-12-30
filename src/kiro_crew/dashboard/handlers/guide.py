"""HTTP routes for gateway-owned UI guides (``kirocrew-guide``).

Two halves with deliberately different auth, like the agent-panel surface:

* **Agent half** (``/api/guide/agent/*``) is MCP-only and strict-internal: the
  whole prefix sits in ``server._STRICT_INTERNAL_API_PATHS``, and every handler
  re-asserts ``internal_auth`` itself because a ``local_only=False`` deployment
  reclassifies strict paths as mixed. The caller's slot is derived SOLELY from the
  verified ``X-Session-Key`` by walking the LIVE slot table
  (``session_control.caller_slot_key``) -- a surface-registry hit is not proof a
  tab is open, and no request field can name a slot. App callers, subagents,
  unattended (cron/workflow) tabs and a key with no live slot are refused.

* **Browser half** (``/api/guide/pending|claim|progress|heartbeat|cancel|dismiss|
  replay|refuse|replan|observe``) is
  cookie-authed and OWNER-only (``require_owner_dashboard_request``, which also
  refuses app tokens). It reports what a tab observed; it can never complete a
  mutation step.

Mutation steps complete through :func:`run_guided_crewmate_create`, a narrow post-success
hook the existing owner-only ``POST /api/agents`` route is wrapped in: the tab
names the guide in ``X-Guide-Id`` / ``X-Guide-Tab`` / ``X-Guide-Revision``, the
hook associates the request BEFORE the handler runs, and advances the guide only
from the identity THAT handler returned on success. Nothing the client says about
success is read.

``guide_update`` and ``guide_observe`` WebSocket frames go to owner sockets only.
A live observation (``POST /api/guide/agent/observe`` asking, the tab answering
on ``POST /api/guide/observe``) is the bounded channel of
:mod:`kiro_crew.dashboard.guide_observe`: ids and enum states, one tab, never
stored.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew import guide_catalog
from kiro_crew.apps.manifest_names import app_name_error
from kiro_crew.dashboard import chat_cards, full_chat_waits
from kiro_crew.dashboard.guide_observe import MAX_PREDICATES as MAX_OBSERVE_PREDICATES
from kiro_crew.dashboard.guide_observe import MAX_SCOPES as MAX_OBSERVE_SCOPES
from kiro_crew.dashboard.guide_observe import MAX_TARGETS as MAX_OBSERVE_TARGETS
from kiro_crew.dashboard.guide_observe import (
    NOT_OBSERVED,
    OBSERVE_WAIT_SECONDS,
    REASON_NO_TAB,
    REASON_STALE_TAB,
    observation_hub_for,
)
from kiro_crew.dashboard.guide_runs import GuideError, GuideStore, guide_store_for
from kiro_crew.dashboard.handlers import guide_channel_origin
from kiro_crew.dashboard.handlers.guide_link import api_guide_open
from kiro_crew.dashboard.handlers.guide_turn_origin import (
    CARD_RAISING_OPERATIONS,
    REQ_PERSON_REQUEST,
    turn_carries_a_persons_request,
)
from kiro_crew.guide_app_show import (
    AppActionRefused,
    check_app_session_actions,
    declared_targets,
    enabled_app_targets,
)
from kiro_crew.guide_catalog import ACTION_APP_SHOW
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

WS_GUIDE_UPDATE = "guide_update"
#: Owner-only frame asking ONE tab (by ``tab_id``) for a live observation.
WS_GUIDE_OBSERVE = "guide_observe"

HEADER_GUIDE_ID = "X-Guide-Id"
HEADER_GUIDE_TAB = "X-Guide-Tab"
HEADER_GUIDE_REVISION = "X-Guide-Revision"

KIND_CREWMATE_CREATE = guide_catalog.ACTION_CREWMATE_CREATE

_SLOT_QUERY_MAX = 256


def _audit(caller: str, operation: str, outcome: str, error: str = "") -> None:
    try:
        sel().log_api_access(
            caller=caller or "unknown",
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources="/api/guide",
            error=error,
        )
    except Exception:  # pragma: no cover - an audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _refusal(exc: GuideError) -> web.Response:
    status = exc.status if exc.status in (400, 403, 404, 409, 429) else 400
    return web.json_response({"error": exc.message, "code": exc.code}, status=status)


def _deny(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _store(request: web.Request) -> GuideStore:
    return guide_store_for(request.app["state"])


async def _broadcast(state: Any, guide: dict[str, Any]) -> int:
    # Every public change of a guide passes here, so this is where its row in the
    # conversation learns the new status (and the crew log the outcome).
    await chat_cards.load_conversation_window(state, guide)
    chat_cards.record_guide_status(state, guide)
    # The slot list's ``needs_full_chat`` reads the store this change just moved.
    full_chat_waits.push_slot_list(state)
    deliver = getattr(state, "deliver_ws_owners", None)
    if deliver is None:
        return 0
    try:
        return int(await deliver(WS_GUIDE_UPDATE, {"guide": guide}))
    except Exception:
        logger.debug("guide_update delivery failed", exc_info=True)
        return 0


async def _broadcast_swept(request: web.Request) -> None:
    """Deliver any expiry / lease lapse a sweep observed before this request acts."""
    state = request.app["state"]
    store = _store(request)
    retired = store.retire_closed_slots(lambda key: state.get_slot(key) is not None)
    for guide in retired + store.sweep():
        await _broadcast(state, guide)


async def _catalogs_ready() -> None:
    """Load the packaged guide catalogs off the event loop (``warm_catalogs``).

    Validation and observation read them synchronously; warmed here, those
    reads are cache hits, so a cold first call never parses the UI index on
    the gateway loop.
    """
    await asyncio.to_thread(guide_catalog.warm_catalogs)


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise GuideError(400, "invalid_json", "invalid JSON body") from None
    if not isinstance(body, dict):
        raise GuideError(400, "invalid_body", "body must be a JSON object")
    return body


# ── agent half ──


#: Operations that put something in front of the person, or change what they
#: see, on their word: only a turn they sent may. ``member.update_self`` is a
#: crewmate taking the name, description or face the user just gave it, and
#: ``member.propose_self`` a crewmate asking the user for more through a card
#: (:mod:`handlers.member_self`), so a wake or the hidden welcome kickoff cannot
#: pick either.
#:
#: ``guide.start`` is not here: a guide offer is a card that does nothing until
#: the person presses Start, and a guide only points, so any turn in a live
#: dashboard slot may offer one. A conversation holds at most one live guide
#: (``GuideStore.start_superseding`` replaces the unfinished one), so a wake that
#: offers again replaces its own card instead of adding another.
_USER_TURN_OPERATIONS = frozenset(
    {
        "guide.observe",
        "cards.propose",
        "member.update_self",
        "member.propose_self",
        # ``restyle_as_owner`` (handlers.member_restyle): the owner's writing style
        # reaches only a turn the owner sent, and never a Bot's own wake.
        "member.restyle",
        # ``request_server`` (handlers.template_server_request): a card in front of
        # the person, so only their own turn raises it -- never a patrol or a wake.
        "cards.request_server",
        # ``propose_hook`` (handlers.request_hook): the same, for a hook card.
        "cards.request_hook",
        # The crew-scoped session reads (``handlers_instances_crew_reads``) disclose
        # another crew's transcripts with the owner's credential, so they take the
        # user-turn bar here and add their own owner-sent arm on top of it.
        "instances.crew_search",
        "instances.crew_list",
        "instances.crew_read",
    }
)


#: Request mark :func:`_resolve_agent_caller` sets when it admitted a turn the
#: user did not send, because it runs in the calling crewmate's own thread.
REQ_OWN_GOAL_TURN = "own_goal_turn"

#: Request mark :func:`_resolve_agent_caller` sets with :data:`REQ_OWN_GOAL_TURN`:
#: True only when that turn is one of the crewmate's own check-ins (the Heartbeat,
#: a daily, weekly or monthly check-in: ``slot._turn_goal_checkin``) and no text
#: was steered into it, the owner's included: every steer clears that mark
#: (``chat_delivery.steer_into_running_turn``).
REQ_CHECKIN_TURN = "goal_checkin_turn"

#: Request mark :func:`_resolve_agent_caller` sets, with *app_session*, to the app
#: whose own session is calling (its live slot carries that app's name), or ``""``.
REQ_CALLER_APP = "guide_caller_app"

#: Request mark :func:`_resolve_agent_caller` sets to whether the running turn is
#: one the person sent, read where it checked the turn (not after the route's
#: later awaits, by which time another turn may run in the slot).
REQ_USER_SENT = "guide_user_sent"


def _is_crewmate_thread(slot: Any) -> bool:
    """Whether *slot* is a crewmate's own pinned thread (its DM slot)."""
    from kiro_crew import members as members_mod

    agent = getattr(slot, "agent", "")
    return (
        getattr(slot, "mode", "") == members_mod.DM_SLOT_MODE
        and isinstance(agent, str)
        and bool(agent)
    )


async def _resolve_agent_caller(
    request: web.Request, operation: str, *, own_goal: bool = False, app_session: bool = False
) -> tuple[str, str]:
    """The verified caller's ``(slot_key, session_key)``. Raises :class:`GuideError`.

    The session the request names must be one the transport attests
    (:func:`kiro_crew.member_memory_auth.session_key_is_attested`): the shared
    internal secret alone is any local process's word, so it could name another
    crewmate's live turn.
    Admits only a tool call made by a turn running in the caller's dashboard
    slot that did not come from a messaging channel. A channel-born
    conversation is mirrored into a dashboard slot, so finding a live slot
    proves nothing about who is asking; the turn's own opener provenance
    (``_turn_channel_origin``) and any channel steer admitted into it
    (``_turn_channel_narrowed``) are what the gateway recorded when the turn
    started; one exception is :mod:`guide_channel_origin`'s, the change-card
    operations of a turn the owner's own channel message opened (in the slot, or
    on the Slack or Discord conversation's own session the slot mirrors). An operation
    that puts a change card in front of the person, asks
    the person's tab what it shows (an observation, which a timeout turns into a
    change to their running guide) or changes the calling crewmate's own record
    (:data:`_USER_TURN_OPERATIONS`) also needs the turn to be one the person sent (``_turn_user_sent``): a loop wake, a cron or app
    injection, a ``session_send`` and a sub-agent completion are refused with
    403 ``not_user_turn``, and so is a user's turn once any text that is not the
    user's was steered into it (``chat_delivery.steer_into_running_turn``).
    One gateway turn is admitted for the operations that raise a card
    (``guide_turn_origin.CARD_RAISING_OPERATIONS``): the turn that continues a
    card a person's request raised in this chat, so it may raise the next one; the
    request is marked :data:`~guide_turn_origin.REQ_PERSON_REQUEST` either way.

    *own_goal* lets one caller (``member.propose_self``) also admit a turn
    the user did not send when it runs in the crewmate's own thread (a check-in,
    a sub-agent's result coming back, a goal-setup nudge): a card only proposes
    and the user's button decides, so the crewmate may put its own goal,
    milestones and check-ins in front of the user whenever its work calls for
    it. It then marks the request (:data:`REQ_OWN_GOAL_TURN`) so the route keeps
    that turn to those cards.

    *app_session* (passed only by the guide routes an app's own session may use)
    admits an app's agent: the app claim the transport derived from the calling
    session (``request["app"]``) must name the app whose live slot it is
    (``slot._app``), and the request is marked :data:`REQ_CALLER_APP` with that
    name, so the route can keep the app to the actions it may start
    (``guide_app_show.check_app_session_actions``). Without it, or when the
    two names differ, an app is refused as before (``app_caller`` /
    ``app_scoped_caller``).
    """
    from kiro_crew.dashboard.handlers._shared import _read_session_key
    from kiro_crew.dashboard.session_control import (
        UNATTENDED_SLOT_PREFIXES,
        caller_slot_key,
    )

    sk = _read_session_key(request)
    if request.get("internal_auth") is not True:
        _audit(sk, operation, "denied", "internal secret required")
        raise GuideError(403, "internal_secret_required", "forbidden")
    app_name = str(request.get("app", "") or "")
    if app_name and not app_session:
        _audit(app_name, operation, "denied", "app callers cannot start guides")
        raise GuideError(403, "app_caller", "apps cannot guide the dashboard user")
    if not sk:
        _audit("anonymous", operation, "denied", "missing session key")
        raise GuideError(400, "missing_session_key", "missing X-Session-Key")
    if sk.startswith("subagent:"):
        _audit(sk, operation, "denied", "subagent caller")
        raise GuideError(
            403,
            "subagent_caller",
            "a subagent has no dashboard tab of its own; guide from the parent session",
        )
    from kiro_crew.member_memory_auth import session_key_is_attested

    if not await asyncio.to_thread(session_key_is_attested, request, sk):
        _audit(sk, operation, "denied", "unattested session")
        raise GuideError(403, "unattested_caller", "this session could not be verified")
    state = request.app["state"]
    slot_key = caller_slot_key(state, sk)
    slot = state.get_slot(slot_key) if slot_key else None
    if (not slot_key or slot is None) and await guide_channel_origin.surface_for_lease_turn(
        state, sk, operation
    ):
        # The owner's own channel turn on a conversation with no slot yet.
        slot_key = caller_slot_key(state, sk)
        slot = state.get_slot(slot_key) if slot_key else None
    if not slot_key or slot is None:
        _audit(sk, operation, "denied", "no live slot")
        raise GuideError(
            409,
            "no_live_slot",
            "this session is not open in a dashboard tab, so there is no one to guide",
        )
    slot_app = str(getattr(slot, "_app", "") or "")
    if app_name and app_name != slot_app:
        # An app claim on a session the app does not own (a token caller, or a
        # cron, subagent or workflow of the app with no live slot of its own).
        _audit(app_name, operation, "denied", "app does not own this session")
        raise GuideError(403, "app_caller", "apps cannot guide the dashboard user")
    if slot_app and (not app_session or app_name != slot_app):
        _audit(sk, operation, "denied", "app-scoped slot")
        raise GuideError(403, "app_scoped_caller", "app-scoped sessions cannot start guides")
    request[REQ_CALLER_APP] = slot_app
    request[REQ_USER_SENT] = getattr(slot, "_turn_user_sent", False) is True
    request[REQ_PERSON_REQUEST] = request[REQ_USER_SENT]
    if slot_key.startswith(UNATTENDED_SLOT_PREFIXES):
        _audit(sk, operation, "denied", "unattended slot")
        raise GuideError(403, "unattended_caller", "scheduled runs cannot start guides")
    if not slot.turn_running:
        # The call came from a turn that is not this slot's: a channel's own
        # session answering a message the dashboard merely mirrors. The owner's own
        # Slack or Discord message may still raise a change card there.
        refused_lease = await guide_channel_origin.lease_refusal(slot, operation)
        if refused_lease is None:
            return slot_key, sk
        _audit(sk, operation, "denied", refused_lease[2])
        raise GuideError(refused_lease[0], refused_lease[1], refused_lease[3])
    if getattr(slot, "_turn_channel_origin", False) or getattr(
        slot, "_turn_channel_narrowed", False
    ):
        # The owner's own channel message may raise a change card there.
        refused = await guide_channel_origin.refusal(slot, operation)
        if refused is None:
            return slot_key, sk
        _audit(sk, operation, "denied", refused[1])
        raise GuideError(403, refused[0], refused[2])
    if operation in _USER_TURN_OPERATIONS and getattr(slot, "_turn_user_sent", False) is not True:
        if operation in CARD_RAISING_OPERATIONS and await turn_carries_a_persons_request(
            state, slot
        ):
            # The gateway's turn after a press, continuing the card a person asked for:
            # it may raise the next card, and only that (``guide_turn_origin``).
            request[REQ_PERSON_REQUEST] = True
            return slot_key, sk
        if own_goal and _is_crewmate_thread(slot):
            request[REQ_OWN_GOAL_TURN] = True
            request[REQ_CHECKIN_TURN] = (
                getattr(slot, "_turn_goal_checkin", False) is True
                and getattr(slot, "_turn_foreign_steered", False) is not True
                and getattr(slot, "_turn_channel_narrowed", False) is not True
            )
            return slot_key, sk
        _audit(sk, operation, "denied", "not a user turn")
        raise GuideError(
            403,
            "not_user_turn",
            "only a message the user sent in the dashboard can start this",
        )
    return slot_key, sk


def _app_show_apps(actions: object) -> set[str]:
    """The well-formed app names *actions*' ``app.show`` items name; the catalog refuses the rest."""
    names: set[str] = set()
    for item in actions[: guide_catalog.MAX_ACTIONS] if isinstance(actions, list) else []:
        if not isinstance(item, dict):
            continue
        params = item.get("params")
        app = params.get("app") if isinstance(params, dict) else None
        if item.get("id") == ACTION_APP_SHOW and isinstance(app, str) and not app_name_error(app):
            names.add(app)
    return names


async def _app_target_fields(request: web.Request) -> dict[str, Any]:
    """The declared app targets ``find_ui`` may offer this caller, for a language or observe answer.

    An app's own session gets ``app`` and its own app's targets. The person's
    session gets every enabled app's (``guide_app_show.enabled_app_targets``),
    with ``app`` empty, or nothing when no enabled app declares one. Each row is ``{"app", "id", "label", "page"}``, and
    ``app_targets_truncated`` says the person's rows stopped at the cap.
    """
    app = str(request.get(REQ_CALLER_APP) or "")
    if app:
        declared = await asyncio.to_thread(declared_targets, app)
        rows = [{"app": app, "id": k, **v} for k, v in sorted((declared or {}).items())]
        return {"app": app, "app_targets": rows}
    rows, truncated = await asyncio.to_thread(enabled_app_targets)
    if not rows:
        return {}
    out: dict[str, Any] = {"app": "", "app_targets": rows}
    if truncated:
        out["app_targets_truncated"] = True
    return out


async def api_guide_agent_actions(request: web.Request) -> web.Response:
    """GET /api/guide/agent/actions — the registered action catalog."""
    try:
        await _resolve_agent_caller(request, "guide.actions", app_session=True)
    except GuideError as exc:
        return _refusal(exc)
    await _catalogs_ready()
    return web.json_response({"actions": guide_catalog.list_actions()})


async def api_guide_agent_start(request: web.Request) -> web.Response:
    """POST /api/guide/agent/start — offer a guide in the caller's own tab.

    Body: ``{"actions": [{"id", "params", "note"?}, ...], "intro"?}``. No slot,
    session or tab field is read. The agent's ``intro``/``note`` text is checked
    by ``guide_catalog.clean_guide_text`` and never logged. Returns the Guide
    plus ``delivered_clients`` (0 means queued: the
    offer is held for ``GET /api/guide/pending``, not shown) and ``superseded``
    (the ids of this conversation's unfinished guides the offer replaced).

    Any turn running in the caller's live dashboard slot may offer one, the
    person's or not: the offer does nothing until they press Start. A turn the
    person did not send may only replace a guide that is still an offer: one
    they started is ``409 guide_in_progress``. Nothing a guide carries takes
    effect without the person's press: ``crewmate.create`` only opens the New
    Bot form with the fields filled in, its step says the assistant filled
    them, and the Bot is created only by their own Create
    (:func:`run_guided_crewmate_create`). An app's own session may offer ``ui.show``,
    ``ui.find`` and ``app.show`` for its own app
    (``guide_app_show.check_app_session_actions``); the person's own session may
    offer ``app.show`` for any enabled app, checked against the targets that
    app declares.
    """
    try:
        slot_key, sk = await _resolve_agent_caller(request, "guide.start", app_session=True)
        body = await _json_body(request)
        await _catalogs_ready()
        unknown = sorted(set(body) - {"actions", "intro"})
        if unknown:
            raise GuideError(400, "invalid_body", f"unknown field '{unknown[0][:64]}'")
        caller_app = str(request.get(REQ_CALLER_APP) or "")
        actions = body.get("actions")
        try:
            check_app_session_actions(actions, caller_app)
        except AppActionRefused as exc:
            _audit(sk, "guide.start", "denied", exc.code)
            raise GuideError(403, exc.code, exc.message) from None
        user_sent = request.get(REQ_USER_SENT) is True
        # An app's session validates against its own targets only, so no other
        # app's can validate; the person's session reads each app it names.
        named = {caller_app} if caller_app else _app_show_apps(actions)
        read = await asyncio.to_thread(lambda: {n: declared_targets(n) for n in named})
        app_targets = read.get

        await _broadcast_swept(request)
        guide, superseded = _store(request).start_superseding(
            slot_key=slot_key,
            session_key=sk,
            actions=actions,
            intro=body.get("intro"),
            app_targets=app_targets,
            replace_started=user_sent,
        )
    except GuideError as exc:
        return _refusal(exc)
    state = request.app["state"]
    # The replaced guide's row settles first, then the new offer's row lands at
    # this point of the transcript, before the frame that makes it live.
    for old in superseded:
        await _broadcast(state, old)
    await chat_cards.load_conversation_window(state, guide)
    chat_cards.record_guide_offered(state, guide)
    delivered = await _broadcast(state, guide)
    _audit(sk, "guide.start", "ok")
    return web.json_response(
        {
            **guide,
            "delivered_clients": delivered,
            "superseded": [g["guide_id"] for g in superseded],
        }
    )


async def api_guide_agent_status(request: web.Request) -> web.Response:
    """GET /api/guide/agent/status[?guide_id=] — the caller's own guide."""
    try:
        slot_key, _sk = await _resolve_agent_caller(request, "guide.status", app_session=True)
        await _broadcast_swept(request)
        guide = _store(request).status_for_caller(
            slot_key=slot_key, guide_id=request.query.get("guide_id") or None
        )
    except GuideError as exc:
        return _refusal(exc)
    return web.json_response(guide)


async def api_guide_agent_cancel(request: web.Request) -> web.Response:
    """POST /api/guide/agent/cancel — retire the caller's own guide."""
    try:
        slot_key, sk = await _resolve_agent_caller(request, "guide.cancel", app_session=True)
        body = await _json_body(request)
        await _broadcast_swept(request)
        guide = _store(request).cancel_by_caller(
            slot_key=slot_key,
            guide_id=body.get("guide_id"),
            user_sent=request.get(REQ_USER_SENT) is True,
        )
    except GuideError as exc:
        return _refusal(exc)
    await _broadcast(request.app["state"], guide)
    _audit(sk, "guide.cancel", "ok")
    return web.json_response(guide)


async def api_guide_agent_observe(request: web.Request) -> web.Response:
    """POST /api/guide/agent/observe — ask the caller's tab what it shows now.

    Body: ``{"targets": [<curated location id>, ...]}`` (at most
    ``guide_observe.MAX_TARGETS``, each in this build's manifest). The reveal
    scopes those targets' plans use, and the runtime predicates their steps
    carry, are asked for too. Asked of the running
    guide's owner tab, else of the tab that sent this slot's latest message,
    and answered within ``guide_observe.OBSERVE_WAIT_SECONDS``: an
    ``observed`` result with one enum status per id, or ``not_observed`` with
    a ``reason`` (``no_tab``, ``stale_tab``, ``build_mismatch``). Never blocks
    longer, never stores the answer. Every answer also carries ``ui_lang``, the
    language the caller's dashboard shows (as ``GET /api/guide/agent/language``
    reads it) and the app targets that route returns, so a search needs one
    round trip, not two. Only a turn the
    person sent may ask: an observation goes to their tab, and its timeout
    marks their running guide's tab stale.
    """
    try:
        slot_key, sk = await _resolve_agent_caller(request, "guide.observe")
        body = await _json_body(request)
        await _catalogs_ready()
        targets, scopes, predicates = _observe_ids(body)
    except GuideError as exc:
        return _refusal(exc)
    state = request.app["state"]
    ui_lang, _source = caller_ui_locale(state, slot_key)
    apps = await _app_target_fields(request)

    def not_observed(reason: str) -> web.Response:
        _audit(sk, "guide.observe", "not_observed", reason)
        return web.json_response(
            {"status": NOT_OBSERVED, "reason": reason, "ui_lang": ui_lang, **apps}
        )

    manifest = guide_catalog.ui_build_manifest()
    owned = _store(request).owner_tab_for_slot(slot_key)
    hub = observation_hub_for(state)
    tab = owned[1] if owned else hub.sender_for(slot_key)
    if not tab or not manifest.build_digest:
        return not_observed(REASON_NO_TAB)
    # An auto location is observed through its one stamped render site: the
    # tab is asked for the site id and the answer is named back by location id.
    wire = tuple(manifest.auto_sites.get(t, t) for t in targets)
    back = {w: t for w, t in zip(wire, targets)}
    try:
        pending = hub.begin(
            tab_id=tab,
            targets=wire,
            scopes=scopes,
            build_digest=manifest.build_digest,
            predicates=predicates,
        )
    except GuideError as exc:
        return _refusal(exc)
    try:
        delivered = await _deliver_observe_request(state, pending)
        if delivered == 0:
            return not_observed(REASON_NO_TAB)
        try:
            result = await asyncio.wait_for(
                asyncio.shield(pending.future), timeout=OBSERVE_WAIT_SECONDS
            )
        except asyncio.TimeoutError:
            if owned:
                noted = _store(request).note_stale_tab(owned[0])
                if noted is not None:
                    await _broadcast(state, noted)
            return not_observed(REASON_STALE_TAB)
    finally:
        hub.end(pending.request_id)
    if isinstance(result, dict) and result.get("status") != "observed":
        _audit(sk, "guide.observe", "not_observed", str(result.get("reason") or "")[:64])
    else:
        _audit(sk, "guide.observe", "ok")
    if isinstance(result, dict) and isinstance(result.get("targets"), list):
        renamed: list[Any] = []
        for t in result["targets"]:
            tid = t.get("id") if isinstance(t, dict) else None
            renamed.append({**t, "id": back.get(tid, tid)} if isinstance(tid, str) else t)
        result = {**result, "targets": renamed}
    if isinstance(result, dict):
        result = {**result, "ui_lang": ui_lang, **apps}
    return web.json_response(result)


#: ``source`` of :func:`api_guide_agent_language`'s answer.
UI_LOCALE_FROM_TAB = "tab"
UI_LOCALE_FROM_SETTING = "setting"
UI_LOCALE_UNKNOWN = "unknown"


def caller_ui_locale(state: Any, slot_key: str) -> tuple[str, str]:
    """``(tag, source)``: the language the caller's dashboard tab renders.

    The tab that sent this slot's latest message said so in ``X-UI-Lang``
    (``tab``); otherwise the configured ``dashboard.language`` (``setting``);
    otherwise ``("", "unknown")``: the dashboard follows the browser and no tab
    has said which language that is. Either tag names a shipped catalog.
    """
    tag = observation_hub_for(state).ui_lang_for(slot_key)
    if tag:
        return tag, UI_LOCALE_FROM_TAB
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.context import ui_language_tag

        configured = ui_language_tag(KiroCrewConfig.load())
    except Exception:
        configured = ""
    if configured:
        return configured, UI_LOCALE_FROM_SETTING
    return "", UI_LOCALE_UNKNOWN


async def api_guide_agent_language(request: web.Request) -> web.Response:
    """GET /api/guide/agent/language — which language the caller's dashboard shows.

    ``{"ui_lang": <shipped tag or "">, "source": "tab"|"setting"|"unknown"}``
    (:func:`caller_ui_locale`). ``find_ui`` asks it once per call so the labels
    it returns are spelled as the user's screen spells them, whatever language
    the conversation is in. Read-only, and nothing else about the tab crosses.

    The answer also carries the declared app targets ``find_ui`` may offer
    (:func:`_app_target_fields`): an app's own session gets its own app's, the
    person's session every enabled app's. An app's session reaches this route on every search: its live
    observation (``guide.observe``) is refused, so ``find_ui`` always falls
    back to asking the language here.
    """
    try:
        slot_key, _sk = await _resolve_agent_caller(request, "guide.language", app_session=True)
    except GuideError as exc:
        return _refusal(exc)
    tag, source = caller_ui_locale(request.app["state"], slot_key)
    out: dict[str, Any] = {"ui_lang": tag, "source": source}
    out.update(await _app_target_fields(request))
    return web.json_response(out)


def _observe_ids(
    body: dict[str, Any],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Validate an observe request's ids against this build's manifest.

    Returns the targets, then the reveal scopes and the runtime predicates
    their plans use (bounded, derived from the manifest, never from the body).
    """
    unknown = sorted(set(body) - {"targets"})
    if unknown:
        raise GuideError(400, "invalid_body", f"unknown field '{unknown[0][:64]}'")
    raw = body.get("targets")
    if not isinstance(raw, list) or not raw:
        raise GuideError(400, "invalid_targets", "targets must be a non-empty list")
    if len(raw) > MAX_OBSERVE_TARGETS:
        raise GuideError(400, "too_many_targets", f"at most {MAX_OBSERVE_TARGETS} targets")
    manifest = guide_catalog.ui_build_manifest()
    seen: list[str] = []
    for item in raw:
        # A curated location, or an auto one the auto tier made pointable
        # (only those have a stamped site a tab can find).
        if not isinstance(item, str) or (
            item not in manifest.observable and item not in manifest.auto_sites
        ):
            raise GuideError(400, "unknown_target", "a target is not an observable location id")
        if item not in seen:
            seen.append(item)
    scopes = sorted({s for t in seen for s in manifest.plan_scopes.get(t, ())})
    predicates = sorted({x for t in seen for x in manifest.plan_predicates.get(t, ())})
    return (
        tuple(seen),
        tuple(scopes[:MAX_OBSERVE_SCOPES]),
        tuple(predicates[:MAX_OBSERVE_PREDICATES]),
    )


async def _deliver_observe_request(state: Any, pending: Any) -> int:
    deliver = getattr(state, "deliver_ws_owners", None)
    if deliver is None:
        return 0
    try:
        return int(
            await deliver(
                WS_GUIDE_OBSERVE,
                {
                    "request_id": pending.request_id,
                    "tab_id": pending.tab_id,
                    "targets": list(pending.targets),
                    "scopes": list(pending.scopes),
                    "predicates": list(pending.predicates),
                },
            )
        )
    except Exception:
        logger.debug("guide_observe delivery failed", exc_info=True)
        return 0


# ── browser half ──


async def api_guide_pending(request: web.Request) -> web.Response:
    """GET /api/guide/pending[?slot=] — rehydrate guides after a reload.

    Live guides, plus each slot's newest recently ended one that was not
    dismissed, so the slot's chat keeps its result line across a reload.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "guide.pending")
    if denied is not None:
        return denied
    slot = request.query.get("slot") or None
    if slot is not None and len(slot) > _SLOT_QUERY_MAX:
        return _deny(400, "invalid_slot", "slot is too long")
    await _broadcast_swept(request)
    return web.json_response({"guides": _store(request).pending(slot)})


def _browser_route(
    operation: str, act: Callable[[GuideStore, dict[str, Any]], dict[str, Any]]
) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def _route(request: web.Request) -> web.Response:
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        denied = await require_owner_dashboard_request(request, operation)
        if denied is not None:
            return denied
        try:
            body = await _json_body(request)
            await _catalogs_ready()
            await _broadcast_swept(request)
            guide = act(_store(request), body)
        except GuideError as exc:
            return _refusal(exc)
        await _broadcast(request.app["state"], guide)
        return web.json_response(guide)

    _route.__name__ = f"api_{operation.replace('.', '_')}"
    return _route


api_guide_claim = _browser_route(
    "guide.claim",
    lambda store, b: store.claim(
        guide_id=b.get("guide_id"),
        tab_id=b.get("tab_id"),
        revision=b.get("revision"),
        take_over=b.get("take_over", False),
        placements=b.get("placements"),
    ),
)
api_guide_progress = _browser_route(
    "guide.progress",
    lambda store, b: store.progress(
        guide_id=b.get("guide_id"),
        tab_id=b.get("tab_id"),
        revision=b.get("revision"),
        action_index=b.get("action_index"),
        step_index=b.get("step_index"),
        outcome=b.get("outcome"),
        resume_step_index=b.get("resume_step_index"),
        detail=b.get("detail"),
        step_id=b.get("step_id"),
        resume_step_id=b.get("resume_step_id"),
        find=b.get("find"),
    ),
)
api_guide_heartbeat = _browser_route(
    "guide.heartbeat",
    lambda store, b: store.heartbeat(
        guide_id=b.get("guide_id"), tab_id=b.get("tab_id"), revision=b.get("revision")
    ),
)
api_guide_cancel = _browser_route(
    "guide.cancel_by_user",
    lambda store, b: store.cancel_by_tab(
        guide_id=b.get("guide_id"),
        tab_id=b.get("tab_id"),
        revision=b.get("revision"),
        reason=b.get("reason"),
    ),
)
#: Hides an ended guide's result line in every tab. Changes nothing else.
api_guide_dismiss = _browser_route(
    "guide.dismiss",
    lambda store, b: store.dismiss(guide_id=b.get("guide_id")),
)


#: A tab could not show the guide at all (``build_mismatch``). Only the
#: guide's reason moves; nothing is cancelled or advanced.
api_guide_refuse = _browser_route(
    "guide.refuse",
    lambda store, b: store.refuse(
        guide_id=b.get("guide_id"),
        tab_id=b.get("tab_id"),
        revision=b.get("revision"),
        reason=b.get("reason"),
    ),
)


#: Offers a completed show-me guide again from its first step (Show again).
api_guide_replay = _browser_route(
    "guide.replay",
    lambda store, b: store.replay(guide_id=b.get("guide_id"), revision=b.get("revision")),
)


#: The owning tab's viewport class changed: walk the current ``ui.show``
#: action by its new placement, only at a step boundary both share.
api_guide_replan = _browser_route(
    "guide.replan",
    lambda store, b: store.replan(
        guide_id=b.get("guide_id"),
        tab_id=b.get("tab_id"),
        revision=b.get("revision"),
        action_index=b.get("action_index"),
        placement=b.get("placement"),
    ),
)


async def api_guide_observe(request: web.Request) -> web.Response:
    """POST /api/guide/observe — one tab's reply to a ``guide_observe`` frame.

    Owner-only like every browser route. The body is validated field by field
    (:meth:`ObservationHub.deliver`): exactly the ids asked, enum states and
    booleans only, so no page text can ride along. Nothing is stored.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "guide.observe_reply")
    if denied is not None:
        return denied
    try:
        body = await _json_body(request)
        observation_hub_for(request.app["state"]).deliver(body)
    except GuideError as exc:
        return _refusal(exc)
    return web.json_response({"ok": True})


# ── mutation-step completion hook ──


def _response_json(resp: web.StreamResponse) -> dict[str, Any] | None:
    if not isinstance(resp, web.Response) or resp.status != 200:
        return None
    body = resp.body
    if not isinstance(body, (bytes, bytearray)):
        return None
    try:
        data = json.loads(bytes(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


async def _crewmate_evidence(resp: web.StreamResponse) -> dict[str, Any] | None:
    data = _response_json(resp)
    if not data or data.get("ok") is not True:
        return None
    member_id, name = data.get("member_id"), data.get("name")
    if not isinstance(member_id, str) or not member_id or not isinstance(name, str):
        return None
    return {"member_id": member_id, "name": name}


async def run_guided_crewmate_create(
    request: web.Request,
    impl: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Run the owner's ``POST /api/agents``, and credit a waiting guide on success.

    Without ``X-Guide-Id`` this is exactly ``impl(request)``. With it, the guide is
    associated BEFORE the handler runs (only for the dashboard owner, and only when
    the guide is on its ``crewmate.create`` step, owned by the named tab, at the
    named revision), and advanced afterwards only from the handler's own success
    response naming the created member.
    The handler's response is always returned unchanged: a guide never blocks,
    alters or fakes the save.
    """
    guide_id = request.headers.get(HEADER_GUIDE_ID)
    if not guide_id:
        return await impl(request)
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    state = request.app["state"]
    store = guide_store_for(state)
    token: str | None = None
    if is_owner_dashboard_request(request):
        token = store.begin_commit(
            guide_id=guide_id,
            tab_id=request.headers.get(HEADER_GUIDE_TAB),
            revision=request.headers.get(HEADER_GUIDE_REVISION),
            kind=KIND_CREWMATE_CREATE,
        )
    try:
        resp = await impl(request)
    except BaseException:
        store.abort_commit(token)
        raise
    if token is None:
        return resp
    try:
        evidence = await _crewmate_evidence(resp)
    except Exception:
        logger.debug("guide evidence extraction failed", exc_info=True)
        evidence = None
    if evidence is None:
        store.abort_commit(token)
        return resp
    for retired in store.retire_closed_slots(lambda key: state.get_slot(key) is not None):
        await _broadcast(state, retired)
    guide = store.finish_commit(token, evidence)
    if guide is not None:
        await _broadcast(state, guide)
    return resp


def register_guide_routes(app: web.Application) -> None:
    """Mount both halves. The agent half's prefix must stay strict-internal."""
    app.router.add_get("/api/guide/agent/actions", api_guide_agent_actions)
    app.router.add_post("/api/guide/agent/start", api_guide_agent_start)
    app.router.add_get("/api/guide/agent/status", api_guide_agent_status)
    app.router.add_post("/api/guide/agent/cancel", api_guide_agent_cancel)
    app.router.add_post("/api/guide/agent/observe", api_guide_agent_observe)
    app.router.add_get("/api/guide/agent/language", api_guide_agent_language)
    app.router.add_get("/api/guide/pending", api_guide_pending)
    app.router.add_post("/api/guide/claim", api_guide_claim)
    app.router.add_post("/api/guide/progress", api_guide_progress)
    app.router.add_post("/api/guide/heartbeat", api_guide_heartbeat)
    app.router.add_post("/api/guide/cancel", api_guide_cancel)
    app.router.add_post("/api/guide/dismiss", api_guide_dismiss)
    app.router.add_post("/api/guide/replay", api_guide_replay)
    app.router.add_post("/api/guide/refuse", api_guide_refuse)
    app.router.add_post("/api/guide/replan", api_guide_replan)
    app.router.add_post("/api/guide/observe", api_guide_observe)
    app.router.add_post("/api/guide/open", api_guide_open)
