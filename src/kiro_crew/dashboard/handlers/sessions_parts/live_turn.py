"""What a turn in flight exchanges with the dashboard: approvals, directives, keepalives.

``GET /api/approvals`` and ``POST /api/approvals/{id}/{action}`` (pending tool approvals,
judged per resource for an app caller), ``POST /api/session-directive`` (a directive tool's
payload, carried out of band) and ``POST /api/session-keepalive`` with the
``wait`` countdown it services. The directive and keepalive routes verify and scope their own
caller. New callbacks a running turn makes go here.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from aiohttp import web

from kiro_crew import session_directive
from kiro_crew.agent_sdk.mcp_problems import mcp_server_state
from kiro_crew.approval_reading.gateway import kept_reading
from kiro_crew.dashboard import directive_queue
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ACTIONS
from kiro_crew.dashboard.handlers._shared import (
    guard_owner_surface_routes,
    internal_memory_scope,
    require_owner_dashboard_request,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.handlers.sessions_parts.app_scope import (
    _STATE_APPROVALS_NOT_APP_VISIBLE,
    _app_not_found,
    _audit_app_denial,
    _sel,
)
from kiro_crew.dashboard.interaction_coordinator import _slot_decision, is_override_record
from kiro_crew.dashboard.state import DashboardState, _displaying_slot
from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate
from kiro_crew.validation_parts.core_agent_schemas import SPAWN_BATCH_MEMBERS_MAX

# The family logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


# ── Approvals ──


async def api_approvals(request: web.Request) -> web.Response:
    """GET /api/approvals — list pending tool approvals.

    The list holds only STATE-level approvals (cron, autonudge, subagent,
    taskrunner), and an app token never resolves one of those -- the same rule
    ``POST /api/chat/slots/{slot}/approve`` applies. So an app caller is shown
    none of them rather than every pending request on the instance.
    """
    state: DashboardState = request.app["state"]
    request_app = str(request.get("app") or "")
    if request_app:
        _audit_app_denial(
            request_app, "approval_list", "approvals=*", _STATE_APPROVALS_NOT_APP_VISIBLE
        )
        return web.json_response([])
    denied = await require_owner_for_dashboard_caller(request, "approval_list")
    if denied is not None:
        return denied
    return web.json_response(list(state._pending_approvals.values()))


async def api_approval_reading(request: web.Request) -> web.Response:
    """GET /api/approvals/reading/{id} — what a waiting card's command does.

    Read by the card of a native or a state-level approval, so only a dashboard
    session answers: the gate refuses an internal caller as well as a stranger, so
    nothing rests on the auth middleware alone. A Shared Crew teammate
    gets the reading made from the command alone, plus the red lines of its scripts
    and their totals, never a script's text (``approval_readings.host_files`` in the
    teammate rules).
    """
    if str(request.get("app") or ""):
        return web.json_response(
            {"error": "not found", "code": "approval_reading_not_found"}, status=404
        )
    denied = await require_owner_dashboard_request(request, "approval_reading")
    if denied is not None:
        return denied
    reading = await kept_reading(request.match_info["id"])
    if reading is None:
        return web.json_response(
            {"error": "not found", "code": "approval_reading_not_found"}, status=404
        )
    body = {key: value for key, value in reading.items() if key != "shared"}
    if "shared" in reading and is_shared_crew_teammate(request):
        body = {**reading["shared"], "why": reading["why"]}
    return web.json_response(body)


async def _resolve_app_approval(
    request: web.Request, state: DashboardState, request_app: str, approval_id: str, action: str
) -> web.Response:
    """Resolve *approval_id* for an app caller, or refuse it.

    The slot approve route's rule, in its order: ``deny_session_approval_caller``
    first, so an app without ``permissions.sessionApproval`` gets the same 403
    there and here, even for its own slot; then ``_app_may_send_to_slot`` on the
    slot whose future owns the id. A state-level approval is never resolvable by
    an app, so the coordinator target and the state registry are not consulted.

    ACP request ids are connection-scoped and recur across slots, so the id must
    name exactly ONE pending request the app may control. Two or more is refused
    rather than guessed: the slot route, which names the slot, is the way to
    decide one of them. The candidates are the (slot, future) pairs live BEFORE
    the awaited permission reads, and only the judged future itself is resolved:
    a request settled meanwhile is never replaced by a same-id sibling, on
    another slot or on the same one. Every other refusal and a missing id return
    the same 404 body, so an app cannot tell "not yours" from "does not exist".
    A resolution is recorded in the SEL under the app's name, as the slot route
    records it.
    """
    # Imported here: chat_handlers imports this package at module scope.
    from kiro_crew.dashboard.chat_handlers import (
        _app_may_send_to_slot,
        _pending_elicitation_ids,
        deny_session_approval_caller,
    )

    denied = await deny_session_approval_caller(request, "approval_resolve")
    if denied is not None:
        return denied
    live: list[tuple[Any, asyncio.Future[str]]] = []
    if "origin" not in request.query:
        # Snapshot before any await: the permission reads below yield the loop.
        # An MCP elicitation shares the slot's registry so a Stop and the Board
        # see it, but it is the SERVER's question to a person, not a tool
        # approval this grant covers: its future is not a candidate here, and
        # the id reads as "does not exist" like every other refusal.
        live = [
            (slot, future)
            for slot in list(state._slots.values())
            if (future := slot._approval_futures.get(approval_id))
            and not future.done()
            and approval_id not in _pending_elicitation_ids(slot)
        ]
    controllable = [pair for pair in live if await _app_may_send_to_slot(request_app, pair[0])]
    if len(controllable) == 1:
        slot, future = controllable[0]
        approved, rejected_once = action == "approve", action == "reject_once"
        if state.resolve_slot_approval(
            slot, approval_id, approved, rejected_once=rejected_once, expected_future=future
        ):
            # The slot route's record shape, so either route's decision names the app.
            try:
                _sel().log_api_access(
                    caller=f"app:{request_app}",
                    operation=f"tool_approval:{action}",
                    outcome=_slot_decision(approved, rejected_once),
                    resources=approval_id,
                )
            except Exception:  # pragma: no cover - audit is best-effort
                logger.warning("SEL audit failed for approval %s", approval_id, exc_info=True)
            return web.json_response({"ok": True})
    reason = (
        "approval id is pending on more than one session this app may control"
        if len(controllable) > 1
        else "no pending approval on a session this app may control"
    )
    return _app_not_found(request_app, "approval_resolve", f"approval={approval_id}", reason)


def _refuse_override_answer(
    request: web.Request, state: DashboardState, approval_id: str, action: str
) -> web.Response | None:
    """Refuse an answer a coordinator deny-rule override card may not take, else ``None``.

    The same rule the slot approve route holds for a chat's own override card
    (``slot_approve``): the card is answered by an override action or a
    rejection, and its allow comes only from the machine owner's own dashboard
    session (not a Shared Crew teammate, an app, an internal caller or a relayed
    pane, whose allow would outlive its one call), named by the card's
    coordinator target (slot and instance).
    """
    from kiro_crew.dashboard.session_approvals import owners_press

    record = (getattr(state, "_pending_approvals", None) or {}).get(approval_id)
    card = is_override_record(record)
    wants = action in DENY_OVERRIDE_ACTIONS
    if not (card or wants):
        return None
    code, status = "", 409
    # A record that is gone (answered, expired) goes on to the route, which
    # replays its settled decision or answers 404; only a live plain card refuses.
    if wants and record is not None and not card:
        code = "deny_override_not_offered"
    elif card and action == "approve":
        code = "deny_override_card_answer"
    elif wants and not owners_press(request):
        code, status = "deny_override_owner_only", 403
    elif wants and request.query.get("origin") != "coordinator":
        code, status = "deny_override_instance_required", 400
    if not code:
        return None
    try:
        _sel().log_api_access(
            caller=str(request.get("user") or "dashboard"),
            operation=f"tool_approval:{action}",
            outcome="denied",
            resources=approval_id,
            error=code,
        )
    except Exception:
        logger.warning("SEL audit failed for refused deny override %s", approval_id, exc_info=True)
    return web.json_response({"error": code, "code": code}, status=status)


async def api_approval_resolve(request: web.Request) -> web.Response:
    """POST /api/approvals/{id}/{action} — approve, reject, or reject_once."""
    state: DashboardState = request.app["state"]
    approval_id = request.match_info["id"]
    action = request.match_info["action"]
    if action not in ("approve", "reject", "reject_once", *DENY_OVERRIDE_ACTIONS):
        return web.json_response({"error": "invalid action"}, status=400)
    request_app = str(request.get("app") or "")
    refused = _refuse_override_answer(request, state, approval_id, action)
    if refused is not None:
        return refused
    if request_app:
        return await _resolve_app_approval(request, state, request_app, approval_id, action)
    # Deciding runs (or refuses) an action on the owner's machine with the owner's
    # grants, on either leg below: the owner or a teammate only. An internal caller
    # (no app claim) keeps its owner-bound target rule.
    denied = await require_owner_for_dashboard_caller(request, "approval_resolve")
    if denied is not None:
        return denied

    from kiro_crew.dashboard import session_approvals

    async def _click(request: web.Request, shared_decisions: Any) -> tuple[str, bool, bool]:
        """The click's ``response_id`` from the decide body, whether it is valid, and whether
        the click says yes for the session (``session_approvals.says_session``)."""
        try:
            raw_body = await request.json() if request.can_read_body is True else {}
        except ValueError:
            raw_body = {}
        body = raw_body if isinstance(raw_body, dict) else {}
        for_session = action == "approve" and session_approvals.says_session(request, body)
        return (*shared_decisions.read_response_id(body), for_session)

    if "origin" in request.query:
        # Dynamic Dashboard echoes the inventory record's origin, exact slot and
        # instance. Do not fall through to native futures when that displayed
        # record expires. The instance binds the decision to the request the card
        # showed: the request id is minted by the caller and can recur in the same
        # slot, so a card left up from an expired record would otherwise resolve
        # the request that replaced it.
        # ``slot`` must be present but may be empty: a coordinator approval
        # raised with no owning slot (a cron job's) is bound by its instance
        # alone, and the record's own empty slot must still match.
        slot = request.query.get("slot")
        instance = request.query.get("instance", "")
        if request.query["origin"] != "coordinator" or slot is None or not instance:
            return web.json_response(
                {"error": "invalid approval target", "code": "invalid_approval_target"}, status=400
            )
        if not slot:
            # Imported here: chat_handlers imports this package at module scope.
            from kiro_crew.dashboard.chat_handlers import bare_approval_decide_allowed

            # Before the empty-slot target existed, a slotless record could be
            # decided only by id, from the owner's browser session. The target
            # names the request; it does not widen who may decide it.
            if not bare_approval_decide_allowed(request):
                return web.json_response(
                    {
                        "error": "only the dashboard owner may decide an approval with no session",
                        "code": "approval_owner_required",
                    },
                    status=403,
                )
        # Shared Crew: the targeted decide settles through the same decision
        # registry as the bare one, naming the verified responder, so a retry of
        # this click replays and a different collaborator's later click gets 409
        # with the winner. The slot and instance check above stays the fence.
        from kiro_crew.dashboard.interaction_coordinator import settled_coordinator_target
        from kiro_crew.shared_crew import decisions as shared_decisions

        response_id, response_id_ok, for_session = await _click(request, shared_decisions)
        if not response_id_ok:
            return web.json_response(
                {"error": "invalid response_id", "code": "invalid_response_id"}, status=400
            )
        allow = action == "approve" or action in DENY_OVERRIDE_ACTIONS
        decision = (
            action
            if action in DENY_OVERRIDE_ACTIONS
            else (
                "approved"
                if action == "approve"
                else "rejected_once" if action == "reject_once" else "rejected"
            )
        )
        pending = state._pending_approvals.get(approval_id)
        # No await between checking the record and resolving its state-only future.
        current = (
            pending.get("instance") if pending and (pending.get("slot") or "") == slot else None
        )
        # A settled future whose record the wait has not popped yet is a lost
        # race: resolving again would reopen the decision the winner settled.
        future = state._approval_futures.get(approval_id)
        if current == instance and (future is None or future.done()):
            reply = None
        elif current == instance:
            if for_session:
                session_approvals.note_session_yes(future)
            reply = shared_decisions.resolve_state_approval(
                state, request, approval_id, allow, decision, response_id
            )
        elif pending is not None or settled_coordinator_target(state, approval_id) != (
            slot,
            instance,
        ):
            # Another request holds the id now, or the decision kept under it
            # settled a different request: neither outcome is this click's.
            reply = None
        else:
            # Only the state decision: a native request in this slot can hold
            # the same id, and its decision is not this click's outcome.
            reply = shared_decisions.settled_state_reply(
                state,
                approval_id,
                response_id,
                shared_decisions.request_principal(request),
            )
        if reply is not None:
            return shared_decisions.respond(reply)
        ok = False
    else:
        # Imported here: chat_handlers imports this package at module scope.
        from kiro_crew.dashboard.chat_handlers import bare_approval_decide_allowed

        if not bare_approval_decide_allowed(request):
            # Only the dashboard owner's browser session may decide by id alone;
            # any other caller names the request it means with the target above.
            return web.json_response(
                {
                    "error": "an owner-bound approval target is required",
                    "code": "approval_target_required",
                },
                status=404,
            )
        # Shared Crew: resolve once under the decision registry, naming the
        # verified responder; a different collaborator's later click gets 409
        # with the winning decision, a retry of the same click replays it.
        from kiro_crew.shared_crew import decisions as shared_decisions

        # An answer by id alone names no card, so its yes covers the one call.
        response_id, response_id_ok, _ = await _click(request, shared_decisions)
        if not response_id_ok:
            return web.json_response(
                {"error": "invalid response_id", "code": "invalid_response_id"}, status=400
            )
        reply = shared_decisions.resolve_approval_by_id(
            state,
            request,
            approval_id,
            approved=action == "approve",
            rejected_once=action == "reject_once",
            response_id=response_id,
        )
        if reply is not None:
            return shared_decisions.respond(reply)
        ok = False
    if not ok:
        return web.json_response({"error": "not found or expired"}, status=404)
    return web.json_response({"ok": True})


async def api_session_directive(request: web.Request) -> web.Response:
    """POST /api/session-directive — park a validated session directive.

    The provider-neutral leg of the session-directive protocol. Its only caller is
    a Kiro Crew directive tool (``mcp_tools.control._emit_directive``), which has
    already validated the payload; this route carries that payload to the gateway
    OUT OF BAND so the turn's consumer can apply it without having to trust the
    model-visible marker in the tool result. See
    :mod:`kiro_crew.dashboard.directive_queue` for why that is not weaker than the
    marker gate it backs up.

    Authenticated via X-Internal-Secret, and the session is selected by the
    X-Session-Key header every MCP subprocess already sends — the SAME shape as
    ``api_session_keepalive``. The header is not taken on faith: on the unix
    socket ``token_auth`` kernel-verifies the peer and denies 403 when it resolves
    to a session key other than the declared one, which is the check that stops a
    caller parking a directive against somebody else's session.

    A call that derives no directive (unknown tool, validation refusal) is a 400,
    not a silent drop: the only legitimate callers are Kiro Crew's own directive
    tools, so a request that does not derive did not come from one.
    """
    _, refusal = await internal_memory_scope(
        request, "api_session_directive", claimed_session=request.headers.get("X-Session-Key", "")
    )
    if refusal is not None:
        return refusal
    # Re-assert the caller's locality BEFORE the header is read. The route is in
    # server.py's strict allowlist, but a ``local_only=False`` deployment
    # reclassifies strict paths as MIXED — so the auth middleware also admits a
    # cookie/token-authenticated browser caller here, and such a caller picks its
    # own ``X-Session-Key``. That is somebody else's session: a parked record is
    # applied verbatim by the next consumer frame in the named turn, so accepting
    # it would hand a remote cookie holder a cross-session mutation (arm a loop,
    # retarget a project). ``internal_auth`` is set only after a constant-time
    # ``X-Internal-Secret`` match on a same-machine transport; ``peer_verified``
    # only after the kernel-attested AF_UNIX peer resolved to the DECLARED key —
    # either one is positive proof of a local caller, and a cookie carries
    # neither. Same predicate as ``handlers/updates_step_up.py``'s host-locality gate.
    if not (request.get("internal_auth") or request.get("peer_verified")):
        logger.warning(
            "session-directive REFUSED (not_local_caller): neither internal_auth nor "
            "peer_verified was set, so the caller could not be proven local. "
            "Nothing was parked."
        )
        return web.json_response(
            {"error": "local caller required", "code": "not_local_caller"},
            status=403,
        )
    session_key = request.headers.get("X-Session-Key", "").strip()
    if not session_key:
        logger.warning(
            "session-directive REFUSED (session_key_required): the caller sent no "
            "X-Session-Key, so no session could be named and nothing was parked. On a "
            "backend that emits no _meta.kiro identity this is fatal: the marker cannot "
            "be trusted either, so the directive is dropped entirely."
        )
        return web.json_response(
            {"error": "X-Session-Key required", "code": "session_key_required"},
            status=400,
        )
    body: dict = {}
    try:
        if request.can_read_body:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
    except Exception:
        return web.json_response(
            {"error": "malformed JSON body", "code": "invalid_body"}, status=400
        )
    # The body names the CALL -- the directive tool's name and the raw
    # ``tools/call`` arguments the MCP stub served -- and nothing else. The
    # payload is DERIVED here by re-running that tool on those arguments
    # (``mcp_core.derive_directive``), and the claim key is computed here from the
    # same pair. A caller who can reach this route therefore controls only what
    # the named session's own call would have produced: it cannot pair payload X
    # with the digest of call Y, which a caller-supplied (args, input_digest) body
    # allowed and which is exactly the substitution the two-channel design exists
    # to prevent.
    # Lazy on purpose: mcp_core is the MCP server module and imports every tool
    # handler; no dashboard module loads it at import time, and this route is
    # the only one that needs it.
    from kiro_crew import mcp_core, session_environment

    tool = str(body.get("tool") or "").strip()
    raw_args = body.get("raw_args")
    if not isinstance(raw_args, dict):
        raw_args = {}
    if not tool and "kind" in body:
        # The body shape a Kiro Crew MCP server from BEFORE the call-input
        # protocol sends: the directive's ``kind``/``args`` rather than the call.
        # That server is running older code than this gateway -- a pooled MCP
        # backend that outlived a code change -- and every directive it emits
        # will land here until it is replaced. Name that, rather than the
        # generic "not derivable", because the generic wording sent an operator
        # to the directive tools when the fault was a stale process.
        logger.warning(
            "session-directive REFUSED (stale_mcp_backend) for session_key=%r: the "
            "MCP server sent a pre-call-input body (kind=%r) -- it is running OLDER "
            "code than this gateway. A pooled backend survived a code change; run "
            "`kirocrew restart` (which replaces the MCP gateway daemon too) or "
            "`kirocrew doctor` to see the daemon's code revision. Nothing was parked.",
            session_key,
            body.get("kind"),
        )
        return web.json_response(
            {
                "error": "MCP server runs older code than the gateway; restart it",
                "code": "stale_mcp_backend",
            },
            status=400,
        )
    if tool in session_environment.LOCAL_ONLY_CORE_TOOLS:
        # Both reads run off this loop: placement first, then the replay, which reads
        # that answer (its thread starts in a copy of this context) and, for
        # set_project, the mapped-drive table.
        remote = await asyncio.to_thread(session_environment.session_runs_remotely, session_key)
        with session_environment.known_placement(session_key, remote):
            derived = await asyncio.to_thread(
                mcp_core.derive_directive, tool, raw_args, session_key
            )
    else:
        derived = mcp_core.derive_directive(tool, raw_args, session_key)
    if derived is None:
        logger.warning(
            "session-directive REFUSED (not_derivable) for session_key=%r tool=%r: "
            "re-running the tool on the reported arguments published no directive "
            "(unknown tool, validation refusal, or handler error). Nothing was parked.",
            session_key,
            tool,
        )
        return web.json_response(
            {"error": "directive could not be derived from the call", "code": "not_derivable"},
            status=400,
        )
    kind, args = derived
    input_digest = session_directive.call_input_digest(tool, raw_args)
    try:
        record_id = directive_queue.publish(session_key, kind, args, input_digest)
    except ValueError as exc:
        logger.warning(
            "session-directive REFUSED (invalid_directive) for session_key=%r kind=%r: "
            "%s. Nothing was parked.",
            session_key,
            kind,
            exc,
        )
        return web.json_response({"error": str(exc), "code": "invalid_directive"}, status=400)
    # Whether the caller's running turn has already streamed reply text, so the
    # tool can tell the model that text was shown. Read from the dashboard tab
    # showing the session (``_displaying_slot``, so a Task Runner result chat and
    # a workflow result tab are found); a session with none (a channel or cron
    # session) reports False.
    # shortcut: the text chunks normally reach the runner before the tool runs, but
    # nothing orders the two; a chunk still in the pipe reads as no text.
    slot = _displaying_slot(request.app["state"], session_key)
    wrote_text = getattr(slot, "_turn_wrote_text", False) is True
    return web.json_response({"ok": True, "id": record_id, "turn_wrote_text": wrote_text})


async def api_session_keepalive(request: web.Request) -> web.Response:
    """POST /api/session-keepalive — refresh activity timestamp on the
    session's provider so idle-detection/stale-checks don't SIGTERM a
    session that's intentionally blocking in a long-running MCP tool
    (e.g. the `wait` tool).

    Authenticated via X-Internal-Secret; session is selected via the
    X-Session-Key header that all MCP subprocesses already send.

    Doubles as the sleeping `wait` tool's only inbound channel. When the body
    names a ``wait_id`` the reply may carry ``end_wait: <wait_id>``, which the
    tool treats as "return early, keep the turn". The body is optional and every
    field in it is advisory: a caller that sends ``{}`` gets the original
    touch-only behaviour.
    """
    _, refusal = await internal_memory_scope(
        request, "api_session_keepalive", claimed_session=request.headers.get("X-Session-Key", "")
    )
    if refusal is not None:
        return refusal
    state: DashboardState = request.app["state"]
    session_key = request.headers.get("X-Session-Key", "").strip()
    if not session_key:
        return web.json_response({"error": "X-Session-Key required"}, status=400)
    provider = state.sessions.get_provider(session_key)
    if provider is None:
        return await _run_keepalive(request, state, session_key)
    body = await _keepalive_body(request)
    try:
        provider.touch_activity()
    except Exception as exc:
        logger.debug("touch_activity failed for %s: %s", session_key, exc)
        return web.json_response({"error": "touch failed"}, status=500)
    _note_tool_heartbeat(state, session_key, provider, body)
    # Also advance the session's own last_used clock. touch_activity() only
    # refreshes the ACP runtime's activity timestamp, which feeds
    # is_responsive()/the stall watchdog, while the periodic idle sweep reads
    # ``last_used`` instead. The sweep skips any session whose turn permit is
    # held, and a tool reaching this route runs inside such a turn, so the idle
    # verdict for a session blocking in a long `wait` is settled by that guard
    # rather than by this touch. What the touch buys is the boundary: it leaves
    # ``last_used`` pointing at the end of the turn's work instead of its start,
    # so once the permit drops the sweep measures idleness from when the session
    # went quiet.
    try:
        touched = getattr(state.sessions, "touch", None)
        if callable(touched):
            touched(session_key)
    except Exception:
        logger.debug("last_used touch failed for %s", session_key, exc_info=True)
    reply: dict = {"ok": True}
    wait_id = str(body.get("wait_id") or "").strip()[:64]
    if wait_id:
        _service_wait_ping(state, session_key, wait_id, body, reply, provider)
    # The parked ``mcp_server_wait`` tool asks, on this same ping, what is true of
    # one of THIS session's MCP servers. A read of the session's own report.
    mcp_server = body.get("mcp_server")
    if isinstance(mcp_server, str) and mcp_server.strip():
        reply.update(mcp_server_state(provider, mcp_server.strip()[:128]))
    return web.json_response(reply)


async def _keepalive_body(request: web.Request) -> dict:
    """The keepalive's JSON object body, ``{}`` for none or for anything else."""
    try:
        if request.can_read_body:
            parsed = await request.json()
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        # A malformed body must never cost the session its keepalive — that is
        # the half of this route that keeps the watchdog from killing the ACP
        # subprocess mid-wait.
        pass
    return {}


