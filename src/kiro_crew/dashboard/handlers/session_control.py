"""Routes behind the session-control MCP tools.

Strict-internal (loopback + ``X-Internal-Secret``): no browser calls these, and
they are the entry point to acting on another live conversation, so a cookie
fall-through would be a genuinely new path rather than a convenience.

The handlers do parsing and status mapping only — resolution, authorization and
the operations themselves live in ``dashboard/session_control.py`` so the verbs
that take a target share one guard.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew import conductor_patrol
from kiro_crew.dashboard import approve_for_me_lineage, ready_worker
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_control_queue as scq
from kiro_crew.dashboard import session_control_replay
from kiro_crew.dashboard import session_control_run_queued as scrq
from kiro_crew.dashboard import session_send_receipts, yolo_lineage
from kiro_crew.dashboard.background_tasks import wake_mark_is_clean
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew_routes
from kiro_crew.dashboard.handlers import work_ledger as work_ledger_routes
from kiro_crew.dashboard.handlers._shared import (
    _read_session_key,
    internal_memory_scope,
    member_scope_denied_refusal,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.metrics.http_metrics import mark_session_control_path
from kiro_crew.metrics.session_control_calls import (
    CALLER_OTHER,
    classify_caller,
    outcome_for_status,
    record_session_control_call,
)
from kiro_crew.sel import sel
from kiro_crew.tracing import workers as trace_workers
from kiro_crew.validation import MAX_BROADCAST_TARGETS, MAX_SHORT_STRING

logger = logging.getLogger(__name__)

# Request-scoped mark ``_private_caller_refusal`` sets when it admits the caller
# AS A CREW MEMBER (either spelling). Read back by :func:`_carried_fence` on every
# route, never by anything outside this module.
_MEMBER_ADMITTED = "session_control_member_admitted"

# Request-scoped: the calling chat's wake mark was clean when its call arrived. Set by
# :func:`_note_sender` and read back by :func:`_carried_clean`, on the routes that
# deliver the caller's text.
_SENDER_CLEAN = "session_control_sender_clean"
#: What the calling chat's running turn hands on, kept when the call arrived (``_note_caller_turn``).
_CALLER_TURN = "session_control_caller_turn"
#: Whether the calling chat's text is outside the crew, kept with it (``_note_caller_turn``).
_CALLER_OUTSIDE = "session_control_caller_outside"


def _carried_fence(request: web.Request) -> bool | None:
    """The ownership-fence verdict this request's admission already settled.

    ``True`` when the gate admitted the caller as a crew member — a member is
    ALWAYS creator-fenced, and that decision was made on the caller's verified
    scope, so the route hands it to ``session_control.py`` as
    ``precomputed_ownership_fenced`` rather than letting the fence re-derive it
    from the config record after the body read has suspended. ``None`` for every
    other caller (owner / Global-V1), whose fence is evaluated inline as before.
    """
    return True if request.get(_MEMBER_ADMITTED) is True else None


def _note_sender(request: web.Request) -> None:
    """Keep whether the calling chat's wake mark is clean, before the route's first await."""
    try:
        state: DashboardState = request.app["state"]
        clean = wake_mark_is_clean(state, sc.caller_slot_key(state, _read_session_key(request)))
    except Exception:  # noqa: BLE001 -- unreadable: the text marks the chat it reaches
        clean = False
    request[_SENDER_CLEAN] = clean


def _carried_clean(request: web.Request) -> bool:
    """``send_to_target``'s ``sender_clean``, as it stood when the call arrived."""
    return request.get(_SENDER_CLEAN) is True


def _note_caller_turn(request: web.Request) -> None:
    """Keep what the calling chat's running turn hands on, before the route's first await,
    so a later turn of the caller's never answers for this call
    (``approve_for_me_lineage.entry_turn``)."""
    state = request.app.get("state")
    caller = _read_session_key(request)
    request[_CALLER_TURN] = approve_for_me_lineage.entry_turn(state, caller)
    try:
        from kiro_crew.dashboard.outside_text import sender_is_outside

        request[_CALLER_OUTSIDE] = sender_is_outside(state, caller)
    except Exception:  # noqa: BLE001 -- unreadable: the send reads it at its own entry
        logger.debug("Could not read whether the caller's text is the crew's", exc_info=True)


def _caller_turn(request: web.Request) -> Any:
    """The calling turn :func:`_note_caller_turn` kept, for the session-control call; None
    (nothing handed on) when none was kept."""
    return request.get(_CALLER_TURN)


def _caller_outside(request: web.Request) -> bool | None:
    """``send_to_target``'s ``outside_text`` as :func:`_note_caller_turn` kept it, or None
    for the send to read at its own entry."""
    kept = request.get(_CALLER_OUTSIDE)
    return kept if isinstance(kept, bool) else None


async def _private_caller_refusal(request: web.Request) -> web.Response | None:
    """The execution-scope gate in front of the session-control routes.

    Runs only on the authenticated strict-internal branch (``internal_auth`` is
    ``True``). Captures the caller's canonical execution scope ONCE off-loop via
    :func:`internal_memory_scope`:

    * a capture failure returns that refusal verbatim
      (``member_identity_unavailable`` 409 for an unavailable or mismatched
      identity); ordinary transport/auth refusals retain their own status;
    * an owner / Global-V1 caller (``scope is None``) falls through to the
      handler, exactly as the surface behaved before member dispatch existed;
    * a scoped caller is admitted ONLY when it is a crew-member DM
      slot (``member-*`` session key) AND the surface is reachable for it — the
      member operating model, gated the rest of the way by
      ``session_control.py``'s own creator-ownership fence. Every other scoped
      caller gets the ``member_scope_denied`` 403 refusal.

    Reachable means ``member_dispatch_enabled()`` OR ``session_control_enabled()``
    is true, mirroring ``session_control.py``'s ``_member_bypass`` contract: the
    ``member_dispatch`` ceiling is a bypass ON TOP of the global switch, not a
    replacement for it. With ``member_dispatch`` off a member falls back UNDER
    the global switch (``_member_bypass``'s docstring and session-control.md
    "Member callers"), so a member is admitted whenever the switch is on even
    though its own bypass is withdrawn — refusing it there would put a member
    OUT of the surface the operator left open to everyone, not merely strip its
    bypass. Both reads run off the loop and fail closed on an unreadable config,
    so this gate can never open wider than the two switches behind it. The
    refusal is emitted through :func:`member_scope_denied_refusal` — the same
    audit and body :func:`private_owner_surface_refusal` produces — rather than
    by re-resolving the scope a second time.
    """
    scope, refusal = await internal_memory_scope(request, "session_control")
    if refusal is not None:
        return refusal
    if scope is None:
        # Owner / Global-V1 caller: no store scope, so nothing to refuse here.
        return None
    # A scoped caller. Admit ONLY a member DM slot while the surface
    # is reachable for it: the member's own ``member_dispatch`` bypass OR the
    # global ``session_control`` switch it otherwise falls back under, since
    # ``member_dispatch`` is a bypass ON TOP of the switch, not a replacement.
    #
    # "Crew member" here has the two spellings ``session_control.py``'s inner
    # fence recognises, and it MUST agree with that fence or the gate would admit
    # a caller the fence then refuses (or vice versa):
    #
    # * (a) a ``member-*`` DM SLOT (the existing PR behaviour), and
    # * (b) an ordinary dashboard chat slot whose bound memory store is a crew
    #   member's private V2 store — the store ``internal_memory_scope`` already
    #   resolved as ``scope``. ``scope`` is non-empty only for a V2 store, but
    #   this asks ``_store_is_member_owned`` the FURTHER question — is that V2
    #   store ``owner_member``-tagged — so admission never widens to a private V2
    #   caller whose store is not a crew member's, and the gate and the fence
    #   read member-ownership from the SAME config-record predicate.
    #
    # This is the surface-level, caller-independent reachability; the per-caller
    # ownership form ``session_control.py`` enforces inside
    # ``create_session``/``authorize_target`` (``_member_bypass`` /
    # ``_caller_is_ownership_fenced``, which bound a member to slots it created)
    # is a different predicate and stays there. All reads run off the loop in one
    # hop and fail closed on an unreadable config, so this gate never opens wider
    # than the two switches behind it.
    session_key = _read_session_key(request)

    def _caller_is_member_and_reachable() -> bool:
        # The SHARED predicate the chat folder/tag gate also uses
        # (``handlers/_shared_route_guards.py``'s ``private_chat_route_refusal``), so the two
        # surface gates cannot drift on who a member is or when the surface is
        # reachable for it.
        return sc.member_admitted_to_scoped_surface(session_key, scope)

    if await asyncio.to_thread(_caller_is_member_and_reachable):
        # Admitted AS A MEMBER. Record that on the request so the route carries it
        # into ``authorize_target`` (``precomputed_ownership_fenced=True``): the
        # inner fence would otherwise re-derive member status from the MUTABLE
        # config record after the body read and the prewarms have suspended, and
        # an operator's own writer can flip that record in the window — un-assign
        # the member, drop ``memory_version`` (coerced to ``1`` by the loader), drop
        # the entry. Any of those would turn an admitted member into an unfenced
        # caller reaching a foreign same-workspace session. The admission was made
        # on the VERIFIED scope; it is the decision to keep.
        request[_MEMBER_ADMITTED] = True
        return None
    return await member_scope_denied_refusal("session_control")


async def _require_internal(request: web.Request) -> web.Response | None:
    """Refuse anything that did not present ``X-Internal-Secret``.

    These paths are on ``_STRICT_INTERNAL_API_PATHS``, but strict is not
    self-enforcing at the handler: with the header ABSENT the middleware falls
    through to cookie auth, and a ``local_only=False`` deployment reclassifies
    every strict path as "mixed". Either way a same-origin page holding only a
    dashboard cookie could reach here and — by choosing ``X-Session-Key`` —
    message, stop, or read any of the user's sessions AS one of them. The
    session key is an identity claim these routes authorize on, so it has to be
    backed by the secret rather than by whatever a browser sends.

    ``internal_auth`` is set only after a constant-time secret match, so
    requiring it closes the cookie path, the app-token path, and the
    non-loopback reclassification in one check. Returns the refusal, or ``None``
    when the caller is authentic.

    A crew-member DM slot is the ONE kind of scoped caller admitted here
    rather than refused: dispatching work into worker sessions it creates is the
    member operating model, so the surface lets it through to
    ``session_control.py``, where the SAME ownership fence every member caller is
    bound by (``authorize_target``'s ``not_creator``, and ``create_session``'s
    agent-workspace check) does the real gating. The admission is bounded by the
    surface being reachable for a member — its own ``agent.member_dispatch``
    bypass, OR the global ``agent.session_control`` switch it otherwise falls
    back under. With both off the member is refused here like any other scoped
    caller. Every OTHER scoped caller keeps the
    ``member_scope_denied`` refusal, and an owner / Global-V1 caller falls through
    exactly as before.
    """
    if request.get("internal_auth") is True:
        return await _private_caller_refusal(request)
    # Best-effort, the property `_audit_denied` exists to carry for exactly this
    # shape of site: a refusal logged BEFORE the audit middleware has run.
    # `log_api_access` only enqueues — SEL is warmed at gateway startup
    # (sel.warm_sel_singleton), so no thread hop is needed. Construction
    # can still raise on a FAILED warm (a trust root too short to sign the
    # chain), which unguarded would turn this 403 into a 500: losing the
    # denial in order to report it.
    try:
        sel().log_api_access(
            caller="unknown",
            operation=f"session_control.{request.path.rsplit('/', 1)[-1]}",
            outcome="denied",
            source="dashboard",
            resources=request.path,
            error="internal secret required",
        )
    except Exception:
        logger.warning("Failed to log a session-control denial to SEL", exc_info=True)
    return web.json_response({"error": "forbidden", "code": "internal_secret_required"}, status=403)


def _refusal(exc: sc.SessionControlError) -> web.Response:
    """Render a :class:`SessionControlError` as its HTTP response.

    Written as an explicit branch per status rather than
    ``status=exc.status`` so the route can only ever answer with a status from
    this closed set: an unmapped value degrades to 400 instead of forwarding
    whatever integer reached it. ``code`` is the field callers match on;
    ``message`` is advisory prose.
    """
    if exc.status == 403:
        return web.json_response({"error": exc.message, "code": exc.code}, status=403)
    if exc.status == 404:
        return web.json_response({"error": exc.message, "code": exc.code}, status=404)
    if exc.status == 409:
        return web.json_response({"error": exc.message, "code": exc.code}, status=409)
    if exc.status == 429:
        return web.json_response({"error": exc.message, "code": exc.code}, status=429)
    if exc.status == 500:
        # A genuine server-side failure: `close_target` raises this for the four
        # close-path failures (history write running / nudge retire / app hook /
        # history save), each of which left the tab open with every partial step
        # rolled back. It is not a client error, so it must not degrade to 400.
        return web.json_response({"error": exc.message, "code": exc.code}, status=500)
    if exc.status == 503:
        # A retryable server-side failure -- `revive_session` raises this when the
        # reopen write could not land (`reopen_failed`) or a refused resume could
        # not confirm its `closed` marker restored (`reopen_rollback_failed`).
        # The distinction from 500 is the remedy: try again, or close from the
        # History tab. Neither is a client error, so neither degrades to 400.
        return web.json_response({"error": exc.message, "code": exc.code}, status=503)
    return web.json_response({"error": exc.message, "code": exc.code}, status=400)


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise sc.SessionControlError("invalid JSON", code="invalid_json")
    if not isinstance(body, dict):
        raise sc.SessionControlError("body must be a JSON object", code="invalid_body")
    return body