async def _run_keepalive(
    request: web.Request, state: DashboardState, session_key: str
) -> web.Response:
    """The keepalive of a session the pool does not hold: a cron run's or a sub-agent's.

    Its run keeps it alive, so nothing is touched here, but a `wait` it sleeps in still
    ends when one of its background jobs ends, or once a turn while one still runs
    (``agent_sdk.background_settle.run_jobs`` finds the run). It reads and writes no tab:
    a cron run's key folds to its job's tab, whose countdown and queue are the tab's own.
    Any other key is not found.
    """
    from kiro_crew.agent_sdk.background_settle import run_jobs

    provider = run_jobs(session_key)[0]
    if provider is None:
        return web.json_response({"error": "session not found"}, status=404)
    body = await _keepalive_body(request)
    reply: dict = {"ok": True}
    wait_id = str(body.get("wait_id") or "").strip()[:64]
    if wait_id:
        _end_on_own_job(state, session_key, wait_id, body, reply, provider)
    return web.json_response(reply)


#: Longest ``tool_call_id`` a heartbeat may name; a harness id is far shorter.
_HEARTBEAT_ID_MAX_CHARS = 256
#: Most sub-agent ids one heartbeat is read for: a wave's own batch bound.
_HEARTBEAT_SUBAGENTS_MAX = SPAWN_BATCH_MEMBERS_MAX