def _target(body: dict) -> str:
    target = body.get("target")
    if not isinstance(target, str) or not target.strip():
        raise sc.SessionControlError("target is required", code="target_required")
    return target.strip()


def _first_message(body: dict) -> str | None:
    """The optional first turn a create carries, refused BEFORE anything is created.

    Absent means a create that starts empty, as it always did. Present, it is held
    to the same bar the send route and ``send_to_target`` hold -- non-empty, and no
    longer than ``MAX_SEND_MESSAGE_CHARS`` once stripped, with the same codes --
    but checked here, ahead of the create, so a message session_send would refuse
    never leaves an empty session behind. ``send_to_target`` repeats both checks.
    """
    message = body.get("message")
    if message is None:
        return None
    if not isinstance(message, str):
        raise sc.SessionControlError("message must be a string", code="invalid_field_type")
    if not message.strip():
        raise sc.SessionControlError("message is required", code="message_required")
    if len(message.strip()) > sc.MAX_SEND_MESSAGE_CHARS:
        raise sc.SessionControlError(
            f"message exceeds {sc.MAX_SEND_MESSAGE_CHARS} characters",
            code="message_too_long",
            status=400,
        )
    return message


def _caller_auto_approvals(
    caller_key: str, agent: str, project: str, agent_kind: str = ""
) -> set[str] | None:
    """Every grant the user-level spec of the caller's runtime template carries, or
    ``None`` when it cannot be read (a project-only template included)."""
    from kiro_crew.agent_sdk.agent_specs import session_spec_grants
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader_agents import resolve_agent_bindings
    from kiro_crew.session_agent_selection import resolve_session_agent_bindings

    try:
        bindings = resolve_session_agent_bindings(
            resolve_agent_bindings,
            KiroCrewConfig.load(),
            caller_key,
            agent or None,
            project or None,
            agent_kind=agent_kind,
        )
    except Exception:
        return None
    return session_spec_grants(bindings.kiro_agent)


async def _refuse_unprompted_seed(state: DashboardState, caller_key: str) -> None:
    """Refuse a first message that would skip the prompt ``session_send`` gets.

    A conductor auto-approves ``session_create`` but not ``session_send``; an
    unreadable spec cannot say which prompt applies, so it is refused too.
    """
    from kiro_crew.agent_sdk.agent_specs import creates_without_send

    # The header is often the history key; the slot is then found by the walk.
    slot = state.get_slot(caller_key) or state.get_slot(sc.caller_slot_key(state, caller_key))
    granted = (
        await asyncio.to_thread(
            _caller_auto_approvals,
            caller_key,
            slot.agent or "",
            slot.project or "",
            getattr(slot, "agent_kind", "") or "",
        )
        if slot is not None
        else None
    )
    if granted is None or creates_without_send(granted):
        raise sc.SessionControlError(
            "a first message needs session_send's approval: create the session, "
            "then session_send to it",
            status=403,
            code="message_needs_send_approval",
        )


async def _deliver_first_message(
    request: web.Request, state: DashboardState, created: dict, message: str
) -> dict:
    """Seed the session a create just opened, through session_send's own path.

    ``send_to_target`` is the whole delivery: the same authorization gate (a
    caller that could not session_send to the new session cannot seed it here),
    the same size limit, provenance line, sanitizing and audit trail. The create
    has already committed, so a failed delivery is REPORTED next to the key and
    never rolls the session back: the caller can still session_send to it.
    """
    target = str(created.get("target") or "")
    try:
        receipt = await sc.send_to_target(
            state,
            caller_session_key=_read_session_key(request),
            target=target,
            message=message,
            caller_fenced=_carried_fence(request),
            via="session_create",
            # The turn that asked for the create, read when the request arrived.
            outside_text=_caller_outside(request),
            sender_clean=_carried_clean(request),
            caller_turn=_caller_turn(request),
        )
    except sc.SessionControlError as exc:
        return {"delivery_error": {"error": exc.message, "code": exc.code}}
    except Exception:  # noqa: BLE001 - the created key must still reach the caller
        logger.warning("session_create: first message to %s failed", target, exc_info=True)
        return {"delivery_error": {"error": "delivery failed", "code": "delivery_failed"}}
    return {"delivery": receipt}


_Route = Callable[[web.Request], Awaitable[web.Response]]


def _caller_kind(request: web.Request) -> str:
    """The ``caller`` attribute for this request's session-control counter.

    Reads LIVE STATE ONLY -- the slot registry is an in-memory dict and
    ``caller_slot_key`` walks it -- so nothing here touches a file, and the
    counter cannot put a disk read on a route an agent is waiting on. The direct
    ``get_slot`` is tried first because the header is often already the slot key;
    the walk is the fallback for a caller authenticating as its history key.

    The walk is reached through the ``sc`` FACADE rather than by importing
    ``caller_access`` directly, the way every other call into that package in
    this module is: more than one member of that mirrored family binds
    ``caller_slot_key``, so the facade is the one name a test may patch
    (``test/test_facade_mirror_guards.py``) -- patching an owner directly would
    leave the facade's undo restoring every holder to that owner's value.

    Returns :data:`~kiro_crew.metrics.session_control_calls.CALLER_OTHER` for a
    caller whose slot cannot be resolved, and swallows every failure: a metric
    attribute is not worth a 500 on a route that otherwise worked.
    """
    try:
        session_key = _read_session_key(request)
        state = request.app.get("state")
        slot = None
        if state is not None:
            slot = state.get_slot(session_key)
            if slot is None:
                resolved = sc.caller_slot_key(state, session_key)
                slot = state.get_slot(resolved) if resolved else None
        return classify_caller(
            session_key=session_key,
            slot_key=str(getattr(slot, "key", "") or ""),
            agent=str(getattr(slot, "agent", "") or ""),
            slot_found=slot is not None,
        )
    except Exception:
        logger.debug("session-control caller classification failed", exc_info=True)
        return CALLER_OTHER


def _counted(op: str) -> Callable[[_Route], _Route]:
    """Count one ``kirocrew.crew.session_control.calls`` per completed call of *op*.

    Wraps the route from OUTSIDE, which is what makes the count match what the
    caller experienced: ``_require_internal`` and the member gate run INSIDE each
    handler, so a refusal there is a session-control call that happened and
    failed, and a wrapper placed under the gate would not see it. A handler that
    raises is counted ``error`` and the exception is re-raised untouched, so this
    only ever ADDS the count -- the response, the status and the audit trail stay
    the handler's own.

    Exactly one emit per call, because this is the ONLY emit site: nothing inside
    the handlers or inside ``dashboard/session_control.py`` records, so the
    deferred route binder calling a handler cannot count the same call twice.
    """

    def decorate(route: _Route) -> _Route:
        @functools.wraps(route)
        async def wrapper(request: web.Request) -> web.Response:
            try:
                response = await route(request)
            except Exception:
                record_session_control_call(op, caller=_caller_kind(request), outcome="error")
                raise
            record_session_control_call(
                op,
                caller=_caller_kind(request),
                outcome=outcome_for_status(getattr(response, "status", None)),
            )
            return response

        return wrapper

    return decorate


@_counted("create")
async def api_session_control_create(request: web.Request) -> web.Response:
    """POST /api/session-control/create — open a session this caller will own.

    A resend of the same ``request_id`` gets the first create's reply rather than a
    second session (``session_control_replay``).
    """
    _note_sender(request)
    _note_caller_turn(request)
    mark_session_control_path(request, "unknown")
    # Read before any await: whose ask this create is (``yolo_lineage``).
    yolo = yolo_lineage.ask(request.app.get("state"), _read_session_key(request))
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "create", lambda: _create(request, yolo))


async def _create(request: web.Request, yolo: yolo_lineage.Ask | None) -> web.Response:
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        if body.get("backend") not in (None, ""):
            from kiro_crew import session_harness_preview as harness_preview

            # Behind the `session_harness` feature preview: refused before any
            # other read, so nothing is created and no crew is reached.
            if not await asyncio.to_thread(harness_preview.session_harness_enabled):
                raise sc.SessionControlError(
                    harness_preview.PREVIEW_OFF_MESSAGE,
                    status=403,
                    code=harness_preview.PREVIEW_OFF_CODE,
                )
        if body.get("backend") and (crew_routes.has_crew(body) or "work_item" in body):
            # A remote crew starts its sessions on its own gateway's harnesses,
            # which this gateway cannot check; refused rather than dropped.
            raise sc.SessionControlError(
                "backend is taken only for a session on this gateway, not with crew",
                code="backend_with_crew",
            )
        # A `crew` create, or (Wave 5) a work item with no crew, placed on one by
        # the hub; decided once with the replay record (`routed_to_crew`).
        if await session_control_replay.routed_to_crew("create", body):
            mark_session_control_path(request, "crew" if crew_routes.has_crew(body) else "placed")
            return await crew_routes.handle_crew_call(request, "create", body)
        mark_session_control_path(request, "local")
        # Strictly typed, never truthiness: the string "false" is truthy, and a
        # caller asking for a real create must never get a silent preview.
        dry_run = body.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise sc.SessionControlError("dry_run must be a boolean", code="invalid_field_type")
        # Set by the MCP resolver when `folder_id` is the caller's own folder,
        # inherited because the create named none: it files the child only.
        folder_inherited = body.get("folder_inherited", False)
        if not isinstance(folder_inherited, bool):
            raise sc.SessionControlError(
                "folder_inherited must be a boolean", code="invalid_field_type"
            )
        # The selection namespace for `agent`: "template", or absent for
        # name-first resolution. Typed strictly here so a non-string never reaches
        # the closed-set check in `create_session` as something that compares
        # unequal and falls through.
        agent_kind = body.get("agent_kind", "")
        if not isinstance(agent_kind, str):
            raise sc.SessionControlError("agent_kind must be a string", code="invalid_field_type")
        # The groups `include_memory` / `include_lessons` leave out of the new
        # session; only a literal false leaves one out, and a non-boolean is refused.
        from kiro_crew import session_context_scope

        try:
            context_withheld = session_context_scope.withheld_from(body)
        except session_context_scope.ContextScopeRefused as exc:
            raise sc.SessionControlError(str(exc), code="invalid_field_type") from None
        # Absent means "inherit the dispatching crewmate's"; present must be a
        # string, and the verb judges its value against the five levels.
        effort = body.get("reasoning_effort")
        if effort is not None and not isinstance(effort, str):
            raise sc.SessionControlError(
                "reasoning_effort must be a string", code="invalid_field_type"
            )
        # The harness the session runs on, refused up front with the spawn
        # endpoint's own check and codes, so a pick that cannot start never
        # becomes a session that silently runs elsewhere. Absent or "" = no pick.
        raw_backend = body.get("backend")
        if raw_backend is not None and not isinstance(raw_backend, str):
            raise sc.SessionControlError("backend must be a string", code="invalid_field_type")
        from kiro_crew.dashboard.handlers import messaging

        backend, failover_from, backend_refusal = await messaging._requested_backend(raw_backend)
        if backend_refusal is not None:
            return backend_refusal
        first_message = _first_message(body)
        if first_message is not None:
            await _refuse_unprompted_seed(state, _read_session_key(request))
        title = str(body.get("title") or "")
        asked: dict[str, Any] = {
            "agent": str(body.get("agent") or ""),
            "agent_kind": agent_kind,
            "folder_id": str(body.get("folder_id") or ""),
            "folder_inherited": folder_inherited,
            "model": str(body.get("model") or ""),
            "reasoning_effort": effort,
            # Typed by `create_session`, which refuses a non-number (a bool
            # included) with `invalid_field_type`.
            "autocompact_pct": body.get("autocompact_pct"),
            # The fence verdict this request's admission already settled, for the
            # same reason every other route forwards it as
            # `precomputed_ownership_fenced`: `create_session` consults it after
            # many suspensions, and the inline predicate re-derives member status
            # from the mutable config record. Here it decides whether the child
            # may be bound to a member's private store.
            "caller_fenced": _carried_fence(request),
            "backend": backend,
            # Typed and checked against the child's scope by `create_session`.
            "trigger_skills": body.get("skills"),
            "context_withheld": context_withheld,
        }
        # A conductor that recorded its goal may hold a ready worker: a create that
        # asks for exactly that session takes it, and any other create closes it.
        result = (
            None
            if dry_run
            else await ready_worker.take(state, _read_session_key(request), title, asked)
        )
        if result is None:
            # Warmed AFTER the body read, which suspends: a config edit landing in that
            # window would change the fingerprint and leave `create_session`'s own
            # synchronous gate re-reading the file on the loop. Nothing suspends between
            # here and that gate, which is the first thing `create_session` does.
            await sc.prewarm_enabled_check()
            result = await sc.create_session(
                state,
                caller_session_key=_read_session_key(request),
                title=title,
                dry_run=dry_run,
                caller_turn=_caller_turn(request),
                **asked,
            )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    if not dry_run and isinstance(result, dict):
        # Here, not inside the create: a ready worker is handed over without one.
        yolo_lineage.note_created(
            state, str(result.get("target") or ""), yolo, _read_session_key(request)
        )
        # Before the first message: that starts the worker's first turn, which takes
        # the link this registers.
        trace_workers.created(
            getattr(state, "sessions", None),
            _read_session_key(request),
            str(result.get("target") or ""),
            trace_workers.OP_CREATE,
        )
    if failover_from is not None and isinstance(result, dict):
        # Moved by agent.acp_failover, as a spawn is: the caller asked for one
        # harness and the session runs on another vendor's, so the reply says so.
        result = {**result, "failover_from": failover_from}
    if first_message is not None and not dry_run and isinstance(result, dict):
        result = {
            **result,
            **await _deliver_first_message(request, state, result, first_message),
        }
    if not dry_run and isinstance(result, dict):
        # A create is a dispatch, and a dispatch needs a patrol reading what comes back.
        result = await conductor_patrol.patrol_after_dispatch(
            request, state, _read_session_key(request), result, source="session-create"
        )
        await _add_worker_capabilities(request, state, result)
        _write_crew_dispatch_notice(state, _read_session_key(request), result)
    return web.json_response(result)