def _note_tool_heartbeat(
    state: DashboardState, session_key: str, provider: Any, body: dict
) -> None:
    """Restart the per-call silence timer of the call this keepalive came from.

    A long Kiro Crew tool sends this about every 30 s, the same heartbeat its MCP
    progress notification carries: ``tool_call_id`` names the harness call it runs
    under (empty when the harness sent no progress token, and the handle then
    stamps the calls in flight on Kiro Crew's own servers) and ``phase`` says what
    it is doing. A tool that waits on sub-agents also names them in
    ``subagent_ids``, so its call counts the sub-agents' own activity rather than
    its own polling (:func:`_subagent_activity_at`). Best-effort: a provider with
    no per-call timer, or a malformed body, costs nothing but this stamp.
    """
    note = getattr(provider, "note_tool_heartbeat", None)
    if not callable(note):
        return
    raw_id = body.get("tool_call_id")
    tool_call_id = (
        raw_id if isinstance(raw_id, str) and len(raw_id) <= _HEARTBEAT_ID_MAX_CHARS else ""
    )
    ids = body.get("subagent_ids")
    activity_at = None
    if isinstance(ids, list) and ids:
        activity_at = _subagent_activity_at(
            state, session_key, ids[:_HEARTBEAT_SUBAGENTS_MAX], _model_think_window(provider)
        )
    try:
        note(tool_call_id, activity_at=activity_at)
    except Exception:
        logger.debug("tool heartbeat not noted for %s", session_key, exc_info=True)