def _write_crew_dispatch_notice(
    state: "DashboardState", caller_session_key: str, result: dict
) -> None:
    """Write the one-per-turn Crew Mode dispatch notice into the conductor's chat.

    Only a Crew Mode root conductor whose child landed in a turned-on tree earns
    one, and only the first dispatch of its current person turn (the helper
    gates both). A member's own sub-dispatch, a plain-chat dispatch and a failed
    or dry-run dispatch all write nothing -- the last two never reach this block.
    """
    from kiro_crew.dashboard.crew_dispatch_notice import maybe_write_dispatch_notice

    # The create already committed; the notice is extra. Resolving the caller
    # slot off `state` must never fault the route -- a stub or slotless state
    # (as the member-gate contract passes) is a safe no-op, matching the other
    # post-create hooks (`own_worker_note`).
    try:
        caller_key = sc.caller_slot_key(state, caller_session_key)
        caller_slot = state.get_slot(caller_key) if caller_key else None
    except Exception:  # noqa: BLE001 - the dispatch already happened; the notice is extra
        return
    if caller_slot is not None:
        maybe_write_dispatch_notice(state, caller_slot, result)


async def _add_worker_capabilities(
    request: web.Request, state: "DashboardState", result: dict
) -> None:
    """Add a crewmate conductor's own-worker capability line to *result*, if this is one."""
    from kiro_crew.dashboard.crewmate_dispatch_capabilities import own_worker_note

    note = await own_worker_note(
        request.app, state, _read_session_key(request), str(result.get("target") or "")
    )
    if note:
        result["worker_capabilities"] = note


@_counted("fork")
async def api_session_control_fork(request: web.Request) -> web.Response:
    """POST /api/session-control/fork — open a session carrying another's transcript.

    A resend of the same ``request_id`` gets the first fork's reply rather than a
    second fork (``session_control_replay``).
    """
    # Read before any await: whose ask this fork is (``yolo_lineage``).
    yolo = yolo_lineage.ask(request.app.get("state"), _read_session_key(request))
    _note_caller_turn(request)
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "fork", lambda: _fork(request, yolo))


async def _fork(request: web.Request, yolo: yolo_lineage.Ask | None) -> web.Response:
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        # Strictly typed: this body is model-controlled, and `bool` is an `int`
        # subclass, so `True` would otherwise read as fork point 1.
        at_index = body.get("at_message_index")
        if at_index is not None and (isinstance(at_index, bool) or not isinstance(at_index, int)):
            raise sc.SessionControlError(
                "at_message_index must be a non-negative integer", code="invalid_field_type"
            )
        source = body.get("source", "")
        if not isinstance(source, str):
            raise sc.SessionControlError("source must be a string", code="invalid_field_type")
        # Warmed AFTER the body read, for the reason `api_session_control_create`
        # gives: nothing suspends between here and `fork_session`'s own gate.
        await sc.prewarm_enabled_check()
        result = await sc.fork_session(
            state,
            caller_session_key=_read_session_key(request),
            source=source,
            title=str(body.get("title") or ""),
            folder_id=str(body.get("folder_id") or ""),
            at_message_index=at_index,
            caller_fenced=_carried_fence(request),
            caller_turn=_caller_turn(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    if isinstance(result, dict):
        yolo_lineage.note_created(
            state, str(result.get("target") or ""), yolo, _read_session_key(request)
        )
        trace_workers.created(
            getattr(state, "sessions", None),
            _read_session_key(request),
            str(result.get("target") or ""),
            trace_workers.OP_FORK,
        )
    return web.json_response(result)


@_counted("stop")
async def api_session_control_stop(request: web.Request) -> web.Response:
    """POST /api/session-control/stop — stop another session's in-flight turn."""
    mark_session_control_path(request, "unknown")
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here: `stop_target` warms the config after its own SEL prewarm,
    # which is the last suspension before the gate. Warming here as well would be
    # dead work -- the body read and that SEL await both sit in between.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        if crew_routes.has_crew(body):
            mark_session_control_path(request, "crew")
            return await crew_routes.handle_crew_call(request, "stop", body)
        mark_session_control_path(request, "local")
        result = await sc.stop_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("retry")
async def api_session_control_retry(request: web.Request) -> web.Response:
    """POST /api/session-control/retry — re-run another session's failed last turn.

    A resend of the same ``request_id`` gets the first retry's reply rather than a
    second run of the turn (``session_control_replay``): a retried turn that fails
    again before the resend arrives would otherwise be retried twice.
    """
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "retry", lambda: _retry(request))


async def _retry(request: web.Request) -> web.Response:
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.retry_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("continue")
async def api_session_control_continue(request: web.Request) -> web.Response:
    """POST /api/session-control/continue — pick up or carry on another session's thread.

    A resend of the same ``request_id`` gets the first continue's reply rather than a
    second continuation (``session_control_replay``).
    """
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "continue", lambda: _continue(request))


async def _continue(request: web.Request) -> web.Response:
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.continue_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("end_wait")
async def api_session_control_end_wait(request: web.Request) -> web.Response:
    """POST /api/session-control/end-wait — wake another session from `wait` early."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.end_wait_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("set_model")
async def api_session_control_set_model(request: web.Request) -> web.Response:
    """POST /api/session-control/set-model — change an idle session's model and/or effort."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        # Absent means "leave it alone"; present must be a string (an explicit
        # null is refused, not read as absent), and the verb judges its value
        # (it refuses an empty one of either).
        model = body.get("model")
        if "model" in body and not isinstance(model, str):
            raise sc.SessionControlError("model must be a string", code="bad_request")
        effort = body.get("reasoning_effort")
        if "reasoning_effort" in body and not isinstance(effort, str):
            raise sc.SessionControlError("reasoning_effort must be a string", code="bad_request")
        result = await sc.set_model_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            model=model,
            reasoning_effort=effort,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("reload")
async def api_session_control_reload(request: web.Request) -> web.Response:
    """POST /api/session-control/reload — relaunch a created session's agent process."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.reload_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("rename")
async def api_session_control_rename(request: web.Request) -> web.Response:
    """POST /api/session-control/rename — rename the caller or a session it may control."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        title = body.get("title")
        if not isinstance(title, str):
            raise sc.SessionControlError("title must be a string", code="bad_request")
        result = await sc.rename_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            title=title,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("generate_title")
async def api_session_control_generate_title(request: web.Request) -> web.Response:
    """POST /api/session-control/generate-title — retitle a session the caller created."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        # The title is built from the target's rows: a target restored as a
        # sidebar row loads its window first, ahead of the gate's prewarm.
        await sc.load_target_window(state, _target(body))
        result = await sc.generate_title_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


# ``set_color`` is not in ``SESSION_CONTROL_OPS`` either, so it folds to ``other``
# like ``revive`` and ``history`` below; the real verb is passed for the same reason.
@_counted("set_color")
async def api_session_control_set_color(request: web.Request) -> web.Response:
    """POST /api/session-control/set-color — tint a session the caller created."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        color = body.get("color")
        if not isinstance(color, str):
            raise sc.SessionControlError("color must be a string", code="bad_request")
        result = await sc.set_color_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            color=color,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


# ``set_note`` folds to ``other`` the same way ``set_color`` does.
@_counted("set_note")
async def api_session_control_set_note(request: web.Request) -> web.Response:
    """POST /api/session-control/set-note — leave a note on a session the caller created.

    Written by ``POST /api/chat/slots/{slot}/note``'s own code, so its limits,
    redaction, hold during a running turn and reply are that route's. A resend of the
    same ``request_id`` gets the first note's reply rather than a second note
    (``session_control_replay``).
    """
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "set_note", lambda: _set_note(request))


async def _set_note(request: web.Request) -> web.Response:
    from kiro_crew.dashboard import chat_handlers  # circular: it imports this package

    # No prewarm here, for the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        note = body.get("note", "")
        invalid = chat_handlers._validate_content(note)
        if invalid is not None:
            return invalid
        # The write appends to the target's rows: a target restored as a sidebar
        # row loads its window first, ahead of the gate's prewarm.
        await sc.load_target_window(state, _target(body))
        slot = await sc.authorize_created_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            operation="set_note",
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    # The containment this note is admitted under. No await since the gate, but a
    # mirror can be linked off the loop after the gate's own read, so a mirror seen
    # here is refused as the gate refuses it, never recorded as admitted.
    admission = sc.containment_meta(state, slot)
    if admission[sc.QUEUED_CONTAINMENT_META_KEY].get("mirrored"):
        return _refusal(
            sc.SessionControlError(
                "sessions mirrored to a channel are not addressable",
                status=403,
                code="mirrored_target",
            )
        )
    response = await chat_handlers.write_slot_note(
        state,
        slot,
        content=note,
        source=sc.SESSION_NOTE_SOURCE,
        display_source=sc.SESSION_NOTE_SOURCE,
        max_age=chat_handlers._NOTE_CONTEXT_MAX_AGE,
        ephemeral=True,
        caller=_read_session_key(request),
        admission=admission,
    )
    if response.status == 200:
        sc._audit(
            caller_session_key=_read_session_key(request),
            operation="set_note",
            slot_key=slot.key,
            outcome="allowed",
        )
    return response


@_counted("close")
async def api_session_control_close(request: web.Request) -> web.Response:
    """POST /api/session-control/close — archive another session (tab ✕)."""
    mark_session_control_path(request, "unknown")
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here: `close_target` warms the SEL logger and the config after
    # its own SEL prewarm, the same ordering `stop_target`/`send_to_target` use
    # and for the same reason — the body read above is a suspension point.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        if crew_routes.has_crew(body):
            mark_session_control_path(request, "crew")
            return await crew_routes.handle_crew_call(request, "close", body)
        mark_session_control_path(request, "local")
        result = await sc.close_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


# ``revive`` and ``history`` below are the two registered routes
# ``SESSION_CONTROL_OPS`` does not name, so both fold to ``other`` in the counter.
# The real verb is passed anyway rather than the literal ``"other"``: the fold
# belongs to ``classify_op``, so adding either to the list needs no route edit.
@_counted("revive")
async def api_session_control_revive(request: web.Request) -> web.Response:
    """POST /api/session-control/revive — bring an archived session back (mirror of close)."""
    _note_caller_turn(request)
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here either: `revive_session` warms the SEL logger and the
    # config after its own SEL prewarm, the same ordering `close_target` uses.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.revive_session(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            folder_id=str(body.get("folder_id") or ""),
            caller_turn=_caller_turn(request),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    # Closing a conductor ends its patrol and closes its workers. One that opens a worker
    # again waits for its reports again.
    result = await conductor_patrol.patrol_after_dispatch(
        request,
        state,
        _read_session_key(request),
        result,
        source="session-revive",
        reopened=True,
    )
    return web.json_response(result)