#: The ``WatchdogSettings.model_silent_probe_secs`` default, for a provider with no
#: live session handle to read the window from.
_MODEL_THINK_WINDOW_DEFAULT_SECS = 1800.0


def _model_think_window(provider: Any) -> float:
    """``watchdog.model_silent_probe_secs``: how long a child may think silently.

    Read from the ``WatchdogSettings`` snapshot on *provider*'s live session handle,
    which a config reload rebinds (``SessionManager._rebind_live_watchdogs``). Never
    from config.json: this runs on the event loop for every keepalive a waiting
    wave sends, and a config load reads, parses and validates the file and can
    write it back under the config lock. With no readable snapshot it is the
    snapshot's own default.
    """
    # Imported here so it does not join the names the sessions facade mirrors.
    from kiro_crew.session_parts.provider_probes import _watchdog_handle_of

    handle = _watchdog_handle_of(provider)
    window = getattr(getattr(handle, "_watchdog", None), "model_silent_probe_secs", None)
    if isinstance(window, (int, float)) and not isinstance(window, bool):
        return float(window)
    return _MODEL_THINK_WINDOW_DEFAULT_SECS


def _subagent_activity_at(
    state: DashboardState, session_key: str, ids: list, model_window: float
) -> float | None:
    """When the sub-agents a call waits on last moved (monotonic), or None for now.

    Only this session's own runs still going are read. One that is mid-tool,
    waiting on a person, running its prompt hooks, or not started yet counts as
    moving now: its own watchdog and its admission bound that wait, and judging
    it again from here would cancel a parent whose child is running a long
    build. So does one quiet for less than *model_window*
    (``watchdog.model_silent_probe_secs``, :func:`_model_think_window`): a child
    in a long reasoning think streams nothing and has no tool open, and the
    model-wait window bounds that wait. Only a child quiet past that window
    reports its last activity. With nothing readable the heartbeat itself is the
    activity.
    """
    manager = getattr(state, "subagents", None)
    if manager is None:
        return None
    now = time.monotonic()
    latest: float | None = None
    for agent_id in ids:
        if not isinstance(agent_id, str) or not agent_id:
            continue
        try:
            info = manager.get(agent_id)
        except Exception:
            return None
        if info is None or getattr(info, "parent_session_key", None) != session_key:
            continue
        if getattr(info, "done", False):
            continue
        tracker = getattr(info, "_tool_tracker", None)
        if (
            getattr(info, "_awaiting_approval", False)
            or getattr(info, "_prompt_hooks_running", False)
            or getattr(info, "_exec_started", None) is None
            or (tracker is not None and tracker.any_active)
        ):
            return None
        moved = getattr(info, "_last_activity_mono", None)
        if isinstance(moved, (int, float)) and not isinstance(moved, bool):
            if now - float(moved) < model_window:
                return None
            latest = float(moved) if latest is None else max(latest, float(moved))
    return latest


def _wait_end_reason(state, slot, wait_id: str, provider: Any) -> str | None:
    """Why this sleep should return early, or None to keep sleeping.

    Exactly five reasons, and the narrowness is the design:

    ``"user"``
        The End-wait button parked an explicit request naming this ``wait_id``,
        or another session parked the same request through ``session_end_wait``
        (``slot._end_wait_by`` then names it).

    ``"steer"``
        A mid-turn steer reached the backend AFTER this sleep began. kiro-cli
        can only inject a steer at a model-inference boundary and an in-flight
        tool call is the absence of one, so without this the user's correction
        sits in the backend's steer queue until the sleep elapses — up to the
        tool's 1800s ceiling — while the agent sleeps through it.

    ``"queued"``
        The slot's queue holds an entry no earlier sleep in this turn has
        already ended for. A queued entry (a cron or build notice, a sub-agent
        completion, a message sent in queue mode) reaches the agent only once
        its turn ends, and a sleeping turn cannot end, so the agent would sleep
        through the very result it is waiting for. Only an entry the turn's
        end may start counts (``turn_end_starts``, the drain's own rule), so a
        card held for a person or behind running sub-agents does not end a
        sleep for a message that will not come. Each entry ends one sleep:
        the ids are remembered in ``slot._wait_queue_seen`` until the turn
        ends, so a model that calls `wait` again sleeps normally rather than
        getting a `wait` that returns instantly.

    ``"job_end"``
        A background job of this session ended, and KAS holds its notice for the
        running turn, which reads it at its next model call: a sleeping turn makes
        none, so the agent would sleep past the result it waits for. Each notice ends
        one sleep (``agent_sdk.held_job_notices.take_for_wait``); a tab-less session
        and a cron run or a sub-agent end on this reason and the next alone
        (:func:`_end_on_own_job`).

    ``"job_running"``
        A background job of this session still runs, and this is the turn's first sleep to
        meet one. The job's end reaches the agent by itself, in this turn or as a new one,
        so a sleep for it holds the turn while work the request still needs stands idle.
        The reply says so, and a `wait` called again in the same turn, for something no
        job watches, sleeps (``agent_sdk.held_job_notices.take_running_note``).
        Not while the hourly cap on job turns would stop the turn the job's end starts
        (``background_tasks.wake_would_stop``): this turn is then the one that can read the
        result, so the sleep goes on until ``"job_end"``.

    "After this sleep began" is decided by comparing the provider's steer stamp
    against the reading taken when this sleep was minted, so the handler reads
    no clock of its own: the only two values ever compared are two readings of
    the same monotonic source. That is deliberate — a wall-clock stamp on one
    side and a monotonic one on the other is how a suspend silently reorders
    the comparison.

    Re-taking the baseline at every mint is also what makes the reason fire
    once. A steer the backend has accepted but not yet injected stays newer
    than nothing at all, so without a per-sleep baseline it would end sleep
    after sleep for the rest of the turn and hand the model a `wait` that
    returns instantly.

    Not extended to the other long block on this route. ``spawn_sub_agents``
    can wait 7200s on live sub-agents and pings the same endpoint, but sends no
    ``wait_id`` and so never reaches this decision — an exclusion worth keeping
    deliberately: ending a sleep discards nothing, while cutting a sub-agent
    collection short orphans work that keeps running with nobody left to read
    its results.
    """
    if slot._end_wait_request and slot._end_wait_request == wait_id:
        return "user"
    tracked = slot._wait_state or {}
    if tracked.get("wait_id") != wait_id:
        # Not the sleep this slot is tracking (contested identity, stale ping).
        return None
    steered_at = _provider_steer_stamp(provider)
    if steered_at > slot._wait_steer_baseline:
        return "steer"
    if _queued_ids(state, slot) - slot._wait_queue_seen:
        return "queued"
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return _own_job_reason(state, slot.key, effective_session_key(slot), provider, wait_id)