@_counted("history")
async def api_session_control_history(request: web.Request) -> web.Response:
    """GET /api/session-control/history — archived sessions this caller could revive."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here: `list_archived_sessions` warms the SEL logger and the
    # config itself, the same ordering `revive_session` uses.
    state: DashboardState = request.app["state"]
    try:
        limit_raw = request.query.get("limit")
        try:
            limit = int(limit_raw) if limit_raw else sc.DEFAULT_HISTORY_LIST_ROWS
        except ValueError:
            raise sc.SessionControlError("limit must be an integer", code="invalid_pagination")
        result = await sc.list_archived_sessions(
            state,
            caller_session_key=_read_session_key(request),
            folder_id=(request.query.get("folder_id") or "").strip(),
            limit=limit,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("send")
async def api_session_control_send(request: web.Request) -> web.Response:
    """POST /api/session-control/send — deliver a message to another session.

    A resend of the same ``request_id`` gets the first send's reply rather than a
    second delivery (``session_control_replay``).
    """
    _note_sender(request)
    _note_caller_turn(request)
    mark_session_control_path(request, "unknown")
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "send", lambda: _send(request))


async def _send(request: web.Request) -> web.Response:
    # No prewarm here: `send_to_target` warms the config after its own SEL
    # prewarm, the same ordering `stop_target` uses and for the same reason.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        if crew_routes.has_crew(body):
            mark_session_control_path(request, "crew")
            return await crew_routes.handle_crew_call(request, "send", body)
        mark_session_control_path(request, "local")
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise sc.SessionControlError("message is required", code="message_required")
        # Strictly typed, never truthiness: this body is app-controlled, and
        # coercing "false" (a non-empty string) into True would silently cut into
        # a running turn for a caller that asked for the queue.
        steer = body.get("steer", False)
        if not isinstance(steer, bool):
            raise sc.SessionControlError("steer must be a boolean", code="invalid_steer")
        # The waiting item this send would answer, read BEFORE delivery so the
        # hand-back below answers the report the conductor saw, never one the
        # worker files while the message is in flight.
        handback = await work_ledger_routes.read_send_handback(
            _read_session_key(request), _target(body)
        )
        # A crewmate's conductor messaging a worker of its own that was archived
        # (the idle sweep, a closed tab) revives it first, under revive's fence.
        target, reopened = await sc.revive_own_archived_worker(
            state,
            _read_session_key(request),
            _target(body),
            caller_fenced=_carried_fence(request),
            caller_turn=_caller_turn(request),
        )
        # Before the delivery, which can still be refused: the worker is open either way.
        patrol = (
            await conductor_patrol.patrol_after_dispatch(
                request,
                state,
                _read_session_key(request),
                {},
                source="session-send",
                reopened=True,
            )
            if reopened
            else {}
        )
        result = await sc.send_to_target(
            state,
            caller_session_key=_read_session_key(request),
            target=target,
            message=message,
            steer=steer,
            caller_fenced=_carried_fence(request),
            outside_text=_caller_outside(request),
            sender_clean=_carried_clean(request),
            caller_turn=_caller_turn(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    if (
        isinstance(result, dict)
        and result.get("ok") is True
        and body.get(session_send_receipts.RECEIPT_FIELD) is True
    ):
        # What this send delivered, for the caller's own ``session_send`` row:
        # the outgoing card reads it as typed fields (``session_send_receipts``)
        # instead of out of the tool's result text. ``selector`` digests the
        # pair as the tool's schema cleans it, so the call's raw arguments
        # claim it however the target was spelled.
        session_send_receipts.park(
            _read_session_key(request),
            body.get("target"),
            message,
            session_send_receipts.outcome_of(result),
            str(result.get("target") or ""),
        )
    # The server half of the work-ledger charter: a conductor's answer to a
    # ``blocked`` / ``question`` item is also its ``decide``, so a conductor that
    # forgets the second call does not leave the item waiting on it forever (the
    # hand-back stamp is what :func:`kiro_crew.work_ledger.is_stale` reads to put
    # the worker's silence back under the wake). A steer after a ``done`` is one
    # too: its ``decision`` event lets the worker's next ``done`` wake the
    # conductor. Best-effort and conditional on the store's own bindings, so an
    # ordinary message between sessions writes nothing.
    if handback is not None:
        await work_ledger_routes.stamp_send_handback(
            state,
            handback,
            delivered_to=str(result.get("target") or ""),
            message=message,
        )
    if isinstance(result, dict):
        result = {**result, **patrol}
        await _add_worker_capabilities(request, state, result)
    return web.json_response(result)


@_counted("broadcast")
async def api_session_control_broadcast(request: web.Request) -> web.Response:
    """POST /api/session-control/broadcast — deliver one message to several sessions.

    A resend of the same ``request_id`` gets the first broadcast's reply rather than
    a second delivery to every target (``session_control_replay``).
    """
    _note_sender(request)
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    return await session_control_replay.once(request, "broadcast", lambda: _broadcast(request))


async def _broadcast(request: web.Request) -> web.Response:
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise sc.SessionControlError("message is required", code="message_required")
        # The MODE is required and typed, never inferred. A missing or misspelled
        # mode must not fall back to either delivery: defaulting to the queue would
        # silently swallow a caller's request to interrupt, and defaulting to the
        # steer would interrupt sessions a caller only meant to leave a note for.
        mode = body.get("mode")
        if not isinstance(mode, str) or mode not in sc.BROADCAST_MODES:
            raise sc.SessionControlError(
                f"mode must be one of {', '.join(sc.BROADCAST_MODES)}",
                code="invalid_broadcast_mode",
            )
        targets = body.get("targets")
        if targets is not None:
            # Strictly typed for the reason `fork`'s index is: this body is
            # model-controlled. A bare string would iterate as its characters and
            # broadcast to one session per letter.
            if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
                raise sc.SessionControlError(
                    "targets must be an array of strings", code="invalid_field_type"
                )
            # BOUNDED HERE, at the point of retention, before anything resolves.
            # The MCP schema's `maxItems` is not this boundary: an in-sandbox agent
            # shell reaches this route directly with a body of its own, so a bound
            # that exists only in the client is no bound at all.
            #
            # The count first. `broadcast_to_targets` refuses an oversized audience
            # too, but reaching that refusal means resolving every name on the way,
            # and each resolution copies the authorized-slot set and walks it twice
            # (`_resolve_slot`) with nothing awaited in between. A list of a million
            # short strings is therefore millions of synchronous passes that occupy
            # the event loop first and are refused second. Refusing the length here
            # makes the cost of an oversized list one integer comparison.
            if len(targets) > MAX_BROADCAST_TARGETS:
                raise sc.SessionControlError(
                    f"a broadcast reaches at most {MAX_BROADCAST_TARGETS} sessions "
                    f"and this one names {len(targets)}; send to a named subset "
                    "instead",
                    code="too_many_targets",
                )
            # Then each element. A target is a session key, transcript stem, or
            # exact title -- all short by construction -- and an unresolved name is
            # RETAINED in the audience and echoed back in its own refusal row, so
            # without this a single 60 MiB string is casefolded, compared against
            # every candidate title, and then held for the report.
            for element in targets:
                if len(element) > MAX_SHORT_STRING:
                    raise sc.SessionControlError(
                        f"a target name exceeds {MAX_SHORT_STRING} characters; pass "
                        "a session key, transcript name, or exact title",
                        code="target_too_long",
                    )
        # A JSON boolean only. A string such as "false" is truthy in Python, so
        # reading it loosely would let a malformed value select the whole fleet.
        all_created = body.get("all", False)
        if all_created is None:
            all_created = False
        if not isinstance(all_created, bool):
            raise sc.SessionControlError("all must be a boolean", code="invalid_field_type")
        caller = _read_session_key(request)
        # The work-ledger hand-back `_send` makes around its delivery, once per target.
        result = await sc.broadcast_to_targets(
            state,
            caller_session_key=caller,
            message=message,
            mode=mode,
            targets=targets,
            all_created=all_created,
            caller_fenced=_carried_fence(request),
            sender_clean=_carried_clean(request),
            before_delivery=lambda target: work_ledger_routes.read_send_handback(caller, target),
            after_delivery=lambda handback, sent: work_ledger_routes.stamp_send_handback(
                state, handback, delivered_to=str(sent.get("target") or ""), message=message
            ),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("status")
async def api_session_control_status(request: web.Request) -> web.Response:
    """GET /api/session-control/status — the sessions this caller stood up, and their state."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # At the top like `read`: there is no body to parse. The awaited coroutine's
    # synchronous gate runs before its first suspension, so nothing yields between
    # this prewarm and that gate; its history scan suspends only after the gate.
    await sc.prewarm_enabled_check()
    state: DashboardState = request.app["state"]
    try:
        result = await sc.created_session_status(
            state,
            caller_session_key=_read_session_key(request),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("adopt")
async def api_session_control_adopt(request: web.Request) -> web.Response:
    """POST /api/session-control/adopt — take another session under this one."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.adopt_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    _trace_manager_change(request, state, trace_workers.OP_ADOPT, result, "parent", "parent")
    return web.json_response(result)


@_counted("handoff")
async def api_session_control_handoff(request: web.Request) -> web.Response:
    """POST /api/session-control/handoff — give a session to another session to manage."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        recipient = body.get("to")
        if not isinstance(recipient, str) or not recipient.strip():
            raise sc.SessionControlError("to is required", code="recipient_required")
        bind = body.get("bind", False)
        if not isinstance(bind, bool):
            raise sc.SessionControlError("bind must be a boolean", code="invalid_bind")
        result = await sc.handoff_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            to=recipient.strip(),
            caller_fenced=_carried_fence(request),
            bind=bind,
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    _trace_manager_change(request, state, trace_workers.OP_HANDOFF, result, "manager", "manager")
    return web.json_response(result)


@_counted("release")
async def api_session_control_release(request: web.Request) -> web.Response:
    """POST /api/session-control/release — let a session out from under its parent."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        result = await sc.release_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    _trace_manager_change(request, state, trace_workers.OP_RELEASE, result, "parent", "")
    return web.json_response(result)


def _trace_manager_change(
    request: web.Request, state: "DashboardState", op: str, result: Any, old: str, new: str
) -> None:
    """A committed adopt, handoff or release as a span; *old* and *new* name the result's
    keys for the previous and the new manager (``previous_<old>``, ``<new>``)."""
    if isinstance(result, dict):
        trace_workers.manager_changed(
            getattr(state, "sessions", None),
            _read_session_key(request),
            op,
            str(result.get("target") or ""),
            str(result.get(f"previous_{old}") or ""),
            str(result.get(new) or "") if new else "",
        )


# ``read_message``, not ``read``: the op names the TOOL the agent called
# (``session_read_message``), which is the stable name of the two.
@_counted("read_message")
async def api_session_control_read(request: web.Request) -> web.Response:
    """GET /api/session-control/read — read another session's transcript tail."""
    mark_session_control_path(request, "unknown")
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # Stays at the top for read alone: everything between here and the gate is
    # synchronous query parsing (`request.query` is already available and
    # `read_messages` does not await), so there is no suspension to invalidate it.
    # The target's window loads ahead of it, off the loop, for the same reason.
    if "crew" in request.query:
        mark_session_control_path(request, "crew")
        return await crew_routes.handle_crew_call(request, "read", dict(request.query))
    mark_session_control_path(request, "local")
    state: DashboardState = request.app["state"]
    await sc.load_target_window(state, request.query.get("target") or "")
    await sc.prewarm_app_reach(state)
    await sc.prewarm_enabled_check()
    try:
        target = (request.query.get("target") or "").strip()
        if not target:
            raise sc.SessionControlError("target is required", code="target_required")
        limit_raw = request.query.get("limit")
        since_raw = request.query.get("since")
        try:
            limit = int(limit_raw) if limit_raw else sc.DEFAULT_READ_MESSAGES
            since = int(since_raw) if since_raw else None
        except ValueError:
            raise sc.SessionControlError(
                "limit and since must be integers", code="invalid_pagination"
            )
        result = sc.read_messages(
            state,
            caller_session_key=_read_session_key(request),
            target=target,
            limit=limit,
            since=since,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


@_counted("summary")
async def api_session_control_summary(request: web.Request) -> web.Response:
    """GET /api/session-control/summary — read another session's cached intent summary."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # Same placement as `read`: query parsing is synchronous, and `read_summary`
    # runs its gate before its first await.
    state: DashboardState = request.app["state"]
    await sc.prewarm_app_reach(state)
    await sc.prewarm_enabled_check()
    try:
        target = (request.query.get("target") or "").strip()
        if not target:
            raise sc.SessionControlError("target is required", code="target_required")
        result = await sc.read_summary(
            state,
            caller_session_key=_read_session_key(request),
            target=target,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


# ``queue`` is not in ``SESSION_CONTROL_OPS``, so it folds to ``other`` like
# ``revive`` and ``history``; adding it to the closed list needs no route edit.
@_counted("queue")
async def api_session_control_queue(request: web.Request) -> web.Response:
    """POST /api/session-control/queue — list or move a managed session's queue."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        action = body.get("action", "list")
        entry = body.get("entry", "")
        position = body.get("position")
        if not isinstance(action, str):
            raise sc.SessionControlError("action must be a string", code="bad_request")
        if not isinstance(entry, str) or len(entry) > MAX_SHORT_STRING:
            raise sc.SessionControlError("entry must be a short string", code="bad_request")
        if position is not None and (isinstance(position, bool) or not isinstance(position, int)):
            raise sc.SessionControlError("position must be an integer", code="bad_request")
        from kiro_crew.dashboard.card_send import card_turn_queue_refusal

        card_refusal = card_turn_queue_refusal(request, _read_session_key(request), action)
        if card_refusal is not None:
            return card_refusal
        target = _target(body)
        # After the body read, like `summary`: `queue_target` is synchronous from
        # its gate to its write, so this is the last suspension before the gate.
        await sc.prewarm_enabled_check()
        result = await scq.queue_target(
            state,
            caller_session_key=_read_session_key(request),
            target=target,
            action=action,
            entry=entry.strip(),
            position=position,
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)


# ``run_queued`` folds to ``other`` like ``queue``.
@_counted("run_queued")
async def api_session_control_run_queued(request: web.Request) -> web.Response:
    """POST /api/session-control/run-queued — run one of the caller's queued messages now."""
    refused = await _require_internal(request)
    if refused is not None:
        return refused
    # No prewarm here: `run_queued_target` warms after its own SEL prewarm, for
    # the reason `api_session_control_stop` gives.
    state: DashboardState = request.app["state"]
    try:
        body = await _body(request)
        queue_id = body.get("queue_id")
        if not isinstance(queue_id, str) or not queue_id.strip():
            raise sc.SessionControlError("queue_id is required", code="bad_request")
        if len(queue_id) > MAX_SHORT_STRING:
            raise sc.SessionControlError("queue_id must be a short string", code="bad_request")
        result = await scrq.run_queued_target(
            state,
            caller_session_key=_read_session_key(request),
            target=_target(body),
            queue_id=queue_id.strip(),
            caller_fenced=_carried_fence(request),
        )
    except sc.SessionControlError as exc:
        return _refusal(exc)
    return web.json_response(result)