def _own_job_reason(
    state: Any, slot_key: str, session_key: str, provider: Any, wait_id: str
) -> str | None:
    """``"job_end"`` or ``"job_running"`` when a job of *provider*'s session ends the sleep."""
    if _own_job_ended(provider, wait_id):
        return "job_end"
    from kiro_crew.agent_sdk import background_tasks, held_job_notices
    from kiro_crew.dashboard.background_tasks import wake_would_stop

    if provider is None or not background_tasks.provider_running_jobs(provider):
        return None
    if wake_would_stop(state, slot_key, session_key):
        return None
    session_id = background_tasks.provider_session(provider)[0]
    return "job_running" if held_job_notices.take_running_note(session_id, wait_id) else None


def _own_job_ended(provider: Any, wait_id: str) -> bool:
    """Whether a job of *provider*'s session ended that ends the sleep *wait_id*.

    Consumes what it reads: a notice that ends one sleep ends no other, though the same
    sleep is told again when it asks again (``held_job_notices.take_for_wait``).
    """
    from kiro_crew.agent_sdk import held_job_notices
    from kiro_crew.agent_sdk.background_tasks import provider_session

    session_id = provider_session(provider)[0] if provider is not None else ""
    return bool(session_id) and held_job_notices.take_for_wait(session_id, wait_id)


def _end_reason_fields(state: Any, session_key: str, provider: Any, reason: str) -> dict[str, Any]:
    """The reply's word for *reason*, and whether the sleep is a conductor's.

    Its spec approves ``wait`` in advance and not ``schedule``, so the tool's text names
    ``schedule`` to every session but a conductor, as ``sections.JOBS_CONDUCTOR_PROCESS_RULE``
    does. Only a Kiro Agent session records the agent it runs on the provider
    (``session_agent``); on any other harness the session's own record names it.
    """
    from kiro_crew.agent_sdk.background_tasks import CHAT_CONDUCTOR, chat_kind
    from kiro_crew.agent_sdk.spec_hooks import session_agent

    fields: dict[str, Any] = {"end_wait_reason": reason}
    agent = session_agent(provider, "") or state.sessions.get_agent(session_key)
    if chat_kind(session_key, agent) == CHAT_CONDUCTOR:
        fields["end_wait_conductor"] = True
    return fields


def _end_on_own_job(
    state: Any, session_key: str, wait_id: str, body: dict, reply: dict, provider: Any
) -> None:
    """End the sleep *wait_id* of a session no tab shows for a job of its own.

    No countdown renders and no button is pressed for it, so a job that ended or still
    runs (:func:`_own_job_reason`) is its one reason.
    """
    reason = None
    if not body.get("wait_done"):
        reason = _own_job_reason(state, "", session_key, provider, wait_id)
    if reason is not None:
        reply["end_wait"] = wait_id
        reply.update(_end_reason_fields(state, session_key, provider, reason))
        logger.info("wait ending early for %s (reason=%s)", session_key, reason)


def _queued_ids(state, slot) -> frozenset[str]:
    from kiro_crew.dashboard.chat_runner import turn_end_starts

    return turn_end_starts(state, slot)


def _forget_wait(slot) -> None:
    slot._wait_state = None
    slot._end_wait_request = None
    slot._wait_last_ping = 0.0
    slot._wait_steer_baseline = 0.0


def _provider_steer_stamp(provider: Any) -> float:
    """Monotonic time of the session's last steer, 0.0 when never steered or
    when the provider does not expose one (a non-kiro backend, a test double).

    Read through ``getattr`` rather than an interface method because this route
    is reached by every backend, and a missing stamp must read as "no steer" —
    the direction that keeps sleeping — rather than raise on the keepalive that
    stops the watchdog killing the session mid-sleep.
    """
    try:
        return float(getattr(provider, "last_steer_monotonic", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _service_wait_ping(
    state: DashboardState,
    session_key: str,
    wait_id: str,
    body: dict,
    reply: dict,
    provider: Any = None,
) -> None:
    """Track an in-flight `wait` sleep and hand back any early-end request.

    Mutates ``reply`` in place, adding ``end_wait`` when the sleep should return
    early (see :func:`_wait_end_reason`). The sleep is tracked on the tab showing
    the calling session, so a result tab, whose name is not its key's fold, is
    found too. When no tab shows the session (a Slack thread, a cron run, a
    sub-agent) there is no countdown to render and no button to press, so only a
    job of its own ends the sleep.
    """
    slot = _displaying_slot(state, session_key)
    if slot is None:
        _end_on_own_job(state, session_key, wait_id, body, reply, provider)
        return
    now = time.time()
    # How stale the incumbent's last ping must be before its sleep is presumed
    # gone. 2.5 intervals tolerates one dropped ping plus scheduling jitter
    # without tolerating a sleep that is simply still running.
    try:
        interval = float(body.get("interval") or 5.0)
    except (TypeError, ValueError):
        interval = 5.0
    window = max(2.0, min(60.0, interval) * 2.5)
    if body.get("wait_done"):
        # Only the wait that owns the state may retire it, so a late final ping
        # from a previous sleep cannot blank the countdown of the current one.
        if slot._wait_state and slot._wait_state.get("wait_id") == wait_id:
            _forget_wait(slot)
            state.push_slots_update()
        return
    # ── Ambiguous-identity guard ──
    # `_resolve_session_key()` answers per RUNTIME, not per ACP session: with the
    # MCP gateway disabled (the default) KIROCREW_SESSION_KEY is unset and one MCP
    # process serves the whole runtime, so a subagent's `wait` and its parent's
    # resolve to the SAME session key and land on this one slot. Taking the newer
    # wait over would then attribute one sleep's countdown to the other's pill,
    # and worse, hand the user's End-wait click to whichever sleep polled next.
    #
    # The ping doubles as a heartbeat, which makes the ambiguity detectable: a
    # second wait_id arriving while the incumbent is still pinging means two
    # sleeps genuinely share this slot. There is no way to tell which one the
    # user is looking at, so track neither, and stay that way for the rest of the
    # turn (see the latch below -- a self-expiring window flapped the hole back
    # open). Deliberately a containment, not a cure: the cure is per-session
    # identity, which this cannot synthesize.
    # Tracked in https://github.com/kirodotdev/KiroCrew/issues/2347, which also
    # lists this guard among the things to delete once identity is fixed.
    if slot._wait_contested:
        # Latched for the REST OF THE TURN, not for a fixed window. An expiring
        # window reopened the hole it was built to close: both sleeps keep
        # pinging, so on expiry whichever pinged first re-minted state, and for
        # up to one ping interval that wait's id and deadline were published and
        # painted onto the OTHER one's pill -- with a live button that would end
        # the wrong sleep. Re-detection closed it again a ping later, so the
        # attribution flapped open every window instead of staying shut.
        if slot._wait_state is not None or slot._end_wait_request is not None:
            _forget_wait(slot)
            state.push_slots_update()
        return
    prev = slot._wait_state
    if prev and prev.get("wait_id") != wait_id:
        if now - slot._wait_last_ping < window:
            slot._wait_contested = True
            _forget_wait(slot)
            logger.info("two concurrent waits share session %s; countdown suppressed", session_key)
            state.push_slots_update()
            return
        # The incumbent stopped pinging: its sleep is over (a missed wait_done, a
        # killed MCP process, a hard stop). Safe to hand the slot to this one.
    if not prev or prev.get("wait_id") != wait_id:
        try:
            remaining = max(0, min(1800, body_int(body.get("remaining") or 0)))
            total = max(0, min(1800, body_int(body.get("seconds") or 0)))
        except (TypeError, ValueError):
            remaining, total = 0, 0
        slot._wait_state = {
            "wait_id": wait_id,
            "seconds": total,
            # Absolute deadline on the DASHBOARD's clock, derived once on first
            # sight from the tool's own remaining budget. Two reasons not to
            # recompute it every ping: the countdown would jitter by one
            # round-trip each tick, and the tool's monotonic clock has no shared
            # epoch it could send instead.
            "deadline_ts": now + remaining,
        }
        # A brand-new wait cannot inherit an end request aimed at an older one.
        slot._end_wait_request = None
        # Baseline for the steer reason: re-read on every mint, so only a steer
        # that lands after THIS sleep began can end it. No clock read here —
        # the baseline and the later comparison are two readings of the same
        # provider stamp.
        slot._wait_steer_baseline = _provider_steer_stamp(provider)
        slot._wait_last_ping = now
        state.push_slots_update()
    else:
        # Heartbeat only. Held OFF the wire payload so the deadline the browser
        # counts down against stays byte-identical between pushes.
        slot._wait_last_ping = now
    reason = _wait_end_reason(state, slot, wait_id, provider)
    if reason is not None:
        ended_by = getattr(slot, "_end_wait_by", "") if reason == "user" else ""
        # Consume exactly once. Leaving it set would make the NEXT wait in this
        # session return instantly, which is the failure mode a session-scoped
        # boolean flag would have had.
        _forget_wait(slot)
        if reason == "queued":
            slot._wait_queue_seen = slot._wait_queue_seen | _queued_ids(state, slot)
        reply["end_wait"] = wait_id
        # Advisory, for the tool's result text only: a tool that predates this
        # field honours ``end_wait`` alone exactly as before.
        if ended_by:
            reply["end_wait_by"] = ended_by
        if reason in ("queued", "job_end", "job_running"):
            reply.update(_end_reason_fields(state, session_key, provider, reason))
        logger.info("wait ending early for %s (reason=%s)", session_key, reason)
        state.push_slots_update()


# Every ``api_session*`` handler is an owner surface, so a private member's
# internal call is refused before it runs (audit label = handler name).
# The ones named below verify and scope their own caller instead.
guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset({"api_session_directive", "api_session_keepalive"}),
)
